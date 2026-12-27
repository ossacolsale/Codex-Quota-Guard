# Operator workflow

Use a non-root account on x86-64 Linux with system Python 3.11 or later and a qualified local filesystem. Run the module from reviewed source. Previews and rehearsal operate offline. Managed enrollment and refresh use the official runtime after approval. [Phase 8 release decision](PHASE_8_REVIEW.md)

## Linux enforcement

Version 0.6.5 adds a guided first-installation wizard to the public Linux release candidate, retaining the earlier portability and monitor recovery improvements. Run the following in a terminal in a reviewed checkout, with Codex and VS Code idle and closed. Use the same non-root Linux user. No VS Code process, installation or registry is required by the monitor.

```bash
bash install.sh
```

The installer shows the pinned revision, bundle hash, reader, target, declarations and service. Check the user, workspace and account meter against the dedicated reader. Verify that the hook configuration contains no credentials before its private backup. Type `ATTIVA` for the reviewed update. Use `bash install.sh --plan` for a read-only check. A non-interactive launch selects the preview.

Open Codex with the same user profile, run `/hooks` and review only the ten CQG commands. Check their interpreter, archive digest and deployment path. Keep unrelated choices intact. Open a new session after review. If the editor has no review UI, use the local CLI on the same profile. The reviewed binary for this installation is `~/.local/state/cqg-shadow/packages/native/codex`. Check each client you use. CQG never writes native trust hashes or approves a tool.

### Installation requirements and updates

- Local x86-64 Linux, system Python 3.11+, user systemd with the standard configuration directory, private profiles and durable ext4, XFS or Btrfs storage. The wizard needs no sudo or Git in the release ZIP. Verify the outer ZIP against independently reviewed release evidence. On a first installation, the wizard attempts to derive the expected interpreter SHA-256 from independently sourced, root-administered local package evidence: the installed Arch/pacman package's strong mtree digest, or trusted APT indexes and the exact installed version's matching local `.deb`. The latter is read without installing it and its interpreter member is hashed, with the result checked against the actual interpreter. The trust boundary is the host's root-controlled package manager and configured trusted sources, not a hash measured just from the executable. If the local APT archive is missing, the wizard prints the exact user-run `apt download` command to obtain it beside the installer; it never downloads or installs software itself. Untrusted, missing, ambiguous or weak package evidence is rejected. Other package managers are not automatically qualified; supply `--python-sha256 SHA256` from independent reviewed evidence. Existing deployments reuse their previously recorded digest. Changed interpreters require separate review. The earlier 0.6.3 build was qualified on Python 3.14.4.
- The paired reader uses the signed VSIX inventory for extension 26.1204.51411 and Codex 0.176.0-alpha.10. Its fixed account RPC exchange is independent of the model. The two previously paired model IDs retain their qualification. GPT-6.3 Astra is documented as part of the ordinary Codex allowance and requires a complete meter inventory with either only `codex` or distinctly identified additional quota aliases. A selected model matching a separate bucket ID, alias or normal model slug is denied. An opaque additional bucket or a legacy single-bucket view cannot newly qualify a model. Future models can be explicitly qualified by the operator after verifying official evidence for the same ordinary account meter. CQG also requires a fresh complete inventory containing only `codex` and rechecks that condition on subsequent samples. The App Server documents metered bucket identifiers and optional display metadata, with no universal automatic model-to-meter mapping. [Official pricing and included usage](https://learn.chatgpt.com/docs/pricing#included-usage) · [App Server rate limits](https://learn.chatgpt.com/docs/app-server#6-rate-limits-chatgpt) · [Quota alias schema](https://github.com/openai/codex/blob/main/codex-rs/app-server-protocol/schema/json/v2/GetAccountRateLimitsResponse.json)
- Reconfirm the pairing after an account, provider or workspace change. The reader cannot automatically detect a change made only in another client. Separate model-specific quotas are outside the evaluated scope.
- For a first installation, run `bash install.sh` after closing both clients and ensuring the existing `~/.codex` is an owner-only directory (mode 700). The wizard looks only for specific qualified archive filenames beside the installer, in Downloads, in the standard VS Code extension archive cache or in a partially staged CQG package. If none matches the reviewed VSIX SHA-256, obtain the exact Linux x64 OpenAI ChatGPT extension version 26.1204.51411 from the [official Marketplace](https://marketplace.visualstudio.com/items?itemName=openai.chatgpt) and place the archive beside the installer as `codex.vsix` (or use `--vsix ABS_PATH`). It does **not** substitute a newer or merely installed runtime. No automatic download or extension installation. The entire signed-candidate archive and its native inventory are still verified.
- After preparation consent, the default dedicated reader is created at `~/.local/state/cqg-reader` with the exact [reader configuration](#dedicated-reader-configuration). The wizard reuses a matching private profile rather than overwriting it. It invokes only the verified official runtime's `login status` and, if needed, interactive `login` or `login --device-auth`; the latter requires device-code login to be enabled by the account. Open the official URL displayed by Codex if the browser does not open automatically. No CQG code reads or copies credentials. Confirm the intended user and billing workspace for the single pairing read (type `PAIR` or `ASSOCIA`), then separately approve activation (type `ACTIVATE` or `ATTIVA`). Native `/hooks` approval remains manual. If login is interrupted, rerun the same release; a prepared matching reader is reused. Unrecognized configuration or plugin layers still stop setup rather than being silently changed.
- Advanced users may provide a previously reviewed interpreter pin, existing dedicated reader profile and verified local VSIX with `bash install.sh --python-sha256 "$PYTHON_SHA256" --reader-profile "$READER_PROFILE" --vsix "$VSIX"` (absolute paths). Existing deployments use their recorded paths and skip first-time discovery and sign-in.
- The migration reuses `~/.local/state/cqg-shadow`, validates ownership, backs up the old files under `.cqg-backup-*`, and preserves thresholds, pairing and unrelated hook positions. It leaves the old shadow record separate, imports no cached authorization, and installs the new `state` record. The existing migration can move a legacy reader plugin layer to the private backup and repair the recognized legacy reader configuration. All other unrecognized configurations require review. The live Codex TOML stays untouched. Rerun the same installer after interruption or partial service setup. An incompatible migration journal or conflicting file stops publication.
- An update of an existing enforcement deployment also works after `cqg disable`. After approval the installer pauses the owned monitor, backs up the enforcement record and replaces the reviewed bundle and owned hook declarations. Pairing, thresholds, checkpoints and recorded holds are preserved. Cached authorization and overrides are invalidated. Review the revised native definitions before starting a new session.
- The user unit is `~/.config/systemd/user/codex-quota-guard.service` with a link under `default.target.wants`. It runs `~/.local/bin/cqg monitor` under the user manager at login. There is no system unit, enabling of lingering, self-update or remote control. Use `systemctl --user status codex-quota-guard.service` for manager diagnostics. To pause just the monitor, use `systemctl --user stop codex-quota-guard.service`. Use `start` to restart it. Hooks can still read on demand.
- Desktop alerts use the system `/usr/bin/notify-send` and the owner-local session bus. Delivery depends on the desktop. Threshold notices are claimed once per window, severity and reset period. A fresh decrease below suspension or back to normal can emit a recovery notice. A reset timestamp alone cannot clear a block or produce recovery. A dropped notice does not change policy.

### Daily use

| Command | Effect |
|---|---|
| `cqg status` | Read local state, service and login settings, thresholds, last sample, next resets, override, file matching, recorded hook approvals and per-event responses. Missing or expired data never means zero usage. |
| `cqg refresh` | Request one fresh bound quota sample with no model call. Restore admission if the quota and security checks permit it. |
| `cqg resume` | Reconcile an interrupted reader and request a new validated sample when recovery is needed. A fresh already-authorized state succeeds idempotently. The user starts any subsequent work. |
| `cqg override` | Request 30 minutes of temporary permission during a quota suspension. Requires an interactive terminal and an explicit desktop action. |
| `cqg override --minutes 15` | Select a whole number from 1 to 60. The approval covers all sessions using this deployment. |
| `cqg override off` | Revoke immediately for subsequent checks, including when reader verification is unavailable. |
| `cqg thresholds weekly 75 80 85` | Change warning, checkpoint and suspension in ascending percentages consumed from 0 to 100. Use `five_hour` for the other window. The change invalidates cached observations and overrides. |
| `cqg grace 60` | Explicitly extend the freshness budget for transient errors by 60 seconds when both windows have ample margin. Valid range 0–120 seconds. Default 0, with normal fresh-cache reuse. |
| `cqg qualify-model MODEL --confirm-shared-meter` | After independent confirmation from official evidence, qualify a future model on a fresh, paired, single-`codex`-meter observation. |
| `cqg qualify-model MODEL --revoke` | Revoke an operator model qualification. |
| `cqg disable` | Remove matching declarations, stop and remove the owned login service, retain pairing and latch. Close affected clients first. Reinstall with `bash install.sh`. |

An override can allow Codex to use **extra paid credits** if native account settings permit it. CQG sends no credit purchase or redemption request. The desktop action must be supported by the notification server. Refusal, dismissal, timeout or a missing action cannot issue a grant. The confirmation protects against unattended terminal input. A compromised desktop or another malicious process with the same UID remains outside this guarantee.

Every guarded admission checks freshness, binding and expiry using the boot ID, wall clock and suspend-aware elapsed time. A fresh bound sample below both suspension thresholds with ordinary usage allowed clears a quota suspension or transient hold automatically. The checkpoint remains available as historical evidence.

After a temporary timeout, I/O failure or reader contention with confirmed cleanup and no newly observed quota evidence, CQG may reuse the last valid sample if both windows are at least 10 percentage points below warning and 20 points below suspension. The ordinary freshness tier is 8, 15 or 30 seconds. The optional `cqg grace` extension is bounded by the original observation clock and the earliest reset. Failed retries cannot extend it. The default keeps the original freshness tier, and an extension requires explicit configuration. The monitor retries after five seconds during tolerance and hooks reuse the same result for at most five seconds before retrying. The risk of quota increasing between observations grows with the configured extension, especially with concurrent clients. Status reports tolerance, the sample timestamp and the temporary error.

Missing or malformed data, ambiguous or contradictory new quota evidence, authentication and security errors, a known suspension, changed clocks, an elapsed reset or a sample near the thresholds prevent tolerance. A malformed or incompatible hook input denies that event and revokes an override without replacing the shared account observation. Status shows the suspension cause, security hold, originating technical failure, and model incompatibility in the per-event hook responses. Operator settings are stored under the quota lock in a private account-bound admission record.

Binding mismatch, unsafe state, and explicitly unconfirmed reader cleanup require manual recovery. Correct the cause and run `cqg resume`. This requires a newly validated safe observation when blocked, and independent lease reconciliation if a reader may have survived.

An isolated `orphaned_refresh` (an interrupted or abandoned quota read) is automatically reconciled by the login monitor. While holding the same quota-state lock, the monitor verifies the existing inherited reader lease is free, discards the abandoned sample and any override, and obtains a new validated account-bound sample. Until that succeeds, admission stays denied; temporary read failures retry with bounded polling and no grace. A missing, busy or unsafe lease, maintenance mode, or other security failure cannot authorize automatic recovery. A newly discovered account, integrity or cleanup failure remains latched for manual review. A valid sample at or above the suspension threshold still blocks operations; a later fresh safe sample restores admission normally. Neither the monitor nor `cqg resume` dispatches model requests, restarts a stopped task or terminates an unrelated process. Manual `cqg resume` remains available for immediate verified recovery.

### Hook review alerts

The monitor checks the approved user profile at startup and every 30 seconds, independently of quota polling and its failure backoff. A currently running bounded quota read can delay the check. It compares the owned declarations at their recorded group positions in `hooks.json` with the native `hooks.state` entries in `config.toml`. The normalized declaration hash was verified against the pinned runtime's official `hooks/list` response on a disposable unauthenticated profile. Local checks use the existing bounded private-file readers and retain only event names and review state in memory. They start no extra App Server, read no authentication file and write no native trust state.

A missing or mismatched approval is reported as pending. Explicitly disabled hooks are reported separately. Changed declarations, malformed or unsupported configuration, or an inaccessible profile make verification unavailable. A critical desktop warning is sent when an actionable state changes, with retries if the notification fails. A successful send is deduplicated until the state changes or the monitor restarts. Desktop delivery depends on the notification server. `cqg status` performs its own current check even while the monitor is stopped. The local quota decision remains independent of this diagnostic.

Review pending hooks using the Codex settings Hooks screen if available, or `/hooks` in the CLI with the same profile. After reviewing the exact commands, open a new session. A release update changes the pinned archive digest embedded in the commands, so a new native approval is expected. Matching local receipts describe approval for the verified hash format. Client version changes, effective managed or project layers, alternative profiles and already running sessions may change actual hook discovery or execution. The check cannot authenticate or interrupt a client, and a pending hook can be skipped entirely by Codex. See the [native hook trust documentation](https://learn.chatgpt.com/docs/hooks#review-and-trust-hooks).

### Timing and coverage

The monitor waits 22, 9 or 4 seconds after a successful active read according to the existing 30, 15 or 8 second freshness tiers. A recent local hook response within two minutes or a current grant selects active polling. Idle waits are 120, 60 or 30 seconds. A suspension without override uses 60 seconds. A near reset can shorten the wait. Temporary failures retry after 15 seconds, or five seconds during tolerance. Other failures back off from 15 seconds to five minutes. These intervals exclude integrity checking and RPC time. Idle observations can be stale. Prompt and tool checks request fresh data when needed. Stop boundaries use local evidence only.

Live hooks have a 30-second native deadline. Routine reader preparation, protocol exchange and cleanup have separate 4, 8 and 1 second budgets. The monitor uses the same bounded reader transaction. A hook waits up to 14 seconds for the shared state lock so that a concurrent routine refresh can complete. After more than nine seconds of lock waiting it consumes the published result if usable, or denies without starting another transaction. Operator reads retain a separate longer preparation budget. A lock that remains occupied or an integrity check that fails still withholds admission. Service activity by itself proves neither fresh data nor hook coverage.

| Native event | Requested protection |
|---|---|
| `UserPromptSubmit` | Block new covered prompts. |
| `PreToolUse`, `PermissionRequest` | Deny exposed tool calls and pending permissions. Tool hooks have no matcher restriction. CQG never issues a native allow decision. |
| `PreCompact`, `PostCompact`, `SessionStart` | Request a stop at supported compaction and session boundaries. |
| `Stop`, `SubagentStop` | Suppress hook-requested continuation using local evidence. No new continuation prompt is generated. |
| `PostToolUse`, `SubagentStart` | Provide fixed stop guidance. Completed tool effects remain. A child can still start. |

The ten event projections were compared with the native [0.176.0-alpha.10 schema](https://github.com/openai/codex/blob/rust-v0.176.0-alpha.10/codex-rs/hooks/src/schema.rs) and [0.172.0 schema](https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/hooks/src/schema.rs). Each supplies a model slug. Session start has no turn ID; compaction has no tool name or permission mode. Only tool events require a tool name. Prompt text, arguments, tool results and transcript paths are ignored.

[Official hook semantics](https://developers.openai.com/codex/hooks/) make the model-request hooks observational. Hosted tools, auxiliary requests, already running commands, existing subagents and clients that skip or distrust hooks can continue. The separate quota App Server has no supported attachment to the active CLI or editor stdio process. [Turn interruption](https://developers.openai.com/codex/app-server/#interrupt-a-turn) needs the owning server and confirmation of an interrupted turn. **Use Stop in the owning client for in-flight work.** CQG never kills those clients or reports a turn interruption. Usage can overshoot between observations.

### Verification scope

The earlier 0.6.x verification records below refer to the private development history, preserved separately. The current installer and packaging workflow use only the immutable source commit in this repository.

0.6.5 adds synthetic wizard, package evidence and login-isolation regression tests; CI also checks a shallow release checkout. Actual APT/pacman installations and first-time login still need real Linux desktop confirmation. The previous 0.6.4 prepared a host-independent Linux source-only release and adds synthetic regression tests for monitor-driven recovery of interrupted quota reads. The pinned source ZIP and Guard archive are reproducible from the reviewed Git commit; the CI workflow runs synthetic Linux tests and an extracted-package read-only preview, and Windows runs only portable quota and packaging tests. Neither CI job authenticates to Codex or installs live hooks. New-host enrollment and native hook behavior need a separate real-client test before stable publication. See [release preparation](PUBLICATION.md).

The 0.6.3 installer pins source commit `9cd0e0c21468b60f536d52d21369043913cc3192` and Guard archive SHA-256 `34bac4daae13d6093dedd0ee378beca64b9b52ffc53b49500aa3d6c1b756c660`. Building from the committed Git tree reproduced the local archive byte for byte. On 2026-12-20, 138 targeted offline regression tests passed using `python3 -m unittest tests.test_app_server tests.test_quota_engine tests.test_state_store tests.test_hooks tests.test_linux tests.test_management`. The tests cover model-independent account RPCs, model changes and separate or ambiguous buckets, mixed-model multiprocess access, transient timeout and lock contention, bounded tolerance and recovery, quota and security denials, corrupt admission files, and replay of an upgrade from the 0.6.2 ownership receipt and state schema. The pinned `bash install.sh --plan` also succeeded on the existing installation and reported that an update was available without modifying files. The interpreter, native runtime and dependency inventory are unchanged. This evidence uses synthetic quota readings and does not establish live Astra inference, authenticated polling latency or delivery of the revised native hooks. Review the new native declarations on upgrade.

The 0.6.2 installer pins source commit `7ef475389f428fc8f213c8edee9bc7f4ae96e913` and Guard archive SHA-256 `a2ccd50a7b7c9b06ec8e2123f25535e73ff588eef0747eaa632ef3a88bbc84f2`. The archive built from the committed Git sources matched the local deterministic ZIP byte for byte. All 154 offline tests passed with `python3 -m unittest discover` on 2026-12-19. Regression cases cover the 0.6.1 automatic recovery and live upgrade, native hash fixtures, pending and disabled review state, changed bundle approvals, notification retry and deduplication, and independent review scheduling during idle and quota backoff. An isolated unauthenticated `hooks/list` comparison on the pinned 0.176.0-alpha.10 binary matched all ten generated declarations, including Unicode paths, and distinguished trusted, modified and disabled synthetic receipts. The new read-only status check also matched all ten local approvals on the existing 0.6.1 installation. The pinned 0.6.2 `bash install.sh --plan` preview succeeded on that active installation without changing files. Actual notification display and the new monitor on the upgraded live profile remain unverified. This verification is separate from an independent release audit.

During 0.6.0 development, isolated unauthenticated `hooks/list` calls found all ten declarations on the local CLI 0.172.0 and the pinned 0.176.0-alpha.10 binary. They remained untrusted. User-unit syntax was checked with `systemd-analyze --user verify`. On 2026-12-19, the pinned 0.6.1 installer passed a read-only update preview of the existing disabled 0.6.0 installation. [Prior editor experiments](FEASIBILITY_TEST_REPORT.md#editor-suite-results) separately cover selected prompt, terminal, patch and continuation behavior. CLI 0.172.0 lacks the tested native failure policy. Actual login startup, notification display and approval, authenticated background polling and live enforcement with the corrective build have not been verified. Local event records describe JSON emitted by CQG and do not authenticate the caller or confirm delivery.

## Rehearse locally

```bash
python3 -m codex_quota_guard setup --rehearsal
```

This stages an unarmed hook and creates a disposable user-level editor profile and quota store under `/tmp`. The output names the target `hooks.json`, lists the four declarations, and provides an approval fingerprint. Keep the test editor profile idle while applying or removing declarations. Use synthetic data exclusively. After reviewing the output, substitute the printed directory and approval fingerprint below.

```bash
python3 -m codex_quota_guard --directory "$DEMO" setup --approve "$APPROVAL"
python3 -m codex_quota_guard --directory "$DEMO" status
python3 -m codex_quota_guard --directory "$DEMO" thresholds weekly 75 80 85
python3 -m codex_quota_guard --directory "$DEMO" refresh --sample 30 85
python3 -m codex_quota_guard --directory "$DEMO" resume --sample 30 70
python3 -m codex_quota_guard --directory "$DEMO" disable
python3 -m codex_quota_guard --directory "$DEMO" uninstall
```

- `setup` with a disposable directory and no approval prints a new preview. The approval binds the paths, input configuration fingerprints, hook declarations and artifact digests. Edited input requires a new preview.
- `status` reads local state and reports freshness. It performs no quota read. `installed` describes the recorded hook declarations. `armed` remains false.
- `thresholds` sets warning, checkpoint and suspension in ascending percentages consumed for one window. Defaults are 80, 85 and 90 for each window. A change discards the previous cache and preserves the latch and checkpoint.
- `refresh --sample` takes synthetic five-hour and weekly usage percentages in that order. `resume --sample` explicitly requests recovery with a fresh observation. The JSON result distinguishes command success from `synthetic_allows_operation`. No command resumes a Codex turn.
- `disable` removes owned declarations. `uninstall` additionally removes the matching staged hook and owned quota record. The disposable directory, lock files and uninstalled receipt remain available for inspection.
- Rollback uses an ownership receipt and before/after fingerprints. On a publication error it can restore the in-memory before image while the installed fingerprint still matches. After interruption, retry `disable` to finish removal when the receipt and file agree. Existing hook group positions and native trust state are preserved. If owned definitions were moved or changed, or removal would reindex unrelated entries, resolve the conflict manually after inspecting the file. A successful merge or removal can change JSON formatting.

The rehearsal hook emits a fixed unarmed response. Native trust and live adapter qualification are separate, authorized steps in the [controlled local procedure](FEASIBILITY_TEST_REPORT.md#phase-71-controlled-local-qualification).

## Inspect a prospective deployment

```bash
python3 -m codex_quota_guard setup \
  --editor-profile "$EDITOR_PROFILE" --reader-profile "$DEDICATED_PROFILE" \
  --review "$REVIEW_DIRECTORY"
```

The two profiles must be separate, existing private directories. The command can reuse the previously authorized reader path by verifying directory identity and the narrow reader configuration used in Phase 5.1. It neither signs in nor queries the account. The editor preflight checks the user-level hook files and rejects inline hooks and an explicitly disabled hook feature. Effective managed, project and plugin layers still require review in the isolated editor before deployment. No project enrollment is involved in the user-level declaration.

The optional review directory contains owner-only `cqg-approval.json` with `editor`, `extension`, `runtime` and `files`. For the current candidate, the file map pins `python3`, `guard.pyz`, `extension.vsix` and the complete `native/` inventory derived from the signed VSIX. The host editor, system Python and reviewed Guard archive are separate trust inputs. An artifact or version change calls for renewed review. [Phase 7.1 artifact evidence](FEASIBILITY_TEST_REPORT.md#independent-artifact-verification)

### Dedicated reader configuration

The qualified `0.176.0-alpha.10` reader requires these exact bytes, including the final newline.

```toml
cli_auth_credentials_store = "file"
[analytics]
enabled = false
[skills.bundled]
enabled = false
[features]
plugins = false
remote_plugin = false
```

The runtime can synchronize installed plugins automatically at startup and populate `plugins/` under its Codex home. Guard rejects the entire layer, including empty directories and symbolic links. For an existing reader, keep it idle and obtain approval for the profile change. Preserve the old TOML in a private backup and move `plugins/` intact to a private location outside the reader profile. Keep the reader directory identity and use the exact configuration above as part of the reviewed update. [Tagged upstream startup sync](https://github.com/openai/codex/blob/rust-v0.176.0-alpha.10/codex-rs/core-plugins/src/manager.rs#L3140-L3157)

## Requalify after a version or artifact change

1. Keep the existing deployment disabled. Retain its state and approval for inspection. Current approvals bind the editor and reader directory identities, release version and artifact pins. Copying an old approval to a different release or directory does not transfer it.
2. Select the target editor, extension and runtime together. Review new versions and digests against independently trusted evidence. Keep the staged package, native inventory and interpreter outside writable project locations. An unlisted version requires explicit compatibility review in the code.
3. Run the same deployment preview after staging the reviewed release. A private `cqg-deployment.json`, when present, adds the exact unarmed command declarations. Its version-1 fields bind the release generation, the two absolute profile paths and their device/inode pairs, the local pairing and allowed models, and both threshold sets. Use synthetic pairing until real-data retention is approved. A preview fingerprint has no effect on the production qualification gate.
4. Qualify the exact version in the disposable local editor. Apply native hook review only to the approved disposable definitions. Keep a previous latch intact and verify fresh data through explicit recovery before relying on any coverage. [Editor procedures](FEASIBILITY_TEST_REPORT.md#phase-71-controlled-local-qualification)

## Terminal installation

The remaining shadow procedures describe the earlier observation-only workflow. For live hooks and the login service use [Linux enforcement](#linux-enforcement).

Run the default installer from a terminal in the reviewed checkout.

```bash
bash install-shadow.sh
cqg status
cqg refresh --model gpt-6.2-sol
```

The terminal installer never needs the VS Code executable, extension registry or a running editor. It uses a locally staged Codex executable and its signed native inventory, independently verified against the qualified VSIX. The VSIX is a distribution artifact for the reader. It can be supplied from any trusted local path and does not have to be installed in VS Code. Interactive terminal observation allows up to 12 seconds per integrity pass. The hook budgets, RPC deadline and sample freshness rules are unchanged. For a first installation with a prepared dedicated reader and a separately verified VSIX, use the following form.

```bash
bash install-shadow.sh --reader-profile "$READER_PROFILE" --vsix "$VSIX"
```

Use the [dedicated reader configuration](#dedicated-reader-configuration) and sign in through the verified official runtime before approving pairing. A terminal installation maintains a local observation store. Automatic responses to editor or Codex CLI events require a separately qualified hook integration. Upstream changes that affect the pinned App Server or the quota protocol may still require a reader review.

On an existing shadow installation, the default command updates just the operator launcher and its digest-pinned bundle. It reuses the recorded reader, binding, thresholds and state. It preserves the hook declarations and their original bundle. If the reader needs the known profile repair, the installer requests approval and keeps a private `.cqg-reader-backup-*` in the managed root. Old hook code may need a separate update to use the repaired profile.

## Optional VS Code hooks

The first local release supports shadow only. Select the actual idle IDE profile, the separately authorized idle reader profile and the VSIX matching the signed qualification pin. Reuse the qualified reader profile when its account and configuration still match. Real-data pairing and publication of user-level declarations each require explicit approval.

For the default local profiles on the qualified host, run the [guided installer](../install-shadow.sh) from a terminal in the reviewed checkout.

```bash
bash install-shadow.sh --hooks
```

Use `bash install-shadow.sh --hooks --plan` for a read-only hook diagnosis. A terminal run selects the recorded local release pins by default. To select a different reviewed Guard build, supply its full commit, independently reproduced Guard SHA-256 and trusted Python SHA-256. A fresh setup accepts the verified VSIX path as an optional fourth argument. A standalone binding has no editor target. Use a separately reviewed editor deployment to attach hooks to that environment.

The installer checks the four owned declarations against the ownership receipt. It keeps matching declarations for the same bundle and can restore a missing launcher without editing hooks. A bundle upgrade with the same qualified native release and Python preserves pairing, thresholds, diagnostics and the persisted quota decision state. It invalidates the quota cache so the next refresh samples with the new release. Close VS Code and keep the reader idle. Review the release and approve the update when prompted. The procedure replaces the owned groups in their existing positions and leaves unrelated hooks and native trust configuration intact. VS Code asks for approval of the four revised Guard commands.

The migration keeps a private backup in `.cqg-backup-*` within the managed root. It moves the old reader's `plugins/` directory intact into that backup if present and accepts only the recognized exact reader configurations. If interrupted after approval, run the same installer command with the same release to complete the recorded migration. If the installer reports a conflict, keep the backup and resolve the conflicting change before retrying. The existing `cqg disable` command removes the newly owned declarations when the migration has completed.

First installation checks the actual extension version and preserves the native trust receipts and unrelated hooks. It stages the release privately, requests account pairing and asks for separate approval of the installation preview. After application, approve the new declarations in native hook review. Use the absolute launcher path if `~/.local/bin` is absent from your shell PATH.

```bash
cqg status
cqg refresh --model gpt-6.2-sol
cqg disable
```

`cqg status` shows each percentage consumed, local reset time, sample freshness, mode and last simulated decision. It performs no quota read. `cqg status --help` describes the underlying status options. The hook can use the installed system `notify-send` over the owner-private local session bus. Each window and reset period emits at most one notice per severity reached. Failure to deliver is silent and has no effect on a hook decision. The hook sends fixed quota summaries and uses no prompt, project or account identifiers. Shadow mode has no quota suspension to override. `resume` performs a validated latch recovery in enforcement, and `disable` removes only the Guard declarations.

### Manual installation with other profile paths

Set `REVIEWED_COMMIT` to the approved full Git commit ID, `EDITOR_PROFILE` and `READER_PROFILE` to the absolute profile paths, and `VSIX` to the absolute path of the verified VSIX. Start from the trusted repository. The deployment root below must be fresh. The private source export and deployment directories belong on durable local storage.

```bash
set -euo pipefail
umask 077
MANAGED="$HOME/.local/state/cqg-release-1"
mkdir -m 700 -- "$MANAGED"
mkdir -m 700 -- "$MANAGED/home" "$MANAGED/packages" "$MANAGED/source"
git archive "$REVIEWED_COMMIT" | tar -xf - -C "$MANAGED/source"
cd -- "$MANAGED/source"
/usr/bin/python3 -Es -m experiments.phase5.qualify_identity "$MANAGED" --stage-release "$VSIX"
sha256sum -- "$MANAGED/packages/guard.pyz" "$MANAGED/packages/python3" "$MANAGED/packages/extension.vsix"
/usr/bin/python3 -Es -m codex_quota_guard --managed "$MANAGED" enroll \
  --editor-profile "$EDITOR_PROFILE" --reader-profile "$READER_PROFILE"
```

Compare the staged hashes with independently approved values for the exact reviewed Guard commit, trusted system Python and signed VSIX. Reproduce `guard.pyz` separately from the reviewed source. The enrollment preview prints the release generation that binds all staged digests. Set `REVIEWED_RELEASE` to that value after the comparison. Confirm the IDE and dedicated reader use the intended user, billing workspace and meter, then authorize one read and local salted pairing. Keep the editor closed during setup. Review all effective hook layers first. Preserve a private backup of any existing, reviewed non-credential `hooks.json` under the managed root before approving publication.

```bash
/usr/bin/python3 -Es -m codex_quota_guard --managed "$MANAGED" enroll \
  --editor-profile "$EDITOR_PROFILE" --reader-profile "$READER_PROFILE" \
  --reviewed-release "$REVIEWED_RELEASE" --confirm-pairing
/usr/bin/python3 -Es -m codex_quota_guard --managed "$MANAGED" setup --shadow
```

Review the exact four shadow declarations and target from the setup preview. Set `PREVIEW` to the printed setup fingerprint and apply only after explicit approval of that change.

```bash
/usr/bin/python3 -Es -m codex_quota_guard --managed "$MANAGED" setup --shadow --approve "$PREVIEW"
/usr/bin/python3 -Es -m codex_quota_guard --managed "$MANAGED" status
```

In the editor, inspect and approve the four exact declarations through native hook review. After a normal turn, use `status` to check the fresh cached windows. Confirm the IDE pairing again after any account, workspace or provider change. This procedure installs only shadow declarations.

```bash
/usr/bin/python3 -Es -m codex_quota_guard --managed "$MANAGED" thresholds weekly 75 80 85
/usr/bin/python3 -Es -m codex_quota_guard --managed "$MANAGED" refresh --model gpt-6.2-sol
```

`status` reads local state. Shadow maintains a separate cache and the last three diagnostic fields. Either `gpt-6.2-sol` or `gpt-6.2-astra` selects the same bound account meter. Treat absent windows as unmeasured, for example when no matching event has arrived or the sample has expired.

## Emergency rollback

For the standard Linux installation use `cqg disable` first. The independent command below also removes the matching user unit from the standard installation. If the service manager is unavailable, check the reported result and retry after login. If ownership conflicts block removal, stop the CQG unit and use native review to disable the affected entries. Keep private backups for inspection. Never overwrite later user changes with an old configuration. The paired profile and historical backups remain under your control.

For emergency disable, quiesce the affected editor and run this command from the trusted checkout, independently of the installed hook bundle and runtime.

```bash
/usr/bin/python3 -Es -m codex_quota_guard --managed "$MANAGED" rollback
```

`disable` is equivalent. Rollback removes exact owned declarations using the private receipt, preserves unrelated hooks and leaves the latch intact. Open a fresh editor window after rollback to discard old hook discovery. If the receipt or hook definitions conflict, use the native hook review UI to disable only the Guard entries and inspect the conflict manually. `uninstall` additionally removes validated Guard-owned quota state, the shadow diagnostic and desktop notice markers. Reviewed artifacts, the operator launcher, the official reader profile and native trust state remain user-owned.
