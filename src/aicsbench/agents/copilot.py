"""GitHub Copilot CLI (``copilot``) adapter.

Checked against the official docs (Copilot CLI command reference, programmatic
reference, providers, and billing) and the pinned CLI itself on 2026-12-05:

* ``copilot -p <prompt> --output-format json`` emits JSONL events. The answer
  is in ``assistant.message.data.content`` and the run ends with a ``result``
  event carrying ``exitCode`` and premium-request/duration usage. Token counts
  are not in that stream.
* ``--usage-output-file <file>`` writes a session summary with per-model
  ``usage.inputTokens``, ``outputTokens``, ``cacheReadTokens``,
  ``cacheWriteTokens`` and ``reasoningTokens``. Copilot's ``inputTokens``
  includes cache reads and writes; the adapter keeps that "all input" meaning
  and records cache reads as ``cached_input_tokens``.
* ``--allow-all`` (``--yolo``) grants every tool, path and URL permission;
  ``--no-ask-user`` and ``--disable-builtin-mcps`` keep the run unattended and
  the standard tool set free of the built-in GitHub MCP servers.
* ``--reasoning-effort`` takes ``none|minimal|low|medium|high|xhigh|max``.
* Direct auth is a GitHub token with Copilot access in
  ``COPILOT_GITHUB_TOKEN`` (a fine-grained PAT with "Copilot Requests"), or
  ``GH_TOKEN``/``GITHUB_TOKEN``. The CLI's interactive login is not copied.
* Custom endpoint (BYOK): ``COPILOT_PROVIDER_BASE_URL``,
  ``COPILOT_PROVIDER_TYPE=openai``, ``COPILOT_PROVIDER_API_KEY_COMMAND`` and
  ``COPILOT_MODEL``, with ``COPILOT_OFFLINE=true`` so the CLI does not try to
  authenticate to GitHub first. The key's value is never placed in argv or
  files: the command reads the variable by name. Offline mode disables the
  CLI's web tools and GitHub MCP server, so endpoint runs use only the
  built-in coding tools. Checked against ``copilot help providers``,
  ``copilot help environment`` and a real run against a local
  OpenAI-compatible mock endpoint.
"""

from __future__ import annotations

import json
import re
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
from aicsbench.errors import ConfigurationError
from aicsbench.models.enums import AuthMode, MetricSource
from aicsbench.models.metrics import Metric, TokenUsage, UsageMetrics

_COPILOT_USAGE_KEYS = (
    "inputTokens",
    "outputTokens",
    "cacheReadTokens",
    "cacheWriteTokens",
    "reasoningTokens",
)


@register_agent
class CopilotAdapter(CliAgentAdapter):
    name = "copilot"
    display_name = "GitHub Copilot CLI"
    executable = "copilot"
    cli_version: ClassVar[str] = "1.0.125"

    def capabilities(self) -> AgentCapabilities:
        return AgentCapabilities(
            structured_output=True,
            reports_token_usage=True,
            reports_turns=True,
            reports_rate_limits=True,
            supports_reasoning_effort=True,
            supports_mcp=False,
            supported_auth_modes=(AuthMode.SUBSCRIPTION, AuthMode.API_KEY),
            token_accounting_scheme=None,
        )

    def image_layer(self) -> AgentImageLayer:
        return AgentImageLayer(
            agent=self.name,
            cli_version=self.cli_version,
            requires=["node"],
            install_commands=[
                f"npm install -g --no-audit --no-fund @github/copilot@{self.cli_version}"
            ],
            env={"COPILOT_AUTO_UPDATE": "false"},
        )

    def default_auth(self, mode: AuthMode) -> AgentAuthConfig:
        if mode is AuthMode.SUBSCRIPTION:
            return AgentAuthConfig(mode=mode, env=["COPILOT_GITHUB_TOKEN"])
        return AgentAuthConfig(mode=mode, env=["COPILOT_PROVIDER_API_KEY"])

    def get_version(self, runner: CommandRunner) -> str | None:
        """Copilot prints the version as a sentence (``1.0.121.``); drop the period."""
        version = super().get_version(runner)
        return version.rstrip(".,") if version else None

    def endpoint_auth(self, endpoint: EndpointConfig) -> AgentAuthConfig:
        """The gateway key travels under its own host variable name.

        The adapter points Copilot at it with ``COPILOT_PROVIDER_API_KEY_COMMAND``
        (``printenv <name>``), so the key never appears in argv or a config file.
        """
        return AgentAuthConfig(mode=AuthMode.API_KEY, env=[endpoint.api_key_env])

    def endpoint_env(self, task: AgentTask) -> dict[str, str]:
        if task.endpoint is None:
            return {}
        endpoint = task.endpoint
        env = {
            # Without offline mode the CLI still resolves GitHub credentials
            # before it considers the BYOK provider, and a fresh trial
            # container has none. The provider endpoint is still reachable.
            "COPILOT_OFFLINE": "true",
            "COPILOT_PROVIDER_BASE_URL": endpoint.base_url,
            "COPILOT_PROVIDER_TYPE": "openai",
            "COPILOT_PROVIDER_WIRE_API": "completions",
            "COPILOT_PROVIDER_API_KEY_COMMAND": f"printenv {endpoint.api_key_env}",
        }
        if task.opencode_go_headers:
            env["COPILOT_PROVIDER_HEADERS"] = f"x-opencode-session: {task.trial_id}"
        if task.model:
            env["COPILOT_MODEL"] = task.model
        return env

    def build_command(self, task: AgentTask) -> list[str]:
        if task.endpoint is not None and not task.model:
            raise ConfigurationError(
                "copilot needs an explicit model with a custom endpoint; "
                "set model in the agent selection"
            )
        if task.endpoint is None and task.auth_mode is AuthMode.API_KEY:
            raise ConfigurationError(
                "copilot API-key mode is for a custom endpoint (BYOK); add an "
                "endpoint or use subscription auth with COPILOT_GITHUB_TOKEN"
            )
        cmd = [
            self.executable,
            "--output-format",
            "json",
            "--allow-all",
            "--no-ask-user",
            "--no-auto-update",
            "--disable-builtin-mcps",
            "--usage-output-file",
            self._usage_path(task),
        ]
        if task.model:
            cmd += ["--model", task.model]
        if task.reasoning_effort:
            cmd += ["--reasoning-effort", task.reasoning_effort]
        return [*cmd, "-p", task.prompt]

    def validate_options(self, options: dict[str, Any]) -> None:
        if options:
            raise ValueError(f"copilot takes no options, got {sorted(options)}")

    # -- execution ------------------------------------------------------------

    def run(self, task: AgentTask, runner: CommandRunner) -> AgentRunResult:
        """Run Copilot, then read the usage summary it wrote in the container."""
        path = self._usage_path(task)
        # Repair attempts reuse the same container and trial id. Drop any summary
        # a previous attempt left behind, so this attempt can only report usage it
        # wrote itself. If the removal fails, the file cannot be trusted: report
        # no usage rather than risk counting a previous attempt's totals again.
        cleanup = runner.run(["rm", "-f", path], timeout_seconds=30)
        result = super().run(task, runner)
        if not cleanup.ok:
            result.raw["usage_file_error"] = "could not remove the previous usage file"
            return result
        usage = self._read_usage_file(runner, path)
        if usage is not None:
            result.raw["usage_file"] = usage
            result.usage, result.reported_model = self.parse_usage(result.raw)
        return result

    def _read_usage_file(self, runner: CommandRunner, path: str) -> dict[str, Any] | None:
        res = runner.run(["cat", path], timeout_seconds=30)
        if not res.ok or not res.stdout.strip():
            return None
        try:
            value = json.loads(res.stdout)
        except json.JSONDecodeError:
            return None
        return value if isinstance(value, dict) else None

    @staticmethod
    def _usage_path(task: AgentTask) -> str:
        trial = re.sub(r"[^A-Za-z0-9_.-]", "_", task.trial_id)
        return f"/tmp/aicsbench-copilot-{trial}.json"

    # -- output ---------------------------------------------------------------

    def parse_output(self, stdout: str) -> ParsedOutput:
        raw: dict[str, Any] = {
            "session_id": None,
            "copilot_version": None,
            "selected_model": None,
            "assistant_messages": [],
            "assistant_usage": [],
            "warnings": [],
            "errors": [],
            "result": None,
            "final_message": None,
        }
        errors: list[str] = []
        result: dict[str, Any] | None = None
        for event in json_lines(stdout):
            kind = event.get("type")
            data = event.get("data") if isinstance(event.get("data"), dict) else {}
            assert isinstance(data, dict)
            if kind == "session.start":
                raw["session_id"] = data.get("sessionId")
                raw["copilot_version"] = data.get("copilotVersion")
                raw["selected_model"] = data.get("selectedModel")
            elif kind == "assistant.message":
                entry: dict[str, Any] = {
                    "model": data.get("model"),
                    "content": data.get("content"),
                    "output_tokens": data.get("outputTokens"),
                }
                raw["assistant_messages"].append(entry)
                if isinstance(data.get("content"), str):
                    raw["final_message"] = data["content"]
            elif kind == "assistant.usage" and isinstance(data.get("usage"), dict):
                raw["assistant_usage"].append(data["usage"])
            elif kind in {"session.error", "model.call_failure"}:
                text = data.get("message") or data.get("error")
                if text:
                    errors.append(str(text))
            elif kind == "session.warning":
                warning = data.get("message")
                if warning:
                    raw["warnings"].append(str(warning))
            elif kind == "result":
                result = event
        if result is not None:
            raw["result"] = result
            raw["session_id"] = result.get("sessionId") or raw["session_id"]
            error = result.get("error")
            if isinstance(error, str) and error:
                errors.append(error)
            exit_code = int_or_none(result.get("exitCode"))
            if exit_code not in (None, 0) and not errors:
                errors.append(f"copilot exited with code {exit_code}")
        raw["errors"] = errors
        return ParsedOutput(raw=raw, errors=errors)

    def reported_failure(self, parsed: ParsedOutput, result: CommandResult) -> bool:
        return bool(parsed.errors)

    def parse_usage(self, raw: dict[str, Any]) -> tuple[UsageMetrics, Metric[str]]:
        usage_file = raw.get("usage_file")
        model_metrics = usage_file.get("modelMetrics") if isinstance(usage_file, dict) else None
        models: list[str] = []
        totals = {key: 0 for key in _COPILOT_USAGE_KEYS}
        seen = {key: False for key in _COPILOT_USAGE_KEYS}
        requests = 0
        seen_requests = False
        if isinstance(model_metrics, dict) and model_metrics:
            models = sorted(str(name) for name in model_metrics)
            for entry in model_metrics.values():
                if not isinstance(entry, dict):
                    continue
                usage = entry.get("usage") if isinstance(entry.get("usage"), dict) else {}
                assert isinstance(usage, dict)
                for key in _COPILOT_USAGE_KEYS:
                    value = int_or_none(usage.get(key))
                    if value is not None:
                        totals[key] += value
                        seen[key] = True
                request = entry.get("requests") if isinstance(entry.get("requests"), dict) else {}
                assert isinstance(request, dict)
                count = int_or_none(request.get("count"))
                if count is not None:
                    requests += count
                    seen_requests = True
        else:
            # Some CLI builds emit assistant.usage events in the stream even
            # though the terminal result does not. Use them when present.
            for entry in raw.get("assistant_usage") or []:
                if not isinstance(entry, dict):
                    continue
                for key in _COPILOT_USAGE_KEYS:
                    value = int_or_none(entry.get(key))
                    if value is not None:
                        totals[key] += value
                        seen[key] = True

        result = raw.get("result")
        failed = isinstance(result, dict) and int_or_none(result.get("exitCode")) not in (None, 0)
        if failed and not any(totals[key] for key in _COPILOT_USAGE_KEYS):
            # An early failure can leave a zeroed per-model entry behind; that
            # is "not measured", not a real zero-token run.
            seen = {key: False for key in _COPILOT_USAGE_KEYS}

        def metric(key: str, note: str | None = None) -> Metric[int]:
            return token_metric(totals[key] if seen[key] else None, note)

        inputs = totals["inputTokens"] if seen["inputTokens"] else None
        outputs = totals["outputTokens"] if seen["outputTokens"] else None
        tokens = TokenUsage(
            accounting_scheme=None,
            input_tokens=metric("inputTokens", "includes cache reads and writes"),
            cached_input_tokens=metric("cacheReadTokens"),
            output_tokens=metric("outputTokens"),
            reasoning_tokens=metric("reasoningTokens"),
            total_tokens=token_metric(
                None if inputs is None or outputs is None else inputs + outputs
            ),
        )
        usage = UsageMetrics(
            tokens=tokens,
            cost=Metric[float].unavailable(
                "copilot reports AI credits (nano-AIU), not USD; the raw usage file is kept",
                unit="USD",
            ),
            turns=(
                Metric[int].of(requests, MetricSource.AGENT_REPORTED, note="model calls")
                if seen_requests
                else Metric[int].unavailable("not reported by the agent")
            ),
        )
        if len(models) == 1:
            model = Metric[str].of(models[0], MetricSource.AGENT_REPORTED)
        elif models:
            model = Metric[str].unavailable(
                "multiple models ran (main agent and subagents): " + ", ".join(models)
            )
        else:
            model = Metric[str].unavailable("the usage file reports no model")
        return usage, model
