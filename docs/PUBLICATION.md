# Release preparation — 0.6.4

## Scope

- Linux x86-64, Python 3.11+, systemd user manager, reviewed Codex runtime and signed VSIX. The installer uses a host-specific independently verified interpreter digest for initial enrollment, or the prior deployment's approved digest for updates.
- Builds contain tracked source and documentation, not a Python interpreter, VSIX, native runtime, user configuration, account material, or Git history. There are no downloads or automatic updates in the installer.
- Native Windows support requires a future security-preserving port of Linux file descriptor, locking, process, clock and desktop/service mechanisms. The Windows job tests only the portable quota decision logic and build reproducibility; it produces no Windows installer.

## Reproduce the candidate

From the exact reviewed release commit with the pinned source commit present in local Git:

```bash
python3 -m unittest discover
python3 tools/build_release.py package --output-dir dist
(cd dist && sha256sum --check SHA256SUMS)
```

Compare the resulting ZIP digest with independently reviewed release evidence. Extract the verified ZIP, run `bash install.sh --plan`, and follow the [installation requirements](OPERATIONS.md#installation-requirements-and-updates). The same source and Guard digests are validated in the installer and the builder. The source pin intentionally does not include the top-level installer itself; verify the outer ZIP and reviewed checkout independently.

The CI workflow uses GitHub-hosted runners and GitHub-maintained checkout and upload actions pinned to immutable verified commits. Checkout credentials are not persisted; the token is read-only. Only the generated Linux ZIP and checksum are uploaded, as a short-lived private workflow artifact after the Linux checks succeed. No release is automatically published and no authenticated quota reads are part of CI.

## Before public publication

- Review the candidate diff, CI results and independently reproduced package checksum.
- Verify real new-host enrollment, updates, hook trust, live monitoring, notifications, blocking and rollback with explicit operator consent. Synthetic CI is not evidence of live enforcement.
- This publication snapshot starts a new Git history from the reviewed Linux candidate. Earlier development history, tags and verification records remain in a separate private maintenance repository. Historical commit identifiers in documentation are provenance references, not source pins for this repository. Only the current release pins are used by the installer. Preserve the license and use a GitHub no-reply address for future commits; verify all reachable history, branches, tags, release assets, issues, pull requests, workflow logs and repository metadata before enabling public visibility.
- Confirm the release candidate scope, license, third-party notices, provenance and security reporting instructions. Review the final visibility change explicitly.

## Change summary

0.6.4: portable source-only Linux installer and deterministic release package, existing deployment interpreter pin reuse, synthetic multi-platform CI. No changes to quota decisions, override, admission thresholds or hook semantics. The prior 0.6.3 operational evidence is retained in the operations guide.
