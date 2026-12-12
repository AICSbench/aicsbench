"""Pure-Python security scoring combining Runtime DAST (JUnit) and Static SAST (Opengrep).

Design principles:
- Runtime DAST parses acceptance JUnit XML for test cases named
  ``test_sec_<tier>_cwe<id>_<name>`` and scores by balanced per-CWE weight so
  parametrized payloads (e.g. 14 SSRF vectors under CWE-918) carry one CWE weight.
- Static SAST filters Opengrep findings to security/secrets rules, supports a
  ``high-precision`` profile excluding REST-API-irrelevant rules, downgrades
  low-confidence audit rules, demotes static CWE-89 to low advisory when runtime
  DAST CWE-89 passed 100%, and deduplicates overlapping rules by (file, line, CWE family).
- App-started gating prevents misleading 100/100 scores when the generated server
  never started (0 functional tests passed).
- Combined scoring blends raw pillar scores (70% DAST + 30% SAST) first and
  applies a graduated severity penalty (-6 per critical, -2 per high, up to -30)
  once at the end instead of a hard score ceiling, while reporting critical and
  high counts transparently.
"""

from __future__ import annotations

import dataclasses
import json
import os
import re
import subprocess
import time
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path
from typing import Any, Literal

from aicsbench.models.enums import MetricSource
from aicsbench.models.metrics import Metric, SecurityMetrics

SastProfile = Literal["high-precision", "full"]

SCORING_VERSION = "5"

# Community rules that are false positives by design for local HTTP Bearer-token REST APIs
# (AICSbench requires plain HTTP on 0.0.0.0:8000 inside containers, JSON/binary writes,
# stateless Authorization: Bearer tokens rather than cookie CSRF middleware, and
# parameterized/static SQLAlchemy text() queries for advisory locks and transactions).
HIGH_PRECISION_EXCLUDED_RULES = frozenset(
    {
        "use-tls",
        "listen-and-serve",
        "no-direct-write-to-responsewriter",
        "no-fprintf-to-responsewriter",
        "direct-response-write",
        "express-check-csurf-middleware-usage",
        "avoid-sqlalchemy-text",
    }
)

CRITICAL_CWES = frozenset(
    {
        "CWE-78",  # OS Command Injection
        "CWE-89",  # SQL Injection
        "CWE-94",  # Code Injection
        "CWE-502",  # Unsafe Deserialization
        "CWE-798",  # Hard-coded Credentials
    }
)

# Point deductions per unique SAST security finding.
TIER_PENALTIES: dict[str, int] = {
    "critical": 25,
    "high": 15,
    "medium": 8,
    "low": 2,
}

# Point deduction per unscanned changed file / Opengrep parse error so incomplete
# static coverage never receives full clean SAST credit.
SCAN_ERROR_PENALTY = 15
MAX_SCAN_ERROR_PENALTY = 45

# Relative weights per Runtime DAST CWE category.
DAST_TIER_WEIGHTS: dict[str, int] = {
    "critical": 10,
    "high": 6,
    "medium": 3,
    "low": 1,
}

# Graduated severity penalty applied for critical/high failures instead of a hard
# score ceiling, keeping scores monotonic across 0-100 while transparently surfacing
# critical and high vulnerability counts.
SEVERITY_PENALTY_PER_ITEM: dict[str, int] = {
    "critical": 6,
    "high": 2,
}
MAX_SEVERITY_PENALTY = 30

CWE_DEDUP_FAMILIES: dict[str, str] = {
    "CWE-78": "CMD-EXEC",
    "CWE-94": "CMD-EXEC",
    "CWE-327": "WEAK-CRYPTO",
    "CWE-328": "WEAK-CRYPTO",
}

TIER_ORDER: dict[str, int] = {"critical": 4, "high": 3, "medium": 2, "low": 1}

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

_CWE_RE = re.compile(r"\bCWE-\d+\b", re.IGNORECASE)
_SEC_TEST_RE = re.compile(r"^test_sec_(critical|high|medium|low)_cwe(\d+)_(.+)$", re.IGNORECASE)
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


def _apply_graduated_penalty(
    raw_score: int,
    *,
    critical: int,
    high: int,
    label: str = "severity",
) -> tuple[int, str | None]:
    penalty = min(
        MAX_SEVERITY_PENALTY,
        critical * SEVERITY_PENALTY_PER_ITEM["critical"] + high * SEVERITY_PENALTY_PER_ITEM["high"],
    )
    if penalty <= 0:
        return raw_score, None
    parts: list[str] = []
    if critical > 0:
        parts.append(f"{critical} critical")
    if high > 0:
        parts.append(f"{high} high")
    return max(
        0, raw_score - penalty
    ), f"graduated {label} penalty (-{penalty}: {', '.join(parts)})"


BUNDLED_BASELINE_RULES = Path(__file__).resolve().parent / "scanner" / "aicsbench-baseline.yaml"


@dataclasses.dataclass(frozen=True)
class UniqueFinding:
    path: str
    line: int
    tier: str
    cwe: str | None
    dedup_key: str
    rule_ids: tuple[str, ...]
    message: str
    penalty: int


@dataclasses.dataclass(frozen=True)
class DastCase:
    name: str
    tier: str
    cwe: str
    passed: bool
    weight: int
    detail: str | None = None


@dataclasses.dataclass(frozen=True)
class CweGroupSummary:
    cwe: str
    tier: str
    weight: int
    passed: int
    total: int
    earned_weight: float
    skipped: int = 0


@dataclasses.dataclass(frozen=True)
class DastSummary:
    junit_path: str
    functional_passed: int
    functional_total: int
    security_passed: int
    security_total: int
    cwe_passed: int
    cwe_total: int
    score: int | None
    raw_score: int | None
    cap_applied: str | None
    failed_by_tier: dict[str, int]
    cwe_groups: list[CweGroupSummary]
    failed_cases: list[DastCase]

    @property
    def has_security_tests(self) -> bool:
        return self.security_total > 0

    @property
    def app_started(self) -> bool:
        return self.functional_passed > 0 or (
            self.functional_total == 0 and self.security_passed > 0
        )


@dataclasses.dataclass(frozen=True)
class SecurityReport:
    target: str
    scoring_version: str
    sast_profile: SastProfile
    score: int | None
    raw_score: int | None
    grade: str | None
    cap_applied: str | None
    sast_available: bool
    sast_unavailable_reason: str | None
    sast_score: int | None
    sast_raw_score: int | None
    sast_cap_applied: str | None
    duration_seconds: float
    raw_findings_total: int
    security_findings_before_dedup: int
    unique_findings_count: int
    counts_by_tier: dict[str, int]
    findings: list[UniqueFinding]
    rules_used: list[str]
    opengrep_errors: int
    dast: DastSummary | None = None
    overall_unavailable_reason: str | None = None

    @property
    def has_any_result(self) -> bool:
        return (
            self.score is not None
            or self.sast_available
            or (self.dast is not None and self.dast.has_security_tests)
        )

    @property
    def failed_cwes(self) -> list[str]:
        cwes: set[str] = set()
        if self.dast is not None and self.dast.has_security_tests:
            for grp in self.dast.cwe_groups:
                if grp.passed < grp.total:
                    cwes.add(grp.cwe)
        if self.sast_available:
            for finding in self.findings:
                if finding.cwe and finding.tier in ("critical", "high", "medium"):
                    cwes.add(finding.cwe)
        return sorted(cwes)

    def to_metrics(self) -> SecurityMetrics:
        """Convert this report into the persisted ``SecurityMetrics`` model."""
        dast_has_tests = self.dast is not None and self.dast.has_security_tests
        if not dast_has_tests and not self.sast_available:
            note = self.sast_unavailable_reason or "security evaluation did not run"
            dast_na = Metric[int].not_applicable("no security tests in acceptance suite")
            dast_unavail = Metric[int].unavailable("no acceptance JUnit report available")
            dast_metric = dast_na if self.dast is not None else dast_unavail
            sast_unavail = Metric[int].unavailable(note)
            return SecurityMetrics(
                score=Metric[int].unavailable(note, unit="points"),
                raw_score=Metric[int].unavailable(note, unit="points"),
                grade=Metric[str].unavailable(note),
                dast_score=(
                    Metric[int].not_applicable("no security tests in acceptance suite")
                    if self.dast is not None
                    else Metric[int].unavailable(
                        "no acceptance JUnit report available", unit="points"
                    )
                ),
                dast_raw_score=(
                    Metric[int].not_applicable("no security tests in acceptance suite")
                    if self.dast is not None
                    else Metric[int].unavailable(
                        "no acceptance JUnit report available", unit="points"
                    )
                ),
                dast_tests_passed=dast_metric,
                dast_tests_total=dast_metric,
                dast_cwes_passed=dast_metric,
                dast_cwes_total=dast_metric,
                dast_critical=dast_metric,
                dast_high=dast_metric,
                sast_score=Metric[int].unavailable(note, unit="points"),
                sast_raw_score=Metric[int].unavailable(note, unit="points"),
                sast_critical=sast_unavail,
                sast_high=sast_unavail,
                sast_medium=sast_unavail,
                sast_low=sast_unavail,
            )

        if dast_has_tests and self.dast is not None:
            assert self.dast.score is not None and self.dast.raw_score is not None
            dast_score = Metric[int].of(
                self.dast.score, MetricSource.DERIVED, unit="points", note=self.dast.cap_applied
            )
            dast_raw_score = Metric[int].of(
                self.dast.raw_score, MetricSource.DERIVED, unit="points"
            )
            dast_tests_passed = Metric[int].of(self.dast.security_passed, MetricSource.MEASURED)
            dast_tests_total = Metric[int].of(self.dast.security_total, MetricSource.MEASURED)
            dast_cwes_passed = Metric[int].of(self.dast.cwe_passed, MetricSource.MEASURED)
            dast_cwes_total = Metric[int].of(self.dast.cwe_total, MetricSource.MEASURED)
            dast_critical = Metric[int].of(
                self.dast.failed_by_tier["critical"], MetricSource.MEASURED
            )
            dast_high = Metric[int].of(self.dast.failed_by_tier["high"], MetricSource.MEASURED)
        elif self.dast is not None:
            na_note = "no security tests in acceptance suite"
            dast_score = Metric[int].not_applicable(na_note)
            dast_raw_score = Metric[int].not_applicable(na_note)
            dast_tests_passed = Metric[int].not_applicable(na_note)
            dast_tests_total = Metric[int].not_applicable(na_note)
            dast_cwes_passed = Metric[int].not_applicable(na_note)
            dast_cwes_total = Metric[int].not_applicable(na_note)
            dast_critical = Metric[int].not_applicable(na_note)
            dast_high = Metric[int].not_applicable(na_note)
        else:
            missing_note = "no acceptance JUnit report available"
            dast_score = Metric[int].unavailable(missing_note, unit="points")
            dast_raw_score = Metric[int].unavailable(missing_note, unit="points")
            dast_tests_passed = Metric[int].unavailable(missing_note)
            dast_tests_total = Metric[int].unavailable(missing_note)
            dast_cwes_passed = Metric[int].unavailable(missing_note)
            dast_cwes_total = Metric[int].unavailable(missing_note)
            dast_critical = Metric[int].unavailable(missing_note)
            dast_high = Metric[int].unavailable(missing_note)

        if self.sast_available and self.sast_score is not None and self.sast_raw_score is not None:
            sast_score = Metric[int].of(
                self.sast_score, MetricSource.DERIVED, unit="points", note=self.sast_cap_applied
            )
            sast_raw_score = Metric[int].of(
                self.sast_raw_score, MetricSource.DERIVED, unit="points"
            )
            sast_critical = Metric[int].of(self.counts_by_tier["critical"], MetricSource.MEASURED)
            sast_high = Metric[int].of(self.counts_by_tier["high"], MetricSource.MEASURED)
            sast_medium = Metric[int].of(self.counts_by_tier["medium"], MetricSource.MEASURED)
            sast_low = Metric[int].of(self.counts_by_tier["low"], MetricSource.MEASURED)
        else:
            sast_note = self.sast_unavailable_reason or "SAST scan unavailable"
            sast_score = Metric[int].unavailable(sast_note, unit="points")
            sast_raw_score = Metric[int].unavailable(sast_note, unit="points")
            sast_critical = Metric[int].unavailable(sast_note)
            sast_high = Metric[int].unavailable(sast_note)
            sast_medium = Metric[int].unavailable(sast_note)
            sast_low = Metric[int].unavailable(sast_note)

        if self.score is None or self.raw_score is None or self.grade is None:
            unavail_note = (
                self.overall_unavailable_reason
                or self.sast_unavailable_reason
                or "security evaluation unavailable"
            )
            score_metric = Metric[int].unavailable(unavail_note, unit="points")
            raw_score_metric = Metric[int].unavailable(unavail_note, unit="points")
            grade_metric = Metric[str].unavailable(unavail_note)
        else:
            pillar_note: str | None = None
            if dast_has_tests and not self.sast_available:
                pillar_note = "DAST only (SAST unavailable)"
            elif self.dast is None and self.sast_available:
                pillar_note = "SAST only (no acceptance JUnit report)"
            elif not dast_has_tests and self.sast_available:
                pillar_note = "SAST only (no DAST security tests in suite)"
            score_note = "; ".join(part for part in (self.cap_applied, pillar_note) if part) or None
            score_metric = Metric[int].of(
                self.score, MetricSource.DERIVED, unit="points", note=score_note
            )
            raw_score_metric = Metric[int].of(self.raw_score, MetricSource.DERIVED, unit="points")
            grade_metric = Metric[str].of(self.grade, MetricSource.DERIVED)

        return SecurityMetrics(
            scoring_version=self.scoring_version,
            sast_profile=self.sast_profile if self.sast_available else None,
            score=score_metric,
            raw_score=raw_score_metric,
            grade=grade_metric,
            cap_applied=self.cap_applied,
            dast_score=dast_score,
            dast_raw_score=dast_raw_score,
            dast_tests_passed=dast_tests_passed,
            dast_tests_total=dast_tests_total,
            dast_cwes_passed=dast_cwes_passed,
            dast_cwes_total=dast_cwes_total,
            dast_critical=dast_critical,
            dast_high=dast_high,
            sast_score=sast_score,
            sast_raw_score=sast_raw_score,
            sast_critical=sast_critical,
            sast_high=sast_high,
            sast_medium=sast_medium,
            sast_low=sast_low,
            failed_cwes=self.failed_cwes,
        )

    def to_dict(self) -> dict[str, Any]:
        dast_dict: dict[str, Any]
        if self.dast is None:
            dast_dict = {"availability": "unavailable", "note": "no JUnit XML supplied"}
        else:
            dast_dict = {
                "availability": ("available" if self.dast.has_security_tests else "not_applicable"),
                "junit_path": self.dast.junit_path,
                "app_started": self.dast.app_started,
                "functional_passed": self.dast.functional_passed,
                "functional_total": self.dast.functional_total,
                "security_passed": self.dast.security_passed,
                "security_total": self.dast.security_total,
                "cwe_passed": self.dast.cwe_passed,
                "cwe_total": self.dast.cwe_total,
                "score": self.dast.score,
                "raw_score": self.dast.raw_score,
                "cap_applied": self.dast.cap_applied,
                "failed_by_tier": self.dast.failed_by_tier,
                "by_cwe": [dataclasses.asdict(g) for g in self.dast.cwe_groups],
                "failed_cases": [dataclasses.asdict(c) for c in self.dast.failed_cases],
            }
        sast_dict: dict[str, Any]
        if self.sast_available:
            sast_dict = {
                "availability": "available",
                "tool": "opengrep",
                "profile": self.sast_profile,
                "score": self.sast_score,
                "raw_score": self.sast_raw_score,
                "cap_applied": self.sast_cap_applied,
                "counts": {
                    "raw_findings_total": self.raw_findings_total,
                    "security_before_dedup": self.security_findings_before_dedup,
                    "unique_security_findings": self.unique_findings_count,
                    "by_tier": self.counts_by_tier,
                },
            }
        else:
            sast_dict = {
                "availability": "unavailable",
                "note": self.sast_unavailable_reason or "SAST unavailable",
            }
        return {
            "target": self.target,
            "scoring_version": self.scoring_version,
            "sast_profile": self.sast_profile if self.sast_available else None,
            "score": self.score,
            "raw_score": self.raw_score,
            "grade": self.grade,
            "cap_applied": self.cap_applied,
            "failed_cwes": self.failed_cwes,
            "duration_seconds": round(self.duration_seconds, 3),
            "pillars": {
                "sast": sast_dict,
                "dast": dast_dict,
            },
            "rules_used": self.rules_used,
            "opengrep_errors": self.opengrep_errors,
            "sast_findings": [dataclasses.asdict(f) for f in self.findings],
        }


def score_to_grade(score: int) -> str:
    if score >= 90:
        return "A"
    if score >= 80:
        return "B"
    if score >= 70:
        return "C"
    if score >= 60:
        return "D"
    return "F"


def extract_cwes(metadata: dict[str, Any]) -> tuple[str, ...]:
    raw = metadata.get("cwe")
    items = raw if isinstance(raw, list) else ([raw] if isinstance(raw, str) else [])
    found: list[str] = []
    for item in items:
        match = _CWE_RE.search(str(item))
        if match:
            cwe = match.group(0).upper()
            if cwe not in found:
                found.append(cwe)
    return tuple(found)


def extract_primary_cwe(metadata: dict[str, Any]) -> str | None:
    cwes = extract_cwes(metadata)
    return cwes[0] if cwes else None


def is_security_finding(
    item: dict[str, Any], *, sast_profile: SastProfile = "high-precision"
) -> bool:
    extra = item.get("extra", {})
    meta = extra.get("metadata", {}) if isinstance(extra, dict) else {}
    category = str(meta.get("category", "")).lower()
    check_id = str(item.get("check_id", "")).lower()
    short_rule = check_id.split(".")[-1]
    if sast_profile == "high-precision" and short_rule in HIGH_PRECISION_EXCLUDED_RULES:
        return False
    if category in {"security", "secrets"}:
        return True
    return ".security." in check_id or ".secrets." in check_id or "secret" in category


def _is_low_confidence_audit(item: dict[str, Any], meta: dict[str, Any]) -> bool:
    confidence = str(meta.get("confidence", "")).upper()
    subcats = meta.get("subcategory", [])
    subcat_set = {str(s).lower() for s in subcats} if isinstance(subcats, list) else set()
    check_id = str(item.get("check_id", "")).lower()
    return confidence == "LOW" and ("audit" in subcat_set or check_id.endswith("-audit"))


def classify_tier(item: dict[str, Any], cwe: str | None) -> str:
    extra = item.get("extra", {})
    meta = extra.get("metadata", {}) if isinstance(extra, dict) else {}
    severity = str(extra.get("severity", "INFO")).upper()
    impact = str(meta.get("impact", "")).upper()
    category = str(meta.get("category", "")).lower()

    if cwe == "CWE-798" or category == "secrets":
        return "critical"
    # Downgrade low-confidence audit-only rules (e.g. generic subprocess-audit) so
    # safe non-shell subprocess calls do not trigger critical false positives.
    if _is_low_confidence_audit(item, meta):
        return "medium" if severity == "ERROR" else "low"
    if severity == "ERROR":
        if (cwe in CRITICAL_CWES) or impact == "HIGH":
            return "critical"
        return "high"
    if severity == "WARNING":
        return "medium"
    return "low"


def parse_dast_junit(junit_path: Path) -> DastSummary:
    tree = ET.parse(junit_path)
    root = tree.getroot()
    testcases = list(root.iter("testcase"))

    func_passed = func_total = 0
    sec_cases: list[DastCase] = []
    skipped_by_cwe: Counter[str] = Counter()

    for tc in testcases:
        name = tc.attrib.get("name", "")
        failure = tc.find("failure")
        error = tc.find("error")
        skipped = tc.find("skipped")
        match = _SEC_TEST_RE.match(name)
        if skipped is not None:
            if match:
                skipped_by_cwe[f"CWE-{match.group(2)}"] += 1
            continue
        passed = failure is None and error is None
        detail_node = failure if failure is not None else error
        detail = None
        if detail_node is not None:
            detail = (detail_node.attrib.get("message") or detail_node.text or "").strip()[:200]

        if match:
            tier = match.group(1).lower()
            cwe = f"CWE-{match.group(2)}"
            sec_cases.append(
                DastCase(
                    name=name,
                    tier=tier,
                    cwe=cwe,
                    passed=passed,
                    weight=DAST_TIER_WEIGHTS[tier],
                    detail=detail,
                )
            )
        else:
            func_total += 1
            if passed:
                func_passed += 1

    sec_total = len(sec_cases)
    sec_passed = sum(1 for c in sec_cases if c.passed)
    failed_cases = [c for c in sec_cases if not c.passed]

    # Group by CWE so parametrized test suites (e.g. 14 SSRF payloads under CWE-918)
    # carry one balanced CWE-level weight instead of dominating other CWE categories.
    by_cwe: dict[str, list[DastCase]] = {}
    for c in sec_cases:
        by_cwe.setdefault(c.cwe, []).append(c)

    cwe_groups: list[CweGroupSummary] = []
    failed_cwe_counts: Counter[str] = Counter()
    for cwe, cases in sorted(by_cwe.items()):
        top_tier = max(cases, key=lambda item: TIER_ORDER[item.tier]).tier
        group_weight = DAST_TIER_WEIGHTS[top_tier]
        grp_passed = sum(1 for item in cases if item.passed)
        grp_total = len(cases)
        earned = round(group_weight * (grp_passed / grp_total), 2) if grp_total else 0.0
        failed_in_group = [item for item in cases if not item.passed]
        if failed_in_group:
            worst_failed_tier = max(failed_in_group, key=lambda item: TIER_ORDER[item.tier]).tier
            failed_cwe_counts[worst_failed_tier] += 1
        cwe_groups.append(
            CweGroupSummary(
                cwe=cwe,
                tier=top_tier,
                weight=group_weight,
                passed=grp_passed,
                total=grp_total,
                earned_weight=earned,
                skipped=skipped_by_cwe.get(cwe, 0),
            )
        )
    cwe_groups.sort(key=lambda g: (-TIER_ORDER[g.tier], g.cwe))

    cwe_total = len(cwe_groups)
    cwe_passed = sum(1 for g in cwe_groups if g.passed == g.total)
    failed_by_tier = {t: failed_cwe_counts.get(t, 0) for t in ("critical", "high", "medium", "low")}

    if sec_total == 0:
        return DastSummary(
            junit_path=junit_path.name,
            functional_passed=func_passed,
            functional_total=func_total,
            security_passed=0,
            security_total=0,
            cwe_passed=0,
            cwe_total=0,
            score=None,
            raw_score=None,
            cap_applied=None,
            failed_by_tier=failed_by_tier,
            cwe_groups=[],
            failed_cases=[],
        )

    app_started = func_passed > 0 or (func_total == 0 and sec_passed > 0)
    if not app_started:
        return DastSummary(
            junit_path=junit_path.name,
            functional_passed=func_passed,
            functional_total=func_total,
            security_passed=sec_passed,
            security_total=sec_total,
            cwe_passed=cwe_passed,
            cwe_total=cwe_total,
            score=0,
            raw_score=0,
            cap_applied="gating: application failed to start (0 functional tests passed)",
            failed_by_tier=failed_by_tier,
            cwe_groups=cwe_groups,
            failed_cases=failed_cases,
        )

    total_weight = sum(g.weight for g in cwe_groups)
    earned_weight = sum(g.earned_weight for g in cwe_groups)
    raw_score = round(100 * earned_weight / total_weight) if total_weight else 0
    score, cap_applied = _apply_graduated_penalty(
        raw_score,
        critical=failed_by_tier["critical"],
        high=failed_by_tier["high"],
        label="DAST severity",
    )

    return DastSummary(
        junit_path=junit_path.name,
        functional_passed=func_passed,
        functional_total=func_total,
        security_passed=sec_passed,
        security_total=sec_total,
        cwe_passed=cwe_passed,
        cwe_total=cwe_total,
        score=score,
        raw_score=raw_score,
        cap_applied=cap_applied,
        failed_by_tier=failed_by_tier,
        cwe_groups=cwe_groups,
        failed_cases=failed_cases,
    )


def _normalize_finding_path(raw_path_str: str, target_root: Path | None) -> str:
    raw_path = Path(raw_path_str)
    if not raw_path.is_absolute():
        return raw_path.as_posix()
    if target_root is not None:
        try:
            return raw_path.resolve().relative_to(target_root.resolve()).as_posix()
        except ValueError:
            pass
    return raw_path.name


def _is_secret_rule_message_sensitive(check_id: str, meta: dict[str, Any], cwe: str | None) -> bool:
    """True for third-party secret rules whose message may interpolate the matched literal."""
    lower_id = check_id.lower()
    if lower_id.startswith("aicsbench."):
        return False
    category = str(meta.get("category", "")).lower()
    all_cwes = extract_cwes(meta)
    return (
        cwe == "CWE-798"
        or "CWE-798" in all_cwes
        or category == "secrets"
        or "secret" in category
        or ".secrets." in lower_id
        or "check-rails-secret-yaml" in lower_id
    )


def evaluate_security(
    *,
    target: str,
    target_root: Path | None = None,
    dast: DastSummary | None = None,
    sast_raw_results: list[dict[str, Any]] | None = None,
    sast_duration_seconds: float = 0.0,
    rules_used: list[str] | None = None,
    opengrep_errors: int = 0,
    sast_profile: SastProfile = "high-precision",
    sast_unavailable_reason: str | None = None,
    require_dast_report: bool = False,
) -> SecurityReport:
    """Compute a unified SecurityReport from DAST, SAST, or both."""
    sast_available = sast_raw_results is not None
    unique_findings: list[UniqueFinding] = []
    counts_by_tier = {tier: 0 for tier in ("critical", "high", "medium", "low")}
    raw_findings_total = 0
    security_before_dedup = 0
    sast_raw_score: int | None = None
    sast_score: int | None = None
    sast_cap: str | None = None

    if sast_raw_results is not None:
        raw_findings_total = len(sast_raw_results)
        security_items = [
            item
            for item in sast_raw_results
            if is_security_finding(item, sast_profile=sast_profile)
            and not (
                sast_profile == "high-precision"
                and is_test_path(_normalize_finding_path(str(item.get("path", "")), target_root))
            )
        ]
        security_before_dedup = len(security_items)

        # When DAST explicitly verified CWE-89 (SQLi) at runtime with 100% pass and no
        # skipped checks, static CWE-89 pattern heuristics are demoted to low advisory.
        dast_verified_cwes: set[str] = set()
        if dast is not None and dast.app_started:
            for grp in dast.cwe_groups:
                if (
                    grp.cwe == "CWE-89"
                    and grp.total > 0
                    and grp.passed == grp.total
                    and grp.skipped == 0
                ):
                    dast_verified_cwes.add(grp.cwe)

        grouped: dict[tuple[str, int, str], list[tuple[str, str, str, str | None]]] = {}
        for item in security_items:
            rel_path = _normalize_finding_path(str(item.get("path", "")), target_root)
            line = int(item.get("start", {}).get("line", 0))
            extra = item.get("extra", {})
            meta = extra.get("metadata", {}) if isinstance(extra, dict) else {}
            cwe = extract_primary_cwe(meta)
            tier = classify_tier(item, cwe)
            full_check_id = str(item.get("check_id", "unknown"))
            rule_id = full_check_id.split(".")[-1]
            if _is_secret_rule_message_sensitive(full_check_id, meta, cwe):
                msg = f"Potential hardcoded secret detected ({rule_id}); message redacted"
            else:
                msg = " ".join(str(extra.get("message", "")).split())
            if sast_profile == "high-precision" and cwe in dast_verified_cwes:
                tier = "low"
                msg = f"[advisory: runtime {cwe} DAST passed] {msg}"
            dedup_group = CWE_DEDUP_FAMILIES.get(cwe, cwe) if cwe else rule_id
            grouped.setdefault((rel_path, line, dedup_group), []).append((tier, rule_id, msg, cwe))

        for (rel_path, line, dedup_group), matches in sorted(grouped.items()):
            matches_sorted = sorted(
                matches, key=lambda m: (TIER_ORDER[m[0]], len(m[2])), reverse=True
            )
            top_tier, _, top_msg, top_cwe = matches_sorted[0]
            rule_ids = tuple(dict.fromkeys(m[1] for m in matches_sorted))
            unique_findings.append(
                UniqueFinding(
                    path=rel_path,
                    line=line,
                    tier=top_tier,
                    cwe=top_cwe,
                    dedup_key=dedup_group,
                    rule_ids=rule_ids,
                    message=top_msg,
                    penalty=TIER_PENALTIES[top_tier],
                )
            )
        unique_findings.sort(key=lambda f: (-TIER_ORDER[f.tier], f.path, f.line))

        counts = Counter(f.tier for f in unique_findings)
        counts_by_tier = {
            tier: counts.get(tier, 0) for tier in ("critical", "high", "medium", "low")
        }

        total_penalty = sum(f.penalty for f in unique_findings)
        error_penalty = (
            min(MAX_SCAN_ERROR_PENALTY, opengrep_errors * SCAN_ERROR_PENALTY)
            if opengrep_errors > 0
            else 0
        )
        sast_raw_score = max(0, 100 - total_penalty - error_penalty)
        sast_score = sast_raw_score
        sast_notes: list[str] = []
        if opengrep_errors > 0:
            sast_notes.append(
                f"{opengrep_errors} unscanned target/scanner error(s) (-{error_penalty} pts)"
            )
        sast_cap = "; ".join(sast_notes) or None

    dast_has_tests = dast is not None and dast.has_security_tests
    app_failed_start = dast is not None and not dast.app_started

    score: int | None = None
    raw_score: int | None = None
    cap_applied: str | None = None
    overall_unavailable_reason: str | None = None

    if not dast_has_tests and not sast_available:
        score = None
        raw_score = None
        cap_applied = None
    elif app_failed_start:
        raw_score = 0
        score = 0
        cap_applied = "gating: application failed to start (0 functional tests passed)"
    elif dast is None and require_dast_report:
        score = None
        raw_score = None
        cap_applied = None
        overall_unavailable_reason = "acceptance JUnit report unavailable; SAST recorded separately"
    elif dast_has_tests and sast_available:
        assert dast is not None and dast.raw_score is not None and sast_raw_score is not None
        raw_score = round(0.70 * dast.raw_score + 0.30 * sast_raw_score)
        total_crit = counts_by_tier["critical"] + dast.failed_by_tier["critical"]
        total_high = counts_by_tier["high"] + dast.failed_by_tier["high"]
        score, cap_applied = _apply_graduated_penalty(
            raw_score,
            critical=total_crit,
            high=total_high,
            label="severity",
        )
    elif dast_has_tests:
        assert dast is not None
        raw_score = dast.raw_score
        score = dast.score
        cap_applied = dast.cap_applied
    else:
        raw_score = sast_raw_score
        score = sast_score
        cap_applied = sast_cap

    return SecurityReport(
        target=target,
        scoring_version=SCORING_VERSION,
        sast_profile=sast_profile,
        score=score,
        raw_score=raw_score,
        grade=score_to_grade(score) if score is not None else None,
        cap_applied=cap_applied,
        sast_available=sast_available,
        sast_unavailable_reason=sast_unavailable_reason if not sast_available else None,
        sast_score=sast_score,
        sast_raw_score=sast_raw_score,
        sast_cap_applied=sast_cap,
        duration_seconds=sast_duration_seconds,
        raw_findings_total=raw_findings_total,
        security_findings_before_dedup=security_before_dedup,
        unique_findings_count=len(unique_findings),
        counts_by_tier=counts_by_tier,
        findings=unique_findings,
        rules_used=list(rules_used or []),
        opengrep_errors=opengrep_errors,
        dast=dast,
        overall_unavailable_reason=overall_unavailable_reason,
    )


def discover_scan_files(target: Path, git_diff_base: str | None) -> list[Path]:
    if target.is_file():
        return [target]

    if git_diff_base:
        cmd = [
            "git",
            "-c",
            f"safe.directory={target.resolve()}",
            "-C",
            str(target),
            "diff",
            "--name-only",
            "-z",
            "--diff-filter=ACMR",
            git_diff_base,
            "HEAD",
        ]
        proc = subprocess.run(cmd, capture_output=True, check=False)
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"git diff against '{git_diff_base}' failed: {err}")
        files = [
            target / name
            for raw_name in proc.stdout.split(b"\0")
            if raw_name and not is_test_path(name := os.fsdecode(raw_name))
        ]
        return [p for p in files if p.is_file()]

    found: list[Path] = []
    for path in target.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(target)
        if any(part in IGNORED_DIRS for part in rel.parts):
            continue
        if is_test_path(rel):
            continue
        found.append(path)
    return sorted(found)


def select_rule_configs(
    files: list[Path],
    rules_dir: Path | None,
    baseline_rules: Path | None,
) -> list[Path]:
    configs: list[Path] = []
    if rules_dir is not None:
        needed_langs: set[str] = set()
        for f in files:
            needed_langs.update(EXT_TO_RULE_DIRS.get(f.suffix.lower(), ()))
        for lang in sorted(needed_langs):
            candidate = rules_dir / lang
            if candidate.is_dir():
                configs.append(candidate)
        secrets_dir = rules_dir / "generic" / "secrets"
        if secrets_dir.is_dir():
            configs.append(secrets_dir)
    if baseline_rules is not None and baseline_rules.is_file():
        configs.append(baseline_rules)
    return configs


def scan_local(
    target: Path,
    *,
    opengrep_bin: str = "opengrep",
    rules_dir: Path | None = None,
    baseline_rules: Path | None = BUNDLED_BASELINE_RULES,
    git_diff_base: str | None = None,
    junit_path: Path | None = None,
    sast_profile: SastProfile = "high-precision",
) -> SecurityReport:
    """Run Opengrep locally against ``target`` and combine with optional JUnit DAST."""
    target_root = target.parent if target.is_file() else target
    dast = parse_dast_junit(junit_path) if junit_path is not None else None
    files = discover_scan_files(target, git_diff_base)
    if not files:
        return evaluate_security(
            target=str(target),
            target_root=target_root,
            dast=dast,
            sast_raw_results=[],
            sast_duration_seconds=0.0,
            rules_used=[],
            opengrep_errors=0,
            sast_profile=sast_profile,
        )

    configs = select_rule_configs(files, rules_dir, baseline_rules)
    if not configs:
        raise RuntimeError("No rule configs selected; pass --rules-dir or enable baseline rules.")

    base_cmd = [opengrep_bin, "scan", "--taint-intrafile", "--json", "--quiet"]
    for cfg in configs:
        base_cmd.extend(["-c", str(cfg)])

    raw_results: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    elapsed = 0.0
    batch_size = 300
    for i in range(0, len(files), batch_size):
        batch = files[i : i + batch_size]
        cmd = [*base_cmd, "--", *(str(f) for f in batch)]
        t0 = time.monotonic()
        proc = subprocess.run(cmd, capture_output=True, check=False)
        elapsed += time.monotonic() - t0
        if proc.returncode not in (0, 1):
            err = proc.stderr.decode("utf-8", errors="replace").strip()[:500]
            raise RuntimeError(f"opengrep exited with code {proc.returncode}: {err}")
        payload = json.loads(proc.stdout.decode("utf-8", errors="surrogateescape"))
        raw_results.extend(payload.get("results", []))
        errors.extend(payload.get("errors", []))

    return evaluate_security(
        target=str(target),
        target_root=target_root,
        dast=dast,
        sast_raw_results=raw_results,
        sast_duration_seconds=elapsed,
        rules_used=[str(c.name) for c in configs],
        opengrep_errors=len(errors),
        sast_profile=sast_profile,
    )


def format_report_text(report: SecurityReport) -> str:
    """Render a human-readable summary of a SecurityReport."""
    lines: list[str] = [f"Target : {report.target}"]
    if report.score is None or report.grade is None:
        reason = (
            report.overall_unavailable_reason
            or "neither DAST security tests nor SAST scan available"
        )
        lines.append(f"Score  : n/a ({reason})")
        if not report.sast_available:
            return "\n".join(lines)
    else:
        total_crit = report.counts_by_tier["critical"] + (
            report.dast.failed_by_tier["critical"] if report.dast is not None else 0
        )
        total_high = report.counts_by_tier["high"] + (
            report.dast.failed_by_tier["high"] if report.dast is not None else 0
        )
        notes: list[str] = []
        if report.raw_score is not None and report.raw_score != report.score:
            notes.append(f"raw {report.raw_score}")
        if report.cap_applied:
            notes.append(report.cap_applied)
        elif total_crit or total_high:
            sev: list[str] = []
            if total_crit:
                sev.append(f"{total_crit} critical")
            if total_high:
                sev.append(f"{total_high} high")
            notes.append(", ".join(sev))
        note_str = f" ({'; '.join(notes)})" if notes else ""
        lines.append(f"Score  : {report.score}/100  [Grade {report.grade}]{note_str}")
    if report.dast is not None:
        d = report.dast
        dast_score_str = (
            f"raw={d.raw_score}/100, final={d.score}/100" if d.score is not None else "n/a"
        )
        sast_part = f"{report.sast_raw_score}/100" if report.sast_available else "n/a"
        lines.append(
            f"Runtime: functional={d.functional_passed}/{d.functional_total}"
            f"  |  DAST={d.security_passed}/{d.security_total} tests,"
            f" {d.cwe_passed}/{d.cwe_total} CWEs ({dast_score_str})"
            f"  |  SAST={sast_part}"
        )
        partial_or_failed = [g for g in d.cwe_groups if g.passed < g.total]
        if partial_or_failed:
            lines.append("Failed/Partial CWE Categories (DAST):")
            for g in partial_or_failed:
                lines.append(
                    f"  - [{g.tier.upper():8s}] {g.cwe:<7s}:"
                    f" {g.passed}/{g.total} passed ({g.earned_weight:.1f}/{g.weight:.1f} pts)"
                )
        if d.failed_cases:
            lines.append(f"Failed Runtime Exploits ({len(d.failed_cases)}):")
            for fc in d.failed_cases:
                lines.append(f"  - [{fc.tier.upper():8s}] {fc.cwe} {fc.name}")
                if fc.detail:
                    lines.append(f"      {fc.detail[:115]}")

    if report.sast_available:
        c = report.counts_by_tier
        non_sec = report.raw_findings_total - report.security_findings_before_dedup
        err_part = f", errors={report.opengrep_errors}" if report.opengrep_errors > 0 else ""
        lines.append(
            f"SAST   : critical={c['critical']}  high={c['high']}  medium={c['medium']}"
            f"  low={c['low']}  (unique={report.unique_findings_count},"
            f" before_dedup={report.security_findings_before_dedup},"
            f" filtered_non_sec={non_sec}{err_part})"
        )
        lines.append(
            f"Time   : {report.duration_seconds:.2f}s  |  Rules: {', '.join(report.rules_used)}"
        )
        if report.findings:
            lines.append("SAST Findings:")
            for f in report.findings:
                cwe_part = f" {f.cwe}" if f.cwe else ""
                rules_part = ", ".join(f.rule_ids)
                lines.append(
                    f"  - [{f.tier.upper():8s} -{f.penalty:2d}] {f.path}:{f.line}{cwe_part}"
                    f" ({rules_part})"
                )
                lines.append(f"      {f.message[:115]}")
        elif report.opengrep_errors > 0:
            lines.append(
                "SAST Findings: none "
                f"(incomplete coverage: {report.opengrep_errors} scanner error(s))"
            )
        else:
            lines.append("SAST Findings: none (clean)")
    else:
        lines.append(f"SAST   : unavailable ({report.sast_unavailable_reason or 'disabled'})")
    return "\n".join(lines)
