"""mini-SWE-agent (``mini``) adapter.

Checked against the pinned package 2.4.6 and its shipped config on 2026-12-06:

* ``mini -t <task> --yolo --exit-immediately -o <trajectory>`` runs one task
  without a TTY. ``--yolo`` skips confirmation prompts; the trial container is
  the isolation boundary. ``--exit-immediately`` ends the run when the agent
  emits its submit command instead of asking for another task.
* The trajectory JSON has ``messages`` and ``info.model_stats``. Assistant
  messages carry the provider response under ``extra.response``, whose
  ``usage`` is the request's measured token counts; the adapter sums those per
  assistant turn. ``info.model_stats.instance_cost`` is LiteLLM's price-table
  estimate, not a gateway bill, so it is never recorded as cost.
* LiteLLM raises on an unknown model price before the tool loop runs, so the
  adapter sets ``MSWEA_COST_TRACKING=ignore_errors``. That keeps a custom model
  ID from aborting the run; it also means no cost figure exists for these runs.
* mini 3.1.0 compacts the context by default and reads the model's context
  window before the first request. LiteLLM cannot resolve a custom gateway
  model ID, so that lookup would abort the run before it reaches the gateway.
  The generated config therefore sets ``agent.context.context_class`` to
  ``full``, sending the full history as 2.4.6 did; a long trial can exceed
  the model's context limit, as it could under 2.4.6.
* ``MSWEA_CONFIGURED=true`` stops the CLI from prompting for first-run setup.
  The adapter passes an explicit config file so the host's
  ``~/.config/mini-swe-agent`` is never read.
* Custom endpoint: ``model_class`` selects the wire protocol.
  ``litellm`` (the default) uses Chat Completions, ``litellm_response`` uses
  the Responses API, and the ``anthropic/`` model prefix with ``litellm``
  uses Anthropic Messages. The base URL and key come from LiteLLM's provider
  environment (``OPENAI_API_BASE``/``OPENAI_API_KEY`` for the first two,
  ``ANTHROPIC_BASE_URL``/``ANTHROPIC_API_KEY`` for Messages); the adapter
  renames the gateway key into those variables and never writes it to the
  config or argv.
* The generated config is written to a per-trial directory and removed after
  the run. It names the model and the cost-tracking mode only; it never holds
  the key or the base URL (the environment carries those), so a trajectory
  copied into results cannot leak either.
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
    rate_limit_events,
    run_cli,
    token_metric,
)
from aicsbench.agents.registry import register_agent
from aicsbench.config.auth import AgentAuthConfig
from aicsbench.config.experiment import EndpointConfig
from aicsbench.environment.base import AgentImageLayer, CommandResult, CommandRunner
from aicsbench.errors import ConfigurationError
from aicsbench.models.enums import AuthMode, MetricSource
from aicsbench.models.metrics import Metric, TokenUsage, UsageMetrics

MINI_MODEL_CLASSES = {
    "chat": "litellm",
    "responses": "litellm_response",
    "messages": "litellm",
}
"""The ``model_class`` each explicit wire name selects.

Chat and Messages both use LiteLLM's chat path (the model prefix picks the
provider); Responses uses the dedicated LiteLLM Responses model class.
"""

MINI_CONFIG_ENV = "AICSBENCH_MINI_CONFIG"
"""Env var carrying the generated config for the one write command."""

_USAGE_KEYS = {
    "prompt": ("prompt_tokens", "input_tokens"),
    "completion": ("completion_tokens", "output_tokens"),
    "cache_read": ("cache_read_input_tokens",),
    "cache_write": ("cache_creation_input_tokens",),
    "reasoning": ("reasoning_tokens",),
}
"""The per-call usage keys mini records, with the Responses API aliases."""

_OPTIONS = {"api_key_env", "wire_api"}

MINI_DEFAULT_CONFIG = "mini.yaml"
"""mini's shipped default config (templates and tool-call formatting).

``--config`` replaces the default config file, so the generated file must
include it first: passing only the adapter's keys drops the agent templates and
the CLI refuses to start.
"""

MINI_EXTRA_CONFIG = """\
agent:
  step_limit: 0
  cost_limit: 0
  context:
    context_class: full
model:
  cost_tracking: ignore_errors
"""


@register_agent
class MiniSweAgentAdapter(CliAgentAdapter):
    name = "mini"
    display_name = "mini-SWE-agent"
    executable = "mini"
    cli_version: ClassVar[str] = "3.1.0"

    def capabilities(self) -> AgentCapabilities:
        return AgentCapabilities(
            structured_output=True,
            reports_token_usage=True,
            reports_cost=False,
            reports_turns=True,
            reports_rate_limits=True,
            supports_reasoning_effort=False,
            supports_mcp=False,
            supported_auth_modes=(AuthMode.API_KEY,),
            token_accounting_scheme=None,
        )

    def image_layer(self) -> AgentImageLayer:
        return AgentImageLayer(
            agent=self.name,
            cli_version=self.cli_version,
            # The venv step needs an interpreter and venv support on stacks
            # whose base image has neither (the PHP/Laravel stacks). Debian
            # names them python3 and python3-venv; the layer installs them with
            # whatever package manager the base has.
            requires=["python3", "python3-venv"],
            install_commands=[
                # A pinned PyPI release in its own virtualenv. Vibe's uv is not
                # reused: the layer must not depend on another adapter's image.
                # PIP_USER=0 is explicit: some stacks export PIP_USER=1, which
                # pip refuses inside a virtualenv, and layer.env is applied
                # after these commands.
                "python3 -m venv /opt/mini-swe-agent && "
                "PIP_USER=0 /opt/mini-swe-agent/bin/pip install --no-cache-dir --upgrade pip && "
                "PIP_USER=0 /opt/mini-swe-agent/bin/pip install --no-cache-dir "
                f"mini-swe-agent=={self.cli_version} && "
                "ln -sf /opt/mini-swe-agent/bin/mini /usr/local/bin/mini && "
                # mini has no --version option (it exits 2); it prints its
                # version banner on any command, so --help is the probe.
                f"mini --help | grep -F 'mini-swe-agent version {self.cli_version}'",
            ],
            env={
                # No interactive first-run setup and no update check.
                "MSWEA_CONFIGURED": "true",
                "MSWEA_COST_TRACKING": "ignore_errors",
            },
        )

    def default_auth(self, mode: AuthMode) -> AgentAuthConfig:
        if mode is AuthMode.SUBSCRIPTION:
            raise ConfigurationError(
                "mini is API-key only in a trial: it has no subscription login; give the "
                "selection an endpoint with auth_mode 'api_key', or set the provider's key "
                "variable"
            )
        return AgentAuthConfig(
            mode=mode, env=[str(self.options.get("api_key_env", "OPENAI_API_KEY"))]
        )

    def endpoint_auth(self, endpoint: EndpointConfig) -> AgentAuthConfig:
        """The key is renamed into the provider variable LiteLLM reads."""
        container = self._container_key_env()
        if container == endpoint.api_key_env:
            return AgentAuthConfig(mode=AuthMode.API_KEY, env=[endpoint.api_key_env])
        return AgentAuthConfig(mode=AuthMode.API_KEY, env_from={container: endpoint.api_key_env})

    def validate_options(self, options: dict[str, Any]) -> None:
        unknown = set(options) - _OPTIONS
        if unknown:
            raise ValueError(f"unknown mini options {sorted(unknown)}; known: {sorted(_OPTIONS)}")
        wire = options.get("wire_api")
        if wire is not None and wire not in MINI_MODEL_CLASSES:
            raise ValueError(
                f"mini wire_api must be one of {sorted(MINI_MODEL_CLASSES)}, got {wire!r}"
            )

    # -- execution ------------------------------------------------------------

    def wire_api(self, task: AgentTask) -> str:
        """The protocol the trial uses.

        With an endpoint the protocol is explicit: guessing between Chat,
        Responses and Messages would measure a different wire than the one the
        operator selected. Without an endpoint the direct run keeps LiteLLM's
        chat default.
        """
        if task.endpoint is None:
            return "chat"
        wire = self.options.get("wire_api")
        if wire is None:
            raise ConfigurationError(
                "mini needs an explicit protocol with a custom endpoint: set the agent "
                "option wire_api to 'chat', 'responses' or 'messages'"
            )
        return str(wire)

    def _container_key_env(self) -> str:
        """The environment variable LiteLLM reads the key from for this wire."""
        return "ANTHROPIC_API_KEY" if self._selected_wire() == "messages" else "OPENAI_API_KEY"

    def _selected_wire(self) -> str:
        return str(self.options.get("wire_api") or "chat")

    def config_args(self, task: AgentTask) -> list[str]:
        """The ``--config`` values: mini's default, then the adapter's overrides.

        ``--config`` is repeatable and the files are merged in order. Naming
        ``mini.yaml`` first keeps the shipped templates; the generated file
        adds only the adapter's keys, and the model class when a protocol was
        selected explicitly.
        """
        args = ["--config", MINI_DEFAULT_CONFIG, "--config", self._config_path(task)]
        return args

    def config(self, task: AgentTask) -> str:
        """The generated config: cost tracking and the protocol, never secrets.

        ``model_class`` is read from the ``model`` section: at the top level
        the CLI ignores it and silently keeps the chat default.
        """
        lines = [MINI_EXTRA_CONFIG.rstrip()]
        if task.endpoint is not None:
            lines.append(f"  model_class: {json.dumps(MINI_MODEL_CLASSES[self.wire_api(task)])}")
        if task.opencode_go_headers:
            lines.extend(
                ("  model_kwargs:", f"    extra_headers: {json.dumps(task.opencode_go_headers)}")
            )
        return "\n".join(lines) + "\n"

    def endpoint_env(self, task: AgentTask) -> dict[str, str]:
        """Point LiteLLM's provider at the gateway.

        The key itself arrives by :meth:`endpoint_auth`; only the base URL and
        the provider selection are non-secret.
        """
        if task.endpoint is None:
            return {}
        endpoint = task.endpoint
        wire = self.wire_api(task)
        if wire == "messages":
            return {"ANTHROPIC_BASE_URL": _anthropic_root(endpoint)}
        if wire == "responses":
            return {"OPENAI_BASE_URL": endpoint.base_url}
        return {"OPENAI_API_BASE": endpoint.base_url}

    def command_model(self, task: AgentTask) -> str:
        """LiteLLM's ``provider/model`` form for the trial's protocol.

        LiteLLM refuses a bare model ID ("LLM Provider NOT provided") and
        retries it until the trial times out, so the adapter names the provider
        itself: ``anthropic/`` for the Messages wire, ``openai/`` for Chat and
        Responses. A model already prefixed with the endpoint's reporting slug
        (``<provider>/<model>``) keeps only its model part, so the slug never
        reaches the gateway as a provider LiteLLM does not know.
        """
        if task.endpoint is None or not task.model:
            return task.model or ""
        wire = self.wire_api(task)
        provider = "anthropic" if wire == "messages" else "openai"
        model = _strip_provider_prefix(task.model, task.endpoint.provider)
        return f"{provider}/{model}"

    def build_command(self, task: AgentTask) -> list[str]:
        if task.endpoint is not None:
            if not task.model:
                raise ConfigurationError(
                    "mini needs an explicit model with a custom endpoint; set model in the "
                    "agent selection"
                )
            self.wire_api(task)
            self.endpoint_env(task)
        if task.auth_mode is AuthMode.SUBSCRIPTION:
            self.default_auth(AuthMode.SUBSCRIPTION)
        cmd = [
            self.executable,
            "-t",
            task.prompt,
            "--yolo",
            "--exit-immediately",
            "-o",
            self._trajectory(task),
            *self.config_args(task),
        ]
        if task.model:
            cmd += ["-m", self.command_model(task)]
        return cmd

    def run(self, task: AgentTask, runner: CommandRunner) -> AgentRunResult:
        """Write the per-trial config, run mini, then read its trajectory."""
        directory = self._directory(task)
        write = runner.run(
            [
                "sh",
                "-c",
                f'mkdir -p "$1" && printf %s "${{{MINI_CONFIG_ENV}}}" > "$1/config.yaml"',
                "sh",
                directory,
            ],
            timeout_seconds=60,
            env={MINI_CONFIG_ENV: self.config(task)},
        )
        if not write.ok:
            return self._failed(task, f"could not prepare {directory}")
        try:
            result = run_cli(self, task, runner)
        finally:
            trajectory = self._read_trajectory(task, runner)
            runner.run(["rm", "-rf", directory], timeout_seconds=60)
        self._apply_trajectory(result, trajectory)
        return result

    def _read_trajectory(self, task: AgentTask, runner: CommandRunner) -> dict[str, Any] | None:
        read = runner.run(["cat", self._trajectory(task)], timeout_seconds=60)
        if not read.ok or not read.stdout.strip():
            return None
        try:
            value = json.loads(read.stdout)
        except json.JSONDecodeError:
            return None
        return value if isinstance(value, dict) else None

    def _apply_trajectory(self, result: AgentRunResult, trajectory: dict[str, Any] | None) -> None:
        if trajectory is None:
            result.raw["trajectory_missing"] = True
            result.reported_failure = result.exit_code != 0
            return
        result.raw["trajectory"] = trajectory
        messages = (
            trajectory.get("messages") if isinstance(trajectory.get("messages"), list) else []
        )
        terminal = messages[-1] if messages else {}
        extra = terminal.get("extra") if isinstance(terminal, dict) else {}
        exit_status = extra.get("exit_status") if isinstance(extra, dict) else None
        result.raw["exit_status"] = exit_status
        if isinstance(exit_status, str) and exit_status and exit_status != "Submitted":
            # LimitsExceeded, TimeExceeded and RepeatedFormatError are all
            # terminal states the CLI writes instead of a successful submit.
            result.reported_failure = True
            result.error = f"mini ended with exit status '{exit_status}'"
        usage, model = self.parse_usage({"trajectory": trajectory})
        result.usage = usage
        result.reported_model = model
        if result.reported_failure:
            result.rate_limit_events = (
                rate_limit_events([result.error or ""], failed=True) or result.rate_limit_events
            )

    def parse_output(self, stdout: str) -> ParsedOutput:
        """Not used: mini's result is its trajectory file, not stdout."""
        return ParsedOutput(raw={"stdout_lines": len(stdout.splitlines())})

    def reported_failure(self, parsed: ParsedOutput, result: CommandResult) -> bool:
        return bool(parsed.errors)

    def parse_usage(self, raw: dict[str, Any]) -> tuple[UsageMetrics, Metric[str]]:
        """Sum the per-call provider usage recorded in the trajectory.

        Each assistant message stores the provider response; ``usage`` is what
        the provider measured for that call. The sum is therefore a measured
        total for the run, not an estimate from the LiteLLM price table.
        """
        trajectory = raw.get("trajectory") if isinstance(raw.get("trajectory"), dict) else {}
        assert isinstance(trajectory, dict)
        raw_messages = trajectory.get("messages")
        messages: list[Any] = raw_messages if isinstance(raw_messages, list) else []
        sums: dict[str, int] = {}
        seen: set[str] = set()
        model: str | None = None
        for message in messages:
            if not isinstance(message, dict):
                continue
            extra = message.get("extra") if isinstance(message.get("extra"), dict) else {}
            assert isinstance(extra, dict)
            # The chat model stores the provider response under
            # extra.response; the Responses model returns the response object
            # itself as the message (``object: "response"``). Accept both.
            response = extra.get("response") if isinstance(extra.get("response"), dict) else None
            if response is None and message.get("object") == "response":
                response = message
            response = response or {}
            assert isinstance(response, dict)
            if isinstance(response.get("model"), str) and response["model"]:
                model = response["model"]
            usage = response.get("usage") if isinstance(response.get("usage"), dict) else {}
            assert isinstance(usage, dict)
            # Chat completions reports prompt/completion tokens; the
            # Responses API reports input/output tokens. Both are the same
            # measured per-call counts, so map them onto one set of keys.
            for key, aliases in _USAGE_KEYS.items():
                value = None
                for name in aliases:
                    value = int_or_none(usage.get(name))
                    if value is not None:
                        break
                if value is not None:
                    sums[key] = sums.get(key, 0) + value
                    seen.add(key)

        def get(key: str) -> int | None:
            return sums[key] if key in seen else None

        prompt = get("prompt")
        completion = get("completion")
        # LiteLLM normalises prompt_tokens to all input tokens already: for
        # Anthropic it adds cache_creation and cache_read to input_tokens
        # itself (litellm/llms/anthropic/chat/transformation.py). Adding the
        # cache buckets again would double-count them, so the cache fields stay
        # subset metrics and prompt_tokens is used as reported.
        total_in = prompt
        tokens = TokenUsage(
            accounting_scheme=None,
            input_tokens=token_metric(total_in, "all input, including cache reads and writes"),
            cached_input_tokens=token_metric(get("cache_read")),
            output_tokens=token_metric(completion),
            reasoning_tokens=token_metric(
                get("reasoning"), "included in output where the provider counts it"
            ),
            total_tokens=token_metric(
                None if total_in is None or completion is None else total_in + completion
            ),
        )
        usage = UsageMetrics(
            tokens=tokens,
            cost=Metric[float].unavailable(
                "mini records LiteLLM's price-table estimate, not a gateway bill", unit="USD"
            ),
            turns=(
                Metric[int].of(
                    sum(
                        1
                        for message in messages
                        if isinstance(message, dict)
                        and (
                            isinstance((message.get("extra") or {}).get("response"), dict)
                            or message.get("object") == "response"
                        )
                    ),
                    MetricSource.AGENT_REPORTED,
                    note="model calls with a recorded response",
                )
                if messages
                else Metric[int].unavailable("not reported by the agent")
            ),
        )
        reported = (
            Metric[str].of(model, MetricSource.AGENT_REPORTED)
            if model
            else Metric[str].unavailable("mini did not report the model that answered")
        )
        return usage, reported

    # -- helpers --------------------------------------------------------------

    @staticmethod
    def _directory(task: AgentTask) -> str:
        trial = re.sub(r"[^A-Za-z0-9_.-]", "_", task.trial_id)
        return f"/tmp/aicsbench-mini-{trial}"

    def _config_path(self, task: AgentTask) -> str:
        return f"{self._directory(task)}/config.yaml"

    def _trajectory(self, task: AgentTask) -> str:
        return f"{self._directory(task)}/trajectory.json"

    def _failed(self, task: AgentTask, message: str) -> AgentRunResult:
        now = datetime.now(timezone.utc)
        return AgentRunResult(
            exit_code=None,
            started_at=now,
            finished_at=now,
            command=self.redact(self.build_command(task), task),
            error=message,
        )


def _strip_provider_prefix(model: str, provider: str) -> str:
    """Remove ``<provider>/`` only when it labels this endpoint."""
    prefix = f"{provider}/"
    return model[len(prefix) :] if model.startswith(prefix) else model


def _anthropic_root(endpoint: EndpointConfig) -> str:
    """LiteLLM appends ``/v1/messages`` to the Anthropic base URL itself."""
    base = endpoint.base_url.rstrip("/")
    if base.endswith("/v1"):
        raise ConfigurationError(
            "mini's messages wire_api appends '/v1/messages' to the Anthropic base URL, so "
            f"the endpoint base_url must be the API root, not '{endpoint.base_url}'"
        )
    return base
