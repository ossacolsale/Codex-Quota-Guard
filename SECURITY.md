# Security Policy

[Agent instructions](AGENTS.md) define universal restrictions. The [threat model](THREAT_MODEL.md) records trust boundaries, required mitigations, and residual risks.

## 1. Security commitment

Codex Quota Guard is designed to operate in a sensitive development environment alongside an authenticated AI coding agent.

The project therefore adopts a security-first development policy and a minimal attack surface.

Security controls are core architectural requirements, not optional enhancements.

The project does not claim to provide absolute security or protection against a fully compromised host.

## 2. Project status

The project has a Linux release candidate with limited local operational evidence. It does not have an independently audited stable public release. Windows native enforcement is not available.

Security requirements described in this document represent mandatory design objectives unless explicitly identified as implemented and verified.

## 3. Security objectives

The project aims to protect:

- OpenAI account credentials.
- User privacy.
- Source code confidentiality.
- Workspace integrity.
- Codex configuration integrity.
- Quota state integrity.
- Local checkpoint integrity.
- Availability of development workflows.
- Software supply-chain integrity.
- User control over execution and suspension.

## 4. Trust and privilege model

The guard MUST operate with least privilege. Apply [trust and privilege requirements](docs/policies/security-boundaries.md#trust-and-privilege).

## 5. Credential protection

Direct credential access is prohibited. The official Codex runtime manages authentication. Apply [credential protection](docs/policies/security-boundaries.md#credential-protection) and the [synthetic fixture requirements](docs/policies/testing.md#testing-requirements).

## 6. Network security

The guard MUST NOT initiate external network connections. Apply the [network security policy](docs/policies/security-boundaries.md#network-security).

## 7. Local data security

The guard MUST minimize collected and persisted data. Apply the [local data security policy](docs/policies/data-handling.md#local-data-security) and its filesystem, checkpoint, and logging requirements.

## 8. Secure configuration

Configuration MUST be validated before use and use conservative security defaults. Apply the [configuration management policy](docs/policies/development.md#configuration-management).

## 9. Quota integrity and freshness

Quota decisions MUST use validated and sufficiently fresh data. Apply the [quota policy](docs/policies/runtime.md#quota-policy) and [failure handling requirements](docs/policies/runtime.md#failure-handling).

## 10. Safe suspension

Suspension MUST preserve existing user work. Apply the [suspension policy](docs/policies/runtime.md#suspension-behavior).

## 11. Installation security

Installations MUST use local, reviewed source code. Apply the [installation and removal requirements](docs/policies/supply-chain.md#installation-security).

## 12. Dependency security

The initial runtime MUST use only Python's standard library. Apply the [dependency policy](docs/policies/supply-chain.md#dependency-security).

## 13. Release and update security

Automatic updates are prohibited. Apply the [release and update requirements](docs/policies/supply-chain.md#release-and-update-security).

## 14. Repository security

The maintainer SHOULD configure GitHub protections where available:

- Protected default branch.
- Restrictions on force pushes and branch deletion.
- Required status checks.
- Pull request review requirements appropriate to the maintainer structure.
- Signed commits or equivalent provenance controls.
- Minimal GitHub Actions permissions.
- Secret scanning.
- Push protection.
- Two-factor authentication.

Repository settings MUST NOT be represented as active until verified.

Security-sensitive changes SHOULD receive additional review.

## 15. Vulnerability reporting

Security vulnerabilities SHOULD be reported privately.

When available, use GitHub's private vulnerability reporting feature through the repository's Security tab.

If private vulnerability reporting is unavailable, use a private reporting channel published and verified by the maintainer.

Do not publish authentication material, sensitive logs, or exploitable vulnerability details in public issues.

A vulnerability report SHOULD include:

- Affected version or commit.
- Description of the vulnerability.
- Relevant operating system and runtime version.
- Reproduction steps using synthetic data.
- Expected and observed behavior.
- Potential security impact.
- Suggested mitigation, if available.

Do not include real credentials or confidential user data.

No fixed response-time commitment is made until a maintainer-supported disclosure process is formally established.

## 16. Supported versions

During pre-release development, no version is guaranteed long-term security maintenance.

A supported-version table MUST be established before the first stable release.

Users SHOULD NOT treat development branches as production-ready software.

## 17. Security incident response

If a potentially compromised release is identified, the maintainer SHOULD:

1. Suspend distribution of affected artifacts.
2. Identify affected revisions and release channels.
3. Preserve relevant evidence securely.
4. Determine the affected security boundaries.
5. Publish appropriate user guidance.
6. Prepare and review mitigations.
7. Revalidate release integrity.
8. Document the incident without exposing confidential data.

Users potentially affected by credential compromise SHOULD be directed to official account security and session management procedures.

The guard itself MUST NOT attempt to rotate or extract OpenAI credentials.

## 18. Security testing

Security-sensitive components MUST undergo regression testing. Apply the [testing policy](docs/policies/testing.md), including [security regression coverage](docs/policies/testing.md#security-regression-coverage).

## 19. Security limitations

The project cannot guarantee protection against:

- A compromised operating system.
- Malware running with equivalent or higher privileges.
- A compromised official Codex runtime.
- A compromised Python interpreter.
- An attacker with administrative access.
- Undetected tampering with trusted local components.
- Changes to unsupported Codex interfaces.
- Quota consumption occurring between checks.
- Unsupported hook events or interruption mechanisms.

These limitations MUST be communicated accurately.

## 20. Independent project disclaimer

Codex Quota Guard is an independent project.

It is not affiliated with, endorsed by, or maintained by OpenAI.

The project does not bypass, extend, or circumvent OpenAI usage limits.
