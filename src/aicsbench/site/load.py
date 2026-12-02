"""Read the accepted bundles of an ``aicsbench/data`` checkout."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, field_validator

from aicsbench.config.loader import SpecCatalog
from aicsbench.models.results import RunManifest, TrialResult
from aicsbench.submission.models import Problem, SubmissionInfo
from aicsbench.submission.validate import validate_bundle

log = logging.getLogger(__name__)


class RunMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str = Field(default="", min_length=1, max_length=100)
    description: str = Field(default="", min_length=1, max_length=240)

    @field_validator("title", "description")
    @classmethod
    def plain_text(cls, value: str) -> str:
        if not value.isprintable() or "<" in value or ">" in value:
            raise ValueError("must be single-line plain text without markup")
        return value


def read_run_metadata(data_dir: Path, run_ids: set[str]) -> dict[str, RunMetadata]:
    path = data_dir / "run-metadata.json"
    if not path.exists():
        return {}
    try:
        entries = TypeAdapter(dict[str, RunMetadata]).validate_json(path.read_bytes())
    except (OSError, ValidationError) as exc:
        raise ValueError(f"{path.name}: {exc}") from exc
    unknown = entries.keys() - run_ids
    if unknown:
        raise ValueError(f"{path.name}: unknown run IDs: {', '.join(sorted(unknown))}")
    return entries


@dataclass(frozen=True)
class Bundle:
    path: Path
    submission: SubmissionInfo
    manifest: RunManifest
    trials: tuple[TrialResult, ...]
    verified: bool


@dataclass(frozen=True)
class Skipped:
    path: Path
    problems: tuple[Problem, ...]


def read_verified(data_dir: Path) -> set[str]:
    """Run IDs in ``verified-runs.txt``: one per line, ``#`` starts a comment."""
    file = data_dir / "verified-runs.txt"
    if not file.is_file():
        return set()
    lines = (line.split("#", 1)[0].strip() for line in file.read_text("utf-8").splitlines())
    return {line for line in lines if line}


def load_bundles(data_dir: Path, catalog: SpecCatalog) -> tuple[list[Bundle], list[Skipped]]:
    """Every bundle under ``submissions/<task_id>/<run_id>/`` that validates in rebuild mode.

    A bundle that fails validation is skipped with a warning.
    """
    verified = read_verified(data_dir)
    root = data_dir / "submissions"
    folders = sorted(
        run
        for task in (root.iterdir() if root.is_dir() else ())
        if task.is_dir()
        for run in task.iterdir()
        if run.is_dir()
    )
    bundles: list[Bundle] = []
    skipped: list[Skipped] = []
    for folder in folders:
        problems = validate_bundle(folder, catalog, check_catalog=False)
        if problems:
            log.warning(
                "skipping invalid bundle %s: %s", folder, "; ".join(str(p) for p in problems)
            )
            skipped.append(Skipped(folder, tuple(problems)))
            continue
        submission = SubmissionInfo.model_validate_json((folder / "submission.json").read_bytes())
        manifest = RunManifest.model_validate_json((folder / "manifest.json").read_bytes())
        trials = tuple(
            TrialResult.model_validate_json((folder / "trials" / f"{trial_id}.json").read_bytes())
            for trial_id in manifest.trial_ids
        )
        bundles.append(Bundle(folder, submission, manifest, trials, submission.run_id in verified))
    return bundles, skipped
