"""The "Reproduce this run" command for a run page (AICSbench/web#30).

Built here, beside the CLI that owns the flags and their defaults, so the site
only renders and copies it. Everything comes from the published bundle, which
``aicsbench submit`` has already sanitized: no key, private endpoint address
or host path can appear. A setting with no CLI flag switches the command to
``aicsbench run --config`` on the manifest's own ``experiment`` block, and a
custom-endpoint run says that the reader must bring their own gateway.
"""

from __future__ import annotations

import json
import re
import shlex
from collections import Counter
from typing import Any, Literal

from aicsbench.site.load import Bundle
from aicsbench.site.models import Reproduce

RUN = "uvx aicsbench run"
GATEWAY_EXAMPLES = "https://github.com/AICSbench/aicsbench/tree/main/examples"

ReproduceKind = Literal["command", "config", "gateway"]


_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")


def _plain(value: str) -> str:
    """Submitted free text on one line, so it cannot leave a ``#`` comment."""
    return _CONTROL.sub(" ", value).strip()


def _agent_spec(agent: str, model: str | None) -> str:
    return f"{agent}:{model}" if model else agent


def _config_only(experiment: dict[str, Any]) -> list[str]:
    """Recorded settings that ``aicsbench run`` cannot express as flags."""
    found: list[str] = []
    agents = experiment.get("agents")
    for agent in agents if isinstance(agents, list) else []:
        if not isinstance(agent, dict):
            continue
        if agent.get("reasoning_effort"):
            found.append("reasoning effort")
        if agent.get("options"):
            found.append("agent options")
        if agent.get("auth"):
            found.append("per-agent auth")
        model = agent.get("model")
        if isinstance(model, str) and "," in model:
            found.append("a model ID containing a comma")
    tooling = experiment.get("tooling")
    if isinstance(tooling, dict):
        if tooling.get("enabled_tools"):
            found.append("enabled tools")
        if tooling.get("mcp_servers"):
            found.append("MCP servers")
    if experiment.get("timeouts"):
        found.append("timeouts")
    if experiment.get("stop_on_infra_error"):
        found.append("stop on infrastructure error")
    if experiment.get("labels"):
        found.append("labels")
    return list(dict.fromkeys(found))


def _has_endpoint(experiment: dict[str, Any], bundle: Bundle) -> bool:
    agents = experiment.get("agents")
    recorded = any(
        isinstance(agent, dict) and agent.get("endpoint")
        for agent in (agents if isinstance(agents, list) else [])
    )
    return recorded or any(trial.agent.endpoint_host for trial in bundle.trials)


def _agents(
    experiment: dict[str, Any], bundle: Bundle
) -> tuple[list[tuple[str, str | None]], bool]:
    """``(agent, model)`` pairs, and whether they came from the trials instead of the manifest."""
    agents = experiment.get("agents")
    recorded = [
        (agent["agent"], model if isinstance(model := agent.get("model"), str) else None)
        for agent in (agents if isinstance(agents, list) else [])
        if isinstance(agent, dict) and isinstance(agent.get("agent"), str)
    ]
    if recorded:
        return list(dict.fromkeys(recorded)), False
    from_trials = [(trial.agent.name, trial.agent.requested_model) for trial in bundle.trials]
    return list(dict.fromkeys(from_trials)), True


def _stacks(experiment: dict[str, Any], bundle: Bundle) -> tuple[list[str], bool]:
    stacks = experiment.get("stacks")
    recorded = [s for s in (stacks if isinstance(stacks, list) else []) if isinstance(s, str)]
    if recorded:
        return recorded, False
    return list(dict.fromkeys(trial.environment.stack for trial in bundle.trials)), True


def _trials(experiment: dict[str, Any], bundle: Bundle) -> tuple[int | None, bool]:
    """Trials per agent and stack, and whether the recorded counts differ.

    The recorded value when there is one; otherwise the largest count among the
    recorded trials, which runs more trials than the original for any agent and
    stack that had fewer.
    """
    recorded = experiment.get("trials")
    if type(recorded) is int and recorded >= 1:
        return recorded, False
    counts = Counter(
        (trial.agent.name, trial.agent.requested_model, trial.environment.stack)
        for trial in bundle.trials
    )
    if not counts:
        return None, False
    return max(counts.values()), len(set(counts.values())) > 1


def _harness_versions(bundle: Bundle) -> str:
    versions = dict.fromkeys(
        _plain(f"{trial.agent.name} {trial.agent.version or '(version unknown)'}")
        for trial in bundle.trials
    )
    return ", ".join(versions) or "not recorded"


def _platform(bundle: Bundle) -> str:
    info = bundle.submission
    commit = info.platform_git_commit
    return _plain(f"aicsbench {info.platform_version}" + (f" ({commit[:7]})" if commit else ""))


def _lines(args: list[str]) -> str:
    """One shell command, one flag per line."""
    return " \\\n  ".join(args)


def build_reproduce(bundle: Bundle) -> Reproduce:
    info = bundle.submission
    manifest = bundle.manifest
    experiment = manifest.experiment if isinstance(manifest.experiment, dict) else {}
    recorded_task = experiment.get("task")
    task = recorded_task if isinstance(recorded_task, str) else info.task_id
    suite = info.acceptance_suite_sha256[:8]
    header = [
        f"# Reproduce run {info.run_id} · {_platform(bundle)}",
        f"# Original harness: {_harness_versions(bundle)} · {_plain(task)}"
        f" v{_plain(info.task_version)} · suite {suite}",
    ]
    notes = [
        f"Harness versions follow your aicsbench install. This run used "
        f"{_harness_versions(bundle)} with {_platform(bundle)}; reproducing it exactly "
        "needs that version.",
        f"--task runs the catalog's current task. This run used version "
        f"{_plain(info.task_version)} "
        f"with acceptance suite {suite}; compare them before rerunning.",
    ]

    agents, agents_from_trials = _agents(experiment, bundle)
    stacks, stacks_from_trials = _stacks(experiment, bundle)
    config_only = _config_only(experiment)
    if agents_from_trials and any(model and "," in model for _, model in agents):
        config_only.append("a model ID containing a comma")
    endpoint = _has_endpoint(experiment, bundle)
    from_trials_note = (
        "This run's manifest does not list its agents or stacks, so they come from the "
        "recorded trials."
    )
    kind: ReproduceKind
    if endpoint or config_only:
        kind = "gateway" if endpoint else "config"
        # ExperimentConfig requires agents and stacks, which an older manifest may
        # not record: fill them from the trials and keep what it does record.
        fill: dict[str, Any] = {}
        if agents_from_trials:
            fill["agents"] = [
                {"agent": agent, **({"model": model} if model else {})} for agent, model in agents
            ]
        if stacks_from_trials:
            fill["stacks"] = stacks
        query = shlex.quote(f".experiment + {json.dumps(fill)}") if fill else "'.experiment'"
        body = [
            '# Save the "experiment" object of this run\'s manifest.json as experiment.json:',
            f"jq {query} manifest.json > experiment.json",
            _lines(
                [
                    RUN,
                    "--config experiment.json",
                    f"--seed {manifest.seed}",
                    f"--auth {shlex.quote(manifest.auth_mode.value)}",
                ]
            ),
        ]
        notes.insert(
            0,
            "Bring your own credentials. The configuration names credential variables, "
            "never their values.",
        )
        notes.append(
            "Read experiment.json before you run it: it is the submitter's configuration "
            "and can set harness options, tools and MCP servers that run on your machine."
        )
        if config_only:
            notes.append(
                "Some recorded settings have no command-line flag, so the command runs the "
                f"recorded configuration: {', '.join(dict.fromkeys(config_only))}."
            )
        if fill:
            notes.append(from_trials_note)
        if endpoint:
            notes.append(
                "This run went through a custom endpoint. The public manifest replaces a "
                "private gateway address with 'custom', so set each agent's endpoint "
                "base_url to your own gateway and export the key variable named in "
                f"api_key_env. Gateway examples: {GATEWAY_EXAMPLES}"
            )
        return Reproduce(kind=kind, text="\n".join([*header, *body]), notes=notes)

    trials, uneven_trials = _trials(experiment, bundle)
    tooling = experiment.get("tooling")
    mode = tooling.get("mode") if isinstance(tooling, dict) else None
    args = [
        RUN,
        f"--agents {shlex.quote(','.join(_agent_spec(a, m) for a, m in agents))}",
        f"--task {shlex.quote(task)}",
        f"--stacks {shlex.quote(','.join(stacks))}",
    ]
    if trials is not None:
        args.append(f"--trials {trials}")
    args += [
        f"--seed {manifest.seed}",
        f"--mode {shlex.quote(mode if isinstance(mode, str) else 'standard')}",
        f"--auth {shlex.quote(manifest.auth_mode.value)}",
    ]
    repairs = experiment.get("max_repairs")
    if type(repairs) is int and repairs > 0:
        args.append(f"--repairs {repairs}")
    parallel = experiment.get("max_parallel")
    if type(parallel) is int and parallel != 1:
        args.append(f"--parallel {parallel}")
    if experiment.get("randomize_order") is False:
        args.append("--no-shuffle")

    notes.insert(
        0,
        "Bring your own credentials. --auth chooses how the harness signs in and never "
        "carries a key; without the original subscription, rerun with --auth api_key.",
    )
    if agents_from_trials or stacks_from_trials:
        notes.append(from_trials_note)
    if uneven_trials:
        notes.append(
            f"This run's manifest does not record trials per agent and stack, and its agents "
            f"ran different numbers of trials, so --trials {trials} uses the largest count. "
            "Agents that ran fewer will run more trials than they did here."
        )
    return Reproduce(kind="command", text="\n".join([*header, _lines(args)]), notes=notes)
