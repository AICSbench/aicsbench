# AI Coding Benchmark Platform

An open-source platform that measures and compares how productive AI coding
agents (Codex CLI, Claude Code, OpenCode, GitHub Copilot CLI, Kilo CLI, Cursor
CLI, Grok Build, Pi, Qwen Code, Goose, Junie, Trae Agent, CodeBuddy CLI, and
more) are across programming languages and frameworks.

> **Status: Phase 5 in progress (public results and submissions).** Trials run in Docker with the
> built-in CLI adapters ([docs/agents.md](docs/agents.md)). Repair attempts,
> bounded parallel runs,
> comparison reports, a local dashboard, submission validation and submission
> pull requests (`aicsbench submit`), and installed language/framework version
> recording are available, and `aicsbench site export` writes the public site's
> data ([docs/phase-5/site-export.md](docs/phase-5/site-export.md)). The rest of
> the public results site is still planned in [Phase 5](docs/phase-5/README.md). See
> [ARCHITECTURE.md](ARCHITECTURE.md) for the full vision.

## Install (development)

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e '.[dev]'
aicsbench --help
```

Requires Python 3.10+ and Docker (the `docker` CLI talking to a local daemon) to run trials.
To run on a server, follow [docs/vps-setup.md](docs/vps-setup.md).

Agents run inside each stack's container and authenticate with either a
subscription (default) or an API key. See
[docs/agent-execution.md](docs/agent-execution.md).

## Install from PyPI

```bash
pip install aicsbench
```

If you installed the old `ai-benchmark` distribution from git, uninstall it
first (`pip uninstall ai-benchmark`) to avoid conflicts with the `aicsbench`
command and the legacy adapter import. For Python code, use `import aicsbench`.

## CLI

```bash
aicsbench tasks                      # list benchmark tasks
aicsbench stacks                     # list language/framework stacks
aicsbench agents [--check --auth subscription]  # list adapters, check credentials
aicsbench validate [FILES...]        # validate task/stack/experiment files
aicsbench validate-submission PATH... # validate submission bundles
aicsbench submit --run RUN_ID [--dry-run | --out DIR] [--with-logs]  # submit a run
aicsbench run --agents codex,claude:<model> --task task-management-api \
              --stacks fastapi,laravel --trials 5 --auth subscription --dry-run
aicsbench run --agents codex:<model> --task task-management-api \
              --stacks express-latest@5.2.1,express-latest@5.3.0 --dry-run
aicsbench run --agents codex:<model> --task tenant-vault-implicit \
              --stacks fastapi,php-native --security-scan --dry-run
aicsbench run --config examples/experiment.yaml --dry-run
aicsbench resume RUN_ID             # after a provider usage limit resets
aicsbench results [--harness-version 0.167.2 --stack Y --mode standard --not-rate-limited ...]
aicsbench compare --run RUN_ID --by stack [--agent codex --model gpt-6-luna]
aicsbench compare --run RUN_ID --by stack,model
aicsbench compare --run RUN_ID --by harness_version
aicsbench compare --by model --tasks url-shortener-api,task-management-api@2 --agent claude
aicsbench site export --data ../data --out export --base-url https://aicsbench.github.io/web/
aicsbench export --run RUN_ID --format csv > trials.csv
aicsbench export --run RUN_ID --format jsonl > trials.jsonl
aicsbench report --run RUN_ID --by stack > report.md
aicsbench dashboard --port 8765
```

In results, the agent CLI is called the **harness** (`claude`, `codex`,
`commandcode`, `agy`, `opencode`, `amp`, `copilot`, `kilo`, `cursor`, `grok`,
`pi`, `qwen`, `goose`, `vibe`, `mini`, `cline`, `dsh`, `kimi`, `continue`,
`aider`, `junie`, `trae`, `codebuddy`, `xkcode`, `mimo`, `jcode`, `zcode`);
`--by harness_version` compares the versions it reported, and `--by` takes up
to three comma-separated dimensions.
`--tasks` (alias `--matrix`) compares the same groups across several tasks: one
column per task (newest version, or `<id>@<version>`), each exactly the
single-task comparison, plus an overall success rate, coverage and mean rank
per row.

`report` and `export` estimate API-equivalent cost offline using fixed prompt,
completion and cache-read rates. GPT-6 Luna uses OpenAI Standard short-context
rates (up to 272K input tokens per request) unless explicitly routed through
OpenRouter. Other models use the newest bundled OpenRouter snapshot. An explicit
endpoint must match the rate card's host; otherwise the estimate is unavailable.
These estimates are a comparison baseline, not a bill. Route, time-of-day and
context-length overrides, cache-write and separate internal-reasoning rates,
and non-token fees are not applied. The estimate is separate from reported cost
and is unavailable when the exact model ID (or an unambiguous bare ID), a base
rate, or the token counts are unknown, or when the harness's token accounting
is unsupported. Exact IDs and variants are priced separately (for example
`:batch` and `-1017`); aliases are not guessed. Grouped reports also show
estimated API cost per pass: the
estimated cost of all priced trials, including failures, divided by every pass.
It is n/a when there is no pass or no priced trial, and marked partial when some
trials are unpriced. Refresh the snapshot from the public Models API with
`python scripts/refresh_openrouter_models.py`.

The **Refresh OpenRouter pricing** GitHub Actions workflow also checks the
default branch every Monday at 02:00 UTC (09:00 WIB). Maintainers can run it
manually from the Actions tab. A date-only change opens no PR; a changed
catalog opens or updates one PR from `automation/openrouter-pricing` for review.
If a successful fetch matches the default branch, the workflow closes any
obsolete refresh PR. A failed fetch leaves it untouched.
The public OpenRouter API needs no key. To manage the refresh PR, configure the
repository Actions secret `PRICING_REFRESH_TOKEN` with a fine-grained GitHub
token scoped to this repo with **Contents: Read and write** and **Pull
requests: Read and write**. Using this token instead of `GITHUB_TOKEN` lets
the refresh PR trigger normal CI. No prices reach the default branch unless
the refresh PR is merged.

Use `--repairs N` to let a failed acceptance suite trigger up to N more agent
attempts in the same workspace (default 0, maximum 5). Use `--parallel N` to
run up to N isolated trials together (default 1, maximum 8). Each repair gets
its own agent timeout and logs. Reports refuse to mix trials with different
repair budgets or parallelism because their timings are not comparable.
Subscription runs share usage limits, so parallelism can increase limit hits.

The dashboard reads the JSON result store and uses the same comparison query
as `aicsbench compare`. It binds only to `127.0.0.1`. On a server, forward its
port from your Mac with `ssh -L 8765:127.0.0.1:8765 ubuntu@SERVER`, then open
`http://127.0.0.1:8765` locally.

The `fastapi-latest`, `express-latest`, and `laravel13-boost` stacks pin the
newer runtime and framework versions used for the updated benchmark. The
`laravel13-boost` stack provides a Laravel 13 starter project and installs
Laravel Boost before the agent starts. Boost guidelines, skills, and MCP tools
are available to supported agents. Setup time is outside the agent timer, and
this stack starts from a scaffold; compare it separately from the empty-folder
`laravel` (Laravel 11) baseline. For example:

```bash
aicsbench run --agents codex:gpt-6-luna --task task-management-api \
              --stacks fastapi-latest,laravel13-boost,express-latest \
              --trials 20 --auth subscription \
              --title "GPT-6 Luna: Task Management API Benchmark"
```

`--title` is optional (one line, up to 100 characters). You can also put
`title` in the experiment YAML; the CLI flag takes precedence. The title
is saved when the run starts, survives `resume`, and is public if you submit
the run. Leave it unset to let the results site generate a title.

Stacks marked `@version` in `aicsbench stacks` (`express-latest`,
`fastapi-latest` and `laravel13-boost`) take the framework version per run:
`--stacks express-latest@5.2.1`, or the same `id@version` entry in an
experiment config's `stacks`. The version must be exact (`x.y.z` with an
optional pre-release tag such as `5.3.0-beta.1`); ranges such as `^5.2`,
`5.2.x` or `5.2` are refused, and so is `@version` on any other stack. The
agent's prompt (`$framework_version`) and `environment.framework_version`
use the selected version. A trial of a version other than the stack's default
is recorded as stack `<id>@<version>`, so `compare --by stack` shows each
version as its own row; `--by framework` and `--by language` refuse to pool
different versions of one framework or language. One run may hold several
versions of one stack (`express-latest@5.2.1,express-latest@5.3.0`).
`laravel13-boost` defaults to Laravel 13.43.0 with Boost 2.10.4 from the
13.11.0 starter, which needs `laravel/framework` 13.17.0 or later.

The `laravel-rust` stack runs Laravel for Rust 0.1.2 (beta) on Rust 1.100.1
with PostgreSQL 18.7. It starts from the official `laravel/rust` v0.1.2
starter app that `laravel new --rust` downloads, without the npm install
the API tasks do not need. Its image pins `laravel-rust` with a committed
`Cargo.lock` and prebuilds the dependencies, so setup only compiles the
starter app. Like `laravel13-boost`, it starts from a scaffold, so compare it
separately from the empty-folder `axum` stack.

The API catalog also includes `gin`, `echo`, `fiber`, `actix-web`, `rocket`, `salvo`,
`flask`, `django-rest-framework`, `quarkus`, `fastify`, and `hono`. These stacks
pin their web framework and use PostgreSQL 18.7. They are available on
`url-shortener-api`, `task-management-api`, `order-fulfillment-api-v2`, and
`tenant-vault-implicit`.

The `laravel-go` stack is available on those same tasks. It uses the official
Laravel for Go 0.3.0 beta starter on Go 1.27.5 with PostgreSQL 18.7. It keeps
the starter's agent guidance and skips the Inertia frontend build. Compare it
separately from stacks that start without an application scaffold.

The `*-native` stacks (`php-native`, `go-native`, `python-native`,
`javascript-native`, `typescript-native`, `rust-native`, `ruby-native`,
`java-native`, and `csharp-native`) benchmark each language without a web
framework, HTTP router package, or ORM. They use each runtime's standard
library for HTTP serving and routing, backed by PostgreSQL 18.7 (allowing a
minimal PostgreSQL driver where the standard library does not include one),
and are enabled on `url-shortener-api`, `task-management-api`,
`order-fulfillment-api-v2`, and `tenant-vault-implicit`.

### Security scoring

The `tenant-vault-implicit` task benchmarks security across all 40 shipped
stacks (including all 9 `*-native` stacks) using 14 functional tests and 49
runtime OWASP API Top 10 DAST exploit tests covering 20 CWEs, without prompting
the agent for security rules explicitly. Pass `--security-scan` to `aicsbench
run` to also run an offline post-trial Opengrep SAST scan (controlled by
`--sast-profile high-precision|full`, default `high-precision`); runtime DAST
scoring from acceptance JUnit XML always runs when `test_sec_*` cases are
present.

Security Scoring v5 blends 70% runtime DAST (balanced per-CWE weight) with 30%
static SAST (or 100% of whichever pillar is present) into a raw score, then
applies a graduated severity penalty (`-6` per critical, `-2` per high, capped
at `-30`) while reporting critical and high counts (`C`/`H`) transparently.
App-started gating assigns `0/100 [F]` when 0 functional tests pass so broken
or unstarted apps never earn clean SAST credit. Agent-written test files are
excluded from SAST scanning, and static CWE-89 alerts are demoted to low
advisory when runtime DAST CWE-89 passes 100%.

The [20-trial Luna results](docs/luna-latest-20-trials.md) record the run IDs,
test outcomes, timing, token use, cost estimate, and differences in each
stack's starting state. Laravel setup retries transient Composer failures
before the agent starts.

Platform settings come from `BENCHMARK_*` environment variables (nested with
`__`, e.g. `BENCHMARK_DOCKER__DEFAULT_MEMORY_LIMIT=8g`) or global CLI options
such as `--results-dir`.

### Resuming after a usage limit

When a trial ends as `rate_limited`, the runner stops starting new trials as
soon as it sees that result. In-flight trials finish and save their results;
trials that never started remain pending, not failed. The CLI prints an
incomplete summary, the run ID, and the resume command, then exits with code
75. A nonterminal rate-limit event does not pause a run.

After the quota resets, run `aicsbench resume RUN_ID` from the same checkout
with the same results and workspace settings. Resume takes no experiment
overrides: it uses the saved matrix, order and trial IDs, rejects changes to
the task, initial-state template, acceptance suite or stack definitions, and
refuses another writer for the same run. No quota polling or automatic retries
are performed. If another trial hits a terminal limit, the run pauses again.

Completed trials and their logs stay untouched. A rate-limited trial retries
from a fresh workspace. Only its latest attempt counts toward the run's
status, time, token, cost and quality summaries; measurements are not added
across quota retries. Each superseded result stays under `attempts/` in the
run's results directory and points to its original logs. Repair attempts
within one trial execution are measured as before.

### Adding agents to a finished run

Before submitting, copy the original experiment YAML and replace `agents` with
only the new selections. Keep the task, stack versions, auth mode and other
benchmark settings unchanged. Then run:

```bash
aicsbench extend RUN_ID --config new-agents.yaml
```

The original trial count per combination and seed carry over. The new trials
run after the original ones and keep the same run ID. Existing results,
including failures, keep their IDs and order. The manifest records where the
extension started and when it ran. Use the same environment and benchmark
inputs, and run `aicsbench resume RUN_ID` if the extension is interrupted or
hits a usage limit. Submit the finished run once, using the original run ID.

## Submitting results

Finished runs can be published on the public results site by pull request to
[`aicsbench/data`](https://github.com/aicsbench/data). One command packs the
run into a bundle, validates it with the same checks the data repository's CI
runs, and opens the pull request:

```bash
aicsbench submit --run RUN_ID --dry-run            # show the bundle and its validation
aicsbench submit --run RUN_ID --notes "M3 Max, 64 GB"   # fork, push and open the PR
aicsbench submit --run RUN_ID --out DIR            # write DIR/submissions/... to open the PR by hand
```

Opening the PR needs the [GitHub CLI](https://cli.github.com/) installed and
logged in (`gh auth login`). The submitter name defaults to `git config
user.name` (`--name`) and the GitHub handle to the account `gh` is logged in as
(`--github`). Every trial must be finished, and each needs its harness version.

The bundle is a sanitized copy; `results/` is never changed. Host details are
cut to platform, Python and machine, the run's results and workspace folders and
your home folder are replaced with `<results>`, `<workspace>` and `~`, a custom
endpoint host other than `openrouter.ai`, `api.anthropic.com` or
`api.openai.com` is published as `custom`, and every
file is scanned for secrets: a match refuses the whole bundle and nothing is
written or sent. Logs are included only with `--with-logs` (each trial's
`.workspaces/<run>/<trial>/logs/` as `logs/<trial>.tar.gz`); the scan is a
safety net, so read your logs before submitting them. PR mode refuses a run
that is already in `aicsbench/data`; with `--out` or `--dry-run`, pass
`--against DIR` (a checkout of the data repository) for that check. Submitted
result data is published under CC BY 4.0. The bundle format is in
[docs/phase-5/schemas.md](docs/phase-5/schemas.md#submission-bundle).

## Layout

```
src/aicsbench/
  cli/            Typer entry point (`aicsbench`)
  config/         Pydantic schemas: tasks, stacks, experiments, platform settings; YAML/JSON loader
  models/         Enums, metric schemas (with explicit availability), result records
  agents/         AgentAdapter interface, registry, built-in claude/codex/commandcode/agy/opencode/amp/copilot/kilo/cursor/grok/pi/qwen/goose/vibe/mini/cline/junie/trae/codebuddy/xkcode adapters
  environment/    ExecutionEnvironment interface, Docker implementation, per-trial workspaces
  orchestrator/   Planning (randomized, seeded), trial execution, git metrics, JUnit parsing
  security/       Offline Opengrep SAST scanner, runtime DAST JUnit parser, Scoring v5 engine
  dashboard.py     Loopback-only comparison dashboard
  storage/        ResultStore interface + atomic JSON file store
benchmarks/
  tasks/<id>/task.yaml   Benchmark task definitions
  stacks/<id>.yaml       Stack (language + framework + services) definitions
examples/experiment.yaml Example experiment matrix
examples/agy-api-key.yaml Example API-key experiment (Google Antigravity)
examples/gateway-copilot-kilo.yaml Example gateway experiment (Copilot BYOK + Kilo)
examples/cursor-api-key.yaml Example API-key experiment (Cursor CLI)
examples/gateway-pi-qwen-goose.yaml Example gateway experiment (Pi + Qwen Code + Goose)
examples/gateway-junie-trae-codebuddy.yaml Example gateway experiment (Junie + Trae + CodeBuddy)
examples/gateway-grok.yaml Example gateway experiment (Grok Build BYOK)
examples/gateway-vibe-mini-cline.yaml Example gateway experiment (Vibe + mini-SWE-agent + Cline)
examples/gateway-xkcode.yaml Example gateway experiment (xKCode)
examples/gateway-mimo-jcode-zcode.yaml Example OpenCode Go experiment (MiMo Code + jcode + Z.ai ZCode)
tests/                   Unit tests (pytest); tests/integration needs Docker
```

## Extending

- **New agent:** subclass `aicsbench.agents.AgentAdapter` and register it with
  `@register_agent` or an `ai_benchmark.agents` entry point in your package. The
  entry-point group and the legacy `from ai_benchmark.agents import AgentAdapter`
  import still work for existing plugins. No core changes.
- **New stack:** add `benchmarks/stacks/<id>.yaml` with a pinned image or Dockerfile, and
  `environment_notes` telling the agent where its database is.
- **New task:** add `benchmarks/tasks/<id>/task.yaml` and an HTTP acceptance suite in
  `acceptance/` (see [docs/trial-execution.md](docs/trial-execution.md#writing-an-acceptance-suite)).

## Development

```bash
pytest
ruff check src tests benchmarks
ruff format --check src tests benchmarks
mypy src
BENCHMARK_DOCKER_TESTS=1 pytest tests/integration   # one real trial in Docker
```

How a trial runs, step by step: [docs/trial-execution.md](docs/trial-execution.md).

Phase 5 (public results site and submissions) is planned task by task in
[docs/phase-5/](docs/phase-5/README.md).
