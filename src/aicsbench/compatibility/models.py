"""Catalog models for harness, provider, and protocol compatibility.

A *route* is one way a harness can reach a model: a harness, a provider or
gateway, a route type (direct or custom endpoint), a wire protocol, and an
auth mode. Each route carries one status and the evidence behind it. A smoke
pass on one route never carries to another protocol, auth mode, or CLI pin,
so the catalog keeps them as separate rows and never infers across them.

The data lives in ``catalog.yaml`` next to this module; ``render.py`` turns it
into the published page. See docs/compatibility.md.
"""

from __future__ import annotations

import re
from datetime import date as iso_date
from enum import Enum

from pydantic import Field, field_validator, model_validator

from aicsbench.config._base import SLUG_PATTERN, StrictModel
from aicsbench.models.enums import AuthMode

_COMMIT_RE = re.compile(r"^[0-9a-f]{7,40}$")
_REPO_PATH_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_./-]*\.(?:md|yaml|py)(?:#[A-Za-z0-9_-]+)?$")


class RouteType(str, Enum):
    """How the harness reaches the model."""

    DIRECT = "direct"
    CUSTOM_ENDPOINT = "custom_endpoint"


class Protocol(str, Enum):
    """The wire protocol a route speaks.

    ``provider_managed`` marks a direct route whose protocol the harness owns
    (a login or account key routes the request; AICSbench does not see the
    wire). It is never a valid choice for a custom endpoint.
    """

    CHAT = "chat"
    RESPONSES = "responses"
    ANTHROPIC = "anthropic"
    GEMINI = "gemini"
    PROVIDER_MANAGED = "provider_managed"


class RouteStatus(str, Enum):
    """What is known about a route. Missing combinations are omitted, not guessed."""

    SMOKE_PASSED = "smoke_passed"
    CONFIG_SUPPORTED = "config_supported"
    SMOKE_FAILED = "smoke_failed"
    BLOCKED = "blocked"
    UNSUPPORTED = "unsupported"


class FailureCategory(str, Enum):
    """Why a trial failed, when the evidence established it."""

    ROUTING = "routing"
    AUTH = "auth"
    RATE_LIMIT = "rate-limit"
    TIMEOUT = "timeout"
    HARNESS = "harness"
    TASK_ACCEPTANCE = "task-acceptance"


SMOKE_STATUSES = (RouteStatus.SMOKE_PASSED, RouteStatus.SMOKE_FAILED)


class TrialEvidence(StrictModel):
    """One executed trial behind a route result.

    Everything here must already be public (a PR evidence comment or run
    page): commit, versions, run ID, model, and a generic environment
    description. The smoke-test evidence policy forbids keys, private URLs,
    hostnames, and raw logs, so a trial links to the posted evidence instead
    of embedding output.
    """

    commit: str = Field(description="Tested AICSbench commit (PR evidence names it).")
    cli_version: str = Field(description="Harness CLI version the trial ran on.")
    date: iso_date = Field(description="Trial date (ISO).")
    model: str = Field(description="Model ID as the evidence states it.")
    task: str = Field(description="Benchmark task, e.g. 'url-shortener-api'.")
    stack: str = Field(description="Task stack the trial built on.")
    tooling: str = Field(description="Tooling profile, e.g. 'standard'.")
    trial_count: int = Field(ge=1, description="Trials executed for this evidence.")
    repair_count: int = Field(ge=0, description="Repair attempts allowed and used.")
    outcome: str = Field(description="Observed result, e.g. 'passed 16/16'.")
    passed: bool = Field(description="The trial completed and passed the acceptance checks.")
    url: str = Field(description="Public PR evidence comment or run page (https).")
    run_id: str | None = Field(default=None, description="Run ID, when safe to share.")
    environment: str | None = Field(
        default=None, description="Generic environment, e.g. 'Docker on Linux x86_64'."
    )
    note: str | None = Field(default=None, description="What the trial covered or did not.")
    failure: FailureCategory | None = Field(
        default=None, description="Failure category, only when established."
    )

    @field_validator("commit")
    @classmethod
    def _commit_sha(cls, value: str) -> str:
        if not _COMMIT_RE.match(value):
            raise ValueError("commit must be a git SHA (7-40 hex characters)")
        return value

    @field_validator("url")
    @classmethod
    def _public_https_url(cls, value: str) -> str:
        if not value.startswith("https://"):
            raise ValueError("trial evidence URL must be https")
        if "@" in value or "?" in value:
            raise ValueError("trial evidence URL must not carry credentials or a query string")
        return value


class RouteEntry(StrictModel):
    """One route and the evidence for its status.

    ``provider`` is the gateway slug for a custom endpoint, or the direct
    provider the harness talks to. ``None`` means the row is
    provider-independent (any compatible gateway, or a rejection that happens
    before a provider is chosen).
    """

    harness: str = Field(pattern=SLUG_PATTERN, description="Adapter name, e.g. 'dsh'.")
    provider: str | None = Field(
        default=None, pattern=SLUG_PATTERN, description="Gateway or provider slug; None = any."
    )
    route: RouteType
    protocol: Protocol | None = Field(
        default=None,
        description="Wire protocol; None only when the route itself is rejected.",
    )
    auth: AuthMode
    status: RouteStatus
    note: str | None = Field(default=None, description="What the row means for a reader.")
    extra_auth: str | None = Field(
        default=None,
        description="Auth the route needs beside the gateway/provider key.",
    )
    blocked_by: str | None = Field(default=None, description="What would unblock a blocked trial.")
    references: list[str] = Field(
        default_factory=list,
        description="Public configuration evidence (https URL or repo-relative path).",
    )
    trials: list[TrialEvidence] = Field(
        default_factory=list, description="Executed trials (smoke rows only)."
    )

    @field_validator("references")
    @classmethod
    def _public_references(cls, values: list[str]) -> list[str]:
        for value in values:
            if value.startswith("https://"):
                if "@" in value or "?" in value:
                    raise ValueError(f"reference URL must not carry credentials: {value}")
                continue
            if not _REPO_PATH_RE.match(value):
                raise ValueError(
                    f"reference must be an https URL or a repo-relative .md/.yaml/.py path: {value}"
                )
        return values

    @property
    def identity(self) -> tuple[str, str | None, RouteType, Protocol | None, AuthMode]:
        """The route identity: duplicates of this tuple are a catalog error."""
        return (self.harness, self.provider, self.route, self.protocol, self.auth)

    @model_validator(mode="after")
    def _status_evidence_coupling(self) -> RouteEntry:
        problems: list[str] = []
        if self.status is RouteStatus.BLOCKED:
            if not self.blocked_by:
                problems.append("blocked route needs blocked_by (what would unblock it)")
            if self.trials:
                problems.append("blocked route cannot have trials (none could run)")
        if self.status in (RouteStatus.CONFIG_SUPPORTED, RouteStatus.UNSUPPORTED):
            if not self.references:
                problems.append(f"{self.status.value} route needs a configuration reference")
            if not self.note:
                problems.append(f"{self.status.value} route needs a note explaining it")
        if self.status in SMOKE_STATUSES and not self.trials:
            problems.append("smoke route needs at least one trial with evidence")
        if self.status in SMOKE_STATUSES and self.trials:
            newest = max(self.trials, key=lambda trial: (trial.date, trial.run_id or ""))
            if self.status is RouteStatus.SMOKE_PASSED and not newest.passed:
                problems.append(
                    "smoke_passed route needs its newest trial passing: a newer failure "
                    "must not hide behind an older pass (record the failed trial, "
                    "then set the route to smoke_failed)"
                )
            if self.status is RouteStatus.SMOKE_FAILED and newest.passed:
                problems.append(
                    "smoke_failed route needs its newest trial failing: an older pass "
                    "does not carry over a newer failure"
                )
        if self.status not in SMOKE_STATUSES and self.trials:
            problems.append("only smoke routes carry trials")
        if self.status is not RouteStatus.BLOCKED and self.blocked_by:
            problems.append("blocked_by belongs to blocked routes only")
        if self.route is RouteType.DIRECT and self.provider is None:
            problems.append("a direct route must name its provider")
        if self.protocol is None and self.status is not RouteStatus.UNSUPPORTED:
            problems.append("protocol is required unless the route itself is rejected")
        if self.route is RouteType.CUSTOM_ENDPOINT and self.protocol is Protocol.PROVIDER_MANAGED:
            problems.append("provider_managed is a direct-route protocol only")
        if problems:
            raise ValueError("\n".join(f"- {problem}" for problem in problems))
        return self
