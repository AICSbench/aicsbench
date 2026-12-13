"""Orchestrator trial execution against an in-memory environment."""

import json
import logging
import os
import shlex
import shutil
import signal
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from aicsbench.agents import AgentRegistry
from aicsbench.config import AgentSelection, ExperimentConfig, SpecCatalog
from aicsbench.config.settings import PlatformSettings, SecuritySettings
from aicsbench.environment import CommandResult
from aicsbench.errors import ExecutionEnvironmentError, PlanningError
from aicsbench.models import (
    AuthMode,
    Metric,
    MetricSource,
    TokenUsage,
    TrialStatus,
    UsageMetrics,
)
from aicsbench.orchestrator import BenchmarkOrchestrator
from aicsbench.orchestrator.policy import REPORTED_COST_KEY
from aicsbench.storage import JsonResultStore, ResultFilter

from .conftest import REPO_ROOT
from .fakes import FAKE_TOKEN_ENV, JUNIT_ALL_PASS, JUNIT_ONE_FAIL, FakeAdapter, FakeEnvironment


class CostlyAdapter(FakeAdapter):
    name = "costly"

    def parse_usage(self, raw: dict[str, Any]) -> tuple[UsageMetrics, Metric[str]]:
        usage = UsageMetrics(
            tokens=TokenUsage(
                accounting_scheme="fake",
                input_tokens=Metric[int].of(10, MetricSource.AGENT_REPORTED),
                output_tokens=Metric[int].of(5, MetricSource.AGENT_REPORTED),
                total_tokens=Metric[int].of(15, MetricSource.AGENT_REPORTED),
            )
        )
        usage.cost = Metric[float].of(0.42, MetricSource.AGENT_REPORTED, unit="USD")
        return usage, Metric[str].of("fake-model-2026", MetricSource.AGENT_REPORTED)

    def run(self, task: Any, runner: Any) -> Any:
        result = super().run(task, runner)
        result.usage, result.reported_model = self.parse_usage({})
        return result


@pytest.fixture
def env_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> PlatformSettings:
    tasks = tmp_path / "tasks"
    shutil.copytree(REPO_ROOT / "benchmarks" / "tasks", tasks)
    (tasks / "task-management-api" / "acceptance").mkdir(exist_ok=True)
    (tasks / "task-management-api" / "acceptance" / "Dockerfile").write_text("FROM scratch\n")
    monkeypatch.setenv(FAKE_TOKEN_ENV, "secret-token-value")
    return PlatformSettings(
        tasks_dir=tasks,
        stacks_dir=REPO_ROOT / "benchmarks" / "stacks",
        results_dir=tmp_path / "results",
        workspaces_dir=tmp_path / "workspaces",
        security=SecuritySettings(sast_enabled=False),
    )


def build(settings: PlatformSettings, env: FakeEnvironment) -> BenchmarkOrchestrator:
    reg = AgentRegistry()
    reg._entry_points_loaded = True
    reg.register(FakeAdapter)
    reg.register(CostlyAdapter)
    return BenchmarkOrchestrator(
        settings=settings,
        catalog=SpecCatalog(settings),
        registry=reg,
        environment=env,
        store=JsonResultStore(settings.results_dir),
    )


def experiment(**kw: Any) -> ExperimentConfig:
    base: dict[str, Any] = dict(
        task="task-management-api",
        agents=[AgentSelection(agent="fake", model="m1")],
        stacks=["fastapi"],
        trials=1,
        seed=3,
    )
    return ExperimentConfig.model_validate({**base, **kw})


def test_passing_trial_is_recorded(env_settings: PlatformSettings) -> None:
    env = FakeEnvironment()
    o = build(env_settings, env)
    seen: list[str] = []
    summary = o.run(experiment(), on_trial_complete=lambda r: seen.append(r.trial_id))
    assert summary.by_status == {"passed": 1} and seen == summary.trial_ids

    [r] = list(o.store.iter_trials(ResultFilter(run_id=summary.run_id)))
    assert r.status is TrialStatus.PASSED
    assert r.agent.version == "fake 1.0.0" and r.agent.resolved_model == "m1"
    assert r.metrics.quality.tests_passed.value == 2 and r.metrics.quality.tests_failed.value == 0
    assert r.metrics.code.lines_of_code.value == 15
    assert r.metrics.code.files_changed.value == 3
    assert r.metrics.performance.agent_execution_seconds.is_available
    assert r.metrics.performance.total_wall_clock_seconds.is_available
    assert not r.metrics.performance.time_to_all_tests_pass_seconds.is_available
    assert r.workspace_git_commit == "abc123"
    assert r.environment.agent_image_ref == "agent-fake-1.0.0"
    assert env.destroyed == [r.trial_id]
    # the app is started fresh after a restart, then tested from outside
    steps = [c[0] for c in env.calls]
    assert steps.index("restart") < steps.index("exec_detached") < steps.index("run_job")
    job = next(c[1] for c in env.calls if c[0] == "run_job")
    assert job["env"]["BASE_URL"] == "http://app:8000"
    # workspace removed after a clean trial
    assert not (env_settings.workspaces_dir / summary.run_id / r.trial_id / "workspace").exists()

    manifest = o.store.load_manifest(summary.run_id)
    assert manifest.trial_ids == [r.trial_id] and manifest.auth_mode is AuthMode.SUBSCRIPTION


def test_extend_keeps_original_trials_and_recovers_interrupted_save(
    env_settings: PlatformSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = FakeEnvironment(junit=JUNIT_ONE_FAIL)
    runner = build(env_settings, env)
    original = runner.run(experiment(trials=2))
    assert original.by_status == {"failed": 2}
    selection = ResultFilter(run_id=original.run_id)
    old_results = {r.trial_id: r for r in runner.store.iter_trials(selection)}

    env = FakeEnvironment()
    runner = build(env_settings, env)
    additions = experiment(agents=[AgentSelection(agent="costly", model="m2")], trials=None)
    with pytest.raises(PlanningError, match="settings must match"):
        runner.extend(original.run_id, additions.model_copy(update={"max_repairs": 1}))
    with pytest.raises(PlanningError, match="only contain new"):
        runner.extend(original.run_id, experiment(trials=2))

    def interrupt_save(*args: Any) -> None:
        raise KeyboardInterrupt

    with monkeypatch.context() as mp:
        mp.setattr(runner.store, "save_manifest", interrupt_save)
        with pytest.raises(KeyboardInterrupt):
            runner.extend(original.run_id, additions)
    assert not env.destroyed
    assert runner.store.load_manifest(original.run_id).trial_ids == original.trial_ids

    summary = build(env_settings, env).resume(original.run_id)
    assert summary.run_id == original.run_id
    assert summary.by_status == {"failed": 2, "passed": 2}
    assert summary.trial_ids[:2] == original.trial_ids
    assert env.destroyed == summary.trial_ids[2:]
    results = {r.trial_id: r for r in runner.store.iter_trials(selection)}
    assert {key: results[key] for key in old_results} == old_results
    assert [results[key].execution_order for key in summary.trial_ids] == [0, 1, 2, 3]
    manifest = runner.store.load_manifest(original.run_id)
    assert manifest.trial_ids == summary.trial_ids
    assert [agent["agent"] for agent in manifest.experiment["agents"]] == ["fake", "costly"]
    assert "extension.from_trial_3" in manifest.experiment["labels"]


def test_resume_interrupted_extension_preserves_attempt(env_settings: PlatformSettings) -> None:
    settings = env_settings.model_copy(update={"keep_workspaces": True})
    original = build(settings, FakeEnvironment()).run(experiment())

    class InterruptedEnvironment(FakeEnvironment):
        def prepare_image(self, *args: Any, **kwargs: Any) -> Any:
            raise KeyboardInterrupt

    runner = build(settings, InterruptedEnvironment())
    additions = experiment(agents=[AgentSelection(agent="costly", model="m2")], trials=1)
    with pytest.raises(KeyboardInterrupt):
        runner.extend(original.run_id, additions)
    _, added_id = runner.store.load_manifest(original.run_id).trial_ids
    path = settings.workspaces_dir / original.run_id / added_id / "workspace"
    (path / "retained.txt").write_text("first attempt")

    env = FakeEnvironment()
    summary = build(settings, env).resume(original.run_id)
    assert summary.by_status == {"passed": 2}
    assert len(env.destroyed) == 1 and env.destroyed[0].startswith(f"{added_id}-retry-")
    assert (path / "retained.txt").read_text() == "first attempt"


def test_resume_extension_checks_credentials_after_interrupted_pause(
    env_settings: PlatformSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = build(env_settings, FakeEnvironment()).run(experiment())
    runner = build(env_settings, FakeEnvironment(agent_exit=1, agent_stderr="usage limit"))
    save_checkpoint = runner.store.save_checkpoint

    with monkeypatch.context() as mp:

        def interrupt_pause(run_id: str, checkpoint: Any) -> None:
            if checkpoint.paused:
                raise KeyboardInterrupt
            save_checkpoint(run_id, checkpoint)

        mp.setattr(runner.store, "save_checkpoint", interrupt_pause)
        additions = experiment(agents=[AgentSelection(agent="costly", model="m2")])
        with pytest.raises(KeyboardInterrupt):
            runner.extend(original.run_id, additions)

    with monkeypatch.context() as mp:
        mp.delenv(FAKE_TOKEN_ENV)
        with pytest.raises(PlanningError, match=FAKE_TOKEN_ENV):
            build(env_settings, FakeEnvironment()).resume(original.run_id)
    assert build(env_settings, FakeEnvironment()).resume(original.run_id).by_status == {"passed": 2}


def probe_stack_settings(
    settings: PlatformSettings, tmp_path: Path, probes: str
) -> PlatformSettings:
    stacks = tmp_path / "stacks"
    stacks.mkdir()
    (stacks / "express.yaml").write_text(
        "id: express\nlanguage: javascript\nlanguage_version: '22'\nframework: express\n"
        "framework_version: '4.21'\nimage: node:22.11.0-bookworm-slim\nworkdir: /workspace\n"
        f"{probes}",
        encoding="utf-8",
    )
    return settings.model_copy(update={"stacks_dir": stacks})


def probe_result(stdout: str = "", exit_code: int = 0, timed_out: bool = False) -> CommandResult:
    return CommandResult(
        command=[],
        exit_code=exit_code,
        stdout=stdout,
        stderr="",
        duration_seconds=0.0,
        timed_out=timed_out,
    )


def test_version_probes_run_after_agent_and_before_acceptance(
    env_settings: PlatformSettings, tmp_path: Path
) -> None:
    settings = probe_stack_settings(
        env_settings,
        tmp_path,
        "version_probes:\n"
        '  language: [sh, -lc, "echo node-22.11.0"]\n'
        '  framework: [sh, -lc, "echo express-4.21.0"]\n',
    )
    env = FakeEnvironment(
        probe_results={
            "echo node-22.11.0": probe_result("22.11.0\n"),
            "echo express-4.21.0": probe_result("4.21.0\nextra line\n"),
        }
    )
    o = build(settings, env)
    o.run(experiment(stacks=["express"]), run_id="r-probes")
    [r] = list(o.store.iter_trials(ResultFilter(run_id="r-probes")))
    assert r.status is TrialStatus.PASSED
    assert r.environment.installed_versions == {"language": "22.11.0", "framework": "4.21.0"}
    # The stack takes no version ('4.21' is not exact), so nothing was checked.
    assert r.environment.framework_version_changed is None and r.error is None
    calls = env.calls
    agent = next(
        i for i, c in enumerate(calls) if c[0] == "exec" and c[1][:2] == ["fake", "--prompt"]
    )
    probes = [i for i, c in enumerate(calls) if c[0] == "exec" and c[1][-1].startswith("echo ")]
    assert len(probes) == 2
    restart = next(i for i, c in enumerate(calls) if c[0] == "restart")
    assert agent < probes[0] and probes[-1] < restart


def test_failed_or_empty_version_probe_is_skipped(
    env_settings: PlatformSettings, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    settings = probe_stack_settings(
        env_settings,
        tmp_path,
        "version_probes:\n"
        '  language: [sh, -lc, "echo node-22.11.0"]\n'
        '  framework: [sh, -lc, "echo express-4.21.0"]\n'
        '  timed: [sh, -lc, "echo slow"]\n'
        '  empty: [sh, -lc, "true"]\n',
    )
    env = FakeEnvironment(
        probe_results={
            "echo node-22.11.0": probe_result("22.11.0\n"),
            "echo express-4.21.0": probe_result("boom", exit_code=3),
            "echo slow": probe_result("slow", timed_out=True),
        }
    )
    o = build(settings, env)
    with caplog.at_level(logging.WARNING):
        o.run(experiment(stacks=["express"]), run_id="r-probe-failures")
    [r] = list(o.store.iter_trials(ResultFilter(run_id="r-probe-failures")))
    assert r.status is TrialStatus.PASSED
    assert r.environment.installed_versions == {"language": "22.11.0"}
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    messages = [record.getMessage() for record in warnings]
    assert any("'framework'" in m and "exit code 3" in m for m in messages)
    assert any("'timed'" in m and "timed out" in m for m in messages)
    assert any("'empty'" in m and "no output" in m for m in messages)


def test_raising_version_probe_is_skipped(
    env_settings: PlatformSettings, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    settings = probe_stack_settings(
        env_settings,
        tmp_path,
        "version_probes:\n"
        '  language: [sh, -lc, "echo node-22.11.0"]\n'
        '  framework: [sh, -lc, "echo broken"]\n',
    )
    env = FakeEnvironment(
        probe_results={"echo node-22.11.0": probe_result("22.11.0\n")},
        probe_raises={"echo broken": ExecutionEnvironmentError("exec failed")},
    )
    o = build(settings, env)
    with caplog.at_level(logging.WARNING):
        o.run(experiment(stacks=["express"]), run_id="r-probe-raises")
    [r] = list(o.store.iter_trials(ResultFilter(run_id="r-probe-raises")))
    assert r.status is TrialStatus.PASSED
    assert r.environment.installed_versions == {"language": "22.11.0"}
    messages = [rec.getMessage() for rec in caplog.records if rec.levelno == logging.WARNING]
    assert any("'framework'" in m and "exec failed" in m for m in messages)


EXPRESS_FRAMEWORK_PROBE = "node -p \"require('express/package.json').version\""


def test_selected_version_reaches_setup_prompt_and_result(env_settings: PlatformSettings) -> None:
    env = FakeEnvironment(probe_results={EXPRESS_FRAMEWORK_PROBE: probe_result("5.2.1\n")})
    o = build(env_settings, env)
    o.run(experiment(stacks=["express-latest@5.2.1"]), run_id="r-version")
    [r] = list(o.store.iter_trials(ResultFilter(run_id="r-version")))
    assert r.status is TrialStatus.PASSED and r.error is None
    assert r.environment.framework_version_changed is False
    assert r.environment.stack == "express-latest@5.2.1"
    assert r.environment.framework_version == "5.2.1"
    [setup] = [c[1] for c in env.calls if c[0] == "exec" and "npm install" in c[1][-1]]
    assert env.exec_env[setup[-1]] == {"FRAMEWORK_VERSION": "5.2.1"}
    [prompt] = [c[1][2] for c in env.calls if c[0] == "exec" and c[1][:2] == ["fake", "--prompt"]]
    assert "express 5.2.1" in prompt and "5.3.0" not in prompt


@pytest.mark.parametrize("entry", ["express-latest", "express-latest@5.3.0"])
def test_declared_version_keeps_the_plain_stack_label(
    env_settings: PlatformSettings, entry: str
) -> None:
    env = FakeEnvironment(probe_results={EXPRESS_FRAMEWORK_PROBE: probe_result("5.3.0\n")})
    o = build(env_settings, env)
    o.run(experiment(stacks=[entry]), run_id="r-default")
    [r] = list(o.store.iter_trials(ResultFilter(run_id="r-default")))
    assert r.environment.stack == "express-latest"
    assert r.environment.framework_version == "5.3.0" and r.error is None
    [setup] = [c[1] for c in env.calls if c[0] == "exec" and "npm install" in c[1][-1]]
    assert env.exec_env[setup[-1]] == {"FRAMEWORK_VERSION": "5.3.0"}


FASTAPI_FRAMEWORK_PROBE = 'python -c "import fastapi; print(fastapi.__version__)"'


@pytest.mark.parametrize(("installed", "changed"), [("0.100.0b1", False), ("0.100.0", True)])
def test_python_prerelease_is_compared_as_a_release(
    env_settings: PlatformSettings, installed: str, changed: bool
) -> None:
    # pip installs 'fastapi==0.100.0-beta.1' as the release that reports '0.100.0b1'.
    env = FakeEnvironment(probe_results={FASTAPI_FRAMEWORK_PROBE: probe_result(installed)})
    o = build(env_settings, env)
    o.run(experiment(stacks=["fastapi-latest@0.100.0-beta.1"]), run_id="r-pre")
    [r] = list(o.store.iter_trials(ResultFilter(run_id="r-pre")))
    assert r.environment.framework_version == "0.100.0-beta.1"
    assert r.environment.installed_versions["framework"] == installed
    assert r.environment.framework_version_changed is changed


def test_version_change_is_recorded_when_acceptance_setup_fails(
    env_settings: PlatformSettings,
) -> None:
    env = FakeEnvironment(
        fail_on="build_image", probe_results={EXPRESS_FRAMEWORK_PROBE: probe_result("5.3.0")}
    )
    o = build(env_settings, env)
    o.run(experiment(stacks=["express-latest@5.2.1"]), run_id="r-infra")
    [r] = list(o.store.iter_trials(ResultFilter(run_id="r-infra")))
    assert r.status is TrialStatus.INFRA_ERROR
    assert r.environment.framework_version_changed is True
    assert r.error == (
        "build_image failed; version changed during trial: express 5.3.0 is installed, "
        "5.2.1 was selected"
    )


def test_repair_that_fails_before_its_probes_leaves_the_version_unchecked(
    env_settings: PlatformSettings,
) -> None:
    class FailingRepairAdapter(FakeAdapter):
        name = "failing-repair"

        def run(self, task: Any, runner: Any) -> Any:
            if "previous implementation failed" in task.prompt:
                raise ExecutionEnvironmentError("container died during repair")
            return super().run(task, runner)

    env = FakeEnvironment(
        junit=JUNIT_ONE_FAIL, probe_results={EXPRESS_FRAMEWORK_PROBE: probe_result("5.2.1")}
    )
    env.tester_exit = 1
    o = build(env_settings, env)
    o.registry.register(FailingRepairAdapter)
    o.run(
        experiment(
            stacks=["express-latest@5.2.1"],
            max_repairs=1,
            agents=[AgentSelection(agent="failing-repair", model="m1")],
        ),
        run_id="r-repair-unprobed",
    )
    [r] = list(o.store.iter_trials(ResultFilter(run_id="r-repair-unprobed")))
    assert r.status is TrialStatus.INFRA_ERROR
    assert r.error == "container died during repair"
    # The first attempt's probe saw 5.2.1, but the final attempt was never probed.
    assert r.environment.installed_versions == {}
    assert r.environment.framework_version_changed is None


def test_selected_version_without_framework_probe_output_is_not_checked(
    env_settings: PlatformSettings,
) -> None:
    o = build(env_settings, FakeEnvironment())  # the framework probe prints nothing
    o.run(experiment(stacks=["express-latest@5.2.1"]), run_id="r-unchecked")
    [r] = list(o.store.iter_trials(ResultFilter(run_id="r-unchecked")))
    assert "framework" not in r.environment.installed_versions
    assert r.environment.framework_version_changed is None and r.error is None


def test_installed_version_mismatch_is_warned_and_recorded_not_failed(
    env_settings: PlatformSettings, caplog: pytest.LogCaptureFixture
) -> None:
    # The agent upgraded express during the trial.
    env = FakeEnvironment(probe_results={EXPRESS_FRAMEWORK_PROBE: probe_result("5.3.0\n")})
    o = build(env_settings, env)
    with caplog.at_level(logging.WARNING):
        o.run(experiment(stacks=["express-latest@5.2.1"]), run_id="r-mismatch")
    [r] = list(o.store.iter_trials(ResultFilter(run_id="r-mismatch")))
    assert r.status is TrialStatus.PASSED
    assert r.environment.installed_versions["framework"] == "5.3.0"
    assert r.environment.framework_version_changed is True
    assert r.error == (
        "version changed during trial: express 5.3.0 is installed, 5.2.1 was selected"
    )
    messages = [rec.getMessage() for rec in caplog.records if rec.levelno == logging.WARNING]
    assert any("version changed during trial" in m for m in messages)


def test_failed_tests_mark_trial_failed(env_settings: PlatformSettings) -> None:
    env = FakeEnvironment(junit=JUNIT_ONE_FAIL)
    env.tester_exit = 1  # what pytest returns when tests fail
    o = build(env_settings, env)
    summary = o.run(experiment())
    [r] = list(o.store.iter_trials())
    assert summary.by_status == {"failed": 1}
    assert r.metrics.quality.tests_failed.value == 1
    assert r.error is None  # failing tests are a result, not a tester problem


def test_failed_tests_trigger_repair_in_same_trial(env_settings: PlatformSettings) -> None:
    class RepairEnvironment(FakeEnvironment):
        def run_job(self, *args: Any, **kwargs: Any) -> Any:
            if len([call for call in self.calls if call[0] == "run_job"]) == 0:
                self.junit = JUNIT_ONE_FAIL
                self.tester_exit = 1
            else:
                self.junit = JUNIT_ALL_PASS
                self.tester_exit = 0
            return super().run_job(*args, **kwargs)

    env = RepairEnvironment()
    o = build(env_settings, env)
    o.run(experiment(max_repairs=1, agents=[AgentSelection(agent="costly", model="m1")]))
    [result] = list(o.store.iter_trials())
    assert result.status is TrialStatus.PASSED
    assert result.max_repairs == 1
    assert result.metrics.quality.repair_iterations.value == 1
    assert result.metrics.performance.time_to_all_tests_pass_seconds.is_available
    assert result.metrics.provider_specific[REPORTED_COST_KEY] == pytest.approx(0.84)
    assert result.metrics.usage.tokens.input_tokens.value == 20
    assert result.metrics.usage.tokens.total_tokens.value == 30
    assert "repair-1-acceptance-junit" in result.log_files
    prompts = [
        call[1][-1]
        for call in env.calls
        if call[0] == "exec" and call[1][:2] == ["fake", "--prompt"]
    ]
    assert len(prompts) == 2
    assert "t::b" in prompts[1] and "boom" in prompts[1]


def test_repair_does_not_retry_broken_tester(env_settings: PlatformSettings) -> None:
    env = FakeEnvironment(junit=None)
    o = build(env_settings, env)
    o.run(experiment(max_repairs=2))
    assert len([call for call in env.calls if call[0] == "run_job"]) == 1


def test_implementation_is_snapshotted_before_acceptance_tests(
    env_settings: PlatformSettings,
) -> None:
    class RepairEnvironment(FakeEnvironment):
        def run_job(self, *args: Any, **kwargs: Any) -> Any:
            if len([call for call in self.calls if call[0] == "run_job"]) == 0:
                self.junit = JUNIT_ONE_FAIL
                self.tester_exit = 1
            else:
                self.junit = JUNIT_ALL_PASS
                self.tester_exit = 0
            return super().run_job(*args, **kwargs)

    env = RepairEnvironment()
    o = build(env_settings, env)
    o.run(experiment(max_repairs=1, agents=[AgentSelection(agent="costly", model="m1")]))
    [r] = list(o.store.iter_trials())
    assert r.status is TrialStatus.PASSED and r.metrics.quality.repair_iterations.value == 1

    commits = [
        i
        for i, (step, argv) in enumerate(env.calls)
        if step == "exec" and any("ai-benchmark: agent result" in a for a in argv)
    ]
    suites = [i for i, (step, _) in enumerate(env.calls) if step in {"restart", "run_job"}]
    assert len(commits) == 2  # one snapshot per attempt, before its acceptance run
    for attempt, commit in enumerate(commits):
        assert commit < suites[attempt * 2]


def test_acceptance_artifacts_are_discarded_between_repairs(
    env_settings: PlatformSettings,
) -> None:
    class RepairEnvironment(FakeEnvironment):
        def run_job(self, *args: Any, **kwargs: Any) -> Any:
            if len([call for call in self.calls if call[0] == "run_job"]) == 0:
                self.junit = JUNIT_ONE_FAIL
                self.tester_exit = 1
            else:
                self.junit = JUNIT_ALL_PASS
                self.tester_exit = 0
            return super().run_job(*args, **kwargs)

    def index_of(pattern: str, env: FakeEnvironment) -> list[int]:
        return [
            i
            for i, (step, argv) in enumerate(env.calls)
            if step == "exec" and any(pattern in a for a in argv)
        ]

    env = RepairEnvironment()
    o = build(env_settings, env)
    o.run(experiment(max_repairs=1, agents=[AgentSelection(agent="costly", model="m1")]))
    [r] = list(o.store.iter_trials())
    assert r.status is TrialStatus.PASSED and r.metrics.quality.repair_iterations.value == 1
    cleans = index_of("git clean -fdq", env)
    suites = [i for i, (step, _) in enumerate(env.calls) if step in {"restart", "run_job"}]
    assert len(cleans) == 1  # only before a repair attempt, never around the first
    assert suites[1] < cleans[0] < suites[2]

    # a trial that passes first time must not clean at all
    clean_env = FakeEnvironment()
    o2 = build(env_settings, clean_env)
    o2.run(experiment(max_repairs=2), run_id="r-no-clean")
    assert not index_of("git clean -fdq", clean_env)


def test_parallel_trials_overlap_and_save_results(env_settings: PlatformSettings) -> None:
    barrier = threading.Barrier(2, timeout=5)

    class ParallelEnvironment(FakeEnvironment):
        def run_job(self, *args: Any, **kwargs: Any) -> Any:
            barrier.wait()
            return super().run_job(*args, **kwargs)

    o = build(env_settings, ParallelEnvironment())
    summary = o.run(experiment(trials=2, max_parallel=2))
    assert summary.by_status == {"passed": 2}
    assert len(summary.trial_ids) == len(list(o.store.iter_trials())) == 2
    assert all(r.max_parallel == 2 for r in o.store.iter_trials())


def test_parallel_limit_drains_in_flight_work_without_refilling(
    env_settings: PlatformSettings,
) -> None:
    started = threading.Barrier(2, timeout=5)
    observed_limit = threading.Event()
    experiment_config = experiment(trials=4, max_parallel=2, stop_on_infra_error=True)

    class ParallelEnvironment(FakeEnvironment):
        def exec(self, handle: Any, command: Any, **kwargs: Any) -> CommandResult:
            result = super().exec(handle, command, **kwargs)
            if command[:2] == ["fake", "--prompt"] and handle.trial_id in trial_ids[:2]:
                started.wait()
                if handle.trial_id == trial_ids[0]:
                    return result.model_copy(update={"exit_code": 1, "stderr": "usage limit"})
                assert observed_limit.wait(timeout=5)
            return result

    env = ParallelEnvironment()
    orchestrator = build(env_settings, env)
    plan = orchestrator.plan(experiment_config, run_id="r-parallel-limit")
    trial_ids = [t.trial_id for t in plan.trials]

    def on_trial_complete(result: Any) -> None:
        if result.status is TrialStatus.RATE_LIMITED:
            observed_limit.set()

    summary = orchestrator.run(experiment_config, on_trial_complete, run_id=plan.run_id)
    assert summary.paused and summary.total == 4 and summary.trial_ids == trial_ids
    assert summary.by_status == {"rate_limited": 1, "passed": 1, "pending": 2}
    assert set(env.destroyed) == set(trial_ids[:2])
    assert {r.trial_id: r.status for r in orchestrator.store.iter_trials()} == {
        trial_ids[0]: TrialStatus.RATE_LIMITED,
        trial_ids[1]: TrialStatus.PASSED,
    }


def test_serial_interrupt_cleans_up_active_trial(env_settings: PlatformSettings) -> None:
    class InterruptedEnvironment(FakeEnvironment):
        def exec(self, handle: Any, command: Any, **kwargs: Any) -> CommandResult:
            # Don't signal pytest's main loop if the trial is on a worker thread.
            if command[:2] == ["fake", "--prompt"] and (
                threading.current_thread() is threading.main_thread()
            ):
                signal.raise_signal(signal.SIGINT)
            return super().exec(handle, command, **kwargs)

    env = InterruptedEnvironment()
    orchestrator = build(env_settings, env)
    run_id = "r-interrupt"
    with pytest.raises(KeyboardInterrupt):
        orchestrator.run(experiment(trials=2), run_id=run_id)
    manifest = orchestrator.store.load_manifest(run_id)
    assert env.destroyed == manifest.trial_ids[:1]
    assert not list(orchestrator.store.iter_trials(ResultFilter(run_id=run_id)))


def test_resume_checks_the_copied_initial_state(env_settings: PlatformSettings) -> None:
    task_dir = env_settings.tasks_dir / "task-management-api"
    task_file = task_dir / "task.yaml"
    spec = SpecCatalog(env_settings).get_task("task-management-api").model_dump(mode="json")
    spec["initial_state"] = {"mode": "extend_existing", "template": "seed"}
    task_file.write_text(json.dumps(spec))
    seed = task_dir / "seed" / "fastapi" / "seed.txt"
    seed.parent.mkdir(parents=True)
    seed.write_text("original")
    cfg = experiment(trials=2)
    limit = build(env_settings, FakeEnvironment(agent_exit=1, agent_stderr="usage limit"))
    paused = limit.run(cfg)
    assert paused.paused

    seed.write_text("modified")
    env = FakeEnvironment()
    with pytest.raises(PlanningError, match="initial-state template changed"):
        build(env_settings, env).resume(paused.run_id)
    assert not env.calls

    seed.write_text("original")
    assert build(env_settings, env).resume(paused.run_id).by_status == {"passed": 2}


def test_serial_limit_and_resume_across_cli_processes(env_settings: PlatformSettings) -> None:
    # Only the execution backend/agent are faked. Each invocation loads a new CLI,
    # catalog and result store and communicates solely through files.
    script = """
import os
from aicsbench.cli.app import AppContext, app
from tests.test_execution import FakeEnvironment, build

class LimitEnvironment(FakeEnvironment):
    attempts = 0

    def exec(self, handle, command, **kwargs):
        if command[:2] == ['fake', '--prompt']:
            self.attempts += 1
            limit = self.attempts == int(os.environ['LIMIT_ON'])
            self.agent_stderr, self.agent_exit = ('usage limit', 1) if limit else ('ok', 0)
        return super().exec(handle, command, **kwargs)

AppContext.orchestrator = lambda self, run_id=None: build(self.settings, LimitEnvironment())
app()
"""

    def cli(*args: str, limit_on: int = 0) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-c", script, *args],
            cwd=REPO_ROOT,
            env={
                **os.environ,
                "BENCHMARK_WORKSPACES_DIR": str(env_settings.workspaces_dir),
                "BENCHMARK_KEEP_WORKSPACES": "true",
                "LIMIT_ON": str(limit_on),
            },
            text=True,
            capture_output=True,
            timeout=20,
            check=False,
        )

    dirs = (
        "--results-dir", str(env_settings.results_dir),
        "--tasks-dir", str(env_settings.tasks_dir),
        "--stacks-dir", str(env_settings.stacks_dir),
    )  # fmt: skip
    initial = cli(
        *dirs, "run", "--task", "task-management-api", "--agents", "costly:fake-model",
        "--stacks", "fastapi", "--trials", "4", "--title", "  FastAPI [subscription] Benchmark  ",
        limit_on=2,
    )  # fmt: skip
    assert initial.returncode == 75, initial.stdout + initial.stderr
    counts = "passed 1, pending 2, rate_limited 1"
    assert f"paused (incomplete; usage limit): {counts}" in " ".join(initial.stdout.split())

    store = JsonResultStore(env_settings.results_dir)
    [manifest] = store.list_runs()
    assert manifest.experiment["title"] == "FastAPI [subscription] Benchmark"
    run_id = manifest.run_id
    first_id, limited_id, *pending_ids = manifest.trial_ids
    resume_args = (*dirs, "resume", run_id)
    assert shlex.join(["aicsbench", *resume_args]) in initial.stdout
    assert "is paused (incomplete" in cli(*dirs, "results", "--run", run_id).stdout
    assert cli(*resume_args, "--trials", "5").returncode == 2

    run_dir = env_settings.results_dir / run_id
    canonical = run_dir / "trials"
    completed_file = canonical / f"{first_id}.json"
    limited_file = canonical / f"{limited_id}.json"
    completed_bytes = completed_file.read_bytes()
    first_limit = limited_file.read_bytes()
    initial_logs = {
        Path(json.loads(payload)["log_files"]["agent-stderr"])
        for payload in (completed_bytes, first_limit)
    }
    log_bytes = {path: path.read_bytes() for path in initial_logs}
    assert set(log_bytes.values()) == {b"ok", b"usage limit"}
    assert {p.stem for p in canonical.glob("*.json")} == {first_id, limited_id}

    with store.lock_run(run_id):
        concurrent = cli(*resume_args)
    assert concurrent.returncode == 1 and "already being executed" in concurrent.stderr

    suite = env_settings.tasks_dir / "task-management-api" / "acceptance" / "Dockerfile"
    original_suite = suite.read_bytes()
    suite.write_bytes(original_suite + b"# changed\n")
    drifted = cli(*resume_args)
    suite.write_bytes(original_suite)
    assert drifted.returncode == 1 and "restore the originals" in drifted.stderr
    assert (
        completed_file.read_bytes() == completed_bytes and limited_file.read_bytes() == first_limit
    )

    still_limited = cli(*resume_args, limit_on=1)
    assert still_limited.returncode == 75, still_limited.stdout + still_limited.stderr
    assert f"Run {run_id} paused" in still_limited.stdout
    assert counts in " ".join(still_limited.stdout.split())
    second_limit = limited_file.read_bytes()
    second_log = Path(json.loads(second_limit)["log_files"]["agent-stderr"])
    assert second_log not in initial_logs and second_log.read_text() == "usage limit"

    finished = cli(*resume_args)
    assert finished.returncode == 0, finished.stdout + finished.stderr
    assert f"Run {run_id} finished: passed 4" in finished.stdout
    assert [line.split()[1] for line in finished.stdout.splitlines() if line.startswith("[")] == [
        limited_id, *pending_ids,
    ]  # fmt: skip
    assert store.list_runs() == [manifest]
    assert completed_file.read_bytes() == completed_bytes
    assert {path: path.read_bytes() for path in initial_logs} == log_bytes
    assert second_log.read_text() == "usage limit"
    attempts = run_dir / "attempts" / limited_id
    assert {p.read_bytes() for p in attempts.glob("*.json")} == {first_limit, second_limit}
    final_results = sorted(store.iter_trials(), key=lambda r: r.execution_order)
    assert [r.trial_id for r in final_results] == manifest.trial_ids
    assert all(r.status is TrialStatus.PASSED and not r.rate_limited for r in final_results)
    assert [r.metrics.usage.tokens.total_tokens.value for r in final_results] == [15] * 4
    assert cli(*resume_args).returncode == 1


def test_parallel_infra_abort_saves_pending_as_cancelled(env_settings: PlatformSettings) -> None:
    o = build(env_settings, FakeEnvironment(fail_on="start"))
    summary = o.run(experiment(trials=4, max_parallel=2, stop_on_infra_error=True))
    assert summary.by_status == {"infra_error": 2, "cancelled": 2}
    assert len(list(o.store.iter_trials())) == 4


def test_interrupted_tester_is_reported(env_settings: PlatformSettings) -> None:
    env = FakeEnvironment()
    env.tester_exit = 2  # pytest: interrupted, e.g. a collection error
    o = build(env_settings, env)
    o.run(experiment())
    [r] = list(o.store.iter_trials())
    assert r.status is TrialStatus.FAILED
    assert r.metrics.quality.tests_passed.value == r.metrics.quality.tests_total.value == 2
    assert r.error and "tester did not finish" in r.error


def test_missing_junit_makes_tests_unavailable(env_settings: PlatformSettings) -> None:
    o = build(env_settings, FakeEnvironment(junit=None))
    o.run(experiment())
    [r] = list(o.store.iter_trials())
    assert r.status is TrialStatus.FAILED
    assert not r.metrics.quality.tests_total.is_available
    assert "junit.xml" in (r.metrics.quality.tests_total.note or "")


def test_rate_limit_and_agent_error(env_settings: PlatformSettings) -> None:
    o = build(env_settings, FakeEnvironment(agent_stderr="usage limit reached", agent_exit=1))
    summary = o.run(experiment())
    assert summary.paused and summary.by_status == {"rate_limited": 1}
    [r] = list(o.store.iter_trials())
    assert r.status is TrialStatus.RATE_LIMITED and r.rate_limited

    o = build(env_settings, FakeEnvironment(agent_exit=2))
    summary = o.run(experiment(trials=2, stop_on_infra_error=True), run_id="r-agent-error")
    assert not summary.paused and summary.by_status == {"agent_error": 2}
    errors = list(o.store.iter_trials(ResultFilter(run_id="r-agent-error")))
    assert [r.error for r in errors] == ["agent exited with code 2"] * 2


def test_rate_limited_timeout_classifies_as_rate_limited(env_settings: PlatformSettings) -> None:
    # A CLI that retries a fatal 429 until the trial's clock ends the run
    # (xKCode) yields a result with both flags set; the confirmed limit must
    # win, or the run would neither pause nor retry the trial on resume.
    env = FakeEnvironment(agent_stderr="usage limit reached", agent_timed_out=True)
    o = build(env_settings, env)
    summary = o.run(experiment())
    assert summary.paused and summary.by_status == {"rate_limited": 1}
    [r] = list(o.store.iter_trials())
    assert r.status is TrialStatus.RATE_LIMITED and r.rate_limited
    assert r.rate_limit_events[0].fatal

    # An ordinary timeout, with no limit in the agent's output, stays a timeout.
    o = build(env_settings, FakeEnvironment(agent_timed_out=True))
    summary = o.run(experiment(), run_id="r-plain-timeout")
    assert not summary.paused and summary.by_status == {"timed_out": 1}
    [plain] = list(o.store.iter_trials(ResultFilter(run_id="r-plain-timeout")))
    assert plain.status is TrialStatus.TIMED_OUT and not plain.rate_limited


def test_in_band_agent_error_with_zero_exit_is_not_passed(
    env_settings: PlatformSettings,
) -> None:
    class InBandErrorAdapter(FakeAdapter):
        name = "in-band-error"

        def run(self, task: Any, runner: Any) -> Any:
            result = super().run(task, runner)
            result.reported_failure = True
            result.error = "Unknown model provider: bogus"
            return result

    env = FakeEnvironment(junit=JUNIT_ONE_FAIL)
    env.tester_exit = 1
    o = build(env_settings, env)
    o.registry.register(InBandErrorAdapter)
    o.run(experiment(agents=[AgentSelection(agent="in-band-error", model="m1")], max_repairs=1))
    [r] = list(o.store.iter_trials())
    assert r.status is TrialStatus.AGENT_ERROR
    assert r.error == "Unknown model provider: bogus"
    # An agent error is not repairable: the same invalid model must not be retried.
    attempts = [
        cmd
        for kind, cmd in env.calls
        if kind == "exec" and cmd[:1] == ["fake"] and cmd[1:2] != ["--version"]
    ]
    assert len(attempts) == 1


def test_infra_error_is_recorded_and_can_abort(env_settings: PlatformSettings) -> None:
    env = FakeEnvironment(fail_on="start")
    o = build(env_settings, env)
    cfg = experiment(trials=2, stop_on_infra_error=True)
    summary = o.run(cfg)
    results = sorted(o.store.iter_trials(), key=lambda r: r.execution_order)
    assert [r.status for r in results] == [TrialStatus.INFRA_ERROR, TrialStatus.CANCELLED]
    assert "start failed" in (results[0].error or "")
    assert summary.total == 2 and env.destroyed == [results[0].trial_id]
    # the workspace of an infra failure is kept for debugging
    ws = env_settings.workspaces_dir / summary.run_id / results[0].trial_id / "workspace"
    assert ws.is_dir()


def test_subscription_hides_cost_and_secrets_never_stored(env_settings: PlatformSettings) -> None:
    o = build(env_settings, FakeEnvironment())
    summary = o.run(experiment(agents=[AgentSelection(agent="costly", model="alias")]))
    [r] = list(o.store.iter_trials())
    assert not r.metrics.usage.cost.is_available
    assert r.metrics.provider_specific[REPORTED_COST_KEY] == 0.42
    assert r.agent.resolved_model == "fake-model-2026"
    stored = (env_settings.results_dir / summary.run_id).rglob("*.json")
    assert all("secret-token-value" not in p.read_text() for p in stored)


def test_api_key_mode_keeps_cost(env_settings: PlatformSettings, monkeypatch: Any) -> None:
    from .fakes import FAKE_API_KEY_ENV

    monkeypatch.setenv(FAKE_API_KEY_ENV, "k")
    o = build(env_settings, FakeEnvironment())
    o.run(experiment(agents=[AgentSelection(agent="costly")], auth_mode=AuthMode.API_KEY))
    [r] = list(o.store.iter_trials())
    assert r.metrics.usage.cost.value == 0.42


def test_tester_timeout_never_passes(env_settings: PlatformSettings) -> None:
    env = FakeEnvironment()  # writes an all-pass report...
    env.tester_timeout = True  # ...but the tester then times out
    o = build(env_settings, env)
    o.run(experiment(), run_id="r-tester-timeout")
    [r] = list(o.store.iter_trials(ResultFilter(run_id="r-tester-timeout")))
    assert r.status is TrialStatus.FAILED
    assert r.metrics.quality.tests_passed.value == 2  # counts are kept
    assert r.error and "tester did not finish" in r.error


def test_stale_report_is_not_reused(env_settings: PlatformSettings) -> None:
    o = build(env_settings, FakeEnvironment())
    o.run(experiment(), run_id="r-stale")
    [first] = list(o.store.iter_trials(ResultFilter(run_id="r-stale")))
    assert first.status is TrialStatus.PASSED
    # Same run id and trial again, but this time the tester writes nothing.
    o2 = build(env_settings, FakeEnvironment(junit=None))
    o2.run(experiment(), run_id="r-stale")
    [again] = list(o2.store.iter_trials(ResultFilter(run_id="r-stale")))
    assert again.status is TrialStatus.FAILED
    assert not again.metrics.quality.tests_passed.is_available


@pytest.mark.parametrize("step", ["collect_logs", "destroy"])
def test_cleanup_failure_is_recorded_and_run_continues(
    env_settings: PlatformSettings, step: str
) -> None:
    env = FakeEnvironment(fail_on=step)
    o = build(env_settings, env)
    summary = o.run(experiment(trials=2), run_id=f"r-cleanup-{step}")
    results = list(o.store.iter_trials(ResultFilter(run_id=f"r-cleanup-{step}")))
    assert len(results) == 2 and summary.by_status == {"infra_error": 2}
    assert all(r.error and "failed" in r.error for r in results)
    assert len(env.destroyed) == 2  # destroy is still attempted after collect_logs fails
