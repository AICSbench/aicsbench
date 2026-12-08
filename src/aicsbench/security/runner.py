"""Containerized Opengrep SAST runner using ExecutionEnvironment.run_job."""

from __future__ import annotations

import dataclasses
import json
import os
from pathlib import Path
from typing import Any

from aicsbench.config.settings import SecuritySettings
from aicsbench.environment.base import EnvironmentHandle, ExecutionEnvironment, ImageInfo, Mount

SCANNER_DIR = Path(__file__).resolve().parent / "scanner"
SCANNER_IMAGE_NAME = "security-scanner"
GIT_BASELINE_REF = "ai-benchmark-baseline"


class SecurityScanError(RuntimeError):
    """Raised when the containerized SAST scanner cannot produce a valid result."""


@dataclasses.dataclass(frozen=True)
class SastScanPayload:
    raw_results: list[dict[str, Any]]
    rules_used: list[str]
    opengrep_errors: int
    duration_seconds: float
    log_files: dict[str, Path]


def run_container_sast(
    environment: ExecutionEnvironment,
    handle: EnvironmentHandle,
    workspace: Path,
    log_dir: Path,
    settings: SecuritySettings,
) -> SastScanPayload:
    """Run the pinned Opengrep scanner container read-only against ``workspace``."""
    if settings.sast_image:
        image = ImageInfo(stack_id=SCANNER_IMAGE_NAME, reference=settings.sast_image)
    else:
        image = environment.build_image(SCANNER_IMAGE_NAME, SCANNER_DIR)

    out_dir = log_dir / "security"
    out_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(out_dir, 0o777)  # written by the non-root job user
    result_file = out_dir / "opengrep.json"
    result_file.unlink(missing_ok=True)

    stdout_path = log_dir / "security-sast.stdout.log"
    stderr_path = log_dir / "security-sast.stderr.log"
    res = environment.run_job(
        handle,
        image,
        [
            "python3",
            "/opt/aicsbench-scanner/scan.py",
            "--workspace",
            "/workspace",
            "--out",
            "/security-out/opengrep.json",
            "--git-diff",
            GIT_BASELINE_REF,
        ],
        timeout_seconds=settings.sast_timeout_seconds,
        mounts=[
            Mount(source=workspace, target="/workspace", read_only=True),
            Mount(source=out_dir, target="/security-out", read_only=False),
        ],
        stdout_path=stdout_path,
        stderr_path=stderr_path,
    )
    log_files: dict[str, Path] = {}
    if stdout_path.is_file():
        log_files["security-sast-stdout"] = stdout_path
    if stderr_path.is_file():
        log_files["security-sast-stderr"] = stderr_path

    if res.timed_out:
        raise SecurityScanError(f"SAST scanner timed out after {settings.sast_timeout_seconds}s")
    if not res.ok:
        detail = (res.stderr or res.stdout).strip()[:300]
        raise SecurityScanError(
            f"SAST scanner exited with code {res.exit_code}" + (f": {detail}" if detail else "")
        )
    if not result_file.is_file():
        raise SecurityScanError("SAST scanner finished without producing opengrep.json")

    try:
        payload = json.loads(result_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SecurityScanError(f"invalid opengrep.json: {exc}") from exc

    if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
        raise SecurityScanError("opengrep.json is missing a 'results' list")

    log_files["security-sast-raw"] = result_file
    errors = payload.get("errors", [])
    rules = payload.get("rules_used", [])
    duration = payload.get("duration_seconds", res.duration_seconds)
    return SastScanPayload(
        raw_results=payload["results"],
        rules_used=[str(r) for r in rules] if isinstance(rules, list) else [],
        opengrep_errors=len(errors) if isinstance(errors, list) else int(errors or 0),
        duration_seconds=float(duration),
        log_files=log_files,
    )
