"""Tests for the compatibility route catalog and its rendered page."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import aicsbench.compatibility as compat
from aicsbench.agents import default_registry
from aicsbench.compatibility.render import (
    STATUS_LABELS,
    RouteStatus,
    render_markdown,
)
from aicsbench.errors import CompatibilityError
from aicsbench.models.enums import AuthMode

DOCS_PAGE = Path(__file__).resolve().parents[1] / "docs" / "compatibility.md"


def _trial(**overrides: Any) -> dict[str, Any]:
    trial = {
        "commit": "1234567",
        "cli_version": "2.1.323",
        "date": "2026-12-01",
        "model": "some/model",
        "task": "url-shortener-api",
        "stack": "FastAPI 0.115",
        "tooling": "standard",
        "trial_count": 1,
        "repair_count": 0,
        "outcome": "passed 16/16 acceptance checks",
        "passed": True,
        "url": "https://github.com/AICSbench/aicsbench/pull/1#issuecomment-1",
    }
    trial.update(overrides)
    return trial


def _smoke_row(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "harness": "claude",
        "provider": "commandcode",
        "route": "custom_endpoint",
        "protocol": "chat",
        "auth": "api_key",
        "status": "smoke_passed",
        "trials": [_trial()],
    }
    row.update(overrides)
    return row


def _config_row(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "harness": "claude",
        "provider": "anthropic",
        "route": "direct",
        "protocol": "anthropic",
        "auth": "api_key",
        "status": "config_supported",
        "note": "Row for tests.",
        "references": ["docs/agents.md"],
    }
    row.update(overrides)
    return row


def _load_synthetic(monkeypatch: pytest.MonkeyPatch, *entries: dict[str, Any]) -> Any:
    monkeypatch.setattr(compat, "load_catalog_yaml", lambda: {"entries": list(entries)})
    return compat.load()


# --- The real catalog ------------------------------------------------------


def test_real_catalog_loads_and_covers_registered_harnesses() -> None:
    entries = compat.load()
    registered = set(default_registry.names())
    assert {entry.harness for entry in entries} <= registered
    identities = [entry.identity for entry in entries]
    assert len(identities) == len(set(identities))
    statuses = {entry.status for entry in entries}
    assert RouteStatus.SMOKE_PASSED in statuses
    assert RouteStatus.CONFIG_SUPPORTED in statuses
    assert RouteStatus.BLOCKED in statuses
    assert RouteStatus.UNSUPPORTED in statuses


def test_smoke_rows_carry_public_evidence_and_others_carry_none() -> None:
    for entry in compat.load():
        if entry.status in compat.SMOKE_STATUSES:
            assert entry.trials, f"smoke row without trials: {entry.identity}"
            for trial in entry.trials:
                assert trial.url.startswith("https://github.com/AICSbench/aicsbench/pull/")
        else:
            assert not entry.trials, f"non-smoke row carries trials: {entry.identity}"


def test_status_coupling_on_real_catalog() -> None:
    for entry in compat.load():
        if entry.status is RouteStatus.BLOCKED:
            assert entry.blocked_by
        if entry.status in (RouteStatus.CONFIG_SUPPORTED, RouteStatus.UNSUPPORTED):
            assert entry.references and entry.note
        if entry.status is not RouteStatus.BLOCKED:
            assert not entry.blocked_by


def test_opencode_direct_gemini_and_custom_chat_are_separate_routes() -> None:
    opencode = {
        (entry.route, entry.protocol, entry.auth): entry
        for entry in compat.load()
        if entry.harness == "opencode"
    }
    direct = opencode[("direct", "gemini", "api_key")]  # type: ignore[index]
    custom = opencode[("custom_endpoint", "chat", "api_key")]  # type: ignore[index]
    assert direct.status is RouteStatus.CONFIG_SUPPORTED
    assert custom.status is RouteStatus.CONFIG_SUPPORTED
    page = render_markdown(compat.load())
    assert "#### google-ai-studio / direct / native Gemini / API key" in page
    assert "#### google-ai-studio / custom endpoint / Chat Completions / API key" in page


def test_chat_pass_does_not_carry_to_other_protocols_or_auth() -> None:
    """A Chat smoke pass must not mark the Anthropic wire or other auth modes passed."""
    vibe = {
        (entry.protocol, entry.auth): entry.status
        for entry in compat.load()
        if entry.harness == "vibe"
    }
    assert vibe[("chat", "api_key")] is RouteStatus.SMOKE_PASSED
    assert vibe[("responses", "api_key")] is RouteStatus.SMOKE_PASSED
    assert vibe[("anthropic", "api_key")] is RouteStatus.CONFIG_SUPPORTED
    claude_subscription = [
        entry
        for entry in compat.load()
        if entry.harness == "claude" and entry.auth is AuthMode.SUBSCRIPTION
    ]
    assert claude_subscription  # the adapter supports it...
    assert all(
        entry.status is RouteStatus.CONFIG_SUPPORTED for entry in claude_subscription
    )  # ...but the gateway pass on api_key does not carry to it


def test_non_current_pin_trial_is_marked_on_the_page() -> None:
    page = render_markdown(compat.load())
    assert "CLI `1.6.1` — not the current pin (`1.5.47`)" in page


def test_committed_page_matches_regeneration() -> None:
    """docs/compatibility.md is generated; it must match a fresh render byte for byte."""
    assert render_markdown(compat.load()) == DOCS_PAGE.read_text()


# --- Rendering every status ------------------------------------------------


def test_render_shows_all_five_statuses() -> None:
    rows = [
        _smoke_row(),  # smoke_passed
        _smoke_row(
            protocol="responses",
            status="smoke_failed",
            trials=[_trial(passed=False, outcome="0/16 acceptance checks")],
        ),
        _config_row(),  # config_supported
        _config_row(
            protocol="provider_managed",
            auth="subscription",
            status="blocked",
            references=[],
            note=None,
            blocked_by="a test credential",
        ),
        _config_row(protocol="gemini", status="unsupported"),  # unsupported
    ]
    page = render_markdown([compat.RouteEntry.model_validate(row) for row in rows])
    for label in STATUS_LABELS.values():
        assert label in page
    assert "Blocked by: a test credential" in page


# --- Catalog validation rejects bad edits -----------------------------------


def test_duplicate_identity_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(CompatibilityError, match="duplicate route identity"):
        _load_synthetic(monkeypatch, _smoke_row(), _smoke_row())


def test_unknown_harness_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(CompatibilityError, match="unknown harness 'not-a-harness'"):
        _load_synthetic(monkeypatch, _smoke_row(harness="not-a-harness"))


def test_smoke_pass_without_trials_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(CompatibilityError, match="smoke route needs at least one trial"):
        _load_synthetic(monkeypatch, _smoke_row(trials=[]))


def test_pass_without_public_evidence_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(CompatibilityError, match="trial evidence URL must be https"):
        _load_synthetic(
            monkeypatch,
            _smoke_row(trials=[_trial(url="http://internal.example/run/1?token=x")]),
        )


def test_newer_failure_must_not_hide_behind_older_pass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trials = [
        _trial(date="2026-12-01", passed=True),
        _trial(
            date="2026-12-02",
            passed=False,
            outcome="hit the 1800 s agent timeout",
            run_id="20261202T000000Z-bad",
        ),
    ]
    with pytest.raises(CompatibilityError, match="needs its newest trial passing"):
        _load_synthetic(monkeypatch, _smoke_row(trials=trials))


def test_blocked_without_cause_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(CompatibilityError, match="blocked route needs blocked_by"):
        _load_synthetic(
            monkeypatch,
            _config_row(status="blocked", references=["docs/agents.md"], note="Blocked."),
        )


def test_config_supported_without_reference_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(CompatibilityError, match="needs a configuration reference"):
        _load_synthetic(monkeypatch, _config_row(references=[]))


def test_unsupported_without_note_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(CompatibilityError, match="needs a note explaining it"):
        _load_synthetic(monkeypatch, _config_row(status="unsupported", note=None))


def test_direct_route_without_provider_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(CompatibilityError, match="direct route must name its provider"):
        _load_synthetic(monkeypatch, _config_row(provider=None))


def test_protocol_required_unless_route_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(CompatibilityError, match="protocol is required unless"):
        _load_synthetic(monkeypatch, _config_row(protocol=None))


def test_provider_managed_never_pretends_to_be_a_custom_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(CompatibilityError, match="provider_managed is a direct-route"):
        _load_synthetic(
            monkeypatch,
            _config_row(route="custom_endpoint", protocol="provider_managed"),
        )


def test_non_smoke_row_cannot_carry_trials(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(CompatibilityError, match="only smoke routes carry trials"):
        _load_synthetic(
            monkeypatch,
            _config_row(status="config_supported", trials=[_trial()]),
        )


def test_smoke_failed_needs_its_newest_trial_failing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trials = [
        _trial(date="2026-12-01", passed=False, outcome="0/16"),
        _trial(date="2026-12-02", passed=True, run_id="20261202T000000Z-good"),
    ]
    with pytest.raises(CompatibilityError, match="needs its newest trial failing"):
        _load_synthetic(
            monkeypatch,
            _smoke_row(status="smoke_failed", trials=trials),
        )
