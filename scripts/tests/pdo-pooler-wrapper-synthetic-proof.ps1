# No-DB executable synthetic proof for the PDO local harness database wrapper.
# Invoke from the PDO checkout with:
#   powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts/tests/pdo-pooler-wrapper-synthetic-proof.ps1

$ErrorActionPreference = "Stop"
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$pythonApiPath = ConvertTo-Json -InputObject (Join-Path $repoRoot 'services/api') -Compress
$wrapperPath = Join-Path $repoRoot "scripts\dev\supabase-test-database.ps1"
$taskerRunnerPath = Join-Path $repoRoot "scripts\dev\run-pdo-tasker-verification.ps1"
$receiptScript = Join-Path $repoRoot "services\api\scripts\pdo_test_run_receipt.py"
$proofTemp = Join-Path ([IO.Path]::GetTempPath()) ("pdo-pooler-synthetic-" + [Guid]::NewGuid().ToString("N"))
$null = New-Item -ItemType Directory -Force -Path $proofTemp
$createdRunDirs = New-Object System.Collections.Generic.List[string]
$createdHarnessResultFiles = New-Object System.Collections.Generic.List[string]

function Assert-PdoProof {
  param([bool] $Condition, [string] $Message)
  if (-not $Condition) {
    throw ("PROOF_FAILED: " + $Message)
  }
}

function Assert-NoRawSentinel {
  param([string] $Text, [string] $Label, [string] $Sentinel)
  if ($null -ne $Text -and $Text.Contains($Sentinel)) {
    throw ("PROOF_FAILED: sentinel leaked in " + $Label)
  }
}

function Parse-PowerShellFile {
  param([string] $Path)
  $tokens = $null
  $errors = $null
  [void][System.Management.Automation.Language.Parser]::ParseFile($Path, [ref]$tokens, [ref]$errors)
  if ($errors.Count -gt 0) {
    throw ("PROOF_FAILED: PowerShell AST parse failed for " + [IO.Path]::GetFileName($Path))
  }
}

function Get-PdoFileSha256Lower {
  param([string] $Path)
  return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

$sentinel = "SyntheticPoolerSentinel-7f3c9a2b6d4e8f10"
$syntheticUrl = "postgresql://pdo_test_proof:$sentinel@db.synthetic.invalid:5432/pdo_test_proof_synthetic?sslmode=verify-full"
$script:SyntheticScenario = "success"
$script:SyntheticCalls = New-Object System.Collections.Generic.List[object]
$script:SyntheticBodyRuns = 0
$script:SyntheticBodyDatabase = $null
$script:SyntheticBodyUrl = $null
$script:SyntheticBodyLane = $null
$script:SyntheticBodyRunDir = $null
$script:SyntheticBodyRunId = $null
$script:SyntheticEnvAtCreate = $null
$script:SyntheticEnvAtMigrate = $null
$script:SyntheticEnvBeforeCleanup = $null
$script:SyntheticRecoverInsideBody = $null
$script:SyntheticChildCapture = $null
$script:SyntheticManagerFail = $false
$script:SyntheticFailResultWrite = $false
$script:SyntheticMigrateCalls = 0
$script:ShadowCalls = New-Object System.Collections.Generic.List[object]

$previousSentinelEnv = [Environment]::GetEnvironmentVariable("PDO_TEST_DATABASE_PASSWORD", "Process")
$previousTempEnv = [Environment]::GetEnvironmentVariable("TEMP", "Process")
$previousTmpEnv = [Environment]::GetEnvironmentVariable("TMP", "Process")
$previousAdminEnv = [Environment]::GetEnvironmentVariable("PDO_TEST_DATABASE_ADMIN_URL", "Process")
$previousLaneEnv = [Environment]::GetEnvironmentVariable("PDO_TEST_DATABASE_LANE", "Process")
$previousRunDirEnv = [Environment]::GetEnvironmentVariable("PDO_TEST_RUN_DIR", "Process")
$previousRunIdEnv = [Environment]::GetEnvironmentVariable("PDO_TEST_RUN_ID", "Process")
$previousTestUrlEnv = [Environment]::GetEnvironmentVariable("PDO_TEST_DATABASE_URL", "Process")
$previousTaskerEvidenceEnv = [Environment]::GetEnvironmentVariable("PDO_TASKER_EVIDENCE_DIR", "Process")
$env:PDO_TEST_DATABASE_PASSWORD = $sentinel
$seamTempWatch = Join-Path $proofTemp "temp-watch"
$null = New-Item -ItemType Directory -Force -Path $seamTempWatch
$env:TEMP = $seamTempWatch
$env:TMP = $seamTempWatch

try {
  Assert-PdoProof (Test-Path -LiteralPath $wrapperPath -PathType Leaf) "wrapper script missing"
  Parse-PowerShellFile -Path $wrapperPath
  if (Test-Path -LiteralPath $taskerRunnerPath -PathType Leaf) {
    Parse-PowerShellFile -Path $taskerRunnerPath
  }
  . $wrapperPath

  $mutationScript = Join-Path $proofTemp "synthetic-receipt-mutation.py"
  $mutationText = @(
    "import pathlib, sys",
    "sys.path.insert(0, $pythonApiPath)",
    "from scripts import pdo_test_run_receipt as r",
    "run_dir = pathlib.Path(sys.argv[1])",
    "action = sys.argv[2]",
    "name = sys.argv[3]",
    "purpose = sys.argv[4] if len(sys.argv) > 4 else ''",
    "if action == 'create':",
    "    r.register_database_intent(run_dir, name, purpose)",
    "    r.mark_database(run_dir, name, 'tagged')",
    "elif action == 'drop':",
    "    r.mark_database(run_dir, name, 'dropped_verified_absent')",
    "else:",
    "    raise SystemExit(2)"
  ) -join "`n"
  [IO.File]::WriteAllText($mutationScript, $mutationText + "`n", [Text.UTF8Encoding]::new($false))

  $failingChildScript = Join-Path $proofTemp "failing-child.py"
  $failingChildText = @(
    "import sys",
    "sentinel = sys.argv[1]",
    "sys.stdout.write('child-output-marker ' + sentinel + '\n')",
    "sys.stderr.write('child-error-marker ' + sentinel + '\n')",
    "raise SystemExit(42)"
  ) -join "`n"
  [IO.File]::WriteAllText($failingChildScript, $failingChildText + "`n", [Text.UTF8Encoding]::new($false))

  $script:SyntheticPython = Get-PdoLaneApiPython

  function Invoke-SyntheticReceiptMutation {
    param([string] $Action, [string] $DatabaseName, [string] $Purpose)
    $runDir = [Environment]::GetEnvironmentVariable("PDO_TEST_RUN_DIR", "Process")
    Push-Location (Join-Path $repoRoot "services\api")
    try {
      & $script:SyntheticPython -B $mutationScript $runDir $Action $DatabaseName $Purpose | Out-Null
      if ($LASTEXITCODE -ne 0) { throw "synthetic receipt mutation failed" }
    } finally {
      Pop-Location
    }
  }

  $proofOriginalWriteHarnessResult = ${function:Write-PdoHarnessResult}
  function Write-PdoHarnessResult {
    param(
      [Parameter(Mandatory = $true)][string] $ResultPath,
      [Parameter(Mandatory = $true)] $Result
    )
    if ($script:SyntheticFailResultWrite) {
      $script:SyntheticFailResultWrite = $false
      throw [System.IO.IOException]::new("forced synthetic result write failure")
    }
    & $proofOriginalWriteHarnessResult -ResultPath $ResultPath -Result $Result
  }

  # Override only external process seams; receipt init/verify-run/lock/recovery stay real.
  function Invoke-PdoLaneValidate {
    param([Parameter(Mandatory = $true)][string] $RunDir)
    if ($script:SyntheticScenario -eq "malformed_validate") {
      throw [System.IO.InvalidDataException]::new("malformed synthetic receipt")
    }
    return @('{"all_pass":true}')
  }

  function Get-PdoSupabaseTestDatabaseUrl {
    param([Parameter(Mandatory = $true)][string] $DatabaseName)
    return $syntheticUrl
  }

  function Invoke-PdoSupabaseTestDatabaseManager {
    param(
      [Parameter(Mandatory = $true)][ValidateSet("create", "drop")][string] $Action,
      [Parameter(Mandatory = $true)][string] $DatabaseName,
      [string] $Purpose = ""
    )
    $lane = [Environment]::GetEnvironmentVariable("PDO_TEST_DATABASE_LANE", "Process")
    $script:SyntheticCalls.Add([ordered]@{
      action = $Action
      database = $DatabaseName
      purpose = $Purpose
      lane = $lane
      run_dir = [Environment]::GetEnvironmentVariable("PDO_TEST_RUN_DIR", "Process")
    })
    if ($Action -eq "create") {
      $script:SyntheticEnvAtCreate = [Environment]::GetEnvironmentVariable("PDO_TEST_DATABASE_URL", "Process")
      if ($script:SyntheticScenario -eq "sentinel_child_fail") {
        $capture = Invoke-PdoCapturedProcess -FilePath $script:SyntheticPython -Arguments @("-B", $failingChildScript, $sentinel) -WorkingDirectory $proofTemp -Stage "database:create"
        $script:SyntheticChildCapture = $capture
        throw (Invoke-PdoRedactText -Text ("Disposable Supabase database create failed for $DatabaseName (exit $($capture.ExitCode)): $($capture.StdErr.Trim())"))
      }
      if ($lane -eq "windows-dev-pooler") {
        Invoke-SyntheticReceiptMutation -Action "create" -DatabaseName $DatabaseName -Purpose $Purpose
      }
      return
    }
    if ($lane -eq "windows-dev-pooler") {
      if ($script:SyntheticScenario -eq "cleanup_fail" -or $script:SyntheticScenario -eq "cleanup_only_fail") {
        # Leave the real receipt active/nonterminal and report a settled failure.
        throw [System.InvalidOperationException]::new("synthetic drop failure (exit 17)")
      }
      Invoke-SyntheticReceiptMutation -Action "drop" -DatabaseName $DatabaseName -Purpose $Purpose
    }
  }

  function Initialize-PdoSupabaseTestDatabase {
    param([Parameter(Mandatory = $true)][string] $DatabaseUrl)
    $script:SyntheticMigrateCalls++
    $script:SyntheticEnvAtMigrate = [Environment]::GetEnvironmentVariable("PDO_TEST_DATABASE_URL", "Process")
    if ($script:SyntheticScenario -eq "migrate_fail") {
      throw [System.InvalidOperationException]::new("synthetic migration failure (exit 23)")
    }
  }

  function Invoke-LegacyInProcessPowerShellHolderProof {
    $holderRoot = Join-Path $proofTemp "lock-holder"
    $runId = "holder-run-" + [Guid]::NewGuid().ToString("N").Substring(0, 10)
    Push-Location (Join-Path $repoRoot "services\api")
    try {
      & $script:SyntheticPython -B scripts/pdo_test_run_receipt.py init --run-dir (Join-Path $holderRoot $runId) --run-id $runId --lane windows-dev-pooler --selection "harness:lock-proof" | Out-Null
      if ($LASTEXITCODE -ne 0) { throw "proof receipt init failed" }
    } finally {
      Pop-Location
    }
    $runDir = Join-Path $holderRoot $runId
    $lockPath = Join-Path $runDir "live.lock"
    $stream = [IO.File]::Open($lockPath, [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
    try {
      $stream.SetLength(1)
      $stream.WriteByte(0)
      $stream.Flush()
      Push-Location (Join-Path $repoRoot "services\api")
      try {
        $recoverText = & $script:SyntheticPython -B scripts/pdo_test_run_receipt.py recover --receipt (Join-Path $runDir "receipt.json") 2>&1
        $recoverExit = $LASTEXITCODE
      } finally {
        Pop-Location
      }
      Assert-PdoProof ($recoverExit -eq 1) "recover while PowerShell live.lock held did not exit 1"
      $recoverJson = ($recoverText -join "`n") | ConvertFrom-Json
      Assert-PdoProof ($recoverJson.status -eq "blocked_handoff") "recover while lock held not blocked_handoff"
      Assert-PdoProof ($recoverJson.reason -eq "active_run_lock_held") "recover while lock held wrong reason"
      $script:SyntheticCallsBeforeHolder = $script:SyntheticCalls.Count
    } finally {
      $stream.Dispose()
    }
    $probe = [IO.File]::Open($lockPath, [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
    $probe.Dispose()
  }

  $successBody = {
    param($DatabaseName)
    $script:SyntheticBodyRuns++
    $script:SyntheticBodyDatabase = $DatabaseName
    $script:SyntheticBodyUrl = [Environment]::GetEnvironmentVariable("PDO_TEST_DATABASE_URL", "Process")
    $script:SyntheticBodyLane = [Environment]::GetEnvironmentVariable("PDO_TEST_DATABASE_LANE", "Process")
    $script:SyntheticBodyRunDir = [Environment]::GetEnvironmentVariable("PDO_TEST_RUN_DIR", "Process")
    $script:SyntheticBodyRunId = [Environment]::GetEnvironmentVariable("PDO_TEST_RUN_ID", "Process")
    Write-Output "PDO-BODY-OUTPUT-MARKER"
    if ($script:SyntheticScenario -eq "success" -and $script:SyntheticBodyLane -eq "windows-dev-pooler" -and $script:SyntheticBodyRunDir) {
      $receipt = Join-Path $script:SyntheticBodyRunDir "receipt.json"
      Push-Location (Join-Path $repoRoot "services\api")
      try {
        $recoverLines = & $script:SyntheticPython -B scripts/pdo_test_run_receipt.py recover --receipt $receipt 2>&1
        $recoverExit = $LASTEXITCODE
      } finally {
        Pop-Location
      }
      $script:SyntheticRecoverInsideBody = [pscustomobject]@{
        ExitCode = $recoverExit
        Output = ($recoverLines -join "`n")
      }
    }
    if ($script:SyntheticScenario -eq "body_fail" -or $script:SyntheticScenario -eq "cleanup_fail") {
      throw "synthetic body failure primary-marker"
    }
    if ($script:SyntheticScenario -eq "sentinel_throw") {
      throw ("synthetic body throw " + $sentinel)
    }
  }

  function Invoke-PoolerHarnessScenario {
    param([string] $Scenario, [string] $ResultPath, [scriptblock] $Body, [string] $Purpose = "tasker")
    $script:SyntheticScenario = $Scenario
    $script:SyntheticBodyRuns = 0
    $script:SyntheticBodyUrl = $null
    $script:SyntheticBodyLane = $null
    $script:SyntheticBodyRunDir = $null
    $script:SyntheticBodyRunId = $null
    $script:SyntheticEnvAtCreate = $null
    $script:SyntheticEnvAtMigrate = $null
    $script:SyntheticRecoverInsideBody = $null
    $script:SyntheticCalls.Clear()
    $thrown = $null
    $ordinary = $null
    $script:SyntheticLastThrown = $null
    try {
      $ordinary = (& {
        try {
          Invoke-WithPdoSupabaseTestDatabase -Purpose $Purpose -TestDatabaseLane "windows-dev-pooler" -ResultPath $ResultPath -Body $Body
        } catch {
          $script:SyntheticLastThrown = $_.Exception.Message
          Write-Output ("PDO-SYNTHETIC-THROWN:" + $script:SyntheticLastThrown)
        }
      } *>&1 | Out-String)
    } catch {
      $thrown = $_.Exception.Message
      $script:SyntheticLastThrown = $thrown
    }
    if ($script:SyntheticBodyRunDir -and (Test-Path -LiteralPath $script:SyntheticBodyRunDir)) {
      if (-not $createdRunDirs.Contains($script:SyntheticBodyRunDir)) { $createdRunDirs.Add($script:SyntheticBodyRunDir) }
    }
    if ($ResultPath -and (Test-Path -LiteralPath $ResultPath)) {
      try {
        $resultJson = Get-Content -Raw -LiteralPath $ResultPath | ConvertFrom-Json
        if ($resultJson.run_dir -and (Test-Path -LiteralPath $resultJson.run_dir)) {
          if (-not $createdRunDirs.Contains($resultJson.run_dir)) { $createdRunDirs.Add($resultJson.run_dir) }
        }
      } catch {
      }
    }
    return [pscustomobject]@{ Output = $ordinary; Thrown = $thrown; ThrownText = $script:SyntheticLastThrown }
  }

  # 1. Success path with lock/recovery inside body.
  $successResult = Join-Path $proofTemp "success-result.json"
  $priorTestEnv = "prior-test-url-value-123456"
  [Environment]::SetEnvironmentVariable("PDO_TEST_DATABASE_URL", $priorTestEnv, "Process")
  $run = Invoke-PoolerHarnessScenario -Scenario "success" -ResultPath $successResult -Body $successBody -Purpose "add_agent_openagents"
  [Environment]::SetEnvironmentVariable("PDO_TEST_DATABASE_URL", $previousTestUrlEnv, "Process")
  Assert-PdoProof ($run.Thrown -eq $null) "success scenario threw"
  Assert-PdoProof ($run.Output -match "PDO-BODY-OUTPUT-MARKER") "body output marker missing from ordinary capture"
  Assert-PdoProof (Test-Path -LiteralPath $successResult) "success result file missing"
  $successJson = Get-Content -Raw -LiteralPath $successResult | ConvertFrom-Json
  Assert-PdoProof ($successJson.outcome -eq "complete") "success outcome not complete"
  Assert-PdoProof ($successJson.stage -eq "complete") "success stage not complete"
  Assert-PdoProof ($successJson.body_completed -eq $true) "success body_completed false"
  Assert-PdoProof ($successJson.primary_failure -eq $null) "success has primary failure"
  Assert-PdoProof ($successJson.database_outcome.state -eq "dropped_verified_absent") "success database not terminal"
  Assert-PdoProof ($successJson.database_outcome.terminal -eq $true) "success database terminal false"
  Assert-PdoProof ($successJson.cleanup.attempted -eq $true) "success cleanup not attempted"
  Assert-PdoProof ($successJson.body_stdout_captured -eq $false) "body stdout captured field wrong"
  Assert-PdoProof ($successJson.receipt_sha256_after_terminal -match "^[a-f0-9]{64}$") "success receipt digest missing"
  Assert-PdoProof ($successJson.body_completed -eq $true) "success body completion lost"
  Assert-PdoProof (-not (Get-Content -Raw -LiteralPath $successResult).Contains("PDO-BODY-OUTPUT-MARKER")) "body marker leaked into result JSON"
  Assert-PdoProof ($script:SyntheticBodyUrl -eq $syntheticUrl) "body did not receive synthetic test URL"
  Assert-PdoProof ($script:SyntheticEnvAtCreate -ne $syntheticUrl) "test URL exposed before create"
  Assert-PdoProof ($script:SyntheticEnvAtMigrate -ne $syntheticUrl) "test URL exposed during migration"
  Assert-PdoProof ($run.Output -notmatch "`"schema_version`"") "result metadata merged into ordinary stdout"
  Assert-PdoProof ($script:SyntheticCalls.Count -eq 2) "success create/drop call count wrong"
  Assert-PdoProof ($script:SyntheticCalls[0].action -eq "create" -and $script:SyntheticCalls[1].action -eq "drop") "success call order wrong"
  Assert-PdoProof ($script:SyntheticCalls[0].purpose -eq "add_agent_openagents") "explicit pooler purpose was not passed to manager"
  Assert-PdoProof ($script:SyntheticRecoverInsideBody -ne $null -and $script:SyntheticRecoverInsideBody.ExitCode -eq 1) "recover inside body was not blocked"
  $insideRecover = $script:SyntheticRecoverInsideBody.Output | ConvertFrom-Json
  Assert-PdoProof ($insideRecover.status -eq "blocked_handoff" -and $insideRecover.reason -eq "active_run_lock_held") "recover inside body wrong result"
  $successRunDir = $script:SyntheticBodyRunDir
  $lockPath = Join-Path $successRunDir "live.lock"
  $lockProbe = [IO.File]::Open($lockPath, [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
  $lockProbe.Dispose()
  Assert-PdoProof ($null -eq [Environment]::GetEnvironmentVariable("PDO_TEST_DATABASE_URL", "Process") -or [Environment]::GetEnvironmentVariable("PDO_TEST_DATABASE_URL", "Process") -eq $previousTestUrlEnv) "success env not restored"
  Assert-PdoProof ([string]::IsNullOrWhiteSpace($env:PDO_TEST_RUN_DIR) -and [string]::IsNullOrWhiteSpace($env:PDO_TEST_RUN_ID)) "success run env not restored"
  Assert-NoRawSentinel -Text $run.Output -Label "success ordinary output" -Sentinel $sentinel
  Assert-NoRawSentinel -Text (Get-Content -Raw -LiteralPath $successResult) -Label "success result" -Sentinel $sentinel

  # 2. Body failure: primary retained, drop still runs, evidence written, env restored.
  $bodyFailResult = Join-Path $proofTemp "body-fail-result.json"
  $run = Invoke-PoolerHarnessScenario -Scenario "body_fail" -ResultPath $bodyFailResult -Body $successBody -Purpose "add_agent_openagents"
  $json = Get-Content -Raw -LiteralPath $bodyFailResult | ConvertFrom-Json
  Assert-PdoProof ($run.Output -match "PDO-BODY-OUTPUT-MARKER") "body failure lost ordinary body output"
  Assert-PdoProof ($json.outcome -eq "failed") "body failure outcome not failed"
  Assert-PdoProof ($json.primary_failure.stage -eq "body") "body failure primary stage wrong"
  Assert-PdoProof ($json.primary_failure.reason -match "primary-marker") "body failure primary reason lost"
  Assert-PdoProof ($json.database_outcome.state -eq "dropped_verified_absent") "body failure did not drop db"
  Assert-PdoProof ($json.cleanup.attempted -eq $true) "body failure cleanup not attempted"
  Assert-PdoProof ($script:SyntheticCalls.Count -eq 2) "body failure drop did not run"
  Assert-PdoProof ($run.Output -match "PDO-SYNTHETIC-THROWN") "body failure did not rethrow sanitized error"
  Assert-NoRawSentinel -Text $run.Output -Label "body failure ordinary output" -Sentinel $sentinel

  # 3. Failed migration: drop runs, failure stage migrate retained.
  $migrateResult = Join-Path $proofTemp "migrate-fail-result.json"
  $run = Invoke-PoolerHarnessScenario -Scenario "migrate_fail" -ResultPath $migrateResult -Body $successBody -Purpose "add_agent_openagents"
  $json = Get-Content -Raw -LiteralPath $migrateResult | ConvertFrom-Json
  Assert-PdoProof ($json.outcome -eq "failed") "migration failure outcome not failed"
  Assert-PdoProof ($json.primary_failure.stage -eq "migrate") "migration failure stage wrong"
  Assert-PdoProof ($json.primary_failure.return_code -eq 23) "migration failure return code lost"
  Assert-PdoProof ($json.database_outcome.state -eq "dropped_verified_absent") "migration failure did not drop db"
  Assert-PdoProof ($script:SyntheticCalls.Count -eq 2) "migration failure drop did not run"

  # 4. Nonterminal receipt after failed cleanup: primary preserved separately from secondary cleanup failure.
  $cleanupResult = Join-Path $proofTemp "cleanup-fail-result.json"
  $run = Invoke-PoolerHarnessScenario -Scenario "cleanup_fail" -ResultPath $cleanupResult -Body $successBody -Purpose "add_agent_openagents"
  $json = Get-Content -Raw -LiteralPath $cleanupResult | ConvertFrom-Json
  Assert-PdoProof ($json.outcome -eq "failed") "cleanup failure outcome not failed"
  Assert-PdoProof ($json.primary_failure.stage -eq "body") "cleanup failure overwrote primary body failure"
  Assert-PdoProof ($json.cleanup.attempted -eq $true) "cleanup failure cleanup not attempted"
  Assert-PdoProof ($json.cleanup.secondary_failure.error_type -eq "InvalidOperationException") "cleanup failure secondary not retained"
  Assert-PdoProof ($json.database_outcome.terminal -eq $false) "cleanup failure nonterminal receipt claimed terminal"
  Assert-PdoProof ($json.database_outcome.state -eq "tagged") "cleanup failure receipt state not preserved"
  Assert-PdoProof ($json.primary_failure.reason -match "primary-marker") "cleanup failure primary reason lost"
  Assert-PdoProof ($json.cleanup.secondary_failure.return_code -eq 17) "cleanup failure secondary return code lost"
  $cleanupRunDir = $script:SyntheticBodyRunDir
  $lockProbe = [IO.File]::Open((Join-Path $cleanupRunDir "live.lock"), [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
  $lockProbe.Dispose()

  # 5. Explicit direct under ambient windows lane/run vars selects direct and restores exact ambient values.
  $directResult = Join-Path $proofTemp "direct-result.json"
  $ambientLane = "windows-dev-pooler"
  $ambientRunDir = Join-Path $proofTemp "ambient-run-dir"
  $ambientRunId = "ambient-run-id-value"
  $ambientTestUrl = "ambient-test-url-value-123456"
  [Environment]::SetEnvironmentVariable("PDO_TEST_DATABASE_LANE", $ambientLane, "Process")
  [Environment]::SetEnvironmentVariable("PDO_TEST_RUN_DIR", $ambientRunDir, "Process")
  [Environment]::SetEnvironmentVariable("PDO_TEST_RUN_ID", $ambientRunId, "Process")
  [Environment]::SetEnvironmentVariable("PDO_TEST_DATABASE_URL", $ambientTestUrl, "Process")
  $script:SyntheticScenario = "success"
  $script:SyntheticBodyRuns = 0
  $script:SyntheticBodyLane = $null
  $script:SyntheticBodyRunDir = "unset"
  $script:SyntheticBodyRunId = "unset"
  $script:SyntheticBodyUrl = $null
  $script:SyntheticCalls.Clear()
  $directOutput = $null
  $directThrown = $null
  try {
    $directOutput = (& {
      try {
        Invoke-WithPdoSupabaseTestDatabase -Purpose "add_agent_openagents" -TestDatabaseLane "direct" -ResultPath $directResult -Body $successBody
      } catch {
        Write-Output ("PDO-SYNTHETIC-THROWN:" + $_.Exception.Message)
      }
    } *>&1 | Out-String)
  } catch {
    $directThrown = $_.Exception.Message
  }
  $directJson = Get-Content -Raw -LiteralPath $directResult | ConvertFrom-Json
  Assert-PdoProof ($directThrown -eq $null) "explicit direct threw"
  Assert-PdoProof ($directOutput -match "PDO-BODY-OUTPUT-MARKER") "explicit direct body marker missing"
  Assert-PdoProof ($script:SyntheticBodyLane -eq "direct") "explicit direct did not force direct lane in body"
  Assert-PdoProof ($script:SyntheticBodyRunDir -eq $null -or $script:SyntheticBodyRunDir -eq "") "explicit direct exposed ambient run dir"
  Assert-PdoProof ($script:SyntheticBodyRunId -eq $null -or $script:SyntheticBodyRunId -eq "") "explicit direct exposed ambient run id"
  Assert-PdoProof ($script:SyntheticBodyUrl -eq $syntheticUrl) "explicit direct body URL not scoped"
  Assert-PdoProof ($script:SyntheticCalls.Count -eq 2) "explicit direct create/drop count wrong"
  Assert-PdoProof ($directJson.lane -eq "direct" -and $directJson.outcome -eq "complete") "explicit direct result wrong"
  Assert-PdoProof ([Environment]::GetEnvironmentVariable("PDO_TEST_DATABASE_LANE", "Process") -eq $ambientLane) "explicit direct did not restore lane"
  Assert-PdoProof ([Environment]::GetEnvironmentVariable("PDO_TEST_RUN_DIR", "Process") -eq $ambientRunDir) "explicit direct did not restore run dir"
  Assert-PdoProof ([Environment]::GetEnvironmentVariable("PDO_TEST_RUN_ID", "Process") -eq $ambientRunId) "explicit direct did not restore run id"
  Assert-PdoProof ([Environment]::GetEnvironmentVariable("PDO_TEST_DATABASE_URL", "Process") -eq $ambientTestUrl) "explicit direct did not restore test url"
  Assert-PdoProof (-not (Test-Path -LiteralPath (Join-Path $ambientRunDir "receipt.json"))) "explicit direct created receipt"

  # 6. Explicit windows with ambient run dir refuses before manager/body and writes failed evidence.
  $staleResult = Join-Path $proofTemp "stale-result.json"
  $script:SyntheticCalls.Clear()
  $script:SyntheticBodyRuns = 0
  $staleMessage = $null
  try {
    Invoke-WithPdoSupabaseTestDatabase -Purpose "add_agent_openagents" -TestDatabaseLane "windows-dev-pooler" -ResultPath $staleResult -Body $successBody
  } catch {
    $staleMessage = $_.Exception.Message
  }
  Assert-PdoProof ($staleMessage -ne $null) "ambient windows run dir was not refused"
  Assert-PdoProof ($script:SyntheticCalls.Count -eq 0) "ambient stale run dir called manager"
  Assert-PdoProof ($script:SyntheticBodyRuns -eq 0) "ambient stale run dir called body"
  $staleJson = Get-Content -Raw -LiteralPath $staleResult | ConvertFrom-Json
  Assert-PdoProof ($staleJson.outcome -eq "failed" -and $staleJson.primary_failure.stage -eq "validation") "ambient stale result wrong"
  Assert-PdoProof ([Environment]::GetEnvironmentVariable("PDO_TEST_RUN_DIR", "Process") -eq $ambientRunDir) "ambient run dir changed after refusal"
  foreach ($pair in @(
    @("PDO_TEST_DATABASE_LANE", $previousLaneEnv),
    @("PDO_TEST_RUN_DIR", $previousRunDirEnv),
    @("PDO_TEST_RUN_ID", $previousRunIdEnv),
    @("PDO_TEST_DATABASE_URL", $previousTestUrlEnv)
  )) {
    [Environment]::SetEnvironmentVariable($pair[0], $pair[1], "Process")
  }

  # 7. Malformed validation/receipt fails closed before manager create/body.
  $malformedResult = Join-Path $proofTemp "malformed-result.json"
  $script:SyntheticCalls.Clear()
  $script:SyntheticBodyRuns = 0
  $run = Invoke-PoolerHarnessScenario -Scenario "malformed_validate" -ResultPath $malformedResult -Body $successBody -Purpose "add_agent_openagents"
  $json = Get-Content -Raw -LiteralPath $malformedResult | ConvertFrom-Json
  Assert-PdoProof ($json.outcome -eq "failed" -and $json.primary_failure.stage -eq "validate") "malformed validation not failed closed"
  Assert-PdoProof ($script:SyntheticCalls.Count -eq 0 -and $script:SyntheticBodyRuns -eq 0) "malformed validation reached manager/body"

  # 8. Missing ResultPath fails closed before manager/body.
  $script:SyntheticCalls.Clear()
  $script:SyntheticBodyRuns = 0
  $missingResultPathMessage = $null
  try {
    Invoke-WithPdoSupabaseTestDatabase -Purpose "add_agent_openagents" -TestDatabaseLane "windows-dev-pooler" -Body $successBody
  } catch {
    $missingResultPathMessage = $_.Exception.Message
  }
  Assert-PdoProof ($missingResultPathMessage -match "ResultPath is required") "missing ResultPath was not refused"
  Assert-PdoProof ($script:SyntheticCalls.Count -eq 0 -and $script:SyntheticBodyRuns -eq 0) "missing ResultPath reached manager/body"

  # 9. Invalid lane fails parameter binding before manager/body.
  $script:SyntheticCalls.Clear()
  $script:SyntheticBodyRuns = 0
  $invalidLaneFailed = $false
  try {
    Invoke-WithPdoSupabaseTestDatabase -Purpose "add_agent_openagents" -TestDatabaseLane "not-a-lane" -ResultPath (Join-Path $proofTemp "invalid-lane.json") -Body $successBody
  } catch {
    $invalidLaneFailed = $true
  }
  Assert-PdoProof ($invalidLaneFailed) "invalid lane was not refused"
  Assert-PdoProof ($script:SyntheticCalls.Count -eq 0 -and $script:SyntheticBodyRuns -eq 0) "invalid lane reached manager/body"

  # 10. Failing mocked child actually writes sentinel to stdout/stderr and returns nonzero.
  $childFailResult = Join-Path $proofTemp "sentinel-child-result.json"
  $run = Invoke-PoolerHarnessScenario -Scenario "sentinel_child_fail" -ResultPath $childFailResult -Body $successBody -Purpose "add_agent_openagents"
  $json = Get-Content -Raw -LiteralPath $childFailResult | ConvertFrom-Json
  Assert-PdoProof ($json.outcome -eq "failed") "sentinel child failure outcome not failed"
  Assert-PdoProof ($json.primary_failure.stage -eq "create") "sentinel child failure stage wrong"
  Assert-PdoProof ($json.primary_failure.return_code -eq 42) "sentinel child failure return code lost"
  Assert-PdoProof ($json.cleanup.attempted -eq $false) "sentinel child create failure should not drop"
  Assert-PdoProof ($script:SyntheticChildCapture.StdOut -match "child-output-marker") "child stdout marker missing"
  Assert-PdoProof ($script:SyntheticChildCapture.ExitCode -eq 42) "child captured return code wrong"
  Assert-NoRawSentinel -Text $script:SyntheticChildCapture.StdOut -Label "child captured stdout" -Sentinel $sentinel
  Assert-NoRawSentinel -Text $script:SyntheticChildCapture.StdErr -Label "child captured stderr" -Sentinel $sentinel
  Assert-PdoProof ($script:SyntheticChildCapture.StdOut -match "\[REDACTED\]") "child stdout redaction marker missing"
  Assert-PdoProof ($run.ThrownText -ne $null -and $run.ThrownText -ne "") "child failure caught thrown text missing"
  Assert-PdoProof ($run.ThrownText -match "create") "child failure caught thrown text lost failing stage"
  Assert-PdoProof ($run.ThrownText -match "\[REDACTED\]") "child failure caught thrown text not redacted"
  Assert-NoRawSentinel -Text $run.ThrownText -Label "child failure caught thrown text" -Sentinel $sentinel
  Assert-NoRawSentinel -Text $run.Output -Label "child failure ordinary output" -Sentinel $sentinel
  Assert-NoRawSentinel -Text (Get-Content -Raw -LiteralPath $childFailResult) -Label "child failure result" -Sentinel $sentinel

  # 11. PowerShell throw whose message contains the sentinel is redacted in output and evidence.
  $throwFailResult = Join-Path $proofTemp "sentinel-throw-result.json"
  $run = Invoke-PoolerHarnessScenario -Scenario "sentinel_throw" -ResultPath $throwFailResult -Body $successBody -Purpose "add_agent_openagents"
  $json = Get-Content -Raw -LiteralPath $throwFailResult | ConvertFrom-Json
  Assert-PdoProof ($json.outcome -eq "failed" -and $json.primary_failure.stage -eq "body") "sentinel throw stage wrong"
  Assert-PdoProof ($json.primary_failure.reason -match "\[REDACTED\]") "sentinel throw reason not redacted"
  Assert-PdoProof ($json.database_outcome.state -eq "dropped_verified_absent") "sentinel throw did not clean database"
  Assert-NoRawSentinel -Text $run.Output -Label "sentinel throw ordinary output" -Sentinel $sentinel
  Assert-NoRawSentinel -Text (Get-Content -Raw -LiteralPath $throwFailResult) -Label "sentinel throw result" -Sentinel $sentinel

  # 12. Legacy shadow-manager compatibility: omitted/legacy wrapper branch must call
  # only the actual Action/DatabaseName advanced manager signature, with no -Purpose.
  $proofOriginalMockManager = ${function:Invoke-PdoSupabaseTestDatabaseManager}
  function Invoke-PdoSupabaseTestDatabaseManager {
    [CmdletBinding()]
    param(
      [Parameter(Mandatory = $true)]
      [ValidateSet("create", "drop")]
      [string] $Action,

      [Parameter(Mandatory = $true)]
      [string] $DatabaseName
    )
    $lane = [Environment]::GetEnvironmentVariable("PDO_TEST_DATABASE_LANE", "Process")
    $script:ShadowCalls.Add([ordered]@{
      action = $Action
      database = $DatabaseName
      lane = $lane
      run_dir = [Environment]::GetEnvironmentVariable("PDO_TEST_RUN_DIR", "Process")
    })
    if ($lane -eq "windows-dev-pooler" -and [Environment]::GetEnvironmentVariable("PDO_TEST_RUN_DIR", "Process")) {
      Invoke-SyntheticReceiptMutation -Action $Action -DatabaseName $DatabaseName -Purpose "legacy"
    }
  }

  # 12a. local-runtime-system direct omitted/legacy route.
  [Environment]::SetEnvironmentVariable("PDO_TEST_DATABASE_LANE", "direct", "Process")
  [Environment]::SetEnvironmentVariable("PDO_TEST_RUN_DIR", $null, "Process")
  [Environment]::SetEnvironmentVariable("PDO_TEST_RUN_ID", $null, "Process")
  [Environment]::SetEnvironmentVariable("PDO_TEST_DATABASE_URL", $null, "Process")
  $script:ShadowCalls.Clear()
  $script:SyntheticMigrateCalls = 0
  $shadowDirectBodyRuns = 0
  $shadowDirectBody = {
    param($DatabaseName)
    $script:ShadowDirectBodyDatabase = $DatabaseName
    $script:ShadowDirectBodyLane = [Environment]::GetEnvironmentVariable("PDO_TEST_DATABASE_LANE", "Process")
    $script:ShadowDirectBodyRunDir = [Environment]::GetEnvironmentVariable("PDO_TEST_RUN_DIR", "Process")
    $script:ShadowDirectBodyUrl = [Environment]::GetEnvironmentVariable("PDO_TEST_DATABASE_URL", "Process")
    $script:ShadowDirectBodyRuns++
  }
  $script:ShadowDirectBodyRuns = 0
  $shadowDirectOutput = & { Invoke-WithPdoSupabaseTestDatabase -Purpose "api_local-runtime-system" -Body $shadowDirectBody } *>&1 | Out-String
  Assert-PdoProof ($script:ShadowDirectBodyRuns -eq 1) "legacy direct body did not run"
  Assert-PdoProof ($script:SyntheticMigrateCalls -eq 1) "legacy direct migrate did not run"
  Assert-PdoProof ($script:ShadowCalls.Count -eq 2) "legacy direct create/drop calls wrong"
  Assert-PdoProof ($script:ShadowCalls[0].action -eq "create" -and $script:ShadowCalls[1].action -eq "drop") "legacy direct call order wrong"
  Assert-PdoProof ($script:ShadowDirectBodyLane -eq "direct") "legacy direct body lane changed"
  Assert-PdoProof ([string]::IsNullOrEmpty($script:ShadowDirectBodyRunDir)) "legacy direct body saw receipt context"
  Assert-PdoProof ($script:ShadowDirectBodyUrl -eq $syntheticUrl) "legacy direct body URL missing"

  # 12b. existing Windows full route with prepared runner receipt/live.lock.
  [Environment]::SetEnvironmentVariable("PDO_TEST_DATABASE_LANE", "windows-dev-pooler", "Process")
  $legacyRunDir = Join-Path $proofTemp ("legacy-run-" + [Guid]::NewGuid().ToString("N").Substring(0, 10))
  $legacyRunId = "legacy-run-id"
  [Environment]::SetEnvironmentVariable("PDO_TEST_RUN_DIR", $legacyRunDir, "Process")
  [Environment]::SetEnvironmentVariable("PDO_TEST_RUN_ID", $legacyRunId, "Process")
  Push-Location (Join-Path $repoRoot "services\api")
  try {
    & $script:SyntheticPython -B scripts/pdo_test_run_receipt.py init --run-dir $legacyRunDir --run-id $legacyRunId --lane windows-dev-pooler --selection "profile:windows-dev-db-gate" | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "legacy proof receipt init failed" }
  } finally {
    Pop-Location
  }
  $legacyStream = [IO.File]::Open((Join-Path $legacyRunDir "live.lock"), [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
  $legacyStream.SetLength(1)
  $legacyStream.WriteByte(0)
  $legacyStream.Flush()
  $script:SyntheticScenario = "success"
  $script:SyntheticMigrateCalls = 0
  $script:ShadowCalls.Clear()
  $script:SyntheticBodyRuns = 0
  $legacyBody = {
    param($DatabaseName)
    $script:SyntheticBodyRuns++
    $script:SyntheticBodyDatabase = $DatabaseName
    $script:SyntheticBodyRunDir = [Environment]::GetEnvironmentVariable("PDO_TEST_RUN_DIR", "Process")
    $script:SyntheticBodyRunId = [Environment]::GetEnvironmentVariable("PDO_TEST_RUN_ID", "Process")
    $script:SyntheticBodyUrl = [Environment]::GetEnvironmentVariable("PDO_TEST_DATABASE_URL", "Process")
  }
  $legacyOutput = & { Invoke-WithPdoSupabaseTestDatabase -Purpose "api_full" -Body $legacyBody } *>&1 | Out-String
  Assert-PdoProof ($script:SyntheticBodyRuns -eq 1) "legacy body did not run"
  Assert-PdoProof ($script:SyntheticMigrateCalls -eq 1) "legacy migrate did not run"
  Assert-PdoProof ($script:SyntheticBodyRunDir -eq $legacyRunDir) "legacy body run dir changed"
  Assert-PdoProof ($script:SyntheticBodyRunId -eq $legacyRunId) "legacy body run id changed"
  Assert-PdoProof ($script:ShadowCalls.Count -eq 2) "legacy manager calls wrong"
  Assert-PdoProof ($script:ShadowCalls[0].run_dir -eq $legacyRunDir) "legacy manager run dir changed"
  $legacyStream.Dispose()
  foreach ($pair in @(
    @("PDO_TEST_DATABASE_LANE", $previousLaneEnv),
    @("PDO_TEST_RUN_DIR", $previousRunDirEnv),
    @("PDO_TEST_RUN_ID", $previousRunIdEnv),
    @("PDO_TEST_DATABASE_URL", $previousTestUrlEnv)
  )) {
    [Environment]::SetEnvironmentVariable($pair[0], $pair[1], "Process")
  }
  function Invoke-PdoSupabaseTestDatabaseManager {
    param(
      [Parameter(Mandatory = $true)][ValidateSet("create", "drop")][string] $Action,
      [Parameter(Mandatory = $true)][string] $DatabaseName,
      [string] $Purpose = ""
    )
    & $proofOriginalMockManager -Action $Action -DatabaseName $DatabaseName -Purpose $Purpose
  }

  # 12c. Nested API profile caller sees the runner lane through omitted wrapper parameter.
  function Invoke-NestedCallerLaneProof {
    param([string] $CallerProfile)
    $TestDatabaseLane = "windows-dev-pooler"
    $Profile = $CallerProfile
    $script:NestedCallerLaneSeen = $null
    $script:NestedCallerPluginSeen = $false
    $script:NestedCallerSelectionSeen = $null
    $script:NestedCallerBodyRuns = 0
    function Invoke-NestedApiTestProfileStub {
      param([string] $DatabaseName)
      $script:NestedCallerLaneSeen = $TestDatabaseLane
      $script:NestedCallerPluginSeen = ($TestDatabaseLane -eq "windows-dev-pooler")
      $script:NestedCallerSelectionSeen = if ($Profile -eq "full") { "full" } else { "profile:$Profile" }
      $script:NestedCallerBodyRuns++
    }
    Invoke-WithPdoSupabaseTestDatabase -Purpose ("api_" + $Profile) -Body {
      param($DatabaseName)
      Invoke-NestedApiTestProfileStub -DatabaseName $DatabaseName
    }
  }
  foreach ($nestedProfile in @("windows-dev-db-gate", "full")) {
    [Environment]::SetEnvironmentVariable("PDO_TEST_DATABASE_LANE", $null, "Process")
    [Environment]::SetEnvironmentVariable("PDO_TEST_RUN_DIR", $null, "Process")
    [Environment]::SetEnvironmentVariable("PDO_TEST_RUN_ID", $null, "Process")
    [Environment]::SetEnvironmentVariable("PDO_TEST_DATABASE_URL", $null, "Process")
    $script:SyntheticCalls.Clear()
    $script:SyntheticMigrateCalls = 0
    Invoke-NestedCallerLaneProof -CallerProfile $nestedProfile
    $nestedExpectedSelection = if ($nestedProfile -eq "full") { "full" } else { "profile:windows-dev-db-gate" }
    Assert-PdoProof ($script:NestedCallerBodyRuns -eq 1) "nested API profile body did not run for $nestedProfile"
    Assert-PdoProof ($script:NestedCallerLaneSeen -eq "windows-dev-pooler") "nested API profile lost caller lane for $nestedProfile"
    Assert-PdoProof ($script:NestedCallerPluginSeen -eq $true) "nested API profile did not select Windows plugin/JUnit path for $nestedProfile"
    Assert-PdoProof ($script:NestedCallerSelectionSeen -eq $nestedExpectedSelection) "nested API profile selection wrong for $nestedProfile"
    Assert-PdoProof ($script:SyntheticMigrateCalls -eq 1) "nested API profile migrate count wrong for $nestedProfile"
    Assert-PdoProof ($script:SyntheticCalls.Count -eq 2) "nested API profile create/drop count wrong for $nestedProfile"
  }
  foreach ($pair in @(
    @("PDO_TEST_DATABASE_LANE", $previousLaneEnv),
    @("PDO_TEST_RUN_DIR", $previousRunDirEnv),
    @("PDO_TEST_RUN_ID", $previousRunIdEnv),
    @("PDO_TEST_DATABASE_URL", $previousTestUrlEnv)
  )) {
    [Environment]::SetEnvironmentVariable($pair[0], $pair[1], "Process")
  }

  # 13. Cleanup-only failure is primary with no duplicate self-secondary, env/lock restored.
  $cleanupOnlyResult = Join-Path $proofTemp "cleanup-only-fail-result.json"
  $run = Invoke-PoolerHarnessScenario -Scenario "cleanup_only_fail" -ResultPath $cleanupOnlyResult -Body $successBody -Purpose "add_agent_openagents"
  $json = Get-Content -Raw -LiteralPath $cleanupOnlyResult | ConvertFrom-Json
  Assert-PdoProof ($json.outcome -eq "failed") "cleanup-only failure outcome not failed"
  Assert-PdoProof ($json.primary_failure.stage -eq "drop") "cleanup-only primary stage not drop"
  Assert-PdoProof ($json.cleanup.secondary_failure -eq $null) "cleanup-only failure appeared as its own secondary"
  Assert-PdoProof ($json.primary_failure.reason -match "synthetic drop failure") "cleanup-only primary reason lost"
  $cleanupOnlyRunDir = $script:SyntheticBodyRunDir
  $lockProbe = [IO.File]::Open((Join-Path $cleanupOnlyRunDir "live.lock"), [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
  $lockProbe.Dispose()

  # 14. Forced result-write failure under Windows PowerShell releases lock/env unconditionally.
  $resultWriteFailPath = Join-Path $proofTemp "forced-result-write-failure.json"
  if (Test-Path -LiteralPath $resultWriteFailPath) { Remove-Item -LiteralPath $resultWriteFailPath -Force }
  $script:SyntheticFailResultWrite = $true
  $script:SyntheticScenario = "success"
  $script:SyntheticBodyRuns = 0
  $script:SyntheticBodyRunDir = $null
  $script:SyntheticCalls.Clear()
  $writeFailPriorLane = "direct"
  $writeFailPriorUrl = "prior-url-result-write-123456"
  [Environment]::SetEnvironmentVariable("PDO_TEST_DATABASE_LANE", $writeFailPriorLane, "Process")
  [Environment]::SetEnvironmentVariable("PDO_TEST_RUN_DIR", $null, "Process")
  [Environment]::SetEnvironmentVariable("PDO_TEST_RUN_ID", $null, "Process")
  [Environment]::SetEnvironmentVariable("PDO_TEST_DATABASE_URL", $writeFailPriorUrl, "Process")
  $writeFailOrdinary = $null
  try {
    $writeFailOrdinary = (& {
      try {
        Invoke-WithPdoSupabaseTestDatabase -Purpose "add_agent_openagents" -TestDatabaseLane "windows-dev-pooler" -ResultPath $resultWriteFailPath -Body $successBody
      } catch {
        Write-Output ("PDO-SYNTHETIC-THROWN:" + $_.Exception.Message)
      }
    } *>&1 | Out-String)
  } finally {
    $script:SyntheticFailResultWrite = $false
  }
  Assert-PdoProof ($script:SyntheticBodyRuns -eq 1) "result-write failure body did not run"
  Assert-PdoProof (-not (Test-Path -LiteralPath $resultWriteFailPath)) "result-write failure unexpectedly wrote result"
  Assert-PdoProof ($writeFailOrdinary -match "PDO-SYNTHETIC-THROWN:PDO harness database phase failed at result") "result-write failure did not surface sanitized result failure"
  Assert-PdoProof ([Environment]::GetEnvironmentVariable("PDO_TEST_DATABASE_LANE", "Process") -eq $writeFailPriorLane) "result-write failure did not restore lane env"
  Assert-PdoProof ([string]::IsNullOrEmpty([Environment]::GetEnvironmentVariable("PDO_TEST_RUN_DIR", "Process"))) "result-write failure did not restore run dir env"
  Assert-PdoProof ([string]::IsNullOrEmpty([Environment]::GetEnvironmentVariable("PDO_TEST_RUN_ID", "Process"))) "result-write failure did not restore run id env"
  Assert-PdoProof ([Environment]::GetEnvironmentVariable("PDO_TEST_DATABASE_URL", "Process") -eq $writeFailPriorUrl) "result-write failure did not restore test url env"
  [Environment]::SetEnvironmentVariable("PDO_TEST_DATABASE_LANE", $previousLaneEnv, "Process")
  [Environment]::SetEnvironmentVariable("PDO_TEST_DATABASE_URL", $previousTestUrlEnv, "Process")
  $writeFailRunDir = $script:SyntheticBodyRunDir
  if ($writeFailRunDir -and (Test-Path -LiteralPath $writeFailRunDir)) {
    if (-not $createdRunDirs.Contains($writeFailRunDir)) { $createdRunDirs.Add($writeFailRunDir) }
  }
  $lockProbeScript = Join-Path $proofTemp "lock-probe.py"
  $lockProbeText = @(
    "import pathlib, sys",
    "sys.path.insert(0, $pythonApiPath)",
    "from scripts import pdo_test_run_receipt as r",
    "lock = r.LiveRunLock(pathlib.Path(sys.argv[1]))",
    "lock.acquire(blocking=False)",
    "lock.release()",
    "print('LOCK_ACQUIRABLE')"
  ) -join "`n"
  [IO.File]::WriteAllText($lockProbeScript, $lockProbeText + "`n", [Text.UTF8Encoding]::new($false))
  $probeOutput = & $script:SyntheticPython -B $lockProbeScript $writeFailRunDir 2>&1
  $probeExit = $LASTEXITCODE
  Assert-PdoProof ($probeExit -eq 0 -and (($probeOutput -join "`n") -match "LOCK_ACQUIRABLE")) "result-write failure left live.lock held across processes"

  # 15. In-memory capture/redaction and derive-url-style DSN memory retention write no temp files.
  $script:SyntheticManagerFail = $false
  $deriveCapture = Invoke-PdoCapturedProcess -FilePath $script:SyntheticPython -Arguments @("-B", "-c", "import sys; sys.stdout.write(sys.argv[1] + '\n'); sys.stderr.write('derive-stderr-marker ' + sys.argv[1] + '\n')", $syntheticUrl) -WorkingDirectory $proofTemp -Stage "derive-proof" -RetainRawStdout
  Assert-PdoProof ($deriveCapture.StdOut.Trim() -eq $syntheticUrl) "derive-url raw stdout not retained in memory"
  Assert-NoRawSentinel -Text $deriveCapture.StdErr -Label "derive-url stderr" -Sentinel $sentinel
  $redactedEcho = Invoke-PdoRedactText -Text ("caught throw " + $sentinel)
  Assert-NoRawSentinel -Text $redactedEcho -Label "in-memory redactor output" -Sentinel $sentinel
  Assert-PdoProof ($redactedEcho -match "\[REDACTED\]") "in-memory redactor marker missing"
  $watchedFiles = @(Get-ChildItem -LiteralPath $seamTempWatch -Recurse -Force -ErrorAction SilentlyContinue)
  Assert-PdoProof ($watchedFiles.Count -eq 0) "capture/redaction seams wrote raw temporary files"

  # 15b. Actual post-body Tasker runner path with forced wrapper result IO failure:
  # body-captured run_dir/database must still invoke cleanup-run via Phase B fallback.
  $fakeTaskerScript = Join-Path $proofTemp "fake-tasker-dispatch.py"
  $fakeTaskerText = @(
    "import json, os, pathlib, sys",
    "argv = sys.argv[1:]",
    "log_path = pathlib.Path(os.environ['PDO_TASKER_PHASE_B_LOG'])",
    "action = ''",
    "for i, token in enumerate(argv):",
    "    if token.endswith('pdo_tasker_verification.py') and i + 1 < len(argv):",
    "        action = argv[i + 1]",
    "        break",
    "entry = {'action': action, 'argv': argv}",
    "with log_path.open('a', encoding='utf-8') as handle:",
    "    handle.write(json.dumps(entry, sort_keys=True) + '\n')",
    "def arg_value(flag):",
    "    return argv[argv.index(flag) + 1] if flag in argv else None",
    "if action == 'verify':",
    "    if os.environ.get('PDO_TASKER_FAKE_ACTIVE_LOCK') == '1':",
    "        run_dir = pathlib.Path(os.environ['PDO_TEST_RUN_DIR'])",
    "        stale = {",
    "            'schema_version': 'pdo.harness-result.v1', 'phase': 'role_cleanup',",
    "            'run_id': 'stale-run-id', 'lane': 'windows-dev-pooler', 'selection': 'harness:tasker',",
    "            'database_name': 'pdo_test_stale_20261215110000_aaaaaaaaaaaa',",
    "            'outcome': 'complete', 'status': 'terminal', 'stale': True,",
    "            'run_dir': str(run_dir), 'terminal_digest': '9' * 64,",
    "            'role_outcome': {'terminal': True, 'status': 'terminal'},",
    "            'database_receipt_sha256_final': '8' * 64, 'role_state_sha256': '7' * 64,",
    "        }",
    "        (run_dir / 'tasker-role-cleanup-result.json').write_text(json.dumps(stale, sort_keys=True) + chr(10), encoding='utf-8')",
    "    raise SystemExit(0)",
    "if action == 'cleanup-run':",
    "    if os.environ.get('PDO_TASKER_FAKE_ACTIVE_LOCK') == '1':",
    "        sentinel = os.environ.get('PDO_TASKER_FAKE_SENTINEL', '')",
    "        sys.stderr.write('tasker cleanup stderr ' + sentinel + chr(10))",
    "        sys.stderr.flush()",
    "        print(json.dumps({'status': 'blocked_handoff', 'reason': 'active_run_lock_held', 'detail': sentinel}, sort_keys=True))",
    "        sys.stdout.flush()",
    "        raise SystemExit(1)",
    "    run_dir = pathlib.Path(arg_value('--run-dir'))",
    "    database = arg_value('--database')",
    "    result = {",
    "        'schema_version': 'pdo.harness-result.v1',",
    "        'phase': 'role_cleanup',",
    "        'outcome': 'complete',",
    "        'status': 'terminal',",
    "        'database_name': database,",
    "        'role_outcome': {'terminal': True, 'status': 'terminal', 'roles': {}, 'pending': {}},",
    "        'cleanup': {'attempted': True, 'database_state': 'dropped_verified_absent', 'role_state': 'terminal', 'secondary_failure': None},",
    "        'terminal_digest': 'e' * 64,",
    "        'database_receipt_sha256_final': 'r' * 64,",
    "        'role_state_sha256': 's' * 64,",
    "    }",
    "    (run_dir / 'tasker-role-cleanup-result.json').write_text(json.dumps(result, sort_keys=True) + '\n', encoding='utf-8')",
    "    print(json.dumps(result, sort_keys=True))",
    "    sys.stdout.flush()",
    "    raise SystemExit(0)",
    "if action == 'combine-result':",
    "    import importlib.util",
    "    spec_path = next(token for token in argv if token.endswith('pdo_tasker_verification.py'))",
    "    module_path = pathlib.Path(spec_path)",
    "    if not module_path.is_absolute():",
    "        module_path = pathlib.Path.cwd() / module_path",
    "    spec = importlib.util.spec_from_file_location('pdo_tasker_verification_actual', module_path)",
    "    module = importlib.util.module_from_spec(spec)",
    "    spec.loader.exec_module(module)",
    "    cleanup_path = pathlib.Path(arg_value('--cleanup-result')) if arg_value('--cleanup-result') else None",
    "    attempt_path = pathlib.Path(arg_value('--cleanup-attempt-json')) if arg_value('--cleanup-attempt-json') else None",
    "    code, _ = module.combine_harness_result(pathlib.Path(arg_value('--wrapper-result')), cleanup_path, pathlib.Path(arg_value('--output')), attempt_path)",
    "    raise SystemExit(code)",
    "raise SystemExit(0)"
  ) -join "`n"
  [IO.File]::WriteAllText($fakeTaskerScript, $fakeTaskerText + "`n", [Text.UTF8Encoding]::new($false))
  $phaseBLog = Join-Path $proofTemp "tasker-phase-b-log.jsonl"
  $taskerRunnerShim = Join-Path $proofTemp "api-python-tasker-shim.cmd"
  $shimText = @(
    "@echo off",
    "setlocal",
    "set `"REALPY=$($script:SyntheticPython)`"",
    "set `"FAKE=$fakeTaskerScript`"",
    "echo %* | findstr /C:`"scripts/dev/pdo_tasker_verification.py`" >nul",
    "if %ERRORLEVEL% NEQ 0 goto realpython",
    "`"%REALPY%`" -B `"%FAKE%`" %*",
    "exit /b %ERRORLEVEL%",
    ":realpython",
    "`"%REALPY%`" %*",
    "exit /b %ERRORLEVEL%"
  ) -join "`r`n"
  [IO.File]::WriteAllText($taskerRunnerShim, $shimText + "`r`n", [Text.UTF8Encoding]::new($false))
  $proofOriginalGetPython = ${function:Get-PdoLaneApiPython}
  function Get-PdoLaneApiPython { return $taskerRunnerShim }
  [Environment]::SetEnvironmentVariable("PDO_TEST_DATABASE_LANE", "direct", "Process")
  [Environment]::SetEnvironmentVariable("PDO_TEST_RUN_DIR", $null, "Process")
  [Environment]::SetEnvironmentVariable("PDO_TEST_RUN_ID", $null, "Process")
  [Environment]::SetEnvironmentVariable("PDO_TEST_DATABASE_URL", $null, "Process")
  [Environment]::SetEnvironmentVariable("PDO_TASKER_PHASE_B_LOG", $phaseBLog, "Process")
  $script:SyntheticScenario = "success"
  $script:SyntheticFailResultWrite = $true
  $script:SyntheticCalls.Clear()
  $runnerThrown = $null
  try {
    try {
      . $taskerRunnerPath -TestDatabaseLane "windows-dev-pooler"
    } catch {
      $runnerThrown = $_.Exception.Message
    }
  } finally {
    $script:SyntheticFailResultWrite = $false
    function Get-PdoLaneApiPython { & $proofOriginalGetPython }
  }
  $runnerRunDir = $script:TaskerRunDir
  $runnerDatabase = $script:TaskerFixtureName
  Assert-PdoProof ($runnerRunDir -and $runnerDatabase) "Tasker runner post-body captured identity missing"
  if ($runnerRunDir -and (Test-Path -LiteralPath $runnerRunDir)) {
    if (-not $createdRunDirs.Contains($runnerRunDir)) { $createdRunDirs.Add($runnerRunDir) }
  }
  Assert-PdoProof ($null -ne $runnerThrown -and $runnerThrown -ne "") "Tasker runner did not fail after wrapper result IO failure"
  Assert-NoRawSentinel -Text $runnerThrown -Label "Tasker runner caught failure" -Sentinel $sentinel
  Assert-PdoProof (Test-Path -LiteralPath $phaseBLog -PathType Leaf) "Tasker runner Phase B log missing"
  $phaseEntries = @(Get-Content -LiteralPath $phaseBLog | Where-Object { $_.Trim() } | ForEach-Object { $_ | ConvertFrom-Json })
  $cleanupEntry = $phaseEntries | Where-Object { $_.action -eq "cleanup-run" } | Select-Object -Last 1
  $combineEntry = $phaseEntries | Where-Object { $_.action -eq "combine-result" } | Select-Object -Last 1
  Assert-PdoProof ($null -ne $cleanupEntry) "Tasker runner skipped cleanup-run after wrapper result IO failure"
  $cleanupArgv = @($cleanupEntry.argv)
  $cleanupRunDirIndex = [Array]::IndexOf($cleanupArgv, "--run-dir")
  $cleanupDatabaseIndex = [Array]::IndexOf($cleanupArgv, "--database")
  Assert-PdoProof ($cleanupRunDirIndex -ge 0 -and $cleanupArgv[$cleanupRunDirIndex + 1] -eq $runnerRunDir) "Tasker runner cleanup-run run-dir mismatch"
  Assert-PdoProof ($cleanupDatabaseIndex -ge 0 -and $cleanupArgv[$cleanupDatabaseIndex + 1] -eq $runnerDatabase) "Tasker runner cleanup-run database mismatch"
  Assert-PdoProof ($null -ne $combineEntry) "Tasker runner skipped combine-result after wrapper result IO failure"
  $combineArgv = @($combineEntry.argv)
  $wrapperResultIndex = [Array]::IndexOf($combineArgv, "--wrapper-result")
  $outputIndex = [Array]::IndexOf($combineArgv, "--output")
  Assert-PdoProof ($wrapperResultIndex -ge 0 -and $outputIndex -ge 0) "Tasker runner combine-result arguments missing"
  $fallbackWrapperSeen = [string]$combineArgv[$wrapperResultIndex + 1]
  $combinedResultPath = [string]$combineArgv[$outputIndex + 1]
  $cleanupAttemptIndex = [Array]::IndexOf($combineArgv, "--cleanup-attempt-json")
  $cleanupAttemptSeen = if ($cleanupAttemptIndex -ge 0) { [string]$combineArgv[$cleanupAttemptIndex + 1] } else { $null }
  foreach ($resultFile in @($fallbackWrapperSeen, $combinedResultPath, $cleanupAttemptSeen)) {
    if ($resultFile -and -not $createdHarnessResultFiles.Contains($resultFile)) {
      $createdHarnessResultFiles.Add($resultFile)
    }
  }
  Assert-PdoProof ($cleanupAttemptSeen -and (Test-Path -LiteralPath $cleanupAttemptSeen -PathType Leaf)) "Tasker runner cleanup attempt evidence missing"
  $cleanupAttemptBytes = [IO.File]::ReadAllBytes($cleanupAttemptSeen)
  Assert-PdoProof (-not ($cleanupAttemptBytes.Length -ge 3 -and $cleanupAttemptBytes[0] -eq 0xEF -and $cleanupAttemptBytes[1] -eq 0xBB -and $cleanupAttemptBytes[2] -eq 0xBF)) "Tasker runner cleanup attempt evidence has UTF-8 BOM"
  $cleanupAttemptJson = Get-Content -Raw -LiteralPath $cleanupAttemptSeen | ConvertFrom-Json
  Assert-PdoProof ($cleanupAttemptJson.exit_code -eq 0) "Tasker runner cleanup attempt exit code wrong"
  Assert-PdoProof ($cleanupAttemptJson.reason -eq "role_cleanup_attempt_completed") "Tasker runner cleanup attempt reason wrong"
  Assert-PdoProof ($fallbackWrapperSeen -match "tasker-wrapper-fallback-") "Tasker runner did not synthesize fallback wrapper identity"
  $fallbackWrapperBytes = [IO.File]::ReadAllBytes($fallbackWrapperSeen)
  Assert-PdoProof (-not ($fallbackWrapperBytes.Length -ge 3 -and $fallbackWrapperBytes[0] -eq 0xEF -and $fallbackWrapperBytes[1] -eq 0xBB -and $fallbackWrapperBytes[2] -eq 0xBF)) "Tasker runner fallback wrapper JSON has UTF-8 BOM"
  $fallbackWrapperJson = Get-Content -Raw -LiteralPath $fallbackWrapperSeen | ConvertFrom-Json
  Assert-PdoProof ($fallbackWrapperJson.body_completed -eq $true) "Tasker runner fallback body_completed not true after verified subprocess success"
  Assert-PdoProof ([string]$fallbackWrapperJson.primary_failure.stage -eq "result") "Tasker runner fallback did not retain original safe failure stage"
  Assert-PdoProof (Test-Path -LiteralPath (Join-Path $runnerRunDir "tasker-role-cleanup-result.json") -PathType Leaf) "Tasker runner cleanup-run result not produced"
  Assert-PdoProof (Test-Path -LiteralPath $combinedResultPath -PathType Leaf) "Tasker runner combined result not produced"
  $combinedRunnerJson = Get-Content -Raw -LiteralPath $combinedResultPath | ConvertFrom-Json
  Assert-PdoProof ($combinedRunnerJson.outcome -eq "failed") "Tasker runner combined result did not preserve failure"
  Assert-PdoProof ([string]$combinedRunnerJson.run_id -eq [string]$fallbackWrapperJson.run_id -and $combinedRunnerJson.run_id) "Tasker runner actual combine-result lost run_id"
  Assert-PdoProof ([string]$combinedRunnerJson.database_name -eq $runnerDatabase) "Tasker runner actual combine-result lost database_name"
  Assert-PdoProof ([string]$combinedRunnerJson.primary_failure.stage -eq "result") "Tasker runner actual combine-result lost primary_failure"
  Assert-NoRawSentinel -Text (Get-Content -Raw -LiteralPath $combinedResultPath) -Label "Tasker runner combined result" -Sentinel $sentinel
  Assert-PdoProof ([Environment]::GetEnvironmentVariable("PDO_TEST_DATABASE_LANE", "Process") -eq "direct") "Tasker runner failure did not restore lane env"
  Assert-PdoProof ([string]::IsNullOrEmpty([Environment]::GetEnvironmentVariable("PDO_TEST_RUN_DIR", "Process"))) "Tasker runner failure did not restore run dir env"
  Assert-PdoProof ([string]::IsNullOrEmpty([Environment]::GetEnvironmentVariable("PDO_TEST_RUN_ID", "Process"))) "Tasker runner failure did not restore run id env"
  [Environment]::SetEnvironmentVariable("PDO_TEST_DATABASE_LANE", $previousLaneEnv, "Process")
  [Environment]::SetEnvironmentVariable("PDO_TEST_RUN_DIR", $previousRunDirEnv, "Process")
  [Environment]::SetEnvironmentVariable("PDO_TEST_RUN_ID", $previousRunIdEnv, "Process")
  [Environment]::SetEnvironmentVariable("PDO_TEST_DATABASE_URL", $previousTestUrlEnv, "Process")
  [Environment]::SetEnvironmentVariable("PDO_TASKER_PHASE_B_LOG", $null, "Process")

  # 15d. Phase B nonzero/refused reason is preserved in combined evidence; a stale
  # canonical cleanup result is not used; cleanup stdout/stderr sentinel is redacted.
  $phaseBLogActiveLock = Join-Path $proofTemp "tasker-phase-b-active-lock-log.jsonl"
  [Environment]::SetEnvironmentVariable("PDO_TEST_DATABASE_LANE", "direct", "Process")
  [Environment]::SetEnvironmentVariable("PDO_TEST_RUN_DIR", $null, "Process")
  [Environment]::SetEnvironmentVariable("PDO_TEST_RUN_ID", $null, "Process")
  [Environment]::SetEnvironmentVariable("PDO_TEST_DATABASE_URL", $null, "Process")
  [Environment]::SetEnvironmentVariable("PDO_TASKER_PHASE_B_LOG", $phaseBLogActiveLock, "Process")
  [Environment]::SetEnvironmentVariable("PDO_TASKER_FAKE_ACTIVE_LOCK", "1", "Process")
  [Environment]::SetEnvironmentVariable("PDO_TASKER_FAKE_SENTINEL", $sentinel, "Process")
  $script:SyntheticScenario = "success"
  $script:SyntheticFailResultWrite = $true
  $script:SyntheticCalls.Clear()
  function Get-PdoLaneApiPython { return $taskerRunnerShim }
  $activeLockThrown = $null
  try {
    try {
      . $taskerRunnerPath -TestDatabaseLane "windows-dev-pooler"
    } catch {
      $activeLockThrown = $_.Exception.Message
    }
  } finally {
    $script:SyntheticFailResultWrite = $false
    function Get-PdoLaneApiPython { & $proofOriginalGetPython }
  }
  $activeRunDir = $script:TaskerRunDir
  $activeDatabase = $script:TaskerFixtureName
  Assert-PdoProof ($activeRunDir -and $activeDatabase) "Active-lock Tasker runner captured identity missing"
  if ($activeRunDir -and (Test-Path -LiteralPath $activeRunDir)) {
    if (-not $createdRunDirs.Contains($activeRunDir)) { $createdRunDirs.Add($activeRunDir) }
  }
  Assert-PdoProof ($null -ne $activeLockThrown -and $activeLockThrown -ne "") "Active-lock Tasker runner did not fail"
  Assert-NoRawSentinel -Text $activeLockThrown -Label "Active-lock Tasker runner thrown text" -Sentinel $sentinel
  $activeEntries = @(Get-Content -LiteralPath $phaseBLogActiveLock | Where-Object { $_.Trim() } | ForEach-Object { $_ | ConvertFrom-Json })
  $activeCleanupEntry = $activeEntries | Where-Object { $_.action -eq "cleanup-run" } | Select-Object -Last 1
  $activeCombineEntry = $activeEntries | Where-Object { $_.action -eq "combine-result" } | Select-Object -Last 1
  Assert-PdoProof ($null -ne $activeCleanupEntry -and $null -ne $activeCombineEntry) "Active-lock Tasker runner did not invoke Phase B and combine"
  $activeCombineArgv = @($activeCombineEntry.argv)
  Assert-PdoProof ([Array]::IndexOf($activeCombineArgv, "--cleanup-result") -lt 0) "Active-lock Tasker runner passed stale canonical cleanup result"
  $activeAttemptIndex = [Array]::IndexOf($activeCombineArgv, "--cleanup-attempt-json")
  Assert-PdoProof ($activeAttemptIndex -ge 0) "Active-lock Tasker runner did not pass cleanup attempt evidence"
  $activeFallbackIndex = [Array]::IndexOf($activeCombineArgv, "--wrapper-result")
  $activeOutputIndex = [Array]::IndexOf($activeCombineArgv, "--output")
  $activeFallbackPath = [string]$activeCombineArgv[$activeFallbackIndex + 1]
  $activeCombinedPath = [string]$activeCombineArgv[$activeOutputIndex + 1]
  $activeAttemptPath = [string]$activeCombineArgv[$activeAttemptIndex + 1]
  foreach ($resultFile in @($activeFallbackPath, $activeCombinedPath, $activeAttemptPath)) {
    if ($resultFile -and -not $createdHarnessResultFiles.Contains($resultFile)) { $createdHarnessResultFiles.Add($resultFile) }
  }
  $staleCanonical = Join-Path $activeRunDir "tasker-role-cleanup-result.json"
  Assert-PdoProof (Test-Path -LiteralPath $staleCanonical -PathType Leaf) "Stale canonical fixture missing"
  $staleCanonicalJson = Get-Content -Raw -LiteralPath $staleCanonical | ConvertFrom-Json
  Assert-PdoProof ($staleCanonicalJson.stale -eq $true -and $staleCanonicalJson.terminal_digest -eq ("9" * 64)) "Stale canonical cleanup result was overwritten"
  $activeAttemptJson = Get-Content -Raw -LiteralPath $activeAttemptPath | ConvertFrom-Json
  Assert-PdoProof ($activeAttemptJson.exit_code -eq 1 -and $activeAttemptJson.reason -eq "active_run_lock_held") "Active-lock cleanup attempt reason wrong"
  Assert-PdoProof ($activeAttemptJson.stdout_sanitized -match "\[REDACTED\]") "Active-lock cleanup attempt stdout not redacted"
  Assert-PdoProof ($activeAttemptJson.stderr_sanitized -match "tasker cleanup stderr.*\[REDACTED\]") "Active-lock cleanup stderr missing or not redacted"
  Assert-NoRawSentinel -Text (Get-Content -Raw -LiteralPath $activeAttemptPath) -Label "Active-lock cleanup attempt" -Sentinel $sentinel
  $activeCombinedJson = Get-Content -Raw -LiteralPath $activeCombinedPath | ConvertFrom-Json
  Assert-PdoProof ($activeCombinedJson.outcome -eq "failed" -and $activeCombinedJson.primary_failure.stage -eq "result") "Active-lock combined result did not preserve primary failure"
  Assert-PdoProof ($activeCombinedJson.role_cleanup_failure.reason -eq "active_run_lock_held") "Active-lock combined result did not preserve Phase B reason"
  Assert-PdoProof ($activeCombinedJson.cleanup_attempt.reason -eq "active_run_lock_held") "Active-lock combined result missing cleanup attempt"
  Assert-PdoProof (-not $activeCombinedJson.terminal_digest -and $null -eq $activeCombinedJson.role_outcome) "Active-lock combined result claimed terminal cleanup"
  Assert-NoRawSentinel -Text (Get-Content -Raw -LiteralPath $activeCombinedPath) -Label "Active-lock combined result" -Sentinel $sentinel
  [Environment]::SetEnvironmentVariable("PDO_TEST_DATABASE_LANE", $previousLaneEnv, "Process")
  [Environment]::SetEnvironmentVariable("PDO_TEST_RUN_DIR", $previousRunDirEnv, "Process")
  [Environment]::SetEnvironmentVariable("PDO_TEST_RUN_ID", $previousRunIdEnv, "Process")
  [Environment]::SetEnvironmentVariable("PDO_TEST_DATABASE_URL", $previousTestUrlEnv, "Process")
  [Environment]::SetEnvironmentVariable("PDO_TASKER_PHASE_B_LOG", $null, "Process")
  [Environment]::SetEnvironmentVariable("PDO_TASKER_FAKE_ACTIVE_LOCK", $null, "Process")
  [Environment]::SetEnvironmentVariable("PDO_TASKER_FAKE_SENTINEL", $null, "Process")

  # 15c. Synthetic complete documents with mismatched run identity/hashes must be refused.
  $syntheticCompleteA = Join-Path $proofTemp "synthetic-complete-a.json"
  $syntheticCompleteB = Join-Path $proofTemp "synthetic-complete-b.json"
  $syntheticCompleteOutput = Join-Path $proofTemp "synthetic-complete-combined.json"
  $docA = [ordered]@{
    schema_version = "pdo.harness-result.v1"; phase = "database"; purpose = "tasker"; lane = "windows-dev-pooler"
    run_id = "synthetic-run-a"; database_name = "pdo_test_synthetic_a_20261215110000_111111111111"; selection = "harness:tasker"
    outcome = "complete"; primary_failure = $null; database_outcome = [ordered]@{ terminal = $true }
    role_outcome = $null; cleanup = [ordered]@{ attempted = $true }; run_dir = (Join-Path $proofTemp "synthetic-run-a")
    body_completed = $true; body_stdout_captured = $false; started_at = "start"; finished_at = "end"
    receipt_sha256_after_terminal = ("1" * 64)
  }
  $docB = [ordered]@{
    schema_version = "pdo.harness-result.v1"; phase = "role_cleanup"; run_id = "synthetic-run-b"
    database_name = "pdo_test_synthetic_b_20261215110000_222222222222"; lane = "windows-dev-pooler"; selection = "harness:tasker"
    outcome = "complete"; status = "terminal"
    role_outcome = [ordered]@{ terminal = $true }; terminal_digest = ("2" * 64)
    database_receipt_sha256_final = ("3" * 64); role_state_sha256 = ("4" * 64)
    cleanup = [ordered]@{ attempted = $true; role_state = "terminal" }; finished_at = "end"
  }
  $docA | ConvertTo-Json -Depth 12 | Set-Content -LiteralPath $syntheticCompleteA -Encoding utf8
  $docB | ConvertTo-Json -Depth 12 | Set-Content -LiteralPath $syntheticCompleteB -Encoding utf8
  $mismatchExited = $false
  $mismatchExitCode = 0
  Push-Location $repoRoot
  try {
    & $script:SyntheticPython -B scripts/dev/pdo_tasker_verification.py combine-result --wrapper-result $syntheticCompleteA --cleanup-result $syntheticCompleteB --output $syntheticCompleteOutput *> $null
    $mismatchExitCode = $LASTEXITCODE
  } finally {
    Pop-Location
  }
  Assert-PdoProof ($mismatchExitCode -ne 0) "combine-result accepted mismatched synthetic complete documents"
  Assert-PdoProof (Test-Path -LiteralPath $syntheticCompleteOutput -PathType Leaf) "combine-result mismatch did not write failed output"
  $mismatchJson = Get-Content -Raw -LiteralPath $syntheticCompleteOutput | ConvertFrom-Json
  Assert-PdoProof ($mismatchJson.outcome -eq "failed" -and -not $mismatchJson.terminal_digest) "combine-result mismatch did not fail safe"
  Assert-NoRawSentinel -Text (Get-Content -Raw -LiteralPath $syntheticCompleteOutput) -Label "Synthetic combine mismatch" -Sentinel $sentinel

  # 16. Real PowerShell live.lock holder blocks separate-process real recover and releases cleanly.
  Invoke-LegacyInProcessPowerShellHolderProof

  # Restore proof ambient env.
  foreach ($pair in @(
    @("PDO_TEST_DATABASE_PASSWORD", $previousSentinelEnv),
    @("PDO_TEST_DATABASE_ADMIN_URL", $previousAdminEnv),
    @("PDO_TEST_DATABASE_LANE", $previousLaneEnv),
    @("PDO_TEST_RUN_DIR", $previousRunDirEnv),
    @("PDO_TEST_RUN_ID", $previousRunIdEnv),
    @("PDO_TEST_DATABASE_URL", $previousTestUrlEnv),
    @("PDO_TASKER_EVIDENCE_DIR", $previousTaskerEvidenceEnv),
    @("TEMP", $previousTempEnv),
    @("TMP", $previousTmpEnv)
  )) {
    [Environment]::SetEnvironmentVariable($pair[0], $pair[1], "Process")
  }

  # Remove only exact synthetic run dirs created by this proof. Verify each is an
  # immediate non-reparse child of the resolved PDO test-runs root; remove files
  # nonrecursively and reject unexpected subdirectories.
  $expectedRunRoot = [IO.Path]::GetFullPath((Join-Path ([Environment]::GetFolderPath([Environment+SpecialFolder]::LocalApplicationData)) "PDO\pdo-test-runs")).TrimEnd("\")
  $removed = 0
  foreach ($dir in $createdRunDirs) {
    if (-not $dir) { continue }
    $resolvedDir = [IO.Path]::GetFullPath($dir).TrimEnd("\")
    $parent = [IO.Path]::GetDirectoryName($resolvedDir).TrimEnd("\")
    if ($parent -ne $expectedRunRoot) {
      throw "PROOF_FAILED: refusing cleanup outside immediate PDO test-runs child"
    }
    if (-not (Test-Path -LiteralPath $resolvedDir -PathType Container)) { continue }
    $dirItem = Get-Item -LiteralPath $resolvedDir -Force
    if (($dirItem.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
      throw "PROOF_FAILED: refusing cleanup of reparse-point run directory"
    }
    foreach ($child in @(Get-ChildItem -LiteralPath $resolvedDir -Force)) {
      if (($child.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
        throw "PROOF_FAILED: refusing cleanup of reparse-point run child"
      }
      if ($child.PSIsContainer) {
        throw "PROOF_FAILED: unexpected subdirectory in synthetic run directory"
      }
      Remove-Item -LiteralPath $child.FullName -Force
    }
    Remove-Item -LiteralPath $resolvedDir -Force
    $removed++
  }
  $expectedTaskerResultRoot = [IO.Path]::GetFullPath((Join-Path ([Environment]::GetFolderPath([Environment+SpecialFolder]::LocalApplicationData)) "PDO\tasker-harness-results")).TrimEnd("\")
  foreach ($resultFile in $createdHarnessResultFiles) {
    if (-not $resultFile) { continue }
    $resolvedResultFile = [IO.Path]::GetFullPath($resultFile).TrimEnd("\")
    $resultParent = [IO.Path]::GetDirectoryName($resolvedResultFile).TrimEnd("\")
    if ($resultParent -ne $expectedTaskerResultRoot) {
      throw "PROOF_FAILED: refusing cleanup outside immediate Tasker harness-results child"
    }
    if (-not (Test-Path -LiteralPath $resolvedResultFile -PathType Leaf)) { continue }
    $fileItem = Get-Item -LiteralPath $resolvedResultFile -Force
    if (($fileItem.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
      throw "PROOF_FAILED: refusing cleanup of reparse-point Tasker result file"
    }
    Remove-Item -LiteralPath $resolvedResultFile -Force
  }
  if (Test-Path -LiteralPath $proofTemp) {
    $resolvedTempRoot = [IO.Path]::GetFullPath($previousTempEnv).TrimEnd("\")
    $resolvedProofTemp = [IO.Path]::GetFullPath($proofTemp).TrimEnd("\")
    $proofParent = [IO.Path]::GetDirectoryName($resolvedProofTemp).TrimEnd("\")
    $proofItem = Get-Item -LiteralPath $resolvedProofTemp -Force
    if ($proofParent -ne $resolvedTempRoot -or -not ([IO.Path]::GetFileName($resolvedProofTemp)).StartsWith("pdo-pooler-synthetic-") -or
        (($proofItem.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0)) {
      throw "PROOF_FAILED: refusing cleanup of unexpected proof temp path"
    }
    foreach ($child in @(Get-ChildItem -LiteralPath $resolvedProofTemp -Recurse -Force)) {
      if (($child.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
        throw "PROOF_FAILED: refusing cleanup of reparse-point proof temp child"
      }
    }
    Remove-Item -LiteralPath $resolvedProofTemp -Recurse -Force
  }

  Write-Output ("SYNTHETIC_PROOF_PASS sentinel_absent=true scenarios=20 cleanup_run_dirs_removed=" + $removed + " cleanup_result_files_removed=" + $createdHarnessResultFiles.Count)
} catch {
  [Environment]::SetEnvironmentVariable("PDO_TEST_DATABASE_PASSWORD", $previousSentinelEnv, "Process")
  [Environment]::SetEnvironmentVariable("PDO_TEST_DATABASE_ADMIN_URL", $previousAdminEnv, "Process")
  [Environment]::SetEnvironmentVariable("PDO_TEST_DATABASE_LANE", $previousLaneEnv, "Process")
  [Environment]::SetEnvironmentVariable("PDO_TEST_RUN_DIR", $previousRunDirEnv, "Process")
  [Environment]::SetEnvironmentVariable("PDO_TEST_RUN_ID", $previousRunIdEnv, "Process")
  [Environment]::SetEnvironmentVariable("PDO_TEST_DATABASE_URL", $previousTestUrlEnv, "Process")
  [Environment]::SetEnvironmentVariable("PDO_TASKER_EVIDENCE_DIR", $previousTaskerEvidenceEnv, "Process")
  [Environment]::SetEnvironmentVariable("TEMP", $previousTempEnv, "Process")
  [Environment]::SetEnvironmentVariable("TMP", $previousTmpEnv, "Process")
  $message = $_.Exception.Message
  if ($message -and $message.Contains($sentinel)) { $message = "redacted-proof-error" }
  Write-Error ("SYNTHETIC_PROOF_FAIL: " + $message)
  exit 1
}
