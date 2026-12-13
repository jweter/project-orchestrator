# One-click owner-operated release updater for Azathoth.
# Deliberately does not grant owner control, enable tasks, start workers,
# rewrite a developer checkout, merge pull requests, or bypass any gate.
# Requires Give Me Control first. Main must be merged and GitHub CI green.
# Uses existing Stage-VerifiedLocalRelease and Promote-DisabledLocalRelease.
[CmdletBinding()]
param(
    [string]$Base = (Join-Path $env:LOCALAPPDATA 'ExponentialEngine'),
    [string]$Repository = 'jweter/project-orchestrator',
    [string]$Branch = 'main',
    [switch]$RetryFailedCandidate
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

function Stop-Update([string]$reason) { throw "IRON_GOD_UPDATE_REFUSED: $reason" }
function Run-External([string]$file, [string[]]$arguments, [string]$step) {
    Write-Host "`n>>> $step" -ForegroundColor Cyan
    & $file @arguments
    if ($LASTEXITCODE -ne 0) { Stop-Update "$step returned exit code $LASTEXITCODE" }
}
function Single-Line([string]$file, [string[]]$arguments, [string]$step) {
    $lines = @(& $file @arguments)
    if ($LASTEXITCODE -ne 0) { Stop-Update "$step failed (exit code $LASTEXITCODE)" }
    return (($lines -join "`n").Trim())
}
function Read-Json([string]$file) {
    if (-not (Test-Path -LiteralPath $file -PathType Leaf)) { Stop-Update "Required file missing: $file" }
    try { return (Get-Content -LiteralPath $file -Raw -ErrorAction Stop | ConvertFrom-Json -ErrorAction Stop) }
    catch { Stop-Update "Invalid JSON: $file" }
}
function Verify-Quiescent([string]$controllerRepo, [string]$state) {
    $controller = Join-Path $controllerRepo 'scripts\desktop-control\IronGodOwnerControl.ps1'
    if (-not (Test-Path -LiteralPath $controller -PathType Leaf)) {
        Stop-Update 'Pinned release has no owner controller; do not guess owner authorization'
    }
    . $controller
    $ownerState = Get-IronGodOwnerStatus $state (Join-Path $controllerRepo 'src')
    if ($ownerState -cne 'OWNER_CONTROL_ACTIVE') {
        Stop-Update "Click Give Me Control first; authoritative owner state is: $ownerState"
    }
    foreach ($name in @('ExponentialEngine-ContinuousFlow-Watchdog', 'ExponentialEngine-LaptopActor')) {
        try { $task = Get-ScheduledTask -TaskName $name -ErrorAction Stop }
        catch { Stop-Update "Required scheduled task unavailable: $name" }
        if ($task.State -ne 'Disabled') { Stop-Update "$name is $($task.State), not Disabled" }
    }
    # Do not assume the engine is stopped merely because a task is disabled.
    $active = @(Get-CimInstance Win32_Process -ErrorAction Stop | Where-Object {
        $_.Name -match '^(pythonw?|powershell|pwsh)\.exe$' -and $_.CommandLine -and
        $_.CommandLine -match '(continuous_flow_supervisor|laptop_actor_bootstrap|iron_god_.*_author\.py|iron_god_product_worker\.py|watch_pinned_continuous_flow)'
    })
    if ($active.Count -gt 0) { Stop-Update "Engine processes are still running ($($active.Count)); return control to owner completely before updating" }
}
function Get-Successful-CI([string]$testedHead, [string]$repository) {
    $json = Single-Line 'gh' @('run','list','--repo',$repository,'--workflow','CI',
        '--commit',$testedHead,'--limit','40','--json','databaseId,headSha,status,conclusion') 'GitHub CI query'
    try { $runs = @($json | ConvertFrom-Json -ErrorAction Stop) }
    catch { Stop-Update 'Could not parse GitHub Actions CI evidence' }
    $matching = @($runs | Where-Object { $_.headSha -ceq $testedHead } | Sort-Object -Property databaseId -Descending)
    if ($matching.Count -eq 0) { return $false }
    $latest = $matching[0]
    if ($latest.status -cne 'completed' -or $latest.conclusion -cne 'success') {
        Stop-Update "Latest CI run is not GREEN (run $($latest.databaseId), status=$($latest.status), conclusion=$($latest.conclusion))"
    }
    Write-Host "Verified GitHub CI SUCCESS for tested head $testedHead (run $($latest.databaseId))" -ForegroundColor Green
    return $true
}
function Verify-CI([string]$sha, [string]$repository) {
    # This repository's CI workflow currently triggers on pull_request, NOT
    # on push to main. The squash-merge SHA generally has no direct CI run.
    # Require a real merged PR associated with the EXACT main commit, and
    # a successful CI run on that PR's actual final head. The local native
    # FULL preflight separately verifies the exact merged main SHA.
    $api = 'repos/' + $repository + '/commits/' + $sha + '/pulls?per_page=100'
    $response = Single-Line 'gh' @('api','--method','GET',$api) 'Find PR merged as this exact main commit'
    try { $prs = @($response | ConvertFrom-Json -ErrorAction Stop) }
    catch { Stop-Update 'Could not parse GitHub merged-PR provenance' }
    $matches = @($prs | Where-Object {
        $_.merge_commit_sha -ceq $sha -and
        $_.merged_at -and $_.base.ref -ceq 'main'
    })
    if ($matches.Count -ne 1) {
        Stop-Update "Exact main SHA has $($matches.Count) matching merged PRs; cannot prove one reviewed merge provenance"
    }
    $pr = $matches[0]
    $prHead = [string]$pr.head.sha
    if ($prHead -cnotmatch '^[0-9a-f]{40}$') {
        Stop-Update 'Associated merged PR has no valid tested head SHA'
    }
    if (-not (Get-Successful-CI $prHead $repository)) {
        Stop-Update "No exact-head green PR CI evidence for merged PR #$($pr.number), head $prHead"
    }
    Write-Host "Provenance: merged PR #$($pr.number) -> main $sha" -ForegroundColor Green
}
function Verify-Checkout([string]$checkout, [string]$sha) {
    $actual = Single-Line 'git' @('-C',$checkout,'rev-parse','HEAD') 'Read candidate HEAD'
    if ($actual -cne $sha) { Stop-Update 'Downloaded candidate does not match the selected exact GitHub SHA' }
    $dirty = Single-Line 'git' @('-C',$checkout,'status','--porcelain','--untracked-files=normal') 'Check candidate cleanliness'
    if ($dirty) { Stop-Update 'The isolated candidate checkout is dirty; it will not be reset or cleaned automatically' }
}

# Preserve proof of a failed FULL run; repeat it only on explicit request.
# Never overwrite a candidate, a receipt, or any unverified developer work.
function Reconcile-FailedCandidate([string]$candidate, [string]$sha, [string]$base) {
    if (-not (Test-Path -LiteralPath $candidate)) { return }
    if (-not (Test-Path -LiteralPath $candidate -PathType Container)) {
        Stop-Update 'Existing candidate is not a directory; manual inspection required'
    }
    if ((Get-Item -LiteralPath $candidate).Attributes -band [IO.FileAttributes]::ReparsePoint) {
        Stop-Update 'Candidate is a reparse point; refusing to move it'
    }
    if (Test-Path -LiteralPath (Join-Path $base ("release-receipts\" + $sha + ".json"))) {
        Stop-Update 'A receipt exists for the candidate; manual reconciliation is required'
    }
    $evidence = Read-Json (Join-Path $candidate 'preflight-evidence.json')
    if ($evidence.head_sha -cne $sha -or $evidence.mode -cne 'FULL' -or $evidence.status -cne 'FAILED') {
        Stop-Update 'Candidate lacks matching FAILED FULL evidence; refusing automatic reconciliation'
    }
    Verify-Checkout $candidate $sha
    if (-not $RetryFailedCandidate) {
        $testFailure = @($evidence.results | Where-Object {
            $_.name -ceq 'tests' -and $_.returncode -eq 1 -and
            $_.PSObject.Properties['failed_test_nodes'] -and @($_.failed_test_nodes).Count -gt 0
        })
        if ($testFailure.Count -gt 0) {
            Stop-Update "This exact commit ($sha) already failed the local test suite. Evidence: $candidate\preflight-evidence.json. Wait for a new commit, or use -RetryFailedCandidate only after correcting a known local cause"
        }
    }
    $testing = @(Get-CimInstance Win32_Process -ErrorAction Stop | Where-Object {
        $_.ProcessId -ne $PID -and $_.CommandLine -and
        $_.Name -match '^(pythonw?|powershell|pwsh)\.exe$' -and
        $_.CommandLine -match '(engineering[\\/]preflight\.py|[ -]m\s+pytest)'
    })
    if ($testing.Count -gt 0) {
        Stop-Update "A local preflight/test process is running ($($testing.Count)); do not move the candidate"
    }
    $archives = Join-Path $base 'failed-update-archives'
    New-Item -ItemType Directory -Path $archives -Force -ErrorAction Stop | Out-Null
    $tag = [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssZ') + '-' + [Guid]::NewGuid().ToString('N').Substring(0, 8)
    $archive = Join-Path $archives ($sha + '-' + $tag)
    if (Test-Path -LiteralPath $archive) { Stop-Update 'Archive path collision; refusing overwrite' }
    Move-Item -LiteralPath $candidate -Destination $archive -ErrorAction Stop
    Write-Host "Preserved failed FULL candidate and evidence in $archive" -ForegroundColor Yellow
}

# Post-success only. Never prune installed releases, actor repositories,
# promotion backups, acceptance receipts, owner state, or developer checkouts.
function Invoke-VerifiedHousekeeping([string]$base, [string]$sha) {
    $state = Join-Path $base 'flow-state'
    $pin = Read-Json (Join-Path $state 'supervisor-pinned-release.json')
    $actor = Read-Json (Join-Path $state 'actor-local-promotion.json')
    if ($pin.accepted_sha -cne $sha -or $actor.accepted_sha -cne $sha) {
        Stop-Update 'Housekeeping refused: installed pin changed'
    }
    $release = Join-Path (Join-Path $base 'releases') $sha
    if ([IO.Path]::GetFullPath([string]$pin.accepted_repo) -cne [IO.Path]::GetFullPath($release)) {
        Stop-Update 'Housekeeping refused: installed release path mismatch'
    }
    Verify-Checkout $release $sha
    # Staging clones only tracked Git files; the preflight evidence stays in
    # the isolated candidate. The receipt is the durable attestation.
    $installedReceipt = Read-Json (Join-Path $base ("release-receipts\" + $sha + ".json"))
    if ($installedReceipt.accepted_sha -cne $sha -or
        $installedReceipt.release_repo -cne $release -or
        $installedReceipt.status -cne 'VERIFIED_STAGED' -or
        $installedReceipt.verification.exact_head -cne $sha -or
        $installedReceipt.verification.exit_code -cne '0') {
        Stop-Update 'Housekeeping refused: installed verification receipt mismatch'
    }
    Verify-Quiescent $release $state

    $root = Join-Path $base 'update-candidates'
    if (-not (Test-Path -LiteralPath $root -PathType Container)) { return }
    $removed = 0
    foreach ($folder in @(Get-ChildItem -LiteralPath $root -Directory -Force -ErrorAction Stop)) {
        if ($folder.Name -cnotmatch '^[a-f0-9]{40}$') { continue }
        if ($folder.Attributes -band [IO.FileAttributes]::ReparsePoint) { continue }
        $candidateSha = $folder.Name
        $candidateEvidenceFile = Join-Path $folder.FullName 'preflight-evidence.json'
        if (-not (Test-Path -LiteralPath $candidateEvidenceFile -PathType Leaf)) { continue }
        try { $candidateEvidence = Read-Json $candidateEvidenceFile } catch { continue }
        # Failed or interrupted runs retain their diagnostic evidence.
        # Only fully verified green candidates can be discarded.
        if ($candidateEvidence.head_sha -cne $candidateSha -or
            $candidateEvidence.mode -cne 'FULL' -or
            $candidateEvidence.status -cne 'GREEN') { continue }
        try {
            $sourceReceipt = Read-Json (Join-Path $base ("release-receipts\" + $candidateSha + ".json"))
            if ($sourceReceipt.accepted_sha -cne $candidateSha -or
                $sourceReceipt.status -cne 'VERIFIED_STAGED' -or
                $sourceReceipt.verification.exact_head -cne $candidateSha -or
                $sourceReceipt.verification.exit_code -cne '0') { continue }
            $evidenceHash = (Get-FileHash -LiteralPath $candidateEvidenceFile -Algorithm SHA256 -ErrorAction Stop).Hash.ToLowerInvariant()
            if ($sourceReceipt.verification.evidence_file_sha256 -cne $evidenceHash) { continue }
            Verify-Checkout $folder.FullName $candidateSha
            if (@(Get-ChildItem -LiteralPath $folder.FullName -Recurse -Attributes ReparsePoint -Force -ErrorAction Stop).Count -gt 0) {
                Write-Warning "Keeping candidate with reparse points: $candidateSha"
                continue
            }
            # Retain the exact evidence bytes needed to verify the receipt.
            $auditRoot = Join-Path $base 'release-audits'
            New-Item -ItemType Directory -Path $auditRoot -Force -ErrorAction Stop | Out-Null
            $audit = Join-Path $auditRoot ($candidateSha + '-preflight-evidence.json')
            if (Test-Path -LiteralPath $audit) {
                $existingHash = (Get-FileHash -LiteralPath $audit -Algorithm SHA256 -ErrorAction Stop).Hash.ToLowerInvariant()
                if ($existingHash -cne $evidenceHash) { continue }
            } else {
                Copy-Item -LiteralPath $candidateEvidenceFile -Destination $audit -ErrorAction Stop
            }
            if ((Get-FileHash -LiteralPath $audit -Algorithm SHA256 -ErrorAction Stop).Hash.ToLowerInvariant() -cne $evidenceHash) {
                Stop-Update "Housekeeping audit evidence mismatch for $candidateSha"
            }
            Remove-Item -LiteralPath $folder.FullName -Recurse -Force -ErrorAction Stop
            Write-Host "Archived verified evidence and removed disposable candidate: $candidateSha"
            $removed += 1
        } catch {
            Write-Warning "Kept candidate ${candidateSha}: $($_.Exception.Message)"
        }
    }
    # Old failed runs are retained for diagnostics, with bounded retention.
    # Preserve the newest two, and keep every archived failure for 30 days.
    $archivesRoot = Join-Path $base 'failed-update-archives'
    $oldArchivesRemoved = 0
    if (Test-Path -LiteralPath $archivesRoot -PathType Container) {
        $archives = @(Get-ChildItem -LiteralPath $archivesRoot -Directory -Force -ErrorAction Stop |
            Sort-Object -Property LastWriteTimeUtc -Descending)
        foreach ($archiveFolder in @($archives | Select-Object -Skip 2)) {
            if (([DateTime]::UtcNow - $archiveFolder.LastWriteTimeUtc).TotalDays -lt 30) { continue }
            $archiveMatch = [regex]::Match($archiveFolder.Name, '^([a-f0-9]{40})-[0-9]{8}T[0-9]{4}([0-9]{2})?Z(-[a-f0-9]{8})?$', [Text.RegularExpressions.RegexOptions]::CultureInvariant)
            if (-not $archiveMatch.Success) { continue }
            if ($archiveFolder.Attributes -band [IO.FileAttributes]::ReparsePoint) { continue }
            $failedSha = $archiveMatch.Groups[1].Value
            try {
                $failedEvidence = Read-Json (Join-Path $archiveFolder.FullName 'preflight-evidence.json')
                if ($failedEvidence.head_sha -cne $failedSha -or
                    $failedEvidence.status -cne 'FAILED' -or
                    $failedEvidence.mode -cne 'FULL') { continue }
                Verify-Checkout $archiveFolder.FullName $failedSha
                if (@(Get-ChildItem -LiteralPath $archiveFolder.FullName -Recurse -Attributes ReparsePoint -Force -ErrorAction Stop).Count -gt 0) { continue }
                Remove-Item -LiteralPath $archiveFolder.FullName -Recurse -Force -ErrorAction Stop
                Write-Host "Removed expired failed-run archive: $($archiveFolder.Name)"
                $oldArchivesRemoved += 1
            } catch {
                Write-Warning "Kept diagnostic archive $($archiveFolder.Name): $($_.Exception.Message)"
            }
        }
    }
    Write-Host "Post-install housekeeping: $removed verified candidate(s), $oldArchivesRemoved expired archive(s) removed."
}

try {
    if ($Repository -cne 'jweter/project-orchestrator' -or $Branch -cne 'main') {
        Stop-Update 'Updater is pinned to the approved jweter/project-orchestrator main release source'
    }
    foreach ($program in @('git','gh','python','powershell.exe')) {
        if (-not (Get-Command $program -ErrorAction SilentlyContinue)) {
            Stop-Update "Required program missing: $program"
        }
    }
    $state = Join-Path $Base 'flow-state'
    $oldPin = Read-Json (Join-Path $state 'supervisor-pinned-release.json')
    $oldSha = [string]$oldPin.accepted_sha
    $oldRepo = [string]$oldPin.accepted_repo
    if ($oldSha -cnotmatch '^[0-9a-f]{40}$' -or -not (Test-Path -LiteralPath $oldRepo -PathType Container)) {
        Stop-Update 'Existing installed SHA or pinned source checkout is unverifiable'
    }
    Write-Host "Installed pin: $oldSha"
    Verify-Quiescent $oldRepo $state

    # Resolve newest *merged* main at the instant of this update. No branch
    # reset or pull in any developer checkout: use an isolated new clone.
    $url = 'https://github.com/jweter/project-orchestrator.git'
    $remote = Single-Line 'git' @('ls-remote','--exit-code',$url,'refs/heads/main') 'Read GitHub main'
    $parts = @($remote -split '\s+')
    if ($parts.Count -lt 2 -or $parts[1] -cne 'refs/heads/main') { Stop-Update 'GitHub main could not be resolved safely' }
    $sha = [string]$parts[0]
    if ($sha -cnotmatch '^[0-9a-f]{40}$') { Stop-Update 'GitHub did not return a valid exact commit SHA' }
    Write-Host "Newest merged GitHub main: $sha" -ForegroundColor Cyan
    if ($sha -ceq $oldSha) {
        Write-Host 'Already installed at newest merged main. No update needed.' -ForegroundColor Green
        exit 0
    }
    Verify-CI $sha $Repository

    $candidateRoot = Join-Path $Base 'update-candidates'
    $candidate = Join-Path $candidateRoot $sha
    Reconcile-FailedCandidate $candidate $sha $Base
    if (Test-Path -LiteralPath $candidate) {
        Stop-Update "Candidate still exists ($candidate). No existing content will be overwritten"
    }
    New-Item -ItemType Directory -Path $candidateRoot -Force -ErrorAction Stop | Out-Null
    Run-External 'git' @('clone','--quiet','--no-checkout',$url,$candidate) 'Download isolated source without changing development worktrees'
    Run-External 'git' @('-C',$candidate,'checkout','--quiet','--detach',$sha) 'Pin downloaded source to exact GitHub SHA'
    Verify-Checkout $candidate $sha
    Run-External 'git' @('-C',$candidate,'merge-base','--is-ancestor',$oldSha,$sha) 'Verify candidate descends from installed release'
    Verify-Quiescent $oldRepo $state

    # The repository itself defines the full native gate. Do not synthesize a
    # GREEN receipt from GitHub CI, a cached test run or a smaller test suite.
    Write-Host "`n>>> Running repository-native FULL preflight on exact SHA $sha" -ForegroundColor Cyan
    $oldPythonPath = $env:PYTHONPATH
    $oldTestTimeout = $env:PREFLIGHT_TEST_TIMEOUT_SECONDS
    # The 5,064-test Windows suite reached 88% at the former 2,400s deadline
    # (2026-11-19). Give every original test up to 3,600s; no tests are
    # skipped, and a timeout or test failure still blocks promotion.
    if ([string]::IsNullOrWhiteSpace($oldTestTimeout)) {
        $env:PREFLIGHT_TEST_TIMEOUT_SECONDS = '3600'
        Write-Host 'FULL native test deadline: 3600s (bounded; all tests required).' -ForegroundColor Cyan
    }
    Push-Location $candidate
    try {
        $env:PYTHONPATH = Join-Path $candidate 'src'
        & python 'engineering/preflight.py'
        $testExit = $LASTEXITCODE
    } finally {
        $env:PYTHONPATH = $oldPythonPath
        $env:PREFLIGHT_TEST_TIMEOUT_SECONDS = $oldTestTimeout
        Pop-Location
    }
    if ($testExit -ne 0) { Stop-Update "Native FULL preflight failed (exit $testExit); no install attempted" }
    $evidence = Read-Json (Join-Path $candidate 'preflight-evidence.json')
    if ($evidence.status -cne 'GREEN' -or $evidence.mode -cne 'FULL' -or $evidence.head_sha -cne $sha) {
        Stop-Update 'Exact-head native GREEN FULL evidence missing or inconsistent'
    }
    Verify-Checkout $candidate $sha
    Verify-CI $sha $Repository
    Verify-Quiescent $oldRepo $state

    $stage = Join-Path $candidate 'scripts\desktop-control\Stage-VerifiedLocalRelease.ps1'
    $promote = Join-Path $candidate 'scripts\desktop-control\Promote-DisabledLocalRelease.ps1'
    foreach ($script in @($stage, $promote)) {
        if (-not (Test-Path -LiteralPath $script -PathType Leaf)) {
            Stop-Update "Release lacks installed safety-gated tool: $script"
        }
    }
    $runner = @('-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-File')
    Run-External 'powershell.exe' ($runner + @($stage,'-SourceRepo',$candidate,'-Base',$Base)) 'Stage dry-run (no changes)'
    Run-External 'powershell.exe' ($runner + @($stage,'-SourceRepo',$candidate,'-Base',$Base,'-Apply')) 'Stage verified release and receipt'
    Verify-Quiescent $oldRepo $state
    Run-External 'powershell.exe' ($runner + @($promote,'-NewSha',$sha,'-Base',$Base)) 'Promotion dry-run (no changes)'
    Run-External 'powershell.exe' ($runner + @($promote,'-NewSha',$sha,'-Base',$Base,'-Apply')) 'Promote verified release, leaving engine disabled'

    $newPin = Read-Json (Join-Path $state 'supervisor-pinned-release.json')
    $actorPin = Read-Json (Join-Path $state 'actor-local-promotion.json')
    if ($newPin.accepted_sha -cne $sha -or $actorPin.accepted_sha -cne $sha) {
        Stop-Update 'Post-install pins do not match new exact SHA'
    }
    $newRelease = Join-Path (Join-Path $Base 'releases') $sha
    Verify-Checkout $newRelease $sha
    Verify-Quiescent $newRelease $state
    $readinessScript = Join-Path $Base 'Check-Development-ResumeReady.ps1'
    $readyOutput = Single-Line 'powershell.exe' @('-NoProfile','-NonInteractive','-File',$readinessScript) 'Read-only installed-release readiness'
    try { $readiness = $readyOutput | ConvertFrom-Json -ErrorAction Stop }
    catch { Stop-Update 'Installed-release readiness output was not valid JSON' }
    if ($readiness.ready -ne $true -or $readiness.status -cne 'RESUME_READY') {
        Stop-Update "Installed release is not ready: $($readiness.status)"
    }
    # Cleanup is strictly post-success. Any housekeeping failure is a warning,
    # not a false report that the already verified installation failed.
    try {
        Invoke-VerifiedHousekeeping $Base $sha
    } catch {
        Write-Warning "Verified installation succeeded; optional housekeeping was skipped: $($_.Exception.Message)"
    }
    Write-Host "`nVERIFIED RELEASE PINNED: $sha" -ForegroundColor Green
    Write-Host 'Both tasks remain DISABLED. Owner control remains held.' -ForegroundColor Green
    Write-Host 'Use your existing Take the Wheel icon to authorize and start the new release.' -ForegroundColor Green
    exit 0
} catch {
    Write-Host "`n$($_.Exception.Message)" -ForegroundColor Red
    Write-Host 'No safety gate was bypassed. If staging or promotion partially started, inspect the existing local receipts/backups before retrying.' -ForegroundColor Yellow
    exit 1
}
