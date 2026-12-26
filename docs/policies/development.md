# Development Policy

## Development workflow

Agents MUST:

- Inspect existing code before modifying it.
- Avoid speculative features.
- Document security-relevant design decisions.
- Add tests alongside implementation.
- Report failures and unverified assumptions.
- Avoid claiming successful tests that were not executed.
- Avoid claiming complete security based on limited audits.
- Keep documentation consistent with implementation.

Agents MUST NOT:

- Delete unrelated files.
- Alter security policies to make tests pass.
- Disable tests to hide defects.
- Install production hooks during development without authorization.

## Configuration management

All settings MUST have:

- Explicit names.
- Documented semantics.
- Validated types.
- Validated ranges.
- Secure defaults.

Security-sensitive behavior MUST NOT be changed silently.

Configuration MUST be validated before use. The project MUST safely reject unsafe or malformed values.

Configuration MUST NOT support arbitrary executable code, dynamic evaluation, or undocumented external command execution.

Security defaults MUST be conservative.

Any intentional security downgrade MUST be explicitly configured by the user and clearly documented.

Any global configuration changes require explicit user approval. The installer MUST preserve existing Codex configuration and unrelated hooks. See [installation security](supply-chain.md#installation-security) before changing an installer.

## Git safety and approvals

Follow the maintainer's [standing authorization and Git rules](../../AGENTS.md#development-workflow). At the end of other completed coding sessions with code changes, agents MUST commit and push the verified changes within the task scope before reporting completion when both operations are authorized.

Review the changes to be committed and the intended upstream before pushing. If completion is blocked, report the reason and any commit already created.

## Policy ownership and maintenance

The root [agent instructions](../../AGENTS.md) define universal rules and routing. The [security policy](../../SECURITY.md) defines project-wide security obligations. The applicable domain policy defines detailed requirements. The [threat model](../../THREAT_MODEL.md) defines threats, required mitigations, and residual risks.

Changes to normative documentation require the review in [T-024](../../THREAT_MODEL.md#t-024--malicious-changes-to-security-policies).

## Definition of done

A development task is complete only when:

- Requested changes are implemented.
- Relevant security requirements are satisfied.
- Appropriate tests exist.
- Executed tests and results are reported.
- Remaining limitations are documented.
- Unrelated files remain unchanged.
- No unauthorized side effects have occurred.

For documentation-only tasks, application code and runtime configuration MUST remain unchanged.
