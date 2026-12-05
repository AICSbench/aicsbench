"""Cursor CLI (``agent``) adapter.

Checked against the official Cursor CLI docs (installation, headless mode,
parameters, authentication, output format) and the pinned CLI itself on
2026-12-05:

* ``agent --print --output-format stream-json`` emits JSONL events: a
  ``system``/``init`` event with the selected model, ``assistant`` messages,
  ``tool_call`` start/completion events and a terminal ``result``. The pinned
  build also emits ``usage``/``model_call`` events with per-call token counts;
  the adapter sums them when present and reports tokens unavailable otherwise.
* ``--force`` (``--yolo``) runs every action without approval,
  ``--trust`` trusts the workspace and ``--sandbox disabled`` avoids a nested
  sandbox inside the trial container.
* ``--model`` selects from Cursor's catalog. There is no separate reasoning
  flag: Cursor expresses it as a parameterized model such as
  ``model[effort=high]``, so the adapter rejects ``reasoning_effort`` rather
  than silently ignoring it.
* Auth is the official ``CURSOR_API_KEY`` user API key. The adapter does not
  copy the interactive ``agent login`` credential store; that store is not
  documented for unattended containers. Subscription auth is therefore
  rejected at preflight.
* Cursor CLI does not document an OpenAI-compatible gateway for its native
  agent protocol. ``--endpoint`` changes Cursor's own backend, and
  ``CURSOR_API_KEY`` must be a Cursor key, so this adapter rejects custom
  endpoints instead of claiming one-key parity with the gateway harnesses.
"""

from __future__ import annotations

from typing import Any, ClassVar

from aicsbench.agents.base import AgentCapabilities, AgentTask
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
from aicsbench.environment.base import AgentImageLayer, CommandResult
from aicsbench.errors import ConfigurationError
from aicsbench.models.enums import AuthMode, MetricSource
from aicsbench.models.metrics import Metric, TokenUsage, UsageMetrics

_CURSOR_VERSION = "2026.12.04-3564be9"
_CURSOR_USAGE_KEYS = (
    "inputTokens",
    "outputTokens",
    "cacheReadTokens",
    "cacheWriteTokens",
    "reasoningTokens",
)


def _install_command() -> str:
    """The Dockerfile RUN line that installs the pinned Cursor CLI package."""
    version = _CURSOR_VERSION
    install_dir = f"/opt/cursor-agent/{version}"
    url = f"https://downloads.cursor.com/lab/{version}/linux/${{arch}}/agent-cli-package.tar.gz"
    return " ".join(
        [
            "set -eu;",
            'case "$(uname -m)" in',
            "x86_64|amd64) arch=x64;;",
            "aarch64|arm64) arch=arm64;;",
            '*) echo "cursor: unsupported architecture $(uname -m); '
            'supported: x86_64, aarch64" >&2; exit 1;;',
            "esac;",
            f"mkdir -p {install_dir};",
            f"curl -fsSL --retry 3 --connect-timeout 20 --max-time 900 -o "
            f'/tmp/cursor-agent.tar.gz "{url}";',
            f"tar --strip-components=1 -xzf /tmp/cursor-agent.tar.gz -C {install_dir};",
            f"chmod -R a+rX {install_dir};",
            f"ln -sf {install_dir}/cursor-agent /usr/local/bin/agent;",
            f"ln -sf {install_dir}/cursor-agent /usr/local/bin/cursor-agent;",
            "rm -f /tmp/cursor-agent.tar.gz;",
            "agent --version",
        ]
    )


@register_agent
class CursorAdapter(CliAgentAdapter):
    name = "cursor"
    display_name = "Cursor CLI"
    executable = "agent"
    cli_version: ClassVar[str] = _CURSOR_VERSION

    def capabilities(self) -> AgentCapabilities:
        return AgentCapabilities(
            structured_output=True,
            reports_token_usage=True,
            reports_turns=True,
            reports_rate_limits=True,
            supports_reasoning_effort=False,
            supports_mcp=False,
            supported_auth_modes=(AuthMode.API_KEY,),
            token_accounting_scheme=None,
        )

    def image_layer(self) -> AgentImageLayer:
        return AgentImageLayer(
            agent=self.name,
            cli_version=self.cli_version,
            install_commands=[_install_command()],
        )

    def default_auth(self, mode: AuthMode) -> AgentAuthConfig:
        if mode is AuthMode.SUBSCRIPTION:
            raise ConfigurationError(
                "cursor is API-key only: set CURSOR_API_KEY to a Cursor user API key; "
                "the interactive 'agent login' credential store is not documented for "
                "unattended containers"
            )
        return AgentAuthConfig(mode=mode, env=["CURSOR_API_KEY"])

    def endpoint_auth(self, endpoint: EndpointConfig) -> AgentAuthConfig:
        raise ConfigurationError(
            "cursor does not support custom model endpoints: its CLI speaks Cursor's "
            "native agent protocol and CURSOR_API_KEY must be a Cursor key"
        )

    def build_command(self, task: AgentTask) -> list[str]:
        if task.endpoint is not None:
            raise ConfigurationError(
                "cursor does not support custom model endpoints: use Cursor's model "
                "catalog with CURSOR_API_KEY"
            )
        if task.reasoning_effort:
            raise ConfigurationError(
                "cursor takes reasoning effort in a parameterized --model "
                "(for example 'model[effort=high]'), not as a separate option"
            )
        cmd = [
            self.executable,
            "--print",
            "--output-format",
            "stream-json",
            "--force",
            "--trust",
            "--sandbox",
            "disabled",
            "--workspace",
            task.workdir,
        ]
        if task.model:
            cmd += ["--model", task.model]
        return [*cmd, "--", task.prompt]

    def validate_options(self, options: dict[str, Any]) -> None:
        if options:
            raise ValueError(f"cursor takes no options, got {sorted(options)}")

    # -- output ---------------------------------------------------------------

    def parse_output(self, stdout: str) -> ParsedOutput:
        raw: dict[str, Any] = {
            "session_id": None,
            "model": None,
            "usage_events": [],
            "tool_calls": 0,
            "final_message": None,
            "result": None,
            "errors": [],
        }
        errors: list[str] = []
        result: dict[str, Any] | None = None
        for event in json_lines(stdout):
            kind = event.get("type")
            raw["session_id"] = event.get("session_id") or raw["session_id"]
            if kind == "system" and event.get("subtype") == "init":
                raw["model"] = event.get("model")
            elif kind == "assistant":
                message = event.get("message")
                if isinstance(message, dict):
                    for block in message.get("content") or []:
                        if isinstance(block, dict) and block.get("type") == "text":
                            raw["final_message"] = block.get("text")
            elif kind == "usage" and event.get("subtype") == "model_call":
                usage = event.get("usage")
                if isinstance(usage, dict):
                    raw["usage_events"].append(usage)
            elif kind == "tool_call" and event.get("subtype") == "started":
                raw["tool_calls"] += 1
            elif kind == "error":
                message = event.get("message") or event.get("error")
                if message:
                    errors.append(str(message))
            elif kind == "result":
                result = event
        if result is not None:
            raw["result"] = result
            raw["session_id"] = result.get("session_id") or raw["session_id"]
            if result.get("is_error") or str(result.get("subtype", "")).startswith("error"):
                message = result.get("result") or result.get("subtype") or "error"
                errors.append(str(message))
        raw["errors"] = errors
        return ParsedOutput(raw=raw, errors=errors)

    def reported_failure(self, parsed: ParsedOutput, result: CommandResult) -> bool:
        return bool(parsed.errors)

    def parse_usage(self, raw: dict[str, Any]) -> tuple[UsageMetrics, Metric[str]]:
        events = [e for e in raw.get("usage_events") or [] if isinstance(e, dict)]
        totals = {key: 0 for key in _CURSOR_USAGE_KEYS}
        seen = {key: False for key in _CURSOR_USAGE_KEYS}
        for event in events:
            for key in _CURSOR_USAGE_KEYS:
                value = int_or_none(event.get(key))
                if value is not None:
                    totals[key] += value
                    seen[key] = True

        def metric(key: str, note: str | None = None) -> Metric[int]:
            return token_metric(totals[key] if seen[key] else None, note)

        inputs = totals["inputTokens"] if seen["inputTokens"] else None
        outputs = totals["outputTokens"] if seen["outputTokens"] else None
        # The pinned CLI emits inputTokens as max(inputTokens - cacheReadTokens
        # - cacheWriteTokens, 0) before writing the usage event, so it is
        # uncached input. Add both cache buckets back to keep the platform's
        # "all input tokens, of which cached" meaning.
        written = totals["cacheWriteTokens"] if seen["cacheWriteTokens"] else 0
        read = totals["cacheReadTokens"] if seen["cacheReadTokens"] else 0
        total_in = None if inputs is None else inputs + written + read
        tokens = TokenUsage(
            accounting_scheme=None,
            input_tokens=token_metric(total_in, "input + cache writes + cache reads"),
            cached_input_tokens=metric("cacheReadTokens"),
            output_tokens=metric("outputTokens"),
            reasoning_tokens=metric("reasoningTokens"),
            total_tokens=token_metric(
                None if total_in is None or outputs is None else total_in + outputs
            ),
        )
        usage = UsageMetrics(
            tokens=tokens,
            cost=Metric[float].unavailable(
                "cursor does not report USD cost in stream-json", unit="USD"
            ),
            turns=(
                Metric[int].of(len(events), MetricSource.AGENT_REPORTED, note="model calls")
                if events
                else Metric[int].unavailable("not reported by the agent")
            ),
        )
        model = raw.get("model")
        reported = (
            Metric[str].of(
                str(model),
                MetricSource.AGENT_REPORTED,
                note="selected model reported at session start",
            )
            if isinstance(model, str) and model
            else Metric[str].unavailable("cursor does not report the model used")
        )
        return usage, reported
