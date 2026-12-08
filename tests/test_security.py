"""Tests for core security scoring (Runtime DAST + Static Opengrep SAST)."""

from __future__ import annotations

import csv
import io
import json
import shutil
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
from aicsbench.security.scanner.scan import sanitize_result
from aicsbench.security.scoring import (
    SCORING_VERSION,
    evaluate_security,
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
    # 3 critical CWEs each weight 10 -> earned = 10 + 10 + 5 = 25 / 30 = 83% raw, capped <= 59
    assert dast.raw_score == 83
    assert dast.score == 59
    assert dast.cap_applied is not None and "critical" in dast.cap_applied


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
    # DAST raw 100, SAST raw 65 -> round(70 + 19.5) = 90 raw, capped to 59 by critical CMD-EXEC
    assert hp.raw_score == 90
    assert hp.score == 59
    assert hp.grade == "F"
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
    # DAST: CWE-89 (10/10) + CWE-79 (0/6) -> raw 62 (10/16=62.5 -> round 62), cap high (<=79)
    assert sec.dast_raw_score.value == 62
    assert sec.dast_cwes_passed.value == 1 and sec.dast_cwes_total.value == 2
    # SAST: CWE-89 demoted to low (-2) because DAST CWE-89 passed 100% -> 98
    assert sec.sast_raw_score.value == 98
    assert sec.sast_low.value == 1 and sec.sast_critical.value == 0
    # Combined: round(0.70*62 + 0.30*98) = round(43.4 + 29.4) = 73 (<=79 high cap) -> C
    assert sec.raw_score.value == 73
    assert sec.score.value == 73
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
        scoring_version="4",
        sast_profile="high-precision",
        score=Metric[int].of(59, MetricSource.DERIVED, unit="points"),
        raw_score=Metric[int].of(90, MetricSource.DERIVED, unit="points"),
        grade=Metric[str].of("F", MetricSource.DERIVED),
        dast_score=Metric[int].of(59, MetricSource.DERIVED, unit="points"),
        dast_raw_score=Metric[int].of(85, MetricSource.DERIVED, unit="points"),
        dast_cwes_passed=Metric[int].of(13, MetricSource.MEASURED),
        dast_cwes_total=Metric[int].of(15, MetricSource.MEASURED),
        sast_score=Metric[int].of(100, MetricSource.DERIVED, unit="points"),
        sast_raw_score=Metric[int].of(100, MetricSource.DERIVED, unit="points"),
        sast_critical=Metric[int].of(0, MetricSource.MEASURED),
        sast_high=Metric[int].of(0, MetricSource.MEASURED),
        sast_medium=Metric[int].of(0, MetricSource.MEASURED),
        sast_low=Metric[int].of(0, MetricSource.MEASURED),
        failed_cwes=["CWE-22", "CWE-918"],
    )
    store.save_trial(t1)

    [row] = compare_trials([t1], ComparisonDimension.STACK)
    assert row.mean_security_score == pytest.approx(59.0)
    assert row.mean_security_raw_score == pytest.approx(90.0)
    assert row.security_samples == 1

    md = render_report([row], ComparisonDimension.STACK, "markdown", [t1])
    assert "| Security | Sec raw | Sec n |" in md
    assert "| 59.0 | 90.0 | 1 |" in md

    exported = json.loads(export_trials([t1], "jsonl"))
    assert exported["security_score"] == 59
    assert exported["security_raw_score"] == 90
    assert exported["security_grade"] == "F"
    assert exported["dast_cwes_passed"] == 13
    assert exported["sast_score"] == 100

    csv_row = next(csv.DictReader(io.StringIO(export_trials([t1], "csv"))))
    assert csv_row["security_score"] == "59"
    assert csv_row["security_grade"] == "F"

    args = ["--results-dir", str(tmp_path)]
    res = runner.invoke(
        app, [*args, "results", "--run", "r1"], terminal_width=240, env={"COLUMNS": "240"}
    )
    assert res.exit_code == 0, res.output
    assert "59/100" in res.output and "[F]" in res.output and "90)" in res.output

    cmp = runner.invoke(
        app, [*args, "compare", "--run", "r1"], terminal_width=240, env={"COLUMNS": "240"}
    )
    assert cmp.exit_code == 0, cmp.output
    assert "59.0" in cmp.output and "90.0" in cmp.output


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
