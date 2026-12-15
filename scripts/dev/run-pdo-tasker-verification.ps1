param(
  [ValidateSet("direct", "windows-dev-pooler")]
  [string] $TestDatabaseLane = "direct"
)

$ErrorActionPreference = "Stop"
$repo = Resolve-Path (Join-Path $PSScriptRoot "..\..")
Set-Location $repo
. (Join-Path $PSScriptRoot "api-uv-env.ps1")
if (-not (Get-Command Invoke-WithPdoSupabaseTestDatabase -ErrorAction SilentlyContinue)) {
  . (Join-Path $PSScriptRoot "supabase-test-database.ps1")
}
$script:TaskerApiPython = Get-PdoLaneApiPython

if ($TestDatabaseLane -eq "windows-dev-pooler") {
  $localAppData = [Environment]::GetFolderPath([Environment+SpecialFolder]::LocalApplicationData)
  $resultsRoot = Join-Path $localAppData "PDO\tasker-harness-results"
  $null = New-Item -ItemType Directory -Force -Path $resultsRoot
  $nonce = [Guid]::NewGuid().ToString("N")
  $resultPath = Join-Path $resultsRoot ("tasker-$nonce.json")
  $script:TaskerFixtureName = $null
  $script:TaskerRunDir = $null
  $script:TaskerBodyCompleted = $false
  $phaseFailure = $null
  try {
    Invoke-WithPdoSupabaseTestDatabase -Purpose "tasker" -TestDatabaseLane "windows-dev-pooler" -ResultPath $resultPath -Body {
      param($DatabaseName)
      $script:TaskerFixtureName = $DatabaseName
      $script:TaskerRunDir = $env:PDO_TEST_RUN_DIR
      if ([string]::IsNullOrWhiteSpace($env:PDO_TASKER_EVIDENCE_DIR)) {
        $env:PDO_TASKER_EVIDENCE_DIR = Join-Path $env:PDO_TEST_RUN_DIR "tasker-evidence"
      }
      & $script:TaskerApiPython -B scripts/dev/pdo_tasker_verification.py verify $DatabaseName
      if ($LASTEXITCODE -ne 0) { throw "PDO Tasker verification failed." }
      $script:TaskerBodyCompleted = $true
    }
  } catch {
    $phaseFailure = $_
  }
  $capturedRunDir = $script:TaskerRunDir
  $capturedDatabaseName = $script:TaskerFixtureName
  $wrapperResult = $null
  $wrapperResultUsable = $false
  if (Test-Path -LiteralPath $resultPath -PathType Leaf) {
    try {
      $candidate = Get-Content -Raw -LiteralPath $resultPath | ConvertFrom-Json
      if ($capturedRunDir -and $capturedDatabaseName -and
          [string]$candidate.run_dir -eq [string]$capturedRunDir -and
          [string]$candidate.database_name -eq [string]$capturedDatabaseName) {
        $wrapperResult = $candidate
        $wrapperResultUsable = $true
      } elseif (-not $capturedRunDir -and -not $capturedDatabaseName) {
        $wrapperResult = $candidate
        $wrapperResultUsable = $true
      }
    } catch {
      $wrapperResultUsable = $false
    }
  }
  $canonicalCleanupResultPath = $null
  $cleanupResultUsable = $false
  $cleanupAttemptPath = $null
  $cleanupExit = 1
  $combinedExit = 1
  $cleanupInvoked = $false
  if ($capturedRunDir -and $capturedDatabaseName -and
      (Test-Path -LiteralPath (Join-Path $capturedRunDir "receipt.json") -PathType Leaf)) {
    $canonicalCleanupResultPath = Join-Path $capturedRunDir "tasker-role-cleanup-result.json"
    $cleanupRaw = ""
    $cleanupErrorRaw = ""
    $cleanupPreviousEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
      $cleanupOutput = @(& $script:TaskerApiPython -B scripts/dev/pdo_tasker_verification.py cleanup-run --run-dir $capturedRunDir --database $capturedDatabaseName 2>&1)
      $cleanupExit = $LASTEXITCODE
      $cleanupRaw = $cleanupOutput | Where-Object { $_ -isnot [System.Management.Automation.ErrorRecord] } | Out-String
      $cleanupErrorRaw = $cleanupOutput | Where-Object { $_ -is [System.Management.Automation.ErrorRecord] } |
        ForEach-Object { [string]$_ } | Out-String
    } catch {
      $cleanupErrorRaw = [string]$_.Exception.Message
      $cleanupExit = 1
    } finally {
      $ErrorActionPreference = $cleanupPreviousEap
    }
    $cleanupInvoked = $true
    $cleanupSafe = "role cleanup output redaction failed."
    $cleanupErrorSafe = "role cleanup error redaction failed."
    try { $cleanupSafe = Invoke-PdoRedactText -Text $cleanupRaw } catch { $cleanupSafe = "role cleanup output redaction failed." }
    try { $cleanupErrorSafe = Invoke-PdoRedactText -Text $cleanupErrorRaw } catch { $cleanupErrorSafe = "role cleanup error redaction failed." }
    if ($cleanupSafe.Length -gt 4000) { $cleanupSafe = $cleanupSafe.Substring(0, 4000) }
    if ($cleanupErrorSafe.Length -gt 4000) { $cleanupErrorSafe = $cleanupErrorSafe.Substring(0, 4000) }
    $cleanupParsed = $null
    try {
      $cleanupLastLine = @($cleanupSafe -split "`r?`n" | Where-Object { $_.Trim() } | Select-Object -Last 1)
      if ($cleanupLastLine.Count -gt 0) { $cleanupParsed = $cleanupLastLine[0].Trim() | ConvertFrom-Json }
    } catch { $cleanupParsed = $null }
    $cleanupStatus = $null
    $cleanupReason = $null
    if ($null -ne $cleanupParsed) {
      if ($cleanupParsed.PSObject.Properties.Name -contains "status") { $cleanupStatus = [string]$cleanupParsed.status }
      if ($cleanupParsed.PSObject.Properties.Name -contains "reason") { $cleanupReason = [string]$cleanupParsed.reason }
    }
    if ([string]::IsNullOrWhiteSpace($cleanupReason)) {
      if ($cleanupExit -ne 0) { $cleanupReason = if ($cleanupStatus) { $cleanupStatus } else { "role_cleanup_nonzero" } }
      elseif ($null -eq $cleanupParsed) { $cleanupReason = "role_cleanup_result_unparsed" }
      else { $cleanupReason = "role_cleanup_attempt_completed" }
    }
    $cleanupAttempt = [ordered]@{
      schema_version = "pdo.tasker-cleanup-attempt.v1"
      stage = "role_cleanup"
      exit_code = [int]$cleanupExit
      status = $cleanupStatus
      reason = $cleanupReason
      stdout_sanitized = $cleanupSafe
      stderr_sanitized = $cleanupErrorSafe
      created_at = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ss.fffZ")
    }
    $cleanupAttemptPath = Join-Path $resultsRoot ("tasker-role-cleanup-attempt-$nonce.json")
    Write-PdoHarnessResult -ResultPath $cleanupAttemptPath -Result $cleanupAttempt
    if ($cleanupExit -eq 0 -and (Test-Path -LiteralPath $canonicalCleanupResultPath -PathType Leaf)) {
      $cleanupResultUsable = $true
    }
  }
  $combineWrapperPath = $null
  if ($wrapperResultUsable -and (Test-Path -LiteralPath $resultPath -PathType Leaf)) {
    $combineWrapperPath = $resultPath
  } elseif ($capturedRunDir -and $capturedDatabaseName) {
    $phaseMessageForResult = "PDO Tasker Windows database phase failed before wrapper evidence was available."
    $phaseErrorType = "Error"
    $phaseStageForResult = if ($script:TaskerBodyCompleted) { "result" } else { "body" }
    if ($null -ne $phaseFailure) {
      $phaseMessageForResult = [string]$phaseFailure.Exception.Message
      $phaseErrorType = [string]$phaseFailure.Exception.GetType().Name
      if ($phaseMessageForResult -match "PDO harness database phase failed at ([A-Za-z0-9_]+)") {
        $phaseStageForResult = $Matches[1]
      }
    }
    try {
      $phaseMessageForResult = Invoke-PdoRedactText -Text $phaseMessageForResult
    } catch {
      $phaseMessageForResult = "PDO Tasker Windows database phase failed."
    }
    $fallbackReceiptRunId = $null
    try {
      $fallbackReceipt = Get-Content -Raw -LiteralPath (Join-Path $capturedRunDir "receipt.json") | ConvertFrom-Json
      $fallbackReceiptRunId = [string]$fallbackReceipt.run_id
    } catch {
      $fallbackReceiptRunId = $null
    }
    $fallbackWrapper = [ordered]@{
      schema_version = "pdo.harness-result.v1"
      phase = "database"
      purpose = "tasker"
      lane = "windows-dev-pooler"
      run_id = $fallbackReceiptRunId
      database_name = $capturedDatabaseName
      selection = "harness:tasker"
      outcome = "failed"
      primary_failure = [ordered]@{
        stage = $phaseStageForResult
        error_type = $phaseErrorType
        return_code = $null
        reason = $phaseMessageForResult
      }
      database_outcome = [ordered]@{ state = $null; terminal = $false; source = "wrapper_result_unavailable" }
      role_outcome = $null
      cleanup = [ordered]@{ attempted = $true; database_state = $null; role_state = $null; secondary_failure = $null }
      run_dir = $capturedRunDir
      receipt_path = (Join-Path $capturedRunDir "receipt.json")
      tasker_evidence_dir = (Join-Path $capturedRunDir "tasker-evidence")
      body_completed = [bool]$script:TaskerBodyCompleted
      body_stdout_captured = $false
      started_at = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ss.fffZ")
      finished_at = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ss.fffZ")
    }
    $combineWrapperPath = Join-Path $resultsRoot ("tasker-wrapper-fallback-$nonce.json")
    Write-PdoHarnessResult -ResultPath $combineWrapperPath -Result $fallbackWrapper
  }
  if ($combineWrapperPath) {
    $combineArgs = @("-B", "scripts/dev/pdo_tasker_verification.py", "combine-result", "--wrapper-result", $combineWrapperPath, "--output", $resultPath)
    if ($cleanupResultUsable -and $canonicalCleanupResultPath -and (Test-Path -LiteralPath $canonicalCleanupResultPath -PathType Leaf)) {
      $combineArgs += @("--cleanup-result", $canonicalCleanupResultPath)
    }
    if ($cleanupAttemptPath -and (Test-Path -LiteralPath $cleanupAttemptPath -PathType Leaf)) {
      $combineArgs += @("--cleanup-attempt-json", $cleanupAttemptPath)
    }
    & $script:TaskerApiPython @combineArgs | Out-Null
    $combinedExit = $LASTEXITCODE
  }
  if ($null -ne $phaseFailure) {
    $phaseMessage = [string]$phaseFailure.Exception.Message
    if ([string]::IsNullOrWhiteSpace($phaseMessage)) { $phaseMessage = "PDO Tasker Windows verification failed." }
    try { $phaseMessage = Invoke-PdoRedactText -Text $phaseMessage } catch { $phaseMessage = "PDO Tasker Windows verification failed." }
    throw $phaseMessage
  }
  if (-not $cleanupInvoked -or $cleanupExit -ne 0 -or $combinedExit -ne 0) {
    throw "PDO Tasker Windows verification cleanup or combined result did not reach terminal success."
  }
  Write-Host ("PDO_TASKER_HARNESS_RESULT " + $resultPath)
  return
}

$script:TaskerFixtureName = $null
try {
  Invoke-WithPdoSupabaseTestDatabase -Purpose "tasker" -TestDatabaseLane "direct" -Body {
    param($DatabaseName)
    $script:TaskerFixtureName = $DatabaseName
    & uv run --project services/api python scripts/dev/pdo_tasker_verification.py verify $DatabaseName
    if ($LASTEXITCODE -ne 0) { throw "PDO Tasker verification failed." }
  }
} finally {
  if ($script:TaskerFixtureName) {
    & uv run --project services/api python scripts/dev/pdo_tasker_verification.py cleanup $script:TaskerFixtureName
    if ($LASTEXITCODE -ne 0) { throw "PDO Tasker verification role cleanup failed." }
  }
}
