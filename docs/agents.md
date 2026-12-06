# Built-in agent adapters

Each adapter installs a **pinned** CLI version into the agent image layer (on
the platform's pinned Node.js where the CLI needs it) and runs it once per
trial, non-interactively, in the workspace. Flags and output formats below were
checked against the official docs and against the pinned CLI itself (`--help`
and its output) on 2026-11-13 (Amp on 2026-11-21, `agy` on 2026-11-22; GitHub
Copilot CLI, Kilo CLI, Cursor CLI, Pi, Qwen Code and Goose on 2026-12-05; Junie,
Trae Agent and CodeBuddy on 2026-12-06). Bumping a version means re-checking
this page.

In reports and comparisons the adapter name (`claude`, `codex`, `commandcode`,
`agy`, `opencode`, `amp`, `copilot`, `kilo`, `cursor`, `pi`, `qwen`, `goose`,
`junie`, `trae`, `codebuddy`) is the **harness**, and its pinned CLI version is
the **harness version**.

| | Claude Code | Codex CLI | OpenCode | Amp |
| --- | --- | --- | --- | --- |
| Adapter name | `claude` | `codex` | `opencode` | `amp` |
| Pinned version | `@anthropic-ai/claude-code@2.1.323` | `@openai/codex@0.167.2` | `opencode-ai@1.19.5` | `@ampcode/cli@0.0.1795276835-g0feb0c` |
| Command | `claude --print --output-format json --permission-mode bypassPermissions --strict-mcp-config` | `codex exec --json --skip-git-repo-check --dangerously-bypass-approvals-and-sandbox --cd <workdir>` | `opencode run --format json --auto` | `amp --stream-json --executor local --execute <prompt>` |
| Model | `--model <alias or id>` | `--model <id>` | `--model <provider>/<model>` (required form) | `--model <provider>/<model>`, or `--mode low\|medium\|high\|ultra` |
| Reasoning effort | `--effort low\|medium\|high\|xhigh\|max` | `--config model_reasoning_effort="<level>"` | `--variant <variant>` (provider-specific) | `--effort <level>` |
| Output | one JSON result object | JSONL events | JSONL events | JSONL events |
| Updates off | `DISABLE_AUTOUPDATER`, `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC` | pinned install | `OPENCODE_DISABLE_AUTOUPDATE` | `AMP_SKIP_UPDATE_CHECK` |

| | GitHub Copilot CLI | Kilo CLI | Cursor CLI |
| --- | --- | --- | --- |
| Adapter name | `copilot` | `kilo` | `cursor` |
| Pinned version | `@github/copilot@1.0.121` | `@kilocode/cli@7.8.40` | Cursor CLI `2026.12.04-3564be9` (pinned download URL) |
| Command | `copilot -p <prompt> --output-format json --allow-all --no-ask-user --no-auto-update --disable-builtin-mcps --usage-output-file <file>` | `kilo run --format json --auto --pure` | `agent --print --output-format stream-json --force --trust --sandbox disabled --workspace <workdir>` |
| Model | `--model <id>` | `--model <provider>/<model>` (required form) | `--model <id>` |
| Reasoning effort | `--reasoning-effort <level>` | `--variant <variant>` (provider-specific) | parameterized `--model` only (for example `model[effort=high]`) |
| Output | JSONL events plus a JSON usage file | JSONL events | JSONL events |
| Updates off | `COPILOT_AUTO_UPDATE=false`, `--no-auto-update` | `KILO_DISABLE_AUTOUPDATE` | pinned install; no update call |

| | Pi | Qwen Code | Goose |
| --- | --- | --- | --- |
| Adapter name | `pi` | `qwen` | `goose` |
| Pinned version | `@earendil-works/pi-coding-agent@1.8.0` | `@qwen-code/qwen-code@0.29.4` | Goose CLI `1.61.1` (pinned release tarball) |
| Command | `pi --mode json --print --no-session --no-extensions --no-mcp --no-skills --no-prompt-templates --no-context-files --no-approve --offline` | `qwen --bare --output-format stream-json --yolo --max-wall-time 120s` | `goose run --output-format json --no-session --quiet --no-profile --with-builtin developer` |
| Model | `--model <provider>/<model>` (direct) or the endpoint's bare ID with `--provider bench` | `--model <id>` | `--model <id>` (always required) |
| Reasoning effort | `--thinking off\|minimal\|low\|medium\|high\|xhigh\|max` | none (per-model provider config) | none |
| Output | JSONL events | JSONL events | one JSON object (or JSONL with `stream-json`) |
| Updates off | pinned npm install; `--offline`, `PI_OFFLINE=1` | pinned npm install | pinned tarball; no update call |

| | Junie | Trae Agent | CodeBuddy CLI |
| --- | --- | --- | --- |
| Adapter name | `junie` | `trae` | `codebuddy` |
| Pinned version | Junie CLI `4231.3` (pinned release archive) | `trae-agent@0.1.0` (pinned git commit) | `@tencent-ai/codebuddy-code@2.189.0` |
| Command | `junie --model custom:aicsbench --output-format json --skip-update-check --model-location <dir> --task <prompt>` | `trae-cli run <prompt> --config-file <file> --trajectory-file <file> --working-dir <dir> --console-type simple` | `codebuddy -p <prompt> --output-format stream-json -y --permission-mode bypassPermissions` |
| Model | `--model custom:<profile>` (a generated profile) | the generated YAML's `models.<name>.model` | `--model <id>` (the generated `models.json` entry) |
| Reasoning effort | `--effort <level>` (must be declared by the profile) | none | `--effort <level>` |
| Output | one JSON object | a trajectory JSON file | JSONL events with a terminal `result` |
| Updates off | `--skip-update-check`, `JUNIE_SKIP_UPDATE_CHECK` | pinned git install | `DISABLE_AUTOUPDATER` |

Permission prompts are turned off in every CLI: the trial container is the
execution boundary and the agent runs as a non-root user. It shares a per-trial
network with its services and can make outbound HTTPS requests.

## What each agent reports

| Metric | Claude Code | Codex CLI | OpenCode | Amp |
| --- | --- | --- | --- | --- |
| Input / cached / output tokens | yes | yes | yes, summed over model steps | yes, summed over assistant messages |
| Reasoning tokens | yes (`thinking_tokens`) | yes (`reasoning_output_tokens`) | yes | **unavailable** |
| Cost | yes (`total_cost_usd`) | **unavailable** | yes, summed over steps | **unavailable** |
| Turns | agentic turns (`num_turns`) | **unavailable** | model steps | agent turns (`num_turns`) |
| Model actually used | yes, from `modelUsage` (main model; helpers listed in the note) | **unavailable** | **unavailable** | **unavailable**: a mode routes across models, and the init message only echoes the requested mode or model |
| Usage / rate limits | result text such as "Usage limit reached" | `error` / `turn.failed` such as "You've hit your usage limit" | `error` events, HTTP 429 | result errors such as "Out of credits" or "Rate limit exceeded" |

| Metric | GitHub Copilot CLI | Kilo CLI | Cursor CLI |
| --- | --- | --- | --- |
| Input / cached / output tokens | yes, from the usage file | yes, summed over model steps | yes, from `usage` events in the pinned stream |
| Reasoning tokens | yes (`reasoningTokens`) | yes | yes (`reasoningTokens`) |
| Cost | **unavailable**: the CLI reports AI credits (nano-AIU), not USD | yes, summed over steps | **unavailable** |
| Turns | model calls (`requests.count`) | model steps | model calls |
| Model actually used | yes when the usage file names one model; subagents are listed in the note | **unavailable** | selected model from the `system`/`init` event |
| Usage / rate limits | `session.error` / `result` / stderr | `error` events, HTTP 429 | stderr and `result` errors |

| Metric | Pi | Qwen Code | Goose |
| --- | --- | --- | --- |
| Input / cached / output tokens | yes, summed over assistant messages | yes, from the terminal `result` | yes, from the terminal `metadata` block |
| Reasoning tokens | yes (`reasoning`, already inside output) | no | no |
| Cost | only when the provider returns one (`totalFromProvider`) | **unavailable** | **unavailable** |
| Turns | assistant turns | `num_turns` | **unavailable**: the JSON output has token totals only |
| Model actually used | yes, from each assistant message | yes, from the `init` message | yes, from each assistant message's `inference.requestedModel` |
| Usage / rate limits | assistant `stopReason: error`, its `errorMessage`, stderr | CLI retry records plus the budget abort (HTTP 429) | assistant `error` blocks, `metadata.status`, stderr |

| Metric | Junie | Trae Agent | CodeBuddy CLI |
| --- | --- | --- | --- |
| Input / cached / output tokens | yes, per model role; the cache buckets are separate fields | yes, summed over model calls | yes, from the terminal `result` (session-cumulative) |
| Reasoning tokens | no | no | no |
| Cost | yes, `cost` per model role | **unavailable** | yes, `total_cost_usd` (credits are never written there) |
| Turns | model calls (`calls`) | model calls (counted from the trajectory) | `num_turns` |
| Model actually used | yes, when one model ran | yes, the trajectory's `model` | yes, when one model ran (`modelUsage`) |
| Usage / rate limits | the CLI's `errors` text | stdout retry line plus the trajectory's step error | the terminal `result`'s `errors` |

Notes:

- **Tokens are normalised** to "all input tokens, of which cached". Anthropic,
  Amp, OpenCode, Kilo and Cursor count cache reads and writes outside
  `input_tokens`, so the adapters add them back; Codex and Copilot already
  include cached tokens in their input count. Counts are still only comparable
  within one `accounting_scheme`.
- **Cost under a subscription** is always recorded as unavailable by the
  orchestrator; a figure the CLI prints anyway is kept separately.
- Anything an agent does not report is **unavailable**, never zero.
- Raw stdout and stderr are kept per trial in `logs/agent.stdout.log` and
  `logs/agent.stderr.log`; the stored command line replaces the prompt with
  `<prompt>`.

## Command Code

Select `commandcode` (or `commandcode:<model>` to pin the requested model).
The trial image installs `command-code@1.91.1` and runs the CLI headlessly
with JSONL output. Subscription runs use `~/.commandcode/auth.json` after
`commandcode login`; API-key runs use `COMMAND_CODE_API_KEY`. Custom endpoints
are not supported by this adapter.

The adapter reports input, cached input, and output tokens from the final
result. Cost, reasoning tokens, turn count, and the actual model are left
unavailable. Errors before inference do not turn missing metrics into zeros.

## Amp

Select `amp` with a model (`amp:<provider>/<model>`) or a built-in mode
(`amp:low`, `amp:medium`, `amp:high`, `amp:ultra`). The trial image installs
`@ampcode/cli@0.0.1795276835-g0feb0c` and runs it in local execute mode with
`--stream-json`. Models use Amp's required `provider/model` form; a bare name
goes to `--model` and is rejected by the CLI. A mode controls the model, system
prompt and tool selection, and can route a run across several models, so it is
recorded as the requested value and the actual model stays unavailable. The
init message's `agent_mode` (which only echoes the request) is kept in the raw
result for inspection.

Auth is API-key only: set `AMP_API_KEY` to an access token from Amp Settings
(`sgamp_...`, or a service account's key) and run with `--auth api_key`. The
CLI's `amp login` token is a short-lived session token that cannot be refreshed
from an environment variable, so there is no subscription or login-file mode.
Custom endpoints are not supported. `AMP_SKIP_UPDATE_CHECK=1` keeps the pinned
CLI from updating itself.

The adapter reports input, cached input, output and total tokens, and
`num_turns`; cost and reasoning tokens are unavailable. Input tokens are
normalised to "all input tokens, of which cached", like the Anthropic adapter.
Rate limits and exhausted credits in the result are flagged. The pinned CLI
exits 0 for a result error (for example an unknown model), so the error text is
recorded on the trial and the trial then fails on its acceptance tests.

## Google Antigravity (`agy`)

Select `agy` (or `agy:<model>` to pin the requested model). The trial image
installs the official Linux CLI **1.5.14** from the published tarball, verifies
its SHA-512 against the release manifest before extracting it, and runs it
headlessly with `--print` and `--output-format stream-json`. The pinned build
supports Linux x86_64 and ARM64 (glibc); any other architecture fails the image
build. The binary is root-owned in `/usr/local/bin`, outside the agent user's
home, so a background self-update cannot replace the pinned build.

API-key auth only. Put `GEMINI_API_KEY` in the host environment (the config
names the variable, never the value) and run with `auth_mode: api_key`. The
image writes `modelProvider: gemini` to
`/home/agent/.gemini/antigravity-cli/settings.json`; the key is injected per
trial and never baked into the image or exported.

**Subscription/account auth is blocked in the isolated trial container.** The
official headless flow uses credentials cached by an interactive `agy`
sign-in; on Linux the CLI reads them from the OS keyring (Secret Service over
D-Bus), and the docs say to authenticate once interactively before a headless
run. A trial container is fresh, non-interactive and does not mount the host
keyring or home directory. Pinned 1.5.14 detects the container and switches to
its file-based token store, but that store is not read back by a fresh process
in a container (upstream issue #479, open), and a container-local keyring
transplant is not accepted (upstream issue #223 comments; the subscription
headless request #1194 is still open). Copying `antigravity-oauth-token` or the
identity state therefore does not authenticate a fresh trial. The adapter
rejects `subscription` at preflight and never falls back to API-key billing;
use `auth_mode: api_key` with `GEMINI_API_KEY`. If Google publishes a supported
headless OAuth/token flow, add it then.

Choose a model with `agy models`; the slugs include the effort level, for
example `gemini-3.8-flash-medium`. `reasoning_effort` maps to `--effort`
(`low|medium|high|xhigh|max`); the CLI rejects a level the model does not
support, and an unknown `--model` exits non-zero with status `ERROR` instead of
falling back. See `examples/agy-api-key.yaml`.

The standard setup pins the built-in `default` agent, disables slash-command
and skill expansion, denies MCP tools (`mcp(*)`), and installs no plugins or
custom agents. `--dangerously-skip-permissions` auto-approves tool calls
because the trial container is the isolation boundary: the CLI runs as a
non-root user with no Docker socket, a per-trial workspace and network, and
credentials injected per trial. The runner enforces the task timeout; the
CLI's `--print-timeout` is left unlimited.

| Metric | Antigravity |
| --- | --- |
| Input / cached / output tokens | yes, from the terminal `result.usage` |
| Reasoning tokens | yes (`thinking_tokens`, reported separately) |
| Cost | **unavailable** |
| Turns | `num_turns` (user turns, not agentic turns) |
| Model actually used | **unavailable** (the `init` event echoes the requested model) |
| Usage / rate limits | terminal `status` + `error`; structured `AGY_ERROR` (HTTP 429 / `RESOURCE_EXHAUSTED`) |

Token accounting: `total_tokens` is the CLI's reported total; in the pinned
samples it is `input_tokens + output_tokens`. Cache reads are included in
`input_tokens`, and thinking tokens are reported separately without being
added to the total. Counts are recorded under the `gemini` accounting scheme.
A failed run before inference reports a zeroed usage object; the adapter
records that as unavailable, not as zero usage.

## GitHub Copilot CLI

Select `copilot` (or `copilot:<model>` to pin the requested model). The trial
image installs `@github/copilot@1.0.121` and runs it headlessly with
`--output-format json`, `--allow-all`, `--no-ask-user`,
`--disable-builtin-mcps` and `--usage-output-file`. `--allow-all` is the
documented unattended permission mode; the trial container is the isolation
boundary. `--no-auto-update` and `COPILOT_AUTO_UPDATE=false` keep the pinned
build in place.

Direct runs use a GitHub token with Copilot access. The adapter's default is
`COPILOT_GITHUB_TOKEN` (a fine-grained PAT with the "Copilot Requests"
permission); `GH_TOKEN` and `GITHUB_TOKEN` are also accepted by the CLI, so
override the selection's `auth.env` if you use one of those names. The
interactive `copilot login` store is not copied into the trial.

**Custom endpoint (BYOK).** Set `auth_mode: api_key`, give the selection an
`endpoint`, and set an explicit model. The adapter sets `COPILOT_OFFLINE=true`,
`COPILOT_PROVIDER_BASE_URL`, `COPILOT_PROVIDER_TYPE=openai`,
`COPILOT_PROVIDER_WIRE_API=completions` and `COPILOT_MODEL`; the key reaches the
CLI through Copilot's documented `COPILOT_PROVIDER_API_KEY_COMMAND` hook, which
prints the named environment variable; the key is never written to argv or a
config file. Offline mode is required: without it the CLI resolves GitHub
credentials before the BYOK provider. It also disables
Copilot's web tools and GitHub MCP server, so endpoint runs measure the
built-in coding tools only. See `examples/gateway-copilot-kilo.yaml`.

The adapter reads token counts from the usage file: input includes cache reads
and writes, cached input is `cacheReadTokens`, and reasoning tokens are
reported separately without being added to output. Cost is **unavailable**
because Copilot reports AI credits (nano-AIU), not USD; the raw usage file is
kept in `raw`. Turns are model calls (`requests.count`). The reported model is
the usage file's model when exactly one ran; a main agent plus subagents leaves
it unavailable with the model list in the note. `session.error`,
`model.call_failure`, the terminal `result` and stderr feed limit detection.

## Kilo CLI

Select `kilo` (or `kilo:<provider>/<model>`). The trial image installs
`@kilocode/cli@7.8.40` and runs `kilo run --format json --auto --pure`.
`--auto` approves tools the benchmark setup does not deny; `--pure` disables
external plugins. The image sets `KILO_DISABLE_AUTOUPDATE=1` and
`KILO_DISABLE_PROJECT_CONFIG=1`, so a workspace `kilo.json`/`.kilo` config
cannot change the provider or permissions.

Subscription runs use `~/.local/share/kilo/auth.json` after `kilo auth login`.
API-key runs use `KILO_API_KEY` for Kilo Gateway.

**Custom endpoint.** Kilo accepts an OpenAI-compatible provider in
`KILO_CONFIG_CONTENT`, merged after file-based config and trusted for
`{env:...}` substitution. The adapter registers an internal `bench` provider
with `@ai-sdk/openai-compatible`, `options.baseURL`, and
`options.apiKey: "{env:<api_key_env>}"`; the key's variable name, never its
value, is in the config. Models are declared with `reasoning` and `tool_call`,
and `--variant` selects a declared reasoning level (`minimal`, `low`, `medium`,
`high`, `max`). The command's model prefix is rewritten from
`<endpoint.provider>/<model>` to `bench/<model>`; the recorded comparison label
stays the endpoint's provider. See `examples/gateway-copilot-kilo.yaml`.

Kilo reports input, output, reasoning and cache tokens per model step in
`step_finish`; the adapter normalises cache reads/writes back into input, like
OpenCode. Cost is summed from `step_finish` when reported. Turns are model
steps. Kilo does not report which model answered, so that metric is
unavailable. Errors (including HTTP 429) are read from `error` events and the
stderr fallback.

## Cursor CLI

Select `cursor` (or `cursor:<model>`). The trial image installs the pinned
Cursor CLI **2026.12.04-3564be9** from Cursor's published Linux package for
x86_64 and ARM64, outside the agent user's home, and runs
`agent --print --output-format stream-json --force --trust --sandbox disabled
--workspace <workdir>`. `--force` and `--trust` make print mode unattended; the
trial container is the isolation boundary, so the CLI's own sandbox is
disabled. The image build runs `agent --version` to confirm the pinned build.

Auth is Cursor's official API-key path: set `CURSOR_API_KEY` (create one in
Cursor Dashboard → API Keys) and run with `auth_mode: api_key`.
Subscription/interactive login is rejected at preflight because the
`agent login` credential store is not documented for unattended containers;
the adapter does not copy an undocumented file. See
`examples/cursor-api-key.yaml`.

**Custom endpoints are not supported.** Cursor CLI speaks Cursor's native agent
protocol; `--endpoint` changes Cursor's own backend, not an OpenAI-compatible
model gateway, and `CURSOR_API_KEY` must be a Cursor key. Do not compare a
Cursor run with a Command Code gateway run as if one API key configured both:
it did not. Reasoning effort is expressed in the model ID (for example
`composer-2.5[effort=high]`); a separate `reasoning_effort` is rejected.

The pinned build emits `usage`/`model_call` events in `stream-json` (not listed
on the output-format page at the time of checking). Its `inputTokens` is
uncached input: the CLI subtracts both cache buckets before writing the event,
so the adapter adds them back to keep "all input, of which cached". Cost is
unavailable. Turns are model calls. The selected model is taken from the
`system`/`init` event; filtering results by the requested ID still selects the
trial.

## Pi

Select `pi` (or `pi:<provider>/<model>` for a direct run). The trial image
installs `@earendil-works/pi-coding-agent@1.8.0` and runs it with
`--mode json --print`, so the run is one-shot and stdout is a JSONL event
stream. `--no-session`, `--no-extensions`, `--no-mcp`, `--no-skills`,
`--no-prompt-templates`, `--no-context-files` and `--no-approve` keep a
workspace's Pi packages, skills, templates, `AGENTS.md` and trust-gated project
config out of the measured run; `--offline` (`PI_OFFLINE=1` in the image) stops
the catalog refresh.

Auth is API-key only in a trial: set the provider's own variable (for example
`ANTHROPIC_API_KEY`, `OPENAI_API_KEY` or `OPENROUTER_API_KEY`) and run with
`auth_mode: api_key`. A direct run must name `provider/model`, because Pi's
catalog offers the same model under several providers and a bare ID fails as
ambiguous.

**Custom endpoint.** The adapter writes a `models.json` under a per-trial
`--agent-dir` with an `openai-completions` provider at the endpoint's
`baseUrl` and `apiKey: "$<api_key_env>"` (Pi's documented environment
interpolation, so the file names the variable and never holds the value), then
runs `--provider bench --model <bare id>`. The config is written from an
environment variable scoped to that one command and removed after the run. See
`examples/gateway-pi-qwen-goose.yaml`.

Pi's JSON mode exits 0 even when the assistant response fails, is aborted or is
cut off at the output limit, so the adapter fails the run on the terminal
`stopReason` and on `agent_settled.aborted`, and reports the CLI's own
`errorMessage` (for example a 429) as the error. `usage.input` is fresh prompt
tokens: the adapter adds `cacheRead` and `cacheWrite` back to keep "all input,
of which cached", and does not add `reasoning` to output again because Pi
already includes it. Cost is reported only when the provider returns one
(`totalFromProvider`), otherwise it is unavailable.

## Qwen Code

Select `qwen` (or `qwen:<model>`). The trial image installs
`@qwen-code/qwen-code@0.29.4` and runs
`qwen --bare --output-format stream-json --yolo --max-wall-time 120s -p
<prompt>`. `--bare` skips implicit discovery, so a generated project's
`.qwen/settings.json`, `QWEN.md`, extensions, skills, MCP servers, hooks and
memory features cannot redirect the provider or key; the user's
`modelProviders` still load. `--yolo` auto-approves tools, and the trial
container is the isolation boundary.

Subscription runs copy `~/.qwen/oauth_creds.json`. API-key runs use
`OPENAI_API_KEY` (the adapter's `options.api_key_env` changes which host
variable is read, and it is renamed into `OPENAI_API_KEY` for the CLI).

**Custom endpoint.** `--auth-type openai --openai-base-url <base_url>` points
Qwen Code at the gateway, and the adapter renames the endpoint's key into
`OPENAI_API_KEY`, the only variable its OpenAI-compatible provider reads. The
base URL is not a secret and travels in argv; the key never does. See
`examples/gateway-pi-qwen-goose.yaml`.

Qwen Code retries 429/529 with exponential backoff (10 attempts, 60 s first
delay), so a rate limit can outlast a trial. The adapter bounds the CLI with
`--max-wall-time 120s` by default. If the CLI exhausts that budget after a
reported rate limit, the adapter reports a fatal limit event instead of a
timeout. For longer coding tasks, set the Qwen agent's
`options.wall_time_budget_seconds` to a positive integer. The trial's own
timeout still applies.
`usage.input_tokens` already includes the cached prompt tokens, so the counts
need no adjustment; cost is unavailable.

## Goose

Select `goose` (or `goose:<model>`). The trial image installs Goose CLI
**1.61.1** from the official release tarball (pinned tag, never `stable`, which
moves) and runs `goose run --output-format json --no-session --quiet
--no-profile --with-builtin developer -t <prompt>`. `--quiet` keeps the banner
off stdout, `--no-session` writes no session file, `--no-profile` ignores the
user's default extensions, and `--with-builtin developer` gives the run the
same file and shell tool set the other harnesses get.

`--provider` and `--model` are always passed: Goose has no default model and
refuses to start without one.

Auth is API-key only in a trial. Goose's subscription providers (ChatGPT Codex,
GitHub Copilot) authenticate with a device flow and store tokens in the system
keyring or `secrets.yaml`; neither is documented for a fresh, non-interactive
container, so the adapter does not copy them. Set `OPENAI_API_KEY` (or the
provider's variable via the adapter's `options.api_key_env`, which is renamed
into `OPENAI_API_KEY` for the CLI).

**Custom endpoint.** Goose's built-in `openai` provider takes any
OpenAI-compatible gateway: the adapter sets `OPENAI_HOST` to the base URL's
host and `OPENAI_BASE_PATH` to the request path (the `/v1` convention maps to
Goose's default `v1/chat/completions`), selects `--provider openai`, and passes
the bare model ID. The key stays in `OPENAI_API_KEY`. See
`examples/gateway-pi-qwen-goose.yaml`.

The terminal `metadata` block carries `input_tokens`, `output_tokens`,
`cache_read_input_tokens`, `total_tokens` and `status`; `input_tokens` already
includes the cached prompt tokens. Cost and turn count are unavailable. An
assistant `error` block or `status: error` fails the run even when the CLI
exits 0, and a failed run's zeroed totals are recorded as unavailable, not as
zero usage.

## Junie

Select `junie` with an `endpoint` and an explicit model. The trial image
installs Junie CLI **4231.3** from the pinned release archive and runs it
headlessly with `--output-format json --skip-update-check`; a run prints one
object with `sessionId`, `result`, `changes` and `llmUsage` (one entry per
model role with `calls`, `cost`, `inputTokens`, `cacheInputTokens`,
`cacheCreateTokens`, `outputTokens`).

**Custom endpoint.** Junie has no default model that would run through a
gateway, so an endpoint run always writes a custom model profile (the filename
is the profile ID, selected with `--model custom:aicsbench`). `baseUrl` is the
**complete** endpoint URL - Junie appends no path - and `apiType` selects the
wire format, so the endpoint's `wire_api` is required: `chat` ->
`OpenAICompletion`, `responses` -> `OpenAIResponses`, `anthropic` ->
`Anthropic`. A base URL that already ends in the request path is used as-is.
`apiKey: "${<api_key_env>}"` is Junie's own environment reference, so the
profile carries the variable's name and never its value; the profile is
written from a shell-scoped environment variable and removed after the run.
Both `primaryModel` and `fasterModel` inherit the top-level profile, so helper
calls reach the same gateway. `reasoning_effort` maps to `--effort` and is
declared in the profile's `efforts`, which keeps a requested level from being
rejected.

A Junie API key or JetBrains login is **not** required for a custom profile:
headless runs with only the gateway key reached the endpoint over all three
wire formats. Auth mode is therefore API-key only. The CLI exits 0 for a
failed run, so `errors` and a missing `result` fail the trial. `inputTokens`
excludes the cached prompt tokens on the Chat Completions and Responses paths
(a gateway that reported 780 input of which 260 cached was reported as 520 +
260); the adapter adds the cache buckets back. The Anthropic path already
counts cache reads inside `inputTokens`. Cost and call count come from
`llmUsage`.

**Rate limits can look like a timeout.** Against a 429 endpoint the pinned
build retried for more than three minutes without writing to stdout. Bound it
with the adapter's `max_steps` option (`--max-steps`) and, when the build
honours it, `time_limit_seconds` (`JUNIE_TIME_LIMIT`); the trial's own timeout
still applies. A limit the CLI does report lands in `errors`.

## Trae Agent

Select `trae` with an `endpoint` and an explicit model. The trial image
installs `trae-agent@0.1.0` from the pinned commit into its own virtualenv
(with `pydantic==2.11.7`, which the pinned `mcp` and `tree-sitter` versions
need) and runs `trae-cli run ... --console-type simple`. The trajectory JSON
it writes is the only machine-readable output; the adapter always sets
`--trajectory-file`, because the default would write into the workspace under
test. `success` is Trae's own verdict, so it is recorded as the reported
outcome and does not replace the exit code.

**Custom endpoint.** Trae has three provider clients and each maps a wire
format: `openai` uses the **Responses API**, `anthropic` the Anthropic
Messages SDK, and `openrouter` the OpenAI-compatible **Chat Completions**
client (there is no separate bare-OpenAI chat client). The endpoint's
`wire_api` is therefore required: `chat` -> `openrouter`, `responses` ->
`openai`, `anthropic` -> `anthropic`. Each provider reads
`<PROVIDER>_API_KEY` and `<PROVIDER>_BASE_URL` from the environment at run
time, and the endpoint's key is renamed into that variable by name. The YAML
does **not** interpolate `${VAR}` (a placeholder written that way was sent
verbatim as the bearer token), so the generated config keeps a non-secret
`from-environment` placeholder and the environment variable wins. The base URL
is the SDK's base URL: a full request path is stripped back to it so the SDK
never doubles `/v1`. `input_tokens` includes cache reads on the Responses and
Anthropic paths; the Chat client leaves the cache fields at zero. Cost is
unavailable. A 429 is logged on stdout and recorded only as `Connection
error.` in the trajectory, while the CLI exits 0; the adapter reads both and
reports a fatal limit.

## CodeBuddy CLI

Select `codebuddy` with an `endpoint` and an explicit model. The trial image
installs `@tencent-ai/codebuddy-code@2.189.0` and runs it headlessly with
`-p --output-format stream-json -y --permission-mode bypassPermissions`.
`CODEBUDDY_DISABLE_BACKGROUND_TASKS`, `CODEBUDDY_CODE_DISABLE_AUTO_MEMORY`,
`CODEBUDDY_DISABLE_CRON` and `CODEBUDDY_SKIP_BUILTIN_MARKETPLACE` keep a
one-shot run free of background work, project memory, schedules and marketplace
plugins.

**Custom endpoint.** A custom model is a `models.json` entry (user or project
scope), never `CODEBUDDY_BASE_URL`: that variable only retargets the product's
own Chat protocol endpoint and does not adapt a vendor protocol. The adapter
generates the entry with `url` as the **complete** request path for Chat and
the base URL for `api: "openai-responses"`, and `apiKey:
"${<api_key_env>}"` by name. `wire_api` `chat` and `responses` are supported;
native Anthropic Messages is **not documented** for a custom model and is
rejected rather than guessed.

**Authentication limit (measured on the pinned build).** A `models.json` entry
alone is not enough. The CLI refuses to start a headless run without a
session; `CODEBUDDY_API_KEY` alone creates an anonymous session that the model
layer then rejects with "Authentication required. Please use /login command to
sign in to your account" before any request leaves the process, and a synthetic
`CODEBUDDY_AUTH_TOKEN` is not refreshed, so the run waits on the platform and
never reaches the gateway. A custom-model run therefore needs a real Tencent
account/session (`codebuddy` login) or the product-gateway form
(`CODEBUDDY_BASE_URL` with a gateway that speaks the product Chat protocol).
The adapter passes `CODEBUDDY_AUTH_TOKEN` next to the endpoint key and never
treats `CODEBUDDY_API_KEY` as a session. With the product-gateway form
(`CODEBUDDY_API_KEY` + `CODEBUDDY_BASE_URL`) the pinned CLI ran a coding task
end to end, but that is not a custom `models.json` provider and is not what
this adapter configures.

`result.usage` is **session-cumulative** and already includes cached input
(a gateway that sent 780 input of which 260 cached was reported as 420 after
the CLI's own title call), so the adapter reads that terminal snapshot once and
never adds the per-stage `usage_update` records. `total_cost_usd` is USD and is
never filled with credits. `num_turns` is the turn count; `modelUsage` names
the model when exactly one ran. A failed run's zeroed totals are unavailable,
not zero.

## Not yet supported

- MCP servers (`best_ecosystem` tooling). Claude Code runs with
  `--strict-mcp-config`, so no MCP server is loaded in any mode yet. `agy`
  denies all MCP tools with `mcp(*)`. Copilot disables its built-in MCP
  servers, Kilo runs with `--pure`, Cursor's standard setup passes no MCP
  configuration, Pi runs with `--no-mcp`, Qwen Code with `--bare` (which skips
  MCP servers), Goose with `--no-profile` plus only the `developer` builtin,
  Trae Agent's generated config declares no `mcp_servers`, and Junie and
  CodeBuddy pass no MCP configuration; none of the new adapters configures an
  MCP server.
- Copilot's BYOK path runs in offline mode, which disables its web tools and
  GitHub MCP server. Direct Copilot runs use a GitHub token; the interactive
  `copilot login` store is not copied into a trial.
- Kilo ignores project config (`KILO_DISABLE_PROJECT_CONFIG=1`) and external
  plugins (`--pure`) so the measured harness is the pinned one.
- Cursor custom endpoints and subscription auth: Cursor CLI speaks its native
  agent protocol, and the interactive login store is not documented for
  unattended containers. The adapter is API-key only and rejects endpoints; it
  makes no one-key parity claim with the gateway harnesses.
- Antigravity subscription/account auth: blocked because a fresh trial
  container has no supported headless credential path (see above). Custom
  endpoints and remote agents are also out of scope; this adapter is API-key
  only.
- Pi and Goose subscription auth: Pi stores provider logins in `auth.json` and
  Goose keeps subscription tokens in the keyring or `secrets.yaml`; neither
  store is documented for a fresh, non-interactive container. Both adapters are
  API-key only and do not copy an undocumented file.
- Qwen Code's 120 s CLI budget: a rate limit is reported promptly, but a
  legitimate long coding run is also cut off at that point. Raise
  `options.wall_time_budget_seconds` before benchmarking longer tasks.
- Junie's retry loop: a 429 is retried for minutes with no stdout, so a limit
  can outlast a trial. Bound it with `options.max_steps` and
  `options.time_limit_seconds`; a build that ignores `JUNIE_TIME_LIMIT` still
  falls back to the trial timeout.
- Trae Agent has no reasoning-effort flag and no subscription/login flow; it is
  API-key only and its cost is unavailable.
- CodeBuddy custom models need a real Tencent account/session. The gateway key
  alone authenticates an anonymous session that the model layer rejects before
  the configured endpoint is called, so a `models.json` custom model cannot run
  in a fresh container without one. Native Anthropic Messages is not documented
  for a custom model.
- Checking credentials before a trial: it would cost a model call, so a bad
  credential shows up as an `agent_error` on the first trial.

## Verification note

The Copilot BYOK and Kilo custom-provider paths were exercised end to end
against a local OpenAI-compatible mock endpoint, not a real Command Code
account. Copilot's direct GitHub-token path and Kilo's subscription login were
not run because those credentials were unavailable. Cursor's success path needs
a Cursor API key and was not run live here; its command/auth error path and
stream parser were checked against the pinned CLI and its documented formats.
Docker image builds were not run in the development environment, so the
image-layer install recipes were checked by installing the same pinned packages
on the host.

The same mock endpoint was used for Pi 1.8.0, Qwen Code 0.29.4 and Goose 1.61.1:
each pinned CLI was installed on the host, run through its adapter, and its real
stdout/stderr captured as the fixtures the tests parse (success, a 429, and for
Pi an aborted response). That verifies the command line, endpoint mapping,
parsing and metric normalisation. It does not replace a live `url-shortener-api`
smoke trial on a real Command Code account with Docker: the image-layer builds
and the full agent loop on the benchmark stacks were not run here.

Junie 4231.3, Trae Agent 0.1.0 and CodeBuddy 2.189.0 were verified the same
way on 2026-12-06, against a local mock gateway that speaks all three wire
formats and logs every request:

- **Junie**: installed the pinned release archive on the host and ran it through
  the adapter with only the gateway key, on Chat Completions, Responses and
  Anthropic Messages. Each run wrote `PROBE.txt` through its own `create`/`bash`
  tool, exited 0, and reported 780 input / 260 cached / 120 output, matching
  the gateway's per-request log exactly on the Chat and Responses paths; the
  Anthropic path reported the same 780 without double counting. The gateway log
  confirmed the `Bearer` key, the model ID and the tool schema on the first
  request and on the turn after the tool result. A 429 endpoint was retried for
  over three minutes without stdout (see the limitation above).
- **Trae Agent**: installed the pinned commit into a virtualenv and ran it with
  the provider's environment variables, on all three providers. Each run wrote
  `PROBE.txt` and its trajectory reported 420 input / 140 cached / 60 output
  over two calls, matching the gateway. A 429 endpoint produced `success:
  false`, a `Connection error.` step and the retry helper's 429 line on stdout;
  the adapter reports it as a fatal limit.
- **CodeBuddy**: installed the pinned npm package and ran it with only
  `CODEBUDDY_API_KEY` and a `models.json` entry. The CLI loaded the entry and
  then failed with "Authentication required. Please use /login command to sign
  in to your account" without any request reaching the gateway. The
  product-gateway form (`CODEBUDDY_API_KEY` + `CODEBUDDY_BASE_URL`) did run the
  coding task and reported 420 input / 140 cached / 60 output for two calls,
  which is the usage shape the adapter parses, but it is not a custom model.
  Custom-model support is therefore documented as blocked on a Tencent
  session.

What this does not cover: Docker image builds (no daemon in the development
environment; the install recipes were checked by installing the same pinned
packages on the host), a live gateway account, and the full agent loop on the
benchmark stacks. CodeBuddy's custom-model path could not be exercised end to
end without a Tencent account.
