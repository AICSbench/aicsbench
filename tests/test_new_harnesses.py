"""Mistral Vibe, mini-SWE-agent and Cline adapters.

Fixtures in ``fixtures/agents`` were captured from the pinned CLIs against a
local OpenAI/Anthropic-compatible mock gateway on 2026-12-06; the exact command
lines and endpoint mappings here are what those runs exercised.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from aicsbench.agents import AgentTask, default_registry
from aicsbench.agents.cli import CliAgentAdapter
from aicsbench.agents.cline import (
    CLINE_PROVIDER_SETTINGS_PATH,
    ClineAdapter,
)
from aicsbench.agents.mini_swe import MINI_CONFIG_ENV, MiniSweAgentAdapter
from aicsbench.agents.vibe import VIBE_CONFIG_ENV, VibeAdapter
from aicsbench.config.experiment import EndpointConfig
from aicsbench.environment.base import CommandResult
from aicsbench.errors import ConfigurationError
from aicsbench.models import AuthMode

SAMPLES = Path(__file__).parent / "fixtures" / "agents"
KEY_ENV = "GATEWAY_KEY"
MARKER = "sk-marker-value-never-recorded"

CHAT = EndpointConfig(
    provider="mock", base_url="https://gateway.example.com/v1", api_key_env=KEY_ENV
)
ROOT = EndpointConfig(provider="mock", base_url="https://gateway.example.com", api_key_env=KEY_ENV)


def test_opencode_go_session_is_scoped_to_one_trial(tmp_path: Path) -> None:
    from aicsbench.agents.junie import JunieAdapter
    from aicsbench.agents.trae import TraeAgentAdapter

    endpoint = ROOT.model_copy(update={"provider": "opencode-go", "wire_api": "anthropic"})
    trial = AgentTask(
        trial_id="t-first",
        prompt="Build the API",
        workdir="/workspace",
        log_dir=tmp_path,
        timeout_seconds=60,
        auth_mode=AuthMode.API_KEY,
        model="deepseek-v4.1-flash",
        endpoint=endpoint,
    )
    cline = ClineAdapter({"wire_api": "messages"})
    mini = MiniSweAgentAdapter({"wire_api": "messages"})
    vibe = VibeAdapter({"api_style": "messages"})
    for current in (trial, trial.model_copy(update={"trial_id": "t-second"})):
        headers = {"x-opencode-session": current.trial_id}
        profile = cline.provider_profile(current)
        assert profile["providers"]["anthropic"]["settings"]["headers"] == headers
        assert JunieAdapter().model_profile(current)["extraHeaders"] == headers
        assert f'"x-opencode-session": "{current.trial_id}"' in mini.config(current)
        assert f'"x-opencode-session" = "{current.trial_id}"' in vibe.provider_config(current)
        assert (
            TraeAgentAdapter().endpoint_env(current)["AICSBENCH_OPENCODE_SESSION"]
            == current.trial_id
        )


class StubRunner:
    """Serves canned files by path, like the container runner would."""

    def __init__(self, files: dict[str, str] | None = None, exit_code: int = 0) -> None:
        self.files = files or {}
        self.exit_code = exit_code
        self.calls: list[dict[str, Any]] = []

    def run(self, command: Any, *, timeout_seconds: int, **kw: Any) -> CommandResult:
        command = list(command)
        self.calls.append({"command": command, "timeout": timeout_seconds, **kw})
        text = ""
        if command[0] == "cat":
            text = self.files.get(command[1], "")
        else:
            text = getattr(self, "_sample", "")
        if kw.get("stdout_path"):
            Path(kw["stdout_path"]).write_text(text)
        return CommandResult(
            command=command,
            exit_code=0 if text or command[0] != "cat" else 1,
            stdout=text,
            stderr="",
            duration_seconds=0.0,
        )

    def stdout(self, sample: str) -> StubRunner:
        """Make every non-``cat`` call print ``sample``."""
        self._sample = sample
        return self


def task(tmp_path: Path, **kw: Any) -> AgentTask:
    defaults: dict[str, Any] = dict(
        trial_id="t1",
        prompt="Build the API",
        workdir="/workspace",
        log_dir=tmp_path,
        timeout_seconds=600,
        auth_mode=AuthMode.API_KEY,
        model="mock-model",
    )
    return AgentTask(**{**defaults, **kw})


# -- registration and image layers ------------------------------------------


def test_new_adapters_are_registered() -> None:
    assert {"vibe", "mini", "cline"} <= set(default_registry.names())


@pytest.mark.parametrize("cls", [VibeAdapter, MiniSweAgentAdapter, ClineAdapter])
def test_image_layer_pins_the_cli(cls: type[CliAgentAdapter]) -> None:
    layer = cls().image_layer()
    assert layer.cli_version == cls.cli_version
    install = " ".join(layer.install_commands)
    assert cls.cli_version in install
    assert "latest" not in install


def test_vibe_image_layer_pins_and_checksums_its_installer() -> None:
    layer = VibeAdapter().image_layer()
    install = " ".join(layer.install_commands)
    # uv provisions its own interpreter, so the stack's Python does not matter.
    assert "https://astral.sh/uv/0.13.13/install.sh" in install
    assert "sha256sum -c -" in install
    assert "--python 3.14" in install
    assert "mistral-vibe==3.2.9" in install


# -- protocol selection ------------------------------------------------------


@pytest.mark.parametrize(
    ("agent", "wire", "selected", "suffix"),
    [
        ("vibe", "chat", "openai", "/chat/completions"),
        ("vibe", "responses", "openai-responses", "/responses"),
        ("vibe", "messages", "anthropic", "/v1/messages"),
        ("mini", "chat", "litellm", "/chat/completions"),
        ("mini", "responses", "litellm_response", "/responses"),
        ("mini", "messages", "anthropic/mock-model", "/v1/messages"),
        ("cline", "chat", "openai-compatible", "/chat/completions"),
        ("cline", "responses", "openai-native", "/responses"),
        ("cline", "messages", "anthropic", "/messages"),
    ],
)
def test_each_protocol_selects_its_transport_and_path(
    agent: str, wire: str, selected: str, suffix: str
) -> None:
    """The protocol is an explicit transport choice, not a model-name guess.

    Assert the generated transport (Vibe's ``api_style``, mini's model class or
    model prefix, Cline's provider ID) before building the expected URL, so a
    wrong mapping fails here instead of matching a hard-coded suffix.
    """
    adapter = _adapter(agent, wire)
    endpoint = ROOT if suffix.startswith("/v1/") else CHAT
    built = task(Path("/tmp"), endpoint=endpoint)
    adapter.build_command(built)
    assert _selected_transport(adapter, built) == selected
    assert _endpoint_url(adapter, built) == endpoint.base_url.rstrip("/") + suffix


def _adapter(agent: str, wire: str) -> Any:
    if agent == "vibe":
        return VibeAdapter({"api_style": wire})
    if agent == "mini":
        return MiniSweAgentAdapter({"wire_api": wire})
    return ClineAdapter({"wire_api": wire})


def _selected_transport(adapter: Any, built: Any) -> str:
    """What the adapter generated: the actual protocol the harness will use."""
    if isinstance(adapter, VibeAdapter):
        config = adapter.provider_config(built)
        return config.split('api_style = "', 1)[1].split('"', 1)[0]
    if isinstance(adapter, MiniSweAgentAdapter):
        # The Messages wire is selected by the anthropic/ model prefix; Chat
        # and Responses by the model class in the generated config.
        if adapter.command_model(built).startswith("anthropic/"):
            return adapter.command_model(built)
        return adapter.config(built).split('model_class: "', 1)[1].split('"', 1)[0]
    profile = adapter.provider_profile(built)
    return next(iter(profile["providers"]))


def _endpoint_url(adapter: Any, built: Any) -> str:
    """The URL the harness ends up calling for this endpoint."""
    if isinstance(adapter, VibeAdapter):
        base = adapter.provider_config(built).split('api_base = "', 1)[1].split('"', 1)[0]
        style = adapter.api_style(built)
        suffix = {
            "openai": "/chat/completions",
            "openai-responses": "/responses",
            "anthropic": "/v1/messages",
        }[style]
        return base + suffix
    if isinstance(adapter, MiniSweAgentAdapter):
        env = adapter.endpoint_env(built)
        base = env.get("OPENAI_API_BASE") or env.get("OPENAI_BASE_URL") or env["ANTHROPIC_BASE_URL"]
        model_class = adapter.config(built)
        if 'model_class: "litellm_response"' in model_class:
            return base + "/responses"
        if adapter.command_model(built).startswith("anthropic/"):
            return base + "/v1/messages"
        return base + "/chat/completions"
    profile = adapter.provider_profile(built)
    provider, entry = next(iter(profile["providers"].items()))
    suffix = {
        "openai-compatible": "/chat/completions",
        "openai-native": "/responses",
        "anthropic": "/messages",
    }[provider]
    return entry["settings"]["baseUrl"] + suffix


# -- Vibe --------------------------------------------------------------------


def test_vibe_generates_a_generic_provider_without_the_key_value(tmp_path: Path) -> None:
    adapter = VibeAdapter({"api_style": "chat"})
    config = adapter.provider_config(task(tmp_path, endpoint=CHAT))
    assert 'api_style = "openai"' in config
    assert 'backend = "generic"' in config
    # The key's variable name only: the value never enters the file.
    assert f'api_key_env_var = "{KEY_ENV}"' in config
    assert MARKER not in config


def test_vibe_anthropic_base_must_be_the_api_root(tmp_path: Path) -> None:
    """Vibe appends /v1/messages itself; a /v1 base would double the prefix."""
    adapter = VibeAdapter({"api_style": "messages"})
    with pytest.raises(ConfigurationError, match=r"/v1/v1/messages|API root"):
        adapter.build_command(task(tmp_path, endpoint=CHAT))
    assert 'api_base = "https://gateway.example.com"' in adapter.provider_config(
        task(tmp_path, endpoint=ROOT)
    )


def test_vibe_command_and_auth(tmp_path: Path) -> None:
    adapter = VibeAdapter({"api_style": "chat"})
    built = task(tmp_path, endpoint=CHAT, reasoning_effort="high")
    cmd = adapter.build_command(built)
    assert cmd[:2] == ["vibe", "-p"]
    assert "--auto-approve" in cmd and "--max-turns" in cmd
    assert cmd[cmd.index("--model") + 1] == "mock-model"
    assert cmd[cmd.index("--thinking") + 1] == "high"
    assert adapter.endpoint_auth(CHAT).env == [KEY_ENV]


def test_vibe_reads_usage_from_the_export(tmp_path: Path) -> None:
    export = (SAMPLES / "vibe_export_chat.json").read_text()
    runner = StubRunner({"/tmp/aicsbench-vibe-t1/out/export.json": export})
    result = VibeAdapter({"api_style": "chat"}).run(task(tmp_path, endpoint=CHAT), runner)
    assert result.succeeded
    tokens = result.usage.tokens
    assert tokens.input_tokens.value == 360
    assert tokens.cached_input_tokens.value == 0
    assert tokens.output_tokens.value == 60
    assert tokens.total_tokens.value == 420
    assert result.usage.turns.value == 3
    assert not result.usage.cost.is_available
    # The config is written from an env var scoped to one command, and the
    # agent run itself receives no config payload.
    write = runner.calls[0]
    assert set(write["env"]) == {VIBE_CONFIG_ENV}
    agent_call = next(call for call in runner.calls if call["command"][0] == "vibe")
    assert VIBE_CONFIG_ENV not in (agent_call["env"] or {})
    assert agent_call["env"]["VIBE_HOME"] == "/tmp/aicsbench-vibe-t1"
    # The per-trial home is removed after the export is read.
    assert runner.calls[-1]["command"][:2] == ["rm", "-rf"]


def test_vibe_fails_a_run_with_an_error_outcome(tmp_path: Path) -> None:
    export = json.loads((SAMPLES / "vibe_export_chat.json").read_text())
    export["outcome"] = "error"
    export["error"] = "429 rate limit exceeded"
    runner = StubRunner({"/tmp/aicsbench-vibe-t1/out/export.json": json.dumps(export)})
    result = VibeAdapter({"api_style": "chat"}).run(task(tmp_path, endpoint=CHAT), runner)
    assert not result.succeeded
    assert result.error == "429 rate limit exceeded"
    assert result.rate_limit_events and result.rate_limit_events[0].fatal


def test_vibe_missing_export_keeps_usage_unavailable(tmp_path: Path) -> None:
    result = VibeAdapter({"api_style": "chat"}).run(task(tmp_path, endpoint=CHAT), StubRunner())
    assert not result.usage.tokens.input_tokens.is_available
    assert result.raw["export_missing"] is True


def test_vibe_rejects_subscription(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError, match="API-key only"):
        VibeAdapter().default_auth(AuthMode.SUBSCRIPTION)


# -- mini-SWE-agent ----------------------------------------------------------


def test_mini_command_includes_the_shipped_default_config(tmp_path: Path) -> None:
    """``--config`` replaces the default, so the shipped one is named first."""
    adapter = MiniSweAgentAdapter({"wire_api": "responses"})
    cmd = adapter.build_command(task(tmp_path, endpoint=CHAT))
    configs = [cmd[i + 1] for i, arg in enumerate(cmd) if arg == "--config"]
    assert configs == ["mini.yaml", "/tmp/aicsbench-mini-t1/config.yaml"]
    assert cmd[cmd.index("-m") + 1] == "openai/mock-model"
    assert "--yolo" in cmd and "--exit-immediately" in cmd


def test_mini_config_selects_the_model_class_under_model(tmp_path: Path) -> None:
    adapter = MiniSweAgentAdapter({"wire_api": "responses"})
    config = adapter.config(task(tmp_path, endpoint=CHAT))
    # Top-level model_class is ignored by the CLI; it belongs under model.
    assert '  model_class: "litellm_response"' in config
    assert config.index("model:") < config.index("model_class")
    assert MARKER not in config


def test_mini_config_keeps_the_full_context(tmp_path: Path) -> None:
    """3.1.0 compacts by default, which needs a context window LiteLLM cannot
    resolve for a custom gateway model; ``full`` restores 2.4.6 behaviour."""
    adapter = MiniSweAgentAdapter({"wire_api": "chat"})
    config = adapter.config(task(tmp_path, endpoint=CHAT))
    assert "  context:\n    context_class: full\n" in config
    assert config.index("agent:") < config.index("context_class") < config.index("model:")


def test_mini_messages_wire_uses_anthropic_provider_and_root(tmp_path: Path) -> None:
    adapter = MiniSweAgentAdapter({"wire_api": "messages"})
    built = task(tmp_path, endpoint=ROOT)
    assert adapter.command_model(built) == "anthropic/mock-model"
    assert adapter.endpoint_env(built) == {"ANTHROPIC_BASE_URL": "https://gateway.example.com"}
    assert adapter.endpoint_auth(ROOT).env_from == {"ANTHROPIC_API_KEY": KEY_ENV}
    with pytest.raises(ConfigurationError, match="API root"):
        adapter.build_command(task(tmp_path, endpoint=CHAT))


def test_mini_parses_measured_usage_from_the_trajectory(tmp_path: Path) -> None:
    trajectory = (SAMPLES / "mini_trajectory_chat.json").read_text()
    runner = StubRunner({"/tmp/aicsbench-mini-t1/trajectory.json": trajectory})
    result = MiniSweAgentAdapter({"wire_api": "chat"}).run(task(tmp_path, endpoint=CHAT), runner)
    assert result.succeeded
    tokens = result.usage.tokens
    assert tokens.input_tokens.value == 240
    assert tokens.output_tokens.value == 40
    assert tokens.total_tokens.value == 280
    assert result.usage.turns.value == 2
    assert not result.usage.cost.is_available
    # The key travels by variable name; the generated config holds no secret.
    assert MINI_CONFIG_ENV not in (runner.calls[1]["env"] or {})


def test_mini_fails_a_repeated_format_error(tmp_path: Path) -> None:
    trajectory = json.loads((SAMPLES / "mini_trajectory_chat.json").read_text())
    trajectory["messages"][-1]["extra"]["exit_status"] = "RepeatedFormatError"
    runner = StubRunner({"/tmp/aicsbench-mini-t1/trajectory.json": json.dumps(trajectory)})
    result = MiniSweAgentAdapter({"wire_api": "chat"}).run(task(tmp_path, endpoint=CHAT), runner)
    assert not result.succeeded
    assert "RepeatedFormatError" in (result.error or "")


def test_mini_rejects_subscription(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError, match="API-key only"):
        MiniSweAgentAdapter().default_auth(AuthMode.SUBSCRIPTION)


# -- Cline -------------------------------------------------------------------


def test_cline_profile_has_no_key_value(tmp_path: Path) -> None:
    adapter = ClineAdapter({"wire_api": "messages"})
    profile = adapter.provider_profile(task(tmp_path, endpoint=ROOT))
    entry = profile["providers"]["anthropic"]
    assert entry["settings"] == {
        "provider": "anthropic",
        "model": "mock-model",
        "baseUrl": "https://gateway.example.com",
    }
    assert "apiKey" not in entry["settings"]
    assert MARKER not in json.dumps(profile)


def test_cline_reads_the_key_from_the_provider_variable(tmp_path: Path) -> None:
    """The built-in manifests declare apiKeyEnv; the adapter renames into it."""
    adapter = ClineAdapter({"wire_api": "messages"})
    assert adapter.endpoint_auth(ROOT).env_from == {"ANTHROPIC_API_KEY": KEY_ENV}
    chat = ClineAdapter({"wire_api": "chat"})
    assert chat.endpoint_auth(CHAT).env_from == {"OPENAI_API_KEY": KEY_ENV}


def test_cline_command_points_at_the_generated_profile(tmp_path: Path) -> None:
    adapter = ClineAdapter({"wire_api": "chat"})
    cmd = adapter.build_command(task(tmp_path, endpoint=CHAT))
    assert cmd[0] == "cline"
    assert "--json" in cmd and "--yolo" in cmd
    # The pinned CLI reads <data-dir>/settings/providers.json, so the data dir
    # is the generated config root.
    assert cmd[cmd.index("--data-dir") + 1] == "/tmp/aicsbench-cline-t1/config"
    assert adapter.endpoint_env(task(tmp_path, endpoint=CHAT)) == {
        CLINE_PROVIDER_SETTINGS_PATH: "/tmp/aicsbench-cline-t1/config/settings/providers.json"
    }


def test_cline_rejects_a_key_from_another_provider(tmp_path: Path) -> None:
    """openai-native reads OPENAI_API_KEY; an Anthropic-keyed endpoint cannot serve it."""
    anthropic_keyed = EndpointConfig(
        provider="mock",
        base_url="https://gateway.example.com",
        api_key_env="ANTHROPIC_API_KEY",
    )
    adapter = ClineAdapter({"wire_api": "responses"})
    with pytest.raises(ConfigurationError, match="OPENAI_API_KEY"):
        adapter.build_command(task(tmp_path, endpoint=anthropic_keyed))


def test_cline_parses_the_terminal_run_result(tmp_path: Path) -> None:
    sample = (SAMPLES / "cline_run_result.json").read_text()
    runner = StubRunner()
    runner.run = _stdout_runner(sample, runner)  # type: ignore[method-assign]
    result = ClineAdapter({"wire_api": "messages"}).run(task(tmp_path, endpoint=ROOT), runner)
    assert result.succeeded
    tokens = result.usage.tokens
    assert tokens.input_tokens.value == 240
    assert tokens.output_tokens.value == 40
    assert tokens.total_tokens.value == 280
    assert result.usage.turns.value == 2
    assert result.reported_model.value == "anthropic/mock-model"
    assert not result.usage.cost.is_available


def test_cline_fails_an_error_finish_reason(tmp_path: Path) -> None:
    sample = json.loads((SAMPLES / "cline_run_result.json").read_text())
    sample["finishReason"] = "error"
    runner = StubRunner()
    runner.run = _stdout_runner(json.dumps(sample), runner)  # type: ignore[method-assign]
    result = ClineAdapter({"wire_api": "messages"}).run(task(tmp_path, endpoint=ROOT), runner)
    assert not result.succeeded
    assert "error" in (result.error or "")


def test_cline_rate_limit_sample_is_detected(tmp_path: Path) -> None:
    sample = (SAMPLES / "cline_rate_limit.jsonl").read_text()
    runner = StubRunner()
    runner.run = _stdout_runner(sample, runner)  # type: ignore[method-assign]
    result = ClineAdapter({"wire_api": "messages"}).run(task(tmp_path, endpoint=ROOT), runner)
    assert not result.succeeded
    assert result.rate_limit_events and result.rate_limit_events[0].fatal
    assert "429" in result.rate_limit_events[0].message


def test_cline_rejects_subscription(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError, match="API-key only"):
        ClineAdapter().default_auth(AuthMode.SUBSCRIPTION)


def _stdout_runner(sample: str, runner: StubRunner) -> Any:
    """A run() that writes ``sample`` to the requested stdout path."""

    def run(command: Any, *, timeout_seconds: int, **kw: Any) -> CommandResult:
        command = list(command)
        runner.calls.append({"command": command, "timeout": timeout_seconds, **kw})
        if kw.get("stdout_path"):
            Path(kw["stdout_path"]).write_text(sample)
        return CommandResult(
            command=command, exit_code=0, stdout=sample, stderr="", duration_seconds=0.0
        )

    return run


# -- the shared key rule -----------------------------------------------------


@pytest.mark.parametrize(
    ("cls", "options"),
    [
        (VibeAdapter, {"api_style": "chat"}),
        (MiniSweAgentAdapter, {"wire_api": "chat"}),
        (ClineAdapter, {"wire_api": "chat"}),
    ],
)
def test_the_key_value_never_reaches_a_generated_config(
    cls: Any, options: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the key set on the host, only its variable name is written."""
    monkeypatch.setenv(KEY_ENV, MARKER)
    adapter = cls(options)
    built = task(tmp_path, endpoint=CHAT)
    texts: list[str] = []
    if isinstance(adapter, VibeAdapter):
        texts.append(adapter.provider_config(built))
    elif isinstance(adapter, MiniSweAgentAdapter):
        texts.append(adapter.config(built))
    else:
        texts.append(json.dumps(adapter.provider_profile(built)))
    texts.append(" ".join(adapter.build_command(built)))
    assert all(MARKER not in text for text in texts)


# -- review findings ---------------------------------------------------------


def test_cline_default_auth_targets_the_default_provider(tmp_path: Path) -> None:
    """Without an endpoint the CLI keeps provider 'cline', which reads CLINE_API_KEY."""
    assert ClineAdapter().default_auth(AuthMode.API_KEY).env == ["CLINE_API_KEY"]
    # A custom host variable is renamed into the variable the provider reads;
    # passing it through unchanged would leave the CLI without a credential.
    renamed = ClineAdapter({"api_key_env": "MY_CLINE_KEY"}).default_auth(AuthMode.API_KEY)
    assert renamed.env == []
    assert renamed.env_from == {"CLINE_API_KEY": "MY_CLINE_KEY"}


def test_cline_recovered_rate_limit_is_recorded_without_failing(tmp_path: Path) -> None:
    """A 429 the CLI retried is a real hit, but the completed run still passes."""
    lines = [
        {
            "type": "agent_event",
            "event": {
                "type": "error",
                "error": {"name": "Error", "message": "429 rate limit exceeded"},
                "recoverable": True,
                "iteration": 1,
            },
        },
        {
            "type": "run_result",
            "finishReason": "completed",
            "iterations": 2,
            "usage": {
                "inputTokens": 10,
                "outputTokens": 2,
                "cacheReadTokens": 0,
                "cacheWriteTokens": 0,
                "totalCost": 0,
            },
            "model": {"id": "m", "provider": "anthropic"},
            "text": "done",
        },
    ]
    runner = StubRunner()
    runner.run = _stdout_runner("\n".join(json.dumps(x) for x in lines), runner)  # type: ignore[method-assign]
    result = ClineAdapter({"wire_api": "messages"}).run(task(tmp_path, endpoint=ROOT), runner)
    assert result.succeeded
    assert [e.fatal for e in result.rate_limit_events] == [False]
    assert "429" in result.rate_limit_events[0].message


def test_mini_does_not_double_count_cache_tokens() -> None:
    """LiteLLM's prompt_tokens already includes the cache buckets.

    For 900 cached of 1000 input, adding the bucket again would report 1900.
    """
    trajectory = {
        "messages": [
            {
                "role": "assistant",
                "extra": {
                    "response": {
                        "model": "claude",
                        "usage": {
                            "prompt_tokens": 1000,
                            "completion_tokens": 50,
                            "cache_read_input_tokens": 900,
                            "cache_creation_input_tokens": 0,
                        },
                    }
                },
            }
        ]
    }
    usage, _ = MiniSweAgentAdapter().parse_usage({"trajectory": trajectory})
    assert usage.tokens.input_tokens.value == 1000
    assert usage.tokens.cached_input_tokens.value == 900
    assert usage.tokens.total_tokens.value == 1050


def test_mini_image_layer_installs_python_and_overrides_pip_user() -> None:
    layer = MiniSweAgentAdapter().image_layer()
    assert {"python3", "python3-venv"} <= set(layer.requires)
    install = layer.install_commands[0]
    # PIP_USER=1 is exported by some stacks and pip refuses it in a venv.
    assert install.count("PIP_USER=0") == 2
    # mini has no --version option; --help prints the pinned version banner.
    assert "mini --version" not in install
    assert "--help" in install


def test_vibe_image_layer_keeps_uv_out_of_root_home() -> None:
    install = VibeAdapter().image_layer().install_commands[0]
    assert "UV_TOOL_DIR=/opt/uv/tools" in install
    assert "UV_PYTHON_INSTALL_DIR=/opt/uv/python" in install


def test_cline_loop_bound_is_named_for_what_it_enforces() -> None:
    adapter = ClineAdapter({"wire_api": "chat", "max_consecutive_mistakes": 7})
    cmd = adapter.build_command(task(Path("/tmp"), endpoint=CHAT))
    assert cmd[cmd.index("--retries") + 1] == "7"
    with pytest.raises(ValueError, match="max_consecutive_mistakes"):
        default_registry.create("cline", {"max_consecutive_mistakes": 0})
