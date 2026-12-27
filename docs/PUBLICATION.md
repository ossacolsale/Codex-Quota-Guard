# Release preparation — 0.6.5

## Scope

- Linux x86-64, Python 3.11+, systemd user manager, reviewed Codex runtime and signed VSIX. The installer derives a host-specific independently expected interpreter digest from verified local package evidence where supported, or accepts an explicitly reviewed digest; updates reuse the prior deployment's approved digest. The guided wizard does not download binaries.
- Builds contain tracked source and documentation, not a Python interpreter, VSIX, native runtime, user configuration, account material, or Git history. There are no downloads or automatic updates in the installer.
- Native Windows support requires a future security-preserving port of Linux file descriptor, locking, process, clock and desktop/service mechanisms. The Windows job tests only the portable quota decision logic and build reproducibility; it produces no Windows installer.

## Reproduce the candidate

From the exact reviewed release commit with the pinned source commit present in local Git (the installer also supports a shallow checkout with identical committed source):

```bash
python3 -m unittest discover
python3 tools/build_release.py package --output-dir dist
(cd dist && sha256sum --check SHA256SUMS)
```

Compare the resulting ZIP digest with independently reviewed release evidence. Extract the verified ZIP, run `bash install.sh --plan`, and follow the [installation requirements](OPERATIONS.md#installation-requirements-and-updates). The same source and Guard digests are validated in the installer and the builder. The source pin intentionally does not include the top-level installer itself; verify the outer ZIP and reviewed checkout independently.

The CI workflow uses GitHub-hosted runners and GitHub-maintained checkout and upload actions pinned to immutable verified commits. Checkout credentials are not persisted; the CI token is read-only. Only the generated Linux ZIP and checksum are uploaded as a short-lived workflow artifact after the Linux checks succeed. No authenticated quota reads are part of CI.

The separately privileged **CQG publish candidate** workflow is authorized only for the explicit 0.6.5 RC1 release commit message on a successful main-branch push in this repository. It requires the complete CI workflow to succeed (both Linux and Windows), validates the exact main commit and the candidate checksum, downloads only the named Linux artifact from that run, and publishes the commit-pinned prerelease `v0.6.5-rc.1` with its checksum. It does not check out or execute artifact contents; it has only Actions read and contents write permissions. Untrusted PRs, unrelated pushes and stale main revisions cannot trigger publication. An existing tag pointing elsewhere or existing release is never overwritten.

## Before public publication

- Review the candidate diff, CI results and independently reproduced package checksum.
- Verify real new-host enrollment, updates, hook trust, live monitoring, notifications, blocking and rollback with explicit operator consent. Synthetic CI is not evidence of live enforcement.
- This publication snapshot starts a new Git history from the reviewed Linux candidate. Earlier development history, tags and verification records remain in a separate private maintenance repository. Historical commit identifiers in documentation are provenance references, not source pins for this repository. Only the current release pins are used by the installer. Preserve the license and use a GitHub no-reply address for future commits; verify all reachable history, branches, tags, release assets, issues, pull requests, workflow logs and repository metadata before enabling public visibility.
- Confirm the release candidate scope, license, third-party notices, provenance and security reporting instructions. Review any future stable release explicitly.

## Change summary

0.6.5: guided first-time setup, local package-evidence verification, qualified VSIX discovery, dedicated-profile preparation, official interactive login and shallow-checkout verification. Native trust and activation remain explicit; no automatic binary acquisition or software updates. The new flow is not yet qualified on a fresh authenticated Linux desktop.

0.6.4: portable source-only Linux installer and deterministic release package, existing deployment interpreter pin reuse, synthetic multi-platform CI. The monitor now reconciles an isolated orphaned quota refresh only after a verified free reader lease and a new valid bound observation. Other security latches remain manual; quota thresholds, override rules and hook semantics are unchanged. The prior 0.6.3 operational evidence is retained in the operations guide.
