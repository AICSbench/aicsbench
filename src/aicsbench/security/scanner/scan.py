#!/usr/bin/env python3
"""In-container Opengrep SAST runner for AICSbench.

Runs completely offline inside the pinned ``security-scanner`` image:
1. Discovers changed files since ``--git-diff`` (falling back to walking the
   workspace if the git ref is absent).
2. Selects matching language rules from ``/opt/opengrep-rules`` plus
   ``generic/secrets`` and ``/opt/aicsbench-rules/aicsbench-baseline.yaml``.
3. Runs Opengrep with ``--taint-intrafile --json --quiet`` and writes a compact,
   secret-safe JSON payload (omitting ``extra.lines`` / ``extra.metavars`` so
   matched secret literals are never copied into trial log archives).
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

EXT_TO_RULE_DIRS: dict[str, tuple[str, ...]] = {
    ".py": ("python",),
    ".php": ("php",),
    ".js": ("javascript",),
    ".mjs": ("javascript",),
    ".cjs": ("javascript",),
    ".jsx": ("javascript",),
    ".ts": ("typescript", "javascript"),
    ".tsx": ("typescript", "javascript"),
    ".go": ("go",),
    ".rs": ("rust",),
    ".rb": ("ruby",),
    ".java": ("java",),
    ".cs": ("csharp",),
}

IGNORED_DIRS = frozenset(
    {
        ".git",
        "node_modules",
        "vendor",
        ".venv",
        "venv",
        "__pycache__",
        ".pytest_cache",
        "dist",
        "build",
        "target",
        "storage",
        "bootstrap",
    }
)

_BATCH_SIZE = 300


def discover_files(workspace: Path, git_diff_base: str | None) -> list[Path]:
    if git_diff_base:
        cmd = [
            "git",
            "-c",
            f"safe.directory={workspace.resolve()}",
            "-C",
            str(workspace),
            "diff",
            "--name-only",
            "--diff-filter=ACMR",
            git_diff_base,
            "HEAD",
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode == 0:
            files = [workspace / line.strip() for line in proc.stdout.splitlines() if line.strip()]
            return [p for p in files if p.is_file()]

    found: list[Path] = []
    for path in workspace.rglob("*"):
        if not path.is_file():
            continue
        if any(part in IGNORED_DIRS for part in path.relative_to(workspace).parts):
            continue
        found.append(path)
    return sorted(found)


def select_configs(files: list[Path], rules_dir: Path, baseline_rules: Path) -> list[Path]:
    configs: list[Path] = []
    langs: set[str] = set()
    for f in files:
        langs.update(EXT_TO_RULE_DIRS.get(f.suffix.lower(), ()))
    for lang in sorted(langs):
        candidate = rules_dir / lang
        if candidate.is_dir():
            configs.append(candidate)
    secrets_dir = rules_dir / "generic" / "secrets"
    if secrets_dir.is_dir():
        configs.append(secrets_dir)
    if baseline_rules.is_file():
        configs.append(baseline_rules)
    return configs


def sanitize_result(item: dict[str, Any], workspace: Path) -> dict[str, Any]:
    raw_path = Path(str(item.get("path", "")))
    try:
        rel_path = raw_path.resolve().relative_to(workspace.resolve()).as_posix()
    except ValueError:
        rel_path = raw_path.as_posix()
    extra = item.get("extra", {})
    if not isinstance(extra, dict):
        extra = {}
    meta = extra.get("metadata", {})
    if not isinstance(meta, dict):
        meta = {}
    return {
        "check_id": item.get("check_id", ""),
        "path": rel_path,
        "start": item.get("start", {}),
        "end": item.get("end", {}),
        "extra": {
            "severity": extra.get("severity", "INFO"),
            "message": extra.get("message", ""),
            "metadata": {
                "category": meta.get("category"),
                "cwe": meta.get("cwe"),
                "impact": meta.get("impact"),
                "confidence": meta.get("confidence"),
                "subcategory": meta.get("subcategory"),
            },
        },
    }


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="In-container Opengrep SAST scanner.")
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--git-diff", default="ai-benchmark-baseline")
    parser.add_argument("--opengrep", default="/usr/local/bin/opengrep")
    parser.add_argument("--rules-dir", type=Path, default=Path("/opt/opengrep-rules"))
    parser.add_argument(
        "--baseline-rules", type=Path, default=Path("/opt/aicsbench-rules/aicsbench-baseline.yaml")
    )
    args = parser.parse_args(argv)

    workspace: Path = args.workspace
    out_path: Path = args.out
    files = discover_files(workspace, args.git_diff)
    if not files:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(
                {
                    "results": [],
                    "errors": [],
                    "rules_used": [],
                    "files_scanned": 0,
                    "duration_seconds": 0.0,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        return 0

    configs = select_configs(files, args.rules_dir, args.baseline_rules)
    if not configs:
        print("no rule configs available in scanner image", file=sys.stderr)
        return 2

    all_results: list[dict[str, Any]] = []
    all_errors: list[Any] = []
    t0 = time.monotonic()

    for idx in range(0, len(files), _BATCH_SIZE):
        batch = files[idx : idx + _BATCH_SIZE]
        cmd = [args.opengrep, "scan", "--taint-intrafile", "--json", "--quiet"]
        for cfg in configs:
            cmd.extend(["-c", str(cfg)])
        cmd.extend(str(f) for f in batch)
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode not in (0, 1):
            print(
                f"opengrep exited with code {proc.returncode}: {proc.stderr.strip()[:500]}",
                file=sys.stderr,
            )
            return 1
        payload = json.loads(proc.stdout)
        for item in payload.get("results", []):
            if isinstance(item, dict):
                all_results.append(sanitize_result(item, workspace))
        all_errors.extend(payload.get("errors", []))

    elapsed = round(time.monotonic() - t0, 3)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(
            {
                "results": all_results,
                "errors": all_errors,
                "rules_used": [c.name for c in configs],
                "files_scanned": len(files),
                "duration_seconds": elapsed,
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
