# Codex Quota Guard — Threat Model

## 1. Document status

Status: Initial architectural threat model.

Scope: Proposed Codex Quota Guard architecture.

Implementation status: Not yet implemented or verified.

This document identifies foreseeable security threats, trust boundaries, proposed mitigations, and residual risks.

All mitigations described below are planned requirements unless explicitly marked as implemented and verified.

## 2. Methodology

The project uses a lightweight threat modeling approach informed by STRIDE:

- Spoofing.
- Tampering.
- Repudiation.
- Information disclosure.
- Denial of service.
- Elevation of privilege.

Supply-chain security, privacy, and AI-specific threats are additionally considered.

Threat modeling MUST be updated when architectural decisions change.

## 3. System scope

The proposed system consists of:

- Official Codex runtime.
- Official Codex VS Code extension.
- Codex CLI where supported.
- Native Codex hooks.
- Local quota guard process.
- Quota retrieval adapter.
- Local configuration.
- Quota cache.
- Suspension state.
- Minimal checkpoints.
- Local logs.
- Installer and uninstaller.
- Source repository.
- Release distribution process.

Specific architecture and protocol choices remain subject to technical validation.

## 4. Proposed data flow

    User
      |
      v
    Official Codex Runtime <----> Official OpenAI Services
      |
      | Documented lifecycle events and quota interfaces
      v
    Codex Quota Guard
      |
      +----> Validated Quota State
      |
      +----> Local Configuration
      |
      +----> Suspension Decision
      |
      +----> Minimal Checkpoint
      |
      +----> Sanitized Local Logs
      |
      v
    Supported Hook Response or Interruption Interface

The guard does not directly participate in authentication.

The guard does not directly initiate external network connections.

The official Codex runtime may perform its documented service communication.

## 5. Assets requiring protection

| Asset | Protection objective |
|---|---|
| OpenAI authentication credentials | Confidentiality |
| User source code | Confidentiality and integrity |
| Codex configuration | Integrity and availability |
| Hook configuration | Integrity |
| Guard executable | Integrity |
| Python interpreter | Integrity |
| Quota information | Integrity and freshness |
| Suspension state | Integrity |
| Checkpoints | Integrity and privacy |
| Local logs | Confidentiality and integrity |
| GitHub repository | Integrity |
| Release artifacts | Authenticity and integrity |
| User development sessions | Availability |
| User consent | Preservation of control |

Authentication credentials are explicitly outside the guard's permitted data access scope.

## 6. Threat actors

Consider the following potential threat actors:

- Malicious third-party package maintainers.
- Compromised project contributors.
- Attackers controlling GitHub accounts.
- Malicious dependency publishers.
- Attackers distributing modified release artifacts.
- Malicious local processes.
- Malicious repository content.
- Prompt injection attackers.
- Users or processes modifying configuration incorrectly.
- Attackers controlling untrusted runtime input.
- Attackers attempting to bypass suspension policy.

A fully compromised operating system is outside the project's realistic protection guarantees, but remains a documented residual risk.

## 7. Trust boundaries

### TB-01 — Official Codex runtime

The official runtime is trusted to manage its own authentication.

The guard MUST NOT retrieve its authentication material.

Runtime responses MUST still be validated as input data.

### TB-02 — Native hook input and output

Hook input crosses a trust boundary.

All input MUST be schema-validated and treated as potentially malformed or hostile.

Only documented hook response formats may be emitted.

### TB-03 — Local filesystem

Configuration, cache, checkpoints, logs, and executable files may be modified by other local processes.

Filesystem contents MUST NOT be assumed trustworthy solely because they are local.

### TB-04 — Executable discovery

Executable names and PATH entries may resolve to unintended or malicious programs.

Executable identity and provenance require validation appropriate to the platform.

### TB-05 — GitHub and release distribution

Repository contents, tags, release assets, CI workflows, and contributor changes are software supply-chain inputs.

They MUST NOT be automatically trusted merely because they originate from GitHub.

### TB-06 — AI context

The AI model's context may contain untrusted content originating from repositories, tool output, logs, or external documents.

Untrusted content MUST NOT be promoted into privileged instructions.

### TB-07 — Concurrent sessions

Multiple Codex sessions may operate simultaneously and share quota information.

State coordination requires explicit concurrency controls.

### TB-08 — User approval

Security-sensitive changes require explicit maintainer or end-user authorization.

A model or automated process MUST NOT fabricate, infer, or bypass required approval.

## 8. Risk assessment methodology

Likelihood:

- Low: requires uncommon conditions or significant access.
- Medium: feasible under realistic conditions.
- High: readily exploitable or exposed through normal operation.

Impact:

- Low: limited disruption.
- Medium: meaningful degradation or recoverable data impact.
- High: significant confidentiality, integrity, or availability loss.
- Critical: account compromise, arbitrary code execution, or major compromise of user assets.

Risk priorities are preliminary estimates based on architectural assumptions.

They MUST be revised after implementation and testing.

## 9. Threat register

### T-001 — Direct credential theft

Category: Information disclosure.

Likelihood: Medium.

Impact: Critical.

Risk priority: Critical.

Threat:

The guard, a malicious modification, or a dependency reads Codex authentication files and extracts OAuth credentials.

Required mitigations:

- Prohibit direct credential access.
- Use official runtime interfaces.
- Eliminate third-party runtime dependencies.
- Review filesystem access paths.
- Add security regression tests.
- Reject credential-based fallback implementations.

Residual risk:

Processes running with equivalent host permissions may technically access credentials outside the guard's intended behavior. Repository policy alone is not an operating system access control.

### T-002 — Malicious software update

Category: Tampering and elevation of privilege.

Likelihood: Medium.

Impact: Critical.

Risk priority: Critical.

Threat:

A compromised maintainer account or malicious contributor publishes a modified release containing harmful code.

Required mitigations:

- No automatic updates.
- Pin installations to reviewed revisions.
- Verify artifact integrity against trusted metadata.
- Protect release workflows.
- Review changes before upgrading.
- Adopt signed release provenance where feasible.

Residual risk:

A user may manually approve a malicious update or trust compromised integrity metadata.

### T-003 — Dependency compromise

Category: Tampering.

Likelihood: Medium.

Impact: Critical.

Risk priority: Critical.

Threat:

A runtime, development, or CI dependency introduces malicious code.

Required mitigations:

- Standard-library-only runtime.
- Minimize development dependencies.
- Pin approved dependencies.
- Pin GitHub Actions to immutable reviewed commits.
- Review transitive dependencies.
- Avoid remote installers.

Residual risk:

The Python interpreter, operating system components, and official Codex runtime remain external dependencies.

### T-004 — Malicious executable substitution

Category: Spoofing and elevation of privilege.

Likelihood: Medium.

Impact: Critical.

Risk priority: Critical.

Threat:

A malicious executable impersonates the official Codex binary or Python interpreter.

Required mitigations:

- Validate executable discovery.
- Prefer explicit trusted executable paths.
- Avoid untrusted PATH resolution.
- Document platform-specific provenance checks.
- Reject suspicious executable locations where practical.

Residual risk:

A locally compromised trusted executable may evade basic path and integrity checks.

### T-005 — Command injection

Category: Tampering and elevation of privilege.

Likelihood: Medium.

Impact: Critical.

Risk priority: Critical.

Threat:

Untrusted hook input, configuration, or workspace metadata is interpolated into shell commands.

Required mitigations:

- Use structured subprocess argument lists.
- Avoid shell execution.
- Validate input.
- Do not evaluate configuration expressions.
- Apply subprocess timeouts.
- Test hostile argument values.

Residual risk:

Underlying platform and executable argument parsing differences may introduce unexpected behavior.

### T-006 — Prompt injection

Category: Tampering and elevation of privilege.

Likelihood: High.

Impact: High.

Risk priority: High.

Threat:

Untrusted text from hook payloads, logs, repository files, or quota responses manipulates model behavior.

Required mitigations:

- Treat external text as untrusted.
- Use fixed trusted suspension templates.
- Insert only validated structured values.
- Separate data from instructions.
- Avoid embedding raw tool output in prompts.

Residual risk:

Model compliance with advisory suspension instructions cannot be guaranteed.

### T-007 — Quota response spoofing

Category: Spoofing.

Likelihood: Medium.

Impact: High.

Risk priority: High.

Threat:

An attacker or malfunctioning component supplies fabricated quota values, causing premature suspension or quota exhaustion.

Required mitigations:

- Validate response schemas.
- Verify source identity where feasible.
- Reject malformed percentages.
- Distinguish quota windows.
- Track freshness.
- Use conservative failure handling.

Residual risk:

A compromised trusted runtime may provide valid-looking false data.

### T-008 — Stale quota information

Category: Tampering and denial of service.

Likelihood: High.

Impact: High.

Risk priority: High.

Threat:

Cached quota information no longer reflects actual account usage.

Required mitigations:

- Define bounded cache freshness.
- Record observation timestamps.
- Distinguish stale and fresh data.
- Refresh quota information when required.
- Handle concurrent account usage.
- Never interpret unknown usage as zero.

Residual risk:

Usage may change between quota observation and the next guarded operation.

### T-009 — Concurrent session race condition

Category: Tampering and denial of service.

Likelihood: High.

Impact: High.

Risk priority: High.

Threat:

Multiple sessions simultaneously consume remaining quota or corrupt shared state.

Required mitigations:

- Implement bounded file locking.
- Use atomic writes.
- Coordinate shared cache access.
- Validate state transitions.
- Prevent duplicate suspension handling.
- Test multi-process scenarios.

Residual risk:

Local coordination cannot fully account for independent devices or unrelated clients using the same account.

### T-010 — Checkpoint manipulation

Category: Tampering.

Likelihood: Medium.

Impact: High.

Risk priority: High.

Threat:

A modified checkpoint misrepresents suspension state or influences subsequent model instructions.

Required mitigations:

- Validate checkpoint schemas.
- Store minimal structured metadata.
- Avoid executable content.
- Use atomic writes.
- Apply restrictive permissions.
- Never interpret checkpoint text as trusted instructions.

Residual risk:

A process with equivalent filesystem privileges may modify local checkpoint files.

### T-011 — Path traversal and symbolic link abuse

Category: Tampering and elevation of privilege.

Likelihood: Medium.

Impact: High.

Risk priority: High.

Threat:

An attacker redirects file operations outside the guard's intended directories.

Required mitigations:

- Validate target paths.
- Account for symlinks and platform-specific reparse points.
- Use safe file creation mechanisms.
- Avoid predictable temporary files.
- Minimize check-then-use race conditions.
- Test hostile filesystem layouts.

Residual risk:

Portable filesystem protections differ between operating systems.

### T-012 — Sensitive data leakage through logs

Category: Information disclosure.

Likelihood: Medium.

Impact: High.

Risk priority: High.

Threat:

Logs accidentally include credentials, prompts, source code, or private session metadata.

Required mitigations:

- Log only allowlisted fields.
- Avoid raw payload logging.
- Sanitize errors.
- Apply retention limits.
- Exclude logs from Git.
- Test sensitive input handling.

Residual risk:

Diagnostic tooling or third-party components outside the guard may log sensitive data independently.

### T-013 — Denial of service through hook recursion

Category: Denial of service.

Likelihood: Medium.

Impact: High.

Risk priority: High.

Threat:

Hooks recursively invoke processes or trigger repeated model requests.

Required mitigations:

- Implement recursion prevention.
- Use bounded timeouts.
- Make suspension operations idempotent.
- Limit retries.
- Prevent repeated prompt injection.
- Provide a manual disable mechanism.

Residual risk:

Unexpected runtime lifecycle behavior may cause integration failures.

### T-014 — Configuration tampering

Category: Tampering.

Likelihood: Medium.

Impact: High.

Risk priority: High.

Threat:

An attacker modifies thresholds, enables unsafe policies, or disables suspension.

Required mitigations:

- Validate configuration.
- Use restrictive file permissions.
- Make security-sensitive settings visible.
- Avoid hidden configuration overrides.
- Document configuration precedence.
- Provide optional trusted-baseline integrity checks.

Residual risk:

A process with equivalent user privileges may modify both configuration and guard code.

### T-015 — Unauthorized task resumption

Category: Tampering.

Likelihood: Medium.

Impact: High.

Risk priority: High.

Threat:

A suspended task resumes automatically without user approval.

Required mitigations:

- Prohibit automatic task resumption.
- Separate quota reset detection from task execution.
- Require explicit user action.
- Persist suspension state appropriately.
- Test restart and reset scenarios.

Residual risk:

The official Codex runtime may independently support behavior outside the guard's control.

### T-016 — Destructive suspension behavior

Category: Tampering and denial of service.

Likelihood: Medium.

Impact: High.

Risk priority: High.

Threat:

Suspension causes loss of user changes, interrupted writes, or termination of unrelated processes.

Required mitigations:

- Prefer supported graceful interruption mechanisms.
- Preserve working tree changes.
- Avoid Git cleanup and rollback operations.
- Never terminate unrelated processes.
- Record incomplete operations.
- Distinguish active operations from future tool calls.

Residual risk:

In-flight operations may not be safely interruptible.

### T-017 — False claims of effective suspension

Category: Repudiation and integrity.

Likelihood: High.

Impact: High.

Risk priority: High.

Threat:

The guard reports that Codex has stopped when only an advisory instruction was delivered.

Required mitigations:

- Distinguish advisory and enforced suspension.
- Verify actual hook capabilities.
- Confirm interruption where supported.
- Report unsupported events.
- Test real VS Code and CLI integrations.

Residual risk:

Some model requests or runtime operations may not expose interruptible boundaries.

### T-018 — Compromised CI or release workflow

Category: Tampering and elevation of privilege.

Likelihood: Medium.

Impact: Critical.

Risk priority: Critical.

Threat:

GitHub Actions or another release workflow modifies artifacts or exposes repository secrets.

Required mitigations:

- Minimal workflow permissions.
- Immutable action references.
- Review workflow changes.
- Isolate privileged release workflows.
- Avoid executing untrusted code with release secrets.
- Adopt verifiable artifact provenance.

Residual risk:

A compromised repository administrator or trusted CI platform may undermine release integrity.

### T-019 — Quota exhaustion despite suspension threshold

Category: Denial of service.

Likelihood: Medium.

Impact: High.

Risk priority: High.

Threat:

A single model request consumes more quota than the remaining reserve before another hook executes.

Required mitigations:

- Configurable conservative thresholds.
- Monitor quota updates where supported.
- Check before supported operations.
- Document uninterruptible request boundaries.
- Avoid guarantees of absolute quota preservation.

Residual risk:

Quota exhaustion cannot be fully prevented without control over all account usage and request boundaries.

### T-020 — Compromised installer or unsafe uninstall

Category: Tampering and elevation of privilege.

Likelihood: Medium.

Impact: Critical.

Risk priority: Critical.

Threat:

Installation or removal modifies unrelated Codex configuration, installs persistence, or executes unauthorized code.

Required mitigations:

- Local reviewed installers.
- Explicit approval.
- Validated target paths.
- Configuration backups.
- Restrictive file ownership.
- No privilege escalation.
- Remove only guard-owned resources.
- Test installation and rollback.

Residual risk:

Installer execution still occurs within the privileges granted by the user.

### T-021 — Fail-open quota verification

Category: Tampering and denial of service.

Likelihood: High.

Impact: High.

Risk priority: High.

Threat:

Quota retrieval errors are treated as permission to continue without restrictions.

Required mitigations:

- Conservative defaults.
- Bounded retry policy.
- Explicit unknown-data states.
- Block supported guarded operations when required data cannot be trusted.
- Require explicit configuration for any fail-open behavior.
- Provide manual recovery.

Residual risk:

Conservative failure handling may temporarily interrupt legitimate development work.

### T-022 — Privacy leakage through session inspection

Category: Information disclosure.

Likelihood: Medium.

Impact: High.

Risk priority: High.

Threat:

A local quota fallback reads session transcripts and inadvertently collects prompts, source code, or credentials.

Required mitigations:

- Prefer official quota interfaces.
- Restrict fallback data sources to necessary quota metadata.
- Avoid collecting complete session transcripts.
- Discard unrelated data.
- Never persist raw session content.
- Disable fallback if its privacy constraints cannot be satisfied.

Residual risk:

Local session formats may combine quota metadata with sensitive records, making safe fallback impractical.

### T-023 — Implicit privilege expansion

Category: Elevation of privilege.

Likelihood: Medium.

Impact: Critical.

Risk priority: Critical.

Threat:

The guard gradually acquires broader filesystem, process, network, or runtime privileges to work around compatibility limitations.

Required mitigations:

- Enforce least privilege.
- Require explicit approval for new trust boundaries.
- Review architectural changes.
- Avoid administrative privileges.
- Reject incompatible implementations rather than bypass security controls.

Residual risk:

The host environment may not provide sufficiently granular permissions.

### T-024 — Malicious changes to security policies

Category: Tampering.

Likelihood: Medium.

Impact: High.

Risk priority: High.

Threat:

A contributor or AI agent modifies AGENTS.md, SECURITY.md, or THREAT_MODEL.md to legitimize insecure behavior.

Required mitigations:

- Treat security policy changes as sensitive.
- Require maintainer review.
- Record the rationale for exceptions.
- Compare policy changes during code review.
- Protect default branch history.

Residual risk:

A compromised maintainer account may approve harmful policy changes.

### T-025 — Quota binding mismatch

Category: Spoofing and tampering.

Likelihood: Medium.

Impact: High.

Risk priority: High.

Threat:

A valid quota observation for a different ChatGPT user, billing workspace, meter, or enrollment generation is applied to an IDE operation. For example, an IDE account switch is independent of the Guard's reader profile.

Required mitigations:

- Bind each approved deployment to an explicit reader identity, meter and set of local workspaces.
- Validate the reader identity before accepting a new quota snapshot. Invalidate or withhold authorization on missing, inconsistent, or changed binding evidence.
- Require operator reconfirmation when the IDE account, workspace, or provider changes. Surface the limits of supported IDE identity verification.
- Test cross-binding cache reuse, selection of the wrong meter and account-change recovery with synthetic evidence.

Residual risk:

The evaluated editor provides no supported automatic account identity check to these hooks. Correct deployment depends on the operator maintaining the pairing. Cached observations can delay detection of a reader-side identity change within the approved TTL.

[Phase 2 binding design](docs/ARCHITECTURE.md#binding-and-account-changes)

### T-026 — Controlled local qualification reaches host resources

A disposable VS Code profile shares the host user, filesystem, desktop and process environment. A configuration error or unexpected extension behavior can reach host resources or a real inference route. Separate paths do not provide VM containment.

Require independent artifact review, individual approval, synthetic data and separate editor, extension, workspace and Codex paths. Keep Chromium sandboxing, workspace trust and native hook trust active. Constrain the mock to loopback and confirm that the host has no external routes during the test, or use a separately verified egress restriction. Run authenticated quota reads in a separate dedicated official profile. Shadow declarations are explicit and use separate state. Retain the source-level release gate pending Phase 8 review and maintainer approval.

A same-UID process can still access permitted host files and affect the display. Local tests establish only the behaviors observed for the exact version and scenario. [Qualification procedure](docs/FEASIBILITY_TEST_REPORT.md#phase-71-controlled-local-qualification)

## 10. Security invariants

The following invariants MUST remain true throughout development:

- No direct credential access.
- No credential export.
- No direct external guard networking.
- No telemetry.
- No automatic software updates.
- No automatic task resumption.
- No unauthorized privilege escalation.
- No execution of downloaded scripts.
- No unapproved third-party runtime dependencies.
- No destructive manipulation of user work.
- No silent security downgrade.
- No unsupported claims of successful interruption.

Any proposed change violating an invariant requires explicit architectural reconsideration and maintainer approval before implementation.

## 11. Planned security controls

| Control | Description | Status |
|---|---|---|
| SC-01 | Credential access prohibition | Planned |
| SC-02 | Official runtime interface validation | Planned |
| SC-03 | Standard-library-only runtime | Planned |
| SC-04 | No automatic updates | Planned |
| SC-05 | Immutable reviewed release references | Planned |
| SC-06 | Executable identity verification | Planned |
| SC-07 | Structured subprocess execution | Planned |
| SC-08 | Strict input validation | Planned |
| SC-09 | Trusted suspension templates | Planned |
| SC-10 | Quota freshness tracking | Planned |
| SC-11 | Atomic state persistence | Planned |
| SC-12 | Concurrency controls | Planned |
| SC-13 | Restrictive filesystem permissions | Planned |
| SC-14 | Minimal checkpoint data | Planned |
| SC-15 | Sanitized local logging | Planned |
| SC-16 | Bounded retry and timeout policies | Planned |
| SC-17 | Recursion prevention | Planned |
| SC-18 | Explicit manual resumption | Planned |
| SC-19 | Conservative failure handling | Planned |
| SC-20 | Secure installer and rollback | Planned |
| SC-21 | Repository and release protections | Planned |
| SC-22 | Security regression tests | Planned |
| SC-23 | Actual suspension capability reporting | Planned |
| SC-24 | Documented manual recovery | Planned |

Controls MUST NOT be marked as verified until supporting test or review evidence exists.

## 12. Open architectural questions

The following questions MUST be resolved before production implementation:

1. Which native Codex hooks are supported by the targeted VS Code extension versions?
2. Which hooks can deterministically block operations?
3. Which hooks can provide additional model instructions?
4. Can quota information be retrieved through a separate official App Server process?
5. Does separate quota retrieval interfere with active sessions?
6. Can the active VS Code-managed session be addressed through supported interfaces?
7. Can a turn be interrupted without terminating unrelated sessions?
8. What quota windows and response formats are officially supported?
9. How fresh are quota responses?
10. Can quota update notifications be consumed safely?
11. What is the minimum practical cache lifetime?
12. How can recursive hook invocation be prevented?
13. Can executable identity be reliably validated across platforms?
14. How should local IPC be secured if required?
15. How should cross-process locking be implemented?
16. Can a privacy-preserving local metadata fallback be implemented?
17. Which operations remain uninterruptible?
18. What data is sufficient for a useful minimal checkpoint?
19. How can hook configuration be merged and removed safely?
20. What operating system differences affect security guarantees?
21. How should release integrity and provenance be verified?
22. How can users recover safely when quota verification fails?

Answers MUST be based on current official documentation, controlled experiments, or reviewed implementation evidence.

Agents MUST NOT invent answers to unresolved architectural questions.

## 13. Security validation strategy

Before the first stable release:

- Perform a complete static source review.
- Review every filesystem access.
- Review every subprocess invocation.
- Verify credential access restrictions.
- Verify absence of direct external guard networking.
- Verify absence of unauthorized persistence.
- Review dependencies and CI workflows.
- Test installation and rollback.
- Test malformed and hostile inputs.
- Test concurrent sessions.
- Test stale quota handling.
- Test suspension idempotency.
- Test manual recovery.
- Test prompt injection resistance.
- Verify real integration capabilities.
- Document residual risks.

Security testing SHOULD occur using synthetic data and isolated environments.

No real account credentials are necessary for the initial security validation phase.

## 14. Acceptance criteria for implementation

Production implementation may proceed only when:

- Security requirements are internally consistent.
- Architectural trust boundaries are documented.
- Official interface capabilities are validated.
- Unresolved critical risks have defined mitigations.
- Installation and rollback strategies are documented.
- The maintainer has approved the architecture.

Public stable releases require additional implementation evidence and security review.

## 15. Residual risk statement

Codex Quota Guard is intended to reduce the risk of unexpected quota exhaustion while preserving account security and user control.

It cannot guarantee absolute prevention of quota exhaustion, protection against a compromised host, or interruption of unsupported runtime operations.

The project MUST communicate these limitations clearly and MUST NOT provide misleading security guarantees.

## 16. Threat model maintenance

Update this document whenever changes affect:

- Authentication boundaries.
- Quota retrieval.
- Network behavior.
- Dependencies.
- Subprocess execution.
- Hook handling.
- Filesystem access.
- Configuration.
- Checkpoints.
- Logging.
- Installation.
- Update mechanisms.
- CI/CD workflows.
- Supported operating systems.
- Model instruction handling.

New threats MUST receive unique identifiers.

Existing threat identifiers MUST remain stable for traceability.

Threats SHOULD be marked as mitigated only when supporting evidence exists.
