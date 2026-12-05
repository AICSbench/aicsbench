"""Kilo CLI (``kilo``) adapter.

Kilo CLI is a fork of OpenCode, and its ``run`` command keeps OpenCode's JSON
event stream. Checked against the official Kilo CLI docs and the pinned CLI
itself on 2026-12-05:

* ``kilo run --format json --auto`` prints JSONL events. ``step_finish``
  events carry ``part.tokens`` (``input``, ``output``, ``reasoning``,
  ``cache.read``, ``cache.write``) and ``part.cost``; ``error`` events carry
  ``error.name`` and ``error.data.message``.
* ``--auto`` auto-approves permissions that are not explicitly denied.
  ``--pure`` disables external plugins, so the standard tool set is the
  built-in one.
* Models are ``provider/model``; ``--variant`` is the provider's reasoning
  effort (for example ``minimal``, ``low``, ``medium``, ``high`` or ``max``).
* Subscription auth: ``~/.local/share/kilo/auth.json`` from ``kilo auth
  login``. API auth: ``KILO_API_KEY`` for Kilo Gateway.
* Custom endpoint: a provider entry registered under the internal ID ``bench``
  with ``options.baseURL`` and ``options.apiKey: "{env:<name>}"``, delivered as
  ``KILO_CONFIG_CONTENT``. Kilo loads that inline config after file-based
  sources and treats it as trusted, so the key's variable name (never its
  value) is all the config carries. ``KILO_DISABLE_PROJECT_CONFIG=1`` keeps a
  workspace ``kilo.json``/``.kilo`` config from changing the provider or
  permissions. The command's model prefix is rewritten to the internal ID; the
  recorded comparison label stays ``endpoint.provider``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, ClassVar

from aicsbench.agents.base import AgentCapabilities, AgentTask
from aicsbench.agents.cli import (
    AGENT_HOME,
    CliAgentAdapter,
    ParsedOutput,
    json_lines,
    token_metric,
)
from aicsbench.agents.registry import register_agent
from aicsbench.config.auth import AgentAuthConfig, CredentialFile
from aicsbench.config.experiment import EndpointConfig
from aicsbench.environment.base import AgentImageLayer
from aicsbench.errors import ConfigurationError
from aicsbench.models.enums import AuthMode, MetricSource
from aicsbench.models.metrics import Metric, TokenUsage, UsageMetrics

KILO_PROVIDER_ID = "bench"
"""Internal provider ID the generated config registers for a custom endpoint."""

KILO_CONFIG_CONTENT = "KILO_CONFIG_CONTENT"
"""Env var carrying the generated provider config as inline JSON.

Kilo merges it after every file-based source and treats it as trusted, so the
generated ``baseURL`` and API-key variable cannot be overridden by a workspace
config.
"""

_KILO_EFFORTS = ("minimal", "low", "medium", "high", "max")
"""Reasoning efforts the generated config declares for an endpoint model.

Kilo passes a variant's options to the provider's SDK; these are the common
OpenAI-compatible reasoning levels. A level outside this set is rejected
before the trial starts instead of being silently dropped.
"""

_OPTIONS: set[str] = set()


@register_agent
class KiloAdapter(CliAgentAdapter):
    name = "kilo"
    display_name = "Kilo CLI"
    executable = "kilo"
    cli_version: ClassVar[str] = "7.8.40"

    def capabilities(self) -> AgentCapabilities:
        return AgentCapabilities(
            structured_output=True,
            reports_token_usage=True,
            reports_cost=True,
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
                f"npm install -g --no-audit --no-fund @kilocode/cli@{self.cli_version}"
            ],
            env={
                "KILO_DISABLE_AUTOUPDATE": "1",
                # The benchmark workspace is generated code, not harness
                # configuration. Inline endpoint config still loads.
                "KILO_DISABLE_PROJECT_CONFIG": "1",
            },
        )

    def default_auth(self, mode: AuthMode) -> AgentAuthConfig:
        if mode is AuthMode.SUBSCRIPTION:
            return AgentAuthConfig(
                mode=mode,
                files=[
                    CredentialFile(
                        source=Path("~/.local/share/kilo/auth.json"),
                        target=f"{AGENT_HOME}/.local/share/kilo/auth.json",
                    )
                ],
            )
        return AgentAuthConfig(mode=mode, env=["KILO_API_KEY"])

    def endpoint_auth(self, endpoint: EndpointConfig) -> AgentAuthConfig:
        """The gateway key is passed in by name; the generated config reads it."""
        return AgentAuthConfig(mode=AuthMode.API_KEY, env=[endpoint.api_key_env])

    def endpoint_env(self, task: AgentTask) -> dict[str, str]:
        if task.endpoint is None:
            return {}
        return {KILO_CONFIG_CONTENT: json.dumps(self.provider_config(task))}

    def provider_config(self, task: AgentTask) -> dict[str, Any]:
        """The generated Kilo provider entry for a custom endpoint."""
        endpoint = task.endpoint
        assert endpoint is not None
        provider, separator, model = (task.model or "").partition("/")
        if not separator or provider != endpoint.provider:
            raise ConfigurationError(
                f"kilo model {task.model!r} must be "
                f"'{endpoint.provider}/<model>' to run through the "
                f"'{endpoint.provider}' endpoint"
            )
        if task.reasoning_effort and task.reasoning_effort not in _KILO_EFFORTS:
            raise ConfigurationError(
                f"kilo supports reasoning efforts {', '.join(_KILO_EFFORTS)} "
                f"for a custom endpoint, not {task.reasoning_effort!r}"
            )
        entry: dict[str, Any] = {
            "npm": "@ai-sdk/openai-compatible",
            "name": endpoint.provider,
            "options": {
                "baseURL": endpoint.base_url,
                "apiKey": f"{{env:{endpoint.api_key_env}}}",
            },
            # Models must be declared for a custom provider. Declare the
            # reasoning variants so --variant has something to select.
            "models": {
                model: {
                    "name": model,
                    "reasoning": True,
                    "tool_call": True,
                    "variants": {effort: {"reasoningEffort": effort} for effort in _KILO_EFFORTS},
                }
            },
        }
        return {"$schema": "app.kilo.ai/config.json", "provider": {KILO_PROVIDER_ID: entry}}

    def build_command(self, task: AgentTask) -> list[str]:
        if task.endpoint is not None:
            if not task.model:
                raise ConfigurationError(
                    "kilo needs an explicit model with a custom endpoint; "
                    "set model to '<provider>/<model>'"
                )
            if task.reasoning_effort and task.reasoning_effort not in _KILO_EFFORTS:
                raise ConfigurationError(
                    f"kilo supports reasoning efforts {', '.join(_KILO_EFFORTS)} "
                    f"for a custom endpoint, not {task.reasoning_effort!r}"
                )
        cmd = [self.executable, "run", "--format", "json", "--auto", "--pure"]
        if task.model:
            cmd += ["--model", self.command_model(task)]
        if task.reasoning_effort:
            cmd += ["--variant", task.reasoning_effort]
        return [*cmd, "--", task.prompt]

    def command_model(self, task: AgentTask) -> str:
        """The model ID for ``--model``: the request as-is, or the internal provider."""
        if task.endpoint is None or not task.model:
            return task.model or ""
        provider, separator, model = task.model.partition("/")
        if not separator or not model or provider != task.endpoint.provider:
            raise ConfigurationError(
                f"kilo model {task.model!r} must be "
                f"'{task.endpoint.provider}/<model>' to run through the "
                f"'{task.endpoint.provider}' endpoint"
            )
        return f"{KILO_PROVIDER_ID}/{model}"

    def validate_options(self, options: dict[str, Any]) -> None:
        unknown = set(options) - _OPTIONS
        if unknown:
            raise ValueError(f"unknown kilo options {sorted(unknown)}; known: {sorted(_OPTIONS)}")

    # -- output ---------------------------------------------------------------

    def parse_output(self, stdout: str) -> ParsedOutput:
        steps: list[dict[str, Any]] = []
        errors: list[str] = []
        session_id = None
        final_message = None
        tool_calls = 0
        for event in json_lines(stdout):
            session_id = session_id or event.get("sessionID")
            kind = event.get("type")
            part = event.get("part") if isinstance(event.get("part"), dict) else {}
            assert isinstance(part, dict)
            if kind == "step_finish":
                steps.append({"tokens": part.get("tokens"), "cost": part.get("cost")})
            elif kind == "error":
                errors.append(_error_message(event.get("error")))
            elif kind == "text" and isinstance(part.get("text"), str):
                final_message = part["text"]
            elif kind == "tool_use":
                tool_calls += 1
        raw = {
            "session_id": session_id,
            "steps": steps,
            "tool_calls": tool_calls,
            "final_message": final_message,
            "errors": errors,
        }
        return ParsedOutput(raw=raw, errors=errors)

    def parse_usage(self, raw: dict[str, Any]) -> tuple[UsageMetrics, Metric[str]]:
        steps = [s for s in raw.get("steps") or [] if isinstance(s, dict)]
        sums: dict[str, int] = {}
        seen: set[str] = set()
        cost = 0.0
        has_cost = False
        for step in steps:
            tokens = step.get("tokens") if isinstance(step.get("tokens"), dict) else {}
            assert isinstance(tokens, dict)
            cache = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}
            assert isinstance(cache, dict)
            for key, value in (
                ("input", tokens.get("input")),
                ("output", tokens.get("output")),
                ("reasoning", tokens.get("reasoning")),
                ("cache_read", cache.get("read")),
                ("cache_write", cache.get("write")),
            ):
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    sums[key] = sums.get(key, 0) + int(value)
                    seen.add(key)
            if isinstance(step.get("cost"), (int, float)) and not isinstance(step["cost"], bool):
                cost += float(step["cost"])
                has_cost = True

        def get(key: str) -> int | None:
            return sums[key] if key in seen else None

        fresh, out = get("input"), get("output")
        read, written = get("cache_read"), get("cache_write") or 0
        # Kilo reports cache reads/writes outside input; normalise like OpenCode.
        total_in = None if fresh is None else fresh + written + (read or 0)
        tokens_metrics = TokenUsage(
            accounting_scheme=None,
            input_tokens=token_metric(total_in, "input + cache writes + cache reads"),
            cached_input_tokens=token_metric(read),
            output_tokens=token_metric(out),
            reasoning_tokens=token_metric(get("reasoning")),
            total_tokens=token_metric(None if total_in is None or out is None else total_in + out),
        )
        usage = UsageMetrics(
            tokens=tokens_metrics,
            cost=(
                Metric[float].of(cost, MetricSource.AGENT_REPORTED, unit="USD")
                if has_cost
                else Metric[float].unavailable("not reported by the agent", unit="USD")
            ),
            turns=(
                Metric[int].of(len(steps), MetricSource.AGENT_REPORTED, note="model steps")
                if steps
                else Metric[int].unavailable("not reported by the agent")
            ),
        )
        return usage, Metric[str].unavailable("kilo does not report the model used")


def _error_message(error: Any) -> str:
    if not isinstance(error, dict):
        return str(error)
    data = error.get("data")
    if isinstance(data, dict) and data.get("message"):
        status = data.get("statusCode")
        return f"{data['message']} (HTTP {status})" if status else str(data["message"])
    return str(error.get("name") or error)
