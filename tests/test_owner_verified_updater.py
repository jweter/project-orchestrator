"""The owner-operated updater must not rerun the same failed release by default."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest


UPDATER = Path(__file__).resolve().parents[1] / "scripts/desktop-control/IronGod-Update.ps1"


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell updater")
def test_repeat_release_test_failure_requires_explicit_retry(tmp_path):
    powershell = shutil.which("powershell.exe")
    assert powershell
    harness = tmp_path / "check-retry.ps1"
    harness.write_text(
        r'''
param([string]$Updater, [string]$Scratch)
$ErrorActionPreference = 'Stop'
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($Updater, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw ($errors -join '; ') }
$fn = $ast.Find({
    param($node)
    $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
        $node.Name -eq 'Reconcile-FailedCandidate'
}, $false)
if (-not $fn) { throw 'Missing reconciliation function' }
. ([scriptblock]::Create($fn.Extent.Text))
function Stop-Update([string]$reason) { throw $reason }
function Verify-Checkout {}
function Get-CimInstance { throw 'PASSED_RETRY_GUARD' }
function Read-Json {
    [pscustomobject]@{
        head_sha = $sha; mode = 'FULL'; status = 'FAILED'
        results = @([pscustomobject]@{
            name = 'tests'; returncode = 1; failed_test_nodes = @('tests/test_lane.py::test_fixture')
        })
    }
}
$sha = 'a' * 40
$candidate = Join-Path $Scratch $sha
New-Item -ItemType Directory -Path $candidate | Out-Null
foreach ($retry in @($false, $true)) {
    $RetryFailedCandidate = $retry
    $message = ''
    try { Reconcile-FailedCandidate $candidate $sha $Scratch }
    catch { $message = $_.Exception.Message }
    if (-not $retry -and $message -notlike '*already failed the local test suite*') { throw $message }
    if ($retry -and $message -ne 'PASSED_RETRY_GUARD') { throw $message }
    if (-not (Test-Path -LiteralPath $candidate)) { throw 'Candidate moved' }
}
''',
        encoding="utf-8",
    )
    result = subprocess.run(
        [powershell, "-NoProfile", "-NonInteractive", "-File", str(harness), str(UPDATER), str(tmp_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
