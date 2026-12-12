# Agent execution and authentication

Decided before Phase 2 and now implemented: the Docker side is described in
[trial-execution.md](trial-execution.md), the built-in adapters in
[agents.md](agents.md).

## Where the agent runs: inside the stack container

Each trial runs in one container built from:

```
<stack image, e.g. python:3.12.7-slim>   pinned language runtime + framework deps
  + agent layer (AgentImageLayer)         pinned agent CLI version, non-root user "agent"
  = ai-benchmark/<stack>-<agent>:<hash>   built once, cached between trials
```

- The agent CLI, the code it writes, and every build/test it runs use the
  stack's pinned runtimes. Host runtimes are never involved.
- There is no Docker socket in the container and the agent never launches
  containers. Adapters run commands only through the `CommandRunner` they are
  given (`ExecutionEnvironment.exec` under the hood).
- Services (Postgres, MySQL, ...) run as sidecars on a per-trial network.
- The container needs outbound HTTPS so the agent can reach its provider.
- After the agent finishes, the app container is restarted, the app is started
  with the task's start command, and the acceptance suite runs from a separate
  tester container over HTTP. The agent never sees the suite. Then everything
  is destroyed. Details in [trial-execution.md](trial-execution.md).

Interfaces: `AgentAdapter.image_layer()`, `ExecutionEnvironment.prepare_agent_image()`,
`ExecutionEnvironment.create(..., auth=...)`, `CommandRunner`, `ContainerCommandRunner`.

**Trade-off to be aware of:** the agent's credential is inside the same
container as the code it generates, so generated code could read it. This is
inherent to running the agent next to the code. Mitigations: credentials are
injected per trial and never baked into images or logs, the container is
destroyed after every trial, it runs as a non-root user with resource limits,
and you should use a dedicated account/token for benchmarking that you can
revoke.

## Auth modes

Set once per experiment with `auth_mode` (or `aicsbench run --auth`). Every
agent in a run uses the same mode, so results stay comparable; run the other
mode as a separate experiment.

| | `subscription` (default) | `api_key` |
| --- | --- | --- |
| Credential | OAuth token or login file from a subscription | Provider API key |
| Cost metric | Always **unavailable** ("subscription auth: no per-run cost is billed"). A cost figure the CLI prints anyway is kept as `provider_specific.agent_reported_cost_usd`. | Recorded when the agent reports it, else unavailable |
| Parallelism | Sequential (usage limits are shared across runs) | Sequential for now |
| Limit hits | Recorded as `rate_limit_events` on the trial; a trial the limit stopped gets status `rate_limited`. Filter with `aicsbench results --rate-limited / --not-rate-limited`. | Same |

Config files only ever contain **names** of environment variables and
**paths** of credential files, never secret values (`AgentAuthConfig` rejects
anything that doesn't look like a variable name). Values are read from the
host when the trial container is created.

### Defaults per agent

Each adapter supplies these through `default_auth(mode)`. They were checked
against each CLI's official documentation and its pinned version (2026-11-13;
Amp on 2026-11-21, `agy` on 2026-11-22; Copilot, Kilo and Cursor on 2026-12-05;
Pi, Qwen Code, Goose, Junie, Trae Agent and CodeBuddy on 2026-12-06).
You can override any of them per agent in the experiment file.

| Agent | Subscription | API key |
| --- | --- | --- |
| Claude Code | env `CLAUDE_CODE_OAUTH_TOKEN` (create with `claude setup-token`; valid one year) | env `ANTHROPIC_API_KEY` |
| Codex CLI | file `~/.codex/auth.json` (created by `codex login`, ChatGPT plan) | env `CODEX_API_KEY` (read directly by `codex exec`) |
| OpenCode | file `~/.local/share/opencode/auth.json` (created by `opencode auth login`) | env named by the adapter option `api_key_env`, default `ANTHROPIC_API_KEY` |
| Kilo CLI | file `~/.local/share/kilo/auth.json` (created by `kilo auth login`) | env `KILO_API_KEY` (Kilo Gateway); an endpoint run uses the endpoint's `api_key_env` instead |
| GitHub Copilot CLI | env `COPILOT_GITHUB_TOKEN` (fine-grained PAT with "Copilot Requests"; `GH_TOKEN`/`GITHUB_TOKEN` also work if set through an explicit `auth` override) | **requires an `endpoint`** (BYOK) with an explicit model: the endpoint's `api_key_env` supplies the key. There is no standalone `COPILOT_PROVIDER_API_KEY` mode. |
| Cursor CLI | **not supported** (the interactive `agent login` credential store is not documented for unattended containers) | env `CURSOR_API_KEY` (Cursor user API key) |
| Google Antigravity (`agy`) | **not supported** (official headless auth needs an interactive sign-in plus a Linux keyring; the container file-token path is not read back) | env `GEMINI_API_KEY`; the image sets `modelProvider: gemini` in `~/.gemini/antigravity-cli/settings.json` |
| Amp | **not supported** | env `AMP_API_KEY` (an access token from Amp Settings, or a service account's key) |
| Junie | **not supported** (a fresh container cannot complete the interactive JetBrains login) | **requires an `endpoint`**: the generated profile's `apiKey: "${<api_key_env>}"` holds the gateway key by name. No Junie token is needed for a custom profile. |
| Trae Agent | **not supported** (no login flow) | **requires an `endpoint`**: the key is renamed into the provider's own variable (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY` or `OPENROUTER_API_KEY`) |
| CodeBuddy CLI | **not supported** (interactive Tencent sign-in) | **requires an `endpoint`** *and* a platform session: the endpoint's `api_key_env` supplies the gateway key, and `CODEBUDDY_AUTH_TOKEN` must hold a real Tencent session because the model layer rejects the anonymous session `CODEBUDDY_API_KEY` alone creates |
| Mistral Vibe | **not supported** (a Mistral sign-in is interactive) | env `MISTRAL_API_KEY`; an endpoint run uses the endpoint's `api_key_env` |
| mini-SWE-agent | **not supported** | env `OPENAI_API_KEY` (or `ANTHROPIC_API_KEY` for the Messages wire); an endpoint run renames the gateway key into it |
| Cline CLI | **not supported** | env `CLINE_API_KEY` for Cline's own account provider (the CLI default); an OpenAI/Anthropic-keyed run needs an `endpoint` with an explicit `wire_api`, where the key is read from that provider's variable and never written to the generated profile |

Amp has no subscription/login-file mode: `amp login` stores a short-lived
session token that the CLI cannot refresh from an environment variable, so an
Amp experiment must use `auth_mode: api_key`.

Copilot's direct subscription mode uses a GitHub token, not an interactive
login file. Its endpoint mode is BYOK: `auth_mode: api_key` plus an `endpoint`
makes the adapter set `COPILOT_OFFLINE=true` and the `COPILOT_PROVIDER_*`
variables; the key is read from the host variable named by `api_key_env`
through Copilot's key-command hook. Offline mode disables Copilot's web tools
and GitHub MCP server. See
[agents.md](agents.md#github-copilot-cli).

Kilo's endpoint mode registers a `bench` provider in `KILO_CONFIG_CONTENT`
with the key referenced as `{env:<api_key_env>}`; the image also sets
`KILO_DISABLE_PROJECT_CONFIG=1`, and `--pure` disables external plugins.
Subscription runs use the `kilo auth login` file.

Vibe, mini and Cline are API-key only, and each takes the protocol explicitly
(`api_style` for Vibe, `wire_api` for mini and Cline: `chat`, `responses` or
`messages`). Vibe writes a generated `config.toml`; mini a generated config
plus the shipped `mini.yaml`; Cline a generated `providers.json` under its
per-trial data dir. All three keep the key's variable name only and are removed
after the run. Vibe's and mini's Messages wire needs the API root as the base
URL (both append `/v1/messages`); Cline appends `/messages` to the base URL.
See [agents.md](agents.md#mistral-vibe),
[agents.md](agents.md#mini-swe-agent) and [agents.md](agents.md#cline-cli).

Cursor is API-key only: use `CURSOR_API_KEY` and `auth_mode: api_key`. The
adapter rejects `subscription` and custom endpoints because Cursor CLI speaks
its native agent protocol, not an OpenAI-compatible gateway; it makes no
one-key parity claim with the gateway harnesses.

Only the variables for the chosen mode are passed into the container. That
matters for Claude Code, where `ANTHROPIC_API_KEY` would otherwise take
precedence over a subscription token.

Antigravity's `subscription` mode is rejected at preflight rather than falling
back to API-key billing; see
[agents.md](agents.md#google-antigravity-agy) for the container limitation.
With `api_key`, preflight also fails when `GEMINI_API_KEY` is missing.

Junie's, Trae's and CodeBuddy's endpoint mappings are described in
[agents.md](agents.md#junie), [agents.md](agents.md#trae-agent) and
[agents.md](agents.md#codebuddy-cli). Junie writes a custom model profile,
Trae writes a YAML provider config, and CodeBuddy writes a `models.json` entry;
each names the endpoint's `api_key_env` and never its value, and CodeBuddy
never repoints `CODEBUDDY_BASE_URL`, which is the product gateway rather than a
custom model provider.

xKCode has no subscription path (its xKiro sign-in is an interactive browser
flow), so an endpoint plus an explicit model is required. The adapter pipes the
endpoint's key into `xkcode auth login --api-key-stdin`, writes a generated
provider config that selects the model, and removes the whole per-trial data
directory afterwards; the gateway must serve `GET /models`, which the login
checks. See [agents.md](agents.md#xkcode).

Codex, OpenCode and Kilo refresh their login tokens. With the default `copy`
mode a refreshed token is thrown away with the container. If logins start
expiring between trials, switch that file to `bind_rw`.

Credential files default to `mode: copy` (a fresh copy per trial). If a CLI
must write refreshed tokens back, use `bind_rw` for that file.

`aicsbench agents --check --auth subscription` reports which credentials are
present on this host, and `aicsbench run` pre-flight refuses to start when one
is missing.
