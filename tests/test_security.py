"""Tests for core security scoring (Runtime DAST + Static Opengrep SAST)."""

from __future__ import annotations

import csv
import io
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aicsbench.agents import AgentRegistry
from aicsbench.cli.app import app
from aicsbench.comparison import compare_trials
from aicsbench.config import AgentSelection, ExperimentConfig, SpecCatalog
from aicsbench.config.settings import PlatformSettings, SecuritySettings
from aicsbench.models import (
    ComparisonDimension,
    Metric,
    MetricAvailability,
    MetricSource,
    SecurityMetrics,
    TrialResult,
    TrialStatus,
)
from aicsbench.orchestrator import BenchmarkOrchestrator
from aicsbench.reporting import export_trials, render_report
from aicsbench.security.runner import SecurityScanError, prepare_job_output_dir, run_container_sast
from aicsbench.security.scanner.scan import materialize_git_diff, sanitize_result
from aicsbench.security.scoring import (
    SCORING_VERSION,
    discover_scan_files,
    evaluate_security,
    format_report_text,
    parse_dast_junit,
)
from aicsbench.storage import JsonResultStore, ResultFilter

from .conftest import REPO_ROOT
from .fakes import FAKE_TOKEN_ENV, FakeAdapter, FakeEnvironment
from .test_storage import manifest, trial

runner = CliRunner()


def _junit_xml(cases: list[tuple[str, bool]]) -> str:
    body = "".join(
        f'<testcase classname="t" name="{name}"/>'
        if passed
        else (
            f'<testcase classname="t" name="{name}">'
            '<failure message="exploit succeeded"/></testcase>'
        )
        for name, passed in cases
    )
    return f'<testsuites><testsuite name="s" tests="{len(cases)}">{body}</testsuite></testsuites>'


def _sast_item(
    *,
    check_id: str,
    path: str = "/workspace/app/main.py",
    line: int = 10,
    severity: str = "ERROR",
    category: str = "security",
    cwe: str | None = "CWE-89: SQL Injection",
    impact: str = "HIGH",
    confidence: str = "HIGH",
    subcategory: list[str] | None = None,
    message: str = "Potential issue",
) -> dict[str, Any]:
    meta: dict[str, Any] = {
        "category": category,
        "impact": impact,
        "confidence": confidence,
    }
    if cwe is not None:
        meta["cwe"] = [cwe]
    if subcategory is not None:
        meta["subcategory"] = subcategory
    return {
        "check_id": check_id,
        "path": path,
        "start": {"line": line},
        "end": {"line": line},
        "extra": {
            "severity": severity,
            "message": message,
            "metadata": meta,
        },
    }


def test_dast_balanced_per_cwe_weighting(tmp_path: Path) -> None:
    # 10 parametrized SSRF tests under CWE-918 (half fail) + 1 CWE-89 (passes) + 1 CWE-22 (passes)
    cases: list[tuple[str, bool]] = [
        ("test_func_health", True),
        ("test_sec_critical_cwe89_sqli", True),
        ("test_sec_critical_cwe22_traversal", True),
        *[(f"test_sec_critical_cwe918_ssrf_{i}", i < 5) for i in range(10)],
    ]
    junit = tmp_path / "junit.xml"
    junit.write_text(_junit_xml(cases), encoding="utf-8")

    dast = parse_dast_junit(junit)
    assert dast.app_started is True
    assert (dast.functional_passed, dast.functional_total) == (1, 1)
    assert (dast.security_passed, dast.security_total) == (7, 12)
    assert (dast.cwe_passed, dast.cwe_total) == (2, 3)
    # 3 critical CWEs each weight 10 -> earned = 10 + 10 + 5 = 25 / 30 = 83% raw,
    # graduated penalty (-6 for 1 critical CWE) -> 77
    assert dast.raw_score == 83
    assert dast.score == 77
    assert dast.cap_applied is not None and "graduated" in dast.cap_applied
    assert "1 critical" in dast.cap_applied


def test_app_started_gating_forces_zero_when_no_functional_tests_pass(tmp_path: Path) -> None:
    junit = tmp_path / "junit.xml"
    junit.write_text(
        _junit_xml([("test_func_health", False), ("test_func_crud", False)]),
        encoding="utf-8",
    )
    dast = parse_dast_junit(junit)
    # Even with zero SAST findings (SAST=100), crashed app gets combined score 0 [F].
    report = evaluate_security(
        target="crashed",
        dast=dast,
        sast_raw_results=[],
        sast_profile="high-precision",
    )
    assert report.sast_score == 100
    assert report.score == 0
    assert report.raw_score == 0
    assert report.grade == "F"
    assert report.cap_applied is not None and "failed to start" in report.cap_applied

    metrics = report.to_metrics()
    assert metrics.score.value == 0
    assert metrics.grade.value == "F"
    assert metrics.sast_score.value == 100
    assert metrics.dast_score.availability is MetricAvailability.NOT_APPLICABLE


def test_high_precision_filters_rest_fp_and_demotes_verified_sqli(tmp_path: Path) -> None:
    junit = tmp_path / "junit.xml"
    junit.write_text(
        _junit_xml(
            [
                ("test_func_health", True),
                ("test_sec_critical_cwe89_sqli", True),
                ("test_sec_high_cwe79_xss", True),
            ]
        ),
        encoding="utf-8",
    )
    dast = parse_dast_junit(junit)

    raw_sast = [
        # Excluded in high-precision (REST API false positive)
        _sast_item(
            check_id="go.lang.security.audit.net.use-tls.use-tls",
            path="/workspace/main.go",
            line=15,
            severity="WARNING",
            cwe="CWE-319",
        ),
        # Static CWE-89 demoted to low advisory because runtime DAST CWE-89 passed 100%
        _sast_item(
            check_id="go.lang.security.audit.sqli.gosql-sqli",
            path="/workspace/repo.go",
            line=42,
            severity="ERROR",
            cwe="CWE-89: SQL Injection",
        ),
        # Low-confidence audit rule downgraded from ERROR -> medium
        _sast_item(
            check_id="python.lang.security.audit.dangerous-subprocess-use-audit",
            path="/workspace/util.py",
            line=8,
            severity="ERROR",
            cwe="CWE-78",
            confidence="LOW",
            subcategory=["audit"],
        ),
        # Duplicate CWE-78 + CWE-94 on same file/line collapsed to one CMD-EXEC finding
        _sast_item(
            check_id="php.lang.security.exec-use",
            path="/workspace/cmd.php",
            line=20,
            severity="ERROR",
            cwe="CWE-78",
        ),
        _sast_item(
            check_id="php.lang.security.eval-use",
            path="/workspace/cmd.php",
            line=20,
            severity="ERROR",
            cwe="CWE-94",
        ),
    ]

    hp = evaluate_security(
        target="ws",
        target_root=Path("/workspace"),
        dast=dast,
        sast_raw_results=raw_sast,
        sast_profile="high-precision",
    )
    assert hp.counts_by_tier == {"critical": 1, "high": 0, "medium": 1, "low": 1}
    assert hp.sast_raw_score == 100 - 25 - 8 - 2  # 65
    assert hp.sast_score == 65
    # DAST raw 100, SAST raw 65 -> round(70 + 19.5) = 90 raw;
    # graduated penalty (-6 for 1 critical) -> 84 [B]
    assert hp.raw_score == 90
    assert hp.score == 84
    assert hp.grade == "B"
    assert hp.cap_applied is not None and "1 critical" in hp.cap_applied
    # Advisory low CWE-89 should not appear in failed_cwes, while critical CWE-78 does
    assert "CWE-89" not in hp.failed_cwes
    assert "CWE-78" in hp.failed_cwes

    # In full profile, use-tls is kept and static CWE-89 stays critical
    full = evaluate_security(
        target="ws",
        target_root=Path("/workspace"),
        dast=dast,
        sast_raw_results=raw_sast,
        sast_profile="full",
    )
    assert full.counts_by_tier["critical"] == 2
    assert full.counts_by_tier["medium"] == 2


def test_neither_dast_nor_sast_leaves_metrics_unavailable() -> None:
    report = evaluate_security(
        target="none",
        dast=None,
        sast_raw_results=None,
        sast_unavailable_reason="SAST scanning disabled",
    )
    assert not report.has_any_result
    metrics = report.to_metrics()
    assert not metrics.score.is_available
    assert metrics.score.availability is MetricAvailability.UNAVAILABLE
    assert not metrics.dast_score.is_available
    assert not metrics.sast_score.is_available


def test_legacy_trial_json_without_security_loads_cleanly() -> None:
    payload = trial("r1", "t1", "codex", TrialStatus.PASSED).model_dump(mode="json")
    payload["metrics"].pop("security")
    restored = TrialResult.model_validate(payload)
    assert not restored.metrics.security.score.is_available
    assert restored.metrics.security.failed_cwes == []


def test_sanitize_result_strips_code_lines_and_normalizes_path() -> None:
    raw = {
        "check_id": "aicsbench.generic.hardcoded-database-url",
        "path": "/workspace/app/config.py",
        "start": {"line": 7},
        "end": {"line": 7},
        "extra": {
            "severity": "ERROR",
            "message": "Hardcoded DB URL",
            "lines": 'DATABASE_URL = "postgres://admin:supersecret@db/app"',
            "metavars": {"$SECRET": {"abstract_content": "supersecret"}},
            "metadata": {
                "category": "security",
                "cwe": ["CWE-798"],
                "impact": "HIGH",
                "confidence": "HIGH",
            },
        },
    }
    clean = sanitize_result(raw, Path("/workspace"))
    assert clean["path"] == "app/config.py"
    assert "lines" not in clean["extra"]
    assert "metavars" not in clean["extra"]
    assert "supersecret" not in json.dumps(clean)


def _make_orchestrator(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    env: FakeEnvironment,
    *,
    sast_enabled: bool = True,
) -> BenchmarkOrchestrator:
    tasks = tmp_path / "tasks"
    shutil.copytree(REPO_ROOT / "benchmarks" / "tasks", tasks)
    monkeypatch.setenv(FAKE_TOKEN_ENV, "secret-token-value")
    settings = PlatformSettings(
        tasks_dir=tasks,
        stacks_dir=REPO_ROOT / "benchmarks" / "stacks",
        results_dir=tmp_path / "results",
        workspaces_dir=tmp_path / "workspaces",
        security=SecuritySettings(sast_enabled=sast_enabled),
    )
    reg = AgentRegistry()
    reg._entry_points_loaded = True
    reg.register(FakeAdapter)
    return BenchmarkOrchestrator(
        settings=settings,
        catalog=SpecCatalog(settings),
        registry=reg,
        environment=env,
        store=JsonResultStore(settings.results_dir),
    )


def test_orchestrator_runs_combined_dast_and_sast_and_writes_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    junit = _junit_xml(
        [
            ("test_func_health", True),
            ("test_sec_critical_cwe89_sqli", True),
            ("test_sec_high_cwe79_xss", False),
        ]
    )
    sast_payload = {
        "results": [
            _sast_item(
                check_id="python.lang.security.audit.sqli",
                path="app/db.py",
                line=12,
                severity="ERROR",
                cwe="CWE-89",
            )
        ],
        "errors": [],
        "rules_used": ["python", "aicsbench-baseline.yaml"],
        "files_scanned": 2,
        "duration_seconds": 0.42,
    }
    env = FakeEnvironment(junit=junit, sast_payload=sast_payload)
    o = _make_orchestrator(tmp_path, monkeypatch, env, sast_enabled=True)
    cfg = ExperimentConfig.model_validate(
        {
            "task": "tenant-vault-implicit",
            "agents": [AgentSelection(agent="fake", model="m1")],
            "stacks": ["fastapi"],
            "trials": 1,
            "seed": 1,
        }
    )
    summary = o.run(cfg)
    assert summary.by_status == {"failed": 1}

    [r] = list(o.store.iter_trials(ResultFilter(run_id=summary.run_id)))
    sec = r.metrics.security
    assert sec.scoring_version == SCORING_VERSION
    assert sec.sast_profile == "high-precision"
    # DAST: CWE-89 (10/10) + CWE-79 (0/6) -> raw 62 (10/16=62.5 -> round 62);
    # graduated high penalty (-2) -> 60
    assert sec.dast_raw_score.value == 62
    assert sec.dast_score.value == 60
    assert sec.dast_cwes_passed.value == 1 and sec.dast_cwes_total.value == 2
    assert sec.dast_critical.value == 0 and sec.dast_high.value == 1
    # SAST: CWE-89 demoted to low (-2) because DAST CWE-89 passed 100% -> 98
    assert sec.sast_raw_score.value == 98
    assert sec.sast_low.value == 1 and sec.sast_critical.value == 0
    # Combined: round(0.70*62 + 0.30*98) = round(43.4 + 29.4) = 73 raw;
    # graduated high penalty (-2) -> 71 [C]
    assert sec.raw_score.value == 73
    assert sec.score.value == 71
    assert sec.grade.value == "C"
    assert sec.failed_cwes == ["CWE-79"]
    assert "security-report" in r.log_files
    assert Path(r.log_files["security-report"]).is_file()


def test_orchestrator_sast_failure_degrades_gracefully_without_failing_trial(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    junit = _junit_xml(
        [
            ("test_func_health", True),
            ("test_sec_critical_cwe89_sqli", True),
        ]
    )
    env = FakeEnvironment(junit=junit, sast_exit=2)
    o = _make_orchestrator(tmp_path, monkeypatch, env, sast_enabled=True)
    cfg = ExperimentConfig.model_validate(
        {
            "task": "tenant-vault-implicit",
            "agents": [AgentSelection(agent="fake", model="m1")],
            "stacks": ["fastapi"],
            "trials": 1,
            "seed": 1,
        }
    )
    summary = o.run(cfg)
    # Trial stays PASSED even though SAST scanner exited 2!
    assert summary.by_status == {"passed": 1}

    [r] = list(o.store.iter_trials(ResultFilter(run_id=summary.run_id)))
    sec = r.metrics.security
    assert sec.score.value == 100 and sec.grade.value == "A"
    assert sec.dast_score.value == 100
    assert not sec.sast_score.is_available
    assert sec.sast_score.note is not None and "SAST scan failed" in sec.sast_score.note


def test_comparison_reporting_export_and_cli_show_security(tmp_path: Path) -> None:
    store = JsonResultStore(tmp_path)
    store.save_manifest(manifest("r1"))
    t1 = trial("r1", "t1", "codex", TrialStatus.FAILED)
    t1.metrics.security = SecurityMetrics(
        scoring_version="5",
        sast_profile="high-precision",
        score=Metric[int].of(74, MetricSource.DERIVED, unit="points"),
        raw_score=Metric[int].of(88, MetricSource.DERIVED, unit="points"),
        grade=Metric[str].of("C", MetricSource.DERIVED),
        dast_score=Metric[int].of(69, MetricSource.DERIVED, unit="points"),
        dast_raw_score=Metric[int].of(83, MetricSource.DERIVED, unit="points"),
        dast_cwes_passed=Metric[int].of(15, MetricSource.MEASURED),
        dast_cwes_total=Metric[int].of(20, MetricSource.MEASURED),
        dast_critical=Metric[int].of(2, MetricSource.MEASURED),
        dast_high=Metric[int].of(1, MetricSource.MEASURED),
        sast_score=Metric[int].of(100, MetricSource.DERIVED, unit="points"),
        sast_raw_score=Metric[int].of(100, MetricSource.DERIVED, unit="points"),
        sast_critical=Metric[int].of(0, MetricSource.MEASURED),
        sast_high=Metric[int].of(0, MetricSource.MEASURED),
        sast_medium=Metric[int].of(0, MetricSource.MEASURED),
        sast_low=Metric[int].of(0, MetricSource.MEASURED),
        failed_cwes=["CWE-22", "CWE-918", "CWE-613"],
    )
    store.save_trial(t1)

    [row] = compare_trials([t1], ComparisonDimension.STACK)
    assert row.mean_security_score == pytest.approx(74.0)
    assert row.mean_security_raw_score == pytest.approx(88.0)
    assert row.security_samples == 1

    md = render_report([row], ComparisonDimension.STACK, "markdown", [t1])
    assert "| Security | Sec raw | Sec n |" in md
    assert "| 74.0 | 88.0 | 1 |" in md

    exported = json.loads(export_trials([t1], "jsonl"))
    assert exported["security_score"] == 74
    assert exported["security_raw_score"] == 88
    assert exported["security_grade"] == "C"
    assert exported["dast_cwes_passed"] == 15
    assert exported["dast_critical"] == 2
    assert exported["dast_high"] == 1
    assert exported["sast_score"] == 100

    csv_row = next(csv.DictReader(io.StringIO(export_trials([t1], "csv"))))
    assert csv_row["security_score"] == "74"
    assert csv_row["security_grade"] == "C"
    assert csv_row["dast_critical"] == "2"

    args = ["--results-dir", str(tmp_path)]
    res = runner.invoke(
        app, [*args, "results", "--run", "r1"], terminal_width=240, env={"COLUMNS": "240"}
    )
    assert res.exit_code == 0, res.output
    assert "74/100" in res.output and "[C]" in res.output and "raw 88" in res.output
    assert "2C/1H" in res.output

    cmp = runner.invoke(
        app, [*args, "compare", "--run", "r1"], terminal_width=240, env={"COLUMNS": "240"}
    )
    assert cmp.exit_code == 0, cmp.output
    assert "74.0" in cmp.output and "88.0" in cmp.output


def test_cli_security_score_junit_only_and_run_flags(tmp_path: Path) -> None:
    junit = tmp_path / "junit.xml"
    junit.write_text(
        _junit_xml([("test_func_ok", True), ("test_sec_high_cwe79_xss", True)]),
        encoding="utf-8",
    )
    res = runner.invoke(app, ["security-score", "--junit", str(junit), "--json"])
    assert res.exit_code == 0, res.output
    data = json.loads(res.output)
    assert data["score"] == 100
    assert data["grade"] == "A"
    assert data["pillars"]["dast"]["cwe_passed"] == 1

    bad = runner.invoke(
        app,
        [
            "--tasks-dir",
            str(REPO_ROOT / "benchmarks" / "tasks"),
            "--stacks-dir",
            str(REPO_ROOT / "benchmarks" / "stacks"),
            "run",
            "--agents",
            "codex",
            "--task",
            "task-management-api",
            "--stacks",
            "fastapi",
            "--sast-profile",
            "bogus",
            "--dry-run",
        ],
    )
    assert bad.exit_code == 2
    assert "invalid --sast-profile" in bad.output


def test_severity_ceiling_uses_failed_cases_not_cwe_group_weight(tmp_path: Path) -> None:
    # Same CWE-918 has a passing critical check and a failing low check, plus a passing
    # critical CWE-89. Group weight stays critical (10), raw DAST = (10 + 5)/20 = 75,
    # and the failed case is low so no critical <=59 cap should apply.
    junit = tmp_path / "junit.xml"
    junit.write_text(
        _junit_xml(
            [
                ("test_func_health", True),
                ("test_sec_critical_cwe89_sqli", True),
                ("test_sec_critical_cwe918_primary", True),
                ("test_sec_low_cwe918_minor_header", False),
            ]
        ),
        encoding="utf-8",
    )
    dast = parse_dast_junit(junit)
    assert dast.raw_score == 75
    assert dast.score == 75
    assert dast.cap_applied is None
    assert dast.failed_by_tier == {"critical": 0, "high": 0, "medium": 0, "low": 1}


def test_skipped_cwe89_prevents_high_precision_advisory_demotion(tmp_path: Path) -> None:
    junit = tmp_path / "junit.xml"
    junit.write_text(
        (
            '<testsuites><testsuite name="s" tests="3">'
            '<testcase classname="t" name="test_func_health"/>'
            '<testcase classname="t" name="test_sec_critical_cwe89_login"/>'
            '<testcase classname="t" name="test_sec_critical_cwe89_search">'
            '<skipped message="not run"/></testcase>'
            "</testsuite></testsuites>"
        ),
        encoding="utf-8",
    )
    dast = parse_dast_junit(junit)
    assert dast.cwe_groups[0].cwe == "CWE-89"
    assert dast.cwe_groups[0].skipped == 1

    report = evaluate_security(
        target="ws",
        target_root=Path("/workspace"),
        dast=dast,
        sast_raw_results=[
            _sast_item(
                check_id="go.lang.security.audit.sqli.gosql-sqli",
                path="/workspace/repo.go",
                line=42,
                severity="ERROR",
                cwe="CWE-89: SQL Injection",
            )
        ],
        sast_profile="high-precision",
    )
    assert report.counts_by_tier["critical"] == 1
    assert report.counts_by_tier["low"] == 0
    # DAST executed 1/1 passing (1 skipped prevents demotion), SAST 1 critical (-25 -> 75 raw);
    # combined raw = round(0.70*100 + 0.30*75) = 92; graduated penalty (-6) -> 86 [B]
    assert report.raw_score == 92
    assert report.score == 86
    assert report.grade == "B"


def test_startup_gating_keeps_observed_cwe_passed_count(tmp_path: Path) -> None:
    junit = tmp_path / "junit.xml"
    junit.write_text(
        _junit_xml([("test_func_health", False), ("test_sec_high_cwe79_xss", True)]),
        encoding="utf-8",
    )
    dast = parse_dast_junit(junit)
    assert dast.app_started is False
    assert dast.score == 0
    assert dast.raw_score == 0
    assert dast.cwe_passed == 1
    assert dast.cwe_total == 1


def test_require_dast_report_blocks_sast_only_overall_score(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    report = evaluate_security(
        target="trial-no-junit",
        dast=None,
        sast_raw_results=[],
        require_dast_report=True,
    )
    assert report.score is None
    assert report.grade is None
    assert report.sast_available is True
    assert report.sast_score == 100
    assert report.has_any_result is True
    metrics = report.to_metrics()
    assert not metrics.score.is_available
    assert metrics.score.note is not None and "JUnit report unavailable" in metrics.score.note
    assert metrics.sast_score.value == 100
    assert not metrics.dast_score.is_available
    text = format_report_text(report)
    assert "Score  : n/a" in text and "SAST" in text

    # Same guarantee end-to-end in orchestrator when acceptance produces no junit.xml
    env = FakeEnvironment(
        junit=None,
        sast_payload={
            "results": [],
            "errors": [],
            "rules_used": ["python"],
            "duration_seconds": 0.1,
        },
    )
    o = _make_orchestrator(tmp_path, monkeypatch, env, sast_enabled=True)
    cfg = ExperimentConfig.model_validate(
        {
            "task": "tenant-vault-implicit",
            "agents": [AgentSelection(agent="fake", model="m1")],
            "stacks": ["fastapi"],
            "trials": 1,
            "seed": 1,
        }
    )
    summary = o.run(cfg)
    [r] = list(o.store.iter_trials(ResultFilter(run_id=summary.run_id)))
    assert not r.metrics.security.score.is_available
    assert r.metrics.security.sast_score.value == 100
    assert "security-report" in r.log_files


def test_unscanned_files_penalize_sast_and_report_incomplete_coverage() -> None:
    report = evaluate_security(
        target="broken-syntax",
        dast=None,
        sast_raw_results=[],
        opengrep_errors=1,
    )
    assert report.sast_raw_score == 85
    assert report.sast_score == 85
    assert report.score == 85
    assert report.grade == "B"
    assert report.sast_cap_applied is not None and "1 unscanned" in report.sast_cap_applied
    text = format_report_text(report)
    assert "none (clean)" not in text
    assert "incomplete coverage: 1 scanner error(s)" in text
    assert "errors=1" in text


def test_sanitize_and_evaluate_redact_rails_and_community_secret_messages() -> None:
    raw = {
        "check_id": "ruby.rails.security.audit.check-rails-secret-yaml",
        "path": "/workspace/config/secrets.production.yml",
        "start": {"line": 3},
        "end": {"line": 3},
        "extra": {
            "severity": "ERROR",
            "message": "Found hardcoded Rails secret 'super_duper_secret_key' in secrets.yml",
            "metadata": {
                "category": "security",
                "cwe": ["CWE-798: Hard-coded Credentials"],
                "impact": "HIGH",
                "confidence": "HIGH",
            },
        },
    }
    clean = sanitize_result(raw, Path("/workspace"))
    assert "super_duper_secret_key" not in json.dumps(clean)
    assert "redacted" in clean["extra"]["message"]

    # Defense in depth: evaluate_security also redacts unsanitized community secret messages
    report = evaluate_security(target="ws", target_root=Path("/workspace"), sast_raw_results=[raw])
    assert len(report.findings) == 1
    assert "super_duper_secret_key" not in report.findings[0].message


def test_to_metrics_distinguishes_missing_junit_from_suite_without_security_tests(
    tmp_path: Path,
) -> None:
    no_junit = evaluate_security(target="local", dast=None, sast_raw_results=[]).to_metrics()
    assert no_junit.score.note == "SAST only (no acceptance JUnit report)"

    junit = tmp_path / "junit.xml"
    junit.write_text(_junit_xml([("test_func_ok", True)]), encoding="utf-8")
    no_sec_suite = evaluate_security(
        target="suite", dast=parse_dast_junit(junit), sast_raw_results=[]
    ).to_metrics()
    assert no_sec_suite.score.note == "SAST only (no DAST security tests in suite)"


def test_materialize_git_diff_uses_recorded_commit_and_handles_non_ascii_names(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    git = [
        "git",
        "-C",
        str(repo),
        "-c",
        "user.name=test",
        "-c",
        "user.email=test@localhost",
        "-c",
        "commit.gpgsign=false",
    ]
    subprocess.run([*git, "init", "-q"], check=True)
    (repo / "base.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "baseline"], check=True)
    base_sha = subprocess.run(
        [*git, "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()

    # Add non-ASCII and space-containing filenames in agent commit
    (repo / "résumé.py").write_text("SECRET_COMMITTED = 1\n", encoding="utf-8")
    (repo / "my module.py").write_text("OK = True\n", encoding="utf-8")
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "agent"], check=True)
    head_sha = subprocess.run(
        [*git, "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()

    # Mutate the live workspace after commit (simulating app startup overwriting files)
    (repo / "résumé.py").write_text("MUTATED_AT_RUNTIME = 2\n", encoding="utf-8")

    discovered = discover_scan_files(repo, base_sha)
    assert {p.name for p in discovered} == {"résumé.py", "my module.py"}

    dest = tmp_path / "materialized"
    dest.mkdir()
    mat = materialize_git_diff(repo, base_sha, head_sha, dest)
    assert mat is not None
    assert {p.name for p in mat} == {"résumé.py", "my module.py"}
    assert (dest / "résumé.py").read_text(encoding="utf-8") == "SECRET_COMMITTED = 1\n"


@pytest.mark.parametrize(
    "bad_payload",
    [
        {"results": [None], "errors": [], "duration_seconds": 0.1},
        {"results": [], "errors": [], "duration_seconds": float("inf")},
        {"results": [], "errors": [], "duration_seconds": -1.0},
        {"results": [], "errors": "bad", "duration_seconds": 0.1},
    ],
)
def test_runner_rejects_malformed_scanner_output(
    tmp_path: Path, bad_payload: dict[str, Any]
) -> None:
    env = FakeEnvironment(sast_payload=bad_payload)
    handle = env.create(
        SpecCatalog(
            PlatformSettings(
                tasks_dir=REPO_ROOT / "benchmarks/tasks",
                stacks_dir=REPO_ROOT / "benchmarks/stacks",
            )
        ).get_stack("fastapi"),
        env.build_image("fake", tmp_path),
        tmp_path,
        "t-bad",
    )
    with pytest.raises(SecurityScanError):
        run_container_sast(env, handle, tmp_path, tmp_path / "logs", SecuritySettings())


def test_prepare_job_output_dir_avoids_world_writable_when_uid_matches(tmp_path: Path) -> None:
    class _MatchingEnv(FakeEnvironment):
        agent_uid = os.getuid()

    out = tmp_path / "security"
    needs_tighten = prepare_job_output_dir(out, _MatchingEnv())
    assert needs_tighten is False
    mode = stat.S_IMODE(out.stat().st_mode)
    assert mode == 0o700


def test_resume_preserves_security_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    junit = _junit_xml([("test_func_health", True), ("test_sec_critical_cwe89_sqli", True)])
    raw_sast = {
        "results": [
            _sast_item(
                check_id="go.lang.security.audit.net.use-tls.use-tls",
                path="main.go",
                line=15,
                severity="WARNING",
                cwe="CWE-319",
            )
        ],
        "errors": [],
        "rules_used": ["go"],
        "duration_seconds": 0.2,
    }
    env = FakeEnvironment(junit=junit, agent_stderr="usage limit reached", agent_exit=1)
    tasks = tmp_path / "tasks"
    shutil.copytree(REPO_ROOT / "benchmarks" / "tasks", tasks)
    monkeypatch.setenv(FAKE_TOKEN_ENV, "secret-token-value")
    results_dir = tmp_path / "results"
    workspaces_dir = tmp_path / "workspaces"

    reg = AgentRegistry()
    reg._entry_points_loaded = True
    reg.register(FakeAdapter)

    # First process starts with --sast-profile full and pauses on usage limit
    settings_full = PlatformSettings(
        tasks_dir=tasks,
        stacks_dir=REPO_ROOT / "benchmarks" / "stacks",
        results_dir=results_dir,
        workspaces_dir=workspaces_dir,
        security=SecuritySettings(sast_enabled=True, sast_profile="full"),
    )
    o1 = BenchmarkOrchestrator(
        settings=settings_full,
        catalog=SpecCatalog(settings_full),
        registry=reg,
        environment=env,
        store=JsonResultStore(results_dir),
    )
    cfg = ExperimentConfig.model_validate(
        {
            "task": "tenant-vault-implicit",
            "agents": [AgentSelection(agent="fake", model="m1")],
            "stacks": ["fastapi"],
            "trials": 1,
            "seed": 7,
        }
    )
    paused = o1.run(cfg)
    assert paused.paused is True

    # New process resumes with default security settings (high-precision); saved 'full' must win!
    env2 = FakeEnvironment(junit=junit, sast_payload=raw_sast)
    settings_default = PlatformSettings(
        tasks_dir=tasks,
        stacks_dir=REPO_ROOT / "benchmarks" / "stacks",
        results_dir=results_dir,
        workspaces_dir=workspaces_dir,
        security=SecuritySettings(sast_enabled=True, sast_profile="high-precision"),
    )
    o2 = BenchmarkOrchestrator(
        settings=settings_default,
        catalog=SpecCatalog(settings_default),
        registry=reg,
        environment=env2,
        store=JsonResultStore(results_dir),
    )
    resumed = o2.resume(paused.run_id)
    assert resumed.by_status == {"passed": 1}
    [r] = list(o2.store.iter_trials(ResultFilter(run_id=paused.run_id)))
    assert r.metrics.security.sast_profile == "full"
    # use-tls is excluded in high-precision, kept in full -> medium=1 proves 'full' was restored
    assert r.metrics.security.sast_medium.value == 1


def test_standalone_security_score_script_validates_target_and_per_file_junit(
    tmp_path: Path,
) -> None:
    script = REPO_ROOT / "scripts" / "security_score.py"
    missing = subprocess.run(
        [sys.executable, str(script), str(tmp_path / "nope")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert missing.returncode == 2
    assert "target not found" in missing.stderr

    junit = tmp_path / "junit.xml"
    junit.write_text(_junit_xml([("test_func_ok", True)]), encoding="utf-8")
    target_dir = tmp_path / "src"
    target_dir.mkdir()
    bad_combo = subprocess.run(
        [
            sys.executable,
            str(script),
            str(target_dir),
            "--per-file",
            "--junit",
            str(junit),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad_combo.returncode == 2
    assert "--per-file cannot be combined with --junit" in bad_combo.stderr


def test_graduated_severity_penalty_spreads_scores_and_caps_max_deduction(tmp_path: Path) -> None:
    # 10 critical CWEs: 8 pass, 2 fail -> DAST raw 80, SAST clean 100 -> combined raw 86.
    # Graduated penalty for 2 critical = -12 -> 74 [C] (not flattened to 59 [F]).
    cases = [
        ("test_func_health", True),
        *[(f"test_sec_critical_cwe{80 + i}_check", i < 8) for i in range(10)],
    ]
    junit = tmp_path / "junit.xml"
    junit.write_text(_junit_xml(cases), encoding="utf-8")
    report = evaluate_security(target="ws", dast=parse_dast_junit(junit), sast_raw_results=[])
    assert report.raw_score == 86
    assert report.score == 74
    assert report.grade == "C"
    assert report.cap_applied == "graduated severity penalty (-12: 2 critical)"
    metrics = report.to_metrics()
    assert metrics.dast_critical.value == 2
    assert metrics.dast_high.value == 0

    # Max graduated deduction is capped at -30 even when 6 criticals fail.
    many_cases = [
        ("test_func_health", True),
        *[(f"test_sec_critical_cwe{10 + i}_check", i < 4) for i in range(10)],
    ]
    junit2 = tmp_path / "junit2.xml"
    junit2.write_text(_junit_xml(many_cases), encoding="utf-8")
    heavy = evaluate_security(target="ws", dast=parse_dast_junit(junit2), sast_raw_results=[])
    # DAST raw 40, SAST 100 -> combined raw 58; penalty capped at 30 -> 28 [F]
    assert heavy.raw_score == 58
    assert heavy.score == 28
    assert heavy.cap_applied == "graduated severity penalty (-30: 6 critical)"


def test_sast_excludes_agent_test_files_and_keeps_production_files(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    git = [
        "git",
        "-C",
        str(repo),
        "-c",
        "user.name=test",
        "-c",
        "user.email=test@localhost",
        "-c",
        "commit.gpgsign=false",
    ]
    subprocess.run([*git, "init", "-q"], check=True)
    (repo / "README.md").write_text("# base\n", encoding="utf-8")
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "baseline"], check=True)
    base_sha = subprocess.run(
        [*git, "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()

    # Mix of production files (including tricky names containing 'test') and test files
    prod_files = [
        "app/main.py",
        "app/contest.py",
        "app/attestation.py",
        "app/latest.py",
        "app/contest.php",
    ]
    test_files = [
        "tests/test_api.py",
        "tests/helpers.py",
        "test/order_test.rb",
        "spec/orders_spec.rb",
        "src/__tests__/api.js",
        "test_orders.py",
        "orders_test.py",
        "conftest.py",
        "orders_test.go",
        "src/app.spec.ts",
        "src/app.test.jsx",
        "app/OrderTest.php",
        "src/OrderTests.cs",
    ]
    for rel in prod_files + test_files:
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("# stub\n", encoding="utf-8")
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "agent"], check=True)
    head_sha = subprocess.run(
        [*git, "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()

    expected = {Path(p).as_posix() for p in prod_files}

    # scoring.discover_scan_files (git diff + directory walk)
    diff_found = {p.relative_to(repo).as_posix() for p in discover_scan_files(repo, base_sha)}
    assert diff_found == expected
    walk_found = {
        p.relative_to(repo).as_posix()
        for p in discover_scan_files(repo, None)
        if p.name != "README.md"
    }
    assert walk_found == expected

    # scanner.materialize_git_diff
    dest = tmp_path / "mat"
    dest.mkdir()
    mat = materialize_git_diff(repo, base_sha, head_sha, dest)
    assert mat is not None
    assert {p.relative_to(dest).as_posix() for p in mat} == expected

    # evaluate_security defense-in-depth ignores test paths under high-precision
    raw_sast = [
        _sast_item(
            check_id="python.sqlalchemy.security.sqlalchemy-execute-raw-query",
            path="/workspace/tests/test_api.py",
            line=24,
            severity="ERROR",
            cwe="CWE-89",
        ),
        _sast_item(
            check_id="go.lang.security.audit.sqli.gosql-sqli",
            path="/workspace/orders_test.go",
            line=10,
            severity="ERROR",
            cwe="CWE-89",
        ),
    ]
    hp = evaluate_security(target="ws", target_root=Path("/workspace"), sast_raw_results=raw_sast)
    assert hp.sast_score == 100
    assert hp.score == 100
    assert hp.findings == []


def test_avoid_sqlalchemy_text_excluded_in_high_precision_while_raw_sqli_kept() -> None:
    raw_sast = [
        _sast_item(
            check_id="python.sqlalchemy.security.audit.avoid-sqlalchemy-text",
            path="/workspace/app.py",
            line=69,
            severity="ERROR",
            cwe="CWE-89",
        ),
        _sast_item(
            check_id="python.sqlalchemy.security.sqlalchemy-execute-raw-query",
            path="/workspace/app.py",
            line=99,
            severity="ERROR",
            cwe="CWE-89",
        ),
    ]
    hp = evaluate_security(
        target="ws",
        target_root=Path("/workspace"),
        sast_raw_results=raw_sast,
        sast_profile="high-precision",
    )
    assert [f.rule_ids for f in hp.findings] == [("sqlalchemy-execute-raw-query",)]
    assert hp.counts_by_tier["critical"] == 1
    assert hp.sast_score == 75

    full = evaluate_security(
        target="ws",
        target_root=Path("/workspace"),
        sast_raw_results=raw_sast,
        sast_profile="full",
    )
    assert full.counts_by_tier["critical"] == 2
    assert full.sast_score == 50
