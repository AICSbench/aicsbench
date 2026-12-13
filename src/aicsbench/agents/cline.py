"""Cline CLI (``cline``) adapter.

Checked against the pinned CLI 3.0.76 on 2026-12-06:

* ``cline --json --yolo -c <workdir> "<prompt>"`` runs headless and writes one
  JSON object per line on stdout. ``run_result`` is the terminal record:
  ``finishReason`` (``completed`` or ``aborted``), ``iterations`` and
  ``usage`` (``inputTokens``, ``outputTokens``, ``cacheReadTokens``,
  ``cacheWriteTokens``, ``totalCost``). ``run_aborted`` follows an aborted
  run. A ``finishReason`` other than ``completed`` fails the trial even when
  the process exits 0.
* Cline's own tool set is ``read_files``, ``run_commands``, ``editor`` and
  ``submit_and_exit``. A run ends only on ``submit_and_exit``; a response
  without it is treated as incomplete and the loop continues. ``--retries``
  limits **consecutive mistakes**, not successful turns or total iterations,
  so it does not cap a well-behaved loop; the trial timeout is the elapsed-time
  bound for a run that never submits.
* Auth is env-only. The CLI's built-in provider manifests declare
  ``apiKeyEnv`` (``ANTHROPIC_API_KEY``, ``OPENAI_API_KEY``, ...), and
  ``~/.cline/data/settings/providers.json`` accepts a profile that names the
  provider, model and base URL **without** an ``apiKey``. Verified against the
  pinned build: such a profile sends ``x-api-key``/``Authorization`` from the
  environment and never writes the value back to the profile or the log.
  ``cline auth --apikey`` would persist the value, so the adapter never uses
  it.
* Custom endpoint routing is per provider ID, and the three protocols are
  three different provider IDs:
    * ``openai-compatible`` → Chat Completions at ``<baseUrl>/chat/completions``
    * ``openai-native`` → Responses at ``<baseUrl>/responses``
    * ``anthropic`` → Anthropic Messages at ``<baseUrl>/messages``
  The adapter writes the profile with the base URL and the model and never a
  key. Each of the three paths was exercised against a mock gateway with a
  tool loop and a ``submit_and_exit`` completion.
* **Rejected paths on this pin.** ``cline auth --baseurl`` refuses the
  Anthropic provider ("base URL is only supported for OpenAI and
  OpenAI-compatible providers"), while it accepts ``openai-compatible`` and
  ``openai-native``. The Anthropic profile can therefore only be written
  directly, not created by the CLI's auth command; the adapter writes it itself
  and documents that. Each provider also resolves its own key variable, so the
  adapter rejects an endpoint key that belongs to a different provider (for
  example an ``ANTHROPIC_API_KEY`` endpoint serving the ``openai-native``
  Responses provider) before the trial starts.
* ``totalCost`` is Cline's own estimate, not a gateway bill; cost is recorded
  as unavailable. ``usage.inputTokens`` already includes the cache buckets
  (the CLI reports them as separate counters over the same input), so no
  adjustment is added.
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
    json_lines,
    rate_limit_events,
    token_metric,
)
from aicsbench.agents.registry import register_agent
from aicsbench.config.auth import AgentAuthConfig
from aicsbench.config.experiment import EndpointConfig
from aicsbench.environment.base import AgentImageLayer, CommandResult, CommandRunner
from aicsbench.errors import ConfigurationError
from aicsbench.models.enums import AuthMode, MetricSource
from aicsbench.models.metrics import Metric, TokenUsage, UsageMetrics
from aicsbench.models.results import RateLimitEvent

CLINE_PROVIDERS = {
    "chat": "openai-compatible",
    "responses": "openai-native",
    "messages": "anthropic",
}
"""The Cline provider ID each explicit wire name selects.

The provider ID is also the request shape: Cline's Anthropic client posts to
``/messages``, its OpenAI client to ``/responses``, and the compatible client
to ``/chat/completions``.
"""

CLINE_PROVIDER_KEY_ENVS = {
    "openai-compatible": "OPENAI_API_KEY",
    "openai-native": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
}
"""The env var each built-in provider's manifest declares for its key."""

_OTHER_PROVIDER_KEY_ENVS = {
    "OPENAI_API_KEY": {"ANTHROPIC_API_KEY", "GEMINI_API_KEY"},
    "ANTHROPIC_API_KEY": {"OPENAI_API_KEY", "GEMINI_API_KEY"},
}
"""A key variable that belongs to a different provider than the one selected."""

CLINE_PROFILE_ENV = "AICSBENCH_CLINE_PROFILE"
"""Env var carrying the generated ``providers.json`` for the one write command."""

CLINE_PROVIDER_SETTINGS_PATH = "CLINE_PROVIDER_SETTINGS_PATH"
"""The variable the CLI reads for its ``providers.json`` path."""

_OPTIONS = {"api_key_env", "wire_api", "max_consecutive_mistakes"}

DEFAULT_MAX_CONSECUTIVE_MISTAKES = 200
"""The CLI's ``--retries`` value: consecutive mistakes before it exits.

Cline documents the flag as the maximum number of consecutive mistakes, not a
cap on successful tool turns. It is also the only iteration bound the CLI
exposes, so a run that keeps making successful calls without
``submit_and_exit`` is still stopped by the trial timeout. The option name
matches what the flag enforces; the task timeout remains the elapsed-time
limit.
"""

_TERMINAL_FINISH = "completed"


@register_agent
class ClineAdapter(CliAgentAdapter):
    name = "cline"
    display_name = "Cline CLI"
    executable = "cline"
    cli_version: ClassVar[str] = "3.0.76"

    def capabilities(self) -> AgentCapabilities:
        return AgentCapabilities(
            structured_output=True,
            reports_token_usage=True,
            reports_cost=False,
            reports_turns=True,
            reports_rate_limits=True,
            supports_reasoning_effort=True,
            supports_mcp=False,
            supported_auth_modes=(AuthMode.API_KEY,),
            token_accounting_scheme=None,
        )

    def image_layer(self) -> AgentImageLayer:
        return AgentImageLayer(
            agent=self.name,
            cli_version=self.cli_version,
            requires=["node"],
            install_commands=[
                f"npm install -g --no-audit --no-fund cline@{self.cli_version} && cline --version"
            ],
            env={
                # Keep the pinned CLI from checking for a newer release, and
                # keep telemetry off the measured run.
                "CLINE_NO_INTERACTIVE": "1",
                "CLINE_TELEMETRY_DISABLED": "1",
            },
        )

    def default_auth(self, mode: AuthMode) -> AgentAuthConfig:
        if mode is AuthMode.SUBSCRIPTION:
            raise ConfigurationError(
                "cline is API-key only in a trial: Cline's own subscription needs an "
                "interactive sign-in this adapter does not copy; give the selection an "
                "endpoint with auth_mode 'api_key'"
            )
        # Without an endpoint the CLI keeps its default provider, ``cline``,
        # whose manifest reads CLINE_API_KEY. That provider is Cline's own
        # account API, so a direct run needs a Cline key; an OpenAI or
        # Anthropic key only works through an endpoint, where the adapter
        # selects the matching provider. A custom ``api_key_env`` is renamed
        # into CLINE_API_KEY for the same reason: passing ``MY_CLINE_KEY``
        # through unchanged would leave the CLI without a credential.
        key_env = str(self.options.get("api_key_env", "CLINE_API_KEY"))
        if key_env == "CLINE_API_KEY":
            return AgentAuthConfig(mode=mode, env=[key_env])
        return AgentAuthConfig(mode=mode, env_from={"CLINE_API_KEY": key_env})

    def endpoint_auth(self, endpoint: EndpointConfig) -> AgentAuthConfig:
        """The built-in provider reads its key from its own variable.

        Cline does not take one gateway key for every provider: each provider
        ID resolves its own ``apiKeyEnv``, so the endpoint's key is renamed into
        the selected provider's variable. An endpoint key that is itself
        another provider's variable (an Anthropic key serving the OpenAI
        Responses provider) is refused: the CLI would send it to the wrong
        provider's API and the run would fail after a request, not before it.
        """
        provider = self._provider_id()
        container = CLINE_PROVIDER_KEY_ENVS[provider]
        if endpoint.api_key_env in _OTHER_PROVIDER_KEY_ENVS[container]:
            raise ConfigurationError(
                f"cline's {provider!r} provider reads its key from {container}, but the "
                f"endpoint's api_key_env is {endpoint.api_key_env}; a key for another "
                "provider cannot authenticate it. Use the provider that matches the key "
                "(for example wire_api 'messages' with ANTHROPIC_API_KEY), or give the "
                "trial an endpoint keyed for this provider"
            )
        if container == endpoint.api_key_env:
            return AgentAuthConfig(mode=AuthMode.API_KEY, env=[endpoint.api_key_env])
        return AgentAuthConfig(mode=AuthMode.API_KEY, env_from={container: endpoint.api_key_env})

    def validate_options(self, options: dict[str, Any]) -> None:
        unknown = set(options) - _OPTIONS
        if unknown:
            raise ValueError(f"unknown cline options {sorted(unknown)}; known: {sorted(_OPTIONS)}")
        wire = options.get("wire_api")
        if wire is not None and wire not in CLINE_PROVIDERS:
            raise ValueError(
                f"cline wire_api must be one of {sorted(CLINE_PROVIDERS)}, got {wire!r}"
            )
        mistakes = options.get("max_consecutive_mistakes", DEFAULT_MAX_CONSECUTIVE_MISTAKES)
        if type(mistakes) is not int or mistakes <= 0:
            raise ValueError(
                f"cline max_consecutive_mistakes must be a positive integer, got {mistakes!r}"
            )

    # -- protocol -------------------------------------------------------------

    def wire_api(self, task: AgentTask) -> str:
        """The protocol the trial uses.

        With an endpoint the protocol is explicit; guessing between Chat,
        Responses and Messages would measure a different wire than the one the
        operator selected.
        """
        if task.endpoint is None:
            return "chat"
        wire = self.options.get("wire_api")
        if wire is None:
            raise ConfigurationError(
                "cline needs an explicit protocol with a custom endpoint: set the agent "
                "option wire_api to 'chat', 'responses' or 'messages'"
            )
        return str(wire)

    def _provider_id(self) -> str:
        return CLINE_PROVIDERS[str(self.options.get("wire_api") or "chat")]

    # -- execution ------------------------------------------------------------

    def provider_profile(self, task: AgentTask) -> dict[str, Any]:
        """The generated ``providers.json``: provider, model and base URL, no key.

        The key is deliberately absent: Cline resolves it from the provider's
        ``apiKeyEnv`` at request time, so nothing secret is written to disk.
        """
        endpoint = task.endpoint
        assert endpoint is not None
        if not task.model:
            raise ConfigurationError(
                "cline needs an explicit model with a custom endpoint; set model in the "
                "agent selection"
            )
        wire = self.wire_api(task)
        provider = CLINE_PROVIDERS[wire]
        settings = {
            "provider": provider,
            "model": task.model,
            "baseUrl": _provider_base_url(endpoint, wire),
            **({"headers": task.opencode_go_headers} if task.opencode_go_headers else {}),
        }
        return {
            "version": 1,
            "lastUsedProvider": provider,
            "modes": {},
            "providers": {
                provider: {
                    "settings": settings,
                    # A timestamp is required by the pinned reader; a fixed one
                    # keeps the generated profile deterministic.
                    "updatedAt": "1970-01-01T00:00:00.000Z",
                    "tokenSource": "manual",
                }
            },
        }

    def endpoint_env(self, task: AgentTask) -> dict[str, str]:
        """Point the CLI at the generated profile.

        ``--data-dir`` only moves state; ``CLINE_PROVIDER_SETTINGS_PATH`` is the
        variable the pinned build reads for ``providers.json``. Without it the
        CLI silently uses the invoking home's profile and its own account.
        """
        if task.endpoint is None:
            return {}
        return {CLINE_PROVIDER_SETTINGS_PATH: self._profile_path(task)}

    def build_command(self, task: AgentTask) -> list[str]:
        if task.endpoint is not None:
            self.provider_profile(task)
            self.endpoint_auth(task.endpoint)
        if task.auth_mode is AuthMode.SUBSCRIPTION:
            self.default_auth(AuthMode.SUBSCRIPTION)
        mistakes = self.options.get("max_consecutive_mistakes", DEFAULT_MAX_CONSECUTIVE_MISTAKES)
        cmd = [
            self.executable,
            "--json",
            "--yolo",
            "--data-dir",
            self._config_dir(task),
            "--cwd",
            task.workdir,
            "--retries",
            str(mistakes),
        ]
        if task.model:
            cmd += ["--model", task.model]
        if task.reasoning_effort:
            cmd += ["--thinking", task.reasoning_effort]
        cmd.append(task.prompt)
        return cmd

    def run(self, task: AgentTask, runner: CommandRunner) -> AgentRunResult:
        """Write the isolated profile, run Cline, then remove it."""
        directory = self._config_dir(task)
        profile = self.provider_profile(task) if task.endpoint is not None else None
        # The pinned CLI reads <data-dir>/settings/providers.json; writing the
        # file anywhere else leaves it on its own account and provider.
        setup = ['mkdir -p "$1/settings"', 'chmod 700 "$1"']
        if profile is not None:
            setup.append(f'printf %s "${{{CLINE_PROFILE_ENV}}}" > "$1/settings/providers.json"')
        write = runner.run(
            ["sh", "-c", " && ".join(setup) + ' && echo "$1"', "sh", directory],
            timeout_seconds=60,
            env={CLINE_PROFILE_ENV: json.dumps(profile)} if profile is not None else None,
        )
        if not write.ok:
            return self._failed(task, f"could not prepare {directory}")
        try:
            result = super().run(task, runner)
        finally:
            runner.run(["rm", "-rf", self._root(task)], timeout_seconds=60)
        result.raw["config_dir"] = directory
        return result

    def parse_output(self, stdout: str) -> ParsedOutput:
        raw: dict[str, Any] = {
            "run_result": None,
            "run_aborted": None,
            "errors": [],
            "recovered_errors": [],
            "final_message": None,
        }
        errors: list[str] = []
        recovered: list[str] = []
        for event in json_lines(stdout):
            kind = event.get("type")
            if kind == "run_result":
                raw["run_result"] = event
                if isinstance(event.get("text"), str):
                    raw["final_message"] = event["text"]
            elif kind == "run_aborted":
                raw["run_aborted"] = event
                message = event.get("message") or event.get("reason") or "run aborted"
                errors.append(str(message))
            elif kind == "agent_event":
                inner = event.get("event") if isinstance(event.get("event"), dict) else {}
                assert isinstance(inner, dict)
                if inner.get("type") == "error" and inner.get("recoverable"):
                    # The CLI retried and may still finish; a 429 here is a
                    # limit that was hit and recovered, not a failed run.
                    recovered.append(_error_message(inner))
            elif kind == "error":
                errors.append(_error_message(event))
        result = raw["run_result"] if isinstance(raw["run_result"], dict) else {}
        finish = result.get("finishReason")
        if finish is not None and finish != _TERMINAL_FINISH and not errors:
            errors.append(f"cline finished with reason '{finish}'")
        raw["errors"] = errors
        raw["recovered_errors"] = recovered
        return ParsedOutput(raw=raw, errors=errors)

    def reported_failure(self, parsed: ParsedOutput, result: CommandResult) -> bool:
        return bool(parsed.errors)

    def detect_rate_limits(
        self, stdout: str, stderr: str, raw: dict[str, Any]
    ) -> list[RateLimitEvent]:
        """Record a limit the CLI hit and recovered from, without failing the run.

        Cline retries a 429 and can go on to complete. That hit is real and is
        reported as a non-fatal event; a fatal one comes from the normal
        failure path when the run itself fails.
        """
        value = raw.get("recovered_errors")
        recovered: list[Any] = value if isinstance(value, list) else []
        failed = bool(raw.get("errors"))
        events = rate_limit_events([str(message) for message in recovered], failed=failed)
        if failed:
            # A terminal error that names a limit is fatal even when an
            # earlier retry had recovered: the run did not finish.
            terminal = rate_limit_events(
                [str(message) for message in raw.get("errors") or []], failed=True
            )
            seen = {event.message for event in events}
            events += [event for event in terminal if event.message not in seen]
        return events

    def stderr_errors(self, stderr: str) -> list[str]:
        return [line for line in stderr.splitlines()[-20:] if line.strip()]

    def parse_usage(self, raw: dict[str, Any]) -> tuple[UsageMetrics, Metric[str]]:
        """The terminal ``run_result`` usage, measured by Cline per run.

        ``aggregateUsage`` repeats the same totals, so it is never added on top.
        """
        result = raw.get("run_result") if isinstance(raw.get("run_result"), dict) else {}
        assert isinstance(result, dict)
        usage = result.get("usage") if isinstance(result.get("usage"), dict) else {}
        assert isinstance(usage, dict)
        input_tokens = int_or_none(usage.get("inputTokens"))
        output_tokens = int_or_none(usage.get("outputTokens"))
        cached = int_or_none(usage.get("cacheReadTokens"))
        iterations = int_or_none(result.get("iterations"))
        tokens = TokenUsage(
            accounting_scheme=None,
            input_tokens=token_metric(input_tokens, "includes cache read and write"),
            cached_input_tokens=token_metric(cached),
            output_tokens=token_metric(output_tokens),
            total_tokens=token_metric(
                None
                if input_tokens is None or output_tokens is None
                else input_tokens + output_tokens
            ),
        )
        usage_metrics = UsageMetrics(
            tokens=tokens,
            cost=Metric[float].unavailable(
                "cline reports its own estimate, not a gateway bill", unit="USD"
            ),
            turns=(
                Metric[int].of(iterations, MetricSource.AGENT_REPORTED, note="agent iterations")
                if iterations is not None
                else Metric[int].unavailable("not reported by the agent")
            ),
        )
        model = result.get("model") if isinstance(result.get("model"), dict) else {}
        assert isinstance(model, dict)
        model_id = model.get("id")
        provider = model.get("provider")
        label = (
            f"{provider}/{model_id}"
            if isinstance(provider, str) and isinstance(model_id, str)
            else model_id
        )
        reported = (
            Metric[str].of(label, MetricSource.AGENT_REPORTED)
            if isinstance(label, str) and label
            else Metric[str].unavailable("cline did not report the model that answered")
        )
        return usage_metrics, reported

    # -- helpers --------------------------------------------------------------

    @staticmethod
    def _root(task: AgentTask) -> str:
        trial = re.sub(r"[^A-Za-z0-9_.-]", "_", task.trial_id)
        return f"/tmp/aicsbench-cline-{trial}"

    def _config_dir(self, task: AgentTask) -> str:
        return f"{self._root(task)}/config"

    def _profile_path(self, task: AgentTask) -> str:
        return f"{self._config_dir(task)}/settings/providers.json"

    def _failed(self, task: AgentTask, message: str) -> AgentRunResult:
        now = datetime.now(timezone.utc)
        return AgentRunResult(
            exit_code=None,
            started_at=now,
            finished_at=now,
            command=self.redact(self.build_command(task), task),
            error=message,
        )


def _provider_base_url(endpoint: EndpointConfig, wire: str) -> str:
    """The base URL for the selected provider.

    Cline's Anthropic client posts to ``<baseUrl>/messages`` and its OpenAI
    clients to ``<baseUrl>/responses`` or ``<baseUrl>/chat/completions``: all
    three expect the API base (the ``/v1``-style root), which is what an
    OpenAI-compatible gateway publishes. The URL is used verbatim.
    """
    return endpoint.base_url.rstrip("/")


def _error_message(event: Any) -> str:
    if isinstance(event, dict):
        error = event.get("error")
        if isinstance(error, dict):
            message = error.get("message")
            if isinstance(message, str):
                return message
        message = event.get("message")
        if isinstance(message, str):
            return message
    return str(event)
