# Data Handling Policy

## Local data security

The project MUST minimize collected and persisted data.

Only data necessary for quota monitoring, suspension, diagnostics, and manual recovery may be retained.

Persistent files MUST use restrictive permissions supported by the host operating system.

Sensitive or unnecessary information MUST NOT be collected merely because it is available.

Retention policies MUST prevent unbounded accumulation of local data.

## Filesystem security

The guard MUST write only to explicitly designated application directories and user-approved locations.

Implementations MUST consider:

- Path traversal.
- Symbolic link attacks.
- Windows reparse points where applicable.
- File ownership.
- Restrictive permissions.
- Atomic writes.
- Concurrent access.
- File locking.
- Temporary file safety.
- Corrupted state.
- Unexpected file replacement.

Secrets MUST NOT be stored in guard-managed files.

Application state and logs MUST be excluded from Git.

The guard MUST NOT modify unrelated user files.

Apply [TB-03](../../THREAT_MODEL.md#tb-03--local-filesystem), [T-009](../../THREAT_MODEL.md#t-009--concurrent-session-race-condition), and [T-011](../../THREAT_MODEL.md#t-011--path-traversal-and-symbolic-link-abuse).

## Checkpoint requirements

Checkpoints MUST be local, minimal, and privacy-preserving.

Permitted checkpoint metadata MAY include:

- Timestamp.
- Guard version.
- Session identifier.
- Workspace identifier.
- Triggering quota window.
- Validated quota percentages.
- Known reset timestamps.
- Suspension reason.
- Minimal operational state.

Checkpoints MUST NOT contain:

- Authentication material.
- Complete prompts.
- Conversation transcripts.
- Source code snapshots.
- Command output containing sensitive information.
- Environment dumps.
- Unnecessary personal information.

A checkpoint MUST NOT be described as a complete restorable session unless that capability has been verified.

The guard MUST NOT automatically commit, stash, reset, clean, revert, or otherwise modify the user's Git working tree.

For checkpoint schema and tamper resistance, apply [T-010](../../THREAT_MODEL.md#t-010--checkpoint-manipulation).

## Logging and diagnostics

Logging MUST be minimal and local.

Logs MUST NOT include credentials, full prompts, source code, environment dumps, or complete session transcripts.

Untrusted data MUST be sanitized before logging.

Logging MUST use bounded retention and file sizes.

Diagnostics MUST avoid accessing unrelated files.

Error messages SHOULD identify the failing component without exposing sensitive data.

For log fields, sanitization, and leakage prevention, apply [T-012](../../THREAT_MODEL.md#t-012--sensitive-data-leakage-through-logs).
