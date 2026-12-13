"""Result storage interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterator
from contextlib import AbstractContextManager
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from aicsbench.models.enums import AuthMode, ToolingMode, TrialStatus
from aicsbench.models.results import RunManifest, TrialResult


class ResultFilter(BaseModel):
    """Filters applied when reading trials. ``None`` means 'any'."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: str | None = None
    agent: str | None = None
    harness_version: str | None = None
    model: str | None = None
    model_key: str | None = None
    stack: str | None = None
    language: str | None = None
    framework: str | None = None
    task: str | None = None
    tooling_mode: ToolingMode | None = None
    status: TrialStatus | None = None
    auth_mode: AuthMode | None = None
    rate_limited: bool | None = None

    def matches(self, r: TrialResult) -> bool:
        checks = (
            (self.run_id, r.run_id),
            (self.agent, r.agent.name),
            (self.harness_version, r.agent.version or "unknown"),
            (self.model_key, r.agent.model_key),
            (self.stack, r.environment.stack),
            (self.language, r.environment.language),
            (self.framework, r.environment.framework),
            (self.task, r.task_id),
            (self.tooling_mode, r.tooling.mode),
            (self.status, r.status),
            (self.auth_mode, r.agent.auth_mode),
            (self.rate_limited, r.rate_limited),
        )
        return all(want is None or want == have for want, have in checks) and (
            self.model is None
            or self.model == r.agent.model_label
            or self.model.lower() == r.agent.model_key
            # A harness may report a display name (Cursor: "Composer 2.5") for
            # a requested ID ("composer-2.5"); the request must still select it.
            or self.model == r.agent.requested_model
        )


class RunCheckpoint(BaseModel):
    """Local execution state, separate from the publishable run manifest."""

    model_config = ConfigDict(extra="forbid")

    plan: dict[str, Any]
    stacks: dict[str, dict[str, Any]]
    template_fingerprints: dict[str, str] = Field(default_factory=dict)
    security: dict[str, Any] | None = None
    paused: bool = False
    extension_manifest: RunManifest | None = None


class ResultStore(ABC):
    @abstractmethod
    def lock_run(self, run_id: str) -> AbstractContextManager[None]:
        """Acquire exclusive write access for a run, or fail without waiting."""

    @abstractmethod
    def save_checkpoint(self, run_id: str, checkpoint: RunCheckpoint) -> None: ...

    @abstractmethod
    def load_checkpoint(self, run_id: str) -> RunCheckpoint | None: ...

    @abstractmethod
    def archive_attempt(self, result: TrialResult) -> None:
        """Preserve a superseded result outside the canonical trial collection."""

    @abstractmethod
    def save_manifest(self, manifest: RunManifest) -> None: ...

    @abstractmethod
    def load_manifest(self, run_id: str) -> RunManifest: ...

    @abstractmethod
    def list_runs(self) -> list[RunManifest]:
        """All runs, newest first."""

    @abstractmethod
    def save_trial(self, result: TrialResult) -> None:
        """Insert or overwrite a trial result (written as soon as it finishes)."""

    @abstractmethod
    def iter_trials(self, filters: ResultFilter | None = None) -> Iterator[TrialResult]: ...
