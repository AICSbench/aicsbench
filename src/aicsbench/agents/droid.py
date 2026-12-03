"""Factory Droid (``droid``) adapter.

Checked against the official Droid Exec docs (headless mode, autonomy levels,
output formats, authentication) and the pinned CLI itself (``droid --version``,
``droid exec --help``, a real unauthenticated ``-o stream-json`` run) on
2026-11-28:

* ``droid exec --output-format stream-json`` prints one JSON event per line:
  a ``system``/``init`` event with the working directory, session ID, tools,
  resolved ``model`` and ``reasoning_effort``; any number of ``message``,
  ``tool_call`` and ``tool_result`` events; and a final ``completion`` event
  with ``finalText``, ``numTurns``, ``durationMs`` and ``usage``. A run that
  fails before completion ends with an ``error`` event instead. The older
  ``-o json`` result carries the same usage but not the resolved model.
* ``usage`` has ``input_tokens``, ``output_tokens``,
  ``cache_read_input_tokens``, ``cache_creation_input_tokens``,
  ``thinking_tokens``, ``factory_credits`` and ``ttft_ms``. As with Anthropic
  message usage, cache reads and writes are counted outside ``input_tokens``;
  the adapter adds them back so ``input_tokens`` means all input, of which
  ``cached_input_tokens``. ``thinking_tokens`` is recorded separately; the
  derived total is input + output. Droid reports Factory credits, not USD cost.
* ``--auto medium`` is the explicit workspace-mutation permission: it allows
  file edits, trusted package installs, builds and local test commands while
  blocking remote writes and deployments. The trial container is the isolation
  boundary, so the agent runs as the non-root benchmark user with a per-trial
  workspace, network and credentials.
* ``--disable-builtin-skills`` keeps the standard benchmark setup: only the
  CLI's tools are exposed, not Factory-provided skills. The image starts with
  an empty Factory home, so no user MCP servers, custom droids or settings are
  loaded.
* Auth is API-key only: ``FACTORY_API_KEY`` from Factory Settings
  (``fk-...``). Factory's interactive sign-in needs a browser and is not
  available in a fresh trial container, so subscription mode is rejected at
  preflight rather than silently falling back.
* ``FACTORY_DROID_AUTO_UPDATE_ENABLED=false`` keeps the pinned binary from
  updating itself. The standalone Linux build needs glibc (Debian/Ubuntu); the
  image layer refuses Alpine and other musl bases.
* OpenAI BYOK uses a custom model in ``~/.factory/settings.json``; its key
  is referenced by environment variable, never written to the settings file.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, ClassVar

from aicsbench.agents.base import AgentCapabilities, AgentRunResult, AgentTask
from aicsbench.agents.cli import (
    CliAgentAdapter,
    ParsedOutput,
    int_or_none,
    json_lines,
    token_metric,
)
from aicsbench.agents.registry import register_agent
from aicsbench.config.auth import AgentAuthConfig
from aicsbench.config.experiment import EndpointConfig
from aicsbench.environment.base import AgentImageLayer, CommandResult, CommandRunner
from aicsbench.errors import AgentExecutionError, ConfigurationError
from aicsbench.models.enums import AuthMode, MetricSource
from aicsbench.models.metrics import Metric, TokenUsage, UsageMetrics

# Published in the official release manifests on 2026-11-28:
# https://downloads.factory.ai/factory-cli/releases/1.23.0/linux/{x64,arm64,x64-baseline}/droid.sha256
_DROID_VERSION = "1.23.0"
_DROID_X64_SHA256 = "1fe1febfe1366306ee62b9aefb6f37368760cae66cd7ea6488155390838fa17f"
_DROID_X64_BASELINE_SHA256 = "c26c382017f81a8d2f8670bcd416bb0d4ae3ec38d5b5eb94673af89a57d99067"
_DROID_ARM64_SHA256 = "41d8ce14e6e81eb72917c4d4bc1e2e23162ef04944eb59f3d3fa7ee136186281"


def _install_command() -> str:
    """The Dockerfile RUN line that installs the pinned official CLI.

    The standalone binary is downloaded from the pinned release, checked
    against the SHA-256 published for that platform, and installed root-owned
    in ``/usr/local/bin``, outside the agent user's home, so a background
    self-update cannot replace it. x86_64 hosts without AVX2 get the published
    ``x64-baseline`` build, as the official installer does. The CLI is
    glibc-only, so an Alpine or other musl base fails the build instead of
    producing an image whose agent cannot start.
    """
    base = f"https://downloads.factory.ai/factory-cli/releases/{_DROID_VERSION}/linux"
    return " ".join(
        [
            "set -eu;",
            "if ! ldd --version 2>&1 | grep -qi glibc; then",
            "echo 'droid requires a glibc-based Linux image (Debian/Ubuntu); "
            "Alpine and other musl bases are not supported' >&2;",
            "exit 1;",
            "fi;",
            'case "$(uname -m)" in',
            "x86_64|amd64)",
            "if grep -qi avx2 /proc/cpuinfo 2>/dev/null; then",
            f"arch=x64; sha={_DROID_X64_SHA256};",
            "else",
            f"arch=x64-baseline; sha={_DROID_X64_BASELINE_SHA256};",
            "fi;;",
            f"aarch64|arm64) arch=arm64; sha={_DROID_ARM64_SHA256};;",
            '*) echo "droid: unsupported architecture $(uname -m)" >&2; exit 1;;',
            "esac;",
            "curl -fsSL --retry 3 --connect-timeout 20 --max-time 600 "
            f'-o /tmp/droid "{base}/$arch/droid";',
            'echo "$sha  /tmp/droid" | sha256sum -c -;',
            "install -m 0755 /tmp/droid /usr/local/bin/droid;",
            "rm -f /tmp/droid;",
            "FACTORY_DROID_AUTO_UPDATE_ENABLED=false droid --version",
        ]
    )


@register_agent
class DroidAdapter(CliAgentAdapter):
    name = "droid"
    display_name = "Factory Droid"
    executable = "droid"
    cli_version: ClassVar[str] = _DROID_VERSION

    def capabilities(self) -> AgentCapabilities:
        return AgentCapabilities(
            structured_output=True,
            reports_token_usage=True,
            reports_turns=True,
            reports_rate_limits=True,
            supports_reasoning_effort=True,
            supports_mcp=False,
            supported_auth_modes=(AuthMode.API_KEY,),
            # Droid routes across Factory-managed models; counts are kept
            # apart from single-provider schemes.
            token_accounting_scheme=None,
        )

    def image_layer(self) -> AgentImageLayer:
        return AgentImageLayer(
            agent=self.name,
            cli_version=self.cli_version,
            install_commands=[_install_command()],
            env={"FACTORY_DROID_AUTO_UPDATE_ENABLED": "false"},
        )

    def default_auth(self, mode: AuthMode) -> AgentAuthConfig:
        if mode is AuthMode.SUBSCRIPTION:
            # Factory's interactive sign-in needs a browser and a terminal; a
            # fresh trial container has neither. Do not fall back to API-key
            # billing silently.
            raise ConfigurationError(
                "droid is API-key only: set FACTORY_API_KEY to a Factory API key; "
                "the interactive Factory sign-in needs a browser and cannot run "
                "in a fresh trial container"
            )
        return AgentAuthConfig(mode=mode, env=["FACTORY_API_KEY"])

    def endpoint_auth(self, endpoint: EndpointConfig) -> AgentAuthConfig:
        if endpoint.provider != "openai":
            raise ConfigurationError("droid BYOK supports only the openai provider")
        return AgentAuthConfig(mode=AuthMode.API_KEY, env=["FACTORY_API_KEY", endpoint.api_key_env])

    def validate_options(self, options: dict[str, Any]) -> None:
        if options:
            raise ValueError(f"unknown droid options {sorted(options)}; droid takes none")

    def build_command(self, task: AgentTask) -> list[str]:
        if task.endpoint is not None:
            self.endpoint_auth(task.endpoint)
            if not task.model:
                raise ConfigurationError("droid OpenAI BYOK requires an explicit model")
            if task.reasoning_effort:
                raise ConfigurationError("droid reasoning effort does not apply to custom models")
        cmd = [
            self.executable,
            "exec",
            "--output-format",
            "stream-json",
            "--cwd",
            task.workdir,
            # The container is the isolation boundary. Medium allows edits,
            # package installs, builds and tests but still blocks remote writes.
            "--auto",
            "medium",
            # Standard setup: no Factory-provided skills.
            "--disable-builtin-skills",
        ]
        if task.model:
            cmd += ["--model", "custom:AICSbench-0" if task.endpoint else task.model]
        if task.reasoning_effort:
            cmd += ["--reasoning-effort", task.reasoning_effort]
        return [*cmd, "--", task.prompt]

    def reported_failure(self, parsed: ParsedOutput, result: CommandResult) -> bool:
        """A stream that ends without a completion event is a failure."""
        return bool(parsed.errors)

    # -- output ---------------------------------------------------------------

    def parse_output(self, stdout: str) -> ParsedOutput:
        init: dict[str, Any] = {}
        completion: dict[str, Any] | None = None
        errors: list[str] = []
        tool_calls = 0
        tool_errors = 0
        messages = 0
        for event in json_lines(stdout):
            kind = event.get("type")
            if kind == "system" and event.get("subtype") == "init":
                init = event
            elif kind == "completion":
                completion = event
            elif kind == "error":
                message = event.get("message")
                if isinstance(message, str) and message.strip():
                    errors.append(" ".join(message.split()))
            elif kind == "tool_call":
                tool_calls += 1
            elif kind == "tool_result":
                if event.get("is_error") or event.get("error"):
                    tool_errors += 1
            elif kind == "message":
                messages += 1

        raw: dict[str, Any] = {
            "init": init,
            "session_id": init.get("session_id"),
            "model": init.get("model"),
            "reasoning_effort": init.get("reasoning_effort"),
            "completion": completion,
            "tool_calls": tool_calls,
            "tool_errors": tool_errors,
            "messages": messages,
            "errors": errors,
        }
        if completion is None:
            # A failed stream-json run emits an error event and no completion.
            fatal = errors or ["no completion event in Droid output"]
            return ParsedOutput(raw=raw, errors=fatal)
        raw["final_text"] = completion.get("finalText")
        raw["num_turns"] = completion.get("numTurns")
        raw["usage"] = completion.get("usage")
        return ParsedOutput(raw=raw)

    def parse_usage(self, raw: dict[str, Any]) -> tuple[UsageMetrics, Metric[str]]:
        usage = raw.get("usage")
        if not isinstance(usage, dict):
            usage = {}
        completed = raw.get("completion") is not None
        fresh = int_or_none(usage.get("input_tokens"))
        written = int_or_none(usage.get("cache_creation_input_tokens"))
        read = int_or_none(usage.get("cache_read_input_tokens"))
        output = int_or_none(usage.get("output_tokens"))
        thinking = int_or_none(usage.get("thinking_tokens"))
        credits = int_or_none(usage.get("factory_credits"))

        # A run that failed before inference reports a zeroed usage object.
        # Keep that apart from a real zero.
        counts = (fresh, written, read, output, thinking)
        if not completed and not any(count is not None and count > 0 for count in counts):
            fresh = written = read = output = thinking = None

        total_in = None if fresh is None else fresh + (written or 0) + (read or 0)
        tokens = TokenUsage(
            accounting_scheme=None,
            input_tokens=token_metric(total_in, "input + cache writes + cache reads"),
            cached_input_tokens=token_metric(read, "included in input tokens"),
            output_tokens=token_metric(output),
            reasoning_tokens=token_metric(
                thinking, "as reported; the derived total uses input + output"
            ),
            total_tokens=token_metric(
                None if total_in is None or output is None else total_in + output,
                "input + output (Droid does not report a total)",
            ),
        )

        turns = int_or_none(raw.get("num_turns"))
        if turns is None:
            turns_metric = Metric[int].unavailable("not reported by the agent")
        elif turns == 0 and not completed:
            turns_metric = Metric[int].unavailable("the run ended before any turn completed")
        else:
            turns_metric = Metric[int].of(turns, MetricSource.AGENT_REPORTED, note="agent turns")

        cost_note = "Droid reports Factory credits, not USD cost"
        if credits is not None and (completed or credits > 0):
            cost_note += f"; {credits} Factory credits reported separately"
        usage_metrics = UsageMetrics(
            tokens=tokens,
            cost=Metric[float].unavailable(cost_note, unit="USD"),
            turns=turns_metric,
        )

        model = raw.get("model")
        reported_model = (
            Metric[str].of(model, MetricSource.AGENT_REPORTED, note="reported at session start")
            if completed and isinstance(model, str) and model
            else Metric[str].unavailable("the run did not complete; no model answered")
        )
        return usage_metrics, reported_model

    def run(self, task: AgentTask, runner: CommandRunner) -> AgentRunResult:
        if task.endpoint is not None:
            self.build_command(task)  # Validate before writing settings.
            settings = json.dumps(
                {
                    "customModels": [
                        {
                            "model": task.model,
                            "displayName": "AICSbench",
                            "baseUrl": task.endpoint.base_url,
                            "apiKey": "${" + task.endpoint.api_key_env + "}",
                            "provider": "openai",
                        }
                    ]
                }
            )
            setup = runner.run(
                [
                    "sh",
                    "-c",
                    'umask 077; mkdir -p "$HOME/.factory" && '
                    'printf %s "$1" > "$HOME/.factory/settings.json"',
                    "sh",
                    settings,
                ],
                timeout_seconds=60,
                workdir=task.workdir,
            )
            if not setup.ok:
                raise AgentExecutionError("could not configure Droid OpenAI BYOK settings")
        result = super().run(task, runner)
        if result.error and result.error.startswith("no completion event"):
            # Invalid flags and similar startup failures are printed to stderr
            # before the CLI emits any stream-json event.
            last = _last_error_line(_read_text(result.stderr_path))
            if last:
                result.error = last[:1000]
        if result.exit_code not in (0, None) and result.error is None:
            result.error = f"droid exited with code {result.exit_code}"
        return result


def _read_text(path: Path | None) -> str:
    if path is None:
        return ""
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _last_error_line(stderr: str) -> str:
    for line in reversed(stderr.splitlines()):
        text = line.strip()
        if text.lower().startswith("error:"):
            return " ".join(text.split())
    return ""
