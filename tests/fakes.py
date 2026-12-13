"""Test doubles that implement the public interfaces without touching the core."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from aicsbench.agents import (
    AgentAdapter,
    AgentAvailability,
    AgentCapabilities,
    AgentImageLayer,
    AgentRunResult,
    AgentTask,
    CommandRunner,
)
from aicsbench.config import AgentAuthConfig
from aicsbench.config.stack import StackSpec
from aicsbench.environment import (
    CommandResult,
    EnvironmentHandle,
    ExecutionEnvironment,
    ImageInfo,
    Mount,
)
from aicsbench.errors import ConfigurationError, ExecutionEnvironmentError
from aicsbench.models import AuthMode, Metric, RateLimitEvent, UsageMetrics

FAKE_TOKEN_ENV = "FAKE_AGENT_TOKEN"
FAKE_API_KEY_ENV = "FAKE_AGENT_API_KEY"


class FakeAdapter(AgentAdapter):
    name = "fake"
    display_name = "Fake Agent"

    def capabilities(self) -> AgentCapabilities:
        return AgentCapabilities(reports_rate_limits=True)

    def image_layer(self) -> AgentImageLayer:
        return AgentImageLayer(
            agent="fake", cli_version="1.0.0", install_commands=["true"], requires=["curl"]
        )

    def default_auth(self, mode: AuthMode) -> AgentAuthConfig:
        if mode is AuthMode.SUBSCRIPTION:
            return AgentAuthConfig(mode=mode, env=[FAKE_TOKEN_ENV])
        return AgentAuthConfig(mode=mode, env=[FAKE_API_KEY_ENV])

    def get_version(self, runner: CommandRunner) -> str | None:
        return runner.run(["fake", "--version"], timeout_seconds=10).stdout.strip() or None

    def check_availability(self, runner: CommandRunner) -> AgentAvailability:
        return AgentAvailability(installed=True, version=self.get_version(runner))

    def build_command(self, task: AgentTask) -> list[str]:
        return ["fake", "--prompt", task.prompt]

    def run(self, task: AgentTask, runner: CommandRunner) -> AgentRunResult:
        start = datetime.now(timezone.utc)
        stdout = task.log_dir / "agent.stdout.log"
        stderr = task.log_dir / "agent.stderr.log"
        res = runner.run(
            self.build_command(task),
            timeout_seconds=task.timeout_seconds,
            workdir=task.workdir,
            stdout_path=stdout,
            stderr_path=stderr,
        )
        return AgentRunResult(
            exit_code=res.exit_code,
            timed_out=res.timed_out,
            started_at=start,
            finished_at=datetime.now(timezone.utc),
            stdout_path=stdout,
            stderr_path=stderr,
            rate_limit_events=self.detect_rate_limits(res.stdout, res.stderr, {}),
        )

    def parse_usage(self, raw: dict[str, Any]) -> tuple[UsageMetrics, Metric[str]]:
        return UsageMetrics(), Metric[str].unavailable()

    def detect_rate_limits(
        self, stdout: str, stderr: str, raw: dict[str, Any]
    ) -> list[RateLimitEvent]:
        if "usage limit" in stderr:
            return [RateLimitEvent(message="usage limit", fatal=True)]
        return []


class ApiKeyOnlyAdapter(FakeAdapter):
    name = "apikey-only"

    def capabilities(self) -> AgentCapabilities:
        return AgentCapabilities(supported_auth_modes=(AuthMode.API_KEY,))

    def default_auth(self, mode: AuthMode) -> AgentAuthConfig:
        if mode is not AuthMode.API_KEY:
            raise ConfigurationError("unsupported")
        return super().default_auth(mode)


class ScriptedRunner:
    """A CommandRunner returning canned results and recording calls."""

    def __init__(self, stdout: str = "", stderr: str = "", exit_code: int = 0) -> None:
        self.calls: list[list[str]] = []
        self._result = (stdout, stderr, exit_code)

    def run(
        self,
        command: Sequence[str],
        *,
        timeout_seconds: int,
        env: Mapping[str, str] | None = None,
        workdir: str | None = None,
        stdout_path: Path | None = None,
        stderr_path: Path | None = None,
    ) -> CommandResult:
        self.calls.append(list(command))
        out, err, code = self._result
        return CommandResult(
            command=list(command), exit_code=code, stdout=out, stderr=err, duration_seconds=0.0
        )


JUNIT_ALL_PASS = (
    '<testsuites><testsuite name="s" tests="2">'
    '<testcase classname="t" name="a"/><testcase classname="t" name="b"/>'
    "</testsuite></testsuites>"
)
JUNIT_ONE_FAIL = (
    '<testsuites><testsuite name="s" tests="2">'
    '<testcase classname="t" name="a"/>'
    '<testcase classname="t" name="b"><failure message="boom"/></testcase>'
    "</testsuite></testsuites>"
)


class FakeEnvironment(ExecutionEnvironment):
    """In-memory ExecutionEnvironment that records calls and scripts command output."""

    def __init__(
        self,
        junit: str | None = JUNIT_ALL_PASS,
        agent_stderr: str = "",
        agent_exit: int = 0,
        agent_timed_out: bool = False,
        fail_on: str | None = None,
        probe_results: dict[str, CommandResult] | None = None,
        probe_raises: dict[str, Exception] | None = None,
        sast_payload: dict[str, Any] | None = None,
        sast_exit: int = 0,
        sast_timeout: bool = False,
    ) -> None:
        self.junit = junit
        self.tester_timeout = False
        self.tester_exit = 0
        self.agent_stderr = agent_stderr
        self.agent_exit = agent_exit
        self.agent_timed_out = agent_timed_out
        self.fail_on = fail_on
        # Canned results for version probes, keyed by the command's last element.
        self.probe_results = probe_results or {}
        self.probe_raises = probe_raises or {}
        self.sast_payload = sast_payload
        self.sast_exit = sast_exit
        self.sast_timeout = sast_timeout
        self.calls: list[tuple[str, Any]] = []
        # Environment passed to each exec, keyed by the command's last element.
        self.exec_env: dict[str, dict[str, str]] = {}
        self.destroyed: list[str] = []

    def _maybe_fail(self, step: str) -> None:
        self.calls.append((step, None))
        if self.fail_on == step:
            raise ExecutionEnvironmentError(f"{step} failed")

    def prepare_image(self, stack: StackSpec) -> ImageInfo:
        self._maybe_fail("prepare_image")
        return ImageInfo(stack_id=stack.id, reference=f"{stack.image}", digest="sha256:stack")

    def prepare_agent_image(self, stack_image: ImageInfo, layer: AgentImageLayer) -> ImageInfo:
        self._maybe_fail("prepare_agent_image")
        return ImageInfo(stack_id=stack_image.stack_id, reference=f"agent-{layer.tag_suffix}")

    def build_image(self, name: str, context: Path, dockerfile: Path | None = None) -> ImageInfo:
        self._maybe_fail("build_image")
        return ImageInfo(stack_id=name, reference=f"tester-{name}")

    def create(
        self,
        stack: StackSpec,
        image: ImageInfo,
        workspace: Path,
        trial_id: str,
        auth: AgentAuthConfig | None = None,
    ) -> EnvironmentHandle:
        self._maybe_fail("create")
        self.calls.append(("auth", auth))
        return EnvironmentHandle(
            environment_id=trial_id, trial_id=trial_id, stack_id=stack.id, image=image,
            workspace=workspace, container_id=f"c-{trial_id}", network_id=f"n-{trial_id}",
        )  # fmt: skip

    def start(self, handle: EnvironmentHandle, timeout_seconds: int) -> None:
        self._maybe_fail("start")

    def exec(
        self,
        handle: EnvironmentHandle,
        command: Sequence[str],
        *,
        timeout_seconds: int,
        env: Mapping[str, str] | None = None,
        workdir: str | None = None,
        stdout_path: Path | None = None,
        stderr_path: Path | None = None,
    ) -> CommandResult:
        cmd = list(command)
        self.calls.append(("exec", cmd))
        if cmd:
            self.exec_env[cmd[-1]] = dict(env or {})
        raised = self.probe_raises.get(cmd[-1])
        if raised is not None:
            raise raised
        canned = self.probe_results.get(cmd[-1])
        if canned is not None:
            return canned
        out, err, code = "", "", 0
        timed_out = False
        script = cmd[-1] if cmd[:2] == ["sh", "-c"] else ""
        if "rev-parse HEAD" in script:
            out = "abc123\n"
        elif script.startswith("git diff --numstat"):
            out = "10\t2\tapp.py\n5\t0\tstart.sh\n-\t-\tlogo.png\n"
        elif cmd and cmd[0] == "fake":
            if cmd[1:2] == ["--version"]:
                out = "fake 1.0.0\n"
            else:
                err, code = self.agent_stderr, self.agent_exit
                timed_out = self.agent_timed_out
                if timed_out:
                    code = None
        for path, text in ((stdout_path, out), (stderr_path, err)):
            if path is not None:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
        return CommandResult(
            command=cmd,
            exit_code=code,
            stdout=out,
            stderr=err,
            duration_seconds=0.01,
            timed_out=timed_out,
        )

    def exec_detached(
        self,
        handle: EnvironmentHandle,
        command: Sequence[str],
        *,
        env: Mapping[str, str] | None = None,
        workdir: str | None = None,
    ) -> None:
        self.calls.append(("exec_detached", list(command)))

    def restart(self, handle: EnvironmentHandle, timeout_seconds: int) -> None:
        self.calls.append(("restart", None))

    def run_job(
        self,
        handle: EnvironmentHandle,
        image: ImageInfo,
        command: Sequence[str],
        *,
        timeout_seconds: int,
        mounts: Sequence[Mount] = (),
        env: Mapping[str, str] | None = None,
        stdout_path: Path | None = None,
        stderr_path: Path | None = None,
    ) -> CommandResult:
        self.calls.append(("run_job", {"image": image.reference, "env": dict(env or {})}))
        sec_out = next((m.source for m in mounts if m.target == "/security-out"), None)
        if sec_out is not None:
            import json

            if self.sast_payload is not None and self.sast_exit == 0 and not self.sast_timeout:
                (sec_out / "opengrep.json").write_text(
                    json.dumps(self.sast_payload), encoding="utf-8"
                )
            return CommandResult(
                command=list(command),
                exit_code=None if self.sast_timeout else self.sast_exit,
                timed_out=self.sast_timeout,
                stderr="scanner failed" if self.sast_exit != 0 else "",
                duration_seconds=0.05,
            )
        results = next(m.source for m in mounts if m.target == "/results")
        if self.junit is not None:
            (results / "junit.xml").write_text(self.junit)
        return CommandResult(
            command=list(command),
            exit_code=None if self.tester_timeout else self.tester_exit,
            timed_out=self.tester_timeout,
            duration_seconds=0.1,
        )

    def copy_into(self, handle: EnvironmentHandle, source: Path, destination: str) -> None:
        self.calls.append(("copy_into", destination))

    def collect_logs(self, handle: EnvironmentHandle, destination: Path) -> dict[str, Path]:
        self._maybe_fail("collect_logs")
        return {}

    def destroy(self, handle: EnvironmentHandle) -> None:
        self.destroyed.append(handle.trial_id)
        self._maybe_fail("destroy")
