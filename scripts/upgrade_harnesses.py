#!/usr/bin/env python3
"""Check the pinned harness CLIs for newer upstream releases and bump the pins.

Each harness adapter pins the exact CLI version its image layer installs. This
script asks each harness's upstream (npm, PyPI, GitHub releases or commits, or
the vendor's install script) for the newest release and, with ``--write``,
moves the pin forward together with its copies: the adapter's ``cli_version``,
the install spec in ``docs/agents.md``, and the version literals in the tests
that exercise that adapter. A version is only ever moved forward.

Usage:
    python scripts/upgrade_harnesses.py                   # report only
    python scripts/upgrade_harnesses.py --write           # apply the bumps
    python scripts/upgrade_harnesses.py --only codex --write
    python scripts/upgrade_harnesses.py --latest codex=0.200.0 --write

``--latest NAME=VERSION`` stands in for the upstream lookup of one harness, so
the rewrite can be tried and tested without the network. ``--summary PATH``
writes a Markdown report (used as the upgrade pull request's body).

Set ``GITHUB_TOKEN`` (or ``GH_TOKEN``) to raise the GitHub API rate limit.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from packaging.version import InvalidVersion, Version

ROOT = Path(__file__).resolve().parents[1]
AGENTS_DIR = Path("src/aicsbench/agents")
DOC_FILES = (Path("docs/agents.md"),)
TEST_GLOBS = ("tests/*.py", "tests/integration/*.py")
USER_AGENT = "aicsbench-harness-upgrade"

Source = Literal["npm", "pypi", "github-release", "github-commit", "cursor"]


@dataclass(frozen=True)
class Harness:
    """One adapter whose pinned CLI version this script keeps current."""

    name: str
    """Registry name, e.g. ``"codex"``."""
    adapter: str
    """Adapter class name; test functions that mention it carry its version."""
    module: str
    """File stem under ``src/aicsbench/agents``."""
    source: Source
    package: str
    """npm or PyPI package name, or ``owner/repo`` on GitHub."""
    constant: str | None = None
    """Module-level constant holding the pin, when it is not the class's own."""
    tag_prefix: str = ""
    """Prefix of the GitHub release tag in front of the version, e.g. ``v``."""
    assets: tuple[str, ...] = ()
    """Release assets (``{version}`` placeholder) that must exist before a bump."""
    doc_specs: tuple[str, ...] = ()
    """Extra ``{version}`` templates naming the pin in the docs."""

    @property
    def path(self) -> Path:
        return AGENTS_DIR / f"{self.module}.py"

    def specs(self) -> tuple[str, ...]:
        """Templates for the install spec as it is written in the docs."""
        if self.source == "npm":
            base: tuple[str, ...] = (f"{self.package}@{{version}}",)
        elif self.source == "pypi":
            base = (f"{self.package}=={{version}}",)
        else:
            base = ()
        return base + self.doc_specs

    def link(self, version: str, old: str) -> str:
        if self.source == "npm":
            return f"https://www.npmjs.com/package/{self.package}/v/{version}"
        if self.source == "pypi":
            return f"https://pypi.org/project/{self.package}/{version}/"
        if self.source == "github-release":
            return f"https://github.com/{self.package}/releases/tag/{self.tag_prefix}{version}"
        if self.source == "github-commit":
            return f"https://github.com/{self.package}/compare/{old}...{version}"
        return "https://cursor.com/changelog"


def _npm(name: str, adapter: str, module: str, package: str) -> Harness:
    return Harness(name, adapter, module, "npm", package)


HARNESSES: tuple[Harness, ...] = (
    _npm("claude", "ClaudeCodeAdapter", "claude_code", "@anthropic-ai/claude-code"),
    _npm("codex", "CodexAdapter", "codex", "@openai/codex"),
    _npm("opencode", "OpenCodeAdapter", "opencode", "opencode-ai"),
    _npm("amp", "AmpAdapter", "amp", "@ampcode/cli"),
    _npm("copilot", "CopilotAdapter", "copilot", "@github/copilot"),
    _npm("kilo", "KiloAdapter", "kilo", "@kilocode/cli"),
    _npm("pi", "PiAdapter", "pi", "@earendil-works/pi-coding-agent"),
    _npm("qwen", "QwenCodeAdapter", "qwen", "@qwen-code/qwen-code"),
    _npm("codebuddy", "CodeBuddyAdapter", "codebuddy", "@tencent-ai/codebuddy-code"),
    _npm("cline", "ClineAdapter", "cline", "cline"),
    _npm("commandcode", "CommandCodeAdapter", "commandcode", "command-code"),
    _npm("dsh", "DeepSeekHarnessAdapter", "gateway", "@deepseek-ai/dsh"),
    _npm("kimi", "KimiCodeAdapter", "gateway", "@moonshot-ai/kimi-code"),
    _npm("continue", "ContinueAdapter", "gateway", "@continuedev/cli"),
    _npm("xkcode", "XKcodeAdapter", "xkcode", "@xkiro/code"),
    _npm("mimo", "MimoAdapter", "mimo", "@mimo-ai/cli"),
    Harness(
        "jcode",
        "JcodeAdapter",
        "jcode",
        "github-release",
        "1jehuang/jcode",
        tag_prefix="v",
        assets=("jcode-linux-x86_64.tar.gz", "jcode-linux-aarch64.tar.gz"),
    ),
    Harness(
        "vibe",
        "VibeAdapter",
        "vibe",
        "pypi",
        "mistral-vibe",
        doc_specs=("installs Vibe **{version}**",),
    ),
    Harness("mini", "MiniSweAgentAdapter", "mini_swe", "pypi", "mini-swe-agent"),
    Harness("aider", "AiderAdapter", "gateway", "pypi", "aider-chat"),
    Harness(
        "goose",
        "GooseAdapter",
        "goose",
        "github-release",
        "aaif-goose/goose",
        tag_prefix="v",
        assets=(
            "goose-x86_64-unknown-linux-gnu.tar.gz",
            "goose-aarch64-unknown-linux-gnu.tar.gz",
        ),
        doc_specs=(
            "Goose CLI `{version}`",
            "**{version}** from the official release tarball",
        ),
    ),
    Harness(
        "junie",
        "JunieAdapter",
        "junie",
        "github-release",
        "JetBrains/junie",
        assets=(
            "junie-release-{version}-linux-amd64.zip",
            "junie-release-{version}-linux-aarch64.zip",
        ),
        doc_specs=("Junie CLI `{version}`",),
    ),
    Harness("trae", "TraeAgentAdapter", "trae", "github-commit", "bytedance/trae-agent"),
    Harness(
        "cursor",
        "CursorAdapter",
        "cursor",
        "cursor",
        "https://cursor.com/install",
        constant="_CURSOR_VERSION",
        doc_specs=("Cursor CLI `{version}`", "Cursor CLI **{version}**"),
    ),
)

MANUAL: dict[str, str] = {
    "grok": (
        "the pin is a direct binary URL with no confirmed machine-readable "
        "source for the newest version; bump GROK_VERSION by hand"
    ),
    "agy": (
        "the pin is a release id with per-architecture SHA-512 digests from "
        "the release manifest; bump and re-verify them by hand"
    ),
    "zcode": "the Linux build uses a source tag and a separate CLI version; bump both by hand",
}
"""Registered harnesses this script deliberately leaves to a human, and why."""


# -- reading and writing pins -------------------------------------------------------

_CLASS_PIN = re.compile(r'^\s+cli_version(?:: ClassVar\[str\])? = "(?P<version>[^"]+)"$')


def _pin_line(harness: Harness, lines: Sequence[str]) -> tuple[int, str]:
    if harness.constant is not None:
        constant = re.compile(rf'^{re.escape(harness.constant)} = "(?P<version>[^"]+)"$')
        found = [(i, m["version"]) for i, line in enumerate(lines) if (m := constant.match(line))]
    else:
        header = re.compile(rf"^class {re.escape(harness.adapter)}\(")
        start = next((i for i, line in enumerate(lines) if header.match(line)), None)
        if start is None:
            raise ValueError(f"{harness.path}: class {harness.adapter} not found")
        found = []
        for i in range(start + 1, len(lines)):
            if lines[i].startswith(("class ", "@", "def ")):
                break
            if m := _CLASS_PIN.match(lines[i]):
                found.append((i, m["version"]))
                break
    if len(found) != 1:
        raise ValueError(f"{harness.path}: expected one pin for {harness.name}, found {found}")
    return found[0]


def read_pin(harness: Harness, root: Path = ROOT) -> str:
    lines = (root / harness.path).read_text().splitlines()
    return _pin_line(harness, lines)[1]


def _boundary(literal: str) -> re.Pattern[str]:
    """Match ``literal`` only as a whole version, not inside a longer one."""
    return re.compile(
        rf"(?<![0-9.]){re.escape(literal)}"
        r"(?![0-9]|\.[0-9]|-(?:rc|alpha|beta|pre|next|canary|dev)\b)"
    )


def _spec_pattern(template: str, version: str) -> re.Pattern[str]:
    spec = template.replace("{version}", version)
    return re.compile(
        rf"(?<![\w@/.-]){re.escape(spec)}"
        r"(?![0-9]|\.[0-9]|-(?:rc|alpha|beta|pre|next|canary|dev)\b)"
    )


def _rewrite_tests(text: str, adapter: str, old: str, new: str) -> str:
    """Replace ``old`` inside the top-level test functions that mention ``adapter``."""
    tree = ast.parse(text)
    mention = re.compile(rf"\b{re.escape(adapter)}\b")
    token = _boundary(old)
    lines = text.splitlines(keepends=True)
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        start = min([node.lineno, *(d.lineno for d in node.decorator_list)]) - 1
        end = node.end_lineno if node.end_lineno is not None else node.lineno
        if mention.search("".join(lines[start:end])):
            for i in range(start, end):
                # Comments record what was checked by hand; leave them as written.
                if not lines[i].lstrip().startswith("#"):
                    lines[i] = token.sub(new, lines[i])
    return "".join(lines)


def apply_bump(harness: Harness, old: str, new: str, root: Path = ROOT) -> list[Path]:
    """Move ``harness`` from ``old`` to ``new``; return the files changed.

    Every new file text is prepared before anything is written, and the files
    already written are restored if a later write fails, so the pin, docs and
    tests either all move or all stay put.
    """
    planned: dict[Path, tuple[str, str]] = {}  # relative path -> (original, new text)

    source = root / harness.path
    original = source.read_text()
    lines = original.splitlines(keepends=True)
    index, current = _pin_line(harness, [line.rstrip("\n") for line in lines])
    if current != old:
        raise ValueError(f"{harness.name}: pinned {current}, expected {old}")
    lines[index] = lines[index].replace(f'"{old}"', f'"{new}"', 1)
    planned[harness.path] = (original, "".join(lines))

    for doc in DOC_FILES:
        path = root / doc
        if not path.exists():
            continue
        text = original = path.read_text()
        for template in harness.specs():
            text = _spec_pattern(template, old).sub(template.replace("{version}", new), text)
        if text != original:
            planned[doc] = (original, text)

    for pattern in TEST_GLOBS:
        for path in sorted(root.glob(pattern)):
            original = path.read_text()
            text = _rewrite_tests(original, harness.adapter, old, new)
            if text != original:
                planned[path.relative_to(root)] = (original, text)

    written: list[Path] = []
    try:
        for relative, (_, text) in planned.items():
            _replace(root / relative, text)
            written.append(relative)
        if read_pin(harness, root) != new:
            raise ValueError(f"{harness.name}: pin did not move to {new}")
    except BaseException as error:
        unrestored: list[str] = []
        for relative in written:
            try:
                _replace(root / relative, planned[relative][0])
            except OSError as restore_error:
                unrestored.append(f"{relative} ({restore_error})")
        if unrestored:
            raise RuntimeError(
                f"{harness.name}: bump failed ({error}) and could not restore "
                + ", ".join(unrestored)
            ) from error
        raise
    return written


def _replace(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` in one step: a failed write leaves the old file whole."""
    staged = path.with_name(f".{path.name}.upgrade-tmp")
    try:
        staged.write_text(text)
        os.replace(staged, path)
    finally:
        staged.unlink(missing_ok=True)


def leftover_mentions(harness: Harness, old: str, root: Path = ROOT) -> list[str]:
    """Places that still name the old version after a bump, for the reviewer."""
    token = _boundary(old)
    names = re.compile(rf"\b{re.escape(harness.name)}\b|{re.escape(harness.package)}", re.I)
    found: list[str] = []
    for relative in (harness.path, *DOC_FILES):
        path = root / relative
        if not path.exists():
            continue
        in_docs = relative in DOC_FILES
        for number, line in enumerate(path.read_text().splitlines(), start=1):
            # The docs list many harnesses; count only lines about this one.
            if token.search(line) and (not in_docs or names.search(line)):
                found.append(f"{relative}:{number}")
    return found


# -- upstream lookups ---------------------------------------------------------------


def _get(url: str, accept: str = "application/json") -> bytes:
    headers = {"Accept": accept, "User-Agent": USER_AGENT}
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token and urllib.parse.urlparse(url).hostname == "api.github.com":
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=60) as response:
        body: bytes = response.read()
    return body


def _json(url: str) -> dict[str, Any]:
    payload = json.loads(_get(url))
    if not isinstance(payload, dict):
        raise ValueError(f"{url} returned a non-object response")
    return payload


def _parse(version: str) -> Version | None:
    try:
        return Version(version)
    except InvalidVersion:
        return None


def _npm_latest(package: str) -> str:
    manifest = _json(f"https://registry.npmjs.org/{package}/latest")
    if manifest.get("deprecated"):
        raise ValueError(f"{package}@{manifest.get('version')} is deprecated")
    return str(manifest["version"])


def _npm_published(package: str) -> dict[str, str]:
    times = _json(f"https://registry.npmjs.org/{package}").get("time")
    if not isinstance(times, dict):
        raise ValueError(f"{package}: registry response has no publish times")
    return {str(k): str(v) for k, v in times.items()}


def _pypi_latest(package: str) -> str:
    payload = _json(f"https://pypi.org/pypi/{package}/json")
    version = str(payload["info"]["version"])
    files = payload.get("releases", {}).get(version, [])
    if not files or all(f.get("yanked") for f in files):
        raise ValueError(f"{package}=={version} has no installable files")
    return version


def _github_release(harness: Harness, pages: int = 3) -> str:
    """The newest published release that carries every required asset.

    ``releases/latest`` is not enough: some projects (Junie) publish nightly
    builds as ordinary releases, so the newest release is often one whose
    assets the adapter does not install. Releases are listed newest first.
    """
    seen = 0
    for page in range(1, pages + 1):
        url = f"https://api.github.com/repos/{harness.package}/releases?per_page=100&page={page}"
        releases = json.loads(_get(url))
        if not isinstance(releases, list) or not releases:
            break
        for release in releases:
            seen += 1
            tag = str(release.get("tag_name", ""))
            if release.get("draft") or release.get("prerelease"):
                continue
            if not tag.startswith(harness.tag_prefix):
                continue
            version = tag[len(harness.tag_prefix) :]
            names = {str(asset.get("name")) for asset in release.get("assets", [])}
            if all(t.replace("{version}", version) in names for t in harness.assets):
                return version
    raise ValueError(f"{harness.package}: none of the newest {seen} releases has {harness.assets}")


def _github_head(repo: str) -> str:
    return str(_json(f"https://api.github.com/repos/{repo}/commits/HEAD")["sha"])


_CURSOR_URL = re.compile(r"downloads\.cursor\.com/lab/(\d{4}\.\d{2}\.\d{2}-[0-9a-f]+)/")


def _cursor_latest(url: str) -> str:
    script = _get(url, accept="text/plain").decode()
    versions = set(_CURSOR_URL.findall(script))
    if len(versions) != 1:
        raise ValueError(f"expected one Cursor build in the install script, found {versions}")
    return str(versions.pop())


def latest_version(harness: Harness) -> str:
    if harness.source == "npm":
        return _npm_latest(harness.package)
    if harness.source == "pypi":
        return _pypi_latest(harness.package)
    if harness.source == "github-release":
        return _github_release(harness)
    if harness.source == "github-commit":
        return _github_head(harness.package)
    return _cursor_latest(harness.package)


def is_newer(harness: Harness, current: str, candidate: str, *, offline: bool = False) -> bool:
    """Whether ``candidate`` is a later release than ``current`` (never a downgrade)."""
    if candidate == current:
        return False
    if harness.source == "github-commit":
        if offline:
            # Only GitHub can tell whether one commit descends from another.
            raise ValueError("cannot order commits offline; bump this pin by hand")
        compare = _json(
            f"https://api.github.com/repos/{harness.package}/compare/{current}...{candidate}"
        )
        return compare.get("status") == "ahead"
    if harness.source == "cursor":
        # Builds are named by date and hash; the hash says nothing about order,
        # so two different builds from the same day are left to a human.
        if candidate[:10] == current[:10]:
            raise ValueError(f"cannot order same-day builds {current} and {candidate}")
        return candidate[:10] > current[:10]
    old, new = _parse(current), _parse(candidate)
    if old is not None and new is not None:
        return new > old
    if harness.source == "npm" and not offline:
        published = _npm_published(harness.package)
        return published.get(candidate, "") > published.get(current, "")
    raise ValueError(f"cannot order {current!r} and {candidate!r}")


# -- the run ------------------------------------------------------------------------


@dataclass
class Outcome:
    harness: Harness
    current: str
    latest: str | None = None
    error: str | None = None
    leftovers: tuple[str, ...] = ()

    @property
    def bumped(self) -> bool:
        return self.latest is not None and self.error is None


def check(
    harnesses: Iterable[Harness],
    overrides: dict[str, str],
    *,
    write: bool,
    root: Path = ROOT,
) -> list[Outcome]:
    outcomes: list[Outcome] = []
    for harness in harnesses:
        outcome = Outcome(harness, read_pin(harness, root))
        try:
            offline = harness.name in overrides
            candidate = overrides.get(harness.name) or latest_version(harness)
            if is_newer(harness, outcome.current, candidate, offline=offline):
                outcome.latest = candidate
                if write:
                    apply_bump(harness, outcome.current, candidate, root)
                    outcome.leftovers = tuple(leftover_mentions(harness, outcome.current, root))
        except Exception as exc:  # one failing upstream must not stop the others
            outcome.error = f"{type(exc).__name__}: {exc}"
        outcomes.append(outcome)
    return outcomes


def _short(version: str) -> str:
    return version[:12] if re.fullmatch(r"[0-9a-f]{40}", version) else version


def summarize(outcomes: Sequence[Outcome], *, write: bool) -> str:
    bumped = [o for o in outcomes if o.bumped]
    failed = [o for o in outcomes if o.error]
    lines: list[str] = []
    if bumped:
        verb = "Bumps" if write else "Would bump"
        lines += [
            f"{verb} {len(bumped)} pinned harness CLI(s) to the newest upstream release.",
            "",
            "| Harness | From | To | Release |",
            "| --- | --- | --- | --- |",
        ]
        for o in bumped:
            assert o.latest is not None
            link = o.harness.link(o.latest, o.current)
            lines.append(
                f"| `{o.harness.name}` | `{_short(o.current)}` | `{_short(o.latest)}` | {link} |"
            )
    else:
        lines.append("Every checked harness is already on its newest upstream release.")
    current = [o for o in outcomes if not o.bumped and not o.error]
    if current:
        lines += ["", "Already current: " + ", ".join(f"`{o.harness.name}`" for o in current)]
    if failed:
        lines += ["", "**Could not check** (left unchanged):"]
        lines += [f"- `{o.harness.name}`: {o.error}" for o in failed]
    lines += ["", "**Not checked automatically:**"]
    lines += [f"- `{name}`: {reason}" for name, reason in sorted(MANUAL.items())]
    leftovers = [(o.harness.name, spot) for o in bumped for spot in o.leftovers]
    if leftovers:
        lines += ["", "**Still names the old version** (comments or notes to re-check):"]
        lines += [f"- `{name}`: `{spot}`" for name, spot in leftovers]
    if bumped:
        lines += [
            "",
            "Before merging, re-check `docs/agents.md` for each bumped harness (flags, "
            "output format, config keys) and smoke test it as CONTRIBUTING.md describes. "
            "A changed harness version also changes the `harness_version` comparison "
            "dimension of new runs.",
        ]
    return "\n".join(lines) + "\n"


def _parse_overrides(values: Sequence[str]) -> dict[str, str]:
    overrides: dict[str, str] = {}
    for value in values:
        name, sep, version = value.partition("=")
        if not sep or not name or not version:
            raise SystemExit(f"--latest expects NAME=VERSION, got {value!r}")
        overrides[name] = version
    return overrides


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--write", action="store_true", help="apply the bumps to the files")
    parser.add_argument("--only", action="append", default=[], metavar="NAME")
    parser.add_argument("--latest", action="append", default=[], metavar="NAME=VERSION")
    parser.add_argument("--summary", type=Path, help="write a Markdown report here")
    parser.add_argument("--root", type=Path, default=ROOT, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    known = {h.name: h for h in HARNESSES}
    unknown = [n for n in [*args.only, *_parse_overrides(args.latest)] if n not in known]
    if unknown:
        parser.error(f"unknown harness(es) {unknown}; choose from {sorted(known)}")
    selected = [known[n] for n in args.only] if args.only else list(HARNESSES)

    outcomes = check(selected, _parse_overrides(args.latest), write=args.write, root=args.root)
    report = summarize(outcomes, write=args.write)
    print(report, end="")
    if args.summary:
        args.summary.write_text(report)
    in_actions = os.environ.get("GITHUB_ACTIONS") == "true"
    for o in outcomes:
        if o.error and in_actions:
            print(f"::warning title=Harness check failed::{o.harness.name}: {o.error}")
    # Every lookup failing at once is an outage, not a quiet day: fail the run.
    return 1 if outcomes and all(o.error for o in outcomes) else 0


if __name__ == "__main__":
    sys.exit(main())
