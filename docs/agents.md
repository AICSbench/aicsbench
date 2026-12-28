# Built-in agent adapters

Each adapter installs a **pinned** CLI version into the agent image layer (on
the platform's pinned Node.js where the CLI needs it) and runs it once per
trial, non-interactively, in the workspace. Flags and output formats below were
checked against the official docs and against the pinned CLI itself (`--help`
and its output) on 2026-11-13 (Amp on 2026-11-21, `agy` on 2026-11-22; GitHub
Copilot CLI, Kilo CLI, Cursor CLI, Pi, Qwen Code and Goose on 2026-12-05;
Grok Build, Junie, Trae Agent, CodeBuddy, Mistral Vibe, mini-SWE-agent and Cline on
2026-12-06; xKCode on 2026-12-12). Bumping a version means re-checking this
page.

Every Monday the `Upgrade harness versions` workflow runs
`scripts/upgrade_harnesses.py`, which looks up each harness's newest upstream
release (npm, PyPI, GitHub releases or commits, Cursor's install script) and
keeps one pull request open with the bumped pins, docs and test literals. It
never merges: the re-check above and a smoke test still decide. Grok Build,
`agy`, and Z.ai ZCode are bumped by hand. Run the script without `--write` to see what it
would change.

In reports and comparisons the adapter name (`claude`, `codex`, `commandcode`,
`agy`, `opencode`, `amp`, `copilot`, `kilo`, `cursor`, `grok`, `pi`, `qwen`,
`goose`, `vibe`, `mini`, `cline`, `dsh`, `kimi`, `continue`, `aider`, `junie`,
`trae`, `codebuddy`, `xkcode`, `mimo`, `jcode`, `zcode`) is the
**harness**, and its pinned CLI version is the **harness version**.

| | Claude Code | Codex CLI | OpenCode | Amp |
| --- | --- | --- | --- | --- |
| Adapter name | `claude` | `codex` | `opencode` | `amp` |
| Pinned version | `@anthropic-ai/claude-code@2.1.358` | `@openai/codex@0.180.0` | `opencode-ai@1.19.6` | `@ampcode/cli@0.0.1798416062-g12f8e3` |
| Command | `claude --print --output-format json --permission-mode bypassPermissions --strict-mcp-config` | `codex exec --json --skip-git-repo-check --dangerously-bypass-approvals-and-sandbox --cd <workdir>` | `opencode run --format json --auto` | `amp --stream-json --executor local --execute <prompt>` |
| Model | `--model <alias or id>` | `--model <id>` | `--model <provider>/<model>` (required form) | `--model <provider>/<model>`, or `--mode low\|medium\|high\|ultra` |
| Reasoning effort | `--effort low\|medium\|high\|xhigh\|max` | `--config model_reasoning_effort="<level>"` | `--variant <variant>` (provider-specific) | `--effort <level>` |
| Output | one JSON result object | JSONL events | JSONL events | JSONL events |
| Updates off | `DISABLE_AUTOUPDATER`, `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC` | pinned install | `OPENCODE_DISABLE_AUTOUPDATE` | `AMP_SKIP_UPDATE_CHECK` |

| | GitHub Copilot CLI | Kilo CLI | Cursor CLI |
| --- | --- | --- | --- |
| Adapter name | `copilot` | `kilo` | `cursor` |
| Pinned version | `@github/copilot@1.0.129` | `@kilocode/cli@7.11.3` | Cursor CLI `2026.12.23-045d656` (pinned download URL) |
| Command | `copilot -p <prompt> --output-format json --allow-all --no-ask-user --no-auto-update --disable-builtin-mcps --usage-output-file <file>` | `kilo run --format json --auto --pure` | `agent --print --output-format stream-json --force --trust --sandbox disabled --workspace <workdir>` |
| Model | `--model <id>` | `--model <provider>/<model>` (required form) | `--model <id>` |
| Reasoning effort | `--reasoning-effort <level>` | `--variant <variant>` (provider-specific) | parameterized `--model` only (for example `model[effort=high]`) |
| Output | JSONL events plus a JSON usage file | JSONL events | JSONL events |
| Updates off | `COPILOT_AUTO_UPDATE=false`, `--no-auto-update` | `KILO_DISABLE_AUTOUPDATE` | pinned install; no update call |

| | Pi | Qwen Code | Goose |
| --- | --- | --- | --- |
| Adapter name | `pi` | `qwen` | `goose` |
| Pinned version | `@earendil-works/pi-coding-agent@1.12.0` | `@qwen-code/qwen-code@0.33.1` | Goose CLI `1.64.0` (pinned release tarball) |
| Command | `pi --mode json --print --no-session --no-extensions --no-mcp --no-skills --no-prompt-templates --no-context-files --no-approve --offline` | `qwen --bare --output-format stream-json --yolo --max-wall-time 120s` | `goose run --output-format json --no-session --quiet --no-profile --with-builtin developer` |
| Model | `--model <provider>/<model>` (direct) or the endpoint's bare ID with `--provider bench` | `--model <id>` | `--model <id>` (always required) |
| Reasoning effort | `--thinking off\|minimal\|low\|medium\|high\|xhigh\|max` | none (per-model provider config) | none |
| Output | JSONL events | JSONL events | one JSON object (or JSONL with `stream-json`) |
| Updates off | pinned npm install; `--offline`, `PI_OFFLINE=1` | pinned npm install | pinned tarball; no update call |

| | Junie | Trae Agent | CodeBuddy CLI |
| --- | --- | --- | --- |
| Adapter name | `junie` | `trae` | `codebuddy` |
| Pinned version | Junie CLI `4327.12` (pinned release archive) | `trae-agent@0.1.0` (pinned git commit) | `@tencent-ai/codebuddy-code@2.192.0` |
| Command | `junie --model custom:aicsbench --output-format json --skip-update-check --model-location <dir> --task <prompt>` | `trae-cli run <prompt> --config-file <file> --trajectory-file <file> --working-dir <dir> --console-type simple` | `codebuddy -p <prompt> --output-format stream-json -y --permission-mode bypassPermissions` |
| Model | `--model custom:<profile>` (a generated profile) | the generated YAML's `models.<name>.model` | `--model <id>` (the generated `models.json` entry) |
| Reasoning effort | `--effort <level>` (must be declared by the profile) | none | `--effort <level>` |
| Output | one JSON object | a trajectory JSON file | JSONL events with a terminal `result` |
| Updates off | `--skip-update-check`, `JUNIE_SKIP_UPDATE_CHECK` | pinned git install | `DISABLE_AUTOUPDATER` |

| | Grok Build |
| --- | --- |
| Adapter name | `grok` |
| Pinned version | Grok Build `1.0.104` (pinned Linux binary) |
| Command | `grok --no-auto-update --output-format json --always-approve --sandbox disabled --disallowed-tools Agent,web_search,web_fetch --cwd <workdir> -p <prompt>` |
| Model | `--model <id>` (direct) or the generated `[model.<name>]` key with an endpoint |
| Reasoning effort | `--reasoning-effort <level>` (per-model `supports_reasoning_effort`) |
| Output | one JSON object |
| Updates off | pinned install; `--no-auto-update`, `[cli] auto_update = false`, `GROK_DISABLE_AUTOUPDATER=1` |

| | Mistral Vibe | mini-SWE-agent | Cline CLI |
| --- | --- | --- | --- |
| Adapter name | `vibe` | `mini` | `cline` |
| Pinned version | `mistral-vibe==3.2.9` (uv tool, Python 3.14) | `mini-swe-agent==3.1.0` (pinned wheel) | `cline@3.0.77` |
| Command | `vibe -p <prompt> --output streaming --output-dir <dir> --auto-approve --max-turns <n>` | `mini -t <prompt> --yolo --exit-immediately -o <trajectory> --config mini.yaml --config <generated>` | `cline --json --yolo --data-dir <dir> --cwd <workdir> --retries <n>` |
| Model | `--model <alias>` (the generated model's alias) | `-m openai/<model>` or `anthropic/<model>` | `--model <id>` (the generated profile's model) |
| Reasoning effort | `--thinking <level>` | none | `--thinking none\|low\|medium\|high\|xhigh` |
| Output | JSONL stream plus `export.json` per run | trajectory JSON | JSONL events, terminal `run_result` |
| Updates off | pinned install; `VIBE_DISABLE_UPDATE_CHECK=1` | pinned install; `MSWEA_CONFIGURED=true` | pinned npm install; `CLINE_NO_INTERACTIVE=1` |

| | xKCode |
| --- | --- |
| Adapter name | `xkcode` |
| Pinned version | `@xkiro/code@2.6.0` |
| Command | `xkcode --json --mode yolo --disallowed-tools "Agent WebFetch Skill mcp__node_repl__js" --cwd <workdir> -p <prompt>` |
| Model | `defaultModelSelection.modelId` in a generated `provider_config.json` (the CLI has no `--model`) |
| Reasoning effort | none (a custom model has no reasoning field) |
| Output | one JSON object |
| Updates off | pinned npm install; `XKCODE_DISABLE_TELEMETRY=1`, `XKCODE_DISABLE_ERROR_REPORTING=1` |

**Protocol selection is explicit, per harness.** With a custom endpoint the
adapter requires the wire protocol instead of guessing from the model name:

| Wire | Vibe `api_style` | mini `wire_api` | Cline `wire_api` (provider ID) | Request path |
| --- | --- | --- | --- | --- |
| OpenAI Chat | `chat` → `openai` | `chat` → `litellm` | `chat` → `openai-compatible` | `<base>/chat/completions` |
| OpenAI Responses | `responses` → `openai-responses` | `responses` → `litellm_response` | `responses` → `openai-native` | `<base>/responses` |
| Anthropic Messages | `messages` → `anthropic` | `messages` → `anthropic/` model prefix | `messages` → `anthropic` | `<base>/messages` |

Vibe's Anthropic transport appends `/v1/messages` to `api_base` itself, so its
`base_url` must be the API root, not the `.../v1` base; the adapter rejects a
base ending in `/v1` rather than sending `/v1/v1/messages`. Vibe's Chat and
Responses transports append `/chat/completions` and `/responses` to the base,
so those use the usual `.../v1` base. Cline appends `/messages` to the base URL
and accepts the `/v1` form. mini's Messages wire appends `/v1/messages` and
needs the root like Vibe.

For an endpoint labeled `opencode-go`, Cline, Junie, mini-SWE-agent and Vibe
send the trial ID as `x-opencode-session`. Trae does the same on its Anthropic
wire. Each trial keeps one session across requests, including retries, without
sharing it with parallel trials.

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

| Metric | Pi | Qwen Code | Goose | Grok Build |
| --- | --- | --- | --- | --- |
| Input / cached / output tokens | yes, summed over assistant messages | yes, from the terminal `result` | yes, from the terminal `metadata` block | yes, from the terminal `result` |
| Reasoning tokens | yes (`reasoning`, already inside output) | no | no | yes (`reasoning_tokens`) |
| Cost | only when the provider returns one (`totalFromProvider`) | **unavailable** | **unavailable** | **unavailable** for a gateway model (the CLI prices its own models only) |
| Turns | assistant turns | `num_turns` | **unavailable**: the JSON output has token totals only | `num_turns` |
| Model actually used | yes, from each assistant message | yes, from the `init` message | yes, from each assistant message's `inference.requestedModel` | yes, from `modelUsage` when exactly one model served the run |
| Usage / rate limits | assistant `stopReason: error`, its `errorMessage`, stderr | CLI retry records plus the budget abort (HTTP 429) | assistant `error` blocks, `metadata.status`, stderr | the `error` object (HTTP status in its message), a non-`end_turn` `stopReason`, stderr |

| Metric | Junie | Trae Agent | CodeBuddy CLI |
| --- | --- | --- | --- |
| Input / cached / output tokens | yes, per model role; the cache buckets are separate fields | yes, summed over model calls | yes, from the terminal `result` (session-cumulative) |
| Reasoning tokens | no | no | no |
| Cost | yes, `cost` per model role | **unavailable** | yes, `total_cost_usd` (credits are never written there) |
| Turns | model calls (`calls`) | model calls (counted from the trajectory) | `num_turns` |
| Model actually used | yes, when one model ran | yes, the trajectory's `model` | yes, when one model ran (`modelUsage`) |
| Usage / rate limits | the CLI's `errors` text | stdout retry line plus the trajectory's step error | the terminal `result`'s `errors` |

| Metric | Mistral Vibe | mini-SWE-agent | Cline CLI |
| --- | --- | --- | --- |
| Input / cached / output tokens | yes, from `export.json` (input includes cached) | yes, summed from each provider response's `usage` in the trajectory | yes, from the terminal `run_result` usage |
| Reasoning tokens | no | no (a provider that reports them is summed, not added to output) | no |
| Cost | **unavailable**: Vibe prices its own table, not the gateway | **unavailable**: LiteLLM's price-table estimate, not a bill | **unavailable**: Cline's own estimate, not a bill |
| Turns | `steps` from the export | model calls with a recorded response | `iterations` |
| Model actually used | the configured alias only | the response's `model` | the terminal result's `model` |
| Usage / rate limits | terminal `outcome`/`stop_reason` and `error` | terminal `exit_status`, stderr | `finishReason`, `error` events, stderr |

| Metric | xKCode |
| --- | --- |
| Input / cached / output tokens | yes, from `usage` (input already includes cached) |
| Reasoning tokens | yes (`reasoningTokens`) |
| Cost | **unavailable** |
| Turns | model calls (`modelRequestCount`) |
| Model actually used | **unavailable**: the output does not name the model; the run used the generated config's selection |
| Usage / rate limits | exit 1 with the provider error on stderr; a 429 retries indefinitely, so a limit surfaces as the trial timeout with the status on stderr |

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
The trial image installs `command-code@1.100.3` and runs the CLI headlessly
with JSONL output. Subscription runs use `~/.commandcode/auth.json` after
`commandcode login`; API-key runs use `COMMAND_CODE_API_KEY`. Custom endpoints
are not supported by this adapter.

The adapter reports input, cached input, and output tokens from the final
result. Cost, reasoning tokens, turn count, and the actual model are left
unavailable. Errors before inference do not turn missing metrics into zeros.

## Amp

Select `amp` with a model (`amp:<provider>/<model>`) or a built-in mode
(`amp:low`, `amp:medium`, `amp:high`, `amp:ultra`). The trial image installs
`@ampcode/cli@0.0.1798416062-g12f8e3` and runs it in local execute mode with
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
image installs `@github/copilot@1.0.129` and runs it headlessly with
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
`@kilocode/cli@7.11.3` and runs `kilo run --format json --auto --pure`.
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
Cursor CLI **2026.12.23-045d656** from Cursor's published Linux package for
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
installs `@earendil-works/pi-coding-agent@1.12.0` and runs it with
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
`@qwen-code/qwen-code@0.33.1` and runs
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
**1.64.0** from the official release tarball (pinned tag, never `stable`, which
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
installs Junie CLI **4327.12** from the pinned release archive and runs it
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
installs `@tencent-ai/codebuddy-code@2.192.0` and runs it headlessly with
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

## DeepSeek Harness, Kimi Code, Continue and Aider

These adapters run headlessly with `auth_mode: api_key`. Set an explicit
gateway model ID when using an endpoint. `endpoint.wire_api` defaults to
`chat`; set it to the protocol your gateway actually serves.

| Adapter | Pinned CLI | `endpoint.wire_api` | Direct API key |
| --- | --- | --- | --- |
| `dsh` | `@deepseek-ai/dsh@0.4.0-rc.1` | `chat`, `responses`, `anthropic`, `gemini` | `DEEPSEEK_API_KEY` |
| `kimi` | `@moonshot-ai/kimi-code@2.11.1` | `chat`, `responses`, `anthropic` | `KIMI_API_KEY` (Moonshot Platform) |
| `continue` | `@continuedev/cli@1.5.47` | `chat` | `OPENAI_API_KEY` |
| `aider` | `aider-chat==0.86.2` | `chat` | `OPENAI_API_KEY` |

See [the shared gateway example](../examples/gateway-four-harnesses.yaml).
Use the gateway's API base URL, not the full inference URL. For example,
OpenAI-compatible gateways commonly use `/v1`; Gemini commonly uses `/v1beta`.
The CLI receives the key from the environment. Generated config contains at
most the variable name. Aider applies edits without auto-committing.

DeepSeek Harness reports input, output and total tokens from the main agent's
headless step events. Auxiliary requests (such as session titles) are outside
those events. The other three adapters do not normalize token counts. All four
leave cost and the actual provider model unavailable.

The four pinned CLIs built and passed a Docker version check on Debian Linux
x86-64. Each created a file through a local mock Chat Completions gateway;
Continue did not need a Continue account. The other protocols and direct
provider runs have not been smoke tested against live endpoints.

## xAI Grok Build (`grok`)

Select `grok` (or `grok:<model>`). The trial image installs the official
**Grok Build 1.0.104** Linux binary from xAI's published artifact for x86_64
and ARM64, outside the agent user's home, and runs
`grok --no-auto-update --output-format json --always-approve --sandbox
disabled --disallowed-tools Agent,web_search,web_fetch --cwd <workdir> -p
<prompt>`. The binary is a static PIE build with no glibc floor. Its installer
script resolves `stable` to whatever is current, so the pinned artifact URL is
used directly. `--always-approve` is the unattended permission mode; the trial
container is the isolation boundary, so `--sandbox disabled` stops the CLI
wrapping commands in its own sandbox inside that container.

**Custom endpoint (BYOK).** Set `auth_mode: api_key`, give the selection an
`endpoint` and an explicit model, and choose the wire protocol with
`options.api_backend`:

| `api_backend` | Request path | Notes |
| --- | --- | --- |
| `chat_completions` (default) | `/v1/chat/completions` | OpenAI Chat Completions |
| `responses` | `/v1/responses` | OpenAI Responses |
| `messages` | `/v1/messages` | Anthropic Messages; see the auth caveat below |

The adapter writes a per-trial `$GROK_HOME/config.toml` with a
`[model.<name>]` entry carrying `model`, `base_url`, `env_key` and
`api_backend`, then runs `--model <name>`. `env_key` names the endpoint's
`api_key_env`; the key is read inside the container and never written to the
config, argv or the recorded command. See `examples/gateway-grok.yaml`.

**This is not the `GROK_MODELS_BASE_URL` catalog path.** That path fetches
`{base_url}/models` at startup and authenticates the fetch with `XAI_API_KEY`
(or an auth-provider token) only; with no `XAI_API_KEY` it fails before any
inference. The adapter never sets `GROK_MODELS_BASE_URL`, `[endpoints]` or
`XAI_API_KEY`, so a gateway run needs only the endpoint's key.

**The session-title call.** Grok asks a separate model for the session title,
and that model defaults to the built-in `grok-4.6`; `-m` does not cover it. On
a gateway that serves only its own model ID the call 404s silently (the title
is best effort), and on one that serves several models it would bill a model
the trial did not select. The generated config pins `[models] session_summary`
to the same custom entry, which is the documented switch. The call's tokens
are **not** part of the reported `usage`; the input-token note says so rather
than adding an estimate. `[features] turn_summary = false` disables the
per-turn dashboard summary and its title refresh, so one trial is one measured
conversation.

The generated config also sets `[models] max_retries = 1`: the CLI retries a
failed request 15 times with backoff by default, so a dead gateway would burn
the whole trial and look like a timeout. One retry still absorbs a transient
error, and a real failure is reported in seconds.

**Clean-room config.** `GROK_HOME` points at a per-trial directory outside the
workspace, so the run never reads the host's `~/.grok/auth.json` or sessions.
Project `.grok/config.toml` is not consulted for model selection (the pinned
build only scans it for MCP servers), and the generated config disables the
Claude/Codex/Cursor compatibility scans, the remote catalog/asset fetch,
telemetry and the dashboard. `--disallowed-tools Agent` removes subagent
spawning: a subagent picks a model from the catalog
(`subagent_model_inheritance` defaults to off), so leaving it on could send
part of a run to a provider the endpoint does not own. `web_search` and
`web_fetch` are removed for the same reason, so a trial cannot egress beyond
its gateway.

**Auth caveat: the Messages backend sends `Authorization: Bearer`.** The
documented Anthropic path passes the key through `extra_headers` because
Anthropic expects `x-api-key`. The pinned build sends **both** a Bearer header
for every backend and, for `api_backend = "messages"`, any headers listed in
`env_http_headers`. The adapter adds `x-api-key` (from the same variable) and
`anthropic-version` (`options.anthropic_version`, default `2023-06-01`) there,
which is enough for a gateway that accepts `x-api-key` and ignores the Bearer
header. A gateway that **rejects an unexpected `Authorization` header** cannot
be used with the `messages` backend; the CLI's per-model `auth_scheme =
"x_api_key"` key does not change the wire header in the pinned build, so the
adapter does not set it. Use `chat_completions` or `responses` for such a
gateway. A 401 fails the run; the CLI does not fall back to another model or
endpoint.

**Direct runs.** `auth_mode: api_key` uses `XAI_API_KEY` and the CLI's own
model catalog. `auth_mode: subscription` copies `~/.grok/auth.json` into the
trial's `GROK_HOME`. A fresh container cannot run the browser or device-code
flow, so the file must already be signed in on the host; a missing or expired
store fails the first trial with "Not signed in" rather than falling back to
`XAI_API_KEY`.

| Metric | Grok Build |
| --- | --- |
| Input / cached / output tokens | yes, from the terminal `result` |
| Reasoning tokens | yes (`reasoning_tokens`, reported separately) |
| Cost | **unavailable** for a gateway model; the CLI prices its own models only |
| Turns | `num_turns` |
| Model actually used | from `modelUsage` when exactly one model served the run; several are listed in the note |
| Usage / rate limits | the `error` object (its message carries the HTTP status), a non-`end_turn` `stopReason`, stderr |

Token accounting: the CLI reports `input_tokens` as uncached prompt tokens and
keeps `cache_read_input_tokens` and `cache_creation_input_tokens` disjoint, so
the adapter adds both back to keep "all input, of which cached". `total_tokens`
is the CLI's reported total; a failed run's zeroed usage is recorded as
unavailable, not as zero. The `json` format prints one indented object, not
JSONL; the adapter parses the whole document.

## Mistral Vibe

Select `vibe` (or `vibe:<model>`). The trial image installs Vibe **3.2.9**
through its official `uv` path: the uv installer is fetched at a pinned version
and checked against its published SHA-256, then `uv tool install --python 3.14`
provisions an isolated interpreter. The tool environment and interpreter are
placed under `/opt/uv` (not root's home), so the non-root agent user can read
and run them on any base image. That also keeps the CLI independent of the
stack image's Python (Vibe needs 3.12+ and ships `manylinux_2_28` wheels only).
The run is `vibe -p <prompt> --output streaming --output-dir <dir>
--auto-approve --max-turns <n>`; `--auto-approve` approves tool calls because
the trial container is the isolation boundary, and `--max-turns` (default 200,
option `max_turns`) bounds a looping model so it fails instead of timing out.
`VIBE_HOME` points at a per-trial home, so host sessions and trusted folders are
never read.

Auth is API-key only. A Mistral subscription needs an interactive sign-in this
adapter does not copy, so `subscription` is rejected. With an endpoint the key
comes from the endpoint's `api_key_env`.

**Custom endpoint.** The adapter writes a `config.toml` with one `generic`
provider (`api_base`, `api_key_env_var`, `api_style`) and one model alias, then
removes the directory after the run. The key's **variable name** is in the file;
its value never is. The protocol is an explicit agent option, `api_style`:
`chat` → `openai`, `responses` → `openai-responses`, `messages` → `anthropic`.
An endpoint run without `api_style` is refused instead of defaulting to Chat.
The Anthropic style appends `/v1/messages` itself, so that endpoint's base URL
must be the API root; a base ending in `/v1` is rejected rather than producing
`/v1/v1/messages`. See `examples/gateway-vibe-mini-cline.yaml`.

Usage comes from the per-run `export.json` the CLI always writes: `input_tokens`
(already including cached input), `cached_input_tokens`, `output_tokens`,
`total_tokens` and `steps`. `cost_usd` is Vibe's own price-table figure, not a
gateway bill, so cost is unavailable. A non-`finished` outcome, an error, or a
missing export fails the run or leaves usage unavailable instead of inventing a
value.

**Limitation at this pin.** Vibe's Anthropic transport drops an assistant turn
that carries a text block before its `tool_use` block: the tool is not
executed and the run ends `finished` with no further model call. A response
whose tool call is the only content block loops correctly. The adapter cannot
enforce a gateway's response shape; a gateway that emits preamble text before
every tool call will end Vibe's Anthropic runs early. Chat and Responses do not
show this behavior.

## mini-SWE-agent

Select `mini` (or `mini:<model>`). The trial image installs
`mini-swe-agent==3.1.0` in its own virtualenv and runs `mini -t <prompt> --yolo
--exit-immediately -o <trajectory> --config mini.yaml --config <generated>`.
The layer declares `python3` and `python3-venv` (the PHP stacks have neither)
and sets `PIP_USER=0` on both pip calls, because some stacks export
`PIP_USER=1`, which pip refuses inside a virtualenv. `--config` replaces mini's
default config, so the shipped `mini.yaml` is named first and the generated
file only adds cost tracking and, for an endpoint, the model class. `--yolo`
skips confirmations and `--exit-immediately` ends the run on the agent's submit
command. `MSWEA_CONFIGURED=true` suppresses first-run setup, and the host's
`~/.config/mini-swe-agent` is never read.

Auth is API-key only; mini has no subscription login. With an endpoint the
gateway key is renamed into the provider variable LiteLLM reads
(`OPENAI_API_KEY` for Chat and Responses, `ANTHROPIC_API_KEY` for Messages).

**Custom endpoint.** The protocol is the explicit agent option `wire_api`:
`chat` → `litellm` (Chat Completions), `responses` → `litellm_response`
(Responses), `messages` → LiteLLM's `anthropic/` model prefix (Messages). The
adapter sets `OPENAI_API_BASE` (Chat), `OPENAI_BASE_URL` (Responses) or
`ANTHROPIC_BASE_URL` (Messages) and prefixes the model with `openai/` or
`anthropic/`, because LiteLLM refuses a bare model ID and retries it until the
trial times out. The Messages base URL must be the API root (LiteLLM appends
`/v1/messages`). The generated config holds no key and no base URL. See
`examples/gateway-vibe-mini-cline.yaml`.

`MSWEA_COST_TRACKING=ignore_errors` is required: LiteLLM otherwise aborts on an
unknown model price before the first tool call. Usage is summed from each
provider response's `usage` recorded in the trajectory — measured per call, not
LiteLLM's price-table estimate. LiteLLM already normalises `prompt_tokens` to
all input tokens (for Anthropic it adds the cache buckets itself), so the
adapter uses that count directly and keeps the cache fields as subset metrics;
adding them again would double-count. A terminal `exit_status` other than
`Submitted` (`RepeatedFormatError`, `LimitsExceeded`, `TimeExceeded`) fails the
run even when the process exits 0.

## Cline CLI

Select `cline` (or `cline:<model>`). The trial image installs `cline@3.0.77`
and runs `cline --json --yolo --data-dir <dir> --cwd <workdir> --retries <n>`.
`--json` prints one JSON object per line and `run_result` is terminal:
`finishReason` (`completed` or `aborted`), `iterations`, `usage` and the model.
A recoverable `agent_event` error (for example a 429 the CLI retried) is
recorded as a non-fatal rate-limit event, so a run that recovered is not marked
failed. `--yolo` approves tools; the trial container is the isolation boundary.
Cline ends a run only on its `submit_and_exit` tool. `--retries` limits
consecutive mistakes, not successful turns or total iterations; the adapter
exposes it as the `max_consecutive_mistakes` option (default 200). It therefore
does not cap a well-behaved loop: a run that keeps making successful calls
without submitting is stopped by the trial timeout, which stays the elapsed-time
bound.

Auth is API-key only. **The key is env-only.** The pinned CLI's built-in
provider manifests declare `apiKeyEnv` (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`,
...), and `providers.json` accepts a profile that names the provider, model and
base URL **without** an `apiKey`. Verified against the pinned build: such a
profile sends the key from the environment and never writes the value back to
the profile or the log. `cline auth --apikey` would persist the value, so the
adapter never uses it. The generated profile lives at
`<data-dir>/settings/providers.json` (the path the CLI reads) and is removed
after the run; `CLINE_PROVIDER_SETTINGS_PATH` points the CLI at it.

Without an endpoint the CLI keeps its default provider, Cline's own account
API, which reads `CLINE_API_KEY`; that is the adapter's default API-key
variable. An OpenAI or Anthropic key is only useful through an `endpoint`,
where the adapter selects the matching provider.

**Custom endpoint.** The protocol is the explicit agent option `wire_api`, and
each value is a different Cline provider ID: `chat` → `openai-compatible`
(`/chat/completions`), `responses` → `openai-native` (`/responses`),
`messages` → `anthropic` (`/messages`). The profile carries the base URL and
the model and no key. Cline resolves a provider's key from that provider's own
variable, so an endpoint key that is another provider's variable is rejected
before the trial: an Anthropic-keyed endpoint cannot serve the `openai-native`
Responses provider. See `examples/gateway-vibe-mini-cline.yaml`.

**Rejected path on this pin.** `cline auth --baseurl` refuses the Anthropic
provider ("base URL is only supported for OpenAI and OpenAI-compatible
providers"); it accepts `openai-compatible` and `openai-native`. The adapter
therefore writes the Anthropic profile directly. That path was verified end to
end against a mock gateway, but it is not a path the CLI's auth command can
create. `totalCost` is Cline's own estimate, not a gateway bill, so cost is
unavailable; `aggregateUsage` repeats `usage` and is never added on top.

## xKCode

Select `xkcode` with an `endpoint` and an explicit model. xKiro is the gateway;
xKCode is the coding agent, and its CLI speaks xKiro's own API by default, which
is an interactive browser sign-in a trial container cannot complete. The adapter
is therefore **endpoint-only**: there is no subscription path at all. The trial
image installs `@xkiro/code@2.6.0` and runs `xkcode --json --mode yolo
--disallowed-tools "Agent WebFetch Skill mcp__node_repl__js" --cwd <workdir>
-p <prompt>`; a run prints one JSON object whose `response` is the agent's final
message and whose `usage` counts the whole run. The image layer also installs
the Debian `libatomic1` package: the CLI's platform binary links
`libatomic.so.1` on glibc and exits before the first model request without it
(a Linux x86-64 Docker smoke run caught the miss; a plain host install can
already have the library and never surface it).

**Custom endpoint.** The adapter logs a provider in non-interactively first:
`xkcode auth login --provider custom --name bench --base-url <url>
--api-key-stdin`, with the key piped from the endpoint's own variable, so the
value never appears in argv or in a stored command line. The login **validates
the key against `GET <base_url>/models`** before storing it encrypted, so the
gateway must serve the models list; a login that cannot reach it exits 1 with
an empty stdout, and the adapter's error names the URL that was checked. The
model is then selected in a generated
`<data>/.xkcode/v2/provider_config.json`: the CLI has no `--model` flag and
otherwise picks the **first** model of the `/models` list. That file must carry
its full canonical shape, empty rule arrays included - the CLI silently
discards a file that omits `providerConfigRules` or `modelConfigRules`, and
with it the selection. Verified against the pinned build: a run with the
generated config answered with the selected model, not the list's first.
The endpoint's key variable must not be named `XKCODE_DATA_BASE_DIR`: the
adapter reserves that name for the per-trial data directory, and a credential
that arrived under it would be masked by the directory path - the selection is
rejected up front instead of failing at login with a confusing 401.

`XKCODE_DATA_BASE_DIR` moves all xkcode state (the encrypted key store, the
session database, the generated config), so the adapter points it at a
per-trial directory and removes the directory after the run; nothing survives a
trial and the user's own `~/.xkcode` is never touched.

The request wire is OpenAI Chat Completions only (`POST
<base_url>/chat/completions`): a custom provider has no Anthropic or Responses
option at this pin, so an endpoint's `wire_api` must be `chat`. The output does
not name the model that served the run, so the reported model is unavailable
(the run used the generated selection). Cost is unavailable. `inputTokens`
**already includes** the cached input (a gateway that charged 780 input of which
260 cached per request was reported as 1560 input with 520 cache reads), so the
cache buckets are recorded as "of which cached" and never added on top.
`modelRequestCount` is the turns figure, noted as model calls.

**Rate limits can look like a timeout.** Against a 429 endpoint the pinned
build retried with backoff for more than 150 s without writing to stdout and
without a retry-count knob; the run dies on the trial's timeout with the status
and body on stderr, which is what the adapter reports as the limit. The
orchestrator classifies such a trial as **rate-limited**, not timed out: a
trial the clock ended while the CLI was still retrying a fatal limit pauses
the run and is retried on resume, like any other quota stop. A rejected
key (401) exits 1 with an empty stdout, and the provider error dump on stderr
fails the trial as an agent error.

## MiMo Code, jcode, and Z.ai ZCode

Use `mimo`, `jcode`, or `zcode` with an API-key `endpoint` and an explicit
Chat Completions model. The adapters accept a bare model ID or strip a matching
`<endpoint.provider>/` prefix. See [the OpenCode Go example](../examples/gateway-mimo-jcode-zcode.yaml).
Z.ai ZCode is a separate CLI from xKiro xKCode (`xkcode`).

| Harness | Pin and headless mode | OpenCode Go session |
| --- | --- | --- |
| MiMo Code | `@mimo-ai/cli` `0.1.18`, `mimo run --format json` | Sends the trial ID as `x-opencode-session` in the generated model config |
| jcode | `1.12.0` Linux release, `jcode run --json --no-update` | The CLI sends its own `x-opencode-session` for `opencode.ai` hosts; a proxy on a different domain does not get it automatically |
| Z.ai ZCode | CLI `0.18.0` built from source tag `v4.0.0` on Linux, `zcode --prompt ... --json --mode yolo` | Sends native `x-session-id`, which [OpenCode Go recognizes](https://opencode.ai/docs/go/#where-can-i-use-it) |

MiMo Code and jcode reference the endpoint key by environment variable name.
ZCode requires the key in its provider file, so the adapter reads it inside
the container, writes a private copy outside the workspace, and removes it
with the trial's temporary state. None of the three put the key in argv.

| Reported metric | MiMo Code | jcode | Z.ai ZCode |
| --- | --- | --- | --- |
| Input, output and cached input | Step totals; adds cache reads and writes to input and reasoning to output | Run usage; input already includes cached input | Run usage; input already includes cached input |
| Reasoning tokens | Yes | Unavailable | Yes |
| Turns | Model steps | Unavailable | Model requests |
| Model | Unavailable | CLI `model` field | Unavailable |
| Gateway charges | Unavailable | Unavailable | Unavailable |

MiMo Code can emit a provider error event and still exit zero. A sustained
429 can result in a timeout with no visible rate-limit message. jcode and
ZCode can report 429 on stderr; ZCode can keep retrying until the trial timeout.

## Not yet supported

- MCP servers (`best_ecosystem` tooling). Claude Code runs with
  `--strict-mcp-config`, so no MCP server is loaded in any mode yet. `agy`
  denies all MCP tools with `mcp(*)`. Copilot disables its built-in MCP
  servers, Kilo runs with `--pure`, Cursor's standard setup passes no MCP
  configuration, Pi runs with `--no-mcp`, Qwen Code with `--bare` (which skips
  MCP servers), and Goose with `--no-profile` plus only the `developer` builtin;
  Vibe runs with its per-trial home and no MCP server configured, mini with a
  generated config that names no MCP server, and Cline with a generated profile
  that configures only the model provider. Trae Agent's generated config
  declares no `mcp_servers`, and Junie and CodeBuddy pass no MCP configuration.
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
- Grok Build's `messages` backend sends `Authorization: Bearer` beside the
  `x-api-key` header the adapter adds, and the pinned build's per-model
  `auth_scheme` does not change that. A gateway that rejects the extra Bearer
  header needs `chat_completions` or `responses` (see above).
- Grok Build's session-title call is billed outside the reported `usage` and is
  pinned to the custom entry rather than removed; the CLI has no documented
  switch that disables it.
- Vibe subscription auth: a Mistral account sign-in is interactive; the adapter
  is API-key only and does not copy a login file.
- Vibe's Anthropic transport drops a tool call that follows a text block in the
  same assistant turn (see above). Chat and Responses are unaffected.
- mini-SWE-agent and Cline subscription auth: neither CLI has a documented
  non-interactive subscription login this adapter can copy; both are API-key
  only.
- Cline's Anthropic provider cannot be created with `cline auth --baseurl` at
  this pin; the adapter writes the profile directly (see above).
- xKCode's xKiro sign-in is the only plan-quota path (a dashboard or
  environment xKiro key is wallet-billed and cannot serve the xKCode-only
  models), and each approval needs a human in a browser:
  `auth login --provider xkiro --no-browser` runs headlessly and prints the
  login code and the approval URL, but nothing completes the approval
  non-interactively. The sign-in key is long-lived, and its store would be
  reusable across fresh containers - the store relocates with
  `XKCODE_DATA_BASE_DIR` and its cipher key is derived only from
  `platform:homedir:username`, not from the host - but both behaviors are
  undocumented, a HOME/user mismatch silently reads as "No providers
  connected", and no xKiro account was available to verify plan billing end
  to end, so the adapter stays endpoint-only (see above). Its 429 retry
  has no knob, so a persistent limit surfaces as the trial timeout; the
  generated provider config is the CLI's only model-selection mechanism, and a
  file with the wrong shape is silently ignored. Reasoning effort is not
  supported for a custom model.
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

Grok Build 1.0.104 was run against the same local mock gateway with a clean
`GROK_HOME`, no `XAI_API_KEY` and no provider egress: all three backends
completed a real tool loop (the CLI's `run_terminal_command` created a file
that was then read back), reported real token usage, and failed cleanly
(exit 1, no fallback) on a 401 and on a connection error. The `messages`
backend was additionally verified to send the added `x-api-key` header. A real
Grok Build account was not available, so its subscription path and the CLI's
own model catalog were not exercised live; the mock gateway has no `/v1/models`
catalog, so the run used the generated `[model.*]` entry only.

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

**Mistral Vibe 3.2.1, mini-SWE-agent 2.4.6 and Cline 3.0.76** were installed on
the host at those exact versions and run through their adapters against one
local mock gateway that serves Chat, Responses and Messages and records every
request's path, headers and body. Each harness completed a real headless tool
loop (write a file, observe the tool result, submit) on all three wires:

| Harness | Wire | Requests | Observed usage (input/output) | Result |
| --- | --- | --- | --- | --- |
| Vibe | Chat | 3 to `/chat/completions` | 360 / 60, 3 steps | file written, `finished` |
| Vibe | Responses | 3 to `/responses` | 360 / 60, 3 steps | file written, `finished` |
| Vibe | Messages | 3 to `/messages` | 360 / 60, 3 steps | file written, `finished` |
| mini | Chat | 2 to `/chat/completions` | 240 / 40, 2 calls | file written, `Submitted` |
| mini | Responses | 2 to `/responses` | 240 / 40, 2 calls | file written, `Submitted` |
| mini | Messages | 2 to `/messages` | 240 / 40, 2 calls | file written, `Submitted` |
| Cline | Chat | 2 to `/chat/completions` | 240 / 40, 2 iterations | file written, `completed` |
| Cline | Responses | 2 to `/responses` | 240 / 40, 2 iterations | file written, `completed` |
| Cline | Messages | 2 to `/messages` | 240 / 40, 2 iterations | file written, `completed` |

The mock's auth-header log stored only a scheme and a hash. Cline's
`providers.json` after each run contained the provider, model and base URL and
no `apiKey`; the key value did not appear in any generated config, adapter log
or result. Vibe's `export.json` summed both model calls' usage, and mini's
trajectory carried each provider response's measured `usage`.

These are mock-gateway runs: they verify the command line, the protocol
routing, the headless tool loop and metric parsing for the pinned builds. They
are not a live `url-shortener-api` trial on a real gateway, and the image-layer
builds were not run here (the Vibe installer recipe and the mini install
commands were executed on the host with writable install roots; the mini
probe is `mini --help`, since the CLI has no `--version`).

**xKCode 2.5.2** was installed on the host at that exact version (npm
`@xkiro/code@2.5.2`, Linux x64) and run through the adapter against the same
local mock gateway, with a per-trial data directory under a fresh parent so no
earlier login was reachable:

- **Login and model selection.** `auth login --api-key-stdin` validated the key
  against `GET /v1/models` (the gateway's log shows the Bearer key) and stored
  it encrypted. A run with the generated `provider_config.json` answered with
  the **selected** model - the gateway log shows the request naming
  `deepseek-v4.1-flash`, the second entry of its `/models` list, not the first.
- **Headless tool loop.** `xkcode --json --mode yolo --disallowed-tools "Agent
  WebFetch Skill mcp__node_repl__js" --cwd <dir> -p <prompt>` wrote `PROBE.txt`
  through its own tool, exited 0, and printed one JSON object. The gateway
  served 780 input (260 cached) per request and the CLI reported 1560 input /
  520 cache read / 240 output / 1800 total over 2 model calls, with a
  `projection.contextWindow` of 200000 - so its `inputTokens` already includes
  the cached input and the adapter does not add it back. The 401 path exited 1
  with an empty stdout and the provider error on stderr; the 429 path was
  still retrying after 150 s with no stdout, and the trial timeout ended it
  with the status and body on stderr (kept as the `xkcode_rate_limit` fixture).
- **Tool trimming.** `--disallowed-tools` removed the subagent, web-search,
  web-fetch and skill tools plus the one builtin MCP tool: the request's tool
  list went from 25 to 21, and no MCP tool reached the model.
- **Docker smoke (outside this environment).** A maintainer's Linux x86-64
  Docker smoke run of the adapter at this pin failed before the first model
  request with a missing `libatomic.so.1`; the image layer now installs
  `libatomic1`, and the layer's generated Dockerfile and skip-probe cover it.
  The rerun is the maintainer's, since no Docker daemon exists in the
  development environment.
- **Sign-in store (subscription investigation; no xKiro account was
  available, so the sign-in was observed, not approved).** The device flow
  starts without a terminal: `auth login --provider xkiro --no-browser`
  printed the login code and the approval URL and polled until killed, while
  plain `auth login --no-browser` in a pipe refuses to start ("No terminal
  for interactive login"). The key store is a flat `credentials.json` of
  `enc:v1:` values, AES-256-GCM keyed by the SHA-256 of
  `zcode-credential-fallback:<platform>:<homedir>:<username>` - a stored mock
  login decrypted with exactly that string and nothing host-specific - so the
  store follows the user profile, not the machine: relocated under
  `XKCODE_DATA_BASE_DIR` it still decrypts under the same HOME, and under a
  different HOME it reads as "No providers connected" with no error. The
  binary honors an undocumented `ZCODE_CREDENTIAL_SECRET` that pins the
  cipher key (verified by decrypting a store written with it); the rebranded
  `XKCODE_CREDENTIAL_SECRET` is ignored. Plan billing remains a documented
  claim, not an exercised one: the sign-in key draws "the same plan allowance
  ... as the API" and the xKCode-only models run only with it.

What this does not cover: Docker image builds (no Docker daemon is available
in the development environment, so the image-layer recipe was checked by
installing the same pinned npm package on the host) and a live
`url-shortener-api` smoke trial (no gateway credentials were available, so no
real account or provider egress was exercised). The wire, the flags and the
output were checked against the pinned CLI itself, not only the docs.
