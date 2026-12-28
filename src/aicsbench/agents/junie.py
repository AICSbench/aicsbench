"""JetBrains Junie CLI (``junie``) adapter.

Checked against the official docs (custom LLM models, CLI reference,
environment variables, headless mode, configuration) and the pinned CLI itself
on 2026-12-06:

* ``junie --output-format json "<task>"`` runs one task headlessly and prints a
  single object: ``sessionId``, ``result`` (the agent's final summary),
  ``changes`` and ``llmUsage`` (one entry per model the run used, with
  ``calls``, ``cost``, ``inputTokens``, ``cacheInputTokens``,
  ``cacheCreateTokens`` and ``outputTokens``). ``json-stream`` prints the same
  events incrementally; the adapter reads the final ``json`` object.
* A custom model profile is a JSON file whose *filename* is the profile ID:
  ``<JUNIE_HOME>/models/<id>.json`` or ``<project>/.junie/models/<id>.json``
  (https://junie.jetbrains.com/docs/custom-llm-models.html). ``baseUrl`` is
  the **complete** endpoint URL - Junie appends no path - and ``apiType``
  selects the wire format: ``OpenAICompletion``, ``OpenAIResponses``,
  ``Anthropic`` or ``Google``. ``apiKey`` supports ``${VAR}`` references, so a
  generated profile names the key's variable and never holds its value.
* The CLI is selected with ``--model custom:<profile>``. ``primaryModel`` and
  ``fasterModel`` both inherit the top-level profile, so both roles reach the
  gateway. ``--effort`` must be one of the profile's declared ``efforts``;
  the generated profile declares the built-in levels so a requested effort is
  not rejected, and an effort other than ``none`` is sent as
  ``reasoning_effort`` (Chat Completions) or ``reasoning.effort`` (Responses).
* A Junie API key or JetBrains login is **not** required for a custom profile:
  a headless run with only the profile's gateway key reached the endpoint on
  all three wire formats. The CLI does not fail when the profile's endpoint
  rejects the key; it reports the provider error in ``errors``.
* ``--model-location`` adds the directory the adapter writes the profile to,
  and ``--skip-update-check`` keeps the pinned build from updating itself.
* A failed run still exits 0 in the observed builds: ``errors`` and the
  absence of ``result`` are the failure signal, so the adapter fails the run
  on either.
* ``inputTokens`` excludes the cached prompt tokens: against a gateway that
  reported 780 input / 260 cached, Junie reported ``inputTokens`` 520 and
  ``cacheInputTokens`` 260. The adapter adds the cache buckets back to keep
  the platform's "all input tokens, of which cached" meaning. The Anthropic
  wire format already reports all input tokens, so it needs no adjustment.
* Junie retries a rate-limited request for minutes without writing to stdout
  (28 requests in 2 minutes against a 429 endpoint), so a trial that hits a
  limit looks like a timeout. The adapter bounds the CLI with
  ``--max-steps`` (``max_steps`` option) and passes ``JUNIE_TIME_LIMIT``
  (``time_limit_seconds`` option) when set; the trial's own timeout still
  applies. A limit is reported from the CLI's ``errors`` text.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any, ClassVar

from aicsbench.agents.base import AgentCapabilities, AgentRunResult, AgentTask
from aicsbench.agents.cli import (
    CliAgentAdapter,
    ParsedOutput,
    int_or_none,
    token_metric,
)
from aicsbench.agents.registry import register_agent
from aicsbench.config.auth import AgentAuthConfig
from aicsbench.config.experiment import EndpointConfig
from aicsbench.environment.base import AgentImageLayer, CommandRunner
from aicsbench.errors import ConfigurationError
from aicsbench.models.enums import AuthMode, MetricSource
from aicsbench.models.metrics import Metric, TokenUsage, UsageMetrics

JUNIE_PROFILE_ID = "aicsbench"
"""Profile ID the adapter writes for a custom endpoint (the file's name)."""

JUNIE_PROFILES_ENV = "AICSBENCH_JUNIE_PROFILE_JSON"
"""Env var carrying the generated profile until the adapter writes it.

The value is written to ``<dir>/<profile>.json`` and then removed from the
environment before the agent starts, so the run itself never sees it.
"""

JUNIE_WIRE_APIS: dict[str, str] = {
    "chat": "OpenAICompletion",
    "responses": "OpenAIResponses",
    "anthropic": "Anthropic",
}
"""``EndpointConfig.wire_api`` -> Junie's ``apiType`` for a gateway run.

Junie has no default wire format: ``apiType`` is required and it never adds a
path to ``baseUrl``, so the endpoint must name the full request URL.
"""

JUNIE_WIRE_PATHS: dict[str, str] = {
    "chat": "chat/completions",
    "responses": "responses",
    "anthropic": "messages",
}
"""Request path each wire format expects, appended to a base URL that has none."""

EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
"""Built-in effort levels the generated profile declares."""

_OPTIONS = {"max_steps", "time_limit_seconds"}

_ANTHROPIC_WIRE = "anthropic"


@register_agent
class JunieAdapter(CliAgentAdapter):
    name = "junie"
    display_name = "Junie"
    executable = "junie"
    cli_version: ClassVar[str] = "4327.12"

    def capabilities(self) -> AgentCapabilities:
        return AgentCapabilities(
            structured_output=True,
            reports_token_usage=True,
            reports_cost=True,
            reports_turns=True,
            reports_rate_limits=True,
            supports_reasoning_effort=True,
            supports_mcp=False,
            # A trial container cannot complete the interactive JetBrains login,
            # and the custom-profile path needs no Junie account.
            supported_auth_modes=(AuthMode.API_KEY,),
            token_accounting_scheme=None,
        )

    def image_layer(self) -> AgentImageLayer:
        return AgentImageLayer(
            agent=self.name,
            cli_version=self.cli_version,
            requires=["unzip"],
            install_commands=[
                # The release archive holds the launcher at its root; a pinned
                # build tag keeps the CLI fixed. Keep junie-app next to the
                # launcher: it resolves the binary relative to its own path.
                'set -e; arch=$(uname -m); case "$arch" in '
                "x86_64|amd64) arch=amd64 ;; "
                "aarch64|arm64) arch=aarch64 ;; "
                '*) echo "junie: unsupported architecture $arch" >&2; exit 1 ;; esac; '
                "mkdir -p /opt/junie; "
                "curl -fsSL -o /tmp/junie.zip "
                f"https://github.com/JetBrains/junie/releases/download/{self.cli_version}"
                f"/junie-release-{self.cli_version}-linux-$arch.zip; "
                "unzip -q /tmp/junie.zip -d /opt/junie; "
                "printf '%s\\n' '#!/bin/sh' 'exec /opt/junie/junie \"$@\"' "
                "> /usr/local/bin/junie; chmod 0755 /usr/local/bin/junie; "
                "rm -f /tmp/junie.zip; "
                "junie --version",
            ],
            env={
                "JUNIE_SKIP_UPDATE_CHECK": "true",
                "JUNIE_SHARE_ANONYMOUS_STATISTICS": "false",
            },
        )

    def default_auth(self, mode: AuthMode) -> AgentAuthConfig:
        if mode is AuthMode.SUBSCRIPTION:
            raise ConfigurationError(
                "junie is API-key only in a trial: a fresh container cannot complete the "
                "interactive JetBrains login. Give the selection an endpoint whose "
                "api_key_env holds the gateway key"
            )
        return AgentAuthConfig(mode=mode, env=["JUNIE_API_KEY"])

    def endpoint_auth(self, endpoint: EndpointConfig) -> AgentAuthConfig:
        """The generated profile reads the key through Junie's ``${VAR}`` reference."""
        return AgentAuthConfig(mode=AuthMode.API_KEY, env=[endpoint.api_key_env])

    def validate_options(self, options: dict[str, Any]) -> None:
        unknown = set(options) - _OPTIONS
        if unknown:
            raise ValueError(f"unknown junie options {sorted(unknown)}; known: {sorted(_OPTIONS)}")
        for name in _OPTIONS:
            value = options.get(name)
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, int) or value <= 0
            ):
                raise ValueError(f"junie option '{name}' must be a positive integer")

    def build_command(self, task: AgentTask) -> list[str]:
        if task.endpoint is None:
            raise ConfigurationError(
                "junie needs a custom model endpoint: it has no default model that would run "
                "through a gateway, and a direct BYOK run needs a provider key this adapter "
                "does not configure"
            )
        # Raise the same errors preflight would, before any command is built.
        self.model_profile(task)
        cmd = [
            self.executable,
            "--model",
            f"custom:{JUNIE_PROFILE_ID}",
            "--output-format",
            "json",
            "--skip-update-check",
            "--model-location",
            self._profile_dir(task),
        ]
        if task.reasoning_effort:
            cmd += ["--effort", task.reasoning_effort]
        if self.options.get("max_steps"):
            cmd += ["--max-steps", str(self.options["max_steps"])]
        return [*cmd, "--task", task.prompt]

    def endpoint_env(self, task: AgentTask) -> dict[str, str]:
        """The generated profile is a file; ``JUNIE_TIME_LIMIT`` bounds retries."""
        limit = self.options.get("time_limit_seconds")
        return {"JUNIE_TIME_LIMIT": str(limit)} if limit else {}

    def model_profile(self, task: AgentTask) -> dict[str, Any]:
        """The generated custom model profile for one endpoint."""
        endpoint = task.endpoint
        assert endpoint is not None
        wire = self.wire_api(endpoint)
        profile: dict[str, Any] = {
            "id": self.command_model(task),
            "displayName": endpoint.provider,
            "providerName": endpoint.provider,
            "baseUrl": self.profile_base_url(endpoint, wire),
            "apiType": JUNIE_WIRE_APIS[wire],
            "apiKey": f"${{{endpoint.api_key_env}}}",
        }
        if task.opencode_go_headers:
            profile["extraHeaders"] = task.opencode_go_headers
        if task.reasoning_effort:
            # Declaring the levels keeps a requested effort from being rejected;
            # Junie only sends the reasoning field when one is active.
            profile["efforts"] = list(EFFORTS)
            profile["defaultEffort"] = task.reasoning_effort
        return profile

    @staticmethod
    def wire_api(endpoint: EndpointConfig) -> str:
        """Which wire format the endpoint speaks; Junie requires an explicit one."""
        if endpoint.wire_api is None:
            raise ConfigurationError(
                "junie needs the endpoint's wire_api ('chat', 'responses' or 'anthropic'): "
                "a custom profile requires an apiType and Junie never guesses one"
            )
        return endpoint.wire_api

    @staticmethod
    def profile_base_url(endpoint: EndpointConfig, wire: str) -> str:
        """The complete request URL Junie calls (it appends no path).

        A base URL that already names the request path is used as-is, so the
        ``/v1`` convention and a full ``/v1/chat/completions`` both work.
        """
        url = endpoint.base_url.rstrip("/")
        path = JUNIE_WIRE_PATHS[wire]
        if url.endswith(path):
            return url
        return f"{url}/{path}"

    def command_model(self, task: AgentTask) -> str:
        """The model ID the endpoint serves, without a ``<provider>/`` label."""
        if not task.model:
            raise ConfigurationError(
                "junie needs an explicit model with a custom endpoint; set model to "
                "'<provider>/<model>' or the model ID the gateway serves"
            )
        endpoint = task.endpoint
        assert endpoint is not None
        return _strip_provider_prefix(task.model, endpoint.provider)

    def run(self, task: AgentTask, runner: CommandRunner) -> AgentRunResult:
        """Write the generated profile, run Junie, then remove the profile again."""
        directory = self._profile_dir(task)
        profile = self.model_profile(task)
        write = runner.run(
            [
                "sh",
                "-c",
                f'mkdir -p "$1" && printf %s "${{{JUNIE_PROFILES_ENV}}}" '
                f'> "$1/{JUNIE_PROFILE_ID}.json"',
                "sh",
                directory,
            ],
            timeout_seconds=60,
            env={JUNIE_PROFILES_ENV: json.dumps(profile)},
        )
        if not write.ok:
            return self._failed(task, f"could not write {directory}/{JUNIE_PROFILE_ID}.json")
        try:
            result = super().run(task, runner)
        finally:
            runner.run(["rm", "-rf", directory], timeout_seconds=60)
        # The wire format decides whether the CLI's input count already holds
        # the cached prompt tokens; stamp it so usage is normalised the same
        # way whether or not the profile was written by this call.
        result.raw["profile"] = profile
        result.usage, result.reported_model = self.parse_usage(result.raw)
        return result

    @staticmethod
    def _profile_dir(task: AgentTask) -> str:
        trial = re.sub(r"[^A-Za-z0-9_.-]", "_", task.trial_id)
        return f"/tmp/aicsbench-junie-{trial}"

    def _failed(self, task: AgentTask, message: str) -> AgentRunResult:
        now = datetime.now(timezone.utc)
        return AgentRunResult(
            exit_code=None,
            started_at=now,
            finished_at=now,
            command=[self.executable, "--version"],
            error=message,
        )

    # -- output ---------------------------------------------------------------

    def parse_output(self, stdout: str) -> ParsedOutput:
        raw: dict[str, Any] = {
            "session_id": None,
            "result": None,
            "changes": [],
            "llm_usage": [],
            "errors": [],
        }
        document = _whole_json_object(stdout)
        if document is not None:
            raw["session_id"] = document.get("sessionId")
            result = document.get("result")
            raw["result"] = result if isinstance(result, str) else None
            changes = document.get("changes")
            raw["changes"] = changes if isinstance(changes, list) else []
            usage = document.get("llmUsage")
            raw["llm_usage"] = [u for u in usage or [] if isinstance(u, dict)]
            raw["errors"] = [str(e) for e in document.get("errors") or [] if str(e)]
        else:
            # A run that died before writing its summary: the launcher's own
            # message on stderr is the only signal, and there is no result.
            message = _last_error_line(stdout)
            if message:
                raw["errors"] = [message]
        if raw["result"] is None and not raw["errors"]:
            raw["errors"] = ["junie did not report a result"]
        return ParsedOutput(raw=raw, errors=raw["errors"])

    def reported_failure(self, parsed: ParsedOutput, result: Any) -> bool:
        return bool(parsed.errors)

    def parse_usage(self, raw: dict[str, Any]) -> tuple[UsageMetrics, Metric[str]]:
        entries = [u for u in raw.get("llm_usage") or [] if isinstance(u, dict)]

        def total(key: str) -> int | None:
            values = [int_or_none(u.get(key)) for u in entries]
            present = [v for v in values if v is not None]
            return sum(present) if present else None

        fresh, cached, written = (
            total("inputTokens"),
            total("cacheInputTokens"),
            total("cacheCreateTokens"),
        )
        outputs = total("outputTokens")
        # Chat Completions and Responses report fresh prompt tokens only; the
        # Anthropic wire format already counts the cache buckets inside input.
        includes_cache = self._wire_from(raw) == _ANTHROPIC_WIRE
        inputs = (
            fresh if includes_cache or fresh is None else fresh + (cached or 0) + (written or 0)
        )
        tokens = TokenUsage(
            accounting_scheme=None,
            input_tokens=token_metric(
                inputs,
                "includes cached input" if not includes_cache else "already includes cached input",
            ),
            cached_input_tokens=token_metric(None if cached is None else cached + (written or 0)),
            output_tokens=token_metric(outputs),
            total_tokens=token_metric(
                None if inputs is None or outputs is None else inputs + outputs
            ),
        )
        calls = total("calls")
        costs = [
            float(u["cost"])
            for u in entries
            if isinstance(u.get("cost"), (int, float)) and not isinstance(u.get("cost"), bool)
        ]
        usage = UsageMetrics(
            tokens=tokens,
            cost=(
                Metric[float].of(sum(costs), MetricSource.AGENT_REPORTED, unit="USD")
                if costs
                else Metric[float].unavailable("junie did not report a cost", unit="USD")
            ),
            turns=(
                Metric[int].unavailable("junie did not report a call count")
                if calls is None
                else Metric[int].of(calls, MetricSource.AGENT_REPORTED, note="model calls")
            ),
        )
        models = [str(u.get("model")) for u in entries if u.get("model")]
        reported = (
            Metric[str].of(models[0], MetricSource.AGENT_REPORTED)
            if len(set(models)) == 1
            else Metric[str].unavailable(
                "junie ran more than one model: " + ", ".join(sorted(set(models)))
                if models
                else "junie did not report the model that answered"
            )
        )
        return usage, reported

    @staticmethod
    def _wire_from(raw: dict[str, Any]) -> str:
        """The wire format this trial used, from the generated profile."""
        profile = raw.get("profile")
        api_type = profile.get("apiType") if isinstance(profile, dict) else None
        if not isinstance(api_type, str):
            return ""
        return next((wire for wire, name in JUNIE_WIRE_APIS.items() if name == api_type), "")


def _whole_json_object(stdout: str) -> dict[str, Any] | None:
    text = stdout.strip()
    if not text.startswith("{"):
        return None
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def _last_error_line(stdout: str) -> str | None:
    for line in reversed(stdout.splitlines()):
        line = line.strip()
        if line and not line.startswith("{"):
            return line[:500]
    return None


def _strip_provider_prefix(model: str, provider: str) -> str:
    """Remove ``<provider>/`` only when it labels this endpoint.

    Gateway model IDs may contain slashes of their own (``org/model``), so a
    blind first-segment split would truncate the ID the gateway expects.
    """
    prefix = f"{provider}/"
    return model[len(prefix) :] if model.startswith(prefix) else model
