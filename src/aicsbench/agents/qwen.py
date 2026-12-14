"""Qwen Code (``qwen``) adapter.

Checked against the official docs (headless mode, model providers, settings,
run-level budgets) and the pinned CLI itself on 2026-12-05:

* ``qwen -p <prompt> --output-format stream-json`` prints JSONL: a
  ``system``/``init`` record, one record per turn, and a terminal ``result``
  carrying ``subtype``, ``is_error``, ``num_turns``, the final text, ``usage``
  and ``stats``. ``--output-format json`` prints the same records as one array.
  The adapter reads the terminal ``result``; when the CLI dies before writing
  one it fails the run rather than inventing a result.
* ``usage.input_tokens`` includes the cached prompt tokens and
  ``cache_read_input_tokens`` is the cached subset, so the platform's "all
  input, of which cached" meaning needs no adjustment.
* ``--yolo`` (``--approval-mode yolo``) auto-approves tools; the trial
  container is the isolation boundary. ``QWEN_CODE_SUPPRESS_YOLO_WARNING=1``
  silences the CLI's own warning about that.
* ``--bare`` skips implicit discovery: project ``.qwen/settings.json``,
  ``QWEN.md``, extensions, skills, MCP servers, hooks and memory features are
  not loaded, so a generated workspace cannot redirect the provider or key.
  ``--auth-type`` must then be explicit; ``modelProviders`` entries in the
  user settings are still resolved.
* Custom endpoint: ``--auth-type openai --openai-base-url <base_url>`` plus the
  key in ``OPENAI_API_KEY``, the documented OpenAI-compatible credential
  (https://qwenlm.github.io/qwen-code-docs/en/users/configuration/model-providers).
  The key is renamed into that variable; its value never reaches argv.
* Qwen Code retries 429/529 with exponential backoff (10 attempts, 60 s first
  delay) and ``QWEN_CODE_UNATTENDED_RETRY`` only extends that. To keep a rate
  limit from turning into a trial timeout, the adapter bounds the CLI with
  ``--max-wall-time`` (120 s by default) and reports the CLI's
  own retry/abort messages, which name the 429, as the limit event.
* Subscription auth copies ``~/.qwen/oauth_creds.json``; API-key auth uses the
  provider's variable (``OPENAI_API_KEY`` by default).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, ClassVar

from aicsbench.agents.base import AgentCapabilities, AgentTask
from aicsbench.agents.cli import (
    AGENT_HOME,
    CliAgentAdapter,
    ParsedOutput,
    int_or_none,
    json_lines,
    rate_limit_events,
    token_metric,
)
from aicsbench.agents.registry import register_agent
from aicsbench.config.auth import AgentAuthConfig, CredentialFile
from aicsbench.config.experiment import EndpointConfig
from aicsbench.environment.base import AgentImageLayer, CommandResult
from aicsbench.errors import ConfigurationError
from aicsbench.models.enums import AuthMode, MetricSource
from aicsbench.models.metrics import Metric, TokenUsage, UsageMetrics
from aicsbench.models.results import RateLimitEvent

_OPTIONS = {"api_key_env", "wall_time_budget_seconds"}

_TERMINAL_FAILURE_SUBTYPES = ("error", "error_during_execution", "error_max_turns")
"""``result.subtype`` prefixes that mark a failed run even when it exits 0."""

QWEN_WALL_TIME_BUDGET_SECONDS = 120
"""Default CLI wall-clock budget for one trial.

Qwen Code retries 429/529 with exponential backoff (10 attempts, 60 s first
delay) and ``QWEN_CODE_UNATTENDED_RETRY`` only extends that. Bounding the CLI
keeps a rate limit from burning the whole trial; the budget abort exits 55 and
the retry record names the limit.

The bound must still leave room to write the implementation: a coding task on a
fresh stack needs minutes, not two, and a trial that hits this budget is a
failed trial rather than a rate limit. Set ``wall_time_budget_seconds`` in the
agent options to widen it (the trial's own timeout still applies).
"""


@register_agent
class QwenCodeAdapter(CliAgentAdapter):
    name = "qwen"
    display_name = "Qwen Code"
    executable = "qwen"
    cli_version: ClassVar[str] = "0.30.0"

    def capabilities(self) -> AgentCapabilities:
        return AgentCapabilities(
            structured_output=True,
            reports_token_usage=True,
            reports_turns=True,
            reports_rate_limits=True,
            supports_reasoning_effort=False,
            supports_mcp=False,
            supported_auth_modes=(AuthMode.SUBSCRIPTION, AuthMode.API_KEY),
            token_accounting_scheme=None,
        )

    def image_layer(self) -> AgentImageLayer:
        return AgentImageLayer(
            agent=self.name,
            cli_version=self.cli_version,
            requires=["node"],
            install_commands=[
                f"npm install -g --no-audit --no-fund @qwen-code/qwen-code@{self.cli_version}"
            ],
            env={
                # The trial container is the sandbox; the CLI's own warning
                # about --yolo without one is noise in the log.
                "QWEN_CODE_SUPPRESS_YOLO_WARNING": "1",
            },
        )

    def default_auth(self, mode: AuthMode) -> AgentAuthConfig:
        if mode is AuthMode.SUBSCRIPTION:
            return AgentAuthConfig(
                mode=mode,
                files=[
                    CredentialFile(
                        source=Path("~/.qwen/oauth_creds.json"),
                        target=f"{AGENT_HOME}/.qwen/oauth_creds.json",
                    )
                ],
            )
        key_env = str(self.options.get("api_key_env", "OPENAI_API_KEY"))
        if key_env == "OPENAI_API_KEY":
            return AgentAuthConfig(mode=mode, env=[key_env])
        # Qwen Code's OpenAI-compatible provider only consults OPENAI_API_KEY.
        return AgentAuthConfig(mode=mode, env_from={"OPENAI_API_KEY": key_env})

    def endpoint_auth(self, endpoint: EndpointConfig) -> AgentAuthConfig:
        """Qwen Code reads the OpenAI-compatible key from ``OPENAI_API_KEY``.

        The gateway key is renamed, not passed under its own name: Qwen Code
        only consults that one variable for an OpenAI-compatible provider.
        """
        return AgentAuthConfig(
            mode=AuthMode.API_KEY, env_from={"OPENAI_API_KEY": endpoint.api_key_env}
        )

    def validate_options(self, options: dict[str, Any]) -> None:
        unknown = set(options) - _OPTIONS
        if unknown:
            raise ValueError(f"unknown qwen options {sorted(unknown)}; known: {sorted(_OPTIONS)}")
        budget = options.get("wall_time_budget_seconds", QWEN_WALL_TIME_BUDGET_SECONDS)
        if type(budget) is not int or budget <= 0:
            raise ValueError(
                f"qwen wall_time_budget_seconds must be a positive integer, got {budget!r}"
            )

    def build_command(self, task: AgentTask) -> list[str]:
        if task.endpoint is not None and not task.model:
            raise ConfigurationError(
                "qwen needs an explicit model with a custom endpoint; set model in "
                "the agent selection"
            )
        budget = self.options.get("wall_time_budget_seconds", QWEN_WALL_TIME_BUDGET_SECONDS)
        cmd = [
            self.executable,
            "--bare",
            "--output-format",
            "stream-json",
            "--yolo",
            # A short CLI budget bounds Qwen Code's 429 retries; without it a
            # limit can burn the whole trial and look like a timeout.
            "--max-wall-time",
            f"{budget}s",
        ]
        if task.endpoint is not None:
            # --openai-base-url keeps the endpoint out of a workspace settings
            # file; the key stays in OPENAI_API_KEY. --bare stops a project
            # settings.json from selecting another provider.
            cmd += ["--auth-type", "openai", "--openai-base-url", task.endpoint.base_url]
        elif task.auth_mode is AuthMode.API_KEY:
            cmd += ["--auth-type", "openai"]
        elif task.auth_mode is AuthMode.SUBSCRIPTION:
            # --bare ignores the saved auth selection, so name the credential
            # type the copied oauth_creds.json belongs to.
            cmd += ["--auth-type", "qwen-oauth"]
        if task.model:
            cmd += ["--model", task.model]
        if task.opencode_go_headers:
            # Bare mode ignores generationConfig, including custom headers.
            cmd.remove("--bare")
            settings = json.dumps(
                {"model": {"generationConfig": {"customHeaders": task.opencode_go_headers}}}
            )
            return [
                "sh",
                "-c",
                "set -eu; QWEN_HOME=$(mktemp -d); export QWEN_HOME; "
                "trap 'rm -rf -- \"$QWEN_HOME\"' EXIT; "
                'printf "%s\\n" "$1" > "$QWEN_HOME/settings.json"; shift; "$@"',
                "sh",
                settings,
                *cmd,
                "-p",
                task.prompt,
            ]
        return [*cmd, "-p", task.prompt]

    # -- output ---------------------------------------------------------------

    def parse_output(self, stdout: str) -> ParsedOutput:
        records = list(json_lines(stdout))
        if not records:
            # ``--output-format json`` prints one array; stream-json prints JSONL.
            records = _records_from_array(stdout)
        raw: dict[str, Any] = {
            "session_id": None,
            "model": None,
            "result": None,
            "errors": [],
            "final_message": None,
            "stats": None,
            "retries": [],
            "budget_exceeded": False,
        }
        errors: list[str] = []
        for record in records:
            kind = record.get("type")
            if kind == "system" and record.get("subtype") in {"init", "session_start"}:
                raw["session_id"] = record.get("session_id") or raw["session_id"]
                raw["model"] = record.get("model") or raw["model"]
            elif kind == "system" and record.get("subtype") == "retry":
                raw["retries"].append(record)
            elif kind == "assistant":
                message = record.get("message") if isinstance(record.get("message"), dict) else {}
                assert isinstance(message, dict)
                model = message.get("model")
                if isinstance(model, str) and model:
                    raw["model"] = model
            elif kind == "result":
                raw["result"] = record
                raw["session_id"] = record.get("session_id") or raw["session_id"]
                raw["stats"] = record.get("stats")
                if isinstance(record.get("result"), str):
                    raw["final_message"] = record["result"]
                if _result_failed(record):
                    errors.append(_result_error(record))
        if raw["retries"] and raw["result"] is None and not errors:
            # A budget abort after retrying is a rate limit that outlasted the
            # budget, not an ordinary timeout: say so and flag it. A retry that
            # the CLI recovered from still writes a successful result.
            retry = raw["retries"][0]
            raw["budget_exceeded"] = True
            errors.append(_retry_message(retry))
        raw["errors"] = errors
        return ParsedOutput(raw=raw, errors=errors)

    def reported_failure(self, parsed: ParsedOutput, result: CommandResult) -> bool:
        return bool(parsed.errors)

    def stderr_errors(self, stderr: str) -> list[str]:
        """Qwen Code's budget abort and API errors go to stderr, not stdout."""
        return [line for line in stderr.splitlines()[-20:] if line.strip()]

    def detect_rate_limits(
        self, stdout: str, stderr: str, raw: dict[str, Any]
    ) -> list[RateLimitEvent]:
        """A retry record means the provider answered with a limit; name it.

        The CLI's retry line also goes to stderr, which is the only surviving
        signal when a budget abort truncates the event stream.
        """
        retries = [r for r in raw.get("retries") or [] if isinstance(r, dict)]
        candidates = [_retry_message(r) for r in retries]
        candidates += [
            line.strip() for line in stderr.splitlines() if "retrying in" in line.lower()
        ]
        # Qwen also retries model fallback and stream recovery, so a retry alone
        # is not a limit. Keep only messages that name an actual limit.
        fatal = raw.get("result") is None
        events = rate_limit_events(candidates, failed=fatal)
        return events

    def parse_usage(self, raw: dict[str, Any]) -> tuple[UsageMetrics, Metric[str]]:
        reported = raw.get("result")
        result: dict[str, Any] = reported if isinstance(reported, dict) else {}
        usage = result.get("usage") if isinstance(result.get("usage"), dict) else {}
        assert isinstance(usage, dict)
        inputs = int_or_none(usage.get("input_tokens"))
        cached = int_or_none(usage.get("cache_read_input_tokens"))
        outputs = int_or_none(usage.get("output_tokens"))
        total = int_or_none(usage.get("total_tokens"))
        failed = _result_failed(result) if result else True
        if failed and not any(
            value for value in (inputs, cached, outputs, total) if value is not None
        ):
            # A run that never reached a model reports a zeroed usage object;
            # that is "not measured", not a real zero-token run.
            inputs = cached = outputs = total = None
        tokens = TokenUsage(
            accounting_scheme=None,
            input_tokens=token_metric(inputs, "includes cached input"),
            cached_input_tokens=token_metric(cached),
            output_tokens=token_metric(outputs),
            total_tokens=token_metric(
                total
                if total is not None
                else (None if inputs is None or outputs is None else inputs + outputs)
            ),
        )
        turns = int_or_none(result.get("num_turns"))
        usage_metrics = UsageMetrics(
            tokens=tokens,
            cost=Metric[float].unavailable("qwen does not report per-run cost", unit="USD"),
            turns=(
                Metric[int].of(turns, MetricSource.AGENT_REPORTED, note="session turns")
                if turns is not None
                else Metric[int].unavailable("not reported by the agent")
            ),
        )
        model = raw.get("model")
        reported = (
            Metric[str].of(model, MetricSource.AGENT_REPORTED)
            if isinstance(model, str) and model
            else Metric[str].unavailable("qwen did not report the model that answered")
        )
        return usage_metrics, reported


def _records_from_array(stdout: str) -> list[dict[str, Any]]:
    """Read the single JSON array ``--output-format json`` prints."""
    text = stdout.strip()
    if not text.startswith("["):
        return []
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        return []
    return (
        [record for record in value if isinstance(record, dict)] if isinstance(value, list) else []
    )


def _result_failed(result: dict[str, Any]) -> bool:
    if result.get("is_error"):
        return True
    subtype = str(result.get("subtype") or "")
    return subtype.startswith(_TERMINAL_FAILURE_SUBTYPES)


def _result_error(result: dict[str, Any]) -> str:
    error = result.get("error")
    if isinstance(error, dict):
        message = error.get("message")
        if isinstance(message, str) and message:
            return message
    elif isinstance(error, str) and error:
        return error
    subtype = result.get("subtype")
    return f"qwen ended with result subtype '{subtype}'"


def _retry_message(record: dict[str, Any]) -> str:
    """A retry record's own wording, which names the provider's 429."""
    data = record.get("data") if isinstance(record.get("data"), dict) else {}
    assert isinstance(data, dict)
    reason = data.get("reason") or "retry"
    attempt = data.get("attempt")
    max_retries = data.get("maxRetries")
    delay = data.get("delayMs")
    detail = data.get("message") or data.get("error")
    parts = [f"qwen retried the request ({reason})"]
    if attempt is not None and max_retries is not None:
        parts.append(f"attempt {attempt}/{max_retries}")
    if isinstance(delay, (int, float)):
        parts.append(f"after {delay / 1000:.0f}s")
    message = ", ".join(parts)
    if isinstance(detail, str) and detail.strip():
        message = f"{message}: {detail.strip()}"
    return message
