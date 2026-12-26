# Codex Quota Guard — Capability matrix

Evidence labels: **D** documented by OpenAI, **S** source-verified in the pinned runtime or installed extension bundle, **R** runtime-tested on an isolated process, **U** unsupported on the evaluated path, **?** unresolved for the intended deployment. An **R** applies only to the behavior named. The version and host inventory is in [technical feasibility](TECHNICAL_FEASIBILITY.md#versions-and-environment).

## Surface comparison

| Capability | CLI 0.172.0 | VS Code 26.1123.101703 with bundled 0.173.0-alpha.4.1 |
|---|---|---|
| Separate stdio App Server | **D/S/R** initialization, generated schema and unauthenticated RPC path | **D/S/R** same probe on the bundled binary, plus two simultaneous unauthenticated children in one disposable profile. **S** extension starts its own child using stdio. |
| Read five-hour and weekly windows | **D/S** both representable. **?** authenticated read on the standalone CLI. | **R** the installed bundle in a separate authenticated App Server returned both windows and an identified `codex` bucket for the selected account. |
| Shared-profile auth refresh | **?** contention and account switching remain untested. | **R** two concurrent reads returned equal identities and snapshots in a dedicated profile. **S** the refresh exchange precedes the credential commit lock. **?** production profile sharing, contention during refresh and account switches. |
| `account/rateLimits/updated` | **D/S** associated-connection event. **?** receipt and timing at runtime | **S** owned client sees the protocol message path. **U** as a supported external subscription to this extension child. |
| Hook discovery and review | **D/S/R** `hooks/list` exposed in isolated runtime. **D/S** `/hooks` configured-hook review. | **R** native review using the bundled CLI, then hook execution in the editor sharing the disposable profile. **?** an editor-only trust workflow. |
| Hook failure policy | **S/U** no per-handler `onFailure: "block"` in this version. Explicit valid denial can still block supported operations. [CLI hook configuration][cli-config] | **R** synchronous `PreToolUse` exit code 1 blocked a mock-driven tool invocation in the isolated editor. **?** timeouts and malformed output. Trust-skipped or absent hooks remain outside that guarantee. [Bundle hook configuration][bundle-config] |
| `turn/steer` | **D/S/R** owner API and rejection of an unknown thread. User input injection, with no cancellation contract. | **S** IDE-owned request path. **R** isolated bundled binary rejects unknown thread. **U** supported external access to the observed stdio-owned session. |
| `turn/interrupt` | **D/S/R** owner API and rejection of an unknown thread. **?** positive cancellation test. | **S** IDE-owned request path. **U** as external Guard control of that session. User interruption through the owning interface remains available by design. |

## Native hook events

The event set was present in the generated schemas for both runtimes (**R**, schema only). The table marks runtime-tested editor cases individually. Other hooks remain **D/S** on reviewed core paths and **?** in the editor. These rows describe synchronous command hooks unless indicated. [Official hooks][hooks] · [Pinned CLI tests][cli-tests] · [Pinned bundle tests][bundle-tests] · [Editor assertions](FEASIBILITY_TEST_REPORT.md#editor-assertions)

See the [Phase 5.1 status table](FEASIBILITY_TEST_REPORT.md#phase-51-follow-up) for the current editor qualification and its prerequisites.
The [local native-runtime smoke test](FEASIBILITY_TEST_REPORT.md#local-native-runtime-smoke-test) separately verified prompt denial, MCP denial and delivery of warning and stop context after a successful read-only MCP tool result through the bundled runtime's CLI entry point.

| Event | Decision boundary | Coverage and limits |
|---|---|---|
| `SessionStart` | Context or stop at the session-entry boundary | Applies when the runtime dispatches a root start, including supported compact continuations. It does not fire before every request. |
| `UserPromptSubmit` | Prompt block or model context | **R** developer context reached the mock and denial prevented the main request. An auxiliary editor title request still reached the mock. |
| `PreToolUse` | Tool block or model context | **R** explicit deny and failure policy prevented a mock-driven `apply_patch` marker. Use an event-specific deny for covered handlers. |
| `PermissionRequest` | Approval-path deny | Applies when an approval request is produced. It cannot cover automatically allowed tools. The Guard would use denial only. |
| `PostToolUse` | Feedback or result replacement after tool execution | A command may already have side effects. Result replacement can still lead to another model step. This is neither a pre-execution block nor confirmation that a turn stopped. |
| `PreModelRequest`, `PostModelRequest` | Observation | Command hooks can observe supported attempts and retries. They cannot veto inference. |
| `PreCompact`, `PostCompact` | Stop at the compaction boundary | A pre-hook can prevent covered compaction. A post-hook acts after compaction and cannot undo it. Neither is a general inference gate. |
| `SubagentStart` | Advisory context | Ordinary spawned children can receive developer context. `continue: false` does not stop child startup. |
| `SubagentStop`, `Stop` | End-of-turn continuation control | **R** root `Stop` suppressed continuation requested by another trusted hook. `SubagentStop` has the documented precedence rule, with child behavior untested. Internal children can skip lifecycle hooks. |
| `SessionEnd`, `Interrupt` | Root lifecycle observation | Cleanup or reporting only. `Interrupt` observes an active root interruption triggered elsewhere. |

### Tool coverage

| Operation | Pre-tool interception | Post-tool observation |
|---|---|---|
| Model-requested shell and unified exec start | Yes, matches `Bash` | Yes, when a supported result is available |
| Unified exec `write_stdin` | No fresh pre-tool check for input or polling | A completion poll can emit the original command's result event |
| `apply_patch` | Yes, with `apply_patch`, `Edit`, or `Write` matcher names | Yes, on the covered result path |
| Local MCP and ordinary local function tools | Yes, when the runtime exposes a hook payload, including covered Code Mode calls | Yes, when the runtime returns the covered successful payload |
| Covered native `spawn_agent` tool | Yes, including the `Agent` matcher alias | Subject to a covered result. Denial prevents only that spawn call. |
| Hosted tools, specialized opt-outs, work outside the agent tool router | No general hook path, including hosted WebSearch | No general observation or rollback guarantee |

Built-in approvals, hooks, and agent tool dispatch are different boundaries. Async hook results cannot block the operation that triggered them. Never treat a tool denial, a warning, or a terminal `completed` status as an interrupted turn. [Tool coverage][coverage] · [Tool registry][tool-registry] · [Unified exec polling][stdin] · [Model observer][model-observer]

[hooks]: https://developers.openai.com/codex/hooks
[coverage]: https://developers.openai.com/codex/hooks#tool-coverage
[cli-tests]: https://github.com/openai/codex/blob/3d86e43b075adeba2193ec5c22ac92f55afd82e6/codex-rs/core/tests/suite/hooks.rs
[bundle-tests]: https://github.com/openai/codex/blob/3bfb8fc4d7cc324c5b7cbe30557317ba59fdfbd9/codex-rs/core/tests/suite/hooks.rs
[cli-config]: https://github.com/openai/codex/blob/3d86e43b075adeba2193ec5c22ac92f55afd82e6/codex-rs/protocol/src/hooks.rs
[bundle-config]: https://github.com/openai/codex/blob/3bfb8fc4d7cc324c5b7cbe30557317ba59fdfbd9/codex-rs/protocol/src/hooks.rs#L150
[tool-registry]: https://github.com/openai/codex/blob/3bfb8fc4d7cc324c5b7cbe30557317ba59fdfbd9/codex-rs/core/src/tools/registry.rs#L927
[stdin]: https://github.com/openai/codex/blob/3bfb8fc4d7cc324c5b7cbe30557317ba59fdfbd9/codex-rs/core/src/tools/handlers/unified_exec/write_stdin.rs#L141
[model-observer]: https://github.com/openai/codex/blob/3bfb8fc4d7cc324c5b7cbe30557317ba59fdfbd9/codex-rs/hooks/src/events/model_request.rs#L273

## Phase 6 compatibility

| Version or surface | Verified | Outstanding |
|---|---|---|
| Standalone CLI `0.172.0` | Historical schema and diagnostic evidence above. | No initial enforcement claim. |
| VS Code extension `26.1123.101703`, bundled `0.173.0-alpha.4.1` | Phase 1.1 isolated editor assertions above. The reader retains the earlier wire variant. | Deployment provenance and full fault coverage. |
| Bundled `0.174.0-alpha.17`, CLI entry point | **R** Prompt denial, persistence, manual recovery, local MCP denial and active-work context with a successful read-only MCP route. A separate **R** authenticated stdio exchange verified both windows. The Phase 6 reader implements the same protocol with synthetic regression evidence. | Additional tool paths and fault cases. |
| VS Code 1.148.0 with extension `26.1201.41126`, bundled `0.174.0-alpha.17` | Phase 6 preflight recognizes this exact tuple. The launcher and management lifecycle were tested offline. | **?** Editor delivery, native trust, fault and tool qualification in the [isolated VM](FEASIBILITY_TEST_REPORT.md#isolated-vm-procedure-for-editor-qualification). Production remains unarmed. |

## Phase 7 terminal and patch qualification

| Route | Phase 7 evidence | Limit |
|---|---|---|
| Shell and new unified exec, matcher `Bash` | **R** for direct `exec_command` allow and deny on VS Code with `0.176.0-alpha.10`. | Other shell entry points were not exercised. |
| `apply_patch` | **R** for freeform `apply_patch` allow and deny on VS Code with `0.176.0-alpha.10`. | The `0.174.0-alpha.17` CLI smoke test did not advertise this route. |
| `write_stdin`, existing processes and hosted tools | Transport and source review. | Polling or sending input to an existing unified-exec session has no new pre-tool gate. Existing processes and hosted tools remain outside the candidate enforcement scope. |

[Official tool coverage](https://learn.chatgpt.com/docs/hooks#tool-coverage) · [Pinned unified-exec source](https://github.com/openai/codex/blob/rust-v0.174.0-alpha.17/codex-rs/core/src/tools/handlers/unified_exec/write_stdin.rs) · [Phase 7 evidence](FEASIBILITY_TEST_REPORT.md#phase-7-security-and-integration)

For the Phase 7.1 local pair, VS Code `1.148.0`, extension `26.1204.51411` and bundled runtime `0.176.0-alpha.10`, **R** covers `UserPromptSubmit` denial, post-tool stop advisory delivery, warning delivery and deduplication across two sequential patches, `Stop` suppression, latch persistence across hook processes and explicit recovery. The fault test confirmed that timeout, malformed output and exit status 1 blocked the synthetic command. Empty stdout with exit status 0 allowed it. [Phase 7.1 editor evidence](FEASIBILITY_TEST_REPORT.md#editor-suite-results)

For `0.176.0-alpha.10` in the dedicated reader profile, **R** covers one authenticated production-reader exchange with consistent user identity and both `codex` windows. The separate reader process used the signed bundled binary. Production deployment remains unapproved. [Authenticated reader evidence](FEASIBILITY_TEST_REPORT.md#authenticated-reader-follow-up)
