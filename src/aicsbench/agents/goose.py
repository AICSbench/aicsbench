"""Goose (``goose``) adapter.

Checked against the official docs (running tasks, CLI commands, providers,
config files, environment variables) and the pinned CLI itself on 2026-12-05:

* ``goose run -t <prompt> --output-format json --no-session -q`` prints one
  JSON object with ``messages`` and a terminal ``metadata`` block
  (``total_tokens``, ``input_tokens``, ``output_tokens``,
  ``cache_read_input_tokens``, ``cache_write_input_tokens``, ``status``).
  ``--output-format stream-json`` prints the messages as JSONL followed by a
  ``complete`` record with the same totals. The adapter accepts either.
* ``-q`` suppresses the banner and progress output, so stdout stays parseable;
  ``--no-session`` keeps no session file; ``--no-profile`` ignores the user's
  default extensions, and ``--with-builtin developer`` gives the run the same
  file/shell tool set the other harnesses get.
* A run can end with an assistant ``error`` content block and still exit 0 in
  some modes; the adapter treats an ``error`` block, ``metadata.status`` of
  ``error``/``failed``, or a non-zero exit as a failure. Usage that is all
  zeros on a failed run is unavailable, not a real zero-token run.
* ``--provider`` and ``--model`` are both required: Goose has no default model
  and refuses to start without one. ``GOOSE_PROVIDER``/``GOOSE_MODEL`` are the
  documented environment form; the flags override them for one run.
* Custom endpoint: Goose's built-in OpenAI provider pointed at any
  OpenAI-compatible gateway with ``OPENAI_HOST`` plus ``OPENAI_BASE_PATH``
  (https://goose-docs.ai/docs/getting-started/providers). Goose appends the
  base path to the host and defaults it to ``v1/chat/completions``; the adapter
  derives both from the endpoint's base URL. The key stays in
  ``OPENAI_API_KEY`` and never reaches argv. That provider is also the only
  direct one: Goose's other providers are subscriptions, and a custom
  ``custom_providers`` file would have to ship in the image.
* Auth is API-key only in a trial. Goose's subscription providers
  (ChatGPT Codex, GitHub Copilot) authenticate with a device flow and keep
  tokens in the system keyring or ``secrets.yaml``; neither is documented for
  a fresh, non-interactive container, so the adapter does not copy them.
* ``GOOSE_DISABLE_KEYRING=1`` and ``GOOSE_TELEMETRY_ENABLED=false`` keep the
  run from touching the host keyring or sending telemetry.
* ``input_tokens`` includes cached prompt tokens and
  ``cache_read_input_tokens`` is the cached subset, so no adjustment is needed.
"""

from __future__ import annotations

import json
from typing import Any, ClassVar

from aicsbench.agents.base import AgentCapabilities, AgentTask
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
from aicsbench.environment.base import AgentImageLayer
from aicsbench.errors import ConfigurationError
from aicsbench.models.enums import AuthMode, MetricSource
from aicsbench.models.metrics import Metric, TokenUsage, UsageMetrics

_OPTIONS = {"api_key_env"}

GOOSE_OPENAI_PROVIDER = "openai"
"""Goose's built-in OpenAI provider: OpenAI itself or any compatible endpoint."""

_GOOSE_DEFAULT_PATH = "v1/chat/completions"
"""The request path Goose appends to ``OPENAI_HOST`` by default."""

_FAILURE_STATUSES = frozenset({"error", "failed"})


@register_agent
class GooseAdapter(CliAgentAdapter):
    name = "goose"
    display_name = "Goose"
    executable = "goose"
    cli_version: ClassVar[str] = "1.61.1"

    def capabilities(self) -> AgentCapabilities:
        return AgentCapabilities(
            structured_output=True,
            reports_token_usage=True,
            reports_turns=False,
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
            requires=[],
            install_commands=[
                # The release tarball holds the binary at its root. A pinned tag
                # (never 'stable', which moves) keeps the measured CLI fixed.
                'arch=$(uname -m); case "$arch" in '
                "x86_64|amd64) arch=x86_64 ;; "
                "aarch64|arm64) arch=aarch64 ;; "
                '*) echo "goose: unsupported architecture $arch" >&2; exit 1 ;; esac; '
                "mkdir -p /tmp/goose-pkg; "
                "curl -fsSL -o /tmp/goose.tar.gz "
                f"https://github.com/aaif-goose/goose/releases/download/v{self.cli_version}"
                "/goose-$arch-unknown-linux-gnu.tar.gz; "
                "tar -xzf /tmp/goose.tar.gz -C /tmp/goose-pkg; "
                "install -m 0755 /tmp/goose-pkg/goose /usr/local/bin/goose; "
                "rm -rf /tmp/goose.tar.gz /tmp/goose-pkg; "
                "goose --version",
            ],
            env={
                "GOOSE_DISABLE_KEYRING": "1",
                "GOOSE_TELEMETRY_ENABLED": "false",
            },
        )

    def default_auth(self, mode: AuthMode) -> AgentAuthConfig:
        if mode is AuthMode.SUBSCRIPTION:
            raise ConfigurationError(
                "goose is API-key only in a trial: its subscription providers use a "
                "device flow and a keyring store that a fresh container does not "
                "have; set the provider's API-key variable instead"
            )
        return _openai_auth(str(self.options.get("api_key_env", "OPENAI_API_KEY")))

    def endpoint_auth(self, endpoint: EndpointConfig) -> AgentAuthConfig:
        """Goose's built-in OpenAI provider reads the gateway key from its own variable."""
        return _openai_auth(endpoint.api_key_env)

    def validate_options(self, options: dict[str, Any]) -> None:
        unknown = set(options) - _OPTIONS
        if unknown:
            raise ValueError(f"unknown goose options {sorted(unknown)}; known: {sorted(_OPTIONS)}")

    def endpoint_env(self, task: AgentTask) -> dict[str, str]:
        """Point Goose's built-in OpenAI provider at the gateway."""
        if task.endpoint is None:
            return {}
        host, path = split_base_url(task.endpoint.base_url)
        env = {"OPENAI_HOST": host, "OPENAI_BASE_PATH": path}
        if task.opencode_go_headers:
            env["OPENAI_CUSTOM_HEADERS"] = f"x-opencode-session={task.trial_id}"
        return env

    def build_command(self, task: AgentTask) -> list[str]:
        if not task.model:
            raise ConfigurationError(
                "goose needs an explicit model: it has no default and refuses to start without one"
            )
        cmd = [
            self.executable,
            "run",
            "--output-format",
            "json",
            "--no-session",
            "--quiet",
            "--no-profile",
            "--with-builtin",
            "developer",
            "--provider",
            GOOSE_OPENAI_PROVIDER,
            "--model",
            self.command_model(task),
        ]
        return [*cmd, "-t", task.prompt]

    def command_model(self, task: AgentTask) -> str:
        """The model ID for ``--model``: the request as-is, or without a provider prefix.

        An endpoint run selects Goose's built-in OpenAI provider, so a
        ``<endpoint.provider>/<model>`` request names the gateway for the
        recorded label only and the bare model is what the provider serves.
        """
        if not task.model:
            return ""
        if task.endpoint is None:
            return task.model
        return _strip_provider_prefix(task.model, task.endpoint.provider)

    # -- output ---------------------------------------------------------------

    def parse_output(self, stdout: str) -> ParsedOutput:
        raw: dict[str, Any] = {
            "messages": [],
            "metadata": None,
            "errors": [],
            "final_message": None,
            "tool_calls": 0,
            "provider": None,
            "model": None,
        }
        document = _whole_json_object(stdout)
        if document is not None and isinstance(document.get("messages"), list):
            # ``--output-format json`` prints one pretty-printed object.
            raw["messages"] = [m for m in document.get("messages") or [] if isinstance(m, dict)]
            metadata = document.get("metadata")
            raw["metadata"] = metadata if isinstance(metadata, dict) else None
        else:
            for record in json_lines(stdout):
                kind = record.get("type")
                if kind == "message":
                    message = record.get("message")
                    if isinstance(message, dict):
                        raw["messages"].append(message)
                elif kind == "complete":
                    raw["metadata"] = record
        all_errors: list[str] = []
        final_errors: list[str] = []
        messages = raw["messages"]
        last_assistant = max(
            (i for i, m in enumerate(messages) if m.get("role") == "assistant"),
            default=None,
        )
        for index, message in enumerate(messages):
            role = message.get("role")
            content = message.get("content")
            blocks = content if isinstance(content, list) else []
            if role == "assistant":
                metadata = (
                    message.get("metadata") if isinstance(message.get("metadata"), dict) else {}
                )
                assert isinstance(metadata, dict)
                inference = (
                    metadata.get("inference") if isinstance(metadata.get("inference"), dict) else {}
                )
                assert isinstance(inference, dict)
                raw["provider"] = inference.get("provider") or raw["provider"]
                raw["model"] = inference.get("requestedModel") or raw["model"]
            for block in blocks:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "text" and role == "assistant":
                    raw["final_message"] = block.get("text")
                elif block.get("type") == "toolRequest":
                    raw["tool_calls"] += 1
                elif block.get("type") == "error":
                    text = block.get("message")
                    if isinstance(text, str) and text:
                        all_errors.append(text)
                        if index == last_assistant:
                            final_errors.append(text)
        metadata = raw.get("metadata") if isinstance(raw.get("metadata"), dict) else {}
        assert isinstance(metadata, dict)
        status = metadata.get("status")
        if isinstance(status, str):
            # Goose can keep a visible context-length diagnostic after it
            # compacted and recovered; the terminal status is authoritative.
            if status.lower() in _FAILURE_STATUSES:
                errors = all_errors or [f"goose ended with status '{status}'"]
            else:
                errors = []
        else:
            # No terminal metadata: only the last assistant message's error is
            # still unrecovered.
            errors = final_errors
        raw["errors"] = errors
        raw["diagnostics"] = all_errors
        return ParsedOutput(raw=raw, errors=errors)

    def reported_failure(self, parsed: ParsedOutput, result: Any) -> bool:
        return bool(parsed.errors)

    def parse_usage(self, raw: dict[str, Any]) -> tuple[UsageMetrics, Metric[str]]:
        metadata = raw.get("metadata") if isinstance(raw.get("metadata"), dict) else {}
        assert isinstance(metadata, dict)
        inputs = int_or_none(metadata.get("input_tokens"))
        cached = int_or_none(metadata.get("cache_read_input_tokens"))
        outputs = int_or_none(metadata.get("output_tokens"))
        total = int_or_none(metadata.get("total_tokens"))
        status = metadata.get("status")
        failed = isinstance(status, str) and status.lower() in _FAILURE_STATUSES
        if failed and not any(
            value for value in (inputs, cached, outputs, total) if value is not None
        ):
            # A run that failed before inference reports zeroed totals.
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
        usage = UsageMetrics(
            tokens=tokens,
            cost=Metric[float].unavailable("goose does not report per-run cost", unit="USD"),
            turns=Metric[int].unavailable(
                "goose's JSON output carries token totals only, not a turn count"
            ),
        )
        model = raw.get("model")
        reported = (
            Metric[str].of(model, MetricSource.AGENT_REPORTED)
            if isinstance(model, str) and model
            else Metric[str].unavailable("goose did not report the model that answered")
        )
        return usage, reported


def _whole_json_object(stdout: str) -> dict[str, Any] | None:
    text = stdout.strip()
    if not text.startswith("{"):
        return None
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def split_base_url(base_url: str) -> tuple[str, str]:
    """Split a gateway base URL into Goose's ``OPENAI_HOST`` and ``OPENAI_BASE_PATH``.

    Goose appends the base path to the host and defaults it to
    ``v1/chat/completions``. A URL ending in ``/v1`` (the OpenAI-compatible
    convention) therefore gets ``v1/chat/completions``; a deeper path keeps its
    prefix (``/api/v1`` becomes ``api/v1/chat/completions``), and a URL that
    already names the request path is used as-is.
    """
    url = base_url.rstrip("/")
    scheme, separator, rest = url.partition("://")
    host, _, path = rest.partition("/")
    host = f"{scheme}://{host}" if separator else host
    if not path:
        return host, _GOOSE_DEFAULT_PATH
    if path.endswith("chat/completions"):
        return host, path
    return host, f"{path}/chat/completions"


def _openai_auth(host_variable: str) -> AgentAuthConfig:
    """Goose's built-in OpenAI provider reads ``OPENAI_API_KEY``.

    A configured variable with another name is renamed, so the value reaches
    the provider without the key ever appearing in a command line.
    """
    if host_variable == "OPENAI_API_KEY":
        return AgentAuthConfig(mode=AuthMode.API_KEY, env=[host_variable])
    return AgentAuthConfig(mode=AuthMode.API_KEY, env_from={"OPENAI_API_KEY": host_variable})


def _strip_provider_prefix(model: str, provider: str) -> str:
    """Remove ``<provider>/`` only when it labels this endpoint.

    Gateway model IDs may contain slashes of their own (``org/model``), so a
    blind first-segment split would truncate the ID the gateway expects.
    """
    prefix = f"{provider}/"
    return model[len(prefix) :] if model.startswith(prefix) else model
