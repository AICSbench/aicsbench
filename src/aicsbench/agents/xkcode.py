"""xKiro xKCode CLI (``xkcode``) adapter.

xKiro is the gateway; xKCode is the coding agent this adapter benchmarks. The
CLI speaks xKiro's own API by default (an interactive browser sign-in); this
adapter runs it against a custom OpenAI-compatible endpoint instead, so a trial
needs an ``endpoint`` and never an xKiro account.

Checked against the official docs (overview, install, FAQ) and the pinned CLI
itself on 2026-12-12:

* ``xkcode -p "<task>" --json`` runs one prompt headlessly (``--mode yolo`` is
  the default for ``-p``) and prints a single object: ``sessionId``,
  ``traceId``, ``turnId``, ``response`` (the agent's final message), ``usage``,
  ``eventCount`` and a ``projection`` block. The model that served the run is
  not in the output; the run used the model from the generated provider
  config, so it is reported as unavailable rather than guessed.
* ``usage`` counts the whole run: ``modelRequestCount`` (model calls),
  ``inputTokens`` (**already includes** cached input), ``cacheReadTokens``,
  ``cacheWriteTokens``, ``outputTokens``, ``reasoningTokens``,
  ``totalTokens`` (input + output) and the web-request counters. Against a
  gateway that charged 780 input of which 260 cached per request, two requests
  were reported as 1560 input with 520 cache reads: the cache buckets stay the
  "of which cached" figure and are never added on top of input.
* A custom provider is created non-interactively with ``xkcode auth login
  --provider custom --name <n> --base-url <url> --api-key-stdin``: the key is
  piped in from the environment, never argv, and the CLI validates it against
  ``GET <base_url>/models`` before storing it encrypted in
  ``<data>/.xkcode/v2/credentials.json``. The gateway must therefore serve the
  models list; a login that cannot reach it exits 1 with an empty stdout and
  the network error on stderr.
* There is no ``--model`` flag and no model environment variable. The CLI
  picks the **first** model of the ``/models`` list unless
  ``<data>/.xkcode/v2/provider_config.json`` selects one. That file must have
  its full canonical shape, empty rule arrays included: a file that omits
  ``providerConfigRules`` or ``modelConfigRules`` is silently discarded, and
  with it the model selection. The adapter writes the canonical shape with a
  ``defaultModelSelection`` naming ``custom:<name>`` and the endpoint's model
  ID; a mock run confirmed the selected model answers, not the list's first.
* ``XKCODE_DATA_BASE_DIR`` moves all xkcode state (``<dir>/.xkcode/...``);
  the adapter points it at a per-trial directory and removes the directory
  after the run - including when a setup step fails - so the encrypted key,
  the session database and the generated config never survive a trial.
  ``XKCODE_HOME`` does not move the data. The name is therefore reserved: an
  endpoint that names its key variable ``XKCODE_DATA_BASE_DIR`` is rejected,
  because the directory value would mask the credential inside the container
  (the login would pipe the path instead of the key).
* The request wire is OpenAI-compatible Chat Completions only (``POST
  <base_url>/chat/completions``, ``stream: true``,
  ``stream_options.include_usage``, ``tool_choice: "auto"``); a custom
  provider has no Anthropic or Responses option at this pin, so the endpoint's
  ``wire_api`` must be ``chat``.
* ``--disallowed-tools "Agent WebFetch Skill mcp__node_repl__js"`` removes the
  subagent and web tools and the one builtin MCP tool that otherwise reaches
  the model. The builtin MCP servers still start, but no other MCP tool is
  offered on the request the gateway sees.
* A rejected key (401) exits 1 with an empty stdout and the provider error on
  stderr. A rate-limited request (429) is retried with backoff without giving
  up (still retrying after 150 s in the observed build), so a limit can look
  like a timeout; the CLI's stderr names the status and the response body, and
  the adapter reports a limit from there.
* ``reasoning_effort`` is not supported: the generated selection has no
  reasoning field on the wire (the CLI normalises a custom model's level back
  to ``default``), so a requested level is ignored rather than sent.
* ``XKCODE_DISABLE_TELEMETRY`` and ``XKCODE_DISABLE_ERROR_REPORTING``
  (documented as ``=1``) keep a trial from reporting anything about itself.
* The platform binary (``@xkiro/cli-linux-*``) links ``libatomic.so.1`` on
  glibc: without the Debian ``libatomic1`` package the CLI exits before the
  first model request, so the image layer declares it in ``requires``. A
  Linux x86-64 Docker smoke run caught the missing package; the host
  development environment already had it, which is why the mock-gateway runs
  never surfaced it.
"""

from __future__ import annotations

import json
import re
import shlex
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
from aicsbench.environment.base import AgentImageLayer, CommandResult, CommandRunner
from aicsbench.errors import ConfigurationError
from aicsbench.models.enums import AuthMode, MetricSource
from aicsbench.models.metrics import Metric, TokenUsage, UsageMetrics

XKCODE_PROVIDER_NAME = "bench"
"""``auth login --name``: the provider slug is derived from it (``custom:bench``)."""

XKCODE_CONFIG_ENV = "AICSBENCH_XKCODE_PROVIDER_CONFIG"
"""Env var carrying the generated provider config until the adapter writes it.

The value is written to ``<data>/.xkcode/v2/provider_config.json`` and then
removed from the environment before the agent starts. It holds no secret: the
key travels in the endpoint's own variable, by name.
"""

XKCODE_DATA_DIR_ENV = "XKCODE_DATA_BASE_DIR"
"""The env var that moves all xkcode state; the adapter owns it, per trial.

Reserved: an endpoint must not name its key variable the same, or the
per-trial data-directory value would mask the credential inside the container.
"""

XKCODE_DISABLED_TOOLS = "Agent WebFetch Skill mcp__node_repl__js"
"""Subagents, web egress and the one builtin MCP tool that reaches the model."""


@register_agent
class XKcodeAdapter(CliAgentAdapter):
    name = "xkcode"
    display_name = "xKCode"
    executable = "xkcode"
    cli_version: ClassVar[str] = "2.5.2"

    def capabilities(self) -> AgentCapabilities:
        return AgentCapabilities(
            structured_output=True,
            reports_token_usage=True,
            reports_cost=False,
            reports_turns=True,
            reports_rate_limits=True,
            supports_reasoning_effort=False,
            supports_mcp=False,
            # A trial container cannot complete the interactive xKiro browser
            # sign-in; an endpoint run needs no xKiro account at all.
            supported_auth_modes=(AuthMode.API_KEY,),
            token_accounting_scheme=None,
        )

    def image_layer(self) -> AgentImageLayer:
        return AgentImageLayer(
            agent=self.name,
            cli_version=self.cli_version,
            # libatomic1: the CLI's platform binary links libatomic.so.1 on
            # glibc and exits before the first model request when it is
            # missing (caught by a Linux x86-64 Docker smoke run).
            requires=["node", "libatomic1"],
            install_commands=[
                # The platform's pinned Node.js satisfies the CLI's >=18 and
                # npm resolves the platform binary (@xkiro/cli-linux-*) as an
                # optional dependency, so one command covers x64 and ARM64.
                f"npm install -g --no-audit --no-fund @xkiro/code@{self.cli_version}"
            ],
            env={
                "XKCODE_DISABLE_TELEMETRY": "1",
                "XKCODE_DISABLE_ERROR_REPORTING": "1",
            },
        )

    def default_auth(self, mode: AuthMode) -> AgentAuthConfig:
        if mode is AuthMode.SUBSCRIPTION:
            raise ConfigurationError(
                "xkcode is API-key only in a trial: the xKiro sign-in is an interactive "
                "browser approval a fresh container cannot complete. Give the selection "
                "an endpoint whose api_key_env holds the gateway key"
            )
        return AgentAuthConfig(mode=mode, env=["XKCODE_API_KEY"])

    def endpoint_auth(self, endpoint: EndpointConfig) -> AgentAuthConfig:
        """The generated login reads the key from the endpoint's own variable."""
        return AgentAuthConfig(mode=AuthMode.API_KEY, env=[endpoint.api_key_env])

    def validate_options(self, options: dict[str, Any]) -> None:
        if options:
            raise ValueError(f"xkcode takes no options, got {sorted(options)}")

    # -- execution ------------------------------------------------------------

    def build_command(self, task: AgentTask) -> list[str]:
        # Raise the same errors preflight would, before any command is built.
        self.command_model(task)
        cmd = [
            self.executable,
            "--json",
            # ``-p`` defaults to yolo; the trial container is the approval
            # boundary, so the mode is stated rather than relied on.
            "--mode",
            "yolo",
            "--disallowed-tools",
            XKCODE_DISABLED_TOOLS,
            "--cwd",
            task.workdir,
        ]
        return [*cmd, "-p", task.prompt]

    def endpoint_env(self, task: AgentTask) -> dict[str, str]:
        """The per-trial data directory keeps the run off the user's state."""
        return {XKCODE_DATA_DIR_ENV: self._data_base(task)}

    def command_model(self, task: AgentTask) -> str:
        """The model ID sent to the gateway, without a ``<provider>/`` label."""
        endpoint = task.endpoint
        if endpoint is None:
            raise ConfigurationError(
                "xkcode needs a custom model endpoint: the xKiro sign-in is an interactive "
                "browser flow a trial container cannot complete, and without an endpoint "
                "there is no gateway to configure"
            )
        if endpoint.api_key_env == XKCODE_DATA_DIR_ENV:
            raise ConfigurationError(
                f"xkcode reserves {XKCODE_DATA_DIR_ENV} for its per-trial data directory: "
                "name the endpoint's key variable something else, or the login would "
                "pipe the directory path instead of the key"
            )
        if not task.model:
            raise ConfigurationError(
                "xkcode needs an explicit model with a custom endpoint; the CLI otherwise "
                "picks the first model of the gateway's /models list"
            )
        return _strip_provider_prefix(task.model, endpoint.provider)

    def provider_config(self, task: AgentTask) -> dict[str, Any]:
        """The generated ``provider_config.json`` document for one endpoint.

        The empty rule arrays are load-bearing, not decoration: the CLI
        discards a file that omits them, silently, and then runs the list's
        first model instead of the selected one.
        """
        return {
            "schemaVersion": 1,
            "config": {
                "providerConfigRules": {"providerRules": []},
                "modelConfigRules": {
                    "providerModelRules": [],
                    "manualProviderModelRules": [],
                },
                "defaultModelSelection": {
                    "providerId": f"custom:{XKCODE_PROVIDER_NAME}",
                    "modelId": self.command_model(task),
                },
            },
        }

    def run(self, task: AgentTask, runner: CommandRunner) -> AgentRunResult:
        """Log the provider in, write the model selection, run, then clean up."""
        # Raise preflight-style errors before touching the container.
        self.command_model(task)
        endpoint = task.endpoint
        assert endpoint is not None
        base = self._data_base(task)
        env = {XKCODE_DATA_DIR_ENV: base}
        # The cleanup covers the setup steps too: a login or config write that
        # fails must not leave the encrypted key store behind, in a container
        # that ``cleanup=False`` would retain.
        try:
            # The key is piped from the endpoint's own variable, which reaches the
            # container by name; the value never appears in argv, in this command's
            # environment, or in the stored command line.
            login = runner.run(
                [
                    "sh",
                    "-c",
                    f'printf %s "${endpoint.api_key_env}" | {self.executable} auth login '
                    f"--provider custom --name {XKCODE_PROVIDER_NAME} "
                    f"--base-url {shlex.quote(endpoint.base_url)} --api-key-stdin",
                ],
                timeout_seconds=60,
                env=env,
            )
            if not login.ok:
                detail = _last_line(login.stderr) or _last_line(login.stdout)
                reason = f": {detail}" if detail else ""
                return self._failed(
                    task,
                    "xkcode auth login failed; the gateway must serve GET "
                    f"{endpoint.base_url.rstrip('/')}/models{reason}",
                    timed_out=login.timed_out,
                )
            write = runner.run(
                [
                    "sh",
                    "-c",
                    f'mkdir -p "$1" && printf %s "${{{XKCODE_CONFIG_ENV}}}" '
                    f'> "$1/provider_config.json"',
                    "sh",
                    f"{base}/.xkcode/v2",
                ],
                timeout_seconds=60,
                env={**env, XKCODE_CONFIG_ENV: json.dumps(self.provider_config(task))},
            )
            if not write.ok:
                return self._failed(
                    task,
                    f"could not write {base}/.xkcode/v2/provider_config.json",
                    timed_out=write.timed_out,
                )
            return super().run(task, runner)
        finally:
            # The encrypted key and the session database do not survive a trial.
            runner.run(["rm", "-rf", base], timeout_seconds=60)

    @staticmethod
    def _data_base(task: AgentTask) -> str:
        trial = re.sub(r"[^A-Za-z0-9_.-]", "_", task.trial_id)
        return f"/tmp/aicsbench-xkcode-{trial}"

    def _failed(self, task: AgentTask, message: str, *, timed_out: bool = False) -> AgentRunResult:
        now = datetime.now(timezone.utc)
        return AgentRunResult(
            exit_code=None,
            # The orchestrator records a setup timeout as a timeout, not an
            # agent error, so the flag survives the failure return.
            timed_out=timed_out,
            started_at=now,
            finished_at=now,
            # Record the argv shape that would have run, without the prompt.
            command=[self.executable, "-p", "<prompt>"],
            error=message,
        )

    # -- output ---------------------------------------------------------------

    def parse_output(self, stdout: str) -> ParsedOutput:
        raw: dict[str, Any] = {
            "session_id": None,
            "trace_id": None,
            "turn_id": None,
            "response": None,
            "usage": None,
            "projection": None,
            "errors": [],
        }
        document = _whole_json_object(stdout)
        if document is not None:
            raw["session_id"] = document.get("sessionId")
            raw["trace_id"] = document.get("traceId")
            raw["turn_id"] = document.get("turnId")
            response = document.get("response")
            raw["response"] = response if isinstance(response, str) else None
            usage = document.get("usage")
            raw["usage"] = usage if isinstance(usage, dict) else None
            projection = document.get("projection")
            raw["projection"] = projection if isinstance(projection, dict) else None
        if raw["response"] is None:
            # A failed run writes nothing to stdout: the CLI's stderr is the
            # only signal, and there is no response to report.
            raw["errors"] = ["xkcode did not report a response"]
        return ParsedOutput(raw=raw, errors=raw["errors"])

    def reported_failure(self, parsed: ParsedOutput, result: CommandResult) -> bool:
        return bool(parsed.errors)

    def parse_usage(self, raw: dict[str, Any]) -> tuple[UsageMetrics, Metric[str]]:
        usage = raw.get("usage") if isinstance(raw.get("usage"), dict) else {}
        assert isinstance(usage, dict)
        inputs = int_or_none(usage.get("inputTokens"))
        read = int_or_none(usage.get("cacheReadTokens"))
        written = int_or_none(usage.get("cacheWriteTokens"))
        outputs = int_or_none(usage.get("outputTokens"))
        reasoning = int_or_none(usage.get("reasoningTokens"))
        total = int_or_none(usage.get("totalTokens"))
        cached = None if read is None and written is None else (read or 0) + (written or 0)
        tokens = TokenUsage(
            accounting_scheme=None,
            input_tokens=token_metric(inputs, "already includes cached input"),
            cached_input_tokens=token_metric(cached),
            output_tokens=token_metric(outputs),
            reasoning_tokens=token_metric(reasoning, "reported separately by the CLI"),
            total_tokens=token_metric(total),
        )
        calls = int_or_none(usage.get("modelRequestCount"))
        return (
            UsageMetrics(
                tokens=tokens,
                cost=Metric[float].unavailable("xkcode does not report a cost", unit="USD"),
                turns=(
                    Metric[int].of(calls, MetricSource.AGENT_REPORTED, note="model calls")
                    if calls is not None
                    else Metric[int].unavailable("not reported by the agent")
                ),
            ),
            Metric[str].unavailable(
                "xkcode does not report the model in its headless output; the run used "
                "the model from the generated provider config"
            ),
        )


def _whole_json_object(stdout: str) -> dict[str, Any] | None:
    text = stdout.strip()
    if not text.startswith("{"):
        return None
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def _last_line(text: str) -> str | None:
    for line in reversed(text.splitlines()):
        line = line.strip()
        if line:
            return line[:300]
    return None


def _strip_provider_prefix(model: str, provider: str) -> str:
    """Remove ``<provider>/`` only when it labels this endpoint.

    Gateway model IDs may contain slashes of their own (``org/model``), so a
    blind first-segment split would truncate the ID the gateway expects.
    """
    prefix = f"{provider}/"
    return model[len(prefix) :] if model.startswith(prefix) else model
