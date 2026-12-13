"""The run page's "Reproduce this run" block (AICSbench/web#30)."""

from __future__ import annotations

import hashlib
import json
import shlex
from pathlib import Path
from typing import Any

import pytest

from .regen_site_export import EXPORT, SUITES, make_trial, write_bundle
from .test_site_export import pages_of, run_export

RUN = "/runs/run-community-001/"
BUNDLE = Path("submissions") / "task-management-api" / "run-community-001"


def set_experiment(data: Path, experiment: dict[str, Any], bundle: Path = BUNDLE) -> None:
    """Replace a bundle's recorded experiment and keep its file hashes valid."""
    manifest_path = data / bundle / "manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    manifest["experiment"] = experiment
    payload = json.dumps(manifest).encode()
    manifest_path.write_bytes(payload)
    submission_path = data / bundle / "submission.json"
    submission = json.loads(submission_path.read_bytes())
    submission["files"]["manifest.json"] = hashlib.sha256(payload).hexdigest()
    submission_path.write_text(json.dumps(submission), encoding="utf-8")


def reproduce_of(data: Path, out: Path, path: str = RUN) -> dict[str, Any]:
    run_export(data, out)
    block = pages_of(out)[path]["reproduce"]
    assert block is not None
    return block


def command_args(text: str) -> list[str]:
    """The command's words, as a shell would split the copied block."""
    lines = [line for line in text.splitlines() if not line.startswith("#")]
    return shlex.split("\n".join(lines).replace("\\\n", " "))


def test_only_run_pages_carry_a_reproduce_block() -> None:
    pages = json.loads((EXPORT / "pages.json").read_text(encoding="utf-8"))["pages"]
    for page in pages:
        assert (page.get("reproduce") is not None) == (page["kind"] == "run"), page["path"]


def test_legacy_manifest_builds_the_command_from_the_trials(
    fixture_data: Path, tmp_path: Path
) -> None:
    block = reproduce_of(fixture_data, tmp_path / "out", "/runs/run-verified-001/")
    suite = SUITES["task-management-api@2"][:8]
    assert block["kind"] == "command"
    assert block["text"].splitlines()[:2] == [
        "# Reproduce run run-verified-001 · aicsbench 0.1.0 (3547a18)",
        f"# Original harness: codex 0.167.2, claude 2.1.323 · task-management-api v2"
        f" · suite {suite}",
    ]
    assert command_args(block["text"]) == [
        "uvx", "aicsbench", "run",
        "--agents", "codex:gpt-6-luna,claude:claude-opus-5-5",
        "--task", "task-management-api",
        "--stacks", "fastapi",
        "--trials", "3",
        "--seed", "7",
        "--mode", "standard",
        "--auth", "subscription",
    ]  # fmt: skip
    assert block["notes"][0].startswith("Bring your own credentials.")
    assert any("come from the recorded trials" in note for note in block["notes"])
    # codex ran 3 trials and claude 2, so --trials 3 runs one more claude trial.
    assert any("--trials 3 uses the largest count" in note for note in block["notes"])


def test_recorded_experiment_sets_flags_and_skips_defaults(
    fixture_data: Path, tmp_path: Path
) -> None:
    experiment = {
        "title": "Laravel check",
        "task": "task-management-api",
        "agents": [{"agent": "claude", "model": "claude-opus-5-5"}, {"agent": "codex"}],
        "stacks": ["laravel@12.0.0"],
        "trials": 4,
        "tooling": {"mode": "best_ecosystem", "enabled_tools": [], "mcp_servers": []},
        "max_repairs": 2,
        "max_parallel": 3,
        "randomize_order": False,
    }
    set_experiment(fixture_data, experiment)
    block = reproduce_of(fixture_data, tmp_path / "out")
    assert block["kind"] == "command"
    assert command_args(block["text"])[3:] == [
        "--agents", "claude:claude-opus-5-5,codex",
        "--task", "task-management-api",
        "--stacks", "laravel@12.0.0",
        "--trials", "4",
        "--seed", "7",
        "--mode", "best_ecosystem",
        "--auth", "subscription",
        "--repairs", "2",
        "--parallel", "3",
        "--no-shuffle",
    ]  # fmt: skip
    assert not any("recorded trials" in note for note in block["notes"])

    set_experiment(fixture_data, {**experiment, "max_repairs": 0, "max_parallel": 1})
    args = command_args(reproduce_of(fixture_data, tmp_path / "out")["text"])
    assert "--repairs" not in args
    assert "--parallel" not in args


def test_submitted_values_are_quoted_and_cannot_leave_a_comment(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    write_bundle(
        data,
        [
            make_trial(
                "run-community-001",
                1,
                harness="claude",
                harness_version="1.0\nrm -rf ~",
                model="claude-opus-5-5",
            )
        ],
    )
    set_experiment(
        data,
        {"task": "task-management-api", "agents": [{"agent": "claude", "model": "x; rm -rf ~"}]},
    )
    block = reproduce_of(data, tmp_path / "out")
    assert "# Original harness: claude 1.0 rm -rf ~ ·" in block["text"]
    assert all(line.startswith(("#", "uvx ", "  --")) for line in block["text"].splitlines())
    args = command_args(block["text"])
    assert args[args.index("--agents") + 1] == "claude:x; rm -rf ~"


@pytest.mark.parametrize(
    ("agent", "extra", "setting"),
    [
        ({"reasoning_effort": "high"}, {}, "reasoning effort"),
        ({"options": {"sandbox": "off"}}, {}, "agent options"),
        ({"model": "a,b"}, {}, "a model ID containing a comma"),
        ({}, {"tooling": {"mode": "standard", "mcp_servers": [{"name": "x"}]}}, "MCP servers"),
        ({}, {"timeouts": {"agent_seconds": 60}}, "timeouts"),
        ({}, {"labels": {"team": "a"}}, "labels"),
    ],
)
def test_settings_without_a_flag_use_the_recorded_configuration(
    fixture_data: Path, tmp_path: Path, agent: dict[str, Any], extra: dict[str, Any], setting: str
) -> None:
    set_experiment(
        fixture_data,
        {
            "task": "task-management-api",
            "agents": [{"agent": "claude", **agent}],
            "stacks": ["fastapi"],
            **extra,
        },
    )
    block = reproduce_of(fixture_data, tmp_path / "out")
    assert block["kind"] == "config"
    assert "jq '.experiment' manifest.json > experiment.json" in block["text"]
    assert command_args(block["text"])[-6:] == [
        "--config", "experiment.json", "--seed", "7", "--auth", "subscription",
    ]  # fmt: skip
    assert any(setting in note for note in block["notes"])
    assert any(note.startswith("Read experiment.json before you run it") for note in block["notes"])


def test_custom_endpoint_runs_point_to_the_readers_own_gateway(
    fixture_data: Path, tmp_path: Path
) -> None:
    set_experiment(
        fixture_data,
        {
            "task": "task-management-api",
            "agents": [
                {
                    "agent": "codex",
                    "model": "gpt-6-luna",
                    "endpoint": {"base_url": "custom", "api_key_env": "GATEWAY_KEY"},
                }
            ],
        },
    )
    block = reproduce_of(fixture_data, tmp_path / "out")
    assert block["kind"] == "gateway"
    assert "--config experiment.json" in block["text"]
    assert "custom" not in block["text"]
    gateway = next(note for note in block["notes"] if "custom endpoint" in note)
    assert "api_key_env" in gateway
    assert "examples" in gateway


def saved_experiment(text: str, experiment: dict[str, Any]) -> dict[str, Any]:
    """What the block's jq line writes to experiment.json for this recorded experiment."""
    jq = next(line for line in text.splitlines() if line.startswith("jq "))
    query = shlex.split(jq)[1]
    assert query.startswith(".experiment")
    fill = query.removeprefix(".experiment").removeprefix(" + ")
    return {**experiment, **(json.loads(fill) if fill else {})}


def test_config_fills_agents_and_stacks_a_legacy_manifest_omits(
    fixture_data: Path, tmp_path: Path
) -> None:
    from aicsbench.config.experiment import ExperimentConfig

    experiment = {"task": "task-management-api", "labels": {"team": "a"}}
    set_experiment(
        fixture_data, experiment, Path("submissions/task-management-api/run-verified-001")
    )
    block = reproduce_of(fixture_data, tmp_path / "out", "/runs/run-verified-001/")
    assert block["kind"] == "config"
    saved = ExperimentConfig.model_validate(saved_experiment(block["text"], experiment))
    assert [(a.agent, a.model) for a in saved.agents] == [
        ("codex", "gpt-6-luna"),
        ("claude", "claude-opus-5-5"),
    ]
    assert saved.stacks == ["fastapi"]
    assert saved.labels == {"team": "a"}
    assert any("come from the recorded trials" in note for note in block["notes"])


def test_config_keeps_the_recorded_auth_mode(fixture_data: Path, tmp_path: Path) -> None:
    manifest_path = fixture_data / BUNDLE / "manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    manifest["auth_mode"] = "api_key"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    set_experiment(
        fixture_data,
        {"task": "task-management-api", "agents": [{"agent": "claude"}], "stacks": ["fastapi"],
         "timeouts": {"agent_seconds": 60}},
    )  # fmt: skip
    block = reproduce_of(fixture_data, tmp_path / "out")
    args = command_args(block["text"])
    assert args[args.index("--auth") + 1] == "api_key"


def test_a_comma_in_a_trial_model_uses_a_configuration(tmp_path: Path) -> None:
    from aicsbench.config.experiment import ExperimentConfig

    data = tmp_path / "data"
    data.mkdir()
    write_bundle(
        data,
        [make_trial("run-community-001", 1, harness="claude", harness_version="1.0", model="a,b")],
    )
    experiment = {"task": "task-management-api"}
    set_experiment(data, experiment)
    block = reproduce_of(data, tmp_path / "out")
    assert block["kind"] == "config"
    assert "--agents" not in block["text"]
    saved = ExperimentConfig.model_validate(saved_experiment(block["text"], experiment))
    assert [(a.agent, a.model) for a in saved.agents] == [("claude", "a,b")]
    assert any("a model ID containing a comma" in note for note in block["notes"])


@pytest.fixture
def fixture_data(tmp_path: Path) -> Path:
    from .regen_site_export import write_fixture_data

    data = tmp_path / "data"
    write_fixture_data(data)
    return data
