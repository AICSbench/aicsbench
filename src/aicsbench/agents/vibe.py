"""Mistral Vibe (``vibe``) adapter.

Checked against the pinned CLI 3.2.1 and its own ``config schema`` output on
2026-12-06:

* ``vibe -p <prompt> --output streaming --output-dir <dir>`` runs one headless
  session and streams JSONL. On every exit it writes ``<dir>/export.json`` with
  the run's ``outcome``, ``stop_reason``, ``error``, ``usage`` (input, output,
  cached input and total tokens) and ``steps``. The adapter reads that file;
  a run without one keeps its exit code and stderr but reports usage as
  unavailable rather than parsing invented numbers out of the stream.
* ``--auto-approve`` (alias ``--yolo``) approves every tool call; the trial
  container is the isolation boundary. ``--max-turns`` bounds the agent loop so
  a looping model cannot burn the whole trial timeout.
* ``VIBE_HOME`` points at the per-trial home, so the trial never reads the
  host's sessions, trusted folders or provider credentials.
* Custom endpoint: a ``generic`` provider with ``api_base``,
  ``api_key_env_var`` and an explicit ``api_style``:
  ``openai`` (Chat Completions), ``openai-responses`` (Responses) or
  ``anthropic`` (Messages). The key is read from the named variable only; the
  generated ``config.toml`` never holds its value.
* Path convention: the Chat and Responses adapters append
  ``/chat/completions`` and ``/responses`` to ``api_base`` (the usual
  ``.../v1`` base), while the Anthropic adapter appends ``/v1/messages``
  itself. An Anthropic ``api_base`` must therefore be the API root, not the
  ``.../v1`` base, or the request becomes ``/v1/v1/messages``. The adapter
  rejects an Anthropic base URL that ends in ``/v1`` instead of silently
  producing a broken path.
* The Anthropic transport drops a response that carries a text block before
  its ``tool_use`` block: the tool call is never executed and the run ends
  ``finished`` with no further model call. A response whose tool call is the
  only content block loops correctly. Endpoint runs therefore depend on the
  gateway returning a tool-call-only assistant turn, which the adapter cannot
  enforce; that limitation is documented in docs/agents.md.
* ``api_style`` is a separate adapter option, not ``endpoint.wire_api``:
  ``wire_api`` stays the Codex-only switch it was, and an unsupported style is
  rejected before the trial starts instead of silently defaulting to Chat.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any, ClassVar

from aicsbench.agents.base import AgentCapabilities, AgentRunResult, AgentTask
from aicsbench.agents.cli import (
    CliAgentAdapter,
    ParsedOutput,
    int_or_none,
    rate_limit_events,
    run_cli,
    token_metric,
)
from aicsbench.agents.registry import register_agent
from aicsbench.config.auth import AgentAuthConfig
from aicsbench.config.experiment import EndpointConfig
from aicsbench.environment.base import AgentImageLayer, CommandResult, CommandRunner
from aicsbench.errors import ConfigurationError
from aicsbench.models.enums import AuthMode, MetricSource
from aicsbench.models.metrics import Metric, TokenUsage, UsageMetrics

VIBE_API_STYLES = {
    "chat": "openai",
    "responses": "openai-responses",
    "messages": "anthropic",
}
"""The protocol each explicit wire name selects for a custom endpoint.

The names match the three request shapes the platform distinguishes; the values
are Vibe's own ``api_style`` strings.
"""

UV_INSTALLER_VERSION = "0.13.13"
UV_INSTALLER_SHA256 = "6a1d7a83617dc91eaf8a991bc49a9995582d729805fb49eccc4706e9066c0f4d"
"""The uv installer the image layer fetches, pinned and checksum-verified.

Vibe's own installer downloads uv unpinned; the adapter pins the same artifact
so the image build is reproducible.
"""

VIBE_PROVIDER_ID = "bench"
"""Provider name the generated ``config.toml`` registers for a custom endpoint."""

_OPTIONS = {"api_key_env", "api_style", "max_turns"}

DEFAULT_MAX_TURNS = 200
"""Agent turns allowed in one trial.

A loop that never finishes would otherwise run until the trial timeout and be
recorded as a timeout rather than a failed run. 200 turns is far above a normal
coding task and still bounds a runaway model.
"""

_FAILURE_OUTCOMES = frozenset({"error", "failed", "cancelled"})


@register_agent
class VibeAdapter(CliAgentAdapter):
    name = "vibe"
    display_name = "Mistral Vibe"
    executable = "vibe"
    cli_version: ClassVar[str] = "3.2.1"

    def capabilities(self) -> AgentCapabilities:
        return AgentCapabilities(
            structured_output=True,
            reports_token_usage=True,
            reports_cost=False,
            reports_turns=True,
            reports_rate_limits=True,
            supports_reasoning_effort=True,
            supports_mcp=False,
            supported_auth_modes=(AuthMode.API_KEY,),
            token_accounting_scheme=None,
        )

    def image_layer(self) -> AgentImageLayer:
        return AgentImageLayer(
            agent=self.name,
            cli_version=self.cli_version,
            requires=[],
            install_commands=[
                # The official installer is fetched at a pinned version and
                # checked against its published SHA-256 before it runs. uv then
                # provisions its own GIL-enabled Python 3.14, so the CLI does
                # not depend on the stack image's Python (Vibe needs 3.12+ and
                # ships manylinux_2_28 wheels only).
                "curl -fsSL --retry 3 --connect-timeout 20 -o /tmp/uv-install.sh "
                f"https://astral.sh/uv/{UV_INSTALLER_VERSION}/install.sh && "
                f"echo '{UV_INSTALLER_SHA256}  /tmp/uv-install.sh' | sha256sum -c - && "
                "UV_INSTALL_DIR=/opt/uv UV_NO_MODIFY_PATH=1 sh /tmp/uv-install.sh && "
                "rm -f /tmp/uv-install.sh && "
                # The tool environment and its managed interpreter go under
                # /opt, not root's home: the agent user must be able to read
                # and traverse them, and a base image may not expose /root.
                "UV_TOOL_DIR=/opt/uv/tools UV_PYTHON_INSTALL_DIR=/opt/uv/python "
                "UV_TOOL_BIN_DIR=/usr/local/bin /opt/uv/uv tool install --python 3.14 "
                f"--force mistral-vibe=={self.cli_version} && "
                "vibe --version",
            ],
            env={
                # The pinned build never checks for a newer release, and its
                # tool environment lives outside the agent user's home.
                "VIBE_DISABLE_UPDATE_CHECK": "1",
            },
        )

    def default_auth(self, mode: AuthMode) -> AgentAuthConfig:
        if mode is AuthMode.SUBSCRIPTION:
            raise ConfigurationError(
                "vibe is API-key only in a trial: a Mistral subscription needs an "
                "interactive sign-in this adapter does not copy; give the selection an "
                "endpoint with auth_mode 'api_key', or set the provider's key variable"
            )
        return AgentAuthConfig(
            mode=mode, env=[str(self.options.get("api_key_env", "MISTRAL_API_KEY"))]
        )

    def endpoint_auth(self, endpoint: EndpointConfig) -> AgentAuthConfig:
        """Vibe reads the key from the variable named in the generated provider."""
        return AgentAuthConfig(mode=AuthMode.API_KEY, env=[endpoint.api_key_env])

    def validate_options(self, options: dict[str, Any]) -> None:
        unknown = set(options) - _OPTIONS
        if unknown:
            raise ValueError(f"unknown vibe options {sorted(unknown)}; known: {sorted(_OPTIONS)}")
        style = options.get("api_style")
        if style is not None and style not in VIBE_API_STYLES:
            raise ValueError(
                f"vibe api_style must be one of {sorted(VIBE_API_STYLES)}, got {style!r}"
            )
        turns = options.get("max_turns", DEFAULT_MAX_TURNS)
        if type(turns) is not int or turns <= 0:
            raise ValueError(f"vibe max_turns must be a positive integer, got {turns!r}")

    # -- execution ------------------------------------------------------------

    def build_command(self, task: AgentTask) -> list[str]:
        if task.endpoint is not None:
            # Validate the full mapping now: an unsupported protocol or an
            # Anthropic base URL ending in /v1 must fail before the trial.
            self.provider_config(task)
        if task.auth_mode is AuthMode.SUBSCRIPTION:
            # Raise the same error preflight would, before any command is built.
            self.default_auth(AuthMode.SUBSCRIPTION)
        turns = self.options.get("max_turns", DEFAULT_MAX_TURNS)
        cmd = [
            self.executable,
            "-p",
            task.prompt,
            "--output",
            "streaming",
            "--output-dir",
            self._output_dir(task),
            "--auto-approve",
            "--max-turns",
            str(turns),
        ]
        if task.model:
            cmd += ["--model", task.model]
        if task.reasoning_effort:
            cmd += ["--thinking", task.reasoning_effort]
        return cmd

    def api_style(self, task: AgentTask) -> str:
        """The Vibe ``api_style`` for the trial's endpoint.

        ``options.api_style`` names the wire protocol explicitly. With an
        endpoint and no explicit style the run is refused: guessing between
        Chat, Responses and Messages would send the gateway a request shape
        the operator did not choose.
        """
        if task.endpoint is None:
            return "openai"
        style = self.options.get("api_style")
        if style is None:
            raise ConfigurationError(
                "vibe needs an explicit protocol with a custom endpoint: set the agent "
                "option api_style to 'chat', 'responses' or 'messages'"
            )
        return VIBE_API_STYLES[style]

    def provider_config(self, task: AgentTask) -> str:
        """The generated ``config.toml``: one generic provider and one model alias."""
        endpoint = task.endpoint
        assert endpoint is not None
        if not task.model:
            raise ConfigurationError(
                "vibe needs an explicit model with a custom endpoint; set model in the "
                "agent selection"
            )
        style = self.api_style(task)
        base_url = endpoint.base_url
        if style == "anthropic":
            base_url = _anthropic_root(endpoint)
        headers = (
            f'extra_headers = {{ "x-opencode-session" = {json.dumps(task.trial_id)} }}\n'
            if task.opencode_go_headers
            else ""
        )
        config = (
            f"active_model = {json.dumps(task.model)}\n"
            "\n"
            "[[providers]]\n"
            f"name = {json.dumps(VIBE_PROVIDER_ID)}\n"
            f"api_base = {json.dumps(base_url)}\n"
            f"api_key_env_var = {json.dumps(endpoint.api_key_env)}\n"
            f"api_style = {json.dumps(style)}\n"
            'backend = "generic"\n'
            f"{headers}"
            "\n"
            "[[models]]\n"
            f"name = {json.dumps(task.model)}\n"
            f"provider = {json.dumps(VIBE_PROVIDER_ID)}\n"
            # ``--model`` resolves an alias, so the alias is the model ID the
            # selection names; a different alias would make --model fail.
            f"alias = {json.dumps(task.model)}\n"
        )
        return config

    def endpoint_env(self, task: AgentTask) -> dict[str, str]:
        """No environment variables: the endpoint config is a generated file."""
        return {}

    def run(self, task: AgentTask, runner: CommandRunner) -> AgentRunResult:
        """Write the per-trial config, run Vibe, then collect its ``export.json``."""
        home = self._home(task)
        config = self.provider_config(task) if task.endpoint is not None else None
        setup = ['mkdir -p "$1"', 'chmod 700 "$1"']
        if config is not None:
            setup.append(f'printf %s "${{{VIBE_CONFIG_ENV}}}" > "$1/config.toml"')
        write = runner.run(
            ["sh", "-c", " && ".join(setup) + ' && echo "$1"', "sh", home],
            timeout_seconds=60,
            env={VIBE_CONFIG_ENV: config} if config is not None else None,
        )
        if not write.ok:
            return self._failed(task, f"could not prepare {home}")
        try:
            result = run_cli(self, task, runner, extra_env={"VIBE_HOME": home})
            # Read the export before the per-trial home is removed: it is the
            # only record of the terminal state and measured usage.
            export = self._read_export(task, runner)
        finally:
            runner.run(["rm", "-rf", home], timeout_seconds=60)
        self._apply_export(result, export)
        return result

    def _read_export(self, task: AgentTask, runner: CommandRunner) -> dict[str, Any] | None:
        """Read ``export.json`` from the trial's output directory.

        A missing or unparsable export is not an error of its own: the run
        already has its exit code and stderr, and usage stays unavailable
        instead of being invented.
        """
        read = runner.run(["cat", f"{self._output_dir(task)}/export.json"], timeout_seconds=60)
        if not read.ok or not read.stdout.strip():
            return None
        try:
            value = json.loads(read.stdout)
        except json.JSONDecodeError:
            return None
        return value if isinstance(value, dict) else None

    def _apply_export(self, result: AgentRunResult, export: dict[str, Any] | None) -> None:
        """Fold the terminal state and measured usage into the result."""
        if export is None:
            result.raw["export_missing"] = True
            result.reported_failure = result.exit_code != 0
            return
        result.raw["export"] = export
        result.agent_version = export.get("vibe_version")
        outcome = export.get("outcome")
        stop_reason = export.get("stop_reason")
        error = export.get("error")
        failed = (
            result.exit_code != 0
            or result.timed_out
            or outcome in _FAILURE_OUTCOMES
            or bool(stop_reason and stop_reason != "completed")
        )
        if failed:
            result.reported_failure = True
            detail = error if isinstance(error, str) and error else None
            if detail is None and stop_reason:
                detail = f"vibe stopped with reason '{stop_reason}'"
            if detail is None and outcome:
                detail = f"vibe ended with outcome '{outcome}'"
            result.error = detail
            if detail:
                result.rate_limit_events = (
                    rate_limit_events([detail], failed=True) or result.rate_limit_events
                )
        usage, reported = self.parse_usage({"export": export})
        result.usage = usage
        result.reported_model = reported

    def parse_usage(self, raw: dict[str, Any]) -> tuple[UsageMetrics, Metric[str]]:
        """Vibe's own per-run totals from ``export.json``.

        ``usage.input_tokens`` already includes ``cached_input_tokens`` in the
        pinned build, so the platform's "all input, of which cached" meaning
        needs no adjustment. ``cost_usd`` is priced from the model's configured
        prices, which do not describe a gateway, so cost is reported as
        unavailable; the orchestrator's endpoint policy would hide it anyway.
        """
        export = raw.get("export") if isinstance(raw.get("export"), dict) else {}
        assert isinstance(export, dict)
        usage = export.get("usage") if isinstance(export.get("usage"), dict) else {}
        assert isinstance(usage, dict)

        def value(key: str) -> int | None:
            return int_or_none(usage.get(key))

        input_tokens = value("input_tokens")
        output_tokens = value("output_tokens")
        cached = value("cached_input_tokens")
        total = value("total_tokens")
        steps = int_or_none(export.get("steps"))
        tokens = TokenUsage(
            accounting_scheme=None,
            input_tokens=token_metric(input_tokens, "includes cached input"),
            cached_input_tokens=token_metric(cached),
            output_tokens=token_metric(output_tokens),
            total_tokens=token_metric(total),
        )
        usage_metrics = UsageMetrics(
            tokens=tokens,
            cost=Metric[float].unavailable(
                "vibe prices its own model table, which does not describe a gateway", unit="USD"
            ),
            turns=(
                Metric[int].of(steps, MetricSource.AGENT_REPORTED, note="assistant steps")
                if steps is not None
                else Metric[int].unavailable("not reported by the agent")
            ),
        )
        config = export.get("config") if isinstance(export.get("config"), dict) else {}
        assert isinstance(config, dict)
        model = config.get("active_model")
        reported = (
            Metric[str].of(str(model), MetricSource.AGENT_REPORTED)
            if isinstance(model, str) and model
            else Metric[str].unavailable(
                "vibe reports the configured alias, not the answering model"
            )
        )
        return usage_metrics, reported

    def parse_output(self, stdout: str) -> ParsedOutput:
        """Not used: Vibe's terminal state is read from ``export.json``.

        The shared CLI base calls this from its own ``run``; this adapter
        overrides ``run`` and never calls it. It returns an empty parse so a
        subclass or test that calls it gets no invented result.
        """
        return ParsedOutput(raw={"stdout_lines": len(stdout.splitlines())})

    def reported_failure(self, parsed: ParsedOutput, result: CommandResult) -> bool:
        return bool(parsed.errors)

    # -- helpers --------------------------------------------------------------

    @staticmethod
    def _home(task: AgentTask) -> str:
        trial = re.sub(r"[^A-Za-z0-9_.-]", "_", task.trial_id)
        return f"/tmp/aicsbench-vibe-{trial}"

    def _output_dir(self, task: AgentTask) -> str:
        return f"{self._home(task)}/out"

    def _failed(self, task: AgentTask, message: str) -> AgentRunResult:
        now = datetime.now(timezone.utc)
        return AgentRunResult(
            exit_code=None,
            started_at=now,
            finished_at=now,
            command=self.redact(self.build_command(task), task),
            error=message,
        )


VIBE_CONFIG_ENV = "AICSBENCH_VIBE_CONFIG"
"""Env var carrying the generated ``config.toml`` for the one write command."""


def _anthropic_root(endpoint: EndpointConfig) -> str:
    """The API root for Vibe's Anthropic transport.

    Vibe appends ``/v1/messages`` to ``api_base`` itself. A base that already
    ends in ``/v1`` (the OpenAI-style convention) would become
    ``/v1/v1/messages``, so it is refused instead of producing a 404 on every
    request.
    """
    base = endpoint.base_url.rstrip("/")
    if base.endswith("/v1"):
        raise ConfigurationError(
            "vibe's anthropic api_style appends '/v1/messages' to api_base, so the "
            f"endpoint base_url must be the API root, not '{endpoint.base_url}'; use "
            "a separate endpoint entry without the trailing '/v1'"
        )
    return base
