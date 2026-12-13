"""MiMo Code's headless Chat Completions adapter."""

import json
from typing import Any

from aicsbench.agents.base import AgentCapabilities, AgentTask
from aicsbench.agents.cli import (
    CliAgentAdapter,
    ParsedOutput,
    int_or_none,
    json_lines,
    token_metric,
)
from aicsbench.agents.opencode import _error_message
from aicsbench.agents.registry import register_agent
from aicsbench.config.auth import AgentAuthConfig
from aicsbench.environment.base import AgentImageLayer, CommandResult
from aicsbench.errors import ConfigurationError
from aicsbench.models.enums import AuthMode, MetricSource
from aicsbench.models.metrics import Metric, TokenUsage, UsageMetrics

_CONFIG = "MIMOCODE_CONFIG_CONTENT"
_EFFORTS = ("low", "medium", "high")
_ENV = {
    "MIMOCODE_DISABLE_AUTOUPDATE": "1",
    "MIMOCODE_ENABLE_ANALYSIS": "false",
    "MIMOCODE_DISABLE_MODELS_FETCH": "1",
    "MIMOCODE_DISABLE_PROVIDER_ENV": "1",
    "MIMOCODE_DISABLE_PROJECT_CONFIG": "1",
}


@register_agent
class MimoAdapter(CliAgentAdapter):
    name = executable = "mimo"
    display_name = "MiMo Code"
    cli_version = "0.1.18"

    def capabilities(self) -> AgentCapabilities:
        return AgentCapabilities(
            structured_output=True,
            reports_token_usage=True,
            reports_turns=True,
            reports_rate_limits=True,
            supports_reasoning_effort=True,
            supported_auth_modes=(AuthMode.API_KEY,),
        )

    def image_layer(self) -> AgentImageLayer:
        return AgentImageLayer(
            agent=self.name,
            cli_version=self.cli_version,
            requires=["node"],
            install_commands=[
                f"npm install -g --no-audit --no-fund @mimo-ai/cli@{self.cli_version}"
            ],
            env=_ENV,
        )

    def default_auth(self, mode: AuthMode) -> AgentAuthConfig:
        if mode is not AuthMode.API_KEY:
            raise ConfigurationError("mimo requires a custom API-key endpoint in a trial")
        return AgentAuthConfig(mode=mode, env=["XIAOMI_API_KEY"])

    def endpoint_env(self, task: AgentTask) -> dict[str, str]:
        endpoint = task.endpoint
        if endpoint is None or not task.model:
            raise ConfigurationError("mimo needs a custom endpoint and an explicit model")
        if endpoint.api_key_env in {*_ENV, _CONFIG, "MIMOCODE_HOME"}:
            raise ConfigurationError(
                f"mimo reserves {endpoint.api_key_env}; use another key variable"
            )
        model = task.model.removeprefix(f"{endpoint.provider}/")
        return {
            _CONFIG: json.dumps(
                {
                    "provider": {
                        "bench": {
                            "npm": "@ai-sdk/openai-compatible",
                            "name": endpoint.provider,
                            "options": {
                                "baseURL": endpoint.base_url,
                                "apiKey": f"{{env:{endpoint.api_key_env}}}",
                            },
                            "models": {
                                model: {
                                    "reasoning": True,
                                    "variants": {
                                        effort: {"reasoningEffort": effort} for effort in _EFFORTS
                                    },
                                    "headers": task.opencode_go_headers,
                                }
                            },
                        }
                    }
                }
            )
        }

    def build_command(self, task: AgentTask) -> list[str]:
        endpoint = task.endpoint
        if endpoint is None or not task.model:
            raise ConfigurationError("mimo needs a custom endpoint and an explicit model")
        model = task.model.removeprefix(f"{endpoint.provider}/")
        command = [
            "mimo",
            "run",
            "--format",
            "json",
            "--dangerously-skip-permissions",
            "--pure",
            "--dir",
            task.workdir,
            "--model",
            f"bench/{model}",
        ]
        if task.reasoning_effort:
            if task.reasoning_effort not in _EFFORTS:
                raise ConfigurationError(f"mimo supports reasoning efforts {', '.join(_EFFORTS)}")
            command += ["--variant", task.reasoning_effort]
        return [
            "sh",
            "-c",
            "set -eu; MIMOCODE_HOME=$(mktemp -d); export MIMOCODE_HOME; "
            'trap \'rm -rf "$MIMOCODE_HOME"\' EXIT; "$@"',
            "sh",
            *command,
            "--",
            task.prompt,
        ]

    def parse_output(self, stdout: str) -> ParsedOutput:
        events = list(json_lines(stdout))
        errors = [_error_message(e.get("error")) for e in events if e.get("type") == "error"]
        if not errors and not any(e.get("type") == "step_finish" for e in events):
            errors.append("mimo did not report a completed model step")
        return ParsedOutput({"events": events}, errors)

    def reported_failure(self, parsed: ParsedOutput, result: CommandResult) -> bool:
        return bool(parsed.errors)

    def parse_usage(self, raw: dict[str, Any]) -> tuple[UsageMetrics, Metric[str]]:
        steps = [
            e["part"]
            for e in raw.get("events", [])
            if e.get("type") == "step_finish" and isinstance(e.get("part"), dict)
        ]
        totals: dict[str, int] = {}
        for step in steps:
            tokens = step.get("tokens")
            if not isinstance(tokens, dict):
                continue
            cache = tokens.get("cache")
            if not isinstance(cache, dict):
                cache = {}
            for key, value in (
                ("input", tokens.get("input")),
                ("output", tokens.get("output")),
                ("reasoning", tokens.get("reasoning")),
                ("total", tokens.get("total")),
                ("read", cache.get("read")),
                ("write", cache.get("write")),
            ):
                count = int_or_none(value)
                if count is not None:
                    totals[key] = totals.get(key, 0) + count
        fresh = totals.get("input")
        output = totals.get("output")
        return UsageMetrics(
            tokens=TokenUsage(
                input_tokens=token_metric(
                    None
                    if fresh is None
                    else fresh + totals.get("read", 0) + totals.get("write", 0)
                ),
                cached_input_tokens=token_metric(totals.get("read")),
                output_tokens=token_metric(
                    None if output is None else output + totals.get("reasoning", 0)
                ),
                reasoning_tokens=token_metric(totals.get("reasoning")),
                total_tokens=token_metric(totals.get("total")),
            ),
            cost=Metric[float].unavailable("MiMo Code does not report gateway charges", unit="USD"),
            turns=Metric[int].of(len(steps), MetricSource.AGENT_REPORTED, note="model steps")
            if steps
            else Metric[int].unavailable("not reported by MiMo Code"),
        ), Metric[str].unavailable("not reported by MiMo Code")
