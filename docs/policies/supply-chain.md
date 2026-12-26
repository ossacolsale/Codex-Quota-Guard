# Supply-Chain Policy

## Dependency security

Any dependency exception requires explicit maintainer approval and a documented security exception with a risk assessment.

Approved dependencies MUST be pinned and reviewed.

Transitive dependencies MUST be considered part of the project's attack surface.

Development tools and CI dependencies are not exempt from supply-chain review.

Development dependencies SHOULD also be avoided where reasonably possible.

Agents MUST NOT introduce:

- npm dependencies.
- Third-party Python packages.
- Automatically downloaded binaries.
- Remote installation scripts.
- External MCP servers.
- Unreviewed Git submodules.

Any proposed exception MUST include:

- Technical justification.
- Security impact.
- Available dependency-free alternatives.
- Exact dependency version.
- Transitive dependency analysis.
- Integrity verification strategy.
- Update policy.
- License assessment.

No dependency exception may be approved by an AI agent on behalf of the maintainer.

## Installation security

The installer MUST:

- Use local, reviewed source code.
- Create appropriate backups before modifications.
- Validate target paths.
- Avoid administrative privileges.
- Avoid remote script execution.
- Avoid package installation unless explicitly authorized.
- Provide a documented rollback procedure.

The uninstaller MUST remove only resources owned by Codex Quota Guard.

If configuration has changed since installation, uninstall operations MUST avoid overwriting unrelated changes.

Apply [configuration management](development.md#configuration-management) for global configuration approval and preservation of existing Codex configuration and hooks. The installer MUST preserve all unrelated configuration.

## Release and update security

Every release MUST be treated as a new security review boundary.

Users SHOULD install only a specifically identified, reviewed release or commit.

The release process SHOULD provide:

- Immutable source references.
- Cryptographic integrity metadata.
- Documented build or packaging procedures.
- A changelog.
- Security-relevant changes.
- Test results.
- Dependency inventory, where applicable.

Cryptographic signatures and provenance verification SHOULD be adopted before stable public releases.

A checksum alone does not establish trust if both the artifact and checksum originate from a compromised distribution channel.

The project MUST NOT advertise a release as audited unless the exact reviewed revision and audit scope are identified.

Production installations MUST reference a specific reviewed version or commit.

Installation artifacts SHOULD have independently verifiable integrity metadata.

Release tags MUST NOT be treated as immutable unless verified through appropriate repository and release controls.

Integrity verification MUST rely on a separately trusted baseline rather than mutable checksums distributed alongside potentially compromised artifacts.

## CI and repository controls

Any GitHub Actions introduced later MUST:

- Use minimal permissions.
- Pin external actions to reviewed immutable commit SHAs.
- Avoid exposing secrets to untrusted pull requests.
- Avoid executing unreviewed external scripts.
- Separate privileged release workflows from untrusted contributions.

Agents MUST NOT introduce workflows that automatically install unreviewed code on the user's machine.

Apply the [repository security policy](../../SECURITY.md#14-repository-security) and [T-018](../../THREAT_MODEL.md#t-018--compromised-ci-or-release-workflow).
