"""Pi (``pi``) adapter.

Checked against the official docs (command line, CLI integration, JSON event
stream, models, providers) and the pinned CLI itself on 2026-12-05:

* ``pi --mode json <prompt>`` prints JSONL events: a ``session`` header, then
  ``agent_start``/``turn_start``, ``message_start``/``message_end`` per message,
  ``turn_end``, ``agent_end`` and ``agent_settled``. Assistant messages carry
  ``usage`` (``input``, ``output``, ``cacheRead``, ``cacheWrite``,
  ``reasoning``, ``totalTokens``, ``cost``) and the ``provider``/``model`` that
  answered. ``agent_settled.aborted`` marks a run that ended by abort.
* JSON mode exits 0 even when the assistant response fails or is aborted; the
  event stream is the only signal, so the adapter fails the run on a terminal
  ``error``/``aborted``/``length`` stop reason or ``agent_settled.aborted``.
* ``--no-session``, ``--no-extensions``, ``--no-mcp``, ``--no-skills``,
  ``--no-prompt-templates`` and ``--no-context-files`` keep a workspace's
  Pi packages, skills, templates and AGENTS.md out of the measured run;
  ``--no-approve`` ignores trust-gated project config. The pinned build is
  installed by npm, so ``PI_OFFLINE=1`` keeps it from refreshing catalogs.
* Auth is API-key only in a trial: ``models.json`` under ``--agent-dir``
  registers the endpoint's provider with ``apiKey: "$<api_key_env>"``, Pi's
  documented environment interpolation, so the file carries the key's variable
  name and never its value. A direct API-key run uses the provider's own
  environment variable (for example ``ANTHROPIC_API_KEY``).
* Custom endpoint: ``--agent-dir <dir>`` points Pi at a generated
  ``models.json`` (https://docs.pi.dev/latest/models#configure-a-compatible-endpoint)
  with an OpenAI-completions provider at ``baseUrl``. ``--provider`` pins the
  lookup, so the command uses the bare model ID.
* Direct runs select a model by ``provider/model``: Pi's catalog offers the
  same model under several providers, and a bare ID fails as ambiguous. The
  provider's own API-key variable (for example ``ANTHROPIC_API_KEY``) is the
  credential.
* Pi's ``usage.input`` is prompt tokens without the cache buckets, and
  ``usage.reasoning`` is already included in ``output``. The adapter adds the
  cache reads and writes back into input to keep the platform's "all input
  tokens, of which cached" meaning, and never adds reasoning to output again.
  ``cost.total`` is only reported when the provider returns one
  (``totalFromProvider``); otherwise cost is unavailable.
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
from aicsbench.environment.base import AgentImageLayer, CommandResult, CommandRunner
from aicsbench.errors import ConfigurationError
from aicsbench.models.enums import AuthMode, MetricSource
from aicsbench.models.metrics import Metric, TokenUsage, UsageMetrics

PI_PROVIDER_ID = "bench"
"""Provider ID the generated ``models.json`` registers for a custom endpoint."""

PI_MODELS_ENV = "AICSBENCH_PI_MODELS_JSON"
"""Env var carrying the generated ``models.json`` until the adapter writes it.

The value is written to ``<agent-dir>/models.json`` and then removed from the
environment before the agent starts, so the run itself never sees it.
"""

_TERMINAL_FAILURE_STOPS = frozenset({"error", "aborted", "length"})
"""Assistant ``stopReason`` values that mean the run did not finish cleanly.

Pi's JSON mode exits 0 for these; print mode is the documented mode that
exits non-zero. A ``length`` stop is a response cut off at the output limit,
which the docs also treat as a failed run.
"""


@register_agent
class PiAdapter(CliAgentAdapter):
    name = "pi"
    display_name = "Pi"
    executable = "pi"
    cli_version: ClassVar[str] = "1.12.0"

    def capabilities(self) -> AgentCapabilities:
        return AgentCapabilities(
            structured_output=True,
            reports_token_usage=True,
            reports_cost=True,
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
                # Pi requires Node >=22.19, and the layer appends the agent Node
                # to PATH, so a stack with an older Node can win at run time.
                # Install with that Node and give the entry point an absolute
                # shebang. --prefix is explicit: the Alpine fallback symlinks
                # the distro npm, whose global prefix is not /opt/agent-node.
                "PATH=/opt/agent-node/bin:$PATH "
                "npm install -g --prefix /opt/agent-node --no-audit --no-fund "
                f"@earendil-works/pi-coding-agent@{self.cli_version} && "
                "sed -i '1c#!/opt/agent-node/bin/node' "
                '"$(readlink -f /opt/agent-node/bin/pi)"'
            ],
            env={"PI_OFFLINE": "1"},
        )

    def default_auth(self, mode: AuthMode) -> AgentAuthConfig:
        if mode is AuthMode.SUBSCRIPTION:
            raise ConfigurationError(
                "pi is API-key only in a trial: set the provider's API-key variable "
                "(for example ANTHROPIC_API_KEY or OPENAI_API_KEY), or give the "
                "selection an endpoint and use its api_key_env"
            )
        return AgentAuthConfig(
            mode=mode, env=[str(self.options.get("api_key_env", "OPENAI_API_KEY"))]
        )

    def endpoint_auth(self, endpoint: EndpointConfig) -> AgentAuthConfig:
        """The generated models.json reads the key through Pi's ``$NAME`` interpolation."""
        return AgentAuthConfig(mode=AuthMode.API_KEY, env=[endpoint.api_key_env])

    def validate_options(self, options: dict[str, Any]) -> None:
        unknown = set(options) - {"api_key_env"}
        if unknown:
            raise ValueError(f"unknown pi options {sorted(unknown)}; known: ['api_key_env']")

    # -- execution ------------------------------------------------------------

    def build_command(self, task: AgentTask) -> list[str]:
        if task.endpoint is not None and not task.model:
            raise ConfigurationError(
                "pi needs an explicit model with a custom endpoint; set model to "
                "'<provider>/<model>' or a model ID registered by the endpoint"
            )
        if task.auth_mode is AuthMode.SUBSCRIPTION:
            # Raise the same error preflight would, before any command is built.
            self.default_auth(AuthMode.SUBSCRIPTION)
        cmd = [
            self.executable,
            "--mode",
            "json",
            "--print",
            "--no-session",
            "--no-extensions",
            "--no-mcp",
            "--no-skills",
            "--no-prompt-templates",
            "--no-context-files",
            "--no-approve",
            "--offline",
        ]
        if task.endpoint is not None:
            cmd += ["--agent-dir", self._agent_dir(task), "--provider", PI_PROVIDER_ID]
        if task.model:
            cmd += ["--model", self.command_model(task)]
        if task.reasoning_effort:
            cmd += ["--thinking", task.reasoning_effort]
        return [*cmd, "--", task.prompt]

    def command_model(self, task: AgentTask) -> str:
        """The model ID for ``--model``.

        ``--provider`` already pins the lookup to :data:`PI_PROVIDER_ID`, so the
        generated provider's model is named by its bare ID. A direct run keeps
        Pi's own ``provider/model`` form, which disambiguates its catalog.
        """
        if task.endpoint is None or not task.model:
            return task.model or ""
        return _strip_provider_prefix(task.model, task.endpoint.provider)

    def provider_config(self, task: AgentTask) -> dict[str, Any]:
        """The generated ``models.json`` for a custom endpoint."""
        endpoint = task.endpoint
        assert endpoint is not None
        model = _strip_provider_prefix(task.model or "", endpoint.provider)
        if not model:
            raise ConfigurationError(
                "pi needs an explicit model with a custom endpoint; set model to "
                "'<provider>/<model>' or a model ID registered by the endpoint"
            )
        return {
            "$schema": "https://pi.dev/schemas/models.schema.json",
            "providers": {
                PI_PROVIDER_ID: {
                    "name": endpoint.provider,
                    "baseUrl": endpoint.base_url,
                    "api": "openai-completions",
                    "apiKey": f"${endpoint.api_key_env}",
                    "models": [
                        {
                            "id": model,
                            "name": model,
                            **self._reasoning_declaration(task.reasoning_effort),
                        }
                    ],
                }
            },
        }

    @staticmethod
    def _reasoning_declaration(effort: str | None) -> dict[str, Any]:
        """The model's thinking declaration for the generated ``models.json``.

        Pi defaults a reasoning-capable model to the ``medium`` thinking level
        and sends ``reasoning_effort`` on every request, which a strict
        OpenAI-compatible endpoint can reject for a model that does not reason.
        The declaration is therefore added only when the trial asks for an
        effort; a run with no requested effort sends no such parameter.
        """
        if effort is None:
            return {}
        return {
            "reasoning": True,
            # OpenAI-compatible gateways take the effort name as-is; mapping
            # every level keeps --thinking from being clamped to off.
            "thinkingLevelMap": {
                "minimal": "minimal",
                "low": "low",
                "medium": "medium",
                "high": "high",
                "xhigh": "xhigh",
                "max": "max",
            },
        }

    def endpoint_env(self, task: AgentTask) -> dict[str, str]:
        """No environment variables: the endpoint config is a generated file."""
        return {}

    def run(self, task: AgentTask, runner: CommandRunner) -> AgentRunResult:
        """Write the generated provider config, then run Pi and remove it again."""
        if task.endpoint is None:
            return super().run(task, runner)
        directory = self._agent_dir(task)
        # The config arrives in an environment variable scoped to this one
        # command and is written with a shell redirection, so neither the
        # payload nor the key appears in argv or in the agent's environment.
        write = runner.run(
            [
                "sh",
                "-c",
                f'mkdir -p "$1" && printf %s "${PI_MODELS_ENV}" > "$1/models.json"',
                "sh",
                directory,
            ],
            timeout_seconds=60,
            env={PI_MODELS_ENV: json.dumps(self.provider_config(task))},
        )
        if not write.ok:
            return self._failed(task, f"could not write {directory}/models.json")
        try:
            return super().run(task, runner)
        finally:
            runner.run(["rm", "-rf", directory], timeout_seconds=60)

    @staticmethod
    def _agent_dir(task: AgentTask) -> str:
        trial = re.sub(r"[^A-Za-z0-9_.-]", "_", task.trial_id)
        return f"/tmp/aicsbench-pi-{trial}"

    def _failed(self, task: AgentTask, message: str) -> AgentRunResult:
        now = datetime.now(timezone.utc)
        return AgentRunResult(
            exit_code=None,
            started_at=now,
            finished_at=now,
            command=self.redact(self.build_command(task), task),
            error=message,
        )

    # -- output ---------------------------------------------------------------

    def parse_output(self, stdout: str) -> ParsedOutput:
        raw: dict[str, Any] = {
            "session_id": None,
            "provider": None,
            "model": None,
            "assistant_messages": [],
            "tool_calls": 0,
            "errors": [],
            "agent_end": None,
            "agent_settled": None,
            "final_message": None,
        }
        errors: list[str] = []
        for event in json_lines(stdout):
            kind = event.get("type")
            if kind == "session":
                raw["session_id"] = event.get("id")
            elif kind == "message_end":
                message = event.get("message")
                if not isinstance(message, dict):
                    continue
                role = message.get("role")
                if role == "assistant":
                    raw["assistant_messages"].append(message)
                    raw["provider"] = message.get("provider") or raw["provider"]
                    raw["model"] = message.get("model") or raw["model"]
                    for block in message.get("content") or []:
                        if not isinstance(block, dict):
                            continue
                        if block.get("type") == "toolCall":
                            raw["tool_calls"] += 1
                        elif block.get("type") == "text" and isinstance(block.get("text"), str):
                            raw["final_message"] = block["text"]
            elif kind == "agent_end":
                raw["agent_end"] = {"willRetry": event.get("willRetry")}
            elif kind == "agent_settled":
                raw["agent_settled"] = {"aborted": event.get("aborted")}
        # Pi retries an assistant turn itself. Only the settled outcome decides
        # the run: an earlier failed message_end that a retry recovered from is
        # a diagnostic, not a terminal failure.
        terminal = raw["assistant_messages"][-1] if raw["assistant_messages"] else None
        if isinstance(terminal, dict):
            stop = terminal.get("stopReason")
            if stop in _TERMINAL_FAILURE_STOPS:
                detail = terminal.get("errorMessage")
                if not isinstance(detail, str) or not detail:
                    detail = f"assistant response ended with stop reason '{stop}'"
                errors.append(detail)
        if (raw.get("agent_settled") or {}).get("aborted") and not errors:
            errors.append("pi aborted the run")
        raw["errors"] = errors
        return ParsedOutput(raw=raw, errors=errors)

    def reported_failure(self, parsed: ParsedOutput, result: CommandResult) -> bool:
        return bool(parsed.errors)

    def stderr_errors(self, stderr: str) -> list[str]:
        """Pi writes a launch failure (unknown model, no credentials) to stderr.

        Those runs produce no terminal event at all, so without this the trial
        would record a bare non-zero exit with no reason.
        """
        return [line for line in stderr.splitlines()[-20:] if line.strip()]

    def parse_usage(self, raw: dict[str, Any]) -> tuple[UsageMetrics, Metric[str]]:
        messages = [m for m in raw.get("assistant_messages") or [] if isinstance(m, dict)]
        sums: dict[str, int] = {}
        seen: set[str] = set()
        cost = 0.0
        has_cost = False
        for message in messages:
            usage = message.get("usage") if isinstance(message.get("usage"), dict) else {}
            assert isinstance(usage, dict)
            for key in ("input", "output", "cacheRead", "cacheWrite", "reasoning"):
                value = int_or_none(usage.get(key))
                if value is not None:
                    sums[key] = sums.get(key, 0) + value
                    seen.add(key)
            reported = usage.get("cost") if isinstance(usage.get("cost"), dict) else {}
            assert isinstance(reported, dict)
            total = reported.get("total")
            if reported.get("totalFromProvider") and isinstance(total, (int, float)):
                cost += float(total)
                has_cost = True

        def get(key: str) -> int | None:
            return sums[key] if key in seen else None

        fresh: int | None = get("input")
        out: int | None = get("output")
        read: int | None = get("cacheRead")
        written: int | None = get("cacheWrite") or 0
        failed = any(m.get("stopReason") in _TERMINAL_FAILURE_STOPS for m in messages)
        if failed and not any(
            value for value in (fresh, out, read, written) if value is not None and value > 0
        ):
            # A provider failure can report a zeroed usage object without having
            # run a model; that is "not measured", not a real zero-token run.
            fresh = out = read = written = None
            seen.clear()
        # Pi reports fresh prompt tokens, cache reads and cache writes
        # separately; add them back to keep "all input, of which cached".
        total_in = None if fresh is None else fresh + (written or 0) + (read or 0)
        tokens = TokenUsage(
            accounting_scheme=None,
            input_tokens=token_metric(total_in, "input + cache writes + cache reads"),
            cached_input_tokens=token_metric(read),
            output_tokens=token_metric(out),
            reasoning_tokens=token_metric(get("reasoning"), "included in output, not added again"),
            total_tokens=token_metric(None if total_in is None or out is None else total_in + out),
        )
        usage = UsageMetrics(
            tokens=tokens,
            cost=(
                Metric[float].of(cost, MetricSource.AGENT_REPORTED, unit="USD")
                if has_cost
                else Metric[float].unavailable(
                    "pi reports cost only when the provider returns one", unit="USD"
                )
            ),
            turns=(
                Metric[int].of(len(messages), MetricSource.AGENT_REPORTED, note="assistant turns")
                if messages
                else Metric[int].unavailable("not reported by the agent")
            ),
        )
        return usage, self._reported_model(raw)

    @staticmethod
    def _reported_model(raw: dict[str, Any]) -> Metric[str]:
        model = raw.get("model")
        if not isinstance(model, str) or not model:
            return Metric[str].unavailable("pi did not report the model that answered")
        provider = raw.get("provider")
        label = f"{provider}/{model}" if isinstance(provider, str) and provider else model
        return Metric[str].of(label, MetricSource.AGENT_REPORTED)


def _strip_provider_prefix(model: str, provider: str) -> str:
    """Remove ``<provider>/`` only when it labels this endpoint.

    Gateway model IDs may contain slashes of their own (``org/model``), so a
    blind first-segment split would truncate the ID the gateway expects.
    """
    prefix = f"{provider}/"
    return model[len(prefix) :] if model.startswith(prefix) else model
