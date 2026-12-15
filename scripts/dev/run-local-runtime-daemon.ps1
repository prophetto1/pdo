[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
. (Join-Path $PSScriptRoot "local-runtime-uv-env.ps1")

$processExitCode = 1
Push-Location $RepoRoot
try {
  & uv run --project services/local-runtime pdo-local-runtime run
  $processExitCode = $LASTEXITCODE
} finally {
  Pop-Location
}

exit $processExitCode
