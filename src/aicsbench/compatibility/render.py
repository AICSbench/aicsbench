"""Render the compatibility catalog as the published Markdown page.

The page serves two audiences from one catalog: a flat route index a reader
filters by harness, provider, protocol, or status, and per-harness sections
that show each route's status with its evidence (configuration references, or
trial-by-trial smoke results with versions, model, and public links).
"""

from __future__ import annotations

from collections.abc import Sequence
from functools import lru_cache

from aicsbench.models.enums import AuthMode

from .models import (
    SMOKE_STATUSES,
    FailureCategory,
    Protocol,
    RouteEntry,
    RouteStatus,
    RouteType,
    TrialEvidence,
)

BLOB_BASE = "https://github.com/AICSbench/aicsbench/blob/main/"
AGENTS_DOC = f"{BLOB_BASE}docs/agents.md"
EVIDENCE_POLICY = f"{BLOB_BASE}CONTRIBUTING.md#smoke-test-evidence"

ROUTE_LABELS: dict[RouteType, str] = {
    RouteType.DIRECT: "Direct",
    RouteType.CUSTOM_ENDPOINT: "Custom endpoint",
}
PROTOCOL_LABELS: dict[Protocol, str] = {
    Protocol.CHAT: "Chat Completions",
    Protocol.RESPONSES: "OpenAI Responses",
    Protocol.ANTHROPIC: "Anthropic Messages",
    Protocol.GEMINI: "native Gemini",
    Protocol.PROVIDER_MANAGED: "provider-managed",
}
STATUS_LABELS: dict[RouteStatus, str] = {
    RouteStatus.SMOKE_PASSED: "Smoke passed",
    RouteStatus.CONFIG_SUPPORTED: "Config supported, untested",
    RouteStatus.SMOKE_FAILED: "Smoke failed",
    RouteStatus.BLOCKED: "Blocked",
    RouteStatus.UNSUPPORTED: "Unsupported",
}
AUTH_LABELS: dict[AuthMode, str] = {
    AuthMode.API_KEY: "API key",
    AuthMode.SUBSCRIPTION: "subscription",
}
FAILURE_LABELS: dict[FailureCategory, str] = {
    FailureCategory.ROUTING: "routing",
    FailureCategory.AUTH: "auth",
    FailureCategory.RATE_LIMIT: "rate-limit",
    FailureCategory.TIMEOUT: "timeout",
    FailureCategory.HARNESS: "harness",
    FailureCategory.TASK_ACCEPTANCE: "task-acceptance",
}
# Section anchors for each adapter's documentation on the agent docs page.
AGENTS_DOC_ANCHORS: dict[str, str] = {
    "aider": "#deepseek-harness-kimi-code-continue-and-aider",
    "agy": "#google-antigravity-agy",
    "amp": "#amp",
    "claude": "#built-in-agent-adapters",
    "cline": "#cline-cli",
    "codebuddy": "#codebuddy-cli",
    "codex": "#built-in-agent-adapters",
    "commandcode": "#command-code",
    "continue": "#deepseek-harness-kimi-code-continue-and-aider",
    "copilot": "#github-copilot-cli",
    "cursor": "#cursor-cli",
    "dsh": "#deepseek-harness-kimi-code-continue-and-aider",
    "goose": "#goose",
    "grok": "#xai-grok-build-grok",
    "junie": "#junie",
    "kilo": "#kilo-cli",
    "kimi": "#deepseek-harness-kimi-code-continue-and-aider",
    "mini": "#mini-swe-agent",
    "opencode": "#built-in-agent-adapters",
    "pi": "#pi",
    "qwen": "#qwen-code",
    "trae": "#trae-agent",
    "vibe": "#mistral-vibe",
}


@lru_cache(maxsize=1)
def _adapter_facts() -> dict[str, tuple[str, str, tuple[str, ...]]]:
    """Display name, pinned CLI version, and supported auth modes per adapter."""
    from aicsbench.agents import default_registry  # local: models stay import-light

    facts: dict[str, tuple[str, str, tuple[str, ...]]] = {}
    for name in default_registry.names():
        adapter = default_registry.get_class(name)()
        facts[name] = (
            str(adapter.display_name),
            str(adapter.cli_version),
            tuple(mode.value for mode in adapter.capabilities().supported_auth_modes),
        )
    return facts


def _protocol_order(protocol: Protocol | None) -> int:
    order = [Protocol.CHAT, Protocol.RESPONSES, Protocol.ANTHROPIC, Protocol.GEMINI]
    if protocol is None:
        return len(order) + 1
    if protocol is Protocol.PROVIDER_MANAGED:
        return len(order)
    return order.index(protocol)


def _entry_sort_key(entry: RouteEntry) -> tuple[str, str, int, int, int, str]:
    """Deterministic row order: route type, provider, protocol, auth mode."""
    return (
        entry.harness,
        ROUTE_LABELS[entry.route],
        0 if entry.provider else 1,
        _protocol_order(entry.protocol),
        0 if entry.auth is AuthMode.API_KEY else 1,
        entry.provider or "",
    )


def _reference_link(reference: str) -> str:
    if reference.startswith("https://"):
        return reference
    return f"{BLOB_BASE}{reference}"


def _provider_cell(entry: RouteEntry) -> str:
    if entry.provider is not None:
        return entry.provider
    return "any gateway" if entry.route is RouteType.CUSTOM_ENDPOINT else "—"


def _anchor(entry: RouteEntry) -> str:
    provider = entry.provider or "any"
    route = entry.route.value.replace("_", "-")
    protocol = entry.protocol.value if entry.protocol else "na"
    auth = entry.auth.value.replace("_", "-")
    return f"route-{entry.harness}-{provider}-{route}-{protocol}-{auth}"


def _trial_line(trial: TrialEvidence, current_pin: str) -> str:
    parts = [f"- **{trial.date.isoformat()}**"]
    if trial.run_id:
        parts.append(f"run `{trial.run_id}`")
    version = f"CLI `{trial.cli_version}`"
    if trial.cli_version != current_pin:
        version += f" — not the current pin (`{current_pin}`); the evidence applies to it"
    parts.append(version)
    parts.append(f"commit `{trial.commit}`")
    line = ", ".join(parts) + f": {trial.model} on `{trial.task}` / {trial.stack}"
    line += f", {trial.tooling} tooling, {trial.trial_count} trial"
    line += "s" if trial.trial_count > 1 else ""
    line += f", {trial.repair_count} repair"
    line += "s" if trial.repair_count != 1 else ""
    if trial.environment:
        line += f", {trial.environment}"
    verdict = trial.outcome if trial.passed else f"failed: {trial.outcome}"
    line += f" — **{verdict}**"
    if trial.failure:
        line += f" ({FAILURE_LABELS[trial.failure]} failure)"
    if trial.note:
        line += f" Note: {trial.note.rstrip('.')}"
    return f"{line}. [evidence]({_reference_link(trial.url)})"


def _evidence_block(entry: RouteEntry, current_pin: str) -> list[str]:
    label = " / ".join(
        (
            _provider_cell(entry),
            ROUTE_LABELS[entry.route].lower(),
            PROTOCOL_LABELS[entry.protocol] if entry.protocol else "any protocol",
            AUTH_LABELS[entry.auth],
        )
    )
    lines = [f'<a id="{_anchor(entry)}"></a>', f"#### {label} — {STATUS_LABELS[entry.status]}", ""]
    if entry.note:
        lines.append(f"{entry.note}")
        lines.append("")
    if entry.trials:
        trials = sorted(entry.trials, key=lambda t: (t.date, t.run_id or ""), reverse=True)
        lines.extend(_trial_line(trial, current_pin) for trial in trials)
    else:
        if entry.extra_auth:
            lines.append(f"Extra auth: {entry.extra_auth}")
            lines.append("")
        if entry.blocked_by:
            lines.append(f"Blocked by: {entry.blocked_by}")
            lines.append("")
        for reference in entry.references:
            lines.append(f"- Reference: [{reference}]({_reference_link(reference)})")
    lines.append("")
    return lines


def _harness_section(harness: str, entries: Sequence[RouteEntry]) -> list[str]:
    facts = _adapter_facts()
    display, cli_version, auth_modes = facts[harness]
    rows = sorted(entries, key=_entry_sort_key)
    lines = [f'<a id="harness-{harness}"></a>', f"## {display} (`{harness}`)", ""]
    auth_list = " or ".join(AUTH_LABELS[AuthMode(mode)] for mode in auth_modes)
    docs = f"{AGENTS_DOC}{AGENTS_DOC_ANCHORS.get(harness, '')}"
    lines.append(
        f"Adapter `{harness}` · pinned CLI `{cli_version}` · auth: {auth_list} · "
        f"[adapter docs]({docs})"
    )
    lines.append("")
    lines.append("| Provider / gateway | Route | Protocol | Auth mode | Status | Evidence |")
    lines.append("| --- | --- | --- | --- | --- | --- |")
    for entry in rows:
        if entry.trials:
            plural = "s" if len(entry.trials) > 1 else ""
            evidence = f"[{len(entry.trials)} trial{plural}](#{_anchor(entry)})"
        elif entry.references:
            first = entry.references[0]
            evidence = f"[reference]({_reference_link(first)})"
        else:
            evidence = "—"
        status = (
            f"**{STATUS_LABELS[entry.status]}**"
            if entry.status in SMOKE_STATUSES
            else (STATUS_LABELS[entry.status])
        )
        lines.append(
            "| "
            + " | ".join(
                (
                    _provider_cell(entry),
                    ROUTE_LABELS[entry.route],
                    PROTOCOL_LABELS[entry.protocol] if entry.protocol else "—",
                    AUTH_LABELS[entry.auth],
                    status,
                    evidence,
                )
            )
            + " |"
        )
    lines.append("")
    for entry in rows:
        lines.extend(_evidence_block(entry, cli_version))
    return lines


def _counts(entries: Sequence[RouteEntry]) -> dict[RouteStatus, int]:
    counts = {status: 0 for status in RouteStatus}
    for entry in entries:
        counts[entry.status] += 1
    return counts


def render_markdown(entries: Sequence[RouteEntry]) -> str:
    """Render the whole compatibility page: index, then per-harness evidence."""
    facts = _adapter_facts()
    counts = _counts(entries)
    by_harness: dict[str, list[RouteEntry]] = {}
    for entry in entries:
        by_harness.setdefault(entry.harness, []).append(entry)

    lines: list[str] = [
        "# Harness, provider, and protocol compatibility",
        "",
        "<!-- Generated by scripts/gen_compatibility_docs.py from"
        " src/aicsbench/compatibility/catalog.yaml; do not edit. -->",
        "",
        "One public answer to *can I run this harness with my provider or gateway in"
        " AICSbench?* A route is one harness × provider or gateway × route type ×"
        " protocol × auth mode, and each row's status applies to that row only: a"
        " smoke pass never carries to another protocol, auth mode, or CLI pin, and"
        " direct-provider results say nothing about gateways. Rows the adapter and"
        " docs do not cover are omitted rather than guessed.",
        "",
        "Smoke evidence is a route check, not a benchmark result: it says a pinned"
        " harness completed one headless `url-shortener-api`-style trial on that"
        " route and passed the acceptance checks. It says nothing about speed or"
        " quality, and it covers exactly the model recorded with the trial — a pass"
        " on one model does not imply every model on that provider works.",
        "",
        "| Status | Meaning |",
        "| --- | --- |",
        "| **Smoke passed** | A pinned harness completed a real headless AICSbench"
        " trial on this route and passed the acceptance checks. |",
        "| Config supported, untested | The adapter and provider documentation"
        " support the route, but no qualifying trial exists. |",
        "| **Smoke failed** | A trial ran and failed; the category is shown when"
        " known. A task failure alone does not prove the route incompatible. |",
        "| Blocked | A prerequisite prevented the trial (a missing session or"
        " credential). The row says what would unblock it. |",
        "| Unsupported | The current adapter rejects or cannot express the route. |",
        "",
        f"The catalog tracks {len(entries)} routes:"
        f" {counts[RouteStatus.SMOKE_PASSED]} smoke passed,"
        f" {counts[RouteStatus.CONFIG_SUPPORTED]} config supported,"
        f" {counts[RouteStatus.SMOKE_FAILED]} smoke failed,"
        f" {counts[RouteStatus.BLOCKED]} blocked,"
        f" {counts[RouteStatus.UNSUPPORTED]} unsupported. Failed trials stay on their"
        " route's evidence list, newest first, so a newer failure can never hide"
        " behind an older pass.",
        "",
        f"Trials link the public PR evidence comment (never keys, private URLs, or"
        f" raw logs; see the [smoke-test evidence policy]({EVIDENCE_POLICY})). When a"
        " harness pin changes, mark the route's evidence as applying to the older"
        " version and re-run a trial before trusting the route again.",
        "",
        "## Route index",
        "",
        "| Harness | Provider / gateway | Route | Protocol | Auth mode | Status |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    ordered = sorted(entries, key=lambda e: (facts[e.harness][0].lower(), _entry_sort_key(e)))
    for entry in ordered:
        lines.append(
            "| "
            + " | ".join(
                (
                    f"[{entry.harness}](#harness-{entry.harness})",
                    _provider_cell(entry),
                    ROUTE_LABELS[entry.route],
                    PROTOCOL_LABELS[entry.protocol] if entry.protocol else "—",
                    AUTH_LABELS[entry.auth],
                    STATUS_LABELS[entry.status],
                )
            )
            + " |"
        )
    lines.append("")
    for harness in sorted(by_harness, key=lambda name: facts[name][0].lower()):
        lines.extend(_harness_section(harness, by_harness[harness]))
    return "\n".join(lines).rstrip() + "\n"
