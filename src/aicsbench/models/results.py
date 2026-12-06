"""Result records persisted by the result store."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from aicsbench.models.enums import AuthMode, ComparisonDimension, ToolingMode, TrialStatus
from aicsbench.models.metrics import Metric, TrialMetrics

_PROVIDER_MODEL_HARNESSES = frozenset({"amp", "kilo", "opencode"})
"""Harnesses whose model IDs are ``provider/model``; their labels drop the provider."""

_HARNESS_PROVIDERS = {
    "agy": "google",
    "claude": "anthropic",
    "codex": "openai",
    "copilot": "github",
    "cursor": "cursor",
}
"""The provider a harness uses directly; a configured endpoint overrides it (task 9).

``qwen`` and ``goose`` are deliberately absent: both pick their provider from
the selection's auth or the CLI's own configuration (Qwen Code can talk to its
own OAuth service or to any OpenAI-compatible key; Goose takes whatever
``--provider`` names), so a direct run's provider cannot be told from the
harness name and model. Endpoint runs record the endpoint's provider as usual.
"""


class AgentRecord(BaseModel):
    """Which agent ran, as observed at run time."""

    model_config = ConfigDict(extra="forbid")

    name: str
    version: str | None = None
    requested_model: str | None = None
    reported_model: Metric[str] = Field(default_factory=Metric[str])
    reasoning_effort: str | None = None
    auth_mode: AuthMode
    provider: str | None = Field(
        default=None,
        description="The model provider or gateway the harness ran against. None only "
        "for trials recorded before provider tracking (task 9).",
    )
    endpoint_host: str | None = Field(
        default=None,
        description="Host of the trial's custom endpoint base URL, scheme and path "
        "stripped. None for a direct run.",
    )
    resolved_model: str | None = Field(
        default=None,
        description="The model used for comparisons: reported model if available, "
        "else the requested one. None only if neither is known.",
    )

    @staticmethod
    def resolve_model(requested: str | None, reported: Metric[str]) -> str | None:
        if reported.is_available and reported.value:
            return reported.value
        return requested

    @staticmethod
    def default_provider(name: str, model: str | None) -> str | None:
        """The provider a direct run used: the harness's vendor, or the model's prefix.

        Kilo, OpenCode and Amp model IDs are ``provider/model``, so their
        provider comes from the prefix. An Amp mode (``low``, ``medium``,
        ``high``, ``ultra``) is a routed configuration, not a model, so its
        provider is Amp's router. None when it cannot be told (e.g. Kilo or
        OpenCode without a model).
        """
        if name in _HARNESS_PROVIDERS:
            return _HARNESS_PROVIDERS[name]
        if name == "amp" and model and "/" not in model:
            return "amp"
        if name in _PROVIDER_MODEL_HARNESSES and model:
            provider, separator, rest = model.partition("/")
            if provider and separator and rest:
                return provider
        return None

    @property
    def model_label(self) -> str:
        return self.resolved_model or f"{self.name}-default"

    @property
    def model_key(self) -> str:
        """The model label without a harness-specific provider prefix, lower case.

        Kilo and OpenCode report ``provider/model``; Codex and Claude Code
        report the model name itself. Stripping the provider only for harnesses
        that use that form lets one model compare across harnesses. Gateway IDs
        on other harnesses keep their prefix (task 9).
        """
        label = self.model_label.lower()
        if self.name in _PROVIDER_MODEL_HARNESSES:
            provider, separator, model = label.partition("/")
            if provider and separator and model:
                return model
        return label

    @property
    def agent_model(self) -> str:
        return f"{self.name}:{self.model_label}"


class RateLimitEvent(BaseModel):
    """A provider usage/rate limit observed during a trial."""

    model_config = ConfigDict(extra="forbid")

    message: str = Field(description="The agent's own wording, trimmed. Never contains secrets.")
    detected_at: datetime | None = None
    retry_after_seconds: float | None = None
    fatal: bool = Field(default=False, description="True if the agent stopped because of it.")


class EnvironmentRecord(BaseModel):
    """The execution environment a trial ran in, for reproducibility."""

    model_config = ConfigDict(extra="forbid")

    stack: str
    language: str
    language_version: str
    framework: str
    framework_version: str
    image_ref: str | None = None
    image_digest: str | None = None
    agent_image_ref: str | None = Field(
        default=None, description="Stack image plus the agent CLI layer the agent ran in."
    )
    services: list[str] = Field(default_factory=list)
    installed_versions: dict[str, str] = Field(
        default_factory=dict,
        description="Versions the stack's version probes observed at run time, e.g. "
        "'language' and 'framework'; optional with a default so older results still load.",
    )
    framework_version_changed: bool | None = Field(
        default=None,
        description="True when the installed framework is not the version the run selected "
        "(the agent changed it), False when it was checked and matches, None when not "
        "checked: a stack without framework_version_param, no framework probe output, or a "
        "trial recorded before version selection.",
    )


class ToolingRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: ToolingMode
    enabled_tools: list[str] = Field(default_factory=list)
    mcp_servers: list[str] = Field(default_factory=list)


class TrialResult(BaseModel):
    """The outcome of one (agent, model, stack, task, trial index) execution."""

    model_config = ConfigDict(extra="forbid")

    trial_id: str
    run_id: str
    task_id: str
    task_version: str
    trial_index: int = Field(ge=0)
    execution_order: int = Field(ge=0, description="Position in the randomized run order.")
    max_repairs: int = Field(default=0, ge=0, description="Repair budget for this trial.")
    max_parallel: int = Field(default=1, ge=1, description="Run concurrency for this trial.")
    status: TrialStatus = TrialStatus.PENDING
    agent: AgentRecord
    environment: EnvironmentRecord
    tooling: ToolingRecord
    started_at: datetime | None = None
    finished_at: datetime | None = None
    metrics: TrialMetrics = Field(default_factory=TrialMetrics)
    workspace_git_commit: str | None = Field(
        default=None, description="Commit of the agent's final workspace state."
    )
    rate_limit_events: list[RateLimitEvent] = Field(
        default_factory=list,
        description="Limit hits. Trials with any are flagged so their timings can be excluded.",
    )
    log_files: dict[str, str] = Field(
        default_factory=dict, description="Name -> path of raw logs (agent stdout/stderr, tests)."
    )
    error: str | None = None
    raw: dict[str, Any] = Field(
        default_factory=dict, description="Unmodified provider-specific data."
    )

    @property
    def rate_limited(self) -> bool:
        return bool(self.rate_limit_events)

    def dimension_value(self, dimension: ComparisonDimension) -> str:
        """This trial's value on a comparison dimension (used for grouping)."""
        values = {
            ComparisonDimension.AGENT: self.agent.name,
            ComparisonDimension.HARNESS: self.agent.name,
            ComparisonDimension.MODEL: self.agent.model_label,
            ComparisonDimension.AGENT_MODEL: self.agent.agent_model,
            ComparisonDimension.HARNESS_MODEL: self.agent.agent_model,
            ComparisonDimension.HARNESS_VERSION: (
                f"{self.agent.name} {self.agent.version or 'unknown'}"
            ),
            ComparisonDimension.PROVIDER: self.agent.provider or "unknown",
            ComparisonDimension.STACK: self.environment.stack,
            ComparisonDimension.LANGUAGE: self.environment.language,
            ComparisonDimension.FRAMEWORK: self.environment.framework,
            ComparisonDimension.TASK: self.task_id,
        }
        return values[dimension]

    def comparability_key(self) -> tuple[str, str, str, str, int, int]:
        """Trials can only be compared when these match."""
        return (
            self.task_id,
            self.task_version,
            self.tooling.mode.value,
            self.agent.auth_mode.value,
            self.max_repairs,
            self.max_parallel,
        )


class RunManifest(BaseModel):
    """Metadata for one ``aicsbench run`` invocation (a set of trials)."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    created_at: datetime
    platform_version: str
    platform_git_commit: str | None = None
    seed: int
    auth_mode: AuthMode
    experiment: dict[str, Any] = Field(description="Snapshot of the resolved ExperimentConfig.")
    task_snapshot: dict[str, Any] = Field(description="Snapshot of the BenchmarkSpec used.")
    trial_ids: list[str] = Field(default_factory=list)
    host: dict[str, str] = Field(default_factory=dict)
    acceptance_suite_sha256: str | None = Field(
        default=None,
        description="Hash of the task's acceptance suite at run time "
        "(docs/phase-5/schemas.md#acceptance-suite-hash). Optional so older manifests load.",
    )
