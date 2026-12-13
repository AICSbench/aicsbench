"""xAI Grok Build (``grok``) adapter.

Checked against the upstream user guide (custom models, headless mode,
authentication, config reference) and the pinned Linux binary itself on
2026-12-06:

* ``grok -p <prompt> --output-format json`` prints one JSON object: ``text``,
  ``stopReason``, ``sessionId``, ``requestId``, and - when the prompt reached a
  model - ``usage``, ``num_turns`` and ``modelUsage``. A launch failure prints
  ``{"type": "error", "message": ...}`` and exits non-zero, so the error object
  is the run's reason, not a normal result.
* Custom models are ``[model.<name>]`` entries in ``$GROK_HOME/config.toml``
  with ``model``, ``base_url``, ``api_backend`` (``chat_completions``,
  ``responses`` or ``messages``), ``env_key`` and ``env_http_headers``. The
  key is read from ``env_key`` by name, so the config file never holds it.
  This is a *different* auth path from the ``GROK_MODELS_BASE_URL`` catalog:
  that one fetches ``{base_url}/models`` at startup and always authenticates
  that request with ``XAI_API_KEY`` (or an auth-provider token), which a trial
  does not have. The adapter therefore never sets ``GROK_MODELS_BASE_URL``.
* ``messages`` (Anthropic Messages) authenticates with ``Authorization:
  Bearer`` like the other backends; Anthropic's own ``x-api-key`` header is
  only sent when the model declares it in ``env_http_headers``. The adapter
  does that for the Messages backend, reading the key from the same
  ``env_key`` variable and the protocol version from a non-secret variable the
  adapter sets. A gateway that rejects the extra Bearer header cannot use this
  backend; the pinned build's per-model ``auth_scheme`` does not change the
  wire header. See ``docs/agents.md``.
* Grok writes a session title with a separate model call. Its model defaults
  to the built-in ``grok-4.6`` and is *not* covered by ``-m``, so on a gateway
  it would either 404 (silently - the title is best effort) or bill a
  different model. The adapter pins ``[models] session_summary`` to the same
  custom model, which is the documented switch for that call. The call's
  tokens are not part of the reported ``usage``; the adapter says so in the
  input-token note rather than inventing a total.
* ``[features] turn_summary = false`` disables the per-turn dashboard summary
  and its title refresh, so one trial makes one measured conversation.
* ``--always-approve`` auto-approves tool calls; the trial container is the
  isolation boundary. ``--sandbox disabled`` stops the CLI wrapping commands
  in its own sandbox inside that container. ``--no-auto-update`` and
  ``[cli] auto_update = false`` keep the pinned build in place.
* ``--disallowed-tools Agent`` removes subagent spawning: a subagent picks a
  model from the catalog (``subagent_model_inheritance`` defaults to off), so
  leaving it on could send part of a run to a provider the endpoint does not
  own. Web search/fetch are removed too, so a trial cannot reach the internet
  beyond its gateway.
* Project-level ``.grok/config.toml`` and ``.mcp.json`` are *not* read for
  models (they are only scanned for MCP servers), and the adapter still sets
  ``GROK_HOME`` to a per-trial directory and disables the Claude/Codex/Cursor
  compatibility scans so a generated workspace cannot change the harness.
* ``GROK_HOME`` points at a per-trial directory that holds the generated
  config, so the agent never sees the user's ``~/.grok/auth.json``. Only the
  endpoint's key variable is passed in; ``XAI_API_KEY`` is not.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, ClassVar

from aicsbench.agents.base import AgentCapabilities, AgentRunResult, AgentTask
from aicsbench.agents.cli import (
    AGENT_HOME,
    CliAgentAdapter,
    ParsedOutput,
    int_or_none,
    json_lines,
    token_metric,
)
from aicsbench.agents.registry import register_agent
from aicsbench.config.auth import AgentAuthConfig, CredentialFile
from aicsbench.config.experiment import EndpointConfig
from aicsbench.environment.base import AgentImageLayer, CommandResult, CommandRunner
from aicsbench.errors import ConfigurationError
from aicsbench.models.enums import AuthMode, MetricSource
from aicsbench.models.metrics import Metric, TokenUsage, UsageMetrics

GROK_VERSION = "1.0.104"
"""Pinned Grok Build release, installed from xAI's published Linux binaries."""

GROK_OPENCODE_SESSION_ENV = "AICSBENCH_OPENCODE_SESSION"
GROK_ANTHROPIC_VERSION_ENV = "AICSBENCH_GROK_ANTHROPIC_VERSION"
"""Env var holding the ``anthropic-version`` header value for the Messages backend.

``env_http_headers`` maps a header to the *name of an environment variable*,
so a static value cannot be written inline. The adapter sets this variable for
the agent command only; it is not a secret.
"""

GROK_MODELS_ENV = "AICSBENCH_GROK_CONFIG"
"""Env var carrying the generated ``config.toml`` until the adapter writes it.

The value is written to ``<grok-home>/config.toml`` and then removed from the
environment before the agent starts, so the run itself never sees it.
"""

_OPTIONS = {"api_backend", "anthropic_version"}

_BACKENDS = ("chat_completions", "responses", "messages")
"""The three ``api_backend`` values the CLI documents."""

_DEFAULT_ANTHROPIC_VERSION = "2023-06-01"
"""``anthropic-version`` header value added for the Messages backend."""

_DISABLED_TOOLS = "Agent,web_search,web_fetch"
"""Subagents (which pick their own model) and internet tools are removed.

The trial container is the isolation boundary for *permissions*, but a
subagent would select a model from the catalog and web tools would egress
beyond the gateway, so neither belongs in a measured BYOK run.
"""

_FAILURE_STOPS = frozenset({"max_tokens", "refusal", "cancelled", "max_turn_requests"})
"""``stopReason`` values that mean the model did not finish the turn.

``end_turn`` is the only success token the CLI documents.
"""


@register_agent
class GrokAdapter(CliAgentAdapter):
    name = "grok"
    display_name = "Grok Build"
    executable = "grok"
    cli_version: ClassVar[str] = GROK_VERSION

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
            requires=[],
            install_commands=[
                # Official prebuilt Linux binaries, pinned by version. The
                # installer script resolves 'stable' to whatever is current,
                # so the artifact URL is used directly. The binary is static
                # PIE (no glibc version floor) and root-owned outside the
                # agent's home, so a background update cannot replace it.
                'case "$(uname -m)" in '
                "x86_64|amd64) arch=x86_64 ;; "
                "aarch64|arm64) arch=aarch64 ;; "
                '*) echo "grok: unsupported architecture $(uname -m); '
                'supported: x86_64, aarch64" >&2; exit 1 ;; esac; '
                "curl -fsSL --retry 3 --connect-timeout 20 --max-time 900 "
                "-o /tmp/grok "
                f'"https://x.ai/cli/grok-{self.cli_version}-linux-${{arch}}"'
                " || { echo 'grok: download failed' >&2; exit 1; }; "
                "install -m 0755 /tmp/grok /usr/local/bin/grok; "
                "rm -f /tmp/grok; "
                "grok --version",
            ],
            env={"GROK_DISABLE_AUTOUPDATER": "1"},
        )

    def default_auth(self, mode: AuthMode) -> AgentAuthConfig:
        """Subscription (signed-in) and API-key credentials for a direct run.

        A trial is a fresh, non-interactive container, so it cannot run the
        browser or device-code flow. The signed-in store is
        ``$GROK_HOME/auth.json``; it is copied for a subscription run and never
        read from the user's home by the CLI itself.
        """
        if mode is AuthMode.SUBSCRIPTION:
            return AgentAuthConfig(
                mode=mode,
                files=[
                    # Matches the CLI's own default store; the adapter keeps
                    # GROK_HOME at /home/agent/.grok for a direct run.
                    _credential_file(),
                ],
            )
        return AgentAuthConfig(mode=mode, env=["XAI_API_KEY"])

    def endpoint_auth(self, endpoint: EndpointConfig) -> AgentAuthConfig:
        """The generated ``[model.*]`` entry reads the key through ``env_key``."""
        return AgentAuthConfig(mode=AuthMode.API_KEY, env=[endpoint.api_key_env])

    def validate_options(self, options: dict[str, Any]) -> None:
        unknown = set(options) - _OPTIONS
        if unknown:
            raise ValueError(f"unknown grok options {sorted(unknown)}; known: {sorted(_OPTIONS)}")
        backend = options.get("api_backend", "chat_completions")
        if backend not in _BACKENDS:
            raise ValueError(f"grok api_backend must be one of {list(_BACKENDS)}, got {backend!r}")
        version = options.get("anthropic_version", _DEFAULT_ANTHROPIC_VERSION)
        if not isinstance(version, str) or not version.strip():
            raise ValueError("grok anthropic_version must be a non-empty string")

    # -- execution ------------------------------------------------------------

    def build_command(self, task: AgentTask) -> list[str]:
        if task.endpoint is not None and not task.model:
            raise ConfigurationError(
                "grok needs an explicit model with a custom endpoint; set model in the "
                "agent selection"
            )
        cmd = [
            self.executable,
            "--no-auto-update",
            "--output-format",
            "json",
            "--always-approve",
            # The trial container is the sandbox; a nested sandbox would wrap
            # every command and change what the agent's tools observe.
            "--sandbox",
            "disabled",
            # Subagents would pick their own (catalog) model; web tools would
            # egress past the gateway.
            "--disallowed-tools",
            _DISABLED_TOOLS,
            "--cwd",
            task.workdir,
        ]
        if task.model:
            cmd += ["--model", self.command_model(task)]
        if task.reasoning_effort:
            cmd += ["--reasoning-effort", task.reasoning_effort]
        return [*cmd, "-p", task.prompt]

    def command_model(self, task: AgentTask) -> str:
        """The ``--model`` value: the generated entry's name for an endpoint run.

        A custom model is selected by its ``[model.<name>]`` key, not by the
        provider's model ID: that ID is what the entry sends upstream. A direct
        run uses the model ID from the catalog.
        """
        if task.endpoint is None:
            return task.model or ""
        return _entry_name(self._upstream_model(task))

    def endpoint_env(self, task: AgentTask) -> dict[str, str]:
        """Point the CLI at the per-trial config; the key travels separately."""
        if task.endpoint is None:
            return {}
        env = {"GROK_HOME": self._grok_home(task)}
        if self._backend() == "messages":
            env[GROK_ANTHROPIC_VERSION_ENV] = str(
                self.options.get("anthropic_version", _DEFAULT_ANTHROPIC_VERSION)
            )
        if task.opencode_go_headers:
            env[GROK_OPENCODE_SESSION_ENV] = task.trial_id
        return env

    def _backend(self) -> str:
        return str(self.options.get("api_backend", "chat_completions"))

    def model_config(self, task: AgentTask) -> dict[str, Any]:
        """The generated ``config.toml`` document for a custom endpoint."""
        endpoint = task.endpoint
        assert endpoint is not None
        model = self._upstream_model(task)
        if not model:
            raise ConfigurationError(
                "grok needs an explicit model with a custom endpoint; set model in the "
                "agent selection"
            )
        entry: dict[str, Any] = {
            "model": model,
            "base_url": endpoint.base_url,
            "name": model,
            "env_key": endpoint.api_key_env,
            "api_backend": self._backend(),
        }
        if entry["api_backend"] == "messages":
            # The Messages protocol expects Anthropic's x-api-key header; the
            # CLI's own Bearer header is not what most gateways check. Both
            # values are read from environment variables by name: the key from
            # the endpoint's own variable, the version from one the adapter
            # sets for the agent command.
            entry["env_http_headers"] = {
                "x-api-key": endpoint.api_key_env,
                "anthropic-version": GROK_ANTHROPIC_VERSION_ENV,
            }
            if task.opencode_go_headers:
                # Grok appends /messages, not /v1/messages.
                base_url = endpoint.base_url.rstrip("/")
                if base_url.endswith("/anthropic"):
                    entry["base_url"] = base_url + "/v1"
        if task.opencode_go_headers:
            headers = entry.setdefault("env_http_headers", {})
            headers["x-opencode-session"] = GROK_OPENCODE_SESSION_ENV
        if task.reasoning_effort:
            # The request carries reasoning_effort only for a model that
            # declares it; otherwise the CLI drops the flag.
            entry["supports_reasoning_effort"] = True
        name = _entry_name(model)
        return {
            "cli": {"auto_update": False},
            "features": {
                # One measured conversation: no per-turn dashboard summary,
                # no title refresh, no remote catalog/assets, no telemetry.
                "turn_summary": False,
                "title_refresh": False,
                "remote_fetch": False,
                "telemetry": False,
            },
            "dashboard": {"enabled": False},
            "compat.claude": {"agents": False, "hooks": False, "mcps": False, "skills": False},
            "compat.codex": {"hooks": False, "skills": False},
            "compat.cursor": {"agents": False, "hooks": False, "mcps": False, "skills": False},
            "models": {
                "default": name,
                # The session-title call is separate from -m and otherwise
                # defaults to the built-in grok-4.6; pin it to the gateway.
                "session_summary": name,
                # The CLI retries a failed request 15 times with backoff, so a
                # dead gateway would burn the whole trial and look like a
                # timeout. One retry still absorbs a transient error, and a
                # real failure is reported in seconds.
                "max_retries": 1,
            },
            f'model."{name}"': entry,
        }

    def _upstream_model(self, task: AgentTask) -> str:
        """The model ID sent to the gateway.

        A ``<endpoint.provider>/`` prefix only labels the endpoint for results;
        gateway model IDs may contain slashes of their own, so only that
        provider's own prefix is dropped.
        """
        endpoint = task.endpoint
        assert endpoint is not None
        return _strip_provider_prefix(task.model or "", endpoint.provider)

    def config_toml(self, task: AgentTask) -> str:
        """Render :meth:`model_config` as TOML."""
        lines: list[str] = []
        for table, values in self.model_config(task).items():
            lines.extend(_toml_table(table, values))
        return "\n".join(lines).lstrip("\n") + "\n"

    def run(self, task: AgentTask, runner: CommandRunner) -> AgentRunResult:
        """Write the generated config, run Grok, and remove the config again."""
        if task.endpoint is None:
            return super().run(task, runner)
        home = self._grok_home(task)
        # The document arrives in an environment variable scoped to this one
        # command and is written with a shell redirection, so neither the
        # payload nor the key appears in argv or the agent's environment.
        write = runner.run(
            [
                "sh",
                "-c",
                f'mkdir -p "$1" && printf %s "${GROK_MODELS_ENV}" > "$1/config.toml"',
                "sh",
                home,
            ],
            timeout_seconds=60,
            env={GROK_MODELS_ENV: self.config_toml(task)},
        )
        if not write.ok:
            return self._failed(task, f"could not write {home}/config.toml")
        try:
            return super().run(task, runner)
        finally:
            runner.run(["rm", "-rf", home], timeout_seconds=60)

    @staticmethod
    def _grok_home(task: AgentTask) -> str:
        trial = re.sub(r"[^A-Za-z0-9_.-]", "_", task.trial_id)
        return f"/tmp/aicsbench-grok-{trial}"

    def _failed(self, task: AgentTask, message: str) -> AgentRunResult:
        now = datetime.now(timezone.utc)
        return AgentRunResult(
            exit_code=None,
            started_at=now,
            finished_at=now,
            # Record the argv that would have run, without the config payload.
            command=["<grok>", "--model", self.command_model(task), "<prompt>"],
            error=message,
        )

    # -- output ---------------------------------------------------------------

    def parse_output(self, stdout: str) -> ParsedOutput:
        raw: dict[str, Any] = {
            "session_id": None,
            "request_id": None,
            "stop_reason": None,
            "is_error": False,
            "usage": None,
            "num_turns": None,
            "model_usage": {},
            "final_message": None,
            "errors": [],
            "events": [],
        }
        errors: list[str] = []
        for event in _json_objects(stdout):
            raw["events"].append(event)
            kind = event.get("type")
            if kind == "error":
                message = event.get("message")
                if isinstance(message, str) and message:
                    errors.append(message)
                raw["is_error"] = True
                continue
            if kind != "result":
                continue
            # ``json`` prints exactly one result object; keep the last if a
            # build ever emits more than one.
            raw["session_id"] = event.get("session_id") or event.get("sessionId")
            raw["request_id"] = event.get("request_id") or event.get("requestId")
            raw["stop_reason"] = event.get("stopReason")
            raw["num_turns"] = event.get("num_turns")
            if isinstance(event.get("usage"), dict):
                raw["usage"] = event["usage"]
            if isinstance(event.get("modelUsage"), dict):
                raw["model_usage"] = event["modelUsage"]
            text = event.get("result")
            if isinstance(text, str) and text:
                raw["final_message"] = text
            elif isinstance(event.get("text"), str):
                raw["final_message"] = event["text"]
            if event.get("is_error") or str(event.get("subtype", "")).startswith("error"):
                message = event.get("error") or event.get("message") or event.get("subtype")
                errors.append(str(message or "grok reported an error"))
        stop = raw["stop_reason"]
        if isinstance(stop, str) and stop in _FAILURE_STOPS:
            errors.append(f"grok stopped with stop reason '{stop}'")
        raw["errors"] = errors
        return ParsedOutput(raw=raw, errors=errors)

    def reported_failure(self, parsed: ParsedOutput, result: CommandResult) -> bool:
        return bool(parsed.errors)

    def stderr_errors(self, stderr: str) -> list[str]:
        """A launch failure (unknown model, bad config) prints to stderr too."""
        return [line for line in stderr.splitlines()[-20:] if line.strip()]

    def parse_usage(self, raw: dict[str, Any]) -> tuple[UsageMetrics, Metric[str]]:
        usage = raw.get("usage") if isinstance(raw.get("usage"), dict) else {}
        assert isinstance(usage, dict)
        fresh = int_or_none(usage.get("input_tokens"))
        read = int_or_none(usage.get("cache_read_input_tokens"))
        written = int_or_none(usage.get("cache_creation_input_tokens"))
        output = int_or_none(usage.get("output_tokens"))
        reasoning = int_or_none(usage.get("reasoning_tokens"))
        total = int_or_none(usage.get("total_tokens"))
        failed = bool(raw.get("is_error")) or (
            isinstance(raw.get("stop_reason"), str) and raw["stop_reason"] in _FAILURE_STOPS
        )
        if failed and not any(
            value for value in (fresh, read, written, output, total) if value is not None
        ):
            # A run that failed before inference reports a zeroed usage object;
            # that is "not measured", not a real zero-token run.
            fresh = read = written = output = reasoning = total = None
        # The CLI reports uncached input, cache reads and cache writes as
        # disjoint buckets, so adding them back keeps the platform's "all
        # input tokens, of which cached" meaning.
        total_in = None if fresh is None else fresh + (read or 0) + (written or 0)
        tokens = TokenUsage(
            accounting_scheme=None,
            input_tokens=token_metric(
                total_in,
                "input + cache reads + cache writes; excludes the session-title call",
            ),
            cached_input_tokens=token_metric(read),
            output_tokens=token_metric(output),
            reasoning_tokens=token_metric(reasoning, "reported separately by the CLI"),
            total_tokens=token_metric(
                total
                if total is not None
                else (None if total_in is None or output is None else total_in + output)
            ),
        )
        turns = int_or_none(raw.get("num_turns"))
        return (
            UsageMetrics(
                tokens=tokens,
                cost=Metric[float].unavailable(
                    "grok reports cost only for models it prices; a gateway run "
                    "leaves it unavailable",
                    unit="USD",
                ),
                turns=(
                    Metric[int].of(turns, MetricSource.AGENT_REPORTED, note="agent turns")
                    if turns is not None
                    else Metric[int].unavailable("not reported by the agent")
                ),
            ),
            _reported_model(raw),
        )


def _json_objects(stdout: str) -> list[dict[str, Any]]:
    """The JSON objects in ``stdout``: one pretty-printed document or JSONL.

    ``--output-format json`` prints a single indented object, so a line-based
    reader would see only its first ``{``. A build that also logs a JSON line
    is handled by falling back to JSONL.
    """
    text = stdout.strip()
    if text.startswith("{"):
        try:
            value = json.loads(text)
        except json.JSONDecodeError:
            pass
        else:
            return [value] if isinstance(value, dict) else []
    return list(json_lines(stdout))


def _toml_table(name: str, values: dict[str, Any]) -> list[str]:
    """One TOML table: its scalars, then any nested table it holds."""
    scalars = [(k, v) for k, v in values.items() if not isinstance(v, dict)]
    nested = [(k, v) for k, v in values.items() if isinstance(v, dict)]
    lines = ["", f"[{name}]"]
    lines.extend(f"{_toml_key(k)} = {_toml_value(v)}" for k, v in scalars)
    for key, child in nested:
        lines.extend(_toml_table(f"{name}.{_toml_key(key)}", child))
    return lines


def _toml_value(value: Any) -> str:
    """A TOML scalar. JSON string escaping is valid inside a TOML basic string."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return json.dumps(value)
    raise TypeError(f"cannot render {type(value).__name__} as a TOML value")


def _toml_key(key: str) -> str:
    """A bare TOML key when the name allows it, else a quoted one."""
    return key if re.fullmatch(r"[A-Za-z0-9_-]+", key) else json.dumps(key)


def _reported_model(raw: dict[str, Any]) -> Metric[str]:
    """The model named by ``modelUsage``, when exactly one served the run."""
    usage = raw.get("model_usage")
    if not isinstance(usage, dict) or not usage:
        return Metric[str].unavailable("grok did not report which model served the run")
    names = sorted(str(name) for name in usage)
    if len(names) > 1:
        return Metric[str].unavailable("several models served the run: " + ", ".join(names))
    return Metric[str].of(names[0], MetricSource.AGENT_REPORTED)


def _entry_name(requested: str) -> str:
    """The ``[model.<name>]`` key for a requested model.

    Grok selects a custom model by its config key, and the key must not contain
    characters TOML would need to quote, so the provider's model ID is used as
    the key with any other character replaced. A ``provider/`` prefix that only
    labels the endpoint is dropped first.
    """
    return re.sub(r"[^A-Za-z0-9_.-]", "-", requested) or "bench"


def _strip_provider_prefix(model: str, provider: str) -> str:
    """Remove ``<provider>/`` only when it labels this endpoint.

    Gateway model IDs may contain slashes of their own (``org/model``), so a
    blind first-segment split would truncate the ID the gateway expects.
    """
    prefix = f"{provider}/"
    return model[len(prefix) :] if model.startswith(prefix) else model


def _credential_file() -> CredentialFile:
    return CredentialFile(
        source=Path("~/.grok/auth.json"),
        target=f"{AGENT_HOME}/.grok/auth.json",
    )
