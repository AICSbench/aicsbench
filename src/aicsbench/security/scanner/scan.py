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
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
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

TEST_DIRS = frozenset(
    {
        "test",
        "tests",
        "__tests__",
        "spec",
        "specs",
        "testdata",
        "fixtures",
        "__fixtures__",
    }
)

_BATCH_SIZE = 300
_CWE_798_RE = re.compile(r"\bCWE-798\b", re.IGNORECASE)
_JS_TS_TEST_RE = re.compile(r"\.(test|spec)\.(js|mjs|cjs|jsx|ts|tsx)$", re.IGNORECASE)


def is_test_path(path: str | Path) -> bool:
    """Return True for agent-written unit/integration test files and directories."""
    p = Path(path)
    parts = [part for part in p.parts if part not in ("", ".")]
    if any(part.lower() in TEST_DIRS for part in parts[:-1]):
        return True
    name = p.name
    lower_name = name.lower()
    suffix = p.suffix.lower()
    stem = p.stem
    if lower_name == "conftest.py":
        return True
    if suffix == ".py" and (lower_name.startswith("test_") or stem.lower().endswith("_test")):
        return True
    if suffix in {".go", ".rb", ".php", ".rs"} and stem.lower().endswith("_test"):
        return True
    if suffix == ".rb" and stem.lower().endswith("_spec"):
        return True
    if _JS_TS_TEST_RE.search(name):
        return True
    return suffix in {".php", ".java", ".cs"} and (
        stem.endswith("Test")
        or stem.endswith("Tests")
        or (suffix == ".java" and stem.endswith("IT"))
    )


def _git_cmd(workspace: Path, *args: str) -> list[str]:
    return [
        "git",
        "-c",
        f"safe.directory={workspace.resolve()}",
        "-C",
        str(workspace),
        *args,
    ]


def _discover_git_diff_paths(
    workspace: Path, git_diff_base: str, git_head_ref: str = "HEAD"
) -> list[str] | None:
    proc = subprocess.run(
        _git_cmd(
            workspace,
            "diff",
            "--name-only",
            "-z",
            "--diff-filter=ACMR",
            git_diff_base,
            git_head_ref,
        ),
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        return None
    return [os.fsdecode(name) for name in proc.stdout.split(b"\0") if name]


def materialize_git_diff(
    workspace: Path,
    git_diff_base: str,
    git_head_ref: str,
    dest_root: Path,
) -> list[Path] | None:
    """Materialize blobs added/modified between ``git_diff_base`` and ``git_head_ref``.

    Reads directly from Git objects rather than the live workspace so runtime
    side-effects after snapshotting cannot alter what SAST scans. Returns
    ``None`` if Git diff/tree inspection fails (caller may fall back to walking).
    """
    changed = _discover_git_diff_paths(workspace, git_diff_base, git_head_ref)
    if changed is None:
        return None
    changed = [name for name in changed if not is_test_path(name)]
    if not changed:
        return []

    wanted = set(changed)
    tree_proc = subprocess.run(
        _git_cmd(workspace, "ls-tree", "-z", "-r", git_head_ref),
        capture_output=True,
        check=False,
    )
    if tree_proc.returncode != 0:
        return None

    blobs: list[tuple[str, str]] = []
    for entry in tree_proc.stdout.split(b"\0"):
        if not entry:
            continue
        meta_bytes, sep, path_bytes = entry.partition(b"\t")
        if not sep:
            continue
        parts = meta_bytes.decode("ascii", errors="replace").split()
        if len(parts) < 3:
            continue
        mode, obj_type, blob_sha = parts[0], parts[1], parts[2]
        if obj_type != "blob" or mode not in ("100644", "100755"):
            continue
        rel_path = path_bytes.decode("utf-8", errors="surrogateescape")
        if rel_path in wanted:
            blobs.append((blob_sha, rel_path))

    if not blobs:
        return []

    batch_input = b"".join(f"{sha}\n".encode("ascii") for sha, _ in blobs)
    cat_proc = subprocess.run(
        _git_cmd(workspace, "cat-file", "--batch"),
        input=batch_input,
        capture_output=True,
        check=False,
    )
    if cat_proc.returncode != 0:
        return None

    dest_resolved = dest_root.resolve()
    stream = io.BytesIO(cat_proc.stdout)
    materialized: list[Path] = []
    for _sha, rel_path in blobs:
        header = stream.readline()
        if not header:
            return None
        header_parts = header.decode("ascii", errors="replace").strip().split()
        if len(header_parts) < 3 or header_parts[1] != "blob":
            continue
        size = int(header_parts[2])
        content = stream.read(size)
        stream.read(1)  # trailing LF emitted by git cat-file --batch
        out_file = dest_root / rel_path
        resolved_out = out_file.resolve()
        if not resolved_out.is_relative_to(dest_resolved):
            continue
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_bytes(content)
        materialized.append(out_file)
    return sorted(materialized)


def discover_files(
    workspace: Path, git_diff_base: str | None, git_head_ref: str = "HEAD"
) -> list[Path]:
    if git_diff_base:
        changed = _discover_git_diff_paths(workspace, git_diff_base, git_head_ref)
        if changed is not None:
            return [
                p
                for name in changed
                if not is_test_path(name) and (p := workspace / name).is_file()
            ]

    found: list[Path] = []
    for path in workspace.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(workspace)
        if any(part in IGNORED_DIRS for part in rel.parts):
            continue
        if is_test_path(rel):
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


def _is_secret_rule(check_id: str, meta: dict[str, Any]) -> bool:
    lower_id = check_id.lower()
    if lower_id.startswith("aicsbench."):
        return False
    category = str(meta.get("category", "")).lower()
    if (
        category == "secrets"
        or "secret" in category
        or ".secrets." in lower_id
        or "check-rails-secret-yaml" in lower_id
    ):
        return True
    raw_cwe = meta.get("cwe")
    cwes = raw_cwe if isinstance(raw_cwe, list) else ([raw_cwe] if isinstance(raw_cwe, str) else [])
    return any(_CWE_798_RE.search(str(c)) for c in cwes)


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
    check_id = str(item.get("check_id", ""))
    short_rule = check_id.split(".")[-1] or "unknown"
    if _is_secret_rule(check_id, meta):
        message = f"Potential hardcoded secret detected ({short_rule}); message redacted"
    else:
        message = str(extra.get("message", ""))
    return {
        "check_id": check_id,
        "path": rel_path,
        "start": item.get("start", {}),
        "end": item.get("end", {}),
        "extra": {
            "severity": extra.get("severity", "INFO"),
            "message": message,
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
    parser.add_argument("--git-head", default="HEAD")
    parser.add_argument("--opengrep", default="/usr/local/bin/opengrep")
    parser.add_argument("--rules-dir", type=Path, default=Path("/opt/opengrep-rules"))
    parser.add_argument(
        "--baseline-rules", type=Path, default=Path("/opt/aicsbench-rules/aicsbench-baseline.yaml")
    )
    args = parser.parse_args(argv)

    workspace: Path = args.workspace
    out_path: Path = args.out
    with contextlib.ExitStack() as stack:
        scan_root = workspace
        files: list[Path] | None = None
        if args.git_diff:
            tmpdir = Path(
                stack.enter_context(tempfile.TemporaryDirectory(prefix="aicsbench-sast-"))
            )
            files = materialize_git_diff(workspace, args.git_diff, args.git_head, tmpdir)
            if files is not None:
                scan_root = tmpdir
        if files is None:
            files = discover_files(workspace, None)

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
            cmd.append("--")
            cmd.extend(str(f) for f in batch)
            proc = subprocess.run(cmd, capture_output=True, check=False)
            if proc.returncode not in (0, 1):
                err = proc.stderr.decode("utf-8", errors="replace").strip()[:500]
                print(
                    f"opengrep exited with code {proc.returncode}: {err}",
                    file=sys.stderr,
                )
                return 1
            payload = json.loads(proc.stdout.decode("utf-8", errors="surrogateescape"))
            for item in payload.get("results", []):
                if isinstance(item, dict):
                    all_results.append(sanitize_result(item, scan_root))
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
            errors="replace",
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
