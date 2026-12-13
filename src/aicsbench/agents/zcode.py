"""Z.ai ZCode's headless adapter, separate from xKiro xKCode."""

import json
from typing import Any

from aicsbench.agents.base import AgentCapabilities, AgentTask
from aicsbench.agents.cli import CliAgentAdapter, ParsedOutput, int_or_none, token_metric
from aicsbench.agents.registry import register_agent
from aicsbench.config.auth import AgentAuthConfig
from aicsbench.environment.base import AgentImageLayer, CommandResult
from aicsbench.errors import ConfigurationError
from aicsbench.models.enums import AuthMode, MetricSource
from aicsbench.models.metrics import Metric, TokenUsage, UsageMetrics

_CONFIG = "AICSBENCH_ZCODE_CONFIG"
_TOOLS = (
    "Agent AskUserQuestion EnterPlanMode ExitPlanMode Skill WebFetch SendMessage TaskOutput "
    "TaskStop ListSessions ReadSession CreateSession ForkSession SendToSession WaitSessions "
    "InterruptSession RenameSession ListModels"
)
_EFFORTS = ("low", "medium", "high")
_NODE = "/opt/agent-node/bin/node"


@register_agent
class ZcodeAdapter(CliAgentAdapter):
    name = executable = "zcode"
    display_name = "Z.ai ZCode"
    cli_version = "0.18.0"
    source_tag = "v4.0.0"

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
            # The workspace install builds node-pty on slim Linux images.
            requires=["node", "python3", "make", "g++"],
            node_version="24.14.0",
            install_commands=[
                "set -e; export PATH=/opt/agent-node/bin:$PATH; "
                f"git clone --depth 1 --branch {self.source_tag} "
                "https://github.com/zai-org/ZCode.git /tmp/zcode-src; cd /tmp/zcode-src; "
                "npm install -g --no-audit --no-fund pnpm@10.33.2; "
                # The pinned Node distribution already ships the matching headers.
                "if test -f /opt/agent-node/include/node/node.h; then "
                "export npm_config_nodedir=/opt/agent-node; fi; "
                "pnpm install --frozen-lockfile; pnpm --filter @zcode/cli... build; "
                "dist=apps/zcode-cli/packages/cli/dist; mkdir -p /opt/zcode/provider; "
                'cp "$dist/zcode.cjs" /opt/zcode/; '
                'cp "$dist/provider/zcode-builtin.json" /opt/zcode/provider/; '
                f"printf '%s\\n' '#!/bin/sh' 'exec {_NODE} /opt/zcode/zcode.cjs \"$@\"' "
                "> /usr/local/bin/zcode; chmod 0755 /usr/local/bin/zcode; "
                f'cd /; rm -rf /tmp/zcode-src; test "$(zcode --version)" = {self.cli_version}'
            ],
        )

    def default_auth(self, mode: AuthMode) -> AgentAuthConfig:
        raise ConfigurationError("zcode requires a custom API-key endpoint in a trial")

    def _config(self, task: AgentTask) -> dict[str, Any]:
        endpoint = task.endpoint
        if endpoint is None or not task.model:
            raise ConfigurationError("zcode needs a custom endpoint and an explicit model")
        model = task.model.removeprefix(f"{endpoint.provider}/")
        selection: dict[str, Any] = {"providerId": "bench", "modelId": model}
        rules = []
        if task.reasoning_effort:
            if task.reasoning_effort not in _EFFORTS:
                raise ConfigurationError(f"zcode supports reasoning efforts {', '.join(_EFFORTS)}")
            rules.append(
                {
                    **selection,
                    "config": {
                        "enabled": True,
                        "optionSpecs": {
                            "reasoningLevel": {
                                "values": _EFFORTS,
                                "map": '{"reasoning_effort": reasoningLevel}',
                            },
                            "maxOutputTokens": {
                                "max": 128000,
                                "map": "{'max_tokens': maxOutputTokens}",
                            },
                        },
                    },
                }
            )
            selection["options"] = {"reasoningLevel": task.reasoning_effort}
        return {
            "schemaVersion": 1,
            "config": {
                "providerConfigRules": {
                    "providerRules": [
                        {
                            "providerId": "bench",
                            "providerName": "AICSbench",
                            "config": {
                                "group": "standard-personal",
                                "access": {"type": "api-key"},
                                "api": {
                                    "type": "openai-chat-completions",
                                    "baseUrl": endpoint.base_url,
                                },
                                "personalModelIds": [model],
                            },
                        }
                    ]
                },
                "modelConfigRules": {"providerModelRules": rules, "manualProviderModelRules": []},
                "defaultModelSelection": selection,
            },
        }

    def endpoint_env(self, task: AgentTask) -> dict[str, str]:
        return {_CONFIG: json.dumps(self._config(task))}

    def build_command(self, task: AgentTask) -> list[str]:
        endpoint = task.endpoint
        if endpoint is None or not task.model:
            raise ConfigurationError("zcode needs a custom endpoint and an explicit model")
        key = endpoint.api_key_env
        if key in {_CONFIG, "ZCODE_DATA_BASE_DIR", "ZCODE_PERSONAL_PROVIDER_CONFIG_FILE"}:
            raise ConfigurationError(f"zcode reserves {key}; use another key variable")
        # ZCode requires the literal key in its config. Read it from the inherited
        # environment inside the container and keep the file private and disposable.
        write_config = (
            f"const config = JSON.parse(process.env.{_CONFIG}); "
            "const key = process.env[process.argv[1]]; if (!key) process.exit(1); "
            "config.config.providerConfigRules.providerRules[0].config.access.apiKey = key; "
            'require("node:fs").writeFileSync(process.env.ZCODE_PERSONAL_PROVIDER_CONFIG_FILE, '
            "JSON.stringify(config), {mode: 0o600});"
        )
        return [
            "sh",
            "-c",
            "set -eu; ZCODE_DATA_BASE_DIR=$(mktemp -d); "
            "export ZCODE_DATA_BASE_DIR; trap 'rm -rf \"$ZCODE_DATA_BASE_DIR\"' EXIT; "
            'export ZCODE_PERSONAL_PROVIDER_CONFIG_FILE="$ZCODE_DATA_BASE_DIR/provider.json"; '
            f'{_NODE} -e "$1" "$2"; unset {_CONFIG}; shift 2; "$@"',
            "sh",
            write_config,
            key,
            "zcode",
            "--mode",
            "yolo",
            "--json",
            "--no-color",
            "--cwd",
            task.workdir,
            "--disallowed-tools",
            _TOOLS,
            "--prompt",
            task.prompt,
        ]

    def parse_output(self, stdout: str) -> ParsedOutput:
        try:
            result = json.loads(stdout)
        except ValueError:
            result = None
        if isinstance(result, dict) and isinstance(result.get("response"), str):
            return ParsedOutput(result)
        return ParsedOutput(errors=["zcode did not report a completed response"])

    def reported_failure(self, parsed: ParsedOutput, result: CommandResult) -> bool:
        return bool(parsed.errors)

    def parse_usage(self, raw: dict[str, Any]) -> tuple[UsageMetrics, Metric[str]]:
        usage = raw.get("usage")
        if not isinstance(usage, dict):
            usage = {}
        calls = int_or_none(usage.get("modelRequestCount"))
        return UsageMetrics(
            tokens=TokenUsage(
                input_tokens=token_metric(
                    int_or_none(usage.get("inputTokens")), "already includes cached input"
                ),
                output_tokens=token_metric(int_or_none(usage.get("outputTokens"))),
                cached_input_tokens=token_metric(int_or_none(usage.get("cacheReadTokens"))),
                reasoning_tokens=token_metric(int_or_none(usage.get("reasoningTokens"))),
                total_tokens=token_metric(int_or_none(usage.get("totalTokens"))),
            ),
            turns=Metric[int].of(calls, MetricSource.AGENT_REPORTED, note="model calls")
            if calls is not None
            else Metric[int].unavailable("not reported by ZCode"),
        ), Metric[str].unavailable("not reported by ZCode")
