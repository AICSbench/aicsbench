"""jcode's headless Chat Completions adapter."""

import json
from typing import Any

from aicsbench.agents.base import AgentCapabilities, AgentTask
from aicsbench.agents.cli import ParsedOutput, int_or_none, token_metric
from aicsbench.agents.gateway import _GatewayCLI
from aicsbench.agents.registry import register_agent
from aicsbench.environment.base import AgentImageLayer
from aicsbench.errors import ConfigurationError
from aicsbench.models.enums import MetricSource
from aicsbench.models.metrics import Metric, TokenUsage, UsageMetrics


@register_agent
class JcodeAdapter(_GatewayCLI):
    name = executable = display_name = "jcode"
    cli_version = "1.12.0"
    key_env = "OPENCODE_GO_API_KEY"
    config_home_env = "JCODE_HOME"
    config_path = "config.toml"

    def capabilities(self) -> AgentCapabilities:
        return (
            super()
            .capabilities()
            .model_copy(
                update={
                    "reports_token_usage": True,
                    "supports_reasoning_effort": True,
                }
            )
        )

    def image_layer(self) -> AgentImageLayer:
        return AgentImageLayer(
            agent=self.name,
            cli_version=self.cli_version,
            env={"JCODE_NO_TELEMETRY": "1"},
            install_commands=[
                'set -e; arch=$(uname -m); case "$arch" in x86_64|aarch64) ;; '
                '*) echo "jcode: unsupported architecture $arch" >&2; exit 1 ;; esac; '
                'asset="jcode-linux-$arch"; mkdir -p /opt/jcode; '
                f"curl -fsSL https://github.com/1jehuang/jcode/releases/download/v{self.cli_version}/"
                '"$asset.tar.gz" -o /tmp/jcode.tar.gz; '
                "tar -xzf /tmp/jcode.tar.gz -C /opt/jcode; rm /tmp/jcode.tar.gz; "
                'ln -s "/opt/jcode/$asset" /usr/local/bin/jcode; jcode --version'
            ],
        )

    def route(self, task: AgentTask) -> tuple[str, str, str, str]:
        if task.endpoint is None:
            raise ConfigurationError("jcode needs a custom API-key endpoint in a trial")
        url, key, model, wire = super().route(task)
        if key in {"AICSBENCH_AGENT_CONFIG", "JCODE_HOME", "JCODE_NO_TELEMETRY"}:
            raise ConfigurationError(f"jcode reserves {key}; use another key variable")
        return url, key, model.removeprefix(f"{task.endpoint.provider}/"), wire

    def build_command(self, task: AgentTask) -> list[str]:
        self.route(task)
        args = [
            "jcode",
            "run",
            "--json",
            "--no-update",
            "--quiet",
            "--no-selfdev",
            "-C",
            task.workdir,
        ]
        if task.reasoning_effort:
            args += ["--effort", task.reasoning_effort]
        return self.with_config(*args, "--", task.prompt)

    def config(self, task: AgentTask) -> str:
        url, key, model, _ = self.route(task)
        # The CLI adds x-opencode-session itself for opencode.ai hosts (#1167).
        # The custom provider config does not support arbitrary headers.
        quoted_model = json.dumps(model, ensure_ascii=False)
        return (
            '[provider]\ndefault_provider = "aicsbench"\n'
            f"default_model = {quoted_model}\n"
            '[providers.aicsbench]\ntype = "openai-compatible"\nauth = "bearer"\n'
            f"base_url = {json.dumps(url, ensure_ascii=False)}\n"
            f"api_key_env = {json.dumps(key)}\ndefault_model = {quoted_model}\n"
            "requires_api_key = true\n[[providers.aicsbench.models]]\n"
            f"id = {quoted_model}\n"
        )

    def parse_output(self, stdout: str) -> ParsedOutput:
        try:
            result = json.loads(stdout)
        except ValueError:
            result = None
        if isinstance(result, dict) and isinstance(result.get("session_id"), str):
            return ParsedOutput(result)
        return ParsedOutput(errors=["jcode did not report a completed session"])

    def parse_usage(self, raw: dict[str, Any]) -> tuple[UsageMetrics, Metric[str]]:
        usage = raw.get("usage")
        if not isinstance(usage, dict):
            usage = {}
        inputs = int_or_none(usage.get("input_tokens"))
        outputs = int_or_none(usage.get("output_tokens"))
        model = raw.get("model")
        return UsageMetrics(
            tokens=TokenUsage(
                input_tokens=token_metric(inputs, "already includes cached input"),
                output_tokens=token_metric(outputs),
                cached_input_tokens=token_metric(int_or_none(usage.get("cache_read_input_tokens"))),
                total_tokens=token_metric(
                    None if inputs is None or outputs is None else inputs + outputs
                ),
            )
        ), (
            Metric[str].of(model, MetricSource.AGENT_REPORTED)
            if isinstance(model, str)
            else Metric[str].unavailable("not reported by jcode")
        )
