# Runtime Policy

These requirements describe intended behavior. Native hook and quota capabilities require verification for each target runtime.

## Quota policy

Monitor supported quota windows independently.

The initial proposed thresholds, expressed as percentages of quota consumed, are:

| State | Usage consumed |
|---|---:|
| Normal | Below 80% |
| Warning | At least 80% |
| Checkpoint | At least 85% |
| Suspension | At least 90% |

These thresholds MUST be configurable and validated.

Suspension MUST be triggered when any monitored required quota window reaches its configured suspension threshold.

The system MUST distinguish:

- Known fresh quota data.
- Stale quota data.
- Missing quota data.
- Invalid quota data.
- Unsupported quota windows.
- Authentication unavailable.
- Quota reset detected.

Unknown usage MUST NOT be represented as zero usage.

Expired timestamps MUST NOT be treated as proof that a quota has reset.

Quota percentages MUST NOT be confused with percentages remaining.

The guard MUST NOT assume that all quota windows have identical reset behavior.

Quota decisions MUST use validated and sufficiently fresh data.

Quota responses MUST be checked for:

- Expected structure.
- Appropriate data types.
- Valid percentage ranges.
- Supported quota windows.
- Timestamp validity.
- Freshness.
- Consistency with documented protocol semantics.

Unexpected or invalid responses MUST NOT silently authorize further guarded operations.

The project MUST document the residual risk arising from delayed updates, concurrent usage, and quota changes during active model requests.

For official quota sources and local fallback constraints, see [official Codex interfaces](security-boundaries.md#official-codex-interfaces). For cache freshness and concurrent sessions, apply [T-008](../../THREAT_MODEL.md#t-008--stale-quota-information) and [T-009](../../THREAT_MODEL.md#t-009--concurrent-session-race-condition).

## Failure handling

The project MUST implement explicitly documented failure modes.

The default security posture is conservative.

When quota data cannot be trusted, the system MUST NOT silently report that operations are safe.

For supported blocking hooks, the default policy SHOULD prevent new guarded operations after bounded retry attempts when required quota information is unavailable.

Any optional fail-open policy MUST require explicit user configuration and clearly communicate its risks.

Failure handling MUST NOT cause:

- Infinite retry loops.
- Unbounded waiting.
- Repeated prompt injection.
- Recursive hook execution.
- Uncontrolled subprocess creation.
- Destructive cleanup.
- Permanent deadlocks.

A documented manual recovery and disable mechanism MUST be provided.

## Suspension behavior

When a suspension threshold is reached:

- Record the triggering condition.
- Preserve existing user work.
- Create a minimal local checkpoint.
- Block new operations where supported.
- Provide clear suspension instructions to the model where supported.
- Avoid unnecessary model requests.
- Prevent repeated automatic continuation.
- Report whether suspension was actually enforced.

The guard MUST distinguish between:

- Advisory instruction.
- Tool-level blocking.
- Prompt-level blocking.
- Confirmed turn interruption.

An advisory instruction MUST NOT be presented as a guaranteed interruption.

The guard MUST NOT claim that an active request has been interrupted unless this is confirmed through a supported mechanism.

Manual task resumption MUST remain under the user's control.

The guard MUST NOT automatically:

- Delete files.
- Roll back source code.
- Reset Git history.
- Stash user changes.
- Kill unrelated processes.
- Restart VS Code.
- Disable unrelated hooks.

The guard MUST accurately report whether an operation was blocked, an instruction was delivered, or a turn was actually interrupted.

Graceful suspension is not equivalent to guaranteed termination of every in-flight operation.

For hook input validation and response formats, apply [TB-02](../../THREAT_MODEL.md#tb-02--native-hook-input-and-output). For local state and locking, consult [filesystem security](data-handling.md#filesystem-security).

## Capabilities and verification

Use the [open architectural questions](../../THREAT_MODEL.md#12-open-architectural-questions) and [acceptance criteria](testing.md#acceptance-criteria) to establish what can be claimed.
