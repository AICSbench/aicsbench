"""The ``aicsbench`` command-line entry point."""

from __future__ import annotations

import functools
import hashlib
import json
import shlex
import shutil
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any, Optional

import typer
from pydantic import ValidationError
from rich.console import Console
from rich.table import Column, Table

from aicsbench import __version__
from aicsbench.agents.registry import ENTRY_POINT_GROUP, AgentRegistry, default_registry
from aicsbench.comparison import ComparisonMatrix, compare_matrix, compare_trials
from aicsbench.config.experiment import AgentSelection, ExperimentConfig, ToolingConfig
from aicsbench.config.loader import (
    SpecCatalog,
    format_validation_error,
    load_experiment,
    load_stack,
    load_task,
    read_document,
)
from aicsbench.config.settings import PlatformSettings
from aicsbench.dashboard import serve_dashboard
from aicsbench.environment.docker import DockerExecutionEnvironment
from aicsbench.errors import BenchmarkError, ConfigurationError, StackSelectionError
from aicsbench.logging_config import configure_logging
from aicsbench.models.enums import AuthMode, ComparisonDimension, ToolingMode, TrialStatus
from aicsbench.models.results import TrialResult
from aicsbench.orchestrator.orchestrator import BenchmarkOrchestrator, RunSummary, _platform_commit
from aicsbench.reporting import export_trials, render_report
from aicsbench.security.scoring import (
    BUNDLED_BASELINE_RULES,
    SastProfile,
    evaluate_security,
    format_report_text,
    parse_dast_junit,
    scan_local,
)
from aicsbench.site.export import export_site
from aicsbench.storage.base import ResultFilter
from aicsbench.storage.json_store import JsonResultStore
from aicsbench.submission.github import GitHub
from aicsbench.submission.models import Problem, Submitter
from aicsbench.submission.submit import DEFAULT_DATA_REPO, build_bundle, open_pull_request
from aicsbench.submission.validate import validate_bundle

app = typer.Typer(
    name="aicsbench",
    help="Benchmark AI coding agents across programming languages and frameworks.",
    no_args_is_help=True,
    add_completion=False,
)
console = Console()
err_console = Console(stderr=True)


@dataclass
class AppContext:
    settings: PlatformSettings
    registry: AgentRegistry

    @property
    def catalog(self) -> SpecCatalog:
        return SpecCatalog(self.settings)

    def orchestrator(self, run_id: str | None = None) -> BenchmarkOrchestrator:
        return BenchmarkOrchestrator(
            settings=self.settings,
            catalog=self.catalog,
            registry=self.registry,
            environment=DockerExecutionEnvironment(self.settings.docker, run_id=run_id),
            store=JsonResultStore(self.settings.results_dir),
        )


def _ctx(ctx: typer.Context) -> AppContext:
    obj = ctx.obj
    assert isinstance(obj, AppContext)
    return obj


def _split(value: str | None) -> list[str]:
    return [v.strip() for v in (value or "").split(",") if v.strip()]


def _dimensions(value: str) -> list[ComparisonDimension]:
    names = _split(value)
    if not names:
        raise ValueError("--by needs at least one dimension")
    dimensions = []
    for name in names:
        try:
            dimensions.append(ComparisonDimension(name))
        except ValueError:
            allowed = ", ".join(item.value for item in ComparisonDimension)
            raise ValueError(f"unknown --by value {name!r}; choose from {allowed}") from None
    return dimensions


def _fail(message: str, code: int = 1) -> typer.Exit:
    err_console.print(f"[red]error:[/red] {message}")
    return typer.Exit(code)


@app.callback()
def main_callback(
    ctx: typer.Context,
    tasks_dir: Annotated[Optional[Path], typer.Option(help="Benchmark task directory.")] = None,
    stacks_dir: Annotated[Optional[Path], typer.Option(help="Stack definition directory.")] = None,
    results_dir: Annotated[Optional[Path], typer.Option(help="Where results are stored.")] = None,
    log_level: Annotated[Optional[str], typer.Option(help="DEBUG, INFO, WARNING, ...")] = None,
    log_format: Annotated[Optional[str], typer.Option(help="'text' or 'json'.")] = None,
) -> None:
    overrides: dict[str, Any] = {
        k: v
        for k, v in {
            "tasks_dir": tasks_dir,
            "stacks_dir": stacks_dir,
            "results_dir": results_dir,
            "log_level": log_level,
            "log_format": log_format,
        }.items()
        if v is not None
    }
    try:
        settings = PlatformSettings(**overrides)
    except ValidationError as exc:
        raise _fail(f"invalid settings:\n{format_validation_error(exc)}") from None
    configure_logging(settings.log_level, settings.log_format)
    ctx.obj = AppContext(settings=settings, registry=default_registry)


@app.command()
def version() -> None:
    """Show the platform version."""
    console.print(f"aicsbench {__version__}")


@app.command()
def agents(
    ctx: typer.Context,
    check: Annotated[
        bool, typer.Option("--check", help="Check this host has each agent's credentials.")
    ] = False,
    auth: Annotated[
        AuthMode, typer.Option("--auth", help="Auth mode used by --check.")
    ] = AuthMode.SUBSCRIPTION,
) -> None:
    """List registered harnesses (coding-agent adapters)."""
    registry = _ctx(ctx).registry
    names = registry.names()
    if not names:
        console.print(
            "No agent adapters are registered yet. Adapters (Codex, Claude Code, OpenCode) "
            f"arrive in Phase 2; third parties can register via the '{ENTRY_POINT_GROUP}' "
            "entry point."
        )
        return
    table = Table("name", "display name", "auth modes", "tokens", "cost", "credentials")
    for name in names:
        adapter = registry.create(name)
        caps = adapter.capabilities()
        status = "-"
        if check:
            if auth not in caps.supported_auth_modes:
                status = f"{auth.value} not supported"
            else:
                try:
                    default = adapter.default_auth(auth)
                except ConfigurationError as exc:
                    status = str(exc)
                else:
                    missing = default.missing()
                    status = "found" if not missing else "; ".join(missing)
        table.add_row(
            name,
            adapter.display_name,
            ", ".join(m.value for m in caps.supported_auth_modes),
            "yes" if caps.reports_token_usage else "no",
            "yes" if caps.reports_cost else "no",
            status,
        )
    console.print(table)


@app.command()
def stacks(ctx: typer.Context) -> None:
    """List available language/framework stacks."""
    try:
        catalog = _ctx(ctx).catalog.stacks()
    except ConfigurationError as exc:
        raise _fail(str(exc)) from None
    if not catalog:
        console.print(f"No stacks found in {_ctx(ctx).settings.stacks_dir}")
        return
    table = Table(
        Column("id", no_wrap=True), "language", "framework", "@version", "image", "services"
    )
    for s in catalog.values():
        table.add_row(
            s.id,
            f"{s.language} {s.language_version}",
            f"{s.framework} {s.framework_version}",
            "yes" if s.framework_version_param else "-",
            s.image or f"build: {s.dockerfile}",
            ", ".join(svc.name for svc in s.services) or "-",
        )
    console.print(table)


@app.command()
def tasks(ctx: typer.Context) -> None:
    """List available benchmark tasks."""
    try:
        catalog = _ctx(ctx).catalog.tasks()
    except ConfigurationError as exc:
        raise _fail(str(exc)) from None
    if not catalog:
        console.print(f"No tasks found in {_ctx(ctx).settings.tasks_dir}")
        return
    table = Table(Column("id", no_wrap=True), "name", "mode", "stacks", "trials")
    for t in catalog.values():
        table.add_row(
            t.id,
            t.name,
            t.initial_state.mode.value,
            ", ".join(t.supported_stacks),
            str(t.default_trials),
        )
    console.print(table)


@app.command()
def validate(
    ctx: typer.Context,
    files: Annotated[
        Optional[list[Path]],
        typer.Argument(help="Task, stack or experiment files. Default: the whole catalog."),
    ] = None,
) -> None:
    """Validate task, stack and experiment files."""
    if not files:
        try:
            catalog = _ctx(ctx).catalog
            n_tasks, n_stacks = len(catalog.tasks()), len(catalog.stacks())
        except ConfigurationError as exc:
            raise _fail(str(exc)) from None
        console.print(f"[green]ok[/green] {n_tasks} task(s), {n_stacks} stack(s)")
        return
    failed = False
    for path in files:
        try:
            doc = read_document(path)
            if path.stem == "task":
                load_task(path)
            elif "functional_requirements" not in doc and "agents" in doc:
                load_experiment(path)
            else:
                load_stack(path)
            console.print(f"[green]ok[/green]   {path}")
        except ConfigurationError as exc:
            failed = True
            err_console.print(f"[red]fail[/red] {exc}")
    if failed:
        raise typer.Exit(1)


@app.command("validate-submission")
def validate_submission(
    ctx: typer.Context,
    paths: Annotated[list[Path], typer.Argument(help="Bundle directories to validate.")],
    against: Annotated[
        Optional[Path],
        typer.Option(
            "--against", help="Directory of already-merged bundles to reject duplicates against."
        ),
    ] = None,
    no_catalog_check: Annotated[
        bool,
        typer.Option(
            "--no-catalog-check",
            help="Rebuild mode: skip the task rule and the catalog suite check.",
        ),
    ] = False,
) -> None:
    """Validate submission bundles (docs/phase-5/schemas.md#validation-rules)."""
    catalog = _ctx(ctx).catalog
    if against is not None and not against.is_dir():
        raise _fail(f"not a directory: {against}", code=2)
    problems_found = False
    admitted: list[tuple[str | None, str | None]] = []
    for path in paths:
        if not path.is_dir():
            raise _fail(f"not a bundle directory: {path}", code=2)
        problems = validate_bundle(
            path, catalog, against=against, check_catalog=not no_catalog_check
        )
        if not problems:
            problems = _batch_duplicates(path, admitted)
        if problems:
            problems_found = True
            for problem in problems:
                typer.echo(str(problem))
        else:
            admitted.append(_bundle_identity(path))
            typer.echo(f"ok {path}")
    if problems_found:
        raise typer.Exit(1)


def _batch_duplicates(path: Path, admitted: list[tuple[str | None, str | None]]) -> list[Problem]:
    """Duplicate problems against bundles admitted earlier in this invocation.

    Each ``--against`` comparison is per invocation, so several bundles in one
    call must not admit the same run twice among themselves.
    """
    run_id, manifest_hash = _bundle_identity(path)
    problems: list[Problem] = []
    for other_run_id, other_hash in admitted:
        if run_id is not None and run_id == other_run_id:
            problems.append(
                Problem(
                    "duplicate",
                    path.name,
                    "same run_id as an earlier bundle in this invocation",
                )
            )
        elif manifest_hash is not None and manifest_hash == other_hash:
            problems.append(
                Problem(
                    "duplicate",
                    "manifest.json",
                    "identical manifest in an earlier bundle in this invocation",
                )
            )
    return problems


def _bundle_identity(bundle: Path) -> tuple[str | None, str | None]:
    """The bundle's run id and manifest.json SHA-256 for duplicate checks."""
    manifest_file = bundle / "manifest.json"
    run_id: str | None = None
    try:
        data = json.loads(manifest_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        pass
    else:
        value = data.get("run_id") if isinstance(data, dict) else None
        run_id = value if isinstance(value, str) else None
    try:
        manifest_hash = hashlib.sha256(manifest_file.read_bytes()).hexdigest()
    except OSError:
        manifest_hash = None
    return run_id, manifest_hash


@app.command()
def submit(
    ctx: typer.Context,
    run_id: Annotated[str, typer.Option("--run", help="The finished run to submit.")],
    name: Annotated[
        Optional[str], typer.Option("--name", help="Submitter name (default: git user.name).")
    ] = None,
    github: Annotated[
        Optional[str],
        typer.Option("--github", help="GitHub handle (default: the account gh is logged in as)."),
    ] = None,
    notes: Annotated[
        str, typer.Option("--notes", help="Hardware or anything unusual, up to 2000 characters.")
    ] = "",
    with_logs: Annotated[
        bool, typer.Option("--with-logs", help="Include each trial's logs folder (scanned).")
    ] = False,
    out: Annotated[
        Optional[Path],
        typer.Option("--out", help="Write the bundle to DIR/submissions/... instead of a PR."),
    ] = None,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Show the bundle and its validation only.")
    ] = False,
    data_repo: Annotated[
        str, typer.Option("--data-repo", help="Repository the pull request goes to.")
    ] = DEFAULT_DATA_REPO,
    against: Annotated[
        Optional[Path],
        typer.Option(
            "--against", help="With --out or --dry-run: a data repository checkout for duplicates."
        ),
    ] = None,
) -> None:
    """Pack a finished run into a bundle and open a pull request on the data repository."""
    if out is not None and dry_run:
        raise _fail("use either --out or --dry-run", code=2)
    pr_mode = out is None and not dry_run
    if pr_mode and against is not None:
        raise _fail("--against is for --out and --dry-run; PR mode checks upstream itself", 2)
    if against is not None and not against.is_dir():
        raise _fail(f"not a directory: {against}", code=2)
    settings, catalog = _ctx(ctx).settings, _ctx(ctx).catalog
    gh = GitHub()
    logged_in = gh.logged_in()
    if pr_mode and not logged_in:
        raise _fail(
            "the GitHub CLI (gh) is not installed or not logged in. Run `gh auth login`, or "
            f"write the bundle with `aicsbench submit --run {run_id} --out DIR`, copy "
            f"DIR/submissions/ into a fork of {data_repo} and open the pull request by hand."
        )
    try:
        handle = (github or "").removeprefix("@") or (gh.login() if logged_in else None)
        submitter_name = name or gh.git_user_name()
        if not submitter_name:
            raise _fail("no submitter name: pass --name or set git config user.name", code=2)
        with tempfile.TemporaryDirectory(prefix="aicsbench-submit-") as tmp:
            bundle = build_bundle(
                settings,
                catalog,
                run_id,
                Path(tmp) / "bundle",
                submitter=Submitter(name=submitter_name, github=handle),
                notes=notes,
                with_logs=with_logs,
            )
            for warning in bundle.warnings:
                err_console.print(f"[yellow]warning[/yellow] {warning}")
            problems = bundle.problems
            url = None
            if not problems and pr_mode:
                assert handle is not None
                url, problems = open_pull_request(
                    bundle,
                    catalog,
                    gh,
                    data_repo,
                    Path(tmp) / "clones",
                    author_name=submitter_name,
                    author_handle=handle,
                )
            elif not problems:
                problems = validate_bundle(bundle.path, catalog, against=against)
                if against is None:
                    typer.echo("duplicate check skipped: pass --against DIR (a data checkout)")
            if problems:
                for problem in problems:
                    typer.echo(str(problem))
                raise _fail("the bundle was refused; nothing was written or sent")
            relative = Path("submissions") / bundle.task_id / bundle.run_id
            if dry_run:
                for file in sorted(bundle.path.rglob("*")):
                    if file.is_file():
                        typer.echo(
                            f"{file.stat().st_size:>10}  {relative / file.relative_to(bundle.path)}"
                        )
                typer.echo("validation: ok")
            elif out is not None:
                target = out / relative
                if target.exists():
                    raise _fail(f"{target} already exists")
                shutil.copytree(bundle.path, target)
                typer.echo(f"wrote {target}")
            else:
                typer.echo(url)
    except (BenchmarkError, OSError) as exc:
        raise _fail(str(exc)) from None


@app.command()
def run(
    ctx: typer.Context,
    config: Annotated[
        Optional[Path], typer.Option("--config", "-c", help="Experiment YAML/JSON file.")
    ] = None,
    agents_opt: Annotated[
        Optional[str],
        typer.Option("--agents", help="Comma-separated 'agent' or 'agent:model' entries."),
    ] = None,
    task: Annotated[Optional[str], typer.Option("--task", help="Benchmark task id.")] = None,
    title: Annotated[
        Optional[str], typer.Option("--title", help="Public run title (up to 100 characters).")
    ] = None,
    stacks_opt: Annotated[
        Optional[str],
        typer.Option(
            "--stacks",
            help="Comma-separated stack ids; 'id@x.y.z' selects the framework version "
            "on stacks that accept one (see 'aicsbench stacks').",
        ),
    ] = None,
    trials: Annotated[Optional[int], typer.Option("--trials", min=1)] = None,
    repairs: Annotated[Optional[int], typer.Option("--repairs", min=0, max=5)] = None,
    parallel: Annotated[Optional[int], typer.Option("--parallel", min=1, max=8)] = None,
    mode: Annotated[
        Optional[ToolingMode], typer.Option("--mode", help="Tooling mode (default: standard).")
    ] = None,
    auth: Annotated[
        Optional[AuthMode],
        typer.Option("--auth", help="Agent auth mode for every agent (default: subscription)."),
    ] = None,
    seed: Annotated[Optional[int], typer.Option("--seed", help="Ordering seed.")] = None,
    no_shuffle: Annotated[
        bool, typer.Option("--no-shuffle", help="Keep the matrix order (not recommended).")
    ] = False,
    security_scan: Annotated[
        Optional[bool],
        typer.Option(
            "--security-scan/--no-security-scan",
            help="Run post-trial Opengrep SAST scan (DAST from JUnit always runs when present).",
        ),
    ] = None,
    sast_profile: Annotated[
        Optional[str],
        typer.Option(
            "--sast-profile",
            help="SAST rule profile: 'high-precision' (default) or 'full'.",
        ),
    ] = None,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Show the trial plan without executing.")
    ] = False,
) -> None:
    """Run a benchmark experiment (use --dry-run to preview the plan)."""
    try:
        if config is not None:
            exp = load_experiment(config)
            updates: dict[str, object] = {}
            if agents_opt:
                updates["agents"] = [AgentSelection.parse(a) for a in _split(agents_opt)]
            if task:
                updates["task"] = task
            if title is not None:
                updates["title"] = title
            if stacks_opt:
                updates["stacks"] = _split(stacks_opt)
            if trials:
                updates["trials"] = trials
            if repairs is not None:
                updates["max_repairs"] = repairs
            if parallel is not None:
                updates["max_parallel"] = parallel
            if seed is not None:
                updates["seed"] = seed
            if no_shuffle:
                updates["randomize_order"] = False
            if mode is not None:
                updates["tooling"] = {**exp.tooling.model_dump(), "mode": mode}
            if auth is not None:
                updates["auth_mode"] = auth
            exp = ExperimentConfig.model_validate({**exp.model_dump(), **updates})
        else:
            if not (agents_opt and task and stacks_opt):
                raise _fail("provide --config, or all of --agents, --task and --stacks", 2)
            exp = ExperimentConfig(
                task=task,
                title=title,
                agents=[AgentSelection.parse(a) for a in _split(agents_opt)],
                stacks=_split(stacks_opt),
                trials=trials,
                max_repairs=repairs or 0,
                max_parallel=parallel or 1,
                tooling=ToolingConfig(mode=mode or ToolingMode.STANDARD),
                auth_mode=auth or AuthMode.SUBSCRIPTION,
                seed=seed,
                randomize_order=not no_shuffle,
            )
    except ValidationError as exc:
        raise _fail(f"invalid experiment:\n{format_validation_error(exc)}") from None
    except ConfigurationError as exc:
        raise _fail(str(exc)) from None

    sec_updates: dict[str, Any] = {}
    if security_scan is not None:
        sec_updates["sast_enabled"] = security_scan
    if sast_profile is not None:
        if sast_profile not in ("high-precision", "full"):
            raise _fail("invalid --sast-profile; choose 'high-precision' or 'full'", 2)
        sec_updates["sast_profile"] = sast_profile
    if sec_updates:
        app_ctx = _ctx(ctx)
        app_ctx.settings = app_ctx.settings.model_copy(
            update={"security": app_ctx.settings.security.model_copy(update=sec_updates)}
        )

    orchestrator = _ctx(ctx).orchestrator()
    try:
        plan = orchestrator.plan(exp)
    except StackSelectionError as exc:
        raise _fail(str(exc), 2) from None
    except BenchmarkError as exc:
        raise _fail(str(exc)) from None

    console.print(
        f"Run [bold]{plan.run_id}[/bold]: task [bold]{plan.task_id}[/bold], "
        f"{len(plan.trials)} trial(s), {plan.trials_per_combination} per combination, "
        f"tooling mode {exp.tooling.mode.value}, auth {plan.auth_mode.value}, "
        f"repairs {exp.max_repairs}, parallel {exp.max_parallel}, seed {plan.seed}"
    )
    if exp.title is not None:
        console.print(f"Title: {exp.title}", markup=False)
    table = Table("#", "trial id", "agent", "model", "stack", "repetition")
    for t in plan.trials:
        table.add_row(
            str(t.execution_order + 1),
            t.trial_id,
            t.agent.agent,
            t.agent.model or "(default)",
            t.resolved_stack,
            str(t.trial_index + 1),
        )
    console.print(table)

    issues = orchestrator.preflight(plan)
    for issue in issues:
        colour = "red" if issue.severity == "error" else "yellow"
        err_console.print(f"[{colour}]{issue.severity}[/{colour}] {issue.subject}: {issue.message}")
    if dry_run:
        return
    if any(i.severity == "error" for i in issues):
        raise _fail("pre-flight checks failed; nothing was executed")

    # Execute exactly the plan shown above: same run id, same seed.
    exp = exp.model_copy(update={"seed": plan.seed})
    runner = _ctx(ctx).orchestrator(run_id=plan.run_id)
    try:
        version = runner.environment.check()
    except BenchmarkError as exc:
        raise _fail(str(exc)) from None
    console.print(f"Docker {version}. Results: {_ctx(ctx).settings.results_dir / plan.run_id}")

    try:
        summary = runner.run(
            exp,
            on_trial_complete=functools.partial(_print_trial, total=len(plan.trials)),
            run_id=plan.run_id,
        )
    except BenchmarkError as exc:
        raise _fail(str(exc)) from None
    _print_run_summary(ctx, summary)


@app.command()
def resume(ctx: typer.Context, run_id: str) -> None:
    """Resume a usage-limited run or interrupted extension; no matrix overrides."""
    try:
        runner = _ctx(ctx).orchestrator(run_id=run_id)
        summary = runner.resume(run_id, on_trial_complete=_print_trial)
    except BenchmarkError as exc:
        raise _fail(str(exc)) from None
    _print_run_summary(ctx, summary)


@app.command()
def extend(
    ctx: typer.Context,
    run_id: str,
    config: Annotated[
        Path, typer.Option("--config", "-c", help="Experiment with new agents only.")
    ],
) -> None:
    """Add new agent selections to a completed run, keeping its run ID and results."""
    try:
        runner = _ctx(ctx).orchestrator(run_id=run_id)
        summary = runner.extend(run_id, load_experiment(config), on_trial_complete=_print_trial)
    except BenchmarkError as exc:
        raise _fail(str(exc)) from None
    _print_run_summary(ctx, summary)


def _format_security_cell(result: TrialResult) -> str:
    sec = result.metrics.security
    if not sec.score.is_available or sec.score.value is None:
        return "n/a"
    grade = sec.grade.value or "?"
    text = f"{sec.score.value}/100 [{grade}]"
    details: list[str] = []
    if (
        sec.raw_score.is_available
        and sec.raw_score.value is not None
        and sec.raw_score.value != sec.score.value
    ):
        details.append(f"raw {sec.raw_score.value}")
    crit = (sec.dast_critical.value or 0) + (sec.sast_critical.value or 0)
    high = (sec.dast_high.value or 0) + (sec.sast_high.value or 0)
    sev_parts: list[str] = []
    if crit > 0:
        sev_parts.append(f"{crit}C")
    if high > 0:
        sev_parts.append(f"{high}H")
    if sev_parts:
        details.append("/".join(sev_parts))
    if details:
        text += f" ({', '.join(details)})"
    return text


def _print_trial(result: TrialResult, total: int | None = None) -> None:
    secs = result.metrics.performance.agent_execution_seconds.value
    tests = result.metrics.quality
    detail = f"agent {secs:.0f}s" if secs is not None else "agent n/a"
    if tests.tests_total.is_available:
        detail += f", tests {tests.tests_passed.value}/{tests.tests_total.value}"
    if result.metrics.security.score.is_available:
        detail += f", sec {_format_security_cell(result)}"
    if result.rate_limited:
        detail += ", rate limited"
    order = str(result.execution_order + 1) + (f"/{total}" if total is not None else "")
    console.print(
        f"[{order}] {result.trial_id} "
        f"{result.agent.agent_model} @ {result.environment.stack}: "
        f"[bold]{result.status.value}[/bold] ({detail})"
        + (f" - {result.error}" if result.error else "")
    )


def _print_run_summary(ctx: typer.Context, summary: RunSummary) -> None:
    counts = ", ".join(f"{k} {v}" for k, v in sorted(summary.by_status.items()))
    if not summary.paused:
        console.print(f"Run {summary.run_id} finished: {counts}")
        return
    console.print(f"Run {summary.run_id} paused (incomplete; usage limit): {counts}")
    command = ["aicsbench"]
    if ctx.parent is not None:
        for option in ("results_dir", "tasks_dir", "stacks_dir"):
            if (value := ctx.parent.params.get(option)) is not None:
                command.extend(("--" + option.replace("_", "-"), str(value)))
    command.extend(("resume", summary.run_id))
    console.print("After quota resets, run:")
    console.print(shlex.join(command), markup=False, soft_wrap=True)
    raise typer.Exit(75)


@app.command()
def results(
    ctx: typer.Context,
    run_id: Annotated[Optional[str], typer.Option("--run", help="Only this run.")] = None,
    agent: Annotated[Optional[str], typer.Option()] = None,
    harness_version: Annotated[
        Optional[str],
        typer.Option("--harness-version", help="Only this harness (agent CLI) version."),
    ] = None,
    model: Annotated[Optional[str], typer.Option()] = None,
    stack: Annotated[Optional[str], typer.Option()] = None,
    language: Annotated[Optional[str], typer.Option()] = None,
    framework: Annotated[Optional[str], typer.Option()] = None,
    task: Annotated[Optional[str], typer.Option()] = None,
    mode: Annotated[Optional[ToolingMode], typer.Option("--mode")] = None,
    status: Annotated[Optional[TrialStatus], typer.Option()] = None,
    auth: Annotated[Optional[AuthMode], typer.Option("--auth")] = None,
    rate_limited: Annotated[
        Optional[bool],
        typer.Option("--rate-limited/--not-rate-limited", help="Only (or exclude) flagged trials."),
    ] = None,
) -> None:
    """List stored trial results, with optional filters."""
    store = JsonResultStore(_ctx(ctx).settings.results_dir)
    filters = ResultFilter(
        run_id=run_id,
        agent=agent,
        harness_version=harness_version,
        model=model,
        stack=stack,
        language=language,
        framework=framework,
        task=task,
        tooling_mode=mode,
        status=status,
        auth_mode=auth,
        rate_limited=rate_limited,
    )
    try:
        checkpoint = store.load_checkpoint(run_id) if run_id is not None else None
        if checkpoint is not None and checkpoint.paused:
            console.print(f"Run {run_id} is paused (incomplete; usage limit).")
        rows = list(store.iter_trials(filters))
    except BenchmarkError as exc:
        raise _fail(str(exc)) from None
    if not rows:
        console.print("No results match.")
        return
    has_security = any(r.metrics.security.score.is_available for r in rows)
    columns = [
        "run",
        "trial",
        "task",
        "agent",
        "model",
        "stack",
        "mode",
        "auth",
        "status",
        "agent time",
    ]
    if has_security:
        columns.append("security")
    table = Table(*columns)
    for r in rows:
        secs = r.metrics.performance.agent_execution_seconds
        cells = [
            r.run_id,
            r.trial_id,
            r.task_id,
            r.agent.name,
            r.agent.model_label,
            r.environment.stack,
            r.tooling.mode.value,
            r.agent.auth_mode.value,
            r.status.value + (" (rate limited)" if r.rate_limited else ""),
            f"{secs.value:.1f}s" if secs.value is not None else "n/a",
        ]
        if has_security:
            cells.append(_format_security_cell(r))
        table.add_row(*cells)
    console.print(table)


@app.command()
def compare(
    ctx: typer.Context,
    by: Annotated[
        str,
        typer.Option(
            "--by",
            help="Comma-separated dimensions, e.g. stack or stack,model. "
            "Harness is the agent CLI (e.g. claude, codex, commandcode, opencode, "
            "kilo, amp, copilot, cursor, grok, pi, qwen, goose, vibe, mini, cline, "
            "junie, trae, codebuddy, xkcode, mimo, jcode, zcode).",
        ),
    ] = "stack",
    run_id: Annotated[Optional[str], typer.Option("--run")] = None,
    agent: Annotated[Optional[str], typer.Option()] = None,
    model: Annotated[Optional[str], typer.Option()] = None,
    stack: Annotated[Optional[str], typer.Option()] = None,
    task: Annotated[Optional[str], typer.Option()] = None,
    tasks_opt: Annotated[
        Optional[str],
        typer.Option(
            "--tasks",
            "--matrix",
            help="Comma-separated tasks, each optionally <id>@<version>: one column per "
            "task (newest version by default), rows from --by, plus an overall.",
        ),
    ] = None,
    mode: Annotated[Optional[ToolingMode], typer.Option("--mode")] = None,
    auth: Annotated[Optional[AuthMode], typer.Option("--auth")] = None,
    min_trials: Annotated[int, typer.Option("--min-trials", min=1)] = 3,
) -> None:
    """Compare success rates and passing agent times from stored trials."""
    store = JsonResultStore(_ctx(ctx).settings.results_dir)
    columns = _split(tasks_opt)
    if len(columns) == 1 and "@" not in columns[0] and task is None:
        task = columns[0]
        columns = []
    if columns and task is not None:
        raise _fail("use either --task or --tasks", 2)
    filters = ResultFilter(
        run_id=run_id,
        agent=agent,
        model=model,
        stack=stack,
        task=task,
        tooling_mode=mode,
        auth_mode=auth,
    )
    try:
        dimensions = _dimensions(by)
        if columns:
            trials = list(store.iter_trials(filters))
            # Each column must hold one acceptance suite. Runs without a recorded
            # hash (before task 2) pool with each other, as single-task compare
            # does, but never with a run whose hash is known.
            # Manifests are read only for runs in the selected columns.
            suite_of = functools.cache(lambda run: store.load_manifest(run).acceptance_suite_sha256)
            matrix = compare_matrix(
                trials, dimensions, columns, filters, min_trials, suite_of=suite_of
            )
            _print_matrix(matrix, dimensions)
            return
        rows = compare_trials(list(store.iter_trials(filters)), dimensions, min_trials)
    except (BenchmarkError, ValueError) as exc:
        raise _fail(str(exc)) from None
    if not rows:
        console.print("No results match.")
        return
    has_security = any(row.security_samples > 0 for row in rows)
    headers = [
        " + ".join(dimension.value for dimension in dimensions),
        "pass",
        "limits",
        "timed",
        "mean",
        "sd",
        "cost",
        "cost n",
    ]
    if has_security:
        headers.extend(["sec", "sec raw"])
    headers.append("conf")
    table = Table(*headers)
    for row in rows:
        cells = [
            row.value,
            f"{row.passed}/{row.trials}",
            str(row.rate_limited),
            str(row.timed),
            f"{row.mean_seconds:.1f}s" if row.mean_seconds is not None else "n/a",
            f"{row.stdev_seconds:.1f}s" if row.stdev_seconds is not None else "n/a",
            f"${row.mean_cost_usd:.4f}" if row.mean_cost_usd is not None else "n/a",
            str(row.cost_samples),
        ]
        if has_security:
            cells.extend(
                [
                    (
                        f"{row.mean_security_score:.1f}"
                        if row.mean_security_score is not None
                        else "n/a"
                    ),
                    (
                        f"{row.mean_security_raw_score:.1f}"
                        if row.mean_security_raw_score is not None
                        else "n/a"
                    ),
                ]
            )
        cells.append("low" if row.low_confidence else "ok")
        table.add_row(*cells)
    console.print(table)


def _print_matrix(matrix: ComparisonMatrix, dimensions: list[ComparisonDimension]) -> None:
    if not matrix.rows and all(column.refused is None for column in matrix.columns):
        console.print("No results match.")
        return
    headers = [
        f"{column.task}@{column.task_version or '-'}"
        + (f"\nrefused: {column.refused}" if column.refused else "")
        for column in matrix.columns
    ]
    table = Table(" + ".join(d.value for d in dimensions), *headers, "overall", "mean rank")
    for row in matrix.rows:
        cells = []
        for cell, column in zip(row.cells, matrix.columns, strict=True):
            if column.refused is not None:
                cells.append("refused")
            elif cell is None:
                cells.append("(no data)")
            else:
                secs = f"{cell.mean_seconds:.0f}s" if cell.mean_seconds is not None else "n/a"
                low = " (low)" if cell.low_confidence else ""
                cells.append(f"{cell.passed / cell.trials:.0%} · {secs}{low}")
        overall = row.overall
        rate = f"{overall.success_rate:.0%}" if overall.success_rate is not None else "n/a"
        table.add_row(
            row.value,
            *cells,
            f"{rate} · {overall.covered}/{overall.columns}"
            + ("" if overall.complete else " incomplete"),
            f"{overall.mean_rank:.2f}" if overall.mean_rank is not None else "n/a",
        )
    console.print(table)


@app.command()
def export(
    ctx: typer.Context,
    run_id: Annotated[Optional[str], typer.Option("--run")] = None,
    fmt: Annotated[str, typer.Option("--format", help="csv or jsonl.")] = "csv",
    agent: Annotated[Optional[str], typer.Option()] = None,
    model: Annotated[Optional[str], typer.Option()] = None,
    stack: Annotated[Optional[str], typer.Option()] = None,
    task: Annotated[Optional[str], typer.Option()] = None,
) -> None:
    """Write flat per-trial results to stdout."""
    store = JsonResultStore(_ctx(ctx).settings.results_dir)
    try:
        trials = list(
            store.iter_trials(
                ResultFilter(run_id=run_id, agent=agent, model=model, stack=stack, task=task)
            )
        )
        typer.echo(export_trials(trials, fmt), nl=False)
    except (BenchmarkError, ValueError) as exc:
        raise _fail(str(exc)) from None


@app.command()
def report(
    ctx: typer.Context,
    run_id: Annotated[Optional[str], typer.Option("--run")] = None,
    fmt: Annotated[str, typer.Option("--format", help="markdown, json or csv.")] = "markdown",
    by: Annotated[
        ComparisonDimension,
        typer.Option("--by", help="Dimension to compare. Harness is the agent CLI."),
    ] = ComparisonDimension.STACK,
    agent: Annotated[Optional[str], typer.Option()] = None,
    model: Annotated[Optional[str], typer.Option()] = None,
    stack: Annotated[Optional[str], typer.Option()] = None,
    task: Annotated[Optional[str], typer.Option()] = None,
    mode: Annotated[Optional[ToolingMode], typer.Option("--mode")] = None,
    auth: Annotated[Optional[AuthMode], typer.Option("--auth")] = None,
    min_trials: Annotated[int, typer.Option("--min-trials", min=1)] = 3,
) -> None:
    """Write an aggregate comparison report to stdout."""
    store = JsonResultStore(_ctx(ctx).settings.results_dir)
    try:
        trials = list(
            store.iter_trials(
                ResultFilter(
                    run_id=run_id,
                    agent=agent,
                    model=model,
                    stack=stack,
                    task=task,
                    tooling_mode=mode,
                    auth_mode=auth,
                )
            )
        )
        rows = compare_trials(trials, by, min_trials)
        if not rows:
            raise ValueError("no results match")
        typer.echo(render_report(rows, by, fmt, trials), nl=False)
    except (BenchmarkError, ValueError) as exc:
        raise _fail(str(exc)) from None


@app.command("security-score")
def security_score(
    target: Annotated[
        Optional[Path],
        typer.Argument(help="Workspace directory or source file to scan with Opengrep."),
    ] = None,
    junit: Annotated[
        Optional[Path],
        typer.Option("--junit", help="Path to acceptance junit.xml for Runtime DAST scoring."),
    ] = None,
    git_diff: Annotated[
        Optional[str],
        typer.Option("--git-diff", help="Only scan files changed since this git ref."),
    ] = None,
    opengrep: Annotated[
        Optional[str],
        typer.Option("--opengrep", help="Path to local opengrep binary (default: search PATH)."),
    ] = None,
    rules_dir: Annotated[
        Optional[Path],
        typer.Option("--rules-dir", help="Path to local opengrep-rules checkout."),
    ] = None,
    baseline_rules: Annotated[
        Optional[Path],
        typer.Option("--baseline-rules", help="Custom baseline rules YAML."),
    ] = None,
    no_baseline_rules: Annotated[
        bool, typer.Option("--no-baseline-rules", help="Disable bundled baseline rules.")
    ] = False,
    sast_profile: Annotated[
        str,
        typer.Option("--sast-profile", help="SAST profile: 'high-precision' or 'full'."),
    ] = "high-precision",
    as_json: Annotated[bool, typer.Option("--json", help="Emit JSON report.")] = False,
) -> None:
    """Score a local workspace and/or acceptance JUnit XML for security (DAST + SAST)."""
    if sast_profile not in ("high-precision", "full"):
        raise _fail("invalid --sast-profile; choose 'high-precision' or 'full'", 2)
    profile: SastProfile = "full" if sast_profile == "full" else "high-precision"
    if target is None and junit is None:
        raise _fail("provide a target path, --junit, or both", 2)
    try:
        if target is None:
            assert junit is not None
            dast = parse_dast_junit(junit)
            report = evaluate_security(
                target=str(junit),
                dast=dast,
                sast_raw_results=None,
                sast_profile=profile,
                sast_unavailable_reason="no source target supplied",
            )
        else:
            if not target.exists():
                raise _fail(f"target not found: {target}", 2)
            og = opengrep or shutil.which("opengrep") or "opengrep"
            if shutil.which(og) is None and not Path(og).is_file():
                raise _fail(f"opengrep binary not found: {og}")
            baseline = (
                None
                if no_baseline_rules
                else (baseline_rules if baseline_rules is not None else BUNDLED_BASELINE_RULES)
            )
            report = scan_local(
                target,
                opengrep_bin=og,
                rules_dir=rules_dir,
                baseline_rules=baseline,
                git_diff_base=git_diff,
                junit_path=junit,
                sast_profile=profile,
            )
    except typer.Exit:
        raise
    except Exception as exc:
        raise _fail(str(exc)) from None

    if as_json:
        typer.echo(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
    else:
        typer.echo(format_report_text(report))


@app.command()
def dashboard(
    ctx: typer.Context,
    port: Annotated[int, typer.Option("--port", min=1, max=65535)] = 8765,
) -> None:
    """Serve a local results dashboard (use an SSH tunnel on a remote host)."""
    try:
        serve_dashboard(_ctx(ctx).settings.results_dir, port)
    except KeyboardInterrupt:
        pass
    except OSError as exc:
        raise _fail(str(exc)) from None


site_app = typer.Typer(help="Build the public website's data (aicsbench/web renders it).")
app.add_typer(site_app, name="site")


@site_app.command("export")
def site_export(
    ctx: typer.Context,
    data: Annotated[Path, typer.Option("--data", help="A checkout of aicsbench/data.")],
    out: Annotated[Path, typer.Option("--out", help="Output folder; emptied first.")],
    base_url: Annotated[
        str, typer.Option("--base-url", help="Absolute URL the site is served from.")
    ],
) -> None:
    """Write the site export (docs/phase-5/schemas.md#site-export)."""
    try:
        summary = export_site(
            data,
            out,
            base_url,
            _ctx(ctx).catalog,
            built_at=datetime.now(timezone.utc),
            platform_git_commit=_platform_commit(),
        )
    except BenchmarkError as exc:
        raise _fail(str(exc)) from None
    for skipped in summary.skipped:
        err_console.print(f"[yellow]warning[/yellow] skipped invalid bundle {skipped.path}")
        for problem in skipped.problems:
            err_console.print(f"  {problem}")
    console.print(
        f"Exported {summary.runs} run(s), {summary.trials} trial(s), {summary.pages} page(s) "
        f"to {out}"
    )


def main() -> None:
    app()
