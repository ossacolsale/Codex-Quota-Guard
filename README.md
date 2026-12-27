# Codex Quota Guard

**Protect your quota. Preserve your progress. Stay in control.**

A lightweight, security-first quota monitoring and graceful suspension system for OpenAI Codex, targeting both the VS Code extension and Codex CLI.

## Linux 0.6.5 — release candidate

This opt-in Linux build adds a user-level systemd monitor, desktop notifications and synchronous Codex hooks. It uses the official App Server to read the paired account's five-hour and weekly windows. Monitoring works with the editor closed and sends no model requests. This is a release candidate with limited runtime evidence, not an independently audited stable release.

### Install or update

1. Download the tested Linux ZIP from [Releases](https://github.com/ossacolsale/Codex-Quota-Guard/releases) (not GitHub's automatic source archive). Verify it against an independently trusted release checksum and extract it.
2. Close Codex and VS Code; open a terminal in the extracted directory.
3. Run as your desktop user:

```bash
bash install.sh
```

The wizard checks local prerequisites, verifies the qualified Codex archive, prepares a dedicated profile, guides official sign-in and pairing, and shows the activation preview. It reuses existing approvals and settings on updates. Missing prerequisites are explained before any installation changes: on supported APT/pacman systems it derives the Python pin from trusted package evidence; otherwise a reviewed pin is required. If the exact qualified local VSIX is unavailable, obtain it from the official extension distribution and place it beside the installer as `codex.vsix`. No automatic binary downloads. See [first-time installation](docs/OPERATIONS.md#installation-requirements-and-updates).

For a read-only check, use `bash install.sh --plan`. A reviewed Git checkout also works, including a shallow checkout whose committed source reproduces the pinned archive.

Version 0.6.5 adds this guided first-installation flow without changing quota or hook policy. The new-host sign-in and full native enforcement path still require real-client testing. Version 0.6.4 changes packaging and host-specific installation approval, and recovers interrupted quota refreshes in the monitor after a verified reader lease and a fresh account-bound observation. Other security holds still require explicit recovery; no task resumes automatically. Version 0.6.3 separates account quota reads from model selection. It supports GPT-6.3 Astra when the paired meter inventory is compatible, and operator qualification of future shared-meter models. Temporary reader failures can reuse a low-usage sample within its original freshness budget. To explicitly extend that budget by up to 120 seconds (for example, run `cqg grace 60`) after installation. The default extension is zero and `cqg grace 0` restores it. The status shows the reason for a quota hold, security hold, model incompatibility or temporary read failure.

Confirm the installation and review the ten CQG commands in Codex with `/hooks`. Open a new session. Check `cqg status` for service state, sample freshness, configured hooks, recorded native trust, local responses and override expiry. The monitor independently checks the installed user-level hook declarations and their local trust receipts at startup and every 30 seconds, and alerts on pending review, disabled hooks or unavailable verification. A matching receipt indicates local approval for the reviewed runtime hash format. Actual client execution still needs verification. Fresh verified availability automatically restores admission to subsequent operations. The user starts any subsequent work. Use `cqg resume` for explicit recovery after a security hold or to obtain a current decision. Use `cqg override --minutes 15` only if you accept possible extra credit charges, then confirm on the desktop. `cqg override off` revokes the grant.

CQG requests a block at supported native boundaries. Already admitted work and some model requests can continue. Use the owning Codex client's Stop control for a running turn. A local response alone cannot establish that Codex acted on it.

See [installation, limits, recovery and rollback](docs/OPERATIONS.md#linux-enforcement) for the pinned interpreter and runtime, migration from shadow, first-time pairing and the verification scope.

## Security by design

Security and privacy are core requirements, not optional features.

- No direct access to authentication files.
- No direct access to OAuth tokens or API keys.
- No third-party telemetry.
- Python standard library with the official local runtime, systemd user manager and optional desktop notification client.
- No automatic software updates.
- No remote code execution through downloaded scripts.
- No automatic model switching.
- No automatic task resumption.
- No direct external HTTP requests from the guard.
- Official Codex interfaces for quota retrieval.
- Explicit user approval for configuration changes.
- Auditable and reproducible installations.

## Default thresholds

| Stage | Usage consumed | Action |
|---|---:|---|
| Normal | Below 80% | Continue normally |
| Warning | 80% | Notify the user and provide a deduplicated advisory |
| Checkpoint | 85% | Save minimal local quota metadata |
| Suspension | 90% | Latch suspension and deny supported operations |

Configure each window separately with `cqg thresholds`. Either window can trigger suspension.

## Design principles

1. Security first.
2. Minimal privileges.
3. Minimal dependencies.
4. Predictable behavior.
5. Fail-safe operation.
6. User-controlled execution.
7. Transparent and auditable source code.

## Compatibility

This installer targets a local x86-64 Linux desktop with systemd. The [runtime evidence](docs/OPERATIONS.md#verification-scope) distinguishes native discovery, synthetic decisions and prior editor tests. Remote sessions and other operating systems are outside the tested scope. Windows CI verifies platform-independent quota logic and package reproducibility only. Native Windows installation and enforcement are not available; they need a separate port and real-client qualification.

## Disclaimer

Codex Quota Guard is an independent, unofficial project. It is not affiliated with, endorsed by, or maintained by OpenAI.

The project does not bypass, extend, or circumvent OpenAI usage limits.

## License

MIT License.
