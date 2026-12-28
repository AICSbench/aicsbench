"""Built-in adapters: command lines, auth defaults and parsing of real output samples."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

try:  # tomllib is 3.11+; the suite also runs on 3.10.
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 only
    import tomli as tomllib

from aicsbench.agents import AgentTask, default_registry
from aicsbench.agents.agy import AgyAdapter
from aicsbench.agents.amp import AmpAdapter
from aicsbench.agents.claude_code import ClaudeCodeAdapter
from aicsbench.agents.cli import CliAgentAdapter
from aicsbench.agents.codebuddy import CodeBuddyAdapter
from aicsbench.agents.codex import CodexAdapter
from aicsbench.agents.commandcode import CommandCodeAdapter
from aicsbench.agents.copilot import CopilotAdapter
from aicsbench.agents.cursor import CursorAdapter
from aicsbench.agents.goose import GooseAdapter, split_base_url
from aicsbench.agents.grok import GrokAdapter
from aicsbench.agents.junie import EFFORTS, JunieAdapter
from aicsbench.agents.kilo import KiloAdapter
from aicsbench.agents.opencode import OpenCodeAdapter
from aicsbench.agents.pi import PI_MODELS_ENV, PiAdapter
from aicsbench.agents.qwen import QwenCodeAdapter
from aicsbench.agents.trae import _API_KEY_ENV, _BASE_URL_ENV, TraeAgentAdapter
from aicsbench.agents.xkcode import XKCODE_DATA_DIR_ENV, XKcodeAdapter
from aicsbench.config.experiment import EndpointConfig
from aicsbench.environment.base import CommandResult
from aicsbench.errors import ConfigurationError
from aicsbench.models import AuthMode

SAMPLES = Path(__file__).parent / "fixtures" / "agents"


class StubRunner:
    """Writes canned stdout to the log file, like the Docker runner streams it."""

    def __init__(self, stdout: str, exit_code: int = 0, stderr: str = "") -> None:
        self.stdout, self.exit_code, self.stderr = stdout, exit_code, stderr
        self.calls: list[dict[str, Any]] = []

    def run(self, command: Any, *, timeout_seconds: int, **kw: Any) -> CommandResult:
        self.calls.append({"command": list(command), "timeout": timeout_seconds, **kw})
        # Adapters that generate a config file write it with a shell redirect
        # scoped to that one command; the real runner's `sh` would do the same.
        if list(command)[:2] == ["sh", "-c"] and kw.get("env") and not kw.get("stdout_path"):
            target = Path(command[4])
            payload = next((v for k, v in kw["env"].items() if k.startswith("AICSBENCH_")), None)
            if payload is not None:
                # The script writes `$1/<file>` for a directory argument, or
                # `$1` itself when the argument is the config path. A stale
                # entry from an earlier test run is removed first.
                if target.is_file():
                    target.unlink()
                elif target.is_dir():
                    shutil.rmtree(target)
                written = target if target.suffix in (".json", ".yaml") else target / "config.json"
                written.parent.mkdir(parents=True, exist_ok=True)
                written.write_text(payload)
                # The canned exit code is the agent's, not the helper's.
                return CommandResult(
                    command=list(command),
                    exit_code=0,
                    stdout="",
                    stderr="",
                    duration_seconds=0.0,
                )
        if kw.get("stdout_path"):
            kw["stdout_path"].write_text(self.stdout)
        if kw.get("stderr_path"):
            kw["stderr_path"].write_text(self.stderr)
        return CommandResult(
            command=list(command),
            exit_code=self.exit_code,
            stdout=self.stdout,
            stderr=self.stderr,
            duration_seconds=1.0,
        )


class UsageFileRunner(StubRunner):
    """A StubRunner that also serves Copilot's in-container usage file.

    ``usage`` may be a callable, so a test can make the summary appear only
    after a particular command ran (or never).
    """

    def __init__(
        self,
        stdout: str,
        usage: str | Any,
        exit_code: int = 0,
        stderr: str = "",
    ) -> None:
        super().__init__(stdout, exit_code, stderr)
        self.usage = usage

    def run(self, command: Any, *, timeout_seconds: int, **kw: Any) -> CommandResult:
        if list(command)[:2] == ["rm", "-f"]:
            # The adapter clears a stale usage file before each attempt.
            self.calls.append({"command": list(command), "timeout": timeout_seconds, **kw})
            return CommandResult(
                command=list(command),
                exit_code=0,
                stdout="",
                stderr="",
                duration_seconds=0.0,
            )
        if list(command)[:1] == ["cat"]:
            self.calls.append({"command": list(command), "timeout": timeout_seconds, **kw})
            text = self.usage() if callable(self.usage) else self.usage
            if text is None:
                return CommandResult(
                    command=list(command),
                    exit_code=1,
                    stdout="",
                    stderr="No such file or directory",
                    duration_seconds=0.0,
                )
            return CommandResult(
                command=list(command),
                exit_code=0,
                stdout=text,
                stderr="",
                duration_seconds=0.0,
            )
        return super().run(command, timeout_seconds=timeout_seconds, **kw)


def task(tmp_path: Path, **kw: Any) -> AgentTask:
    defaults: dict[str, Any] = dict(
        trial_id="t1",
        prompt="Build the API",
        workdir="/workspace",
        log_dir=tmp_path,
        timeout_seconds=600,
        auth_mode=AuthMode.SUBSCRIPTION,
    )
    return AgentTask(**{**defaults, **kw})


def run(
    adapter: CliAgentAdapter,
    tmp_path: Path,
    sample: str,
    exit_code: int = 0,
    **task_kw: Any,
) -> Any:
    runner = StubRunner((SAMPLES / sample).read_text(), exit_code)
    kw = {"model": "m", **task_kw}
    return adapter.run(task(tmp_path, **kw), runner), runner


def test_builtins_are_registered() -> None:
    assert {
        "agy",
        "aider",
        "amp",
        "claude",
        "codex",
        "commandcode",
        "continue",
        "copilot",
        "cursor",
        "dsh",
        "goose",
        "grok",
        "jcode",
        "kilo",
        "kimi",
        "mimo",
        "opencode",
        "pi",
        "qwen",
        "xkcode",
        "zcode",
    } <= set(default_registry.names())


@pytest.mark.parametrize(
    ("name", "stdout", "reasoning", "turns"),
    [
        (
            "mimo",
            '{"type":"step_finish","part":{"tokens":{"total":133,"input":81,'
            '"output":17,"reasoning":5,"cache":{"write":0,"read":30}},"cost":0}}',
            5,
            1,
        ),
        (
            "jcode",
            '{"session_id":"trial","model":"org/model","usage":{"input_tokens":111,'
            '"output_tokens":22,"cache_read_input_tokens":30,"cache_creation_input_tokens":null}}',
            None,
            None,
        ),
        (
            "zcode",
            '{"sessionId":"trial","response":"Done","usage":{"modelRequestCount":1,'
            '"inputTokens":111,"outputTokens":22,"totalTokens":133,"cacheReadTokens":30,'
            '"cacheWriteTokens":0,"reasoningTokens":5}}',
            5,
            1,
        ),
    ],
)
def test_new_chat_harnesses_report_comparable_usage(
    tmp_path: Path, name: str, stdout: str, reasoning: int | None, turns: int | None
) -> None:
    adapter = default_registry.create(name)
    endpoint = EndpointConfig(
        provider="opencode-go",
        base_url="https://opencode.ai/inference/go/openai/v1",
        api_key_env="TEST_GATEWAY_KEY",
        wire_api="chat",
    )
    trial = task(
        tmp_path, auth_mode=AuthMode.API_KEY, model="opencode-go/org/model", endpoint=endpoint
    )
    runner = StubRunner(stdout)
    result = adapter.run(trial, runner)
    assert result.succeeded
    tokens = result.usage.tokens
    assert (tokens.input_tokens.value, tokens.output_tokens.value, tokens.total_tokens.value) == (
        111,
        22,
        133,
    )
    assert tokens.cached_input_tokens.value == 30
    assert tokens.reasoning_tokens.value == reasoning
    assert result.usage.turns.value == turns
    assert result.usage.cost.value is None
    assert result.reported_model.value == ("org/model" if name == "jcode" else None)
    assert "<prompt>" in result.command and trial.prompt not in result.command
    env = runner.calls[0]["env"]
    if name == "mimo":
        provider = json.loads(env["MIMOCODE_CONFIG_CONTENT"])["provider"]["bench"]
        assert provider["options"] == {
            "baseURL": endpoint.base_url,
            "apiKey": "{env:TEST_GATEWAY_KEY}",
        }
        assert provider["models"]["org/model"]["headers"] == {"x-opencode-session": "t1"}
    elif name == "jcode":
        provider = tomllib.loads(env["AICSBENCH_AGENT_CONFIG"])["providers"]["aicsbench"]
        assert provider["base_url"] == endpoint.base_url
        assert provider["api_key_env"] == endpoint.api_key_env
        assert provider["models"] == [{"id": "org/model"}]
    else:
        config = json.loads(env["AICSBENCH_ZCODE_CONFIG"])["config"]
        provider = config["providerConfigRules"]["providerRules"][0]["config"]
        assert provider["api"]["baseUrl"] == endpoint.base_url
        assert provider["access"] == {"type": "api-key"}
        assert config["defaultModelSelection"]["modelId"] == "org/model"


def test_mimo_fails_on_provider_error_even_when_cli_exits_zero(tmp_path: Path) -> None:
    runner = StubRunner(
        '{"type":"error","error":{"data":{"message":"Unauthorized","statusCode":401}}}'
    )
    trial = task(
        tmp_path,
        model="some-model",
        auth_mode=AuthMode.API_KEY,
        endpoint=EndpointConfig(
            provider="gateway",
            base_url="https://example.test/v1",
            api_key_env="TEST_GATEWAY_KEY",
        ),
    )
    result = default_registry.create("mimo").run(trial, runner)
    assert result.exit_code == 0 and not result.succeeded
    assert result.error == "Unauthorized (HTTP 401)"


@pytest.mark.parametrize(
    ("name", "protocol", "route"),
    [
        ("dsh", "gemini", "google-generative-ai"),
        ("kimi", "responses", "openai_responses"),
        ("continue", "chat", "provider: openai"),
        ("aider", "chat", "openai/gateway-model"),
    ],
)
def test_new_harness_gateway_route(tmp_path: Path, name: str, protocol: str, route: str) -> None:
    adapter = default_registry.create(name)
    endpoint = EndpointConfig.model_validate(
        {
            "provider": "gateway",
            "base_url": "https://example.test/inference",
            "api_key_env": "TEST_GATEWAY_KEY",
            "wire_api": protocol,
        }
    )
    trial = task(tmp_path, auth_mode=AuthMode.API_KEY, model="gateway-model", endpoint=endpoint)
    assert adapter.endpoint_auth(endpoint).env == ["TEST_GATEWAY_KEY"]
    invocation = json.dumps([adapter.build_command(trial), adapter.endpoint_env(trial)])
    for value in (route, endpoint.base_url, "gateway-model", "TEST_GATEWAY_KEY"):
        assert value in invocation


@pytest.mark.parametrize("name", ["dsh", "kimi"])
def test_gateway_image_layer_pins_a_supported_node(name: str) -> None:
    """The pinned CLIs declare Node 24 engine ranges the default agent Node
    (22.x) does not satisfy, so each layer pins its own Node."""
    layer = default_registry.create(name).image_layer()
    assert layer.node_version == "24.22.3"


def test_kimi_keeps_session_usage_after_agent_is_terminated(tmp_path: Path) -> None:
    class TerminatedKimiRunner(StubRunner):
        def run(self, command: Any, *, timeout_seconds: int, **kw: Any) -> CommandResult:
            stdout, code = {
                "mktemp": ("/tmp/aicsbench-session.test\n", 0),
                "/opt/agent-node/bin/node": ('{"input":6173,"output":239,"cache":4111}', 0),
                "rm": ("", 0),
            }.get(command[0], ("", 143))
            return CommandResult(
                command=list(command), exit_code=code, stdout=stdout, stderr="", duration_seconds=1
            )

    trial = task(tmp_path, auth_mode=AuthMode.API_KEY)
    result = default_registry.create("kimi").run(trial, TerminatedKimiRunner(""))
    assert result.exit_code == 143
    assert result.usage.tokens.total_tokens.value == 6412
    assert result.usage.tokens.cached_input_tokens.value == 4111


def test_kimi_opencode_go_config_sends_trial_session(tmp_path: Path) -> None:
    endpoint = EndpointConfig(
        provider="opencode-go",
        base_url="https://opencode.ai/inference/go/anthropic",
        api_key_env="TEST_GATEWAY_KEY",
        wire_api="anthropic",
    )
    trial = task(tmp_path, auth_mode=AuthMode.API_KEY, model="gateway-model", endpoint=endpoint)
    adapter = default_registry.create("kimi")
    config = tomllib.loads(adapter.endpoint_env(trial)["AICSBENCH_AGENT_CONFIG"])
    assert config["providers"]["aicsbench"]["custom_headers"] == {
        "x-opencode-session": trial.trial_id
    }


def test_dsh_sums_step_usage_and_handles_failed_auth(tmp_path: Path) -> None:
    adapter = default_registry.create("dsh")
    t = task(tmp_path, auth_mode=AuthMode.API_KEY)
    steps = [
        '{"type":"status","phase":"step_end","usage":{"inputTokens":123,"outputTokens":17,"totalTokens":140}}',
        '{"type":"status","phase":"step_end","usage":{"inputTokens":181,"outputTokens":23,"totalTokens":204}}',
        '{"type":"final","reason":{"kind":"completed"}}',
    ]
    result = adapter.run(t, StubRunner("\n".join(steps)))
    assert result.succeeded
    assert result.usage.tokens.input_tokens.value == 304
    assert result.usage.tokens.output_tokens.value == 40
    failed = adapter.run(
        t,
        StubRunner(
            '{"type":"status","phase":"step_end","usage":{"inputTokens":0,"outputTokens":0,"totalTokens":0}}\n'
            '{"type":"final","reason":{"kind":"error","error":{"message":"401 bad API key"}}}',
            exit_code=1,
        ),
    )
    assert not failed.succeeded
    assert failed.error == "401 bad API key"
    assert failed.usage.tokens.input_tokens.value is None


def test_aider_provider_error_fails_even_on_zero_exit(tmp_path: Path) -> None:
    adapter = default_registry.create("aider")
    result = adapter.run(
        task(tmp_path, auth_mode=AuthMode.API_KEY),
        StubRunner(
            "litellm.BadRequestError: OpenAIException - probe rejected credentials\n",
        ),
    )
    assert not result.succeeded
    assert "probe rejected credentials" in (result.error or "")


@pytest.mark.parametrize(
    "cls",
    [
        AmpAdapter,
        ClaudeCodeAdapter,
        CodexAdapter,
        CommandCodeAdapter,
        CopilotAdapter,
        KiloAdapter,
        OpenCodeAdapter,
        PiAdapter,
        QwenCodeAdapter,
    ],
)
def test_image_layer_pins_version_and_needs_node(cls: type[CliAgentAdapter]) -> None:
    layer = cls().image_layer()
    assert layer.cli_version == cls.cli_version
    assert "node" in layer.requires
    assert all(f"@{cls.cli_version}" in c for c in layer.install_commands)
    assert "latest" not in " ".join(layer.install_commands)


def test_cursor_image_layer_pins_the_official_package() -> None:
    layer = CursorAdapter().image_layer()
    assert layer.cli_version == "2026.12.23-045d656"
    assert layer.requires == []
    install = " ".join(layer.install_commands)
    assert (
        "https://downloads.cursor.com/lab/2026.12.23-045d656/linux/${arch}/agent-cli-package.tar.gz"
    ) in install
    assert "x86_64|amd64) arch=x64" in install
    assert "aarch64|arm64) arch=arm64" in install
    assert (
        "ln -sf /opt/cursor-agent/2026.12.23-045d656/cursor-agent /usr/local/bin/agent" in install
    )
    assert "agent --version" in install
    assert "latest" not in install


def test_agy_image_layer_pins_official_linux_builds() -> None:
    layer = AgyAdapter().image_layer()
    assert layer.cli_version == "1.5.14"
    assert layer.requires == []
    install = " ".join(layer.install_commands)
    assert "1.5.14-5302690847260672/linux-x64/cli_linux_x64.tar.gz" in install
    assert "1.5.14-5302690847260672/linux-arm/cli_linux_arm64.tar.gz" in install
    # Checksums published in the official linux_amd64/linux_arm64 manifests.
    assert (
        "83311d3f354567612dc16c1ae2ea9b503d6f6833aa4e138d39aa229da3f3bb99"
        "b0e4d7cca0bce4796b0060d6a51d8113eb7449ed5dc0e7900bf217107ea5bff9"
    ) in install
    assert (
        "c9b29bba475f63a1a80161ae93ba72b221c7a586d9851e4d0061546704bab66"
        "d6b2760b25d716d191724fc7564f3246456ee151e28aa37af48dbcd72bdc6c463"
    ) in install
    assert "sha512sum -c -" in install
    assert '"modelProvider":"gemini"' in install
    assert '"mcp(*)"' in install
    assert "latest" not in install


def test_agy_is_api_key_only() -> None:
    adapter = AgyAdapter()
    auth = adapter.default_auth(AuthMode.API_KEY)
    assert auth.env == ["GEMINI_API_KEY"]
    assert auth.missing({}) == ["environment variable GEMINI_API_KEY is not set"]
    assert auth.missing({"GEMINI_API_KEY": "x"}) == []
    assert adapter.capabilities().supported_auth_modes == (AuthMode.API_KEY,)
    with pytest.raises(ConfigurationError, match="subscription auth"):
        adapter.default_auth(AuthMode.SUBSCRIPTION)


def test_agy_rejects_custom_endpoints_and_unknown_options(tmp_path: Path) -> None:
    endpoint = EndpointConfig(
        provider="openrouter",
        base_url="https://openrouter.ai/api/v1",
        api_key_env="OPENROUTER_API_KEY",
    )
    with pytest.raises(ConfigurationError, match="custom endpoints"):
        AgyAdapter().build_command(task(tmp_path, endpoint=endpoint))
    with pytest.raises(ValueError, match="unknown agy options"):
        AgyAdapter().validate_options({"api_key_env": "GEMINI_API_KEY"})


@pytest.mark.parametrize(
    ("cls", "subscription", "api_key"),
    [
        (ClaudeCodeAdapter, ["CLAUDE_CODE_OAUTH_TOKEN"], ["ANTHROPIC_API_KEY"]),
        (CodexAdapter, [], ["CODEX_API_KEY"]),
        (OpenCodeAdapter, [], ["ANTHROPIC_API_KEY"]),
    ],
)
def test_default_auth(
    cls: type[CliAgentAdapter], subscription: list[str], api_key: list[str]
) -> None:
    sub = cls().default_auth(AuthMode.SUBSCRIPTION)
    assert sub.env == subscription
    # Never mix: a subscription run must not receive an API key variable.
    assert not set(sub.env) & set(api_key)
    assert cls().default_auth(AuthMode.API_KEY).env == api_key


def test_file_credentials_land_in_agent_home() -> None:
    codex = CodexAdapter().default_auth(AuthMode.SUBSCRIPTION).files[0]
    assert codex.target == "/home/agent/.codex/auth.json"
    oc = OpenCodeAdapter().default_auth(AuthMode.SUBSCRIPTION).files[0]
    assert oc.target == "/home/agent/.local/share/opencode/auth.json"
    kilo = KiloAdapter().default_auth(AuthMode.SUBSCRIPTION).files[0]
    assert kilo.target == "/home/agent/.local/share/kilo/auth.json"


def test_copilot_auth_modes() -> None:
    adapter = CopilotAdapter()
    assert adapter.default_auth(AuthMode.SUBSCRIPTION).env == ["COPILOT_GITHUB_TOKEN"]
    assert adapter.default_auth(AuthMode.API_KEY).env == ["COPILOT_PROVIDER_API_KEY"]
    assert adapter.capabilities().supported_auth_modes == (
        AuthMode.SUBSCRIPTION,
        AuthMode.API_KEY,
    )


def test_kilo_auth_modes() -> None:
    adapter = KiloAdapter()
    assert (
        adapter.default_auth(AuthMode.SUBSCRIPTION)
        .files[0]
        .target.endswith("/.local/share/kilo/auth.json")
    )
    assert adapter.default_auth(AuthMode.API_KEY).env == ["KILO_API_KEY"]
    assert adapter.capabilities().supported_auth_modes == (
        AuthMode.SUBSCRIPTION,
        AuthMode.API_KEY,
    )


def test_cursor_is_api_key_only() -> None:
    adapter = CursorAdapter()
    assert adapter.default_auth(AuthMode.API_KEY).env == ["CURSOR_API_KEY"]
    assert adapter.capabilities().supported_auth_modes == (AuthMode.API_KEY,)
    with pytest.raises(ConfigurationError, match="API-key only"):
        adapter.default_auth(AuthMode.SUBSCRIPTION)


def test_amp_auth_is_api_key_only() -> None:
    amp = AmpAdapter()
    assert amp.default_auth(AuthMode.API_KEY).env == ["AMP_API_KEY"]
    assert amp.capabilities().supported_auth_modes == (AuthMode.API_KEY,)
    with pytest.raises(ConfigurationError, match="API-key only"):
        amp.default_auth(AuthMode.SUBSCRIPTION)


def test_opencode_api_key_variable_is_configurable() -> None:
    adapter = OpenCodeAdapter({"api_key_env": "OPENAI_API_KEY"})
    assert adapter.default_auth(AuthMode.API_KEY).env == ["OPENAI_API_KEY"]
    with pytest.raises(ValueError, match="unknown opencode options"):
        adapter.validate_options({"nope": 1})


# -- command lines ------------------------------------------------------------------


def test_claude_command(tmp_path: Path) -> None:
    cmd = ClaudeCodeAdapter().build_command(task(tmp_path, model="sonnet", reasoning_effort="high"))
    assert cmd[:2] == ["claude", "--print"]
    assert cmd[2:4] == ["--output-format", "json"]
    assert "bypassPermissions" in cmd and "--strict-mcp-config" in cmd
    assert cmd[cmd.index("--model") + 1] == "sonnet"
    assert cmd[cmd.index("--effort") + 1] == "high"
    assert cmd[-2:] == ["--", "Build the API"]


def test_codex_command(tmp_path: Path) -> None:
    cmd = CodexAdapter().build_command(task(tmp_path, model="gpt-6", reasoning_effort="high"))
    assert cmd[:3] == ["codex", "exec", "--json"]
    assert "--dangerously-bypass-approvals-and-sandbox" in cmd
    assert cmd[cmd.index("--cd") + 1] == "/workspace"
    assert cmd[cmd.index("--model") + 1] == "gpt-6"
    assert 'model_reasoning_effort="high"' in cmd
    assert cmd[-2:] == ["--", "Build the API"]


def test_opencode_command(tmp_path: Path) -> None:
    cmd = OpenCodeAdapter().build_command(
        task(tmp_path, model="anthropic/claude-sonnet-5-5", reasoning_effort="max")
    )
    assert cmd[:5] == ["opencode", "run", "--format", "json", "--auto"]
    assert cmd[cmd.index("--model") + 1] == "anthropic/claude-sonnet-5-5"
    assert cmd[cmd.index("--variant") + 1] == "max"
    assert cmd[-2:] == ["--", "Build the API"]


def test_agy_command(tmp_path: Path) -> None:
    cmd = AgyAdapter().build_command(
        task(tmp_path, model="gemini-3.8-flash-medium", reasoning_effort="high")
    )
    assert cmd[:2] == ["agy", "--print"]
    assert cmd[2] == "Build the API"
    assert cmd[cmd.index("--output-format") + 1] == "stream-json"
    assert "--dangerously-skip-permissions" in cmd
    assert "--disable-slash-commands" in cmd
    assert cmd[cmd.index("--mode") + 1] == "accept-edits"
    assert cmd[cmd.index("--agent") + 1] == "default"
    assert cmd[cmd.index("--model") + 1] == "gemini-3.8-flash-medium"
    assert cmd[cmd.index("--effort") + 1] == "high"


def test_agy_rejects_unknown_effort(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError, match="reasoning efforts"):
        AgyAdapter().build_command(task(tmp_path, reasoning_effort="ultra"))


def test_amp_command(tmp_path: Path) -> None:
    cmd = AmpAdapter().build_command(
        task(tmp_path, model="zhipuai/glm-5.3-flash", reasoning_effort="high")
    )
    assert cmd[:2] == ["amp", "--stream-json"]
    assert cmd[cmd.index("--executor") + 1] == "local"
    assert cmd[cmd.index("--model") + 1] == "zhipuai/glm-5.3-flash"
    assert "--mode" not in cmd
    assert cmd[cmd.index("--effort") + 1] == "high"
    assert cmd[-2:] == ["--execute", "Build the API"]


def test_amp_built_in_mode_uses_mode_not_model(tmp_path: Path) -> None:
    cmd = AmpAdapter().build_command(task(tmp_path, model="High"))
    assert cmd[cmd.index("--mode") + 1] == "high"
    assert "--model" not in cmd


def test_amp_rejects_custom_endpoints(tmp_path: Path) -> None:
    endpoint = EndpointConfig(
        provider="openrouter", base_url="https://example.com", api_key_env="K"
    )
    with pytest.raises(ConfigurationError, match="custom endpoints"):
        AmpAdapter().build_command(task(tmp_path, model="zhipuai/glm-5.3-flash", endpoint=endpoint))
    with pytest.raises(ConfigurationError, match="custom endpoints"):
        AmpAdapter().endpoint_auth(endpoint)


def test_copilot_command(tmp_path: Path) -> None:
    cmd = CopilotAdapter().build_command(
        task(tmp_path, model="gpt-6.2-sol", reasoning_effort="high")
    )
    assert cmd[0] == "copilot"
    assert cmd[cmd.index("--output-format") + 1] == "json"
    assert "--allow-all" in cmd
    assert "--no-ask-user" in cmd
    assert "--no-auto-update" in cmd
    assert "--disable-builtin-mcps" in cmd
    assert cmd[cmd.index("--usage-output-file") + 1].startswith("/tmp/aicsbench-copilot-")
    assert cmd[cmd.index("--model") + 1] == "gpt-6.2-sol"
    assert cmd[cmd.index("--reasoning-effort") + 1] == "high"
    assert cmd[-2:] == ["-p", "Build the API"]


def test_copilot_api_key_mode_needs_an_endpoint(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError, match="BYOK"):
        CopilotAdapter().build_command(task(tmp_path, auth_mode=AuthMode.API_KEY))


def test_copilot_endpoint_requires_a_model(tmp_path: Path) -> None:
    endpoint = EndpointConfig(
        provider="commandcode", base_url="https://gateway.example.com/v1", api_key_env="K"
    )
    with pytest.raises(ConfigurationError, match="explicit model"):
        CopilotAdapter().build_command(
            task(tmp_path, endpoint=endpoint, auth_mode=AuthMode.API_KEY)
        )


def test_copilot_endpoint_env_and_auth(tmp_path: Path) -> None:
    endpoint = EndpointConfig(
        provider="commandcode",
        base_url="https://gateway.example.com/v1",
        api_key_env="COMMAND_CODE_API_KEY",
    )
    adapter = CopilotAdapter()
    task_with_endpoint = task(
        tmp_path,
        model="deepseek-v4.1-flash",
        endpoint=endpoint,
        auth_mode=AuthMode.API_KEY,
    )
    assert adapter.endpoint_env(task_with_endpoint) == {
        "COPILOT_OFFLINE": "true",
        "COPILOT_PROVIDER_BASE_URL": "https://gateway.example.com/v1",
        "COPILOT_PROVIDER_TYPE": "openai",
        "COPILOT_PROVIDER_WIRE_API": "completions",
        "COPILOT_PROVIDER_API_KEY_COMMAND": "printenv COMMAND_CODE_API_KEY",
        "COPILOT_MODEL": "deepseek-v4.1-flash",
    }
    auth = adapter.endpoint_auth(endpoint)
    assert auth.env == ["COMMAND_CODE_API_KEY"]
    assert auth.env_from == {}


def test_kilo_command(tmp_path: Path) -> None:
    cmd = KiloAdapter().build_command(
        task(tmp_path, model="commandcode/deepseek-v4.1-flash", reasoning_effort="high")
    )
    assert cmd[:6] == ["kilo", "run", "--format", "json", "--auto", "--pure"]
    assert cmd[cmd.index("--model") + 1] == "commandcode/deepseek-v4.1-flash"
    assert cmd[cmd.index("--variant") + 1] == "high"
    assert cmd[-2:] == ["--", "Build the API"]


def test_kilo_endpoint_command_and_config(tmp_path: Path) -> None:
    endpoint = EndpointConfig(
        provider="commandcode",
        base_url="https://gateway.example.com/v1",
        api_key_env="COMMAND_CODE_API_KEY",
    )
    adapter = KiloAdapter()
    task_with_endpoint = task(
        tmp_path,
        model="commandcode/deepseek-v4.1-flash",
        reasoning_effort="high",
        endpoint=endpoint,
        auth_mode=AuthMode.API_KEY,
    )
    cmd = adapter.build_command(task_with_endpoint)
    assert cmd[cmd.index("--model") + 1] == "bench/deepseek-v4.1-flash"
    env = adapter.endpoint_env(task_with_endpoint)
    config = json.loads(env["KILO_CONFIG_CONTENT"])
    entry = config["provider"]["bench"]
    assert entry["npm"] == "@ai-sdk/openai-compatible"
    assert entry["options"]["baseURL"] == "https://gateway.example.com/v1"
    assert entry["options"]["apiKey"] == "{env:COMMAND_CODE_API_KEY}"
    model = entry["models"]["deepseek-v4.1-flash"]
    assert model["reasoning"] is True and model["tool_call"] is True
    assert model["variants"]["high"] == {"reasoningEffort": "high"}
    assert adapter.endpoint_auth(endpoint).env == ["COMMAND_CODE_API_KEY"]


def test_kilo_rejects_a_foreign_provider_model(tmp_path: Path) -> None:
    endpoint = EndpointConfig(
        provider="commandcode", base_url="https://gateway.example.com/v1", api_key_env="K"
    )
    with pytest.raises(ConfigurationError, match="commandcode/<model>"):
        KiloAdapter().build_command(
            task(
                tmp_path,
                model="openai/gpt-6-luna",
                endpoint=endpoint,
                auth_mode=AuthMode.API_KEY,
            )
        )


def test_kilo_rejects_an_undeclared_reasoning_effort(tmp_path: Path) -> None:
    endpoint = EndpointConfig(
        provider="commandcode", base_url="https://gateway.example.com/v1", api_key_env="K"
    )
    with pytest.raises(ConfigurationError, match="reasoning efforts"):
        KiloAdapter().build_command(
            task(
                tmp_path,
                model="commandcode/deepseek-v4.1-flash",
                reasoning_effort="bogus",
                endpoint=endpoint,
                auth_mode=AuthMode.API_KEY,
            )
        )


def test_cursor_command(tmp_path: Path) -> None:
    cmd = CursorAdapter().build_command(task(tmp_path, model="composer-2.5"))
    assert cmd[:3] == ["agent", "--print", "--output-format"]
    assert cmd[cmd.index("--output-format") + 1] == "stream-json"
    assert "--force" in cmd and "--trust" in cmd
    assert cmd[cmd.index("--sandbox") + 1] == "disabled"
    assert cmd[cmd.index("--workspace") + 1] == "/workspace"
    assert cmd[cmd.index("--model") + 1] == "composer-2.5"
    assert cmd[-2:] == ["--", "Build the API"]


def test_cursor_rejects_custom_endpoints_and_reasoning_effort(tmp_path: Path) -> None:
    endpoint = EndpointConfig(
        provider="commandcode", base_url="https://gateway.example.com/v1", api_key_env="K"
    )
    with pytest.raises(ConfigurationError, match="custom model endpoints"):
        CursorAdapter().build_command(
            task(tmp_path, model="composer-2.5", endpoint=endpoint, auth_mode=AuthMode.API_KEY)
        )
    with pytest.raises(ConfigurationError, match="parameterized"):
        CursorAdapter().build_command(task(tmp_path, reasoning_effort="high"))
    with pytest.raises(ConfigurationError, match="custom model endpoints"):
        CursorAdapter().endpoint_auth(endpoint)


def test_defaults_omit_model_and_effort(tmp_path: Path) -> None:
    for adapter in (
        AgyAdapter(),
        AmpAdapter(),
        ClaudeCodeAdapter(),
        CodexAdapter(),
        CopilotAdapter(),
        CursorAdapter(),
        KiloAdapter(),
        OpenCodeAdapter(),
    ):
        cmd = adapter.build_command(task(tmp_path))
        assert "--model" not in cmd and "--effort" not in cmd and "--variant" not in cmd
    # Pi and Qwen Code are API-key harnesses, and Goose always needs a model;
    # none of the three has a separate effort flag.
    for adapter, model in (
        (PiAdapter(), "m"),
        (QwenCodeAdapter(), "m"),
        (GooseAdapter(), "deepseek-v4.1-flash"),
    ):
        cmd = adapter.build_command(task(tmp_path, auth_mode=AuthMode.API_KEY, model=model))
        assert "--effort" not in cmd and "--variant" not in cmd


# -- parsing real output samples ------------------------------------------------------


def test_claude_success(tmp_path: Path) -> None:
    result, runner = run(ClaudeCodeAdapter(), tmp_path, "claude_success.json")
    assert result.succeeded and result.error is None and not result.rate_limit_events
    tokens = result.usage.tokens
    assert tokens.accounting_scheme == "anthropic"
    assert tokens.input_tokens.value == 2 + 11828 + 26625
    assert tokens.cached_input_tokens.value == 26625
    assert tokens.output_tokens.value == 49
    assert tokens.reasoning_tokens.value == 5
    assert tokens.total_tokens.value == 2 + 11828 + 26625 + 49
    assert result.usage.cost.value == pytest.approx(0.100937)
    assert result.usage.turns.value == 7
    assert result.reported_model.value == "claude-opus-5-5"
    assert "claude-haiku-5-5" in (result.reported_model.note or "")
    assert result.raw["session_id"].startswith("a78742b3")
    # The prompt is not repeated in the stored command line.
    assert "Build the API" not in result.command and "<prompt>" in result.command
    assert runner.calls[0]["workdir"] == "/workspace"
    assert runner.calls[0]["timeout"] == 600


def test_claude_usage_limit(tmp_path: Path) -> None:
    result, _ = run(ClaudeCodeAdapter(), tmp_path, "claude_usage_limit.json", exit_code=1)
    assert result.error and result.error.startswith("Usage limit reached")
    assert result.stopped_by_rate_limit
    assert result.rate_limit_events[0].message.startswith("Usage limit reached")


def test_codex_success(tmp_path: Path) -> None:
    result, _ = run(CodexAdapter(), tmp_path, "codex_success.jsonl")
    assert result.succeeded and not result.rate_limit_events
    tokens = result.usage.tokens
    assert tokens.accounting_scheme == "openai"
    assert tokens.input_tokens.value == 24763
    assert tokens.cached_input_tokens.value == 24448
    assert tokens.output_tokens.value == 122
    assert tokens.reasoning_tokens.value == 64
    assert tokens.total_tokens.value == 24763 + 122
    assert not result.usage.cost.is_available
    assert not result.usage.turns.is_available
    assert not result.reported_model.is_available
    assert result.raw["final_message"] == "Implemented the API."


def test_codex_usage_limit(tmp_path: Path) -> None:
    result, _ = run(CodexAdapter(), tmp_path, "codex_usage_limit.jsonl", exit_code=1)
    assert result.stopped_by_rate_limit
    assert len(result.rate_limit_events) == 1  # same message from error + turn.failed
    assert "hit your usage limit" in result.rate_limit_events[0].message
    assert not result.usage.tokens.input_tokens.is_available


def test_opencode_success(tmp_path: Path) -> None:
    result, _ = run(OpenCodeAdapter(), tmp_path, "opencode_success.jsonl")
    assert result.succeeded and not result.rate_limit_events
    tokens = result.usage.tokens
    assert tokens.input_tokens.value == (1200 + 800 + 100) + (100 + 2000)
    assert tokens.cached_input_tokens.value == 2800
    assert tokens.output_tokens.value == 350
    assert tokens.reasoning_tokens.value == 20
    assert result.usage.cost.value == pytest.approx(0.015)
    assert result.usage.turns.value == 2
    assert result.raw["session_id"] == "ses_1"


def test_opencode_rate_limit(tmp_path: Path) -> None:
    result, _ = run(OpenCodeAdapter(), tmp_path, "opencode_rate_limit.jsonl", exit_code=1)
    assert result.stopped_by_rate_limit
    assert "HTTP 429" in result.rate_limit_events[0].message
    assert not result.usage.tokens.input_tokens.is_available
    assert not result.usage.turns.is_available


def test_commandcode_headless_result(tmp_path: Path) -> None:
    runner = StubRunner(
        '{"type":"event","event":{"type":"run_end"}}\n'
        '{"type":"result","subtype":"success","usage":{"inputTokens":1200,'
        '"outputTokens":50,"cacheReadTokens":800,"cacheWriteTokens":100}}\n'
    )
    result = CommandCodeAdapter().run(
        task(tmp_path, model="example", reasoning_effort="low"), runner
    )
    assert result.succeeded
    assert "--yolo" in runner.calls[0]["command"]
    assert runner.calls[0]["command"][-6:] == [
        "--model",
        "example",
        "--effort",
        "low",
        "--print",
        "Build the API",
    ]
    assert result.command[-1] == "<prompt>"
    assert result.usage.tokens.input_tokens.value == 1200
    assert result.usage.tokens.cached_input_tokens.value == 800
    assert result.usage.tokens.total_tokens.value == 1250
    assert not result.reported_model.is_available


@pytest.mark.parametrize(("inputs", "expected"), [(0, None), (1200, 1200)])
def test_commandcode_error_retains_only_nonzero_usage(
    tmp_path: Path, inputs: int, expected: int | None
) -> None:
    runner = StubRunner(
        '{"type":"result","subtype":"error","error":"HTTP 429: quota exceeded",'
        f'"usage":{{"inputTokens":{inputs},"outputTokens":0,"cacheReadTokens":0}}}}\n',
        exit_code=3,
    )
    result = CommandCodeAdapter().run(task(tmp_path), runner)
    assert result.stopped_by_rate_limit
    assert result.usage.tokens.total_tokens.value == expected


def test_copilot_success(tmp_path: Path) -> None:
    runner = UsageFileRunner(
        (SAMPLES / "copilot_success.jsonl").read_text(),
        (SAMPLES / "copilot_usage.json").read_text(),
    )
    result = CopilotAdapter().run(task(tmp_path, model="mock-model"), runner)
    assert result.succeeded and result.error is None and not result.rate_limit_events
    tokens = result.usage.tokens
    # Copilot's inputTokens includes cache reads and writes.
    assert tokens.input_tokens.value == 11
    assert tokens.cached_input_tokens.value == 3
    assert tokens.output_tokens.value == 7
    assert not tokens.reasoning_tokens.is_available
    assert tokens.total_tokens.value == 11 + 7
    assert not result.usage.cost.is_available
    assert result.usage.turns.value == 1
    assert result.reported_model.value == "mock-model"
    assert result.raw["final_message"] == "Implemented the API."
    assert result.raw["result"]["exitCode"] == 0
    assert result.raw["usage_file"]["modelMetrics"]["mock-model"]["usage"]["inputTokens"] == 11
    assert result.command[-1] == "<prompt>"
    agent_call = next(call for call in runner.calls if call["command"][0] == "copilot")
    assert agent_call["workdir"] == "/workspace"
    assert any(call["command"][0] == "cat" for call in runner.calls)


def test_copilot_rate_limit(tmp_path: Path) -> None:
    result, _ = run(CopilotAdapter(), tmp_path, "copilot_rate_limit.jsonl", exit_code=1)
    assert result.stopped_by_rate_limit
    assert result.error and "rate limit" in result.error.lower()
    assert result.rate_limit_events[0].message.startswith("You have exceeded your rate limit")
    assert not result.usage.tokens.input_tokens.is_available


def test_copilot_removes_a_stale_usage_file_before_the_run(tmp_path: Path) -> None:
    # A repair attempt reuses the container: if the new attempt stops before
    # writing its summary, the previous attempt's file must not be read again.
    runner = UsageFileRunner('{"type":"result","exitCode":1,"usage":{}}\n', None, exit_code=1)
    result = CopilotAdapter().run(task(tmp_path), runner)
    commands = [call["command"] for call in runner.calls]
    assert commands[0][:2] == ["rm", "-f"]
    assert any(cmd[0] == "cat" for cmd in commands)
    assert not result.usage.tokens.input_tokens.is_available
    assert "usage_file" not in result.raw


def test_copilot_skips_usage_when_cleanup_fails(tmp_path: Path) -> None:
    # If the stale summary cannot be removed, the adapter must not read it: a
    # leftover file would otherwise be counted again for this attempt.
    class FailingCleanupRunner(UsageFileRunner):
        def run(self, command: Any, *, timeout_seconds: int, **kw: Any) -> CommandResult:
            if list(command)[:2] == ["rm", "-f"]:
                self.calls.append({"command": list(command), "timeout": timeout_seconds, **kw})
                return CommandResult(
                    command=list(command),
                    exit_code=1,
                    stdout="",
                    stderr="rm: cannot remove: Permission denied",
                    duration_seconds=0.0,
                )
            return super().run(command, timeout_seconds=timeout_seconds, **kw)

    runner = FailingCleanupRunner(
        (SAMPLES / "copilot_success.jsonl").read_text(),
        (SAMPLES / "copilot_usage.json").read_text(),
    )
    result = CopilotAdapter().run(task(tmp_path, model="mock-model"), runner)
    assert result.succeeded
    assert not any(call["command"][0] == "cat" for call in runner.calls)
    assert not result.usage.tokens.input_tokens.is_available
    assert "usage_file" not in result.raw
    assert result.raw["usage_file_error"] == "could not remove the previous usage file"


def test_copilot_failed_run_does_not_report_zero_usage(tmp_path: Path) -> None:
    usage = json.dumps(
        {
            "modelMetrics": {
                "m": {
                    "requests": {"count": 0, "cost": 0},
                    "usage": {
                        "inputTokens": 0,
                        "outputTokens": 0,
                        "cacheReadTokens": 0,
                        "cacheWriteTokens": 0,
                        "reasoningTokens": 0,
                    },
                }
            }
        }
    )
    runner = UsageFileRunner(
        '{"type":"result","sessionId":"s","exitCode":1,"usage":{}}\n', usage, exit_code=1
    )
    result = CopilotAdapter().run(task(tmp_path), runner)
    assert not result.succeeded
    for metric in (
        result.usage.tokens.input_tokens,
        result.usage.tokens.cached_input_tokens,
        result.usage.tokens.output_tokens,
        result.usage.tokens.total_tokens,
    ):
        assert not metric.is_available


def test_kilo_success(tmp_path: Path) -> None:
    result, runner = run(KiloAdapter(), tmp_path, "kilo_success.jsonl")
    assert result.succeeded and result.error is None and not result.rate_limit_events
    tokens = result.usage.tokens
    # Kilo counts cache reads outside input; the adapter adds them back.
    assert tokens.input_tokens.value == 8 + 3
    assert tokens.cached_input_tokens.value == 3
    assert tokens.output_tokens.value == 7
    assert tokens.reasoning_tokens.value == 2
    assert tokens.total_tokens.value == (8 + 3) + 7
    assert result.usage.cost.value == pytest.approx(0.015)
    assert result.usage.turns.value == 1
    assert not result.reported_model.is_available
    assert result.raw["final_message"] == "Implemented the API."
    assert result.command[-1] == "<prompt>"
    assert runner.calls[0]["workdir"] == "/workspace"


def test_kilo_rate_limit(tmp_path: Path) -> None:
    result, _ = run(KiloAdapter(), tmp_path, "kilo_rate_limit.jsonl", exit_code=1)
    assert result.stopped_by_rate_limit
    assert "HTTP 429" in result.rate_limit_events[0].message
    assert not result.usage.tokens.input_tokens.is_available


def test_cursor_success(tmp_path: Path) -> None:
    result, runner = run(CursorAdapter(), tmp_path, "cursor_success.jsonl")
    assert result.succeeded and result.error is None and not result.rate_limit_events
    tokens = result.usage.tokens
    # The pinned CLI subtracts both cache buckets before emitting inputTokens,
    # so the adapter adds them back to keep "all input, of which cached".
    assert tokens.input_tokens.value == 100 + 40 + 10
    assert tokens.cached_input_tokens.value == 40
    assert tokens.output_tokens.value == 20
    assert tokens.reasoning_tokens.value == 5
    assert tokens.total_tokens.value == (100 + 40 + 10) + 20
    assert not result.usage.cost.is_available
    assert result.usage.turns.value == 1
    assert result.reported_model.value == "Composer 2.5"
    assert result.raw["final_message"] == "Implemented the API."
    assert result.command[-1] == "<prompt>"
    assert runner.calls[0]["workdir"] == "/workspace"


def test_cursor_rate_limit(tmp_path: Path) -> None:
    result, _ = run(CursorAdapter(), tmp_path, "cursor_rate_limit.jsonl", exit_code=1)
    assert result.stopped_by_rate_limit
    assert result.error == "Usage limit reached"
    assert not result.usage.tokens.input_tokens.is_available


def test_agy_success(tmp_path: Path) -> None:
    result, runner = run(AgyAdapter(), tmp_path, "agy_success.jsonl")
    assert result.succeeded and result.error is None and not result.rate_limit_events
    tokens = result.usage.tokens
    assert tokens.accounting_scheme == "gemini"
    assert tokens.input_tokens.value == 10418
    assert tokens.cached_input_tokens.value == 8113
    assert tokens.output_tokens.value == 589
    assert tokens.reasoning_tokens.value == 551
    assert tokens.total_tokens.value == 11007
    assert not result.usage.cost.is_available
    assert result.usage.turns.value == 1
    assert "user turns" in (result.usage.turns.note or "")
    assert not result.reported_model.is_available
    assert result.raw["status"] == "SUCCESS"
    assert result.raw["conversation_id"].startswith("11111111")
    assert result.raw["init"]["agent"] == "default"
    assert result.raw["steps"] == {
        "total": 3,
        "tools": ["write_to_file"],
        "errors": 0,
    }
    # The prompt is not repeated in the stored command line.
    assert "Build the API" not in result.command and "<prompt>" in result.command
    assert runner.calls[0]["workdir"] == "/workspace"
    assert runner.calls[0]["timeout"] == 600


def test_amp_success(tmp_path: Path) -> None:
    result, runner = run(AmpAdapter(), tmp_path, "amp_success.jsonl")
    assert result.succeeded and result.error is None and not result.rate_limit_events
    assert not result.reported_failure
    tokens = result.usage.tokens
    assert tokens.accounting_scheme == "amp"
    # Amp counts cache writes and reads outside input_tokens; the adapter adds
    # them back so input_tokens means all input, of which cached_input_tokens.
    assert tokens.input_tokens.value == (1200 + 800 + 400) + 2400
    assert tokens.cached_input_tokens.value == 400 + 2400
    assert tokens.output_tokens.value == 60 + 30
    assert tokens.total_tokens.value == (1200 + 800 + 400 + 2400) + 90
    assert not tokens.reasoning_tokens.is_available
    assert not result.usage.cost.is_available
    assert result.usage.turns.value == 2
    # The init message only echoes the requested model; a routed run can use
    # several models, so the adapter never reports one.
    assert not result.reported_model.is_available
    assert result.raw["agent_mode"] == "zhipuai/glm-5.3-flash"
    assert result.raw["tool_calls"] == 1
    assert result.raw["tool_errors"] == 0
    assert result.raw["result"]["subtype"] == "success"
    assert result.command[-1] == "<prompt>"
    assert "Build the API" not in result.command
    assert runner.calls[0]["workdir"] == "/workspace"
    assert runner.calls[0]["timeout"] == 600


def test_agy_terminal_error(tmp_path: Path) -> None:
    result, _ = run(AgyAdapter(), tmp_path, "agy_error.jsonl", exit_code=1)
    assert not result.succeeded
    assert result.error and result.error.startswith("invalid model selection")
    assert "does-not-exist" in result.error
    assert not result.rate_limit_events
    for metric in (
        result.usage.tokens.input_tokens,
        result.usage.tokens.cached_input_tokens,
        result.usage.tokens.output_tokens,
        result.usage.tokens.reasoning_tokens,
        result.usage.tokens.total_tokens,
    ):
        assert not metric.is_available
    assert not result.usage.cost.is_available
    assert result.raw["status"] == "ERROR"


def test_agy_absent_usage_is_unavailable_not_zero(tmp_path: Path) -> None:
    result, _ = run(AgyAdapter(), tmp_path, "agy_absent_usage.jsonl")
    assert result.succeeded
    for metric in (
        result.usage.tokens.input_tokens,
        result.usage.tokens.cached_input_tokens,
        result.usage.tokens.output_tokens,
        result.usage.tokens.reasoning_tokens,
        result.usage.tokens.total_tokens,
    ):
        assert not metric.is_available
        assert metric.value is None
    assert not result.usage.cost.is_available
    assert result.usage.turns.value == 1


def test_agy_rate_limit_from_structured_error(tmp_path: Path) -> None:
    runner = StubRunner(
        (SAMPLES / "agy_rate_limit.jsonl").read_text(),
        exit_code=3,
        stderr=(SAMPLES / "agy_rate_limit.stderr.txt").read_text(),
    )
    result = AgyAdapter().run(task(tmp_path), runner)
    assert result.stopped_by_rate_limit
    assert "Quota exceeded" in result.rate_limit_events[0].message
    assert not result.usage.tokens.input_tokens.is_available
    assert result.raw["agy_error"]["error_code"] == 429


def test_agy_structured_rate_limit_without_text_match(tmp_path: Path) -> None:
    stdout = (
        '{"event":"result","result":{"status":"ERROR","response":"",'
        '"error":"structured failure","duration_seconds":0,"num_turns":1,'
        '"usage":{"input_tokens":0,"output_tokens":0,"thinking_tokens":0,'
        '"cache_read_tokens":0,"total_tokens":0}}}\n'
    )
    stderr = (
        'AGY_ERROR: {"short_error":"structured failure",'
        '"status":"RESOURCE_EXHAUSTED","code_kind":"grpc","retryable":true}\n'
    )
    runner = StubRunner(stdout, exit_code=3, stderr=stderr)
    result = AgyAdapter().run(task(tmp_path), runner)
    assert result.stopped_by_rate_limit
    assert result.rate_limit_events[0].message == "structured failure"
    assert result.raw["agy_error"]["status"] == "RESOURCE_EXHAUSTED"


def test_agy_in_band_error_is_not_success(tmp_path: Path) -> None:
    result, _ = run(AgyAdapter(), tmp_path, "agy_error.jsonl", exit_code=0)
    assert result.reported_failure and not result.succeeded
    assert result.error and "invalid model selection" in result.error


def test_agy_missing_result_is_an_error(tmp_path: Path) -> None:
    runner = StubRunner('{"event":"init","conversation_id":"x","init":{"cwd":"/workspace"}}\n')
    result = AgyAdapter().run(task(tmp_path), runner)
    assert result.error and "no terminal result event" in result.error
    assert result.reported_failure and not result.succeeded
    assert not result.usage.tokens.input_tokens.is_available


def test_agy_stderr_replaces_missing_result_error(tmp_path: Path) -> None:
    runner = StubRunner("", exit_code=0, stderr="Error: authentication required\n")
    result = AgyAdapter().run(task(tmp_path), runner)
    assert result.error == "Error: authentication required"
    assert result.reported_failure and not result.succeeded
    assert not result.usage.tokens.input_tokens.is_available


def test_agy_provider_is_google() -> None:
    from aicsbench.models.results import AgentRecord

    assert AgentRecord.default_provider("agy", "gemini-3.8-flash-medium") == "google"


def test_amp_result_usage_is_not_double_counted(tmp_path: Path) -> None:
    runner = StubRunner(
        '{"type":"assistant","message":{"role":"assistant","content":[],'
        '"usage":{"input_tokens":10,"cache_creation_input_tokens":20,"output_tokens":5}}}\n'
        '{"type":"result","subtype":"success","is_error":false,"num_turns":1,'
        '"usage":{"input_tokens":100,"cache_creation_input_tokens":200,'
        '"cache_read_input_tokens":300,"output_tokens":50}}\n'
    )
    result = AmpAdapter().run(task(tmp_path), runner)
    tokens = result.usage.tokens
    assert tokens.input_tokens.value == 100 + 200 + 300
    assert tokens.cached_input_tokens.value == 300
    assert tokens.output_tokens.value == 50
    assert tokens.total_tokens.value == 600 + 50


def test_amp_empty_result_usage_falls_back_to_assistant_messages(tmp_path: Path) -> None:
    runner = StubRunner(
        '{"type":"assistant","message":{"role":"assistant","content":[],'
        '"usage":{"input_tokens":10,"output_tokens":5}}}\n'
        '{"type":"result","subtype":"success","is_error":false,"num_turns":1,"usage":{}}\n'
    )
    result = AmpAdapter().run(task(tmp_path), runner)
    assert result.usage.tokens.input_tokens.value == 10
    assert result.usage.tokens.output_tokens.value == 5
    assert result.usage.tokens.total_tokens.value == 15


def test_amp_usage_limit(tmp_path: Path) -> None:
    result, _ = run(AmpAdapter(), tmp_path, "amp_usage_limit.jsonl", exit_code=1)
    assert result.stopped_by_rate_limit
    assert result.error and result.error.startswith("Out of credits")
    assert result.rate_limit_events[0].message.startswith("Out of credits")
    # Tokens consumed before the limit are real and stay recorded.
    assert result.usage.tokens.input_tokens.value == 100 + 500
    assert result.usage.tokens.total_tokens.value == 600 + 10
    assert result.usage.turns.value == 1


def test_amp_error_without_usage(tmp_path: Path) -> None:
    result, _ = run(AmpAdapter(), tmp_path, "amp_bad_model.jsonl")
    assert result.error == "Unknown model provider: bogus"
    assert not result.rate_limit_events
    # Amp exits 0 for a result error, so the error text is the only signal.
    assert result.reported_failure and not result.succeeded
    assert not result.usage.tokens.input_tokens.is_available
    assert not result.usage.tokens.output_tokens.is_available
    assert result.usage.turns.value == 0


def test_garbage_output_is_unavailable_not_zero(tmp_path: Path) -> None:
    for adapter in (
        AgyAdapter(),
        AmpAdapter(),
        ClaudeCodeAdapter(),
        CodexAdapter(),
        CopilotAdapter(),
        CursorAdapter(),
        KiloAdapter(),
        OpenCodeAdapter(),
    ):
        runner = StubRunner("segmentation fault\n", exit_code=139)
        result = adapter.run(task(tmp_path), runner)
        assert not result.succeeded
        assert not result.usage.tokens.output_tokens.is_available
        assert not result.usage.cost.is_available
        assert not result.rate_limit_events


def test_limit_text_in_stderr_is_detected(tmp_path: Path) -> None:
    runner = StubRunner("", exit_code=1, stderr="Error: 429 Too Many Requests\n")
    result = CodexAdapter().run(task(tmp_path), runner)
    assert result.stopped_by_rate_limit


@pytest.mark.parametrize(
    ("output", "version"),
    [
        ("2.1.358 (Claude Code)\n", "2.1.358"),
        ("codex-cli 0.167.2\n", "0.167.2"),
        ("1.19.5\n", "1.19.5"),
        ("1.5.14\n", "1.5.14"),
        ("0.0.1795276835-g0feb0c\n", "0.0.1795276835-g0feb0c"),
        ("7.8.40\n", "7.8.40"),
        ("2026.12.04-3564be9\n", "2026.12.04-3564be9"),
    ],
)
def test_version_parsing(output: str, version: str) -> None:
    runner = StubRunner(output)
    assert ClaudeCodeAdapter().get_version(runner) == version


def test_copilot_version_parsing_drops_the_sentence_period() -> None:
    runner = StubRunner("GitHub Copilot CLI 1.0.129.\nRun 'copilot update' to check for updates.\n")
    assert CopilotAdapter().get_version(runner) == "1.0.129"
    avail = CopilotAdapter().check_availability(runner)
    assert avail.installed and avail.version == "1.0.129" and avail.message is None


def test_availability_flags_version_drift() -> None:
    avail = ClaudeCodeAdapter().check_availability(StubRunner("2.0.0 (Claude Code)\n"))
    assert avail.installed and avail.version == "2.0.0"
    assert avail.message and "expected 2.1.358" in avail.message
    missing = CodexAdapter().check_availability(StubRunner("", exit_code=127))
    assert not missing.installed


# -- Pi -------------------------------------------------------------------------


def test_pi_is_api_key_only(tmp_path: Path) -> None:
    adapter = PiAdapter()
    assert adapter.default_auth(AuthMode.API_KEY).env == ["OPENAI_API_KEY"]
    assert PiAdapter({"api_key_env": "ANTHROPIC_API_KEY"}).default_auth(AuthMode.API_KEY).env == [
        "ANTHROPIC_API_KEY"
    ]
    assert adapter.capabilities().supported_auth_modes == (AuthMode.API_KEY,)
    with pytest.raises(ConfigurationError, match="API-key only"):
        adapter.default_auth(AuthMode.SUBSCRIPTION)
    with pytest.raises(ConfigurationError, match="API-key only"):
        adapter.build_command(task(tmp_path, model="openai/gpt-6-luna"))


def test_pi_image_layer_pins_the_npm_package() -> None:
    layer = PiAdapter().image_layer()
    assert layer.cli_version == "1.12.0"
    assert layer.requires == ["node"]
    install = " ".join(layer.install_commands)
    # The prefix is explicit: the Alpine branch symlinks the distro npm, whose
    # global prefix is not /opt/agent-node.
    assert "npm install -g --prefix /opt/agent-node --no-audit --no-fund" in install
    assert "@earendil-works/pi-coding-agent@1.12.0" in install
    assert "sed -i '1c#!/opt/agent-node/bin/node'" in install
    assert layer.env == {"PI_OFFLINE": "1"}


def test_pi_command_uses_json_mode_and_disables_discovery(tmp_path: Path) -> None:
    cmd = PiAdapter().build_command(
        task(
            tmp_path,
            model="openai/gpt-6-luna",
            reasoning_effort="high",
            auth_mode=AuthMode.API_KEY,
        )
    )
    assert cmd[:3] == ["pi", "--mode", "json"]
    assert "--print" in cmd
    for flag in (
        "--no-session",
        "--no-extensions",
        "--no-mcp",
        "--no-skills",
        "--no-prompt-templates",
        "--no-context-files",
        "--no-approve",
        "--offline",
    ):
        assert flag in cmd
    assert "--agent-dir" not in cmd
    # Pi's catalog offers a model under several providers; a direct run keeps
    # the provider/model form.
    assert cmd[cmd.index("--model") + 1] == "openai/gpt-6-luna"
    assert cmd[cmd.index("--thinking") + 1] == "high"
    assert cmd[-2:] == ["--", "Build the API"]


def test_pi_endpoint_generates_models_json(tmp_path: Path) -> None:
    endpoint = EndpointConfig(
        provider="commandcode",
        base_url="https://gateway.example.com/v1",
        api_key_env="COMMAND_CODE_API_KEY",
    )
    adapter = PiAdapter()
    task_with_endpoint = task(
        tmp_path,
        model="commandcode/deepseek-v4.1-flash",
        endpoint=endpoint,
        auth_mode=AuthMode.API_KEY,
    )
    config = adapter.provider_config(task_with_endpoint)
    entry = config["providers"]["bench"]
    assert entry["api"] == "openai-completions"
    assert entry["baseUrl"] == "https://gateway.example.com/v1"
    # Pi's documented $NAME interpolation: a variable name, never a value.
    assert entry["apiKey"] == "$COMMAND_CODE_API_KEY"
    model = entry["models"][0]
    assert model["id"] == "deepseek-v4.1-flash" and model["name"] == "deepseek-v4.1-flash"
    # No effort was requested, so the model must not be declared reasoning:
    # Pi would otherwise default to "medium" and send reasoning_effort.
    assert "reasoning" not in model and "thinkingLevelMap" not in model
    cmd = adapter.build_command(task_with_endpoint)
    assert cmd[cmd.index("--provider") + 1] == "bench"
    # --provider pins the lookup, so the generated provider's model is bare.
    assert cmd[cmd.index("--model") + 1] == "deepseek-v4.1-flash"
    assert cmd[cmd.index("--agent-dir") + 1] == "/tmp/aicsbench-pi-t1"
    # Pi's models.json reads the key by name, so it passes through unchanged.
    assert adapter.endpoint_auth(endpoint).env == ["COMMAND_CODE_API_KEY"]


def test_pi_endpoint_requires_a_model(tmp_path: Path) -> None:
    endpoint = EndpointConfig(
        provider="commandcode", base_url="https://gateway.example.com/v1", api_key_env="K"
    )
    with pytest.raises(ConfigurationError, match="explicit model"):
        PiAdapter().build_command(task(tmp_path, endpoint=endpoint, auth_mode=AuthMode.API_KEY))


def test_pi_endpoint_run_writes_the_config_outside_the_agent_env(tmp_path: Path) -> None:
    endpoint = EndpointConfig(
        provider="commandcode", base_url="https://gateway.example.com/v1", api_key_env="K"
    )
    runner = StubRunner("")
    PiAdapter().run(
        task(
            tmp_path,
            model="commandcode/deepseek-v4.1-flash",
            endpoint=endpoint,
            auth_mode=AuthMode.API_KEY,
        ),
        runner,
    )
    commands = [call["command"] for call in runner.calls]
    # 1. write models.json from an environment variable scoped to that command
    assert commands[0][0] == "sh"
    assert PI_MODELS_ENV in commands[0][2]
    assert set(runner.calls[0]["env"]) == {PI_MODELS_ENV}
    assert '"providers"' in runner.calls[0]["env"][PI_MODELS_ENV]
    # 2. the agent run itself receives no config payload
    agent_call = next(call for call in runner.calls if call["command"][0] == "pi")
    assert agent_call["env"] is None
    # 3. cleanup
    assert commands[-1][:2] == ["rm", "-rf"]


def test_pi_success(tmp_path: Path) -> None:
    result, runner = run(PiAdapter(), tmp_path, "pi_success.jsonl", auth_mode=AuthMode.API_KEY)
    assert result.succeeded and result.error is None and not result.rate_limit_events
    tokens = result.usage.tokens
    # Pi reports fresh input, cache reads and cache writes separately.
    assert tokens.input_tokens.value == (60 + 160) + 40 + 90
    assert tokens.cached_input_tokens.value == 40 + 90
    assert tokens.output_tokens.value == 20 + 40
    assert tokens.reasoning_tokens.value == 5 + 10
    assert tokens.total_tokens.value == (60 + 160 + 40 + 90) + 60
    assert not result.usage.cost.is_available
    assert result.usage.turns.value == 2
    assert result.reported_model.value == "bench/deepseek-v4.1-flash"
    assert result.raw["final_message"] == "Implemented the API."
    assert result.command[-1] == "<prompt>"
    assert runner.calls[0]["workdir"] == "/workspace"


def test_pi_error_response_is_a_failure(tmp_path: Path) -> None:
    # JSON mode exits 0 for a failed assistant response; only the event says so.
    result, _ = run(PiAdapter(), tmp_path, "pi_error.jsonl", auth_mode=AuthMode.API_KEY)
    assert not result.succeeded and result.reported_failure
    assert result.error and result.error.startswith("429:")
    assert result.stopped_by_rate_limit
    assert result.rate_limit_events[0].message.startswith("429:")
    # A failed run reports zeroed usage; that is unavailable, not zero.
    assert not result.usage.tokens.input_tokens.is_available


def test_pi_aborted_run_is_a_failure(tmp_path: Path) -> None:
    result, _ = run(PiAdapter(), tmp_path, "pi_aborted.jsonl", auth_mode=AuthMode.API_KEY)
    assert not result.succeeded and result.reported_failure
    assert result.error == "assistant response ended with stop reason 'aborted'"
    assert result.raw["agent_settled"] == {"aborted": True}
    # Tokens consumed before the abort are real and stay recorded.
    assert result.usage.tokens.input_tokens.value == 10
    assert result.usage.tokens.output_tokens.value == 2


def test_pi_stderr_launch_failure_is_recorded(tmp_path: Path) -> None:
    runner = StubRunner("", exit_code=1, stderr='Error: Model "x" is ambiguous\n')
    result = PiAdapter().run(task(tmp_path, auth_mode=AuthMode.API_KEY), runner)
    assert not result.succeeded
    assert result.raw["errors"] == []


# -- Qwen Code ------------------------------------------------------------------


def test_qwen_auth_modes() -> None:
    adapter = QwenCodeAdapter()
    assert (
        adapter.default_auth(AuthMode.SUBSCRIPTION).files[0].target
        == "/home/agent/.qwen/oauth_creds.json"
    )
    assert adapter.default_auth(AuthMode.API_KEY).env == ["OPENAI_API_KEY"]
    renamed = QwenCodeAdapter({"api_key_env": "DASHSCOPE_API_KEY"}).default_auth(AuthMode.API_KEY)
    assert renamed.env == []
    assert renamed.env_from == {"OPENAI_API_KEY": "DASHSCOPE_API_KEY"}
    assert adapter.capabilities().supported_auth_modes == (
        AuthMode.SUBSCRIPTION,
        AuthMode.API_KEY,
    )


def test_qwen_endpoint_renames_the_gateway_key() -> None:
    endpoint = EndpointConfig(
        provider="commandcode",
        base_url="https://gateway.example.com/v1",
        api_key_env="COMMAND_CODE_API_KEY",
    )
    adapter = QwenCodeAdapter()
    # Qwen Code only consults OPENAI_API_KEY for an OpenAI-compatible provider.
    auth = adapter.endpoint_auth(endpoint)
    assert auth.env == []
    assert auth.env_from == {"OPENAI_API_KEY": "COMMAND_CODE_API_KEY"}
    assert adapter.endpoint_env(task(Path("/tmp"), endpoint=endpoint)) == {}


def test_qwen_command(tmp_path: Path) -> None:
    cmd = QwenCodeAdapter().build_command(
        task(tmp_path, model="deepseek-v4.1-flash", auth_mode=AuthMode.API_KEY)
    )
    assert cmd[:5] == ["qwen", "--bare", "--output-format", "stream-json", "--yolo"]
    assert "--max-wall-time" in cmd
    assert cmd[cmd.index("--max-wall-time") + 1] == "120s"
    assert cmd[cmd.index("--auth-type") + 1] == "openai"
    assert "--openai-base-url" not in cmd
    assert cmd[cmd.index("--model") + 1] == "deepseek-v4.1-flash"
    assert cmd[-2:] == ["-p", "Build the API"]


def test_qwen_wall_time_budget_is_configurable(tmp_path: Path) -> None:
    # The CLI's own budget aborts the run (exit 55) when it is too short for a
    # coding trial, so an experiment can widen it.
    adapter = QwenCodeAdapter({"wall_time_budget_seconds": 2400})
    cmd = adapter.build_command(task(tmp_path, model="m", auth_mode=AuthMode.API_KEY))
    assert cmd[cmd.index("--max-wall-time") + 1] == "2400s"


def test_qwen_rejects_an_invalid_wall_time_budget() -> None:
    for bad in (0, -5, "120", 1.5, None, True):
        with pytest.raises(ValueError):
            QwenCodeAdapter().validate_options({"wall_time_budget_seconds": bad})


def test_qwen_subscription_selects_the_copied_oauth_credential(tmp_path: Path) -> None:
    # --bare ignores the saved auth selection, so the type must be explicit.
    cmd = QwenCodeAdapter().build_command(task(tmp_path, model="qwen3.7-max"))
    assert cmd[cmd.index("--auth-type") + 1] == "qwen-oauth"


def test_qwen_endpoint_command(tmp_path: Path) -> None:
    endpoint = EndpointConfig(
        provider="commandcode",
        base_url="https://gateway.example.com/v1",
        api_key_env="COMMAND_CODE_API_KEY",
    )
    cmd = QwenCodeAdapter().build_command(
        task(tmp_path, model="deepseek-v4.1-flash", endpoint=endpoint, auth_mode=AuthMode.API_KEY)
    )
    assert cmd[cmd.index("--openai-base-url") + 1] == "https://gateway.example.com/v1"
    assert cmd[cmd.index("--auth-type") + 1] == "openai"


def test_qwen_endpoint_requires_a_model(tmp_path: Path) -> None:
    endpoint = EndpointConfig(
        provider="commandcode", base_url="https://gateway.example.com/v1", api_key_env="K"
    )
    with pytest.raises(ConfigurationError, match="explicit model"):
        QwenCodeAdapter().build_command(
            task(tmp_path, endpoint=endpoint, auth_mode=AuthMode.API_KEY)
        )


def test_qwen_success(tmp_path: Path) -> None:
    result, runner = run(QwenCodeAdapter(), tmp_path, "qwen_success.jsonl")
    assert result.succeeded and result.error is None and not result.rate_limit_events
    tokens = result.usage.tokens
    # Qwen Code's input_tokens already includes the cached prompt tokens.
    assert tokens.input_tokens.value == 350
    assert tokens.cached_input_tokens.value == 130
    assert tokens.output_tokens.value == 60
    assert tokens.total_tokens.value == 410
    assert not result.usage.cost.is_available
    assert result.usage.turns.value == 2
    assert result.reported_model.value == "deepseek-v4.1-flash"
    assert result.raw["final_message"] == "Implemented the API."
    assert result.command[-1] == "<prompt>"


def test_qwen_rate_limit_is_reported_not_retried(tmp_path: Path) -> None:
    # Qwen Code retries 429s itself; the retry record is the only limit signal
    # once the CLI's own wall-clock budget aborts the run.
    runner = StubRunner(
        (SAMPLES / "qwen_rate_limit.jsonl").read_text(),
        exit_code=55,
        stderr=(SAMPLES / "qwen_rate_limit.stderr.txt").read_text(),
    )
    result = QwenCodeAdapter().run(task(tmp_path), runner)
    assert not result.succeeded
    assert result.stopped_by_rate_limit
    assert "attempt 1/10" in result.rate_limit_events[0].message
    assert result.raw["budget_exceeded"] is True
    assert not result.usage.tokens.input_tokens.is_available


def test_qwen_failure_result_is_a_failure_even_when_it_exits_zero(tmp_path: Path) -> None:
    runner = StubRunner(
        '[{"type":"result","subtype":"error_during_execution","is_error":true,'
        '"num_turns":0,"usage":{"input_tokens":0,"output_tokens":0},'
        '"error":{"message":"Missing API key for openai auth"}}]'
    )
    result = QwenCodeAdapter().run(task(tmp_path), runner)
    assert not result.succeeded and result.reported_failure
    assert result.error == "Missing API key for openai auth"
    for metric in (
        result.usage.tokens.input_tokens,
        result.usage.tokens.output_tokens,
        result.usage.tokens.total_tokens,
    ):
        assert not metric.is_available


# -- Goose ---------------------------------------------------------------------


def test_goose_is_api_key_only(tmp_path: Path) -> None:
    adapter = GooseAdapter()
    assert adapter.default_auth(AuthMode.API_KEY).env == ["OPENAI_API_KEY"]
    renamed = GooseAdapter({"api_key_env": "ANTHROPIC_API_KEY"}).default_auth(AuthMode.API_KEY)
    assert renamed.env == []
    assert renamed.env_from == {"OPENAI_API_KEY": "ANTHROPIC_API_KEY"}
    assert adapter.capabilities().supported_auth_modes == (AuthMode.API_KEY,)
    with pytest.raises(ConfigurationError, match="API-key only"):
        adapter.default_auth(AuthMode.SUBSCRIPTION)


def test_goose_image_layer_pins_the_release_tarball() -> None:
    layer = GooseAdapter().image_layer()
    assert layer.cli_version == "1.64.0"
    assert layer.requires == []
    install = " ".join(layer.install_commands)
    assert (
        "https://github.com/aaif-goose/goose/releases/download/v1.64.0/"
        "goose-$arch-unknown-linux-gnu.tar.gz"
    ) in install
    assert "x86_64|amd64) arch=x86_64" in install
    assert "aarch64|arm64) arch=aarch64" in install
    assert "tar -xzf /tmp/goose.tar.gz -C /tmp/goose-pkg" in install
    assert "install -m 0755 /tmp/goose-pkg/goose /usr/local/bin/goose" in install
    assert "goose --version" in install
    assert "latest" not in install and "stable" not in install


def test_goose_command_requires_a_model_and_pins_the_provider(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError, match="explicit model"):
        GooseAdapter().build_command(task(tmp_path))
    cmd = GooseAdapter().build_command(task(tmp_path, model="deepseek-v4.1-flash"))
    assert cmd[:7] == [
        "goose",
        "run",
        "--output-format",
        "json",
        "--no-session",
        "--quiet",
        "--no-profile",
    ]
    assert cmd[cmd.index("--with-builtin") + 1] == "developer"
    assert cmd[cmd.index("--provider") + 1] == "openai"
    assert cmd[cmd.index("--model") + 1] == "deepseek-v4.1-flash"
    assert cmd[-2:] == ["-t", "Build the API"]


def test_goose_endpoint_env_and_auth(tmp_path: Path) -> None:
    endpoint = EndpointConfig(
        provider="commandcode",
        base_url="https://gateway.example.com/v1",
        api_key_env="COMMAND_CODE_API_KEY",
    )
    adapter = GooseAdapter()
    task_with_endpoint = task(
        tmp_path,
        model="commandcode/deepseek-v4.1-flash",
        endpoint=endpoint,
        auth_mode=AuthMode.API_KEY,
    )
    assert adapter.endpoint_env(task_with_endpoint) == {
        "OPENAI_HOST": "https://gateway.example.com",
        "OPENAI_BASE_PATH": "v1/chat/completions",
    }
    auth = adapter.endpoint_auth(endpoint)
    # Goose's built-in OpenAI provider only reads OPENAI_API_KEY.
    assert auth.env == []
    assert auth.env_from == {"OPENAI_API_KEY": "COMMAND_CODE_API_KEY"}
    cmd = adapter.build_command(task_with_endpoint)
    assert cmd[cmd.index("--provider") + 1] == "openai"
    # Goose selects the built-in OpenAI provider; the prefix is the label only.
    assert cmd[cmd.index("--model") + 1] == "deepseek-v4.1-flash"


@pytest.mark.parametrize(
    ("base_url", "host", "path"),
    [
        ("https://gateway.example.com/v1", "https://gateway.example.com", "v1/chat/completions"),
        ("https://gw.example.com/api/v1", "https://gw.example.com", "api/v1/chat/completions"),
        (
            "https://gw.example.com/v1/chat/completions",
            "https://gw.example.com",
            "v1/chat/completions",
        ),
        ("http://litellm:4000", "http://litellm:4000", "v1/chat/completions"),
    ],
)
def test_goose_base_url_split(base_url: str, host: str, path: str) -> None:
    assert split_base_url(base_url) == (host, path)


def test_goose_endpoint_requires_a_model(tmp_path: Path) -> None:
    endpoint = EndpointConfig(
        provider="commandcode", base_url="https://gateway.example.com/v1", api_key_env="K"
    )
    with pytest.raises(ConfigurationError, match="explicit model"):
        GooseAdapter().build_command(task(tmp_path, endpoint=endpoint, auth_mode=AuthMode.API_KEY))


def test_goose_success(tmp_path: Path) -> None:
    result, runner = run(GooseAdapter(), tmp_path, "goose_success.json", auth_mode=AuthMode.API_KEY)
    assert result.succeeded and result.error is None and not result.rate_limit_events
    tokens = result.usage.tokens
    assert tokens.input_tokens.value == 350
    assert tokens.cached_input_tokens.value == 130
    assert tokens.output_tokens.value == 60
    assert tokens.total_tokens.value == 410
    assert not result.usage.cost.is_available
    assert not result.usage.turns.is_available
    assert result.reported_model.value == "deepseek-v4.1-flash"
    assert result.raw["final_message"] == "Implemented the API."
    assert result.raw["tool_calls"] == 1
    assert result.command[-1] == "<prompt>"
    assert runner.calls[0]["workdir"] == "/workspace"


def test_goose_rate_limit(tmp_path: Path) -> None:
    result, _ = run(
        GooseAdapter(),
        tmp_path,
        "goose_rate_limit.json",
        exit_code=1,
        auth_mode=AuthMode.API_KEY,
    )
    assert not result.succeeded and result.reported_failure
    assert result.stopped_by_rate_limit
    assert result.rate_limit_events[0].message.startswith(
        "Ran into this error: Rate limit exceeded"
    )
    for metric in (
        result.usage.tokens.input_tokens,
        result.usage.tokens.output_tokens,
        result.usage.tokens.total_tokens,
    ):
        assert not metric.is_available


def test_goose_stream_json_complete_record(tmp_path: Path) -> None:
    # stream-json prints the messages as JSONL and totals in a `complete` record.
    runner = StubRunner(
        '{"type":"message","message":{"role":"assistant","content":[{"type":"text",'
        '"text":"Implemented the API."}],"metadata":{"inference":{"provider":"openai",'
        '"requestedModel":"deepseek-v4.1-flash"}}}}\n'
        '{"type":"complete","total_tokens":410,"input_tokens":350,"output_tokens":60,'
        '"cache_read_input_tokens":130,"cache_write_input_tokens":0}\n'
    )
    result = GooseAdapter().run(
        task(tmp_path, auth_mode=AuthMode.API_KEY, model="deepseek-v4.1-flash"), runner
    )
    assert result.succeeded
    assert result.usage.tokens.input_tokens.value == 350
    assert result.usage.tokens.total_tokens.value == 410
    assert result.reported_model.value == "deepseek-v4.1-flash"


def test_qwen_stderr_retry_line_is_a_limit_without_an_event(tmp_path: Path) -> None:
    # A budget abort can truncate the stream before the retry record is flushed.
    runner = StubRunner(
        '{"type":"system","subtype":"init","session_id":"s","model":"m"}\n',
        exit_code=55,
        stderr="Retrying in 60s (attempt 1/10): [API Error: 429 Too Many Requests]\n",
    )
    result = QwenCodeAdapter().run(task(tmp_path), runner)
    assert result.stopped_by_rate_limit
    assert "429" in result.rate_limit_events[0].message


def test_pi_endpoint_preserves_slashes_inside_a_model_id(tmp_path: Path) -> None:
    endpoint = EndpointConfig(
        provider="litellm", base_url="https://gw.example.com/v1", api_key_env="K"
    )
    adapter = PiAdapter()
    # A gateway model ID may itself contain a slash; only the endpoint's own
    # provider label is stripped.
    labelled = task(
        tmp_path, model="litellm/team/model-v1", endpoint=endpoint, auth_mode=AuthMode.API_KEY
    )
    assert adapter.command_model(labelled) == "team/model-v1"
    assert adapter.provider_config(labelled)["providers"]["bench"]["models"][0]["id"] == (
        "team/model-v1"
    )
    unlabelled = task(
        tmp_path, model="team/model-v1", endpoint=endpoint, auth_mode=AuthMode.API_KEY
    )
    assert adapter.command_model(unlabelled) == "team/model-v1"


def test_goose_endpoint_preserves_slashes_inside_a_model_id(tmp_path: Path) -> None:
    endpoint = EndpointConfig(
        provider="litellm", base_url="https://gw.example.com/v1", api_key_env="K"
    )
    adapter = GooseAdapter()
    labelled = task(
        tmp_path, model="litellm/team/model-v1", endpoint=endpoint, auth_mode=AuthMode.API_KEY
    )
    assert adapter.command_model(labelled) == "team/model-v1"
    unlabelled = task(
        tmp_path, model="team/model-v1", endpoint=endpoint, auth_mode=AuthMode.API_KEY
    )
    assert adapter.command_model(unlabelled) == "team/model-v1"


def test_pi_recovered_retry_is_not_a_failure(tmp_path: Path) -> None:
    # Pi retries an assistant turn itself; an earlier failed message_end that a
    # retry recovered from must not fail the trial.
    stdout = (
        '{"type":"session","id":"s"}\n'
        '{"type":"message_end","message":{"role":"assistant","content":[],'
        '"stopReason":"error","errorMessage":"429 Too Many Requests",'
        '"provider":"bench","model":"m","usage":{"input":10,"output":0}}}\n'
        '{"type":"message_end","message":{"role":"assistant",'
        '"content":[{"type":"text","text":"Done."}],"stopReason":"stop",'
        '"provider":"bench","model":"m","usage":{"input":20,"output":5}}}\n'
        '{"type":"agent_settled","aborted":false}\n'
    )
    result = PiAdapter().run(task(tmp_path, auth_mode=AuthMode.API_KEY), StubRunner(stdout))
    assert result.succeeded and result.error is None
    assert not result.rate_limit_events
    # Usage still counts both attempts.
    assert result.usage.tokens.input_tokens.value == 30


def test_qwen_recovered_retry_is_not_a_failure(tmp_path: Path) -> None:
    stdout = (
        '{"type":"system","subtype":"init","session_id":"s","model":"m"}\n'
        '{"type":"system","subtype":"retry","data":{"reason":"retry","attempt":1,'
        '"maxRetries":10,"delayMs":60000}}\n'
        '{"type":"result","subtype":"success","is_error":false,"num_turns":1,'
        '"usage":{"input_tokens":10,"output_tokens":2,"total_tokens":12}}\n'
    )
    result = QwenCodeAdapter().run(task(tmp_path), StubRunner(stdout))
    assert result.succeeded and result.error is None
    # A recovered limit stays a non-fatal event; it does not pause the run.
    assert not result.stopped_by_rate_limit


def test_qwen_non_limit_retry_is_not_a_rate_limit(tmp_path: Path) -> None:
    # Qwen retries model fallback and stream recovery too; only a real limit
    # may become a rate-limit event.
    stdout = (
        '{"type":"system","subtype":"init","session_id":"s","model":"m"}\n'
        '{"type":"system","subtype":"retry","data":{"reason":"fallback",'
        '"attempt":1,"maxRetries":10,"delayMs":1000}}\n'
    )
    result = QwenCodeAdapter().run(
        task(tmp_path), StubRunner(stdout, exit_code=55, stderr="Run aborted: wall-clock budget\n")
    )
    assert not result.succeeded
    assert not result.rate_limit_events


def test_goose_recovered_historical_error_is_not_a_failure(tmp_path: Path) -> None:
    # A context-length diagnostic can remain after compaction and a successful
    # retry; the terminal status decides the run.
    document = {
        "messages": [
            {
                "role": "assistant",
                "content": [
                    {
                        "type": "error",
                        "kind": "context_length",
                        "message": "Context length exceeded",
                    }
                ],
            },
            {"role": "assistant", "content": [{"type": "text", "text": "Done."}]},
        ],
        "metadata": {
            "status": "completed",
            "total_tokens": 10,
            "input_tokens": 8,
            "output_tokens": 2,
            "cache_read_input_tokens": 0,
        },
    }
    result = GooseAdapter().run(
        task(tmp_path, auth_mode=AuthMode.API_KEY, model="m"),
        StubRunner(json.dumps(document)),
    )
    assert result.succeeded and result.error is None
    assert result.raw["diagnostics"] == ["Context length exceeded"]


def test_pi_endpoint_declares_reasoning_only_when_an_effort_is_requested(tmp_path: Path) -> None:
    endpoint = EndpointConfig(
        provider="commandcode", base_url="https://gateway.example.com/v1", api_key_env="K"
    )
    adapter = PiAdapter()
    base = task(
        tmp_path,
        model="commandcode/deepseek-v4.1-flash",
        endpoint=endpoint,
        auth_mode=AuthMode.API_KEY,
    )
    # Without an effort, Pi would default the level to medium and send
    # reasoning_effort to an endpoint model that may not reason.
    quiet = adapter.provider_config(base)["providers"]["bench"]["models"][0]
    assert "reasoning" not in quiet and "thinkingLevelMap" not in quiet
    loud = adapter.provider_config(base.model_copy(update={"reasoning_effort": "high"}))[
        "providers"
    ]["bench"]["models"][0]
    assert loud["reasoning"] is True
    assert loud["thinkingLevelMap"]["high"] == "high"


# -- Junie ---------------------------------------------------------------------


def test_junie_is_api_key_only_and_needs_an_endpoint(tmp_path: Path) -> None:
    adapter = JunieAdapter()
    with pytest.raises(ConfigurationError, match="API-key only"):
        adapter.default_auth(AuthMode.SUBSCRIPTION)
    assert adapter.default_auth(AuthMode.API_KEY).env == ["JUNIE_API_KEY"]
    # Junie has no default model that would run through a gateway.
    with pytest.raises(ConfigurationError, match="custom model endpoint"):
        adapter.build_command(task(tmp_path, auth_mode=AuthMode.API_KEY))


def test_junie_image_layer_pins_the_release_archive() -> None:
    layer = JunieAdapter().image_layer()
    assert layer.cli_version == "4327.12"
    assert layer.requires == ["unzip"]
    install = "\n".join(layer.install_commands)
    assert (
        "https://github.com/JetBrains/junie/releases/download/4327.12/"
        "junie-release-4327.12-linux-$arch.zip"
    ) in install
    assert "unzip -q /tmp/junie.zip -d /opt/junie" in install
    assert 'exec /opt/junie/junie "$@"' in install
    assert layer.env["JUNIE_SKIP_UPDATE_CHECK"] == "true"


def test_junie_command_and_generated_profile(tmp_path: Path) -> None:
    endpoint = EndpointConfig(
        provider="commandcode",
        base_url="https://gateway.example.com/v1",
        api_key_env="COMMAND_CODE_API_KEY",
        wire_api="chat",
    )
    adapter = JunieAdapter()
    subject = task(
        tmp_path,
        model="commandcode/deepseek-v4.1-flash",
        reasoning_effort="high",
        endpoint=endpoint,
        auth_mode=AuthMode.API_KEY,
    )
    cmd = adapter.build_command(subject)
    assert cmd[:2] == ["junie", "--model"]
    assert cmd[cmd.index("--model") + 1] == "custom:aicsbench"
    assert cmd[cmd.index("--output-format") + 1] == "json"
    assert "--skip-update-check" in cmd
    assert cmd[cmd.index("--model-location") + 1] == "/tmp/aicsbench-junie-t1"
    assert cmd[cmd.index("--effort") + 1] == "high"
    assert cmd[-2:] == ["--task", "Build the API"]
    profile = adapter.model_profile(subject)
    # baseUrl is the complete request URL: Junie appends no path.
    assert profile["baseUrl"] == "https://gateway.example.com/v1/chat/completions"
    assert profile["apiType"] == "OpenAICompletion"
    # The key is a variable reference, never a value.
    assert profile["apiKey"] == "${COMMAND_CODE_API_KEY}"
    assert profile["id"] == "deepseek-v4.1-flash"
    assert profile["efforts"] == list(EFFORTS) and profile["defaultEffort"] == "high"
    # The key's variable name reaches the container, never its value.
    assert adapter.endpoint_auth(endpoint).env == ["COMMAND_CODE_API_KEY"]


@pytest.mark.parametrize(
    ("wire", "url", "api_type", "path"),
    [
        ("chat", "https://gw.example.com/v1", "OpenAICompletion", "chat/completions"),
        ("responses", "https://gw.example.com/v1", "OpenAIResponses", "responses"),
        ("anthropic", "https://gw.example.com/v1", "Anthropic", "messages"),
        ("chat", "https://gw.example.com/v1/chat/completions", "OpenAICompletion", None),
    ],
)
def test_junie_wire_formats_and_full_urls(
    tmp_path: Path, wire: str, url: str, api_type: str, path: str | None
) -> None:
    endpoint = EndpointConfig(
        provider="commandcode",
        base_url=url,
        api_key_env="K",
        wire_api=wire,  # type: ignore[arg-type]
    )
    adapter = JunieAdapter()
    subject = task(tmp_path, model="commandcode/m", endpoint=endpoint, auth_mode=AuthMode.API_KEY)
    profile = adapter.model_profile(subject)
    assert profile["apiType"] == api_type
    expected = f"{url}/{path}" if path else url
    assert profile["baseUrl"] == expected
    # A full path is never doubled, and no other path is appended twice.
    assert profile["baseUrl"].count("/chat/completions") <= 1


def test_junie_needs_a_wire_format_and_a_model(tmp_path: Path) -> None:
    adapter = JunieAdapter()
    no_wire = EndpointConfig(provider="gw", base_url="https://gw.example.com/v1", api_key_env="K")
    with pytest.raises(ConfigurationError, match="wire_api"):
        adapter.build_command(
            task(tmp_path, model="gw/m", endpoint=no_wire, auth_mode=AuthMode.API_KEY)
        )
    chat = no_wire.model_copy(update={"wire_api": "chat"})
    with pytest.raises(ConfigurationError, match="explicit model"):
        adapter.build_command(task(tmp_path, endpoint=chat, auth_mode=AuthMode.API_KEY))


def test_junie_success(tmp_path: Path) -> None:
    endpoint = EndpointConfig(
        provider="commandcode",
        base_url="https://gateway.example.com/v1",
        api_key_env="K",
        wire_api="chat",
    )
    result, runner = run(
        JunieAdapter(),
        tmp_path,
        "junie_success.json",
        model="commandcode/deepseek-v4.1-flash",
        endpoint=endpoint,
        auth_mode=AuthMode.API_KEY,
    )
    assert result.succeeded and result.error is None and not result.rate_limit_events
    tokens = result.usage.tokens
    # The gateway sent 780 input of which 260 cached; Junie reports the fresh
    # 520 and the 260 cache hits separately, so the adapter adds them back.
    assert tokens.input_tokens.value == 780
    assert tokens.cached_input_tokens.value == 260
    assert tokens.output_tokens.value == 120
    assert tokens.total_tokens.value == 900
    assert result.usage.turns.value == 5
    assert result.usage.cost.value == 0.0
    assert result.reported_model.value == "deepseek-v4.1-flash"
    assert result.raw["result"].startswith("Created PROBE.txt.")
    # The profile was written to a shell-scoped env var, then removed.
    write = runner.calls[0]
    assert write["env"]["AICSBENCH_JUNIE_PROFILE_JSON"].startswith("{")
    assert runner.calls[-1]["command"][:2] == ["rm", "-rf"]
    assert "<prompt>" in result.command and "Build the API" not in " ".join(result.command)


def test_junie_anthropic_input_is_not_double_counted(tmp_path: Path) -> None:
    # The Anthropic wire format already counts cache reads inside input.
    endpoint = EndpointConfig(
        provider="commandcode",
        base_url="https://gateway.example.com/v1",
        api_key_env="K",
        wire_api="anthropic",
    )
    stdout = json.dumps(
        {
            "sessionId": "s",
            "result": "Done.",
            "changes": [],
            "llmUsage": [
                {
                    "model": "claude-sonnet-5-5",
                    "calls": 2,
                    "cost": 0.0,
                    "inputTokens": 780,
                    "cacheInputTokens": 260,
                    "cacheCreateTokens": 0,
                    "outputTokens": 120,
                }
            ],
        }
    )
    result = JunieAdapter().run(
        task(
            tmp_path,
            model="commandcode/claude-sonnet-5-5",
            endpoint=endpoint,
            auth_mode=AuthMode.API_KEY,
        ),
        StubRunner(stdout),
    )
    assert result.usage.tokens.input_tokens.value == 780
    assert result.usage.tokens.cached_input_tokens.value == 260


def test_junie_rate_limit_is_reported_and_zero_usage_stays_unavailable(
    tmp_path: Path,
) -> None:
    endpoint = EndpointConfig(
        provider="commandcode",
        base_url="https://gateway.example.com/v1",
        api_key_env="K",
        wire_api="chat",
    )
    result, _ = run(
        JunieAdapter(),
        tmp_path,
        "junie_rate_limit.json",
        exit_code=1,
        model="commandcode/deepseek-v4.1-flash",
        endpoint=endpoint,
        auth_mode=AuthMode.API_KEY,
    )
    assert not result.succeeded and result.reported_failure
    assert result.stopped_by_rate_limit
    assert "429" in result.rate_limit_events[0].message
    for metric in (
        result.usage.tokens.input_tokens,
        result.usage.tokens.output_tokens,
        result.usage.tokens.total_tokens,
    ):
        assert not metric.is_available
    assert not result.reported_model.is_available


def test_junie_exit_zero_without_a_result_fails_the_run(tmp_path: Path) -> None:
    # The observed builds exit 0 for a failed run; only `errors` and the
    # missing `result` mark it.
    endpoint = EndpointConfig(
        provider="commandcode",
        base_url="https://gateway.example.com/v1",
        api_key_env="K",
        wire_api="chat",
    )
    result = JunieAdapter().run(
        task(
            tmp_path,
            model="commandcode/m",
            endpoint=endpoint,
            auth_mode=AuthMode.API_KEY,
        ),
        StubRunner(""),
    )
    assert not result.succeeded and result.reported_failure
    assert result.error == "junie did not report a result"


def test_junie_time_limit_and_max_steps_are_options(tmp_path: Path) -> None:
    endpoint = EndpointConfig(
        provider="commandcode",
        base_url="https://gateway.example.com/v1",
        api_key_env="K",
        wire_api="chat",
    )
    adapter = JunieAdapter({"max_steps": 12, "time_limit_seconds": 900})
    subject = task(tmp_path, model="commandcode/m", endpoint=endpoint, auth_mode=AuthMode.API_KEY)
    assert adapter.build_command(subject)[-4:-2] == ["--max-steps", "12"]
    assert adapter.endpoint_env(subject) == {"JUNIE_TIME_LIMIT": "900"}
    with pytest.raises(ValueError, match="positive integer"):
        JunieAdapter({"max_steps": 0}).validate_options({"max_steps": 0})
    with pytest.raises(ValueError, match="unknown junie options"):
        JunieAdapter().validate_options({"nope": 1})


# -- Trae Agent ----------------------------------------------------------------


def test_trae_is_api_key_only_and_needs_an_endpoint(tmp_path: Path) -> None:
    adapter = TraeAgentAdapter()
    with pytest.raises(ConfigurationError, match="API-key only"):
        adapter.default_auth(AuthMode.SUBSCRIPTION)
    with pytest.raises(ConfigurationError, match="custom model endpoint"):
        adapter.build_command(task(tmp_path, auth_mode=AuthMode.API_KEY))


def test_trae_image_layer_pins_the_commit() -> None:
    layer = TraeAgentAdapter().image_layer()
    # Upstream publishes no tags: the pin is a commit SHA.
    assert layer.cli_version == "e839e559ac61bdd0e057c375dd1dee391fee797d"
    install = "\n".join(layer.install_commands)
    assert (
        "trae-agent @ git+https://github.com/bytedance/trae-agent.git"
        "@e839e559ac61bdd0e057c375dd1dee391fee797d"
    ) in install
    assert layer.requires == ["git"]
    # The pinned tree-sitter-languages has no 3.13 wheel and the import path
    # needs docker and pexpect.
    assert "uv venv --python 3.12 /opt/trae" in install
    assert "pydantic==2.11.7" in install
    assert "docker>=7.1.0" in install and "pexpect>=4.9.0" in install


@pytest.mark.parametrize(
    ("wire", "provider", "sdk_path"),
    [
        ("chat", "openrouter", "/chat/completions"),
        ("responses", "openai", "/responses"),
        ("anthropic", "anthropic", "/v1/messages"),
    ],
)
def test_trae_wire_format_selects_the_provider(
    tmp_path: Path, wire: str, provider: str, sdk_path: str
) -> None:
    endpoint = EndpointConfig(
        provider="commandcode",
        base_url=f"https://gateway.example.com/v1{sdk_path}",
        api_key_env="COMMAND_CODE_API_KEY",
        wire_api=wire,  # type: ignore[arg-type]
    )
    adapter = TraeAgentAdapter()
    subject = task(
        tmp_path, model="commandcode/team/model-v1", endpoint=endpoint, auth_mode=AuthMode.API_KEY
    )
    cmd = adapter.build_command(subject)
    assert cmd[:2] == ["trae-cli", "run"]
    assert cmd[cmd.index("--config-file") + 1] == "/tmp/aicsbench-trae-t1.yaml"
    assert cmd[cmd.index("--trajectory-file") + 1] == "/tmp/aicsbench-trae-t1-trajectory.json"
    assert cmd[cmd.index("--working-dir") + 1] == "/workspace"
    document = adapter.config_document(subject)
    assert document["model_providers"] == {
        provider: {"api_key": "from-environment", "provider": provider}
    }
    # The model ID keeps its own slashes; only the endpoint label is stripped.
    assert document["models"]["bench"]["model"] == "team/model-v1"
    assert document["agents"]["trae_agent"]["tools"] == [
        "bash",
        "str_replace_based_edit_tool",
        "task_done",
    ]
    # The SDK base URL drops the path the provider appends itself.
    assert adapter.endpoint_env(subject) == {
        _BASE_URL_ENV[provider]: "https://gateway.example.com/v1"
    }
    # The key's variable name is the provider's own; its value never appears.
    assert adapter.endpoint_auth(endpoint).env_from == {
        _API_KEY_ENV[provider]: "COMMAND_CODE_API_KEY"
    }


def test_trae_success(tmp_path: Path) -> None:
    endpoint = EndpointConfig(
        provider="commandcode",
        base_url="https://gateway.example.com/v1",
        api_key_env="K",
        wire_api="responses",
    )

    class TrajectoryRunner(StubRunner):
        def run(self, command: Any, *, timeout_seconds: int, **kw: Any) -> Any:
            if list(command)[:2] == ["cat", "/tmp/aicsbench-trae-t1-trajectory.json"]:
                self.calls.append({"command": list(command), "timeout": timeout_seconds, **kw})
                return CommandResult(
                    command=list(command),
                    exit_code=0,
                    stdout=(SAMPLES / "trae_success.json").read_text(),
                    stderr="",
                    duration_seconds=0.0,
                )
            return super().run(command, timeout_seconds=timeout_seconds, **kw)

    result = TraeAgentAdapter().run(
        task(
            tmp_path,
            model="commandcode/deepseek-v4.1-flash",
            endpoint=endpoint,
            auth_mode=AuthMode.API_KEY,
        ),
        TrajectoryRunner(""),
    )
    assert result.succeeded and not result.reported_failure
    tokens = result.usage.tokens
    # Two calls: 120+300 input (40+100 cached), 20+40 output.
    assert tokens.input_tokens.value == 420
    assert tokens.cached_input_tokens.value == 140
    assert tokens.output_tokens.value == 60
    assert tokens.total_tokens.value == 480
    assert result.usage.turns.value == 2
    assert not result.usage.cost.is_available
    assert result.reported_model.value == "deepseek-v4.1-flash"


def test_trae_rate_limit_comes_from_stdout_and_fails_the_run(tmp_path: Path) -> None:
    # Trae's retry helper logs the 429 on stdout and the CLI exits 0; the
    # trajectory only records `success: false` and `Connection error.`.
    endpoint = EndpointConfig(
        provider="commandcode",
        base_url="https://gateway.example.com/v1",
        api_key_env="K",
        wire_api="responses",
    )

    class TrajectoryRunner(StubRunner):
        def run(self, command: Any, *, timeout_seconds: int, **kw: Any) -> Any:
            if list(command)[:2] == ["cat", "/tmp/aicsbench-trae-t1-trajectory.json"]:
                self.calls.append({"command": list(command), "timeout": timeout_seconds, **kw})
                return CommandResult(
                    command=list(command),
                    exit_code=0,
                    stdout=(SAMPLES / "trae_rate_limit.json").read_text(),
                    stderr="",
                    duration_seconds=0.0,
                )
            return super().run(command, timeout_seconds=timeout_seconds, **kw)

    result = TraeAgentAdapter().run(
        task(
            tmp_path,
            model="commandcode/m",
            endpoint=endpoint,
            auth_mode=AuthMode.API_KEY,
        ),
        TrajectoryRunner((SAMPLES / "trae_rate_limit.stdout.txt").read_text()),
    )
    assert not result.succeeded and result.reported_failure
    assert result.stopped_by_rate_limit
    assert "429" in result.rate_limit_events[0].message
    assert not result.usage.tokens.input_tokens.is_available


def test_trae_without_a_trajectory_fails_the_run(tmp_path: Path) -> None:
    endpoint = EndpointConfig(
        provider="commandcode",
        base_url="https://gateway.example.com/v1",
        api_key_env="K",
        wire_api="responses",
    )
    result = TraeAgentAdapter().run(
        task(
            tmp_path,
            model="commandcode/m",
            endpoint=endpoint,
            auth_mode=AuthMode.API_KEY,
        ),
        StubRunner(""),
    )
    assert not result.succeeded
    assert result.raw["errors"] == ["trae did not write a trajectory"]


# -- CodeBuddy -----------------------------------------------------------------


def test_codebuddy_is_api_key_only_and_needs_an_endpoint(tmp_path: Path) -> None:
    adapter = CodeBuddyAdapter()
    with pytest.raises(ConfigurationError, match="API-key only"):
        adapter.default_auth(AuthMode.SUBSCRIPTION)
    with pytest.raises(ConfigurationError, match="custom model endpoint"):
        adapter.build_command(task(tmp_path, auth_mode=AuthMode.API_KEY))


def test_codebuddy_image_layer_pins_the_npm_package() -> None:
    layer = CodeBuddyAdapter().image_layer()
    assert layer.cli_version == "2.192.0"
    assert "npm install -g --no-audit --no-fund @tencent-ai/codebuddy-code@2.192.0" in (
        "\n".join(layer.install_commands)
    )
    assert layer.env["CODEBUDDY_DISABLE_BACKGROUND_TASKS"] == "1"


def test_codebuddy_command_and_generated_models_json(tmp_path: Path) -> None:
    endpoint = EndpointConfig(
        provider="commandcode",
        base_url="https://gateway.example.com/v1",
        api_key_env="COMMAND_CODE_API_KEY",
    )
    adapter = CodeBuddyAdapter()
    subject = task(
        tmp_path,
        model="commandcode/deepseek-v4.1-flash",
        reasoning_effort="high",
        endpoint=endpoint,
        auth_mode=AuthMode.API_KEY,
    )
    cmd = adapter.build_command(subject)
    assert cmd[:2] == ["codebuddy", "-p"]
    assert cmd[2] == "Build the API"
    assert cmd[cmd.index("--output-format") + 1] == "stream-json"
    assert cmd[cmd.index("--model") + 1] == "deepseek-v4.1-flash"
    assert "-y" in cmd
    assert cmd[cmd.index("--permission-mode") + 1] == "bypassPermissions"
    assert cmd[cmd.index("--effort") + 1] == "high"
    entry = adapter.models_config(subject)["models"][0]
    # Chat needs the complete request path, and the key is a variable name.
    assert entry["url"] == "https://gateway.example.com/v1/chat/completions"
    assert entry["apiKey"] == "${COMMAND_CODE_API_KEY}"
    assert entry["supportsToolCall"] is True and entry["supportsReasoning"] is True
    # CODEBUDDY_BASE_URL is the product gateway, not a custom model provider.
    assert "CODEBUDDY_BASE_URL" not in adapter.endpoint_env(subject)
    # A custom model still needs the platform session next to the gateway key.
    assert adapter.endpoint_auth(endpoint).env == [
        "COMMAND_CODE_API_KEY",
        "CODEBUDDY_AUTH_TOKEN",
    ]


def test_codebuddy_responses_entry_takes_a_base_url(tmp_path: Path) -> None:
    endpoint = EndpointConfig(
        provider="commandcode",
        base_url="https://gateway.example.com/v1/responses",
        api_key_env="K",
        wire_api="responses",
    )
    adapter = CodeBuddyAdapter()
    entry = adapter.models_config(
        task(tmp_path, model="commandcode/m", endpoint=endpoint, auth_mode=AuthMode.API_KEY)
    )["models"][0]
    assert entry["api"] == "openai-responses"
    assert entry["url"] == "https://gateway.example.com/v1"


def test_codebuddy_rejects_an_undocumented_anthropic_wire(tmp_path: Path) -> None:
    endpoint = EndpointConfig(
        provider="commandcode",
        base_url="https://gateway.example.com/v1",
        api_key_env="K",
        wire_api="anthropic",
    )
    with pytest.raises(ConfigurationError, match="Anthropic"):
        CodeBuddyAdapter().models_config(
            task(tmp_path, model="commandcode/m", endpoint=endpoint, auth_mode=AuthMode.API_KEY)
        )


def test_codebuddy_success_usage_is_the_session_cumulative_snapshot(
    tmp_path: Path,
) -> None:
    endpoint = EndpointConfig(
        provider="commandcode",
        base_url="https://gateway.example.com/v1",
        api_key_env="K",
    )
    result, runner = run(
        CodeBuddyAdapter(),
        tmp_path,
        "codebuddy_success.jsonl",
        model="commandcode/deepseek-v4.1-flash",
        endpoint=endpoint,
        auth_mode=AuthMode.API_KEY,
    )
    assert result.succeeded and result.error is None and not result.rate_limit_events
    tokens = result.usage.tokens
    # result.usage is cumulative: 420 input (140 cached) and 60 output.
    assert tokens.input_tokens.value == 420
    assert tokens.cached_input_tokens.value == 140
    assert tokens.output_tokens.value == 60
    assert tokens.total_tokens.value == 480
    assert result.usage.turns.value == 4
    assert result.usage.cost.value == 0.0
    assert result.reported_model.value == "deepseek-v4.1-flash"
    assert result.raw["final_message"] == "Wrote PROBE.txt."
    # The generated models.json is written from a shell-scoped env var.
    assert runner.calls[0]["env"]["AICSBENCH_CODEBUDDY_MODELS_JSON"].startswith("{")


def test_codebuddy_rate_limit_fails_the_run(tmp_path: Path) -> None:
    endpoint = EndpointConfig(
        provider="commandcode",
        base_url="https://gateway.example.com/v1",
        api_key_env="K",
    )
    result, _ = run(
        CodeBuddyAdapter(),
        tmp_path,
        "codebuddy_rate_limit.jsonl",
        model="commandcode/m",
        endpoint=endpoint,
        auth_mode=AuthMode.API_KEY,
    )
    assert not result.succeeded and result.reported_failure
    assert result.stopped_by_rate_limit
    assert "429" in result.rate_limit_events[0].message
    assert not result.usage.tokens.input_tokens.is_available


def test_codebuddy_authentication_error_is_not_a_rate_limit(tmp_path: Path) -> None:
    # The pinned build refuses a custom model without a platform session and
    # reports it as an error; it is a failure, not a limit.
    endpoint = EndpointConfig(
        provider="commandcode",
        base_url="https://gateway.example.com/v1",
        api_key_env="K",
    )
    result, _ = run(
        CodeBuddyAdapter(),
        tmp_path,
        "codebuddy_auth_required.jsonl",
        model="commandcode/m",
        endpoint=endpoint,
        auth_mode=AuthMode.API_KEY,
    )
    assert not result.succeeded and result.reported_failure
    assert not result.rate_limit_events
    assert "Authentication required" in result.raw["errors"][0]


# -- Grok Build ---------------------------------------------------------------------


def test_grok_image_layer_pins_the_official_linux_build() -> None:
    layer = GrokAdapter().image_layer()
    assert layer.cli_version == "1.0.104"
    assert layer.requires == []
    install = " ".join(layer.install_commands)
    # The installer script resolves 'stable' to whatever is current; the
    # pinned artifact URL keeps the measured binary fixed.
    # The version is interpolated at build time: ${VERSION} is not a Docker
    # build argument and would expand to an empty string.
    assert "https://x.ai/cli/grok-1.0.104-linux-${arch}" in install
    assert "VERSION" not in install.replace("--version", "")
    assert "x86_64|amd64) arch=x86_64" in install
    assert "aarch64|arm64) arch=aarch64" in install
    assert "grok --version" in install
    assert "latest" not in install
    assert layer.env["GROK_DISABLE_AUTOUPDATER"] == "1"


def test_grok_auth_modes() -> None:
    adapter = GrokAdapter()
    # The signed-in store is $GROK_HOME/auth.json; a fresh container cannot
    # run the browser or device-code flow, so it is copied in.
    sub = adapter.default_auth(AuthMode.SUBSCRIPTION)
    assert sub.env == []
    assert sub.files[0].target == "/home/agent/.grok/auth.json"
    assert adapter.default_auth(AuthMode.API_KEY).env == ["XAI_API_KEY"]
    assert adapter.capabilities().supported_auth_modes == (
        AuthMode.SUBSCRIPTION,
        AuthMode.API_KEY,
    )


def test_grok_rejects_unknown_options_and_backends() -> None:
    with pytest.raises(ValueError, match="unknown grok options"):
        GrokAdapter().validate_options({"base_url": "x"})
    with pytest.raises(ValueError, match="api_backend"):
        GrokAdapter().validate_options({"api_backend": "anthropic"})


def test_grok_command(tmp_path: Path) -> None:
    cmd = GrokAdapter().build_command(
        task(tmp_path, model="grok-4.6", reasoning_effort="high", auth_mode=AuthMode.API_KEY)
    )
    assert cmd[0] == "grok"
    assert cmd[cmd.index("--output-format") + 1] == "json"
    assert "--always-approve" in cmd and "--no-auto-update" in cmd
    assert cmd[cmd.index("--sandbox") + 1] == "disabled"
    # Subagents pick their own model and web tools egress past the gateway.
    assert cmd[cmd.index("--disallowed-tools") + 1] == "Agent,web_search,web_fetch"
    assert cmd[cmd.index("--cwd") + 1] == "/workspace"
    assert cmd[cmd.index("--model") + 1] == "grok-4.6"
    assert cmd[cmd.index("--reasoning-effort") + 1] == "high"
    assert cmd[-2:] == ["-p", "Build the API"]


def test_grok_endpoint_needs_an_explicit_model(tmp_path: Path) -> None:
    endpoint = EndpointConfig(
        provider="litellm", base_url="http://gw:4000/v1", api_key_env="LITELLM_KEY"
    )
    with pytest.raises(ConfigurationError, match="explicit model"):
        GrokAdapter().build_command(task(tmp_path, endpoint=endpoint, auth_mode=AuthMode.API_KEY))


@pytest.mark.parametrize("backend", ["chat_completions", "responses", "messages"])
def test_grok_generated_config_selects_the_endpoint(tmp_path: Path, backend: str) -> None:
    endpoint = EndpointConfig(
        provider="litellm",
        base_url="https://gw.example.com/v1",
        api_key_env="LITELLM_KEY",
    )
    adapter = GrokAdapter({"api_backend": backend})
    with_endpoint = task(
        tmp_path,
        model="litellm/deepseek-v4.1-flash",
        endpoint=endpoint,
        auth_mode=AuthMode.API_KEY,
    )
    text = adapter.config_toml(with_endpoint)
    document = tomllib.loads(text)
    entry = document["model"]["deepseek-v4.1-flash"]
    assert entry["model"] == "deepseek-v4.1-flash"
    assert entry["base_url"] == "https://gw.example.com/v1"
    assert entry["env_key"] == "LITELLM_KEY"
    assert entry["api_backend"] == backend
    # The title call is separate from -m and otherwise uses the built-in
    # grok-4.6; it is pinned to the gateway entry.
    assert document["models"]["session_summary"] == "deepseek-v4.1-flash"
    assert document["models"]["default"] == "deepseek-v4.1-flash"
    assert document["features"]["turn_summary"] is False
    assert document["features"]["remote_fetch"] is False
    # A dead gateway would otherwise be retried 15 times and look like a timeout.
    assert document["models"]["max_retries"] == 1
    assert document["cli"]["auto_update"] is False
    # The key is named, never written.
    assert "LITELLM_KEY" in text and "sk-" not in text
    assert adapter.command_model(with_endpoint) == "deepseek-v4.1-flash"
    assert adapter.endpoint_env(with_endpoint)["GROK_HOME"].startswith("/tmp/aicsbench-grok-")


def test_grok_messages_backend_adds_anthropic_headers(tmp_path: Path) -> None:
    endpoint = EndpointConfig(
        provider="litellm", base_url="https://gw.example.com/v1", api_key_env="LITELLM_KEY"
    )
    adapter = GrokAdapter({"api_backend": "messages"})
    document = tomllib.loads(
        adapter.config_toml(
            task(tmp_path, model="m", endpoint=endpoint, auth_mode=AuthMode.API_KEY)
        )
    )
    headers = document["model"]["m"]["env_http_headers"]
    # The CLI sends Authorization: Bearer for the Messages protocol; the
    # documented Anthropic headers are added. Both map a header to an
    # environment variable name, so the version is carried by its own
    # non-secret variable that the adapter sets for the agent command.
    assert headers["x-api-key"] == "LITELLM_KEY"
    assert headers["anthropic-version"] == "AICSBENCH_GROK_ANTHROPIC_VERSION"
    with_endpoint = task(tmp_path, model="m", endpoint=endpoint, auth_mode=AuthMode.API_KEY)
    assert adapter.endpoint_env(with_endpoint)["AICSBENCH_GROK_ANTHROPIC_VERSION"] == ("2023-06-01")
    assert "x-opencode-session" not in headers


@pytest.mark.parametrize(
    ("backend", "path", "expected_path"),
    [
        ("messages", "anthropic", "anthropic/v1"),
        ("messages", "anthropic/v1", "anthropic/v1"),
        ("chat_completions", "openai/v1", "openai/v1"),
    ],
)
def test_grok_opencode_go_sends_trial_session(
    tmp_path: Path, backend: str, path: str, expected_path: str
) -> None:
    base_url = "https://opencode.ai/inference/go/"
    endpoint = EndpointConfig(
        provider="opencode-go", base_url=base_url + path, api_key_env="TEST_GATEWAY_KEY"
    )
    adapter = GrokAdapter({"api_backend": backend})
    trial = task(tmp_path, auth_mode=AuthMode.API_KEY, model="m", endpoint=endpoint)
    entry = tomllib.loads(adapter.config_toml(trial))["model"]["m"]
    assert entry["base_url"] == base_url + expected_path
    assert adapter.endpoint_env(trial)[entry["env_http_headers"]["x-opencode-session"]] == (
        trial.trial_id
    )


def test_grok_chat_backend_sends_no_anthropic_headers(tmp_path: Path) -> None:
    endpoint = EndpointConfig(
        provider="litellm", base_url="https://gw.example.com/v1", api_key_env="LITELLM_KEY"
    )
    document = tomllib.loads(
        GrokAdapter().config_toml(
            task(tmp_path, model="m", endpoint=endpoint, auth_mode=AuthMode.API_KEY)
        )
    )
    assert "env_http_headers" not in document["model"]["m"]


def test_grok_declares_reasoning_only_when_an_effort_is_requested(tmp_path: Path) -> None:
    endpoint = EndpointConfig(
        provider="litellm", base_url="https://gw.example.com/v1", api_key_env="K"
    )
    adapter = GrokAdapter()
    base = task(tmp_path, model="m", endpoint=endpoint, auth_mode=AuthMode.API_KEY)
    quiet = tomllib.loads(adapter.config_toml(base))["model"]["m"]
    assert "supports_reasoning_effort" not in quiet
    loud = tomllib.loads(adapter.config_toml(base.model_copy(update={"reasoning_effort": "high"})))[
        "model"
    ]["m"]
    assert loud["supports_reasoning_effort"] is True


def test_grok_success(tmp_path: Path) -> None:
    result, runner = run(GrokAdapter(), tmp_path, "grok_success.json")
    assert result.succeeded and result.error is None and not result.rate_limit_events
    tokens = result.usage.tokens
    assert tokens.input_tokens.value == 2029
    assert tokens.cached_input_tokens.value == 0
    assert tokens.output_tokens.value == 20
    assert tokens.reasoning_tokens.value == 0
    assert tokens.total_tokens.value == 2049
    assert "title" in (tokens.input_tokens.note or "")
    assert not result.usage.cost.is_available
    assert result.usage.turns.value == 2
    assert result.reported_model.value == "mock-model"
    assert result.raw["final_message"] == "Done."
    assert result.raw["session_id"].startswith("01a24c37")
    assert result.command[-1] == "<prompt>"
    assert "Build the API" not in result.command
    assert runner.calls[0]["workdir"] == "/workspace"
    assert runner.calls[0]["timeout"] == 600


def test_grok_counts_cache_buckets_as_input(tmp_path: Path) -> None:
    document = {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "stopReason": "end_turn",
        "result": "done",
        "num_turns": 3,
        "usage": {
            "input_tokens": 100,
            "cache_read_input_tokens": 40,
            "cache_creation_input_tokens": 10,
            "output_tokens": 7,
            "reasoning_tokens": 2,
            "total_tokens": 157,
        },
        "modelUsage": {"m": {"inputTokens": 100, "outputTokens": 7}},
    }
    result = GrokAdapter().run(task(tmp_path, model="m"), StubRunner(json.dumps(document)))
    tokens = result.usage.tokens
    assert tokens.input_tokens.value == 150
    assert tokens.cached_input_tokens.value == 40
    assert tokens.total_tokens.value == 157
    assert result.usage.turns.value == 3


def test_grok_reports_several_models_as_unavailable(tmp_path: Path) -> None:
    document = {
        "type": "result",
        "subtype": "success",
        "stopReason": "end_turn",
        "usage": {"input_tokens": 1, "output_tokens": 1},
        "modelUsage": {"a": {}, "b": {}},
    }
    result = GrokAdapter().run(task(tmp_path, model="m"), StubRunner(json.dumps(document)))
    assert not result.reported_model.is_available
    assert "a, b" in (result.reported_model.note or "")


def test_grok_auth_error(tmp_path: Path) -> None:
    result, _ = run(GrokAdapter(), tmp_path, "grok_auth_error.json", exit_code=1)
    assert not result.succeeded
    assert result.error and result.error.startswith("Internal error")
    assert "401" in result.error
    for metric in (
        result.usage.tokens.input_tokens,
        result.usage.tokens.output_tokens,
        result.usage.tokens.total_tokens,
    ):
        assert not metric.is_available


def test_grok_rate_limit(tmp_path: Path) -> None:
    result, _ = run(GrokAdapter(), tmp_path, "grok_rate_limit.json", exit_code=1)
    assert result.stopped_by_rate_limit
    assert result.error and "Rate limit exceeded" in result.error
    assert result.rate_limit_events[0].fatal
    assert not result.usage.tokens.input_tokens.is_available


def test_grok_fails_a_turn_the_model_did_not_finish(tmp_path: Path) -> None:
    # The CLI exits 0 for a turn it cut off; stopReason is the only signal.
    document = {
        "type": "result",
        "subtype": "success",
        "stopReason": "max_tokens",
        "usage": {"input_tokens": 10, "output_tokens": 1},
    }
    result = GrokAdapter().run(task(tmp_path, model="m"), StubRunner(json.dumps(document)))
    assert not result.succeeded and result.reported_failure
    assert result.error and "max_tokens" in result.error
    # Usage was really reported, so it is kept.
    assert result.usage.tokens.input_tokens.value == 10


def test_grok_writes_and_removes_the_generated_config(tmp_path: Path) -> None:
    endpoint = EndpointConfig(
        provider="litellm", base_url="https://gw.example.com/v1", api_key_env="LITELLM_KEY"
    )
    with_endpoint = task(tmp_path, model="m", endpoint=endpoint, auth_mode=AuthMode.API_KEY)
    adapter = GrokAdapter()
    runner = StubRunner((SAMPLES / "grok_success.json").read_text())
    result = adapter.run(with_endpoint, runner)
    assert result.succeeded
    write, agent, cleanup = runner.calls
    # The config is written with a shell redirection from a variable scoped to
    # that one command, so it never appears in argv or the agent's env.
    assert write["command"][:2] == ["sh", "-c"]
    assert "AICSBENCH_GROK_CONFIG" in write["env"]
    assert "LITELLM_KEY" in write["env"]["AICSBENCH_GROK_CONFIG"]
    assert agent["env"] == {"GROK_HOME": "/tmp/aicsbench-grok-t1"}
    assert cleanup["command"] == ["rm", "-rf", "/tmp/aicsbench-grok-t1"]


def test_grok_reports_a_config_write_failure(tmp_path: Path) -> None:
    endpoint = EndpointConfig(
        provider="litellm", base_url="https://gw.example.com/v1", api_key_env="K"
    )

    class ReadOnlyRunner(StubRunner):
        def run(self, command: Any, *, timeout_seconds: int, **kw: Any) -> CommandResult:
            if list(command)[:1] == ["sh"]:
                self.calls.append({"command": list(command), "timeout": timeout_seconds, **kw})
                return CommandResult(
                    command=list(command),
                    exit_code=1,
                    stdout="",
                    stderr="Read-only file system",
                    duration_seconds=0.0,
                )
            return super().run(command, timeout_seconds=timeout_seconds, **kw)

    runner = ReadOnlyRunner("")
    result = GrokAdapter().run(
        task(tmp_path, model="m", endpoint=endpoint, auth_mode=AuthMode.API_KEY), runner
    )
    assert not result.succeeded
    assert result.exit_code is None
    assert result.error and "could not write" in result.error
    # The agent was never started.
    assert len(runner.calls) == 1
    # The recorded command still names the model and hides the prompt.
    assert result.command == ["<grok>", "--model", "m", "<prompt>"]


def test_grok_bounds_the_cli_retries(tmp_path: Path) -> None:
    # The CLI retries a failed request 15 times with backoff by default, so a
    # dead gateway would burn the whole trial and look like a timeout.
    endpoint = EndpointConfig(
        provider="litellm", base_url="https://gw.example.com/v1", api_key_env="K"
    )
    document = tomllib.loads(
        GrokAdapter().config_toml(
            task(tmp_path, model="m", endpoint=endpoint, auth_mode=AuthMode.API_KEY)
        )
    )
    assert document["models"]["max_retries"] == 1


# -- xKCode ---------------------------------------------------------------------


class XkcodeRunner(StubRunner):
    """Serves the xkcode call sequence: login, config write, run, cleanup.

    The login command is a ``sh -c`` with no generated payload, so the shared
    stub's config-write branch must not take it: the subclass only passes
    ``sh -c`` calls that carry an ``AICSBENCH_`` payload through.
    """

    def run(self, command: Any, *, timeout_seconds: int, **kw: Any) -> CommandResult:
        env = kw.get("env") or {}
        if list(command)[:2] == ["sh", "-c"] and not any(k.startswith("AICSBENCH_") for k in env):
            self.calls.append({"command": list(command), "timeout": timeout_seconds, **kw})
            return CommandResult(
                command=list(command), exit_code=0, stdout="", stderr="", duration_seconds=0.0
            )
        return super().run(command, timeout_seconds=timeout_seconds, **kw)


def xkcode_task(tmp_path: Path, **kw: Any) -> AgentTask:
    endpoint = EndpointConfig(
        provider="commandcode", base_url="https://gateway.example.com/v1", api_key_env="K"
    )
    defaults: dict[str, Any] = dict(
        model="commandcode/deepseek-v4.1-flash",
        endpoint=endpoint,
        auth_mode=AuthMode.API_KEY,
    )
    return task(tmp_path, **{**defaults, **kw})


def test_xkcode_is_api_key_only_and_needs_an_endpoint(tmp_path: Path) -> None:
    adapter = XKcodeAdapter()
    with pytest.raises(ConfigurationError, match="API-key only"):
        adapter.default_auth(AuthMode.SUBSCRIPTION)
    assert adapter.default_auth(AuthMode.API_KEY).env == ["XKCODE_API_KEY"]
    # The xKiro sign-in is interactive, so there is no direct run to configure.
    with pytest.raises(ConfigurationError, match="custom model endpoint"):
        adapter.build_command(task(tmp_path, auth_mode=AuthMode.API_KEY))


def test_xkcode_image_layer_pins_the_npm_package() -> None:
    layer = XKcodeAdapter().image_layer()
    assert layer.cli_version == "2.6.0"
    # The platform binary links libatomic.so.1 on glibc; a Docker smoke run
    # showed the CLI exiting before the first model request without it.
    assert layer.requires == ["node", "libatomic1"]
    install = " ".join(layer.install_commands)
    assert "npm install -g --no-audit --no-fund @xkiro/code@2.6.0" in install
    assert "latest" not in install
    assert layer.env["XKCODE_DISABLE_TELEMETRY"] == "1"
    assert layer.env["XKCODE_DISABLE_ERROR_REPORTING"] == "1"


def test_xkcode_command_and_isolation(tmp_path: Path) -> None:
    adapter = XKcodeAdapter()
    subject = xkcode_task(tmp_path)
    cmd = adapter.build_command(subject)
    assert cmd[0] == "xkcode"
    assert cmd[cmd.index("--mode") + 1] == "yolo"
    assert "--json" in cmd  # a flag, not paired with a value
    # Subagents, web tools and the builtin MCP tool are removed for the run.
    assert cmd[cmd.index("--disallowed-tools") + 1] == "Agent WebFetch Skill mcp__node_repl__js"
    assert cmd[cmd.index("--cwd") + 1] == "/workspace"
    assert cmd[-2:] == ["-p", "Build the API"]
    # The per-trial data directory keeps the encrypted key off the user's home.
    assert adapter.endpoint_env(subject) == {"XKCODE_DATA_BASE_DIR": "/tmp/aicsbench-xkcode-t1"}
    # The key reaches the container under the endpoint's own name only.
    assert adapter.endpoint_auth(subject.endpoint).env == ["K"]  # type: ignore[arg-type]


def test_xkcode_needs_an_explicit_model_with_an_endpoint(tmp_path: Path) -> None:
    adapter = XKcodeAdapter()
    with pytest.raises(ConfigurationError, match="explicit model"):
        adapter.build_command(xkcode_task(tmp_path, model=None))
    with pytest.raises(ConfigurationError, match="explicit model"):
        adapter.run(xkcode_task(tmp_path, model=None), StubRunner(""))


def test_xkcode_generated_provider_config_selects_the_model(tmp_path: Path) -> None:
    config = XKcodeAdapter().provider_config(xkcode_task(tmp_path))
    selection = config["config"]["defaultModelSelection"]
    # A fixed provider name keeps the slug deterministic: --name bench.
    assert selection["providerId"] == "custom:bench"
    # The endpoint's provider prefix is a label, not part of the model ID.
    assert selection["modelId"] == "deepseek-v4.1-flash"
    # The empty rule arrays are required: a file that omits them is silently
    # discarded, and with it the model selection.
    assert config["schemaVersion"] == 1
    assert config["config"]["providerConfigRules"] == {"providerRules": []}
    assert config["config"]["modelConfigRules"] == {
        "providerModelRules": [],
        "manualProviderModelRules": [],
    }
    # The document names no credential: the key lives only in the CLI's own
    # encrypted store, written by `auth login` from the piped variable.
    assert "K" not in json.dumps(config)


def test_xkcode_success(tmp_path: Path) -> None:
    adapter = XKcodeAdapter()
    runner = XkcodeRunner((SAMPLES / "xkcode_success.json").read_text())
    result = adapter.run(xkcode_task(tmp_path), runner)
    assert result.succeeded and result.error is None and not result.rate_limit_events
    tokens = result.usage.tokens
    # The gateway charged 780 input of which 260 cached per request; the CLI's
    # inputTokens already includes the cached input, so nothing is added back.
    assert tokens.input_tokens.value == 1560
    assert tokens.input_tokens.note == "already includes cached input"
    assert tokens.cached_input_tokens.value == 520
    assert tokens.output_tokens.value == 240
    assert tokens.reasoning_tokens.value == 0
    assert tokens.total_tokens.value == 1800
    assert result.usage.turns.value == 2
    assert result.usage.turns.note == "model calls"
    assert not result.usage.cost.is_available
    assert not result.reported_model.is_available
    assert result.raw["response"] == "Mock answer: done."
    assert result.raw["projection"]["contextWindow"] == 200000
    # Login, config write, agent run, cleanup: in that order.
    login, write, agent, cleanup = runner.calls
    script = " ".join(login["command"])
    # The key is piped from the endpoint's variable: never in argv.
    assert 'printf %s "$K" | xkcode auth login' in script
    assert "--provider custom --name bench" in script
    assert "--base-url https://gateway.example.com/v1" in script
    assert "--api-key-stdin" in script
    assert login["env"] == {"XKCODE_DATA_BASE_DIR": "/tmp/aicsbench-xkcode-t1"}
    payload = json.loads(write["env"]["AICSBENCH_XKCODE_PROVIDER_CONFIG"])
    assert payload["config"]["defaultModelSelection"]["modelId"] == "deepseek-v4.1-flash"
    assert write["command"][4] == "/tmp/aicsbench-xkcode-t1/.xkcode/v2"
    assert agent["env"] == {"XKCODE_DATA_BASE_DIR": "/tmp/aicsbench-xkcode-t1"}
    assert cleanup["command"] == ["rm", "-rf", "/tmp/aicsbench-xkcode-t1"]
    # The stored command hides the prompt.
    assert "<prompt>" in result.command and "Build the API" not in " ".join(result.command)


def test_xkcode_login_failure_names_the_models_requirement(tmp_path: Path) -> None:
    class NoGatewayRunner(XkcodeRunner):
        def run(self, command: Any, *, timeout_seconds: int, **kw: Any) -> CommandResult:
            if list(command)[:2] == ["sh", "-c"] and not kw.get("stdout_path"):
                self.calls.append({"command": list(command), "timeout": timeout_seconds, **kw})
                return CommandResult(
                    command=list(command),
                    exit_code=1,
                    stdout="",
                    stderr=(
                        "Checking the bench key...\n"
                        "Error: Network error while contacting bench at gateway.example.com "
                        "(ENOTFOUND). Check your connection.\n"
                    ),
                    duration_seconds=0.0,
                )
            return super().run(command, timeout_seconds=timeout_seconds, **kw)

    runner = NoGatewayRunner("")
    result = XKcodeAdapter().run(xkcode_task(tmp_path), runner)
    assert not result.succeeded
    assert result.exit_code is None
    assert not result.timed_out
    assert not result.rate_limit_events
    # The CLI validates the key against GET <base>/models at login, so the
    # error says what the gateway must serve.
    assert result.error and "auth login failed" in result.error
    assert "gateway.example.com/v1/models" in result.error
    assert "ENOTFOUND" in result.error
    # The agent was never started, but the failed login still cleaned up.
    assert len(runner.calls) == 2
    assert runner.calls[-1]["command"] == ["rm", "-rf", "/tmp/aicsbench-xkcode-t1"]


def test_xkcode_config_write_failure_skips_the_run(tmp_path: Path) -> None:
    class ReadOnlyRunner(XkcodeRunner):
        def run(self, command: Any, *, timeout_seconds: int, **kw: Any) -> CommandResult:
            env = kw.get("env") or {}
            if list(command)[:2] == ["sh", "-c"] and any(k.startswith("AICSBENCH_") for k in env):
                self.calls.append({"command": list(command), "timeout": timeout_seconds, **kw})
                return CommandResult(
                    command=list(command),
                    exit_code=1,
                    stdout="",
                    stderr="Read-only file system",
                    duration_seconds=0.0,
                )
            return super().run(command, timeout_seconds=timeout_seconds, **kw)

    runner = ReadOnlyRunner("")
    result = XKcodeAdapter().run(xkcode_task(tmp_path), runner)
    assert not result.succeeded
    assert result.exit_code is None
    assert not result.timed_out
    assert result.error and "could not write" in result.error
    # Login ran and the agent never started; the half-written state was removed.
    assert len(runner.calls) == 3
    assert runner.calls[-1]["command"] == ["rm", "-rf", "/tmp/aicsbench-xkcode-t1"]


def test_xkcode_setup_timeouts_are_recorded_not_errored(tmp_path: Path) -> None:
    # A setup command that the clock ends must reach the orchestrator as a
    # timeout, not as an agent error; the flag survives the failure return.
    class LoginTimeoutRunner(XkcodeRunner):
        def run(self, command: Any, *, timeout_seconds: int, **kw: Any) -> CommandResult:
            env = kw.get("env") or {}
            if list(command)[:2] == ["sh", "-c"] and not any(
                k.startswith("AICSBENCH_") for k in env
            ):
                self.calls.append({"command": list(command), "timeout": timeout_seconds, **kw})
                return CommandResult(
                    command=list(command),
                    exit_code=None,
                    stdout="",
                    stderr="",
                    duration_seconds=float(timeout_seconds),
                    timed_out=True,
                )
            return super().run(command, timeout_seconds=timeout_seconds, **kw)

    class WriteTimeoutRunner(XkcodeRunner):
        def run(self, command: Any, *, timeout_seconds: int, **kw: Any) -> CommandResult:
            env = kw.get("env") or {}
            if list(command)[:2] == ["sh", "-c"] and any(k.startswith("AICSBENCH_") for k in env):
                self.calls.append({"command": list(command), "timeout": timeout_seconds, **kw})
                return CommandResult(
                    command=list(command),
                    exit_code=None,
                    stdout="",
                    stderr="",
                    duration_seconds=float(timeout_seconds),
                    timed_out=True,
                )
            return super().run(command, timeout_seconds=timeout_seconds, **kw)

    login = XKcodeAdapter().run(xkcode_task(tmp_path), LoginTimeoutRunner(""))
    assert login.timed_out and not login.succeeded
    assert login.error and "auth login failed" in login.error

    write = XKcodeAdapter().run(xkcode_task(tmp_path), WriteTimeoutRunner(""))
    assert write.timed_out and not write.succeeded
    assert write.error and "could not write" in write.error


def test_xkcode_rejects_its_data_dir_variable_as_a_key_name(tmp_path: Path) -> None:
    # The adapter sets XKCODE_DATA_BASE_DIR per trial; a credential under the
    # same name would be masked by the directory path when the login reads it.
    endpoint = EndpointConfig(
        provider="commandcode",
        base_url="https://gateway.example.com/v1",
        api_key_env=XKCODE_DATA_DIR_ENV,
    )
    subject = xkcode_task(tmp_path, endpoint=endpoint)
    adapter = XKcodeAdapter()
    with pytest.raises(ConfigurationError, match="reserves XKCODE_DATA_BASE_DIR"):
        adapter.build_command(subject)
    with pytest.raises(ConfigurationError, match="reserves XKCODE_DATA_BASE_DIR"):
        adapter.run(subject, StubRunner(""))
    # The CLI's own key variable does not shadow the logged-in custom provider,
    # so it stays an ordinary name (verified against the pinned build).
    assert adapter.endpoint_auth(
        EndpointConfig(
            provider="commandcode", base_url="https://g.example/v1", api_key_env="XKCODE_API_KEY"
        )
    ).env == ["XKCODE_API_KEY"]


def test_xkcode_auth_error_is_not_a_rate_limit(tmp_path: Path) -> None:
    # A rejected key exits 1 with an empty stdout; the CLI's own dump on stderr
    # is the only signal, and it is not a limit.
    runner = XkcodeRunner(
        "", exit_code=1, stderr=(SAMPLES / "xkcode_auth_error.stderr.txt").read_text()
    )
    result = XKcodeAdapter().run(xkcode_task(tmp_path), runner)
    assert not result.succeeded and result.reported_failure
    assert not result.stopped_by_rate_limit
    assert result.error == "xkcode did not report a response"
    for metric in (
        result.usage.tokens.input_tokens,
        result.usage.tokens.output_tokens,
        result.usage.tokens.total_tokens,
    ):
        assert not metric.is_available
    assert not result.reported_model.is_available


def test_xkcode_rate_limit_is_fatal_and_reported_from_stderr(tmp_path: Path) -> None:
    # The CLI retries a 429 with backoff without giving up, so the run dies on
    # the trial's timeout; the status and body in its stderr mark the limit.
    runner = XkcodeRunner(
        "",
        exit_code=1,
        stderr=(SAMPLES / "xkcode_rate_limit.stderr.txt").read_text(),
    )
    result = XKcodeAdapter().run(xkcode_task(tmp_path), runner)
    assert not result.succeeded and result.reported_failure
    assert result.stopped_by_rate_limit
    messages = " ".join(event.message for event in result.rate_limit_events)
    assert "429" in messages and "rate limit exceeded" in messages
    assert not result.usage.tokens.input_tokens.is_available


def test_xkcode_rate_limit_after_a_timeout_keeps_both_flags(tmp_path: Path) -> None:
    # The 429 retry loop outlives the trial's clock: the result carries a
    # timeout and a fatal limit at once, and the orchestrator must classify
    # the limit (pause and retry on resume), not the clock.
    class ClockRunner(XkcodeRunner):
        def run(self, command: Any, *, timeout_seconds: int, **kw: Any) -> CommandResult:
            res = super().run(command, timeout_seconds=timeout_seconds, **kw)
            if kw.get("stdout_path"):
                return CommandResult(
                    command=list(command),
                    exit_code=None,
                    stdout=res.stdout,
                    stderr=res.stderr,
                    duration_seconds=float(timeout_seconds),
                    timed_out=True,
                )
            return res

    runner = ClockRunner("", stderr=(SAMPLES / "xkcode_rate_limit.stderr.txt").read_text())
    result = XKcodeAdapter().run(xkcode_task(tmp_path), runner)
    assert result.timed_out
    assert result.stopped_by_rate_limit
    assert "429" in result.rate_limit_events[0].message
    # An ordinary timeout, with no limit in the output, carries no limit event.
    plain = XKcodeAdapter().run(xkcode_task(tmp_path), ClockRunner(""))
    assert plain.timed_out and not plain.stopped_by_rate_limit


def test_xkcode_exit_zero_without_a_response_fails_the_run(tmp_path: Path) -> None:
    # A stdout without a JSON response object is a failed run, whatever the
    # exit code: there is nothing to report but the CLI's stderr.
    for stdout in ("", "not json at all\n", '{"usage": {"inputTokens": 5}}'):
        result = XKcodeAdapter().run(xkcode_task(tmp_path), XkcodeRunner(stdout))
        assert not result.succeeded
        assert result.error == "xkcode did not report a response"


def test_xkcode_takes_no_options() -> None:
    XKcodeAdapter().validate_options({})
    with pytest.raises(ValueError, match="takes no options"):
        XKcodeAdapter().validate_options({"max_steps": 10})
