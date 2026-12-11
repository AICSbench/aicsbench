"""The checked-in compatibility route catalog and its validation.

``catalog.yaml`` is data, not code: one row per route a harness can take to a
model, each with a status and the public evidence behind it. :func:`load`
parses and validates it (one :class:`~aicsbench.errors.CompatibilityError`
listing every problem), and :func:`render_markdown` publishes it as
``docs/compatibility.md``.

Smoke evidence and benchmark rankings stay separate: a trial here says a
route worked once at a pinned version, nothing about how fast or how well.
"""

from __future__ import annotations

from importlib.resources import files
from typing import Any

import yaml
from pydantic import ValidationError

from aicsbench.errors import CompatibilityError

from .models import SMOKE_STATUSES, RouteEntry, RouteStatus

CATALOG_FILE = "catalog.yaml"

__all__ = [
    "CATALOG_FILE",
    "CompatibilityError",
    "RouteEntry",
    "RouteStatus",
    "SMOKE_STATUSES",
    "load",
    "load_catalog_yaml",
]


def load_catalog_yaml() -> Any:
    """The raw parsed catalog YAML shipped inside the package."""
    return yaml.safe_load(files(__package__).joinpath(CATALOG_FILE).read_text())


def _cross_validate(entries: list[RouteEntry]) -> None:
    """Registry and duplicate checks that need the whole catalog at once."""
    from aicsbench.agents import default_registry  # local: keeps model imports light

    problems: list[str] = []
    known = set(default_registry.names())
    seen: dict[tuple[str, str | None, Any, Any, Any], str] = {}
    for entry in entries:
        if entry.harness not in known:
            problems.append(f"unknown harness '{entry.harness}' (not a registered adapter)")
        label = (
            f"{entry.harness} / {entry.provider or 'any'} / {entry.route.value} / "
            f"{entry.protocol.value if entry.protocol else '-'} / {entry.auth.value}"
        )
        first = seen.get(entry.identity)
        if first is not None:
            problems.append(f"duplicate route identity: {label} (also {first})")
        else:
            seen[entry.identity] = label
        if entry.status in SMOKE_STATUSES and not entry.trials:
            problems.append(f"smoke route without trials: {label}")
    if problems:
        raise CompatibilityError(
            "compatibility catalog is invalid:\n" + "\n".join(f"- {p}" for p in problems)
        )


def load() -> list[RouteEntry]:
    """Parse and fully validate the bundled catalog.

    Raises:
        CompatibilityError: every problem at once, so one edit can fix them all.
    """
    raw = load_catalog_yaml()
    if not isinstance(raw, dict) or not isinstance(raw.get("entries"), list):
        raise CompatibilityError(
            f"{CATALOG_FILE} must be a mapping with an 'entries' list of routes"
        )
    entries: list[RouteEntry] = []
    problems: list[str] = []
    for index, item in enumerate(raw["entries"]):
        try:
            entries.append(RouteEntry.model_validate(item))
        except ValidationError as error:
            problems.extend(
                f"entry {index + 1} ({(item or {}).get('harness', '?')}): {line}"
                for line in str(error).splitlines()
                if line.strip()
            )
    if problems:
        raise CompatibilityError(
            "compatibility catalog is invalid:\n" + "\n".join(f"- {p}" for p in problems)
        )
    _cross_validate(entries)
    return entries
