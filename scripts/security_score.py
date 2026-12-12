#!/usr/bin/env python3
"""Standalone CLI wrapper over :mod:`aicsbench.security.scoring`.

Prefer ``aicsbench security-score`` for standard single-target scans. This script
additionally supports ``--per-file`` batch summaries and ``--json-out``.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

from aicsbench.security.scoring import (
    BUNDLED_BASELINE_RULES,
    SastProfile,
    discover_scan_files,
    format_report_text,
    scan_local,
)


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="AICSbench security scorer (Runtime DAST + Static Opengrep SAST)."
    )
    parser.add_argument("target", type=Path, help="File or directory to scan.")
    parser.add_argument(
        "--opengrep",
        default=shutil.which("opengrep") or "opengrep",
        help="Path to the opengrep binary (default: search PATH).",
    )
    parser.add_argument(
        "--rules-dir",
        type=Path,
        default=None,
        help="Path to local opengrep-rules checkout (optional).",
    )
    parser.add_argument(
        "--baseline-rules",
        type=Path,
        default=BUNDLED_BASELINE_RULES,
        help="Path to AICSbench balanced baseline rules YAML.",
    )
    parser.add_argument(
        "--no-baseline-rules",
        action="store_true",
        help="Disable the bundled AICSbench baseline rules YAML.",
    )
    parser.add_argument(
        "--git-diff",
        default=None,
        metavar="BASE_REF",
        help="Only scan files added/modified since git ref (e.g. ai-benchmark-baseline).",
    )
    parser.add_argument(
        "--junit",
        type=Path,
        default=None,
        help="Path to acceptance junit.xml to include Runtime DAST scoring and gating.",
    )
    parser.add_argument(
        "--sast-profile",
        choices=("high-precision", "full"),
        default="high-precision",
        help="SAST rule profile: 'high-precision' excludes REST-API false positives (default).",
    )
    parser.add_argument(
        "--per-file",
        action="store_true",
        help="Score each file under target independently and print a summary table.",
    )
    parser.add_argument(
        "--json-out",
        type=Path,
        default=None,
        help="Write full structured JSON report to this path.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])
    if not args.target.exists():
        print(f"error: target not found: {args.target}", file=sys.stderr)
        return 2
    if args.junit is not None and not args.junit.is_file():
        print(f"error: junit file not found: {args.junit}", file=sys.stderr)
        return 2
    if args.per_file and args.junit is not None:
        print(
            "error: --per-file cannot be combined with --junit; omit --per-file to score with DAST",
            file=sys.stderr,
        )
        return 2
    baseline = None if args.no_baseline_rules else args.baseline_rules
    profile: SastProfile = "full" if args.sast_profile == "full" else "high-precision"

    if args.per_file and args.target.is_dir():
        files = discover_scan_files(args.target, args.git_diff)
        reports = [
            scan_local(
                f,
                opengrep_bin=args.opengrep,
                rules_dir=args.rules_dir,
                baseline_rules=baseline,
                sast_profile=profile,
            )
            for f in files
        ]
        header = (
            f"{'File':<24} {'Score':>7} {'Grade':>6} {'Crit':>5} {'High':>5}"
            f" {'Med':>5} {'Low':>5} {'Dedup':>9} {'Time':>6}"
        )
        print(header)
        print("-" * 80)
        for r in reports:
            c = r.counts_by_tier
            dedup_str = f"{r.unique_findings_count}/{r.security_findings_before_dedup}"
            score_str = f"{r.score:>4}/100" if r.score is not None else "    n/a"
            grade_str = r.grade or "-"
            print(
                f"{Path(r.target).name:<24} {score_str} {grade_str:>6}"
                f" {c['critical']:>5} {c['high']:>5} {c['medium']:>5} {c['low']:>5}"
                f" {dedup_str:>9} {r.duration_seconds:>5.2f}s"
            )
        print()
        for r in reports:
            print(format_report_text(r))
            print()
        if args.json_out:
            args.json_out.write_text(
                json.dumps([r.to_dict() for r in reports], indent=2) + "\n", encoding="utf-8"
            )
        return 0

    report = scan_local(
        args.target,
        opengrep_bin=args.opengrep,
        rules_dir=args.rules_dir,
        baseline_rules=baseline,
        git_diff_base=args.git_diff,
        junit_path=args.junit,
        sast_profile=profile,
    )
    print(format_report_text(report))
    if args.json_out:
        args.json_out.write_text(json.dumps(report.to_dict(), indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
