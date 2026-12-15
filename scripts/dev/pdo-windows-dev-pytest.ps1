function Invoke-PdoWindowsDevPytest {
  param(
    [Parameter(Mandatory = $true)][string]$RepoRoot,
    [Parameter(Mandatory = $true)][string]$RunDirectory,
    [Parameter(Mandatory = $true)][string[]]$PytestArguments
  )
  $ErrorActionPreference = "Stop"
  $safeStdout = Join-Path $RunDirectory "pytest.stdout.log"
  $safeStderr = Join-Path $RunDirectory "pytest.stderr.log"
  $rawStdout = Join-Path $RunDirectory "pytest.stdout.raw.log"
  $rawStderr = Join-Path $RunDirectory "pytest.stderr.raw.log"
  foreach ($artifact in @($safeStdout, $safeStderr, $rawStdout, $rawStderr)) {
    if (Test-Path -LiteralPath $artifact) {
      Remove-Item -LiteralPath $artifact -Force
    }
  }
  $serviceRoot = Join-Path $RepoRoot "services\api"
  $uv = (Get-Command uv -ErrorAction Stop).Source
  $quotedArguments = @("run", "pytest") + $PytestArguments | ForEach-Object {
    $value = [string]$_
    if ($value -match '[\s"]') {
      '"' + ($value -replace '"', '\"') + '"'
    } else {
      $value
    }
  }
  $process = Start-Process `
    -FilePath $uv `
    -ArgumentList ($quotedArguments -join " ") `
    -WorkingDirectory $serviceRoot `
    -RedirectStandardOutput $rawStdout `
    -RedirectStandardError $rawStderr `
    -NoNewWindow `
    -Wait `
    -PassThru
  $pytestExitCode = [int]$process.ExitCode
  $junitPath = Join-Path $RunDirectory "pytest-results.xml"
  Push-Location $serviceRoot
  try {
    $redactionOutput = & $uv run python -B scripts/pdo_test_run_receipt.py redact-artifacts `
      --junit $junitPath `
      --raw-stdout $rawStdout `
      --safe-stdout $safeStdout `
      --raw-stderr $rawStderr `
      --safe-stderr $safeStderr
    $redactionExitCode = $LASTEXITCODE
    $null = $redactionOutput
  } finally {
    Pop-Location
    foreach ($rawArtifact in @($rawStdout, $rawStderr)) {
      if (Test-Path -LiteralPath $rawArtifact) {
        Remove-Item -LiteralPath $rawArtifact -Force -ErrorAction SilentlyContinue
      }
    }
  }
  if ($redactionExitCode -ne 0) {
    throw "Windows Dev pytest log redaction failed with exit code $redactionExitCode."
  }
  return [int]$pytestExitCode
}
