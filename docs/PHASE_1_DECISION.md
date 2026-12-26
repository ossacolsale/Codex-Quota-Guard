# Codex Quota Guard — Phase 1 decision

**Phase 1.1 verdict: CONDITIONAL GO for Linux quota monitoring and the tested VS Code gates. Phase 2 remains on hold.** The installed runtime returned both quota windows for the intended account. The installed extension enforced the tested gates using a synthetic provider, with auxiliary title generation outside the prompt gate. External interruption of a live IDE turn remains unavailable on the evaluated path.

[Technical findings](TECHNICAL_FEASIBILITY.md) · [Capability matrix](CAPABILITY_MATRIX.md) · [Test report](FEASIBILITY_TEST_REPORT.md)

## Recommended architecture

Use synchronous native hooks for new user input and covered tools, with an on-demand shared cache and a short-lived official App Server child over stdio. Qualify the VS Code path before offering it. Where the required trust and failure semantics are unsupported or unverified, limit the product claim to monitoring or advisory behavior.

1. Bind a private cache to an explicitly selected and verifiable account/workspace context. Use a user-controlled reader profile separate from the live IDE, with one bounded Guard refresh at a time. The upstream commit lock does not serialize credential exchanges between processes. Start the official child only when required and persist the minimum validated window data.
2. On credible threshold or unknown-state decisions, return explicit event-specific denial at supported gates. Use passive context or UI messages where a gate is unavailable. Use `Stop` only at the normal completion boundary and `continue: false` to suppress hook-driven continuation. Prefer a version and surface where failure itself can be handled conservatively. A guard process crash in the installed CLI 0.172.0 can leave the operation ungated.
3. Record the observed enforcement level in a minimal checkpoint. Require a fresh approved quota observation and user action before resumption. Leave active-turn cancellation to the owning UI in the VS Code configuration evaluated here.

## Alternatives considered

| Alternative | Decision |
|---|---|
| Quota subprocess on every hook | Technically plausible but startup, auth and request overhead would multiply with tool frequency and concurrent sessions. Use a short-lived reader behind a shared cache. |
| Persistent poller, custom socket or public WebSocket | Adds a lifecycle, IPC and access-control burden. The quota design needs neither a listener nor a background service. An independent server also cannot control IDE-owned turns. |
| Notification-only monitoring | A separate idle server has no demonstrated feed from the editor's active thread. Owner-connection updates may be a later optimization. |
| Custom App Server client owns the whole turn | Provides a legitimate control surface for a different client. It replaces the existing IDE workflow and expands scope. |
| Passive monitoring only | Useful as a reduced product if live hook enforcement fails qualification. It cannot meet graceful suspension goals by itself. |
| Private endpoints, credential access, transcript or IDE-store scraping, process termination | Rejected under the applicable repository policies. |

## Before Phase 2

- **Approve the product boundary.** Decide whether gating the main prompt and supported tools is sufficient while title generation, in-flight inference and other uncovered paths remain possible. A requirement for automatic confirmed interruption in the installed VS Code extension is **NO-GO** on current evidence.
- **Qualify the remaining gates.** Keep the reader profile separate, establish cache freshness and account-change handling, and qualify hook timeout and malformed-output behavior before promising conservative failure handling. Complete implementation-dependent V4 checks and independent signer verification before release. [V1–V4](FEASIBILITY_TEST_REPORT.md#validation-results-and-remaining-work)
- **Accept the residual limits explicitly.** Concurrent sessions and delayed telemetry can exhaust quota between observations. Unsupported tool paths, active inference, and already-running subagents can continue. Stock CLI 0.172.0 lacks the reviewed per-hook failure-blocking option. The alpha IDE runtime requires qualification before relying on its source-level support.

The [production acceptance criteria](../THREAT_MODEL.md#14-acceptance-criteria-for-implementation) remain in force. Phase 1 does not authorize implementation, installation, or release.
