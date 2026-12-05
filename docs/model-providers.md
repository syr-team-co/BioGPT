# Model providers

Settings separates three concerns, inspired by OpenClaw's provider/model design:

1. **Provider definition**: protocol, endpoint, and suggested models.
2. **Credential profile**: a write-only API key, an environment variable reference,
   the existing Codex OAuth auth-file reference, or a Claude Code native
   configuration-directory reference.
3. **Default model**: an explicit provider-profile ID and model ID for the shared
   `worker` route. Authentication and verification never change this selection.

## Supported initial set

| Preset | Transport | Authentication |
| --- | --- | --- |
| OpenAI Codex | Existing Codex Responses adapter | Existing official OAuth flow |
| OpenAI | OpenAI-compatible Chat Completions | API key |
| OpenRouter | OpenAI-compatible Chat Completions | API key |
| DeepSeek | OpenAI-compatible Chat Completions | API key |
| Claude | Native Anthropic Messages | Anthropic API key |
| Claude Code | Official unmodified CLI, tool-free JSON transport | CLI-owned account login |
| SiliconFlow, Alibaba Cloud Bailian, Zhipu GLM, Moonshot Kimi | OpenAI-compatible Chat Completions, endpoint pre-filled | API key |
| Custom | Configurable OpenAI-compatible Chat Completions; Base URL required | API key |

An OpenAI-compatible connection must name its endpoint. With a blank Base URL the
OpenAI SDK would fall back to `api.openai.com` and send another provider's key
there, so discovery, the probe and verify-and-save refuse such a draft before any
request (`error_code: base_url_required`); the Add model dialog keeps the Base URL
field visible. Only a connection explicitly declared as OpenAI may rely on the default.

### Probe results (verified 2026-12-04 against nine providers)

A refusal is classified instead of being reported as an authentication failure:
`invalid_key` (401), `insufficient_credit` (402, or 403/429 mentioning quota or
balance), `rate_limited` (429), `model_unavailable` (403/404 for a model that is not
enabled, purchased or still offered), `provider_error` (5xx) and `network`. The
result carries a plain-language `hint`. `authentication` is `failed` only for a
rejected key. The image check waits and retries when it is rate-limited (low-tier
accounts allow a few requests per minute) and is `not_tested`, not `failed`, when it
could not run. "Also test image input" is on by default for a new model because
Task Studio and figure review need it; a text-only model can still be saved and is
shown with "Image test failed".

Existing Azure configurations continue to work via advanced connection settings.
Model suggestions are editable and do not guarantee account access. Claude
subscription tokens are **not** imported as API keys. Claude Code is a separate
provider profile; it never silently falls back to API-key authentication/billing.

### Codex model catalog (reviewed 2026-10-30)

New installations default to `gpt-6.1-sol`. The ChatGPT-login picker suggests
`gpt-6.1-sol`, `gpt-6-astra`, `gpt-6.1-terra`, `gpt-6-luna`, and `gpt-6-sol`;
each still requires account-specific verification. Known retired models
(`gpt-5.5`, `gpt-5.4`, `gpt-5.4-mini`, `gpt-5.3-codex-spark`) are filtered out,
including when an old local CLI cache lists them. An existing retired selection
is displayed with a warning, and calls fail with an actionable message instead
of silently changing the model. Unknown custom IDs remain editable/testable.

This restriction belongs only to Codex ChatGPT-login transport, not API-key
discovery. In particular, GPT-5.5 remains available via the OpenAI API subject to
account access. Updating the catalog does not rewrite saved defaults or frozen
Run bindings; an existing deployment switches only through an explicit Settings
save after verification. No project content is sent by the synthetic probe.

Source: [OpenAI model availability and retirement notice](https://learn.chatgpt.com/docs/models#gp-t-55-retirement).

## Claude Code login

Add **Claude Code login** in Settings. Select **Sign in with Claude Code**, open
the official URL and complete account login. On Docker/remote hosts, paste the
authorization code from the official page into **Complete sign-in** if needed.
The code goes to `claude auth login` stdin only; it is not stored. **Check login**
calls `claude auth status`, exposing only allowlisted public status fields.
Login, credential refresh and logout remain owned by the official executable.
No credential files are read, imported into our secret store or forwarded to APIs.

**Refresh catalog** requests the native CLI initialization menu without sending
a prompt or generating an inference. Account/model access still requires
**Verify model**. Model aliases or exact native IDs can be entered manually.
Then **Use this model** and **Save** explicitly select the shared default.

Backend and runner images install the same pinned official native binary after
checking Anthropic's release-manifest checksum. The default configuration is
`instance/claude-code`, persisted by the existing instance volume and shared by
backend and runner. Do not expose that directory via File Manager or Git. On
non-Docker deployments install the official CLI on both service hosts and share
the configuration directory, or log in on each host. A custom executable path
is a single executable, not a shell command. Logout affects profiles sharing
the same CLI directory. Do not share this single-user deployment across users.

Each completion runs in an isolated temporary directory with **all native tools
disabled**, no discovered MCP, no hooks, slash commands or Chrome, and no CLI
session persistence. BioGPT supplies its own authoritative context/history and
executes returned JSON Tool Calls through existing Runtime/File Service. This
intentionally does not clone OpenClaw's warm autonomous CLI harness. Subscription
tokens are never imported. API/cloud credential environment variables are not inherited;
`--bare` is not used because it disables subscription login. Cancel/Pause kills
the waiting model subprocess, while BioGPT's existing Run receipts are retained.

## User flow

Add a provider, enter its credentials, choose a test model, and **Verify model**.
The test makes a small completion and a harmless `probe_echo` tool/result round
trip. It never executes a real file, shell, or project tool. Image recognition
is an optional separate probe. Model catalog discovery is not verification.

Select **Use this model**, then **Save**, or explicitly edit Default model and
save. The saved default is used by subsequent Specialist Chat/Manage requests
and newly launched Task Agents. Existing profiles and the current default are
not replaced on upgrade. API keys are resolved from `instance/app_secrets.json`
or the configured environment; API responses only expose configured/masked
status. Keys are never stored in the project map or Run model bindings.

## Run stability

At launch Runtime snapshots the non-secret provider/model selection into private
Session transport and the HiRes execution record. Task Agent requests and output
review use the same binding. Pause/Continue retains it. Changing the default
does not change a running agent's provider or model. Rotating credentials for
the same profile remains possible; removing them stops requests rather than
silently switching vendors. Legacy Runs without bindings retain their existing
behavior. A new Run takes the default available at its launch.

Provider-native tool calls use the existing tool loop. Codex uses its existing
JSON tool protocol. Claude Code uses that same host-owned JSON loop. Verification checks the same transport used by Chat; a
JSON-only response is not counted as native tool support. The execution loop's
existing protocol repair/fallback is not a provider/model fallback.
DeepSeek's private reasoning metadata is retained for tool round trips, not
rendered in Chat or Tool Calls.

No automatic model failover, dozens of providers, per-Specialist overrides,
Claude subscription token reuse, or provider-owned agent loop is introduced.

References: [OpenClaw providers](https://docs.openclaw.ai/concepts/model-providers),
[OpenRouter quickstart](https://openrouter.ai/docs/quickstart),
[DeepSeek tool calls](https://api-docs.deepseek.com/guides/tool_calls/),
[Anthropic authentication](https://platform.claude.com/docs/en/manage-claude/authentication),
[OpenClaw Claude Code integration](https://docs.openclaw.ai/providers/anthropic),
[Claude Code CLI reference](https://code.claude.com/docs/en/cli-reference),
[Claude Code credential rules](https://code.claude.com/docs/en/legal-and-compliance#authentication-and-credential-use).
