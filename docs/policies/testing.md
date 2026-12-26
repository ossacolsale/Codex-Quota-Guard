# Testing Policy

## Testing requirements

Tests SHOULD use the Python standard library testing facilities.

Tests MUST use synthetic non-secret fixtures, including synthetic quota values and simulated interfaces.

Tests MUST NOT require:

- Real account credentials.
- Real OAuth tokens.
- Real API keys.
- Exhaustion of actual user quotas.
- Unapproved external network access.
- Modification of production Codex settings.

Security regression tests MUST cover relevant abuse cases.

Platform-specific behavior MUST be tested before compatibility is claimed.

Unsupported or untested environments MUST be identified explicitly.

## Security regression coverage

All security-sensitive functionality MUST have automated tests. Security-sensitive components MUST undergo regression testing.

Testing MUST include, where applicable:

- Malformed quota responses.
- Missing quota information.
- Stale state.
- Invalid configuration.
- Concurrent access.
- Symbolic link manipulation.
- Path traversal.
- Executable substitution.
- Command injection.
- Prompt injection.
- Corrupted checkpoint data.
- Hook recursion.
- Subprocess timeout handling.
- Unauthorized update attempts.
- Accidental sensitive logging.

Security tests MUST NOT expose actual user credentials.

## Integration and evidence

Report simulations, controlled integration tests, and source review as distinct forms of evidence. Mark support and security controls as verified only when the evidence covers the stated behavior and target environment.

Apply the [security validation strategy](../../THREAT_MODEL.md#13-security-validation-strategy) and [planned security controls](../../THREAT_MODEL.md#11-planned-security-controls) when evaluating evidence.

## Acceptance criteria

Before production implementation or the first stable release, apply the [implementation acceptance criteria](../../THREAT_MODEL.md#14-acceptance-criteria-for-implementation) and [release validation strategy](../../THREAT_MODEL.md#13-security-validation-strategy).
