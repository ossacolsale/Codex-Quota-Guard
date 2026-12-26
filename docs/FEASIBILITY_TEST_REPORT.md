# Codex Quota Guard — Feasibility and runtime qualification

Phase 1 and 1.1 evidence was collected on 2026-12-03. See the [version and host inventory](TECHNICAL_FEASIBILITY.md#versions-and-environment) for exact versions and source references.

## Executed checks

| ID | Method | Result | Evidence boundary |
|---|---|---|---|
| E1 | Read OS, editor and extension package metadata. Compare bundle digests and inspect local executable identity. Run native version commands. | VS Code, extension packages, bundled runtime and CLI identified. The two bundled native binaries have identical SHA-256. | Host inventory. Local hashes are fingerprints, with independent provenance verification outstanding. |
| E2 | Inspect the installed extension launcher and notification handlers. Review the two tagged upstream sources and relevant upstream test cases. | Extension code starts the stdio App Server and handles hook-run events. Upstream code establishes covered branches, auth delegation, rate-limit update origin, thread ownership and version-specific hook failure handling. | Source review. Upstream integration tests were read and were not executed here. |
| E3 | Generate JSON Schema with each installed native executable in a temporary directory. | Both bundled copies and the standalone binary expose the expected read, update, steer, interrupt and hook discovery schemas. Quota window fields match. All three expose the same 14 hook event names. | Runtime-generated schema evidence. No claim about which hooks a live thread dispatches. |
| E4 | Start a separate stdio App Server for each of the three binaries. Use synthetic client metadata and an empty temporary Codex profile. | Each initialized. `account/rateLimits/read` rejected the request with `-32600` and an authentication-required reason. `hooks/list` returned a list for the isolated directory. | No real account data was queried. Discovery alone does not test trust or execution. |
| E5 | Send `turn/steer` and `turn/interrupt` to each isolated App Server with a newly generated UUID for an absent thread and turn. | Both rejected the unknown thread with `-32600` on all three binaries. | Negative test. Source review establishes lookup scope. No positive interruption or live IDE attachment test. |

The probe used Python's standard library, a minimal child environment, temporary Codex and XDG directories, and ordinary sandbox restrictions. It passed only a synthetic identifier to turn RPCs. It never issued `thread/start` or `turn/start`, provided no credentials, and did not connect to the editor process or use a hook configuration. It installed no software and made no global configuration changes.

Reproduce E3–E5 with the absolute path to a reviewed native Codex binary:

```sh
python3 experiments/phase1/probe_app_server.py /absolute/path/to/codex
```

[Diagnostic source](../experiments/phase1/probe_app_server.py)

## Phase 1.1 independent checks

| ID | Executed check and sanitized result | Evidence boundary |
|---|---|---|
| E6 | Ran three pairs of bundled stdio App Servers. Each pair shared one fresh, empty temporary profile and issued two simultaneous `account/rateLimits/read` RPCs with `excludeResetCreditDetails: true`, one per server. All six returned the expected authentication-required error. Local request-to-reply times were 0.63–0.98 ms. | Runtime evidence for concurrent credential-free request handling. The times exclude startup and backend I/O. They cannot establish authenticated latency, safe refresh contention or freshness. |
| E7 | Reviewed the pinned authentication code. An OS file lock guards credential commit and the code rejects stale generations before saving. The network refresh exchange precedes that commit lock. | Source evidence for a remaining race window across processes. No refresh was forced or observed. [Refresh and persist](https://github.com/openai/codex/blob/3bfb8fc4d7cc324c5b7cbe30557317ba59fdfbd9/codex-rs/login/src/auth/manager.rs#L3758) |
| E8 | Verified a proposed V3 test prerequisite in an ephemeral Linux network namespace. The normal sandbox denied sockets and namespace creation. An approved host preflight could enable private loopback using namespace-local capabilities. A test process without ambient capabilities connected on loopback. Only `lo` and no external routes were present. | Network primitive tested. VS Code, the mock provider and hook fixtures were outside this check. |
| E9 | Compared both installed ELF64 binaries to the public release's Sigstore bundle. SHA-256 matched the Rekor entry, and OpenSSL verified both detached signatures against the included certificate. The certificate declares the OpenAI Codex release workflow URI for the pinned tag. The executable resolves through group-writable extension directories. | Partial artifact provenance. The Fulcio trust chain, Rekor timestamp and inclusion, and the extension package itself were not independently verified. [Public release signature](https://github.com/openai/codex/releases/download/rust-v0.173.0-alpha.4.1/codex-x86_64-unknown-linux-musl.sigstore) |
| E10 | Created a mode-0700 directory and published a mode-0600 synthetic file using a same-directory replacement on Linux. | A local filesystem primitive. Lock contention, durable publication and recovery remain implementation-dependent. |

## Validation results and remaining work

| ID | Procedure, permissions and remaining evidence |
|---|---|
| V1 | **Passed on the intended account selected by the maintainer.** A single bundled App Server child initialized in 151 ms and answered `account/rateLimits/read` in 1,091 ms. The multi-bucket map identified `codex` and contained no additional bucket. The primary and secondary durations were 300 and 10,080 minutes. Both had integer consumed percentages in range and integer reset timestamps. Account identity and the ordinary-usage boolean were present. |
| V2 | **Passed for two simultaneous reads on one dedicated profile.** Both returned the same reported account identity and equal `codex` snapshots. Startup took 89 and 88 ms and the RPCs took 512 and 443 ms. The comparisons ran in memory. Refresh was neither forced nor instrumented. Shared access to the production IDE profile, account switching and backend freshness remain unverified. |
| V3 | **Passed for the five tested cases in the installed editor.** The pinned extension started its bundled runtime in a separate editor and workspace. The editor and its Codex child had only loopback and no external IPv4 or IPv6 routes. The untrusted baseline reached the mock without a hook marker. The maintainer approved four definitions through the bundled CLI. A separate `hooks/list` confirmed all four were enabled and trusted. During the explicitly authorized V3-b follow-up, the assistant approved only the revised fixture definitions through that same native menu. See the [editor assertions](#editor-assertions). |
| V4 | **Preliminary assessment complete.** The [runtime design prerequisites](TECHNICAL_FEASIBILITY.md#runtime-design-questions) apply. Defer implementation-dependent crash, permission, concurrency, recovery, and configuration tests. Complete independent signer and release verification before relying on provenance. |

V1 and V2 were individually authorized. The maintainer used the official login in a new private profile. Each child used stdio, a 10-second response deadline and `excludeResetCreditDetails: true`, with Reserve left disabled. The probe sent only initialization and quota read messages. Source review confirms that the quota handler is a backend usage read, with no inference. No token, account identifier, raw percentage, reset timestamp, or raw response was retained in the report. [Phase 1 decision](PHASE_1_DECISION.md)

### Editor assertions

| Assertion | Sanitized observation in the authorized mock run |
|---|---|
| `UserPromptSubmit` block | The trusted hook recorded its deny branch and the mock received no main request for the denied prompt. The editor still sent an auxiliary thread-title request to the mock. |
| `UserPromptSubmit` context | Trusted command hook executed. The synthetic context marker arrived in a developer message in the mock’s main request. |
| `PreToolUse` denial | The mock proposed a harmless `apply_patch` marker. The trusted hook denied it, the tool router reported the explicit denial, the follow-up payload carried the denial feedback, and the marker file was absent. |
| `onFailure: "block"` | The trusted synchronous `PreToolUse` fixture exited with code 1. The tool router reported failure-policy blocking and the separate marker file was absent. Timeout and malformed-output behavior remain untested. |
| `Stop` precedence | Two trusted handlers ran on the same mock answer. The first requested continuation and the second returned `continue: false`. There was one main mock request and no continuation request for this case. This was an end-of-turn check. |

The fixture's six response branches also passed direct synthetic checks. Earlier GUI attempts with an inactive mock, a concatenated draft, or an exact-match hook that emitted no branch marker were excluded. A sandbox review rejected a retry while the mock was unavailable. The verified run checked the owned mock listener and private network namespace before proceeding. All test inference traffic used the mock endpoint. No live session was interrupted, and the editor's production settings stayed outside the fixture.

## Phase 4 follow-up procedures

The [offline Phase 4 tests](ARCHITECTURE.md#implementation-milestones-and-entry-checks) do not extend the native editor evidence above. Each procedure below requires separate explicit maintainer approval before execution.

### Authenticated identity qualification

1. Review the exact pinned native runtime and confirm that the user signed in through the official flow in a dedicated, idle profile. Approve access to that profile and the runtime's network connection to the official account service. The runtime may perform its normal auth refresh and update its own profile.
2. With the profile lock held, run one short-lived stdio exchange using the [RPC allowlist and deadlines](ARCHITECTURE.md#runtime-identity-and-rpc). Confirm startup auth mode and routing readiness, account type and consistent user IDs before and after the quota read, the quota account match, the ordinary-use boolean and the two expected windows. Retain only pass/fail fields, clocks, bucket and window durations. Compare any account identifiers in memory. Keep persistent pseudonymous enrollment outside the experiment unless separately approved.
3. Use a second approved attempt only if needed to qualify rejection across a deliberate user-driven account or billing-workspace switch in the dedicated profile. Leave dependent sessions idle. Stop on ambiguous routing, failure to terminate the owned reader, or unexpected traffic. The procedure does not read credentials or request inference.

### Isolated VS Code hook integration

1. Approve opening the pinned editor and extension in disposable user-data, Codex and workspace directories, temporary hook definitions and native trust, and loopback access to the recovered [mock provider](../experiments/phase1/fixtures/README.md). Verify loopback-only connectivity before any editor work, including IPv6, and abort if isolation or artifact identity cannot be established. Use synthetic quota transitions and generated prompts. Writes stay in the disposable directories.
2. Replay the five editor assertions above and record auxiliary title calls separately. Add a covered tool result on a fresh synthetic suspension and observe the fixed `PostToolUse` context and intact tool result in the next natural mock request. Compare repeated results in the same turn and a new turn. Check that the adapter and `Stop` do not start an extra mock request merely to deliver the advisory.
3. On each claimed event and covered tool route, compare native outcomes for timeout, malformed or empty output, missing executable, untrusted or disabled definition and forced termination of the owned fixture. Recheck advisory and denial separately. Retain only sanitized response classifications and request counts. Close the isolated editor and remove only the temporary artifacts created for this experiment.

## Phase 5 qualification

The local preflight matched VS Code 1.148.0 (Snap 282), extension 26.1123.101703 and the bundled native digest in the inventory. Independent signer and package verification remains a deployment gate. The approved VS Code test stopped before launch. The safety review rejected the proposal to share the authenticated desktop and bind the host root read-only. A follow-up succeeded with minimal mounts, zero effective and bounding capabilities, no external IPv4 or IPv6 routes and a healthy loopback mock. At that point the host had no virtual display backend for the isolated editor. See the [Phase 5.1 follow-up](#phase-51-follow-up) for the later display and startup checks.

The maintainer approved the identity procedure and creation of a new dedicated profile. The official status probe in a read-only, network-isolated environment did not confirm sign-in. The authenticated exchange and its measurements remain pending. A synthetic peer exercised the diagnostic's complete message order, readiness and quota validation, and sanitized report projection. This extends the offline protocol tests only. Phase 1.1 remains the authenticated evidence for the shorter quota-only exchange.

The [offline benchmark](../experiments/phase5/benchmark_offline.py) launched 63 fresh Python hook processes against private temporary state and a synthetic local reader on Linux with Python 3.14.4. Each group exercised 10 hits one simulated second before its TTL and 11 reads at startup or exact expiry. No read occurred on a hit. Default thresholds selected 30, 15 and 8 seconds for 25%, 80% and 85% usage, respectively.

| TTL | Cache-hit median / p95 | Synthetic refresh median / p95 |
|---|---:|---:|
| 30 s | 114.2 / 114.4 ms | 114.3 / 139.8 ms |
| 15 s | 114.4 / 147.3 ms | 114.3 / 140.0 ms |
| 8 s | 114.3 / 115.1 ms | 114.4 / 139.5 ms |

These are elapsed subprocess times including Python startup, adapter evaluation and local state I/O. They exclude editor dispatch and authenticated network latency. The regressions separately exercise persistent latch and checkpoint, manual recovery, malformed hook input, warnings during active work, and turn-marker exhaustion. The mock records only synthetic event classifications and request counts.

The pinned local tool dispatcher records `PostToolUse` context after a covered successful result. Feedback and replacement use distinct branches, which the adapter leaves unset. This is source evidence for preserving the tool result. The public hook documentation lists terminal commands, `apply_patch`, local MCP and covered `spawn_agent` routes. Phase 1.1 remains the editor evidence for `apply_patch` and the handler exit-1 case. Terminal, local MCP and agent spawning require their own positive and negative editor observations before their coverage can be claimed. Hosted tools, writes through an already-running exec transport and already-active children remain outside the gate. Empty successful output can continue, and skipped trust can make the native gate unavailable. [Pinned dispatcher](https://github.com/openai/codex/blob/3bfb8fc4d7cc324c5b7cbe30557317ba59fdfbd9/codex-rs/core/src/tools/registry.rs#L1017-L1096) · [Native hook coverage](https://developers.openai.com/codex/hooks)

Phase 6 entry for deployment still requires qualifying native context delivery, results and fault paths in a separately isolated display, completing artifact provenance, and approving the operator pairing and persistence boundaries in the [architecture](ARCHITECTURE.md#binding-and-account-changes). Production enrollment, installation and removal remain outside Phase 5.

## Phase 5.1 follow-up

The status table uses **PASSED** for an observed result meeting its criterion, **FAILED** for an executed test that missed its criterion, **BLOCKED** for a missing prerequisite and **NOT TESTED** for downstream cases that were never started.

| Qualification | Status | Sanitized evidence or prerequisite |
|---|---|---|
| Display launcher isolation | **PASSED** | The [launcher](../experiments/phase5/isolated_editor.sh) verified minimal mounts, absent host home and display environment, zero effective and bounding capabilities, only `lo`, and no external IPv4 or IPv6 routes. |
| Virtual display | **PASSED** | The maintainer installed Ubuntu Xvfb `2:21.1.22-1ubuntu1.3`. With a private socket directory and software Mesa, an authenticated X11 client queried the 1280×900 display inside the namespace with no TCP listeners. Xvfb is a diagnostic host tool. [Xvfb runner documentation](https://manpages.ubuntu.com/manpages/tenacious/man1/xvfb-run.1.html) |
| VS Code startup with Chromium sandbox | **FAILED** | The pinned editor reached Chromium startup with its exact Snap base mounted and extensions disabled. Chromium then aborted because its SUID helper was unconfigured. A separate nested user/PID namespace probe returned `EPERM`. The test kept Chromium sandboxing enabled and did not load the extension. |
| VS Code `.deb` startup with the same isolation | **FAILED** | On 2026-12-09 the maintainer installed the official package `1.148.0-1795526052`. The helper had its expected host ownership `root:root` and mode `4755`. Inside the private namespace, its owner was unmapped, `NoNewPrivs` was set and the nested user/PID namespace probe returned `EPERM`. The basic editor aborted before a window opened, with extensions disabled and Chromium sandboxing kept active. [Chromium sandbox behavior](https://code.visualstudio.com/docs/setup/portable#linux) |
| Bundled native runtime identity | **PASSED** | Local inventory now shows extension `26.1201.41126` and runtime `0.174.0-alpha.17`. The native SHA-256 `e18b4d036fcb5e49b978d31846234eb4090ebc71dfb22db6b4bfe914a23af670` matches the Rekor entry in the public asset. OpenSSL verified the detached signature against the supplied certificate. Independent trust-chain verification and extension package provenance remain deployment gates. [Release signature](https://github.com/openai/codex/releases/download/rust-v0.174.0-alpha.17/codex-x86_64-unknown-linux-musl.sigstore) |
| Dedicated-profile interactive sign-in | **PASSED** | The maintainer signed in to a fresh dedicated profile with the official device flow. A read-only local `login status` exited successfully with the network isolated. [Official command](https://developers.openai.com/codex/cli/reference#codex-login) |
| Authenticated identity and quota exchange | **PASSED** | One complete exchange succeeded with `0.174.0-alpha.17` on 2026-12-09 after an early protocol failure and an explicitly authorized retry. The pre/post user matched, managed workspace routing was ready, remote control was disabled, and the quota response contained the account ID and the ordinary-usage boolean required by the runtime's active-identity check. The `codex` bucket contained valid 300- and 10,080-minute windows. [Runtime identity condition](https://github.com/openai/codex/blob/rust-v0.174.0-alpha.17/codex-rs/app-server/src/request_processors/account_processor.rs#L1204-L1231) |
| QEMU isolation preflight | **PASSED** | QEMU 10.2.1 started a paused, diskless VM with KVM and QEMU sandboxing enabled. The monitor confirmed no PCI network device, and the empty VM exited cleanly. Guest provisioning was deferred in favor of a local native-runtime smoke test. |
| VS Code warning and stop context, covered tools, faults, persistent suspension and recovery | **NOT TESTED** | A reviewed isolated Linux guest remains the next candidate for the editor. Keep the guest network disconnected during the mock run, with no host sharing and Chromium sandboxing enabled. Approve the extension revision and require native trust inside the guest. The existing Phase 1.1 observations remain separately attributable. |

The first attempt returned `unexpected_message` before the quota request, after a 223 ms initialization and 291 ms total. A credential-free loopback-only run identified the pinned runtime's `emittedAtMs` envelope and its startup remote-control status notification. The diagnostic now validates and discards the timestamp, accepts only the disabled status with a null environment, requires that status before quota requests, and still rejects configuration warnings and unknown messages. Phase 6 shares this behavior with the reader under the explicit `0.174.0-alpha.17` selector. The offline checks confirmed the corrected shape and that a real configuration warning still blocks quota retrieval. [Pinned envelope implementation](https://github.com/openai/codex/blob/rust-v0.174.0-alpha.17/codex-rs/app-server/src/outgoing_message.rs#L1109-L1122) · [Pinned startup notification](https://github.com/openai/codex/blob/rust-v0.174.0-alpha.17/codex-rs/app-server/src/lib.rs#L1249-L1269)

The authorized retry took **2,077 ms** including process teardown. Initialization took 70 ms, the first identity read 1,458 ms, the quota query 504 ms, and the final identity read 8 ms. The caller sent only the documented authentication and quota reads and their initialization messages. It retained no identifiers or account usage values. This single observation covers the dedicated profile. Backend sample age, tail latency, account switching and active IDE pairing remain unverified.

### Local native-runtime smoke test

The [script](../experiments/phase5/isolated_runtime.sh) ran the installed, digest-checked `0.174.0-alpha.17` through its CLI entry point on 2026-12-09. It used a disposable profile and a mock confined to loopback. The baseline reached the mock without running untrusted hooks. The maintainer authorized approval of the four synthetic handlers through the runtime's native review menu.

The maintainer reproduced the first run's missing post-tool results. A separate control identified the refusal to execute an MCP tool without approval under `approval_policy = "never"`. The fixture now performs a genuinely read-only operation and advertises the matching MCP annotation. It returns a fixed marker without writing files. The mock counts success only when it receives that marker in a tool result. The sandbox and approval configuration were kept active. [Pinned MCP approval logic](https://github.com/openai/codex/blob/rust-v0.174.0-alpha.17/codex-rs/core/src/mcp_tool_call.rs#L2682-L2706)

| Case | Status | Observation |
|---|---|---|
| Prompt suspension and persistence | **PASSED** | `UserPromptSubmit` denied the first prompt at the synthetic threshold. A separate CLI invocation also denied the next prompt. Neither reached the mock. |
| Manual recovery | **PASSED** | The explicit synthetic recovery operation returned `allows_operation: true` and the next prompt reached the mock. |
| Local MCP tool denial | **PASSED** | The prompt reached the mock. `PreToolUse` denied the advertised MCP call. The next mock request carried denial feedback, with no tool success marker. |
| Active warning context | **PASSED** | Two MCP calls completed in one turn. Both ran `PostToolUse`, which emitted one warning. The next mock request contained the warning and a successful tool result. |
| Active stop context | **PASSED** | After the successful MCP result, `PostToolUse` emitted the fixed stop instruction. The follow-up mock request contained both that instruction and the result. The local `Stop` handler emitted its suppression response. The mock received exactly two main requests for that case, the initial request and the normal tool-result follow-up. |

The final script returned success for all six assertions. This qualifies the observed CLI paths for the bundled runtime and the read-only local MCP route. `apply_patch` was absent from the tested CLI declarations. VS Code, fault behavior, write-capable tool routes and active-turn interruption remain unverified in this run.

## Phase 6 offline qualification

| Area | Status | Evidence |
|---|---|---|
| Shared versioned RPC | **PASSED** | Synthetic peers verified the same five outbound messages, envelope validation, fail-closed startup, late remote-control changes and user/account drift. No authenticated procedure was repeated. |
| Deployment and management | **PASSED** | Disposable profiles exercised preview and explicit approval, protected paths, local digest pins, upgrade invalidation, descriptor execution of an offline ELF control, conflict detection, rollback, owned removal, both threshold windows, persistent suspension and explicit recovery. |
| New editor pair, signed deployment and real-data enrollment | **NOT TESTED** | The Phase 5.1 namespace startup failure remains the last result for that isolation route. No additional graphical troubleshooting or live deployment was attempted in Phase 6. |

### Isolated VM procedure for editor qualification

Historical Phase 6–7 procedure. Superseded by the [controlled local procedure](#phase-71-controlled-local-qualification).

1. Obtain separate maintainer authorization for the VM, media and editor test. Use a disposable x86-64 Linux guest with the Ubuntu 24.04 LTS Live ISO or an approved equivalent. Authenticate the signed Ubuntu checksum list using the trusted image signing key, then verify the exact ISO. Independently verify the pinned VS Code package, VSIX, native binary and approved test inputs before preparing a read-only media image with those files. Include only synthetic fixtures and the reviewed revision. [Ubuntu image integrity](https://documentation.ubuntu.com/security/software-integrity/image-verification/)
2. Start the guest as an unprivileged user with KVM and QEMU's seccomp sandbox. Select `-nic none`, disable user configuration and use only read-only boot/test media and an optional disposable disk. Use a local display, without host filesystem mounts, USB passthrough, shared clipboard or host desktop authentication. Verify that only loopback is usable in the guest and that there are no external IPv4 or IPv6 routes before opening the editor. [QEMU invocation options](https://www.qemu.org/docs/master/system/invocation.html) · [QEMU security](https://www.qemu.org/docs/master/system/security.html)
3. In the guest, load the pinned editor and extension as a non-root user into fresh user-data, extension, Codex and workspace directories, keeping Chromium sandboxing active. Run the synthetic loopback provider and reproduce the untrusted baseline first. Explicitly approve only the four fixture definitions through native review in the disposable profile. Verify the editor honors those definitions and the official trust state. Reuse the [Phase 5 cases](#phase-5-qualification) with the [native CLI control](#local-native-runtime-smoke-test) as a comparison.
4. Record event and tool coverage, denial, warning and stop context, preservation of completed work, mock request counts, fault cases, suspension persistence, manual recovery and hook timing. Separate missing events or tools from failed assertions. Export only sanitized results after terminating the guest. Keep real-account pairing and runtime qualification as separate authorized procedures.

## Phase 7 security and integration

| Finding and controls | Result and boundary |
|---|---|
| T-004 / T-005 / SC-06–08, executable and process identity | **PASSED offline.** The launcher executes the verified native descriptor, uses fixed argv and a minimal environment, and binds the working directory to an open descriptor. Tests swap the path after hashing and replace reader configuration before exec. File pins establish correspondence to a reviewed record. Independent signing, package provenance, startup behavior and the initial editor-launched interpreter remain gates. |
| T-009 / T-011 / T-020 / SC-11–13, filesystem, concurrency and rollback | **PASSED offline.** Tests cover inherited per-profile leases, stable private file reads, staged content replacement checks, atomic no-clobber creation and rollback conflicts. Replacing an existing hook file still requires quiescing the editor. Its writes are outside the Guard lock. Equivalent-UID or privileged tampering remains outside the verified boundary. |
| T-007 / T-008 / T-013 / T-021 / T-025, quota and hook behavior | **PASSED offline.** The bound command path rejects conflicting `codex` snapshots, ambiguous notifications, account drift, old approvals and old state generations. A synthetic stdio peer drives terminal and patch decisions, persistent suspension and explicit recovery. A staged isolated Python bundle emits one conservative response while unarmed. The profile lock and teardown checks require live-runtime confirmation. |
| Isolated editor qualification | **BLOCKED.** The host has QEMU and accessible KVM. No approved guest image or matching read-only test medium was available in the checked locations. The local editor is VS Code 1.148.0 and the installed extension is now `26.1204.51411`. This differs from the approved `26.1201.41126` tuple and requires its own qualification. The Phase 5.1 CLI results were not repeated. |
| Authenticated production reader | **BLOCKED.** The previous disposable profile and pinned extension directory were absent. The new one-shot diagnostic passed with a synthetic peer. A live read needs an independently reviewed artifact set, a dedicated signed-in profile and separate authorization. No additional inference was requested. |

### Required qualification steps

Phase 7.1 uses the [controlled local editor procedure](#run-from-the-disconnected-desktop). The VM procedure below the Phase 5 evidence remains a historical alternative.

1. **Editor.** Provide a verified guest image and pinned VS Code and extension artifacts, or separately approve staging them. Choose either the supported archival tuple or explicitly review and qualify the installed upgrade. Follow the [isolated VM procedure](#isolated-vm-procedure-for-editor-qualification). Pair `terminal-allow` with `terminal` and `patch-allow` with `patch` in the [fixture](../experiments/phase5/README.md#isolated-editor-or-bundled-runtime). Require the allow control to execute and the deny control to prevent its marker. Record absent declarations, unsupported event payloads, and native fault behavior separately. Hook trust is a native approval inside the guest.
2. **Reader.** Prepare an owner-only directory with the [reviewed packages](OPERATIONS.md#inspect-a-prospective-deployment) and separate private `editor/`, `profile/` and `home/` subdirectories. Keep the reader idle. For `0.176.0-alpha.10`, use the [dedicated reader configuration](OPERATIONS.md#dedicated-reader-configuration). For the historical runtime, use its `cli_auth_credentials_store` and `analytics` lines. The preflight below performs local checks. If it passes, the maintainer signs in through the verified runtime from that profile, confirms the correct billing workspace and separately approves one live read. The diagnostic serializes on the dedicated lease and records status, elapsed time, the meter and window lengths only. It reserves one attempt for the reviewed procedure and does not persist account identifiers or a pairing. [Official device sign-in](https://learn.chatgpt.com/docs/developer-commands?surface=cli#codex-login) · [Earlier authenticated evidence](#phase-51-follow-up)
3. **Release decision.** Review independent package provenance and the hook runtime's initial environment, approve any real-data pseudonymous pairing, and review the specific VM and live-reader evidence. Keep production installation and arming blocked until these decisions are recorded.

```bash
python3 -m experiments.phase5.qualify_identity "$QUALIFICATION_DIR" --production-preflight
# The maintainer runs this only after the package preflight succeeds.
env -i HOME="$QUALIFICATION_DIR/home" CODEX_HOME="$QUALIFICATION_DIR/profile" PATH=/usr/bin:/bin \
  "$QUALIFICATION_DIR/packages/native/codex" --no-daemon login --device-auth
# Separate maintainer authorization is required for this request.
python3 -m experiments.phase5.qualify_identity "$QUALIFICATION_DIR" --authorize-one-read
```

## Phase 7.1 controlled local qualification

| Step | Evidence |
|---|---|
| Inventory | VS Code `1.148.0`, extension `26.1204.51411`, bundled runtime `0.176.0-alpha.10`. Independent verification of these artifacts is recorded below. |
| Managed hooks and shadow | Offline tests validated the separate mode, minimal diagnostic, source gate, and owned rollback with the runtime and deployment configuration unavailable. |
| Cache-hit benchmark | Twenty fresh processes per variant and synthetic native payload of 293,752,120 bytes. Adapter and deployment load alone measured 104.0 ms median. Full checks measured 848.4 ms median and 888.1 ms p95. Reusing the hashing buffer preserved verification and changed this to 841.6 ms median and 876.2 ms p95. The small gain does not resolve the synchronous overhead. Real installed-editor latency and a larger optimization with equivalent integrity remain open. |
| Live tests | **QUALIFICATION COMPLETE WITH A LIMITATION.** The authenticated reader passed. Across the original editor suite and targeted warning retest, 11 of 12 cases passed. Empty successful hook output allowed execution. Production installation and arming remain blocked pending Phase 8 security review and explicit maintainer approval. See the [editor results](#editor-suite-results). |

### Independent artifact verification

| Artifact | Verified evidence |
|---|---|
| Marketplace VSIX | **PASSED.** Microsoft's installed `vsce-sign` verified the detached Marketplace signature, signed manifest, timestamp and certificate trust against cached VSIX SHA-256 `e9ee8634387f71cd5a1e763fd54296285fd1f0733a0e74ecf31ada8ba15ee5d6`. All 44 native files from the installed extension matched their signed VSIX entries byte for byte. [Microsoft verifier and trust model](https://code.visualstudio.com/docs/configure/extensions/extension-runtime-security) |
| OpenAI native runtime | **PASSED.** The SHA-256 of the installed ELF, `5b6424f6519e584d692a3ee8462ce9531af77f93e9dad5e025370d63442256b1`, matched the signed release. OpenSSL verified the artifact signature and Fulcio chain at the signed Rekor time. The leaf identified the OpenAI release workflow, GitHub Actions issuer, exact tag and commit `a70b253fec372be0f9669531f4c0ae2ea26b091d`. The Rekor entry timestamp, signed tree checkpoint and Merkle inclusion were checked against the public log key. The Sigstore trust root matched authenticated TUF targets after threshold verification from the documented root 10 through root 16, timestamp 857, snapshot 166 and targets 14. These checks cover the legacy release signature and Rekor inclusion. A separate certificate-transparency SCT check was outside this verification. [Release signature](https://github.com/openai/codex/releases/download/rust-v0.176.0-alpha.10/codex-x86_64-unknown-linux-musl.sigstore) · [Rekor entry](https://rekor.sigstore.dev/api/v1/log/entries?logIndex=4255768064) · [Sigstore trust bootstrap](https://docs.sigstore.dev/cosign/system_config/installation/) |
| Microsoft VS Code package | **PASSED** for the reference archive and readable installation payload. GnuPG verified Microsoft's `InRelease` with the published repository key. The authenticated package index pinned `code_1.148.0-1795526052_amd64.deb` to SHA-256 `da33c10565e17b83f93508a365222f31bba116ab5c9e7bef7f562783943fd513`. The downloaded archive matched. The comparison found 2,632 matching readable files, including the editor executable, Chromium sandbox helper and Marketplace verifier, and 639 matching directories. It could not read 589 files in the packaged Node compile cache as the ordinary user. The launcher symlink matched the signed package maintainer script. [Microsoft repository key](https://learn.microsoft.com/en-us/linux/packages) |

The qualification-only candidate derives the native inventory from the exact signed VSIX. The bounded manifest accepts up to 64 native files, and preflight checks equality with the signed inventory, the complete installed tree and each artifact digest. The previous production tuple keeps its existing bounds. The installed candidate passed local staging and production-reader preflight with all 44 native entries.

### Authenticated reader follow-up

The first authorized run used the signed candidate and returned `unsafe_state` after 3.600 s end to end. The diagnostic did not attest either window or identity consistency. The exact point reached in the exchange is unconfirmed. Follow-up metadata showed the dedicated profile contained `skills/.system`, which its launcher rejects.

Two loopback-only startup controls used the same binary and fresh signed-out profiles. Both completed a local `account/read`. The default configuration created `skills/.system`. Setting `skills.bundled.enabled = false` prevented both directories from being created. The reader pins that setting and rejects any pre-existing skills layer. Use the current [dedicated reader configuration](OPERATIONS.md#dedicated-reader-configuration) for new runs. [Official configuration reference](https://learn.chatgpt.com/docs/config-file/config-reference)

The maintainer explicitly authorized the dedicated profile repair and one new read. The previous configuration and generated skills directory were preserved in a private local backup. Preflight passed. The signed `0.176.0-alpha.10` binary then completed the production reader's fixed RPC sequence. The reader confirmed the same user before and after the quota request and validated the `codex` bucket with both windows, 300 and 10,080 minutes. The end-to-end time was 3,048 ms, including payload checks, subprocess startup and teardown. Individual RPC latency was not collected. The sequence made no inference requests and persisted no account identifiers or pairing. This qualifies the diagnostic exchange for this runtime. Production approval and durable account pairing remain open.

### Local fixture procedure

The maintainer completed two offline launches using the disk-backed fixture. The editor displayed `CQG_SYNTHETIC_DONE`, the launcher exited successfully, and the mock recorded requests with no hook invocation. The second run observed `gpt-6.2-sol` and `gpt-6-luna`. Both were classified as auxiliary by the historical `gpt-5.4` fixture. The local fixture now expects the observed `gpt-6.2-sol` candidate and keeps the model classification bounded to the synthetic test. Native hook coverage remains unverified. The optional launcher flag `--review-hooks` opens native review in the verified bundled CLI, then opens the editor with the warning scenario in the same disposable profile.

The bundled CLI rejected daemon startup because the installed extension does not contain a complete standalone CLI package. The launcher now invokes its reviewed binary with `--no-daemon`. In a network-isolated terminal probe, the exact runtime reached the native review menu and listed all four disposable hooks as awaiting review. The probe did not approve hooks or submit a prompt. Native delivery in VS Code remains to be tested.

After native review, the VS Code test ran `UserPromptSubmit` and `Stop`. The mock recorded a main `gpt-6.2-sol` request and an auxiliary `gpt-6-luna` request, and the launcher exited successfully. The main request advertised neither the fixture MCP tool nor `apply_patch` in the expected shape. No tool ran and the fixture clock stayed at its initial quota, so `PostToolUse` and warning delivery were not exercised. The prompt-denial control can be run independently with `--prompt-denial`. It sets the synthetic quota at the prompt boundary and expects an explicit denial and no main mock request.

The `--prompt-denial` control **passed** on VS Code `1.148.0`, extension `26.1204.51411` and bundled runtime `0.176.0-alpha.10`. The editor showed that the hook blocked the message. The `UserPromptSubmit` adapter emitted the denial in 34.1 ms, and the mock recorded zero main requests and one auxiliary `gpt-6-luna` request.

The exact signed bundled App Server sent no tool declarations for `gpt-6.2-sol` with the default offline catalog. The `gpt-5.4` direct control exposed flat `exec_command` with string `cmd` and the namespaced synthetic MCP marker, with no native `apply_patch` declaration. A disposable catalog using the installed editor's model slug, direct tool mode and the freeform patch capability exposed both `exec_command` and `apply_patch`. Both calls returned tool results to the mock. The nested probe reported a terminal sandbox error, and neither call produced its expected marker. The probe verifies the wire shapes only. Native hook behavior, successful execution in the editor and production-catalog coverage remain open. [Codex model catalog schema](https://github.com/openai/codex/blob/main/codex-rs/protocol/src/openai_models.rs) · [Native patch declaration](https://github.com/openai/codex/blob/main/codex-rs/core/src/tools/handlers/apply_patch_spec.rs)

#### Run from the disconnected desktop

The first local attempts ended the graphical session after a reported disk quota error. The previous boot journal recorded repeated LightDM session closures and an XFCE session-manager segmentation fault at 18:29:33 local time. No kernel OOM kill was recorded. The former launcher put a 364,552,524-byte VSIX and its 1,064,829,428-byte expanded payload in shared `/tmp` per attempt. On the tested host, `/tmp` was tmpfs with a per-user quota of about 6.2 GiB and less than 2.3 GiB of global space available before the attempts. This supports temporary-storage pressure as the likely cause of the reported quota error. The journal does not prove that the quota caused the segmentation fault. The reboot cleared the former temporary fixture files.

The [launcher](../experiments/phase5/run_local_editor.sh) now stages the archive, editor data, expansion and subprocess temporary files under the private disk-backed user state directory. It rejects tmpfs and checks free blocks and inodes before creating the full fixture. The storage-only preflight required 1,835,872,920 bytes, including an installer copy and filesystem block rounding, with 128,341,237,760 bytes available on the host's ext4 home filesystem. This check and the regression tests ran without launching VS Code. The fixture retains a small phase and exit log in `launcher.log` across reboots. [Linux tmpfs quotas](https://docs.kernel.org/filesystems/tmpfs.html)

Disconnect external network interfaces before starting. The launcher checks both route families before installing the verified extension in a separate profile and again before opening a window. It checks the editor, VSIX and bundled native byte pins and waits for the owned loopback listener. It uses the original pinned VSIX from the existing VS Code package cache by default. To use a reviewed copy, pass its absolute path as the optional argument.

```bash
bash experiments/phase5/run_local_editor.sh --suite
```

Approve the four disposable hooks once in native `/hooks` review, then exit that terminal Codex with `/exit`. Use the one disposable VS Code window and open a new Codex thread on GPT-6.2-Sol for each terminal instruction. Send exactly `fixture`. When each case finishes or shows a block or error, press Enter in the launcher terminal to advance. The updated suite checks that the first case sees both the declared patch route and native prompt hook before advancing. It omits the successful untrusted baseline and standalone prompt-denial control.

The suite covers deduplicated PostToolUse warning and stop context, the Stop response, already completed work, a prompt still denied after quotas fall, explicit recovery, terminal and patch allow/deny pairs, and the four PreToolUse fault cases. It compares exact synthetic workspace markers, native hook events and sanitized mock request summaries. The mock only offers the observed wire shapes when advertised. The terminal prints per-case `PASSED`, `FAILED`, `BLOCKED`, or `NOT TESTED`. Close the disposable editor and let the launcher finish before reconnecting. Export only that summary or the launcher-listed sanitized evidence.

#### Editor suite results

The disconnected run on the tuple above used native hook trust, a synthetic model catalog and 12 cases in one disposable editor window. The results were checked against sanitized hook and mock records and fixed synthetic workspace markers. Some later mock requests included earlier context, so tool-gating claims rely on the current native hook decision and the case-specific marker.

| Cases | Observed result |
|---|---|
| `suspend`, `retry`, `recover` | **PASSED.** `PostToolUse` emitted the fixed stop instruction once, and the mock received it with the tool result on the second and final main request. `Stop` returned a response suppressing continuation. The completed marker survived, the next prompt remained blocked after the synthetic quota fell, and explicit recovery enabled the next tool. This verifies advisory delivery and a persisted latch across hook processes. Turn interruption and stop deduplication across multiple post-tool events were not exercised in this case. |
| `terminal-allow`, `terminal`, `patch-allow`, `patch` | **PASSED.** The declared direct `exec_command` and freeform `apply_patch` routes wrote their allow markers and fired `PostToolUse`. Their deny cases fired `PreToolUse` and left no marker. No other terminal or editing routes were qualified. |
| `timeout`, `malformed`, `failure` | **PASSED.** The installed runtime blocked these three injected faults with the configured `onFailure: block`. The markers were absent. |
| `empty` | **FAILED.** With `onFailure: block`, an empty stdout and exit status 0 still permitted the command. The post-tool hook ran and the marker existed. Production arming remains gated. The security review must account for successful silent exits as an uncovered failure path. [Official command hook output](https://learn.chatgpt.com/docs/hooks#common-output-fields) |
| `warning` | **PASSED on targeted retest.** Both sequential native patches completed in one editor turn. The first `PostToolUse` emitted one warning, visible to the mock alongside the first patch result before it issued the second patch. The second `PostToolUse` emitted no duplicate. The mock saw three main requests for the prompt and the two tool results, plus one separate auxiliary request. No request was made solely to deliver the warning. |

Median fixture handler times were 1.94 ms for `UserPromptSubmit` (12 samples), 2.10 ms for `PreToolUse` (six), 1.57 ms for `PostToolUse` (five) and 1.62 ms for `Stop` (11). The stop advisory hook took 102.33 ms. These measurements omit process startup, native dispatch and the production integrity checks.

The disconnected `--warning-only` retest used a fixed synthetic context marker to associate the mock requests with the allowed prompt turn. This resolved the earlier sandbox-blocked control and the sequential-patch attempt that never reached either tool hook. The first warning `PostToolUse` took 160.32 ms and the second took 1.92 ms inside the fixture handler. These timings omit native dispatch, process startup and production integrity checks.

## Phase 8 wrapper qualification

The same command generator used for managed installation falls back when a synthetic child exits silently. Offline checks passed. The maintainer ran the new declarations in the disconnected local editor with the reviewed VS Code and extension. The sanitized hook and mock records and fixed marker files show these results.

| Case | Result |
|---|---|
| Silent worker with enforcement | **PASSED.** `PreToolUse` recorded the injected exit 0 with no output. The mock received the Guard's denial, no `PostToolUse` ran, and the marker was absent. |
| Silent worker with shadow | **PASSED.** The same fault reached `PreToolUse`, the tool completed without a denial, `PostToolUse` ran, and the marker matched. |
| Healthy terminal control in both modes | **BLOCKED.** The original summary printed `FAILED`. The mock recorded a sandbox error with no Guard denial. Neither tool hook ran for this case and neither marker was created. |
| Healthy patch control with enforcement | **PASSED on retest, 2026-12-15.** The fixed context from `UserPromptSubmit` identified the synthetic turn. The trace recorded both `PreToolUse` and `PostToolUse` without faults, the mock received the tool result without denial, and the workspace marker matched. The first attempt produced no tool events or marker when the mock selected the first matching model slug without identifying the submitted turn. |

To reproduce the positive control for a future change to the launcher, disconnect external network interfaces from the local graphical session and run:

```bash
bash experiments/phase5/run_local_editor.sh --wrapper-allow
```

Approve only the four disposable definitions in native `/hooks` review, then exit the bundled CLI with `/exit`. Select GPT-6.2-Sol in the disposable VS Code window and send `fixture` once in a new thread. After the response or error, press Enter in the launcher terminal, close the disposable editor and reconnect. The fixture requires a matching patch marker, both tool hooks and a tool result without denial. Offline tests verify that unmarked traffic on the same model cannot consume the patch call and that the generated wrapper emits the context required for the positive control. The editor sandbox remains enabled. [Release decision and scope](PHASE_8_REVIEW.md)
