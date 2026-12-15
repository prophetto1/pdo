$ErrorActionPreference = 'Stop'
$Root = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
. (Join-Path $Root 'scripts/dev/api-uv-env.ps1')
$python = Join-Path $env:UV_PROJECT_ENVIRONMENT 'Scripts/python.exe'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
  throw "The API Python environment is unavailable."
}
$apiDir = Join-Path $Root 'services/api'
Push-Location $apiDir
try {
  & $python -B -m pytest --noconftest -q -p no:cacheprovider -W ignore::DeprecationWarning tests/test_cli_event_loop.py
  if ($LASTEXITCODE -ne 0) { throw "Windows API listener tests failed ($LASTEXITCODE)." }
} finally {
  Pop-Location
}
$tempRoot = [IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd('\', '/')
$probeDir = Join-Path $tempRoot ("pdo-listener-loop-" + [Guid]::NewGuid().ToString('N'))
$probeFile = $null
if (Test-Path -LiteralPath $probeDir) { throw "Unexpected existing listener probe directory." }
$created = New-Item -ItemType Directory -Path $probeDir -ErrorAction Stop
$probeDir = $created.FullName
$probeFile = Join-Path $probeDir 'loop-selection.json'
if ([IO.Path]::GetFullPath((Split-Path -Parent $probeDir)).TrimEnd('\', '/') -ne $tempRoot) {
  throw "Listener probe directory escaped the verified temp root."
}
$previousLoopFactory = $env:PDO_E2E_LOOP_FACTORY_PATH
$previousArtifactDir = $env:PDO_E2E_ARTIFACT_DIR
$previousPythonPath = $env:PYTHONPATH
try {
  $env:PDO_E2E_LOOP_FACTORY_PATH = 'app.cli:windows_proactor_event_loop_factory'
  $env:PDO_E2E_ARTIFACT_DIR = $probeDir
  $env:PYTHONPATH = $Root
  Push-Location $Root
  try {
    & $python -B -c "import json, os, sys; from pathlib import Path; sys.path.insert(0, os.getcwd()); from tests.e2e.support import live_room_api as mod; loop = mod._record_selected_loop_factory(); loop.close(); rec = json.loads((Path(os.environ['PDO_E2E_ARTIFACT_DIR']) / 'loop-selection.json').read_text(encoding='utf-8')); assert rec.get('selected_repaired_proactor') is True and rec.get('used_stock_fallback') is False and str(rec.get('proactor_class','')).endswith('_ListenerSafeIocpProactor'), rec; print('LOOP_SELECTION_OK')"
    if ($LASTEXITCODE -ne 0) { throw "launcher loop-selection check failed ($LASTEXITCODE)." }
  } finally {
    Pop-Location
  }
} finally {
  if ($null -eq $previousLoopFactory) { Remove-Item Env:PDO_E2E_LOOP_FACTORY_PATH -ErrorAction SilentlyContinue } else { $env:PDO_E2E_LOOP_FACTORY_PATH = $previousLoopFactory }
  if ($null -eq $previousArtifactDir) { Remove-Item Env:PDO_E2E_ARTIFACT_DIR -ErrorAction SilentlyContinue } else { $env:PDO_E2E_ARTIFACT_DIR = $previousArtifactDir }
  if ($null -eq $previousPythonPath) { Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue } else { $env:PYTHONPATH = $previousPythonPath }
  if ($probeFile -and (Test-Path -LiteralPath $probeFile -PathType Leaf)) {
    Remove-Item -LiteralPath $probeFile -Force -ErrorAction Stop
  }
  if (Test-Path -LiteralPath $probeDir -PathType Container) {
    if (@(Get-ChildItem -LiteralPath $probeDir -Force).Count -ne 0) {
      throw "Listener probe temp directory is not empty; refusing recursive cleanup: $probeDir"
    }
    Remove-Item -LiteralPath $probeDir -Force -ErrorAction Stop
  }
}
