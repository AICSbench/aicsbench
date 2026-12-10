"""Tencent CodeBuddy Code CLI (``codebuddy``) adapter.

Checked against the official docs (models.json, headless mode, environment
variables, stream-json turn usage) and the pinned CLI itself on 2026-12-06:

* ``codebuddy -p <prompt> --output-format stream-json -y`` prints JSONL: a
  ``system``/``init`` record, user and assistant messages, per-stage
  ``system``/``usage_update`` records, a terminal ``usage_update`` snapshot and
  one ``result`` record. ``--output-format json`` prints the same ``result``
  alone. The adapter reads the terminal ``result``.
* ``-y`` (``--dangerously-skip-permissions``) is required for non-interactive
  tool use. ``--permission-mode bypassPermissions`` and
  ``CODEBUDDY_IS_SANDBOX=1`` (process environment only) skip the remaining
  HIGH/CRITICAL confirmations; the trial container is the isolation boundary.
* ``CODEBUDDY_DISABLE_BACKGROUND_TASKS=1`` keeps a one-shot run from leaving
  background work behind, and ``CODEBUDDY_CODE_DISABLE_AUTO_MEMORY``,
  ``CODEBUDDY_DISABLE_CRON`` and ``CODEBUDDY_SKIP_BUILTIN_MARKETPLACE`` keep
  the measured run free of project memory, schedules and marketplace plugins.
* ``result.usage`` is **session-cumulative**: on the second turn it already
  contains the first turn's tokens. The adapter reads that terminal snapshot
  once and never adds the per-stage ``usage_update`` records, which the docs
  also say must not be summed with it. ``input_tokens`` includes the cached
  prompt tokens (a gateway reported 780 sent, 260 cached; the CLI reported
  420 after its own title call), so no cache adjustment is needed.
* ``total_cost_usd`` is a USD field and is never filled with credits; the
  turn snapshot's ``creditStatus``/``credits`` are credits, not money.
* **Custom models** are ``models.json`` entries under
  ``~/.codebuddy/models.json`` or ``<workspace>/.codebuddy/models.json``
  (https://www.workbuddy.ai/docs/cli/models). ``url`` is the **complete**
  request path (``/chat/completions``), ``api`` ``openai-responses`` switches
  the protocol and takes a base URL, ``apiKey`` supports ``${VAR}``
  references. The adapter generates that file, naming the key's variable.
* **Authentication limits, measured on the pinned build.** A ``models.json``
  entry alone is not enough: the CLI refuses to start a headless run without a
  session, and ``CODEBUDDY_API_KEY`` alone creates an anonymous one that the
  model layer then rejects with "Authentication required. Please use /login
  command to sign in to your account" before any request leaves the process.
  A gateway key therefore needs ``CODEBUDDY_API_KEY`` **and** a Tencent
  account/session (or the product-gateway ``CODEBUDDY_BASE_URL`` form). The
  adapter refuses to build a command without a session credential and never
  treats the anonymous ``CODEBUDDY_API_KEY`` as one.
* **``CODEBUDDY_BASE_URL`` is not a custom model provider.** The docs say it
  only retargets the product's own Chat protocol endpoint and that vendor
  protocols, including Anthropic's, are not adapted there. The adapter never
  sets it for a custom endpoint: a ``models.json`` entry is the only
  documented custom-model path.
* Native Anthropic Messages is **not documented** for a custom model; only
  Chat Completions and (with ``api: openai-responses``) the Responses API are.
  The adapter rejects an ``anthropic`` wire format rather than guess.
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
    token_metric,
)
from aicsbench.agents.registry import register_agent
from aicsbench.config.auth import AgentAuthConfig
from aicsbench.config.experiment import EndpointConfig
from aicsbench.environment.base import AgentImageLayer, CommandRunner
from aicsbench.errors import ConfigurationError
from aicsbench.models.enums import AuthMode, MetricSource
from aicsbench.models.metrics import Metric, TokenUsage, UsageMetrics

CODEBUDDY_MODELS_ENV = "AICSBENCH_CODEBUDDY_MODELS_JSON"
"""Env var carrying the generated ``models.json`` until the adapter writes it."""

CODEBUDDY_SESSION_ENV = "CODEBUDDY_AUTH_TOKEN"
"""The CLI's platform session token; a custom model still needs one.

``CODEBUDDY_API_KEY`` alone authenticates an anonymous session that the model
layer rejects before the configured endpoint is called.
"""

_WIRE_API_VALUES = {"chat": None, "responses": "openai-responses"}
"""``EndpointConfig.wire_api`` -> ``models.json`` ``api``; Chat is the default."""

_OPTIONS = {"max_turns"}


@register_agent
class CodeBuddyAdapter(CliAgentAdapter):
    name = "codebuddy"
    display_name = "CodeBuddy CLI"
    executable = "codebuddy"
    cli_version: ClassVar[str] = "2.189.0"

    def capabilities(self) -> AgentCapabilities:
        return AgentCapabilities(
            structured_output=True,
            reports_token_usage=True,
            reports_cost=True,
            reports_turns=True,
            reports_rate_limits=True,
            supports_reasoning_effort=True,
            supports_mcp=False,
            # A custom model still needs a platform session, so an endpoint run
            # carries the endpoint key plus that session.
            supported_auth_modes=(AuthMode.API_KEY,),
            token_accounting_scheme=None,
        )

    def image_layer(self) -> AgentImageLayer:
        return AgentImageLayer(
            agent=self.name,
            cli_version=self.cli_version,
            requires=["node"],
            install_commands=[
                f"npm install -g --no-audit --no-fund @tencent-ai/codebuddy-code@{self.cli_version}"
            ],
            env={
                "DISABLE_AUTOUPDATER": "1",
                "DISABLE_TELEMETRY": "1",
                "DISABLE_ERROR_REPORTING": "1",
                # One-shot runs must not leave background work behind.
                "CODEBUDDY_DISABLE_BACKGROUND_TASKS": "1",
                "CODEBUDDY_CODE_DISABLE_AUTO_MEMORY": "1",
                "CODEBUDDY_DISABLE_CRON": "1",
                "CODEBUDDY_SKIP_BUILTIN_MARKETPLACE": "1",
            },
        )

    def default_auth(self, mode: AuthMode) -> AgentAuthConfig:
        if mode is AuthMode.SUBSCRIPTION:
            raise ConfigurationError(
                "codebuddy is API-key only in a trial: its subscription login is an "
                "interactive Tencent sign-in. Give the selection an endpoint whose "
                "api_key_env holds the gateway key, and keep CODEBUDDY_AUTH_TOKEN set"
            )
        return AgentAuthConfig(mode=mode, env=["CODEBUDDY_AUTH_TOKEN"])

    def endpoint_auth(self, endpoint: EndpointConfig) -> AgentAuthConfig:
        """The generated models.json reads the key through ``${VAR}``.

        The CLI still requires a platform session for a custom model, so the
        endpoint key is passed next to ``CODEBUDDY_AUTH_TOKEN`` rather than
        instead of it.
        """
        env = [endpoint.api_key_env]
        if endpoint.api_key_env != CODEBUDDY_SESSION_ENV:
            env.append(CODEBUDDY_SESSION_ENV)
        return AgentAuthConfig(mode=AuthMode.API_KEY, env=env)

    def validate_options(self, options: dict[str, Any]) -> None:
        unknown = set(options) - _OPTIONS
        if unknown:
            raise ValueError(
                f"unknown codebuddy options {sorted(unknown)}; known: {sorted(_OPTIONS)}"
            )
        max_turns = options.get("max_turns")
        if max_turns is not None and (
            isinstance(max_turns, bool) or not isinstance(max_turns, int) or max_turns <= 0
        ):
            raise ValueError("codebuddy option 'max_turns' must be a positive integer")

    def build_command(self, task: AgentTask) -> list[str]:
        if task.endpoint is None:
            raise ConfigurationError(
                "codebuddy needs a custom model endpoint: a direct run selects a built-in "
                "model, and only a models.json entry names a gateway"
            )
        # Raise the same errors preflight would, before any command is built.
        self.models_config(task)
        cmd = [
            self.executable,
            "-p",
            task.prompt,
            "--output-format",
            "stream-json",
            "--model",
            self.command_model(task),
            "-y",
            "--permission-mode",
            "bypassPermissions",
        ]
        if task.reasoning_effort:
            cmd += ["--effort", task.reasoning_effort]
        if self.options.get("max_turns"):
            cmd += ["--max-turns", str(self.options["max_turns"])]
        return cmd

    def endpoint_env(self, task: AgentTask) -> dict[str, str]:
        """No endpoint variables: the custom model is a generated models.json.

        ``CODEBUDDY_BASE_URL`` deliberately stays unset; it retargets the
        product's Chat protocol and does not adapt a vendor endpoint.
        """
        return {"CODEBUDDY_IS_SANDBOX": "1"}

    def command_model(self, task: AgentTask) -> str:
        """The model ID the generated ``models.json`` declares."""
        if not task.model:
            raise ConfigurationError(
                "codebuddy needs an explicit model with a custom endpoint; set model to "
                "'<provider>/<model>' or the model ID the gateway serves"
            )
        endpoint = task.endpoint
        assert endpoint is not None
        return _strip_provider_prefix(task.model, endpoint.provider)

    def models_config(self, task: AgentTask) -> dict[str, Any]:
        """The generated ``models.json`` for one endpoint."""
        endpoint = task.endpoint
        assert endpoint is not None
        model = self.command_model(task)
        entry: dict[str, Any] = {
            "id": model,
            "name": model,
            "vendor": endpoint.provider,
            "apiKey": f"${{{endpoint.api_key_env}}}",
            "url": self.request_url(endpoint),
            "supportsToolCall": True,
        }
        api = _WIRE_API_VALUES.get(endpoint.wire_api or "chat")
        if endpoint.wire_api == "anthropic":
            raise ConfigurationError(
                "codebuddy does not document a native Anthropic Messages endpoint for a "
                "custom model; use wire_api 'chat' or 'responses'"
            )
        if api is not None:
            entry["api"] = api
        if task.reasoning_effort:
            entry["supportsReasoning"] = True
        return {"models": [entry], "availableModels": [model]}

    @staticmethod
    def request_url(endpoint: EndpointConfig) -> str:
        """The ``url`` field: Chat needs the full path, Responses a base URL.

        The docs are explicit that a Chat entry's ``url`` is the complete
        request path (``.../chat/completions``) while a Responses entry takes
        the base URL and appends ``/responses`` itself.
        """
        url = endpoint.base_url.rstrip("/")
        if endpoint.wire_api == "responses":
            return url[: -len("/responses")] if url.endswith("/responses") else url
        if url.endswith("chat/completions"):
            return url
        return f"{url}/chat/completions"

    def run(self, task: AgentTask, runner: CommandRunner) -> AgentRunResult:
        """Write the generated models.json, run CodeBuddy, then remove it."""
        directory = self._config_dir(task)
        write = runner.run(
            [
                "sh",
                "-c",
                f'mkdir -p "$1" && printf %s "${{{CODEBUDDY_MODELS_ENV}}}" > "$1/models.json"',
                "sh",
                directory,
            ],
            timeout_seconds=60,
            env={CODEBUDDY_MODELS_ENV: json.dumps(self.models_config(task))},
        )
        if not write.ok:
            return self._failed(task, f"could not write {directory}/models.json")
        try:
            return super().run(task, runner)
        finally:
            runner.run(["rm", "-rf", directory], timeout_seconds=60)

    @staticmethod
    def _config_dir(task: AgentTask) -> str:
        trial = re.sub(r"[^A-Za-z0-9_.-]", "_", task.trial_id)
        return f"/tmp/aicsbench-codebuddy-{trial}"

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
            "init": None,
            "result": None,
            "is_error": None,
            "subtype": None,
            "errors": [],
            "final_message": None,
            "turn_usage": None,
        }
        for record in json_lines(stdout):
            kind = record.get("type")
            if kind == "system" and record.get("subtype") == "init":
                raw["init"] = record
                raw["session_id"] = record.get("session_id")
            elif kind == "assistant":
                message = record.get("message")
                if isinstance(message, dict):
                    for block in message.get("content") or []:
                        if isinstance(block, dict) and block.get("type") == "text":
                            raw["final_message"] = block.get("text")
            elif kind == "system" and record.get("subtype") == "usage_update":
                meta = record.get("_meta")
                turn = meta.get("codebuddy.ai/turnUsage") if isinstance(meta, dict) else None
                if isinstance(turn, dict) and turn.get("kind") == "snapshot":
                    raw["turn_usage"] = turn
            elif kind == "result":
                raw["result"] = record
                raw["subtype"] = record.get("subtype")
                raw["is_error"] = record.get("is_error")
                raw["session_id"] = record.get("session_id") or raw["session_id"]
                raw["errors"] = [str(e) for e in record.get("errors") or [] if str(e)]
        if raw["result"] is None:
            raw["errors"] = raw["errors"] or ["codebuddy did not report a result"]
        return ParsedOutput(raw=raw, errors=raw["errors"])

    def reported_failure(self, parsed: ParsedOutput, result: Any) -> bool:
        return parsed.raw.get("is_error") is True or bool(parsed.errors)

    def parse_usage(self, raw: dict[str, Any]) -> tuple[UsageMetrics, Metric[str]]:
        document = raw.get("result")
        result: dict[str, Any] = document if isinstance(document, dict) else {}
        nested = result.get("usage")
        usage: dict[str, Any] = nested if isinstance(nested, dict) else {}
        inputs = int_or_none(usage.get("input_tokens"))
        cached = int_or_none(usage.get("cache_read_input_tokens"))
        written = int_or_none(usage.get("cache_creation_input_tokens"))
        outputs = int_or_none(usage.get("output_tokens"))
        failed = raw.get("is_error") is True
        if failed and not any(v for v in (inputs, cached, written, outputs) if v):
            # A run that failed before inference reports zeroed totals.
            inputs = cached = written = outputs = None
        tokens = TokenUsage(
            accounting_scheme=None,
            input_tokens=token_metric(inputs, "includes cached input"),
            cached_input_tokens=token_metric(None if cached is None else cached + (written or 0)),
            output_tokens=token_metric(outputs),
            total_tokens=token_metric(
                None if inputs is None or outputs is None else inputs + outputs
            ),
        )
        cost = result.get("total_cost_usd")
        turns = int_or_none(result.get("num_turns"))
        model_usage = result.get("modelUsage")
        models = list(model_usage) if isinstance(model_usage, dict) else []
        reported = (
            Metric[str].of(models[0], MetricSource.AGENT_REPORTED)
            if len(models) == 1
            else Metric[str].unavailable(
                "codebuddy ran more than one model: " + ", ".join(sorted(models))
                if models
                else "codebuddy did not report the model that answered"
            )
        )
        return (
            UsageMetrics(
                tokens=tokens,
                cost=(
                    Metric[float].of(float(cost), MetricSource.AGENT_REPORTED, unit="USD")
                    if isinstance(cost, (int, float)) and not isinstance(cost, bool)
                    else Metric[float].unavailable("codebuddy did not report a cost", unit="USD")
                ),
                turns=(
                    Metric[int].of(turns, MetricSource.AGENT_REPORTED, note="agentic turns")
                    if turns is not None
                    else Metric[int].unavailable("codebuddy did not report a turn count")
                ),
            ),
            reported,
        )


def _strip_provider_prefix(model: str, provider: str) -> str:
    """Remove ``<provider>/`` only when it labels this endpoint.

    Gateway model IDs may contain slashes of their own (``org/model``), so a
    blind first-segment split would truncate the ID the gateway expects.
    """
    prefix = f"{provider}/"
    return model[len(prefix) :] if model.startswith(prefix) else model
