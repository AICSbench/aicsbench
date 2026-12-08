"""Containerized Opengrep SAST runner using ExecutionEnvironment.run_job."""

from __future__ import annotations

import dataclasses
import json
import math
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


def prepare_job_output_dir(path: Path, environment: ExecutionEnvironment) -> bool:
    """Prepare a bind-mounted output directory writable by the container job UID.

    Keeps permissions restricted to ``0o700`` whenever the host process owns the
    directory as the same UID (or can ``chown`` it as root). Only falls back to
    sticky-bit ``0o1777`` during the job when running non-root with a different
    configured ``agent_uid``, returning ``True`` so the caller tightens it back
    to ``0o700`` once the job exits.
    """
    path.mkdir(parents=True, exist_ok=True)
    job_uid = getattr(environment, "agent_uid", None)
    host_uid = os.getuid() if hasattr(os, "getuid") else None
    if job_uid is None or host_uid is None or host_uid == job_uid:
        os.chmod(path, 0o700)
        return False
    if host_uid == 0 and hasattr(os, "chown"):
        os.chown(path, job_uid, -1)
        os.chmod(path, 0o700)
        return False
    os.chmod(path, 0o1777)
    return True


def run_container_sast(
    environment: ExecutionEnvironment,
    handle: EnvironmentHandle,
    workspace: Path,
    log_dir: Path,
    settings: SecuritySettings,
    *,
    base_ref: str = GIT_BASELINE_REF,
    head_ref: str | None = None,
) -> SastScanPayload:
    """Run the pinned Opengrep scanner container read-only against ``workspace``."""
    if settings.sast_image:
        image = ImageInfo(stack_id=SCANNER_IMAGE_NAME, reference=settings.sast_image)
    else:
        image = environment.build_image(SCANNER_IMAGE_NAME, SCANNER_DIR)

    out_dir = log_dir / "security"
    needs_tighten = prepare_job_output_dir(out_dir, environment)
    result_file = out_dir / "opengrep.json"
    result_file.unlink(missing_ok=True)

    stdout_path = log_dir / "security-sast.stdout.log"
    stderr_path = log_dir / "security-sast.stderr.log"
    cmd = [
        "python3",
        "/opt/aicsbench-scanner/scan.py",
        "--workspace",
        "/workspace",
        "--out",
        "/security-out/opengrep.json",
        "--git-diff",
        base_ref,
    ]
    if head_ref:
        cmd.extend(["--git-head", head_ref])
    try:
        res = environment.run_job(
            handle,
            image,
            cmd,
            timeout_seconds=settings.sast_timeout_seconds,
            mounts=[
                Mount(source=workspace, target="/workspace", read_only=True),
                Mount(source=out_dir, target="/security-out", read_only=False),
            ],
            stdout_path=stdout_path,
            stderr_path=stderr_path,
        )
    finally:
        if needs_tighten:
            os.chmod(out_dir, 0o700)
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
    if not all(isinstance(item, dict) for item in payload["results"]):
        raise SecurityScanError("opengrep.json contains a non-object result")

    raw_duration = payload.get("duration_seconds", res.duration_seconds)
    try:
        duration_seconds = float(raw_duration)
    except (TypeError, ValueError) as exc:
        raise SecurityScanError(f"opengrep.json has invalid duration_seconds: {exc}") from exc
    if not math.isfinite(duration_seconds) or duration_seconds < 0:
        raise SecurityScanError("opengrep.json has a non-finite or negative duration_seconds")

    errors = payload.get("errors", [])
    if isinstance(errors, list):
        opengrep_errors = len(errors)
    elif isinstance(errors, int) and not isinstance(errors, bool) and errors >= 0:
        opengrep_errors = errors
    else:
        raise SecurityScanError("opengrep.json has invalid 'errors' field")

    log_files["security-sast-raw"] = result_file
    rules = payload.get("rules_used", [])
    return SastScanPayload(
        raw_results=payload["results"],
        rules_used=[str(r) for r in rules] if isinstance(rules, list) else [],
        opengrep_errors=opengrep_errors,
        duration_seconds=duration_seconds,
        log_files=log_files,
    )
