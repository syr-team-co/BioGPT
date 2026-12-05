# Shared tool-call boundary

Specialist Chat and Task Agent use the same provider capability selection and
argument validation. Project identity does not select a different protocol.

## Native Responses transport

The Codex OAuth adapter supports native function tools. This capability was
verified against the configured login/model with a harmless echo tool; it does
not grant the model shell, file or project execution access. The application
continues to validate, authorize and execute every requested operation.

- Convert the existing tool registry to Responses function definitions.
- Retain output items, phases, call IDs and reasoning items for stateless follow-ups.
- Send actual tool results as `function_call_output` with the original `call_id`.
- Require a completed response before exposing any function call to an executor.
- Do not concatenate commentary and final messages, or execute streaming arguments.
- Reject ambiguous final messages, duplicate call IDs and incomplete responses.
- A completed response containing only progress/reasoning or an empty answer is
  continued at most twice in the same request context. Its complete items and all
  real tool receipts are retained; commentary is never parsed as a command. This
  budget is separate from network retries. Exhaustion is not retried through
  protocol or image fallback and reports only item shapes/counts, not message bodies.
- Disable parallel tool requests; existing backend limits and finish_task checks remain.

Reference: [OpenAI function calling](https://developers.openai.com/api/docs/guides/function-calling)
and [Responses migration](https://developers.openai.com/api/docs/guides/migrate-to-responses).
Official public API documentation alone does not establish OAuth availability;
the configured OAuth route was tested separately.

## JSON compatibility transport

Only clients without native support use JSON-in-text. Both loops require one
complete tool/args or final object. They reject duplicate keys, ambiguous trailing
text, extracted commands inside prose, unknown tools and schema-invalid arguments.
Invalid arguments are never replaced by executable defaults.

One bounded format repair contains the invalid reply as quoted, untrusted data
plus the exact error. Existing receipts and the original goal remain in context;
unexecuted candidate commands are not added as completed assistant/tool history.
Raw repair text is sent only to the same model and is not persisted as a diagnostic.
Persisted protocol diagnostics contain hashes, sizes, reasons and item shapes.

Repeated call IDs reuse existing receipts, never repeat side effects. A changed
payload under an already executed call ID is rejected. Domain-level idempotency,
input validation, Run confirmation, sandboxing and File Service publication remain
in force. Network or format failures do not silently downgrade native transport.

Historical query aliases remain callable by compatibility backend APIs, but new
model calls must use the current advertised tool catalog.
