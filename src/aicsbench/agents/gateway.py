"""Headless coding CLIs with API-key authentication and explicit model routing."""

from __future__ import annotations

import json
from abc import abstractmethod
from pathlib import PurePosixPath
from typing import Any, ClassVar

import yaml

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
from aicsbench.config.experiment import GATEWAY_WIRE_APIS
from aicsbench.environment.base import AgentImageLayer, CommandResult, CommandRunner
from aicsbench.errors import ConfigurationError
from aicsbench.models.enums import AuthMode
from aicsbench.models.metrics import Metric, TokenUsage, UsageMetrics

_SESSION_USAGE = """
const fs = require('node:fs');
const [home, agent] = process.argv.slice(1);
const rows = [];
for (const path of fs.globSync(agent === 'kimi'
    ? 'sessions/*/session_*/agents/*/wire.jsonl' : 'sessions/*.json', {cwd: home})) {
  const text = fs.readFileSync(`${home}/${path}`, 'utf8');
  if (agent === 'kimi') {
    for (const line of text.split('\\n')) {
      if (!line) continue;
      let event;
      try { event = JSON.parse(line); } catch { continue; }
      if (event.type !== 'usage.record') continue;
      const u = event.usage;
      rows.push([u.inputOther + u.inputCacheRead + u.inputCacheCreation,
                 u.output, u.inputCacheRead]);
    }
  } else {
    for (const {message} of JSON.parse(text).history ?? []) {
      if (message?.role !== 'assistant' || !message.usage) continue;
      const u = message.usage;
      const details = u.prompt_tokens_details;
      rows.push([u.prompt_tokens, u.completion_tokens,
                 details?.cached_tokens ?? details?.cache_read_tokens]);
    }
  }
}
if (rows.length) {
  const [input, output, cache] = [0, 1, 2].map(i =>
    rows.every(row => Number.isSafeInteger(row[i]) && row[i] >= 0)
      ? rows.reduce((sum, row) => sum + row[i], 0) : null);
  console.log(JSON.stringify({input, output, cache}));
}
"""


class _GatewayCLI(CliAgentAdapter):
    package: ClassVar[str]
    key_env: ClassVar[str] = "OPENAI_API_KEY"
    default_url: ClassVar[str] = "https://api.openai.com/v1"
    default_model: ClassVar[str] = "gpt-4.1"
    config_path: ClassVar[str]
    config_home_env: ClassVar[str]
    node_version: ClassVar[str | None] = None

    def capabilities(self) -> AgentCapabilities:
        return AgentCapabilities(
            structured_output=self.name != "aider",
            reports_rate_limits=True,
            supported_auth_modes=(AuthMode.API_KEY,),
        )

    def image_layer(self) -> AgentImageLayer:
        return AgentImageLayer(
            agent=self.name,
            cli_version=self.cli_version,
            requires=["node"],
            node_version=self.node_version,
            install_commands=[
                "PATH=/opt/agent-node/bin:$PATH "
                "npm install -g --prefix /opt/agent-node --no-audit --no-fund "
                f"{self.package}@{self.cli_version} && "
                "sed -i '1c#!/opt/agent-node/bin/node' "
                f'"$(readlink -f /opt/agent-node/bin/{self.executable})"'
            ],
        )

    def default_auth(self, mode: AuthMode) -> AgentAuthConfig:
        if mode is not AuthMode.API_KEY:
            raise ConfigurationError(f"{self.name} requires API-key authentication in a trial")
        return AgentAuthConfig(mode=mode, env=[self.key_env])

    def validate_options(self, options: dict[str, Any]) -> None:
        if options:
            raise ValueError(f"{self.name} takes no options, got {sorted(options)}")

    def route(self, task: AgentTask) -> tuple[str, str, str, str]:
        self.default_auth(task.auth_mode)
        endpoint = task.endpoint
        if endpoint is None:
            return self.default_url, self.key_env, task.model or self.default_model, "chat"
        wire = endpoint.wire_api or "chat"
        supported_wires = GATEWAY_WIRE_APIS[self.name]
        if wire not in supported_wires:
            raise ConfigurationError(
                f"{self.name} supports these endpoint protocols: {supported_wires}"
            )
        if not task.model:
            raise ConfigurationError(f"{self.name} needs an explicit model with a custom endpoint")
        return endpoint.base_url, endpoint.api_key_env, task.model, wire

    @abstractmethod
    def config(self, task: AgentTask) -> str: ...

    def endpoint_env(self, task: AgentTask) -> dict[str, str]:
        return {"AICSBENCH_AGENT_CONFIG": self.config(task)}

    def with_config(self, *args: str, keep_session: bool = False) -> list[str]:
        # The config contains key references only. A private home keeps it and the CLI's
        # session state out of the workspace; the trap also cleans up on ordinary exits.
        directory = str(PurePosixPath(self.config_path).parent)
        home_setup = (
            'home="$AICSBENCH_SESSION_HOME"; unset AICSBENCH_SESSION_HOME; '
            if keep_session
            else "home=$(mktemp -d); trap 'rm -rf \"$home\"' EXIT; "
        )
        return [
            "sh",
            "-c",
            f"set -eu; {home_setup}"
            f'mkdir -p "$home/{directory}"; '
            f'printf %s "$AICSBENCH_AGENT_CONFIG" > "$home/{self.config_path}"; '
            f'unset AICSBENCH_AGENT_CONFIG; export {self.config_home_env}="$home"; '
            '"$@"',
            "sh",
            *args,
        ]

    def parse_usage(self, raw: dict[str, Any]) -> tuple[UsageMetrics, Metric[str]]:
        return UsageMetrics(), Metric[str].unavailable("not reported in the CLI output")

    def reported_failure(self, parsed: ParsedOutput, result: CommandResult) -> bool:
        return bool(parsed.errors)


class _SessionUsageCLI(_GatewayCLI):
    def capabilities(self) -> AgentCapabilities:
        return super().capabilities().model_copy(update={"reports_token_usage": True})

    def run(self, task: AgentTask, runner: CommandRunner) -> AgentRunResult:
        directory = runner.run(
            ["mktemp", "-d", "/tmp/aicsbench-session.XXXXXXXX"], timeout_seconds=10
        )
        home = directory.stdout.strip()
        if not directory.ok or not home.startswith("/tmp/aicsbench-session."):
            raise RuntimeError("could not create the agent session directory")
        task = task.model_copy(update={"env": {**task.env, "AICSBENCH_SESSION_HOME": home}})
        try:
            result = super().run(task, runner)
            collected = runner.run(
                ["/opt/agent-node/bin/node", "-e", _SESSION_USAGE, home, self.name],
                timeout_seconds=15,
            )
            if collected.ok:
                usage = self.parse_output(collected.stdout).raw
                if usage:
                    result.usage.tokens = self._session_tokens(usage)
            return result
        finally:
            runner.run(["rm", "-rf", "--", home], timeout_seconds=10)

    def parse_output(self, stdout: str) -> ParsedOutput:
        try:
            raw = json.loads(stdout)
        except ValueError:
            return ParsedOutput()
        return ParsedOutput(raw if isinstance(raw, dict) else {})

    @staticmethod
    def _session_tokens(usage: dict[str, Any]) -> TokenUsage:
        input_count = int_or_none(usage.get("input"))
        output_count = int_or_none(usage.get("output"))
        return TokenUsage(
            input_tokens=token_metric(input_count),
            output_tokens=token_metric(output_count),
            cached_input_tokens=token_metric(int_or_none(usage.get("cache"))),
            total_tokens=token_metric(
                input_count + output_count
                if input_count is not None and output_count is not None
                else None
            ),
        )


@register_agent
class DeepSeekHarnessAdapter(_GatewayCLI):
    name = executable = "dsh"
    display_name = "DeepSeek Harness"
    package = "@deepseek-ai/dsh"
    cli_version = "0.4.0-rc.1"
    # Declared engines.node is ^24.22.3 || >=26.13.1.
    node_version = "24.22.3"
    key_env = "DEEPSEEK_API_KEY"
    default_url = "https://api.deepseek.com/v1"
    default_model = "deepseek-flash"
    config_home_env = "DSH_HOME"
    config_path = "cordis.patch.yml"

    def capabilities(self) -> AgentCapabilities:
        return super().capabilities().model_copy(update={"reports_token_usage": True})

    def build_command(self, task: AgentTask) -> list[str]:
        self.route(task)
        return self.with_config(
            self.executable,
            "headless",
            "--json",
            "--permission-mode",
            "workspace-write",
            "--approval-policy",
            "never",
            "--",
            task.prompt,
        )

    def config(self, task: AgentTask) -> str:
        url, key, model, wire = self.route(task)
        protocols = {
            "chat": "openai-completions",
            "responses": "openai-responses",
            "anthropic": "anthropic-messages",
            "gemini": "google-generative-ai",
        }
        provider = "aicsbench" if task.endpoint else "deepseek-official"
        config: list[dict[str, Any]] = [
            {"id": "agent-default-model", "config": {"provider": provider, "model": model}},
        ]
        if task.endpoint:
            config.append(
                {
                    "id": "llm-pi-ai",
                    "config": {
                        "providers": {
                            provider: {
                                "apiKeyEnv": key,
                                "baseURL": url,
                                "api": protocols[wire],
                                "models": [{"id": model}],
                            }
                        }
                    },
                }
            )
        return yaml.safe_dump(config)

    def parse_output(self, stdout: str) -> ParsedOutput:
        raw: dict[str, Any] = {"steps": []}
        errors = []
        for event in json_lines(stdout):
            if event.get("type") == "status" and event.get("phase") == "step_end":
                raw["steps"].append(event.get("usage"))
            elif event.get("type") == "final":
                raw["final"] = event
                reason = event.get("reason") or {}
                if reason.get("kind") != "completed":
                    error = reason.get("error") or {}
                    errors.append(error.get("message") or f"dsh ended with {reason.get('kind')}")
        return ParsedOutput(raw, errors)

    def parse_usage(self, raw: dict[str, Any]) -> tuple[UsageMetrics, Metric[str]]:
        # A failed request can emit an all-zero step before any inference.
        steps = [s for s in raw.get("steps", []) if s is None or s.get("totalTokens") != 0]

        def total(key: str) -> Metric[int]:
            values = [
                int_or_none(step.get(key)) if isinstance(step, dict) else None for step in steps
            ]
            return token_metric(
                sum(v for v in values if v is not None) if values and None not in values else None
            )

        return UsageMetrics(
            tokens=TokenUsage(
                input_tokens=total("inputTokens"),
                output_tokens=total("outputTokens"),
                total_tokens=total("totalTokens"),
            )
        ), Metric[str].unavailable("not reported in dsh headless output")


@register_agent
class KimiCodeAdapter(_SessionUsageCLI):
    name = executable = "kimi"
    display_name = "Kimi Code CLI"
    package = "@moonshot-ai/kimi-code"
    cli_version = "2.11.1"
    # Declared engines.node is >=24.15.0; the default agent Node is 22.x.
    node_version = "24.22.3"
    key_env = "KIMI_API_KEY"
    default_url = "https://api.moonshot.ai/v1"
    default_model = "kimi-k2.5"
    config_home_env = "KIMI_CODE_HOME"
    config_path = "config.toml"

    def build_command(self, task: AgentTask) -> list[str]:
        self.route(task)
        return self.with_config(
            self.executable, "--output-format", "stream-json", "-p", task.prompt, keep_session=True
        )

    def config(self, task: AgentTask) -> str:
        url, key, model, wire = self.route(task)
        provider_type = {
            "chat": "openai",
            "responses": "openai_responses",
            "anthropic": "anthropic",
        }
        headers = ""
        if task.opencode_go_headers:
            headers = (
                "[providers.aicsbench.custom_headers]\n"
                f"x-opencode-session = {json.dumps(task.trial_id)}\n"
            )
        return (
            'default_model = "aicsbench"\ntelemetry = false\n'
            "[providers.aicsbench]\n"
            f'type = "{provider_type[wire]}"\n'
            f"base_url = {json.dumps(url, ensure_ascii=False)}\n"
            f"api_key_env = {json.dumps(key, ensure_ascii=False)}\n"
            f"{headers}"
            '[models.aicsbench]\nprovider = "aicsbench"\n'
            f"model = {json.dumps(model, ensure_ascii=False)}\n"
            'capabilities = ["tool_use"]\nmax_context_size = 131072\n'
        )


@register_agent
class ContinueAdapter(_SessionUsageCLI):
    name = "continue"
    display_name = "Continue CLI"
    executable = "cn"
    package = "@continuedev/cli"
    cli_version = "1.5.47"
    config_home_env = "CONTINUE_GLOBAL_DIR"
    config_path = "config.yaml"

    def build_command(self, task: AgentTask) -> list[str]:
        self.route(task)
        return self.with_config(
            "sh",
            "-c",
            'exec cn --config "$CONTINUE_GLOBAL_DIR/config.yaml" "$@"',
            "sh",
            "--format",
            "json",
            "--auto",
            "-p",
            task.prompt,
            keep_session=True,
        )

    def config(self, task: AgentTask) -> str:
        url, key, model, _ = self.route(task)
        return yaml.safe_dump(
            {
                "name": "AICSbench",
                "version": "1.0.0",
                "schema": "v1",
                "models": [
                    {
                        "name": "AICSbench",
                        "provider": "openai",
                        "model": model,
                        "apiBase": url,
                        "apiKey": "${{ secrets." + key + " }}",
                        "capabilities": ["tool_use"],
                        **(
                            {"requestOptions": {"headers": task.opencode_go_headers}}
                            if task.opencode_go_headers
                            else {}
                        ),
                    }
                ],
            }
        )


@register_agent
class AiderAdapter(_GatewayCLI):
    name = executable = "aider"
    display_name = "Aider"
    cli_version = "0.86.2"
    config_home_env = "AICSBENCH_AIDER_HOME"
    config_path = "aider.yml"

    def image_layer(self) -> AgentImageLayer:
        return AgentImageLayer(
            agent=self.name,
            cli_version=self.cli_version,
            install_commands=[
                "curl -fsSL https://astral.sh/uv/0.13.9/install.sh | "
                "env UV_UNMANAGED_INSTALL=/opt/aicsbench-uv sh && "
                "UV_PYTHON_INSTALL_DIR=/opt/aicsbench-python UV_TOOL_DIR=/opt/aicsbench-tools "
                "UV_TOOL_BIN_DIR=/usr/local/bin /opt/aicsbench-uv/uv tool install "
                f"--python 3.12 aider-chat=={self.cli_version}"
            ],
        )

    def build_command(self, task: AgentTask) -> list[str]:
        _, key, model, _ = self.route(task)
        return self.with_config(
            "sh",
            "-c",
            'set -eu; OPENAI_API_KEY=$(printenv "$1"); export OPENAI_API_KEY; '
            'shift; exec aider --config "$AICSBENCH_AIDER_HOME/aider.yml" '
            '--chat-history-file "$AICSBENCH_AIDER_HOME/chat.md" '
            '--input-history-file "$AICSBENCH_AIDER_HOME/input.history" "$@"',
            "sh",
            key,
            "--env-file",
            "/dev/null",
            "--no-auto-commits",
            "--no-gitignore",
            "--no-check-update",
            "--no-show-release-notes",
            "--no-analytics",
            "--no-stream",
            "--yes-always",
            "--model",
            f"openai/{model}",
            "--weak-model",
            f"openai/{model}",
            "--message",
            task.prompt,
        )

    def config(self, task: AgentTask) -> str:
        return "{}"

    def endpoint_env(self, task: AgentTask) -> dict[str, str]:
        url, _, _, _ = self.route(task)
        return {**super().endpoint_env(task), "AIDER_OPENAI_API_BASE": url}

    def parse_output(self, stdout: str) -> ParsedOutput:
        # The CLI exits 0 even when LiteLLM rejected its request.
        errors = [line for line in stdout.splitlines() if line.startswith("litellm.")]
        return ParsedOutput(errors=errors)
