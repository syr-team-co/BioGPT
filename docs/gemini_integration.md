# Gemini API integration

Settings → AI Models → Add model → **Google Gemini API** accepts Google AI
Studio API keys. The default Base URL is
`https://generativelanguage.googleapis.com/v1beta/openai/`. Select a model from
the live catalog or enter its exact ID. Catalog entries are not proof of access.

Verify and save checks a text reply plus **two sequential native function-call
rounds**. Image input is optional and verified separately. Saving does not switch
the default; **Set as default** applies to Specialist Chat, Manage and new Runs.
Active Runs keep their frozen provider/model binding. Never share API keys in
project files, chat or source control. `GEMINI_API_KEY` is an optional credential
source; keys entered in Settings use the existing backend secret store.

The Gemini adapter reuses BioGPT's proxy, cancellable requests, tool validation,
Runtime and File Service. It preserves opaque Google `extra_content`, including
`google.thought_signature`, on both messages and function calls. Streaming
metadata is merged per call without concatenating signatures or displaying them
in chat/tool summaries. Ambiguous signatures are rejected before executing tools.
No fake signatures, skipped validators, model fallback or provider-owned tools
are introduced. Explicit temperature/thinking settings are preserved; otherwise
the selected model's defaults apply.

Existing custom OpenAI-compatible connections pointing at the official Google
endpoint also use this adapter without rewriting saved settings. Other custom
gateways can select the Gemini protocol explicitly.

This is **API-key access, not Gemini CLI/OAuth**. Google's compatibility endpoint
does not expose Codex/Claude CLI resume IDs. BioGPT carries conversation/tool
history within its existing loop and keeps its normal Pause/Continue/Resume Run
semantics; it does not claim a provider-side resumable CLI session.

Regression tests use the real installed OpenAI SDK against synthetic HTTP/SSE
responses, via `tests/test_gemini_sdk_integration.py`. No paid provider calls or
project data are used. A real AI Studio key must still pass verification on the
target deployment; quota, model access and regional/network restrictions remain
Google/account-specific.

References: [Google compatibility API](https://ai.google.dev/gemini-api/docs/openai),
[thought signatures](https://ai.google.dev/gemini-api/docs/generate-content/thought-signatures).
