"""The scheduled harness upgrade script: coverage of the registry and offline bumps."""

from __future__ import annotations

import importlib.util
import json
import shutil
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from aicsbench.agents.registry import default_registry

ROOT = Path(__file__).resolve().parents[1]


def _load() -> ModuleType:
    path = ROOT / "scripts" / "upgrade_harnesses.py"
    spec = importlib.util.spec_from_file_location("upgrade_harnesses", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve annotations through it
    spec.loader.exec_module(module)
    return module


upgrade = _load()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A copy of the files the script reads and rewrites."""
    for relative in ("src/aicsbench/agents", "docs"):
        shutil.copytree(ROOT / relative, tmp_path / relative)
    (tmp_path / "tests").mkdir()
    for path in (ROOT / "tests").glob("*.py"):
        shutil.copy(path, tmp_path / "tests" / path.name)
    return tmp_path


def test_every_registered_harness_is_upgraded_or_listed_as_manual() -> None:
    covered = {h.name for h in upgrade.HARNESSES}
    assert not covered & set(upgrade.MANUAL)
    assert covered | set(upgrade.MANUAL) == set(default_registry.names())


def test_each_pin_is_read_from_its_adapter() -> None:
    for harness in upgrade.HARNESSES:
        adapter = default_registry.get_class(harness.name)
        assert adapter.__name__ == harness.adapter
        assert upgrade.read_pin(harness) == getattr(adapter, "cli_version", None)


def _harness(name: str) -> Any:
    return next(h for h in upgrade.HARNESSES if h.name == name)


def test_bump_moves_the_pin_docs_and_tests_together(repo: Path) -> None:
    # Read the pins first, so the test holds whatever the current pins are.
    old_codebuddy = upgrade.read_pin(_harness("codebuddy"), repo)
    pi_pin = upgrade.read_pin(_harness("pi"), repo)
    outcomes = upgrade.check(
        [_harness(name) for name in ("codebuddy", "junie", "vibe")],
        {"codebuddy": "99999.0.0", "junie": "999999.1", "vibe": "99999.9.9"},
        write=True,
        root=repo,
    )
    assert all(o.bumped and o.error is None for o in outcomes)

    assert (
        'cli_version: ClassVar[str] = "99999.0.0"'
        in (repo / "src/aicsbench/agents/codebuddy.py").read_text()
    )
    docs = (repo / "docs/agents.md").read_text()
    assert "`@tencent-ai/codebuddy-code@99999.0.0`" in docs
    assert f"@tencent-ai/codebuddy-code@{old_codebuddy}`" not in docs
    assert "Junie CLI `999999.1`" in docs
    assert "`mistral-vibe==99999.9.9`" in docs
    assert "installs Vibe **99999.9.9**" in docs

    tests = (repo / "tests/test_builtin_adapters.py").read_text()
    assert 'layer.cli_version == "99999.0.0"' in tests
    assert "junie-release-999999.1-linux-$arch.zip" in tests
    assert '"mistral-vibe==99999.9.9"' in (repo / "tests/test_new_harnesses.py").read_text()
    # Only the bumped adapters' tests change: another adapter's pin stays put.
    assert f'layer.cli_version == "{pi_pin}"' in tests


@pytest.mark.parametrize("stage", ["write", "replace"])
def test_a_failed_write_leaves_every_file_as_it_was(
    repo: Path, monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    codex = _harness("codex")
    old = upgrade.read_pin(codex, repo)
    paths = [repo / "src/aicsbench/agents/codex.py", repo / "docs/agents.md"]
    before = [path.read_text() for path in paths]

    if stage == "write":
        # The staged copy of the docs is cut short, then the disk fills up.
        real_write = Path.write_text

        def failing_write(self: Path, data: str, *args: Any, **kwargs: Any) -> int:
            if self.name.startswith(".agents.md") and "99999.0.0" in data:
                real_write(self, data[:10])
                raise OSError("disk full")
            return real_write(self, data, *args, **kwargs)

        monkeypatch.setattr(Path, "write_text", failing_write)
    else:
        real_replace = upgrade.os.replace

        def failing_replace(src: Any, dst: Any) -> None:
            if Path(dst).name == "agents.md":
                raise OSError("disk full")
            real_replace(src, dst)

        monkeypatch.setattr(upgrade.os, "replace", failing_replace)
    [outcome] = upgrade.check([codex], {"codex": "99999.0.0"}, write=True, root=repo)
    monkeypatch.undo()

    assert outcome.error is not None and "disk full" in outcome.error
    assert [path.read_text() for path in paths] == before
    assert upgrade.read_pin(codex, repo) == old
    assert not list(repo.rglob("*.upgrade-tmp"))


@pytest.mark.parametrize(
    ("name", "candidate"),
    [
        # Offline, nothing says whether one commit descends from the other.
        ("trae", "0123456789abcdef0123456789abcdef01234567"),
        # A different build from the same day: its hash gives no order.
        ("cursor", None),
    ],
)
def test_unordered_candidates_are_not_bumped(repo: Path, name: str, candidate: str | None) -> None:
    harness = _harness(name)
    pinned = upgrade.read_pin(harness, repo)
    if candidate is None:
        candidate = f"{pinned[:10]}-0000000"
    [outcome] = upgrade.check([harness], {name: candidate}, write=True, root=repo)
    assert not outcome.bumped and outcome.error is not None
    assert upgrade.read_pin(harness, repo) == pinned


def test_dry_run_and_older_versions_change_nothing(repo: Path) -> None:
    before = (repo / "src/aicsbench/agents/codex.py").read_text()
    codex = _harness("codex")
    pinned = upgrade.read_pin(codex, repo)

    [dry] = upgrade.check([codex], {"codex": "999.0.0"}, write=False, root=repo)
    assert dry.bumped and dry.latest == "999.0.0"
    [older] = upgrade.check([codex], {"codex": "0.0.1"}, write=True, root=repo)
    assert not older.bumped and older.error is None

    assert (repo / "src/aicsbench/agents/codex.py").read_text() == before
    assert upgrade.read_pin(codex, repo) == pinned


def test_summary_lists_bumps_failures_and_manual_harnesses() -> None:
    codex, pi = (h for h in upgrade.HARNESSES if h.name in {"codex", "pi"})
    report = upgrade.summarize(
        [
            upgrade.Outcome(codex, "1.0.0", latest="1.1.0"),
            upgrade.Outcome(pi, "1.0.0", error="HTTPError: 503"),
        ],
        write=True,
    )
    assert "| `codex` | `1.0.0` | `1.1.0` |" in report
    assert "`pi`: HTTPError: 503" in report
    assert all(f"`{name}`" in report for name in upgrade.MANUAL)


def test_github_release_skips_releases_without_the_installed_assets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def release(tag: str, *assets: str) -> dict[str, Any]:
        return {"tag_name": tag, "assets": [{"name": name} for name in assets]}

    # Newest first: a nightly build and a draft sit above the stable release.
    pages = {
        1: [
            release("4300.0", "junie-nightly-4300.0-linux-amd64.zip"),
            {**release("4299.9", *_junie_assets("4299.9")), "draft": True},
            release("4289.3", *_junie_assets("4289.3")),
            release("4231.3", *_junie_assets("4231.3")),
        ],
        2: [],
    }

    def fake_get(url: str, accept: str = "application/json") -> bytes:
        page = int(url.rsplit("page=", 1)[1])
        return json.dumps(pages[page]).encode()

    monkeypatch.setattr(upgrade, "_get", fake_get)
    assert upgrade.latest_version(_harness("junie")) == "4289.3"


def _junie_assets(version: str) -> tuple[str, ...]:
    return tuple(f"junie-release-{version}-linux-{arch}.zip" for arch in ("amd64", "aarch64"))
