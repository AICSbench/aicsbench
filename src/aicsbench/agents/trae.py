"""ByteDance Trae Agent (``trae-cli``) adapter.

Checked against the upstream repository (README, configuration, trajectory
recording) and the pinned source at 2026-12-06:

* ``trae-cli run "<task>" --config-file <file> --trajectory-file <file>
  --working-dir <dir> -ct simple`` runs one task and writes a trajectory JSON:
  ``task``, ``provider``, ``model``, ``max_steps``, ``llm_interactions`` (one
  entry per model call with ``response.usage``), ``agent_steps``, ``success``,
  ``final_result`` and ``execution_time``. The trajectory is the only
  machine-readable output; stdout is a Rich console.
* The trajectory is written incrementally and finalized on both success and
  failure, so the adapter reads it after the run. ``success`` is Trae's own
  verdict (it looks for completion words in the model's answer), so it is
  recorded as the reported outcome and does not replace the CLI's exit code.
* The YAML config selects a provider and model. ``provider: openai`` uses the
  **Responses API** (``client.responses.create``), ``provider: anthropic``
  uses the Anthropic Messages SDK, and ``provider: openrouter`` is the
  OpenAI-compatible **Chat Completions** path
  (https://github.com/bytedance/trae-agent#using-base-url). Each provider
  reads ``<PROVIDER>_API_KEY`` and ``<PROVIDER>_BASE_URL`` from the
  environment at run time, so the generated config names no key at all and
  the key never reaches argv or a file.
* The YAML does **not** interpolate ``${VAR}`` (a placeholder written that way
  was sent verbatim as a bearer token), and an empty ``api_key`` shadows the
  environment variable and fails at SDK construction. The generated file
  therefore holds a non-secret ``from-environment`` placeholder: Trae resolves
  the provider's environment variable first and it wins, which was verified by
  watching the gateway receive the variable's value rather than the
  placeholder.
* ``base_url`` is the SDK base URL: the Responses and Chat paths append
  ``/responses`` and ``/chat/completions`` to it, while the Anthropic SDK
  appends ``/v1/messages``. An endpoint's full request path is therefore
  stripped back to its base for Trae, which never doubles the version segment.
* ``--trajectory-file`` is always set, because the default would write into
  ``trajectories/`` inside the workspace under test.
* Subscription/auth: Trae Agent has no login flow; it is API-key only, and
  this adapter supports the three providers above.
* A 429 is retried (``max_retries`` in the config, 0 here) and the final
  failure is recorded in the trajectory with ``success: false`` while the CLI
  still exits 0; the adapter fails the run from the trajectory.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any, ClassVar

import yaml

from aicsbench.agents.base import AgentCapabilities, AgentRunResult, AgentTask
from aicsbench.agents.cli import (
    CliAgentAdapter,
    ParsedOutput,
    int_or_none,
    rate_limit_events,
    token_metric,
)
from aicsbench.agents.registry import register_agent
from aicsbench.config.auth import AgentAuthConfig
from aicsbench.config.experiment import EndpointConfig
from aicsbench.environment.base import AgentImageLayer, CommandRunner
from aicsbench.errors import ConfigurationError
from aicsbench.models.enums import AuthMode, MetricSource
from aicsbench.models.metrics import Metric, TokenUsage, UsageMetrics
from aicsbench.models.results import RateLimitEvent

TRAE_CONFIG_ENV = "AICSBENCH_TRAE_CONFIG_YAML"
"""Env var carrying the generated YAML config until the adapter writes it."""

TRAE_PROVIDERS = ("openai", "anthropic", "openrouter")
"""Provider names Trae's YAML accepts and this adapter maps a gateway onto."""

TRAE_WIRE_APIS: dict[str, str] = {
    "chat": "openrouter",
    "responses": "openai",
    "anthropic": "anthropic",
}
"""``EndpointConfig.wire_api`` -> Trae provider.

Trae has no Chat Completions client of its own for a bare OpenAI-compatible
base URL: its ``openai`` provider is the Responses API, and ``openrouter`` is
the OpenAI-compatible Chat Completions client. A ``chat`` endpoint therefore
uses ``openrouter`` with the gateway's own base URL and key.
"""

TRAE_SDK_PATHS = {
    "openai": "/responses",
    "openrouter": "/chat/completions",
    "anthropic": "/v1/messages",
}
"""Request path each provider's SDK appends to ``base_url``."""

_OPTIONS = {"max_steps"}

_BASE_URL_ENV = {
    "openai": "OPENAI_BASE_URL",
    "anthropic": "ANTHROPIC_BASE_URL",
    "openrouter": "OPENROUTER_BASE_URL",
}


@register_agent
class TraeAgentAdapter(CliAgentAdapter):
    name = "trae"
    display_name = "Trae Agent"
    executable = "trae-cli"
    # Upstream publishes no tags, so the pinned revision is the commit SHA.
    cli_version: ClassVar[str] = "e839e559ac61bdd0e057c375dd1dee391fee797d"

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
            requires=["git"],
            install_commands=[
                "curl -fsSL --retry 3 -o /tmp/uv-install.sh "
                "https://astral.sh/uv/0.13.13/install.sh && "
                "echo '6a1d7a83617dc91eaf8a991bc49a9995582d729805fb49eccc4706e9066c0f4d"
                "  /tmp/uv-install.sh' | sha256sum -c - && "
                "UV_INSTALL_DIR=/opt/uv UV_NO_MODIFY_PATH=1 sh /tmp/uv-install.sh && "
                "rm -f /tmp/uv-install.sh",
                # Upstream ships as a Python package with a console script. The
                # pinned commit's tree-sitter-languages has no wheel for 3.13
                # and its mcp/tree-sitter pins need pydantic 2.11, so the
                # virtualenv is built on Python 3.12 with uv (which downloads
                # that interpreter) and the commit is installed, never main.
                "UV_PYTHON_INSTALL_DIR=/opt/uv/python /opt/uv/uv venv --python 3.12 /opt/trae",
                "/opt/uv/uv pip install --python /opt/trae/bin/python --quiet "
                "'pydantic==2.11.7' 'docker>=7.1.0' 'pexpect>=4.9.0' "
                "'trae-agent @ git+https://github.com/bytedance/trae-agent.git"
                f"@{self.cli_version}'",
                # The pinned client does not expose the SDK's default_headers in YAML.
                "f=/opt/trae/lib/python3.12/site-packages/trae_agent/utils/"
                "llm_clients/anthropic_client.py; "
                "grep -q 'api_key=self.api_key, base_url=self.base_url$' \"$f\" && "
                "sed -i '/^import json$/a import os' \"$f\" && "
                "sed -i 's/api_key=self.api_key, base_url=self.base_url$/&,\\\n"
                '            default_headers={"x-opencode-session": session} if '
                '(session := os.getenv("AICSBENCH_OPENCODE_SESSION")) else None/\' "$f"',
                "ln -sf /opt/trae/bin/trae-cli /usr/local/bin/trae-cli",
                "trae-cli --version || true",
            ],
        )

    def default_auth(self, mode: AuthMode) -> AgentAuthConfig:
        if mode is AuthMode.SUBSCRIPTION:
            raise ConfigurationError(
                "trae is API-key only in a trial: Trae Agent has no login flow, it reads "
                "the provider's API-key variable"
            )
        return AgentAuthConfig(mode=mode, env=["OPENAI_API_KEY"])

    def endpoint_auth(self, endpoint: EndpointConfig) -> AgentAuthConfig:
        """The provider variable the generated config leaves out of the file."""
        provider = self.provider(endpoint)
        return AgentAuthConfig(
            mode=AuthMode.API_KEY, env_from={_API_KEY_ENV[provider]: endpoint.api_key_env}
        )

    def validate_options(self, options: dict[str, Any]) -> None:
        unknown = set(options) - _OPTIONS
        if unknown:
            raise ValueError(f"unknown trae options {sorted(unknown)}; known: {sorted(_OPTIONS)}")
        max_steps = options.get("max_steps")
        if max_steps is not None and (
            isinstance(max_steps, bool) or not isinstance(max_steps, int) or max_steps <= 0
        ):
            raise ValueError("trae option 'max_steps' must be a positive integer")

    def build_command(self, task: AgentTask) -> list[str]:
        if task.endpoint is None:
            raise ConfigurationError(
                "trae needs a custom model endpoint: a direct run needs a provider key this "
                "adapter does not configure"
            )
        # Raise the same errors preflight would, before any command is built.
        self.config_document(task)
        cmd = [
            self.executable,
            "run",
            task.prompt,
            "--config-file",
            self._config_path(task),
            "--trajectory-file",
            self._trajectory_path(task),
            "--working-dir",
            task.workdir,
            "--console-type",
            "simple",
        ]
        if self.options.get("max_steps"):
            cmd += ["--max-steps", str(self.options["max_steps"])]
        return cmd

    def endpoint_env(self, task: AgentTask) -> dict[str, str]:
        """Point the provider's SDK at the gateway base URL.

        The key travels separately, renamed into the provider's own variable by
        :meth:`endpoint_auth`; neither ever reaches argv or the YAML file.
        """
        if task.endpoint is None:
            return {}
        provider = self.provider(task.endpoint)
        env = {_BASE_URL_ENV[provider]: self.sdk_base_url(task.endpoint, provider)}
        if provider == "anthropic" and task.opencode_go_headers:
            env["AICSBENCH_OPENCODE_SESSION"] = task.trial_id
        return env

    def provider(self, endpoint: EndpointConfig) -> str:
        """The Trae provider that speaks the endpoint's wire format."""
        if endpoint.wire_api is None:
            raise ConfigurationError(
                "trae needs the endpoint's wire_api ('chat', 'responses' or 'anthropic'): "
                "each maps to a different Trae provider and base URL"
            )
        provider = TRAE_WIRE_APIS.get(endpoint.wire_api)
        if provider is None:
            raise ConfigurationError(
                f"trae does not support wire_api '{endpoint.wire_api}'; use 'chat', "
                "'responses' or 'anthropic'"
            )
        return provider

    def config_document(self, task: AgentTask) -> dict[str, Any]:
        """The generated YAML config: a provider, a model, no credentials."""
        endpoint = task.endpoint
        assert endpoint is not None
        provider = self.provider(endpoint)
        model = self.command_model(task)
        return {
            "agents": {
                "trae_agent": {
                    "enable_lakeview": False,
                    "model": "bench",
                    "max_steps": self.options.get("max_steps", 200),
                    "tools": ["bash", "str_replace_based_edit_tool", "task_done"],
                }
            },
            "model_providers": {
                provider: {
                    # The provider's SDK reads the key from its own environment
                    # variable, which takes precedence over this file. The YAML
                    # cannot interpolate one, so this stays a non-secret
                    # placeholder (an empty value would shadow the variable and
                    # the SDK would reject the run); no key value is written.
                    "api_key": "from-environment",
                    "provider": provider,
                }
            },
            "models": {
                "bench": {
                    "model_provider": provider,
                    "model": model,
                    "max_tokens": 8192,
                    "temperature": 0.0,
                    "top_p": 1.0,
                    "top_k": 0,
                    "parallel_tool_calls": True,
                    # A rate limit should end the trial, not retry for minutes.
                    "max_retries": 0,
                }
            },
        }

    def command_model(self, task: AgentTask) -> str:
        """The model ID the endpoint serves, without a ``<provider>/`` label."""
        if not task.model:
            raise ConfigurationError(
                "trae needs an explicit model with a custom endpoint; set model to "
                "'<provider>/<model>' or the model ID the gateway serves"
            )
        endpoint = task.endpoint
        assert endpoint is not None
        return _strip_provider_prefix(task.model, endpoint.provider)

    @staticmethod
    def sdk_base_url(endpoint: EndpointConfig, provider: str) -> str:
        """The endpoint's base URL without the path the provider's SDK appends."""
        url = endpoint.base_url.rstrip("/")
        suffix = TRAE_SDK_PATHS[provider]
        return url[: -len(suffix)] if url.endswith(suffix) else url

    def run(self, task: AgentTask, runner: CommandRunner) -> AgentRunResult:
        """Write the generated config, run Trae, then read and remove its trajectory."""
        config = self._config_path(task)
        trajectory = self._trajectory_path(task)
        # Repair attempts reuse the container: drop the previous trajectory so a
        # run that dies early cannot report the earlier attempt's result.
        cleanup = runner.run(["rm", "-f", trajectory], timeout_seconds=30)
        write = runner.run(
            [
                "sh",
                "-c",
                f'mkdir -p "$(dirname "$1")" && printf %s "${{{TRAE_CONFIG_ENV}}}" > "$1"',
                "sh",
                config,
            ],
            timeout_seconds=60,
            env={TRAE_CONFIG_ENV: yaml.safe_dump(self.config_document(task))},
        )
        if not write.ok or not cleanup.ok:
            return self._failed(task, f"could not prepare {config}")
        try:
            result = super().run(task, runner)
        finally:
            runner.run(["rm", "-f", config], timeout_seconds=30)
        document = self._read_trajectory(runner, trajectory)
        if document is not None:
            result.raw["trajectory"] = document
            if result.raw.get("errors") or not document.get("success"):
                result.reported_failure = True
            result.usage, result.reported_model = self.parse_usage(result.raw)
        elif result.exit_code == 0:
            # The CLI can exit 0 without a trajectory only when it never ran.
            result.reported_failure = True
            result.raw["errors"] = ["trae did not write a trajectory"]
            result.error = "trae did not write a trajectory"
        runner.run(["rm", "-f", trajectory], timeout_seconds=30)
        return result

    @staticmethod
    def _trajectory_text(document: dict[str, Any]) -> str:
        """The trajectory's own error text: step errors and the final result."""
        lines = [str(document.get("final_result") or "")]
        for step in document.get("agent_steps") or []:
            if isinstance(step, dict) and step.get("error"):
                lines.append(str(step["error"]))
        return "\n".join(line for line in lines if line)

    def detect_rate_limits(
        self, stdout: str, stderr: str, raw: dict[str, Any]
    ) -> list[RateLimitEvent]:
        """Trae logs a provider failure on stdout and the CLI still exits 0.

        Its retry helper prints ``<Provider> API call failed: Error code: 429 -
        ...`` to stdout, and the trajectory records only ``Connection error.``
        for the same run, so both are scanned. The trajectory is read after the
        base adapter's own scan, which is why this override exists.
        """
        document = raw.get("trajectory")
        trajectory: dict[str, Any] = document if isinstance(document, dict) else {}
        errors = self._trajectory_text(trajectory)
        messages = [*stdout.splitlines()[-20:], *errors.splitlines()]
        failed = bool(raw.get("errors")) or not trajectory.get("success")
        return rate_limit_events(messages, failed=failed)

    def _read_trajectory(self, runner: CommandRunner, path: str) -> dict[str, Any] | None:
        res = runner.run(["cat", path], timeout_seconds=30)
        if not res.ok or not res.stdout.strip():
            return None
        try:
            value = json.loads(res.stdout)
        except json.JSONDecodeError:
            return None
        return value if isinstance(value, dict) else None

    @staticmethod
    def _config_path(task: AgentTask) -> str:
        trial = re.sub(r"[^A-Za-z0-9_.-]", "_", task.trial_id)
        return f"/tmp/aicsbench-trae-{trial}.yaml"

    @staticmethod
    def _trajectory_path(task: AgentTask) -> str:
        trial = re.sub(r"[^A-Za-z0-9_.-]", "_", task.trial_id)
        return f"/tmp/aicsbench-trae-{trial}-trajectory.json"

    def _failed(self, task: AgentTask, message: str) -> AgentRunResult:
        now = datetime.now(timezone.utc)
        return AgentRunResult(
            exit_code=None,
            started_at=now,
            finished_at=now,
            command=[self.executable, "run", "<prompt>"],
            error=message,
        )

    # -- output ---------------------------------------------------------------

    def parse_output(self, stdout: str) -> ParsedOutput:
        """The trajectory is read after the run; stdout only carries errors."""
        raw: dict[str, Any] = {"trajectory": None, "errors": []}
        return ParsedOutput(raw=raw, errors=[])

    def reported_failure(self, parsed: ParsedOutput, result: Any) -> bool:
        trajectory = parsed.raw.get("trajectory")
        return isinstance(trajectory, dict) and not trajectory.get("success")

    def parse_usage(self, raw: dict[str, Any]) -> tuple[UsageMetrics, Metric[str]]:
        document = raw.get("trajectory")
        trajectory: dict[str, Any] = document if isinstance(document, dict) else {}
        interactions = [i for i in trajectory.get("llm_interactions") or [] if isinstance(i, dict)]

        def total(key: str) -> int | None:
            values = []
            for interaction in interactions:
                response = interaction.get("response")
                usage = response.get("usage") if isinstance(response, dict) else None
                values.append(int_or_none((usage or {}).get(key)))
            present = [v for v in values if v is not None]
            return sum(present) if present else None

        inputs = total("input_tokens")
        cached = total("cache_read_input_tokens")
        written = total("cache_creation_input_tokens")
        outputs = total("output_tokens")
        # Each provider client fills the same four fields; the Chat client
        # leaves the cache buckets at zero, which is a real zero there.
        tokens = TokenUsage(
            accounting_scheme=None,
            input_tokens=token_metric(inputs, "includes cached input"),
            cached_input_tokens=token_metric(None if cached is None else cached + (written or 0)),
            output_tokens=token_metric(outputs),
            total_tokens=token_metric(
                None if inputs is None or outputs is None else inputs + outputs
            ),
        )
        reported_model = trajectory.get("model")
        return (
            UsageMetrics(
                tokens=tokens,
                cost=Metric[float].unavailable("trae does not report cost", unit="USD"),
                turns=(
                    Metric[int].of(len(interactions), MetricSource.DERIVED, note="model calls")
                    if interactions
                    else Metric[int].unavailable("trae recorded no model calls")
                ),
            ),
            (
                Metric[str].of(str(reported_model), MetricSource.AGENT_REPORTED)
                if reported_model
                else Metric[str].unavailable("trae did not report the model")
            ),
        )


_API_KEY_ENV = {
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
}
"""The variable each Trae provider's SDK reads its key from."""


def _strip_provider_prefix(model: str, provider: str) -> str:
    """Remove ``<provider>/`` only when it labels this endpoint.

    Gateway model IDs may contain slashes of their own (``org/model``), so a
    blind first-segment split would truncate the ID the gateway expects.
    """
    prefix = f"{provider}/"
    return model[len(prefix) :] if model.startswith(prefix) else model
