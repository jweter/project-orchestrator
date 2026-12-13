# Owner-operated Verified Update launcher

The existing desktop shortcut points to the local bootstrap in
`%LOCALAPPDATA%\ExponentialEngine\tools\VerifiedReleaseUpdater`.
The bootstrap fetches the engine from the approved GitHub main branch.
Engine promotion does not replace that bootstrap.

To update the bootstrap itself, review the exact revision of these scripts,
verify the Windows test suite, then back up the existing launcher and install
the reviewed files at that existing path while the engine is off. Do not run
the launcher merely to install it. Continue using the same desktop shortcut.

A repeat of a matching local FULL test failure now stops before the retry
archives the candidate or runs the suite again. Once a specific environment
cause is corrected, invoking the PowerShell updater explicitly with
`-RetryFailedCandidate` permits the existing archive-and-retry path.
The switch changes no CI, preflight, owner, staging, or promotion checks.
