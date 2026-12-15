# Disposable Supabase test-database lifecycle. Dot-source from a PDO test runner.

function Get-PdoLaneRepoRoot {
  return (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
}

function Get-PdoLaneApiPython {
  $envFile = Join-Path $PSScriptRoot "api-uv-env.ps1"
  if (Test-Path -LiteralPath $envFile) {
    . $envFile
  }
  $envRoot = [Environment]::GetEnvironmentVariable("UV_PROJECT_ENVIRONMENT", "Process")
  if ([string]::IsNullOrWhiteSpace($envRoot)) {
    throw "PDO API Python environment is not configured."
  }
  $python = Join-Path $envRoot "Scripts\python.exe"
  if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw "PDO API Python executable is unavailable."
  }
  return $python
}

function ConvertTo-PdoQuotedArgumentList {
  param([string[]] $Arguments)
  $quoted = foreach ($value in @($Arguments)) {
    $text = [string]$value
    if ($text -match '[\s"]') {
      '"' + ($text -replace '"', '\"') + '"'
    } else {
      $text
    }
  }
  return ($quoted -join " ")
}

function Invoke-PdoRedactText {
  param([AllowNull()][AllowEmptyString()][string] $Text)
  if ($null -eq $Text -or $Text.Length -eq 0) {
    return ""
  }
  $repoRoot = Get-PdoLaneRepoRoot
  $python = Get-PdoLaneApiPython
  $serviceRoot = Join-Path $repoRoot "services\api"
  $psi = New-Object System.Diagnostics.ProcessStartInfo
  $psi.FileName = $python
  $psi.Arguments = (ConvertTo-PdoQuotedArgumentList -Arguments @("-B", "scripts/pdo_test_run_receipt.py", "redact-stdio"))
  $psi.WorkingDirectory = $serviceRoot
  $psi.UseShellExecute = $false
  $psi.RedirectStandardInput = $true
  $psi.RedirectStandardOutput = $true
  $psi.RedirectStandardError = $true
  $psi.CreateNoWindow = $true
  $process = New-Object System.Diagnostics.Process
  $process.StartInfo = $psi
  try {
    if (-not $process.Start()) {
      return "[REDACTION_FAILED]"
    }
    $stdoutTask = $process.StandardOutput.ReadToEndAsync()
    $stderrTask = $process.StandardError.ReadToEndAsync()
    $encodedInput = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($Text))
    $process.StandardInput.Write($encodedInput)
    $process.StandardInput.Close()
    $process.WaitForExit()
    $null = $stderrTask.Result
    if ($process.ExitCode -ne 0 -or [string]::IsNullOrWhiteSpace($stdoutTask.Result)) {
      return "[REDACTION_FAILED]"
    }
    $safeBytes = [Convert]::FromBase64String($stdoutTask.Result.Trim())
    return [Text.Encoding]::UTF8.GetString($safeBytes)
  } catch {
    return "[REDACTION_FAILED]"
  } finally {
    $process.Dispose()
  }
}

function Invoke-PdoCapturedProcess {
  param(
    [Parameter(Mandatory = $true)][string] $FilePath,
    [string[]] $Arguments = @(),
    [string] $WorkingDirectory = "",
    [string] $Stage = "child",
    [switch] $RetainRawStdout
  )
  $psi = New-Object System.Diagnostics.ProcessStartInfo
  $psi.FileName = $FilePath
  $psi.Arguments = (ConvertTo-PdoQuotedArgumentList -Arguments $Arguments)
  if (-not [string]::IsNullOrWhiteSpace($WorkingDirectory)) {
    $psi.WorkingDirectory = $WorkingDirectory
  }
  $psi.UseShellExecute = $false
  $psi.RedirectStandardOutput = $true
  $psi.RedirectStandardError = $true
  $psi.RedirectStandardInput = $false
  $psi.CreateNoWindow = $true
  $process = New-Object System.Diagnostics.Process
  $process.StartInfo = $psi
  try {
    if (-not $process.Start()) {
      throw ("PDO lane child failed to start at stage $Stage.")
    }
    $stdoutTask = $process.StandardOutput.ReadToEndAsync()
    $stderrTask = $process.StandardError.ReadToEndAsync()
    $process.WaitForExit()
    $rawStdout = $stdoutTask.Result
    $rawStderr = $stderrTask.Result
    $safeStderr = Invoke-PdoRedactText -Text $rawStderr
    if ($safeStderr -eq "[REDACTION_FAILED]" -and -not [string]::IsNullOrEmpty($rawStderr)) {
      throw ("PDO lane child stderr redaction failed at stage $Stage.")
    }
    if ($RetainRawStdout) {
      $stdoutText = $rawStdout
    } else {
      $stdoutText = Invoke-PdoRedactText -Text $rawStdout
      if ($stdoutText -eq "[REDACTION_FAILED]" -and -not [string]::IsNullOrEmpty($rawStdout)) {
        throw ("PDO lane child stdout redaction failed at stage $Stage.")
      }
    }
    return [pscustomobject]@{
      ExitCode = [int]$process.ExitCode
      StdOut = $stdoutText
      StdErr = $safeStderr
    }
  } catch {
    if ($_.Exception.Message -like "PDO lane child*") {
      throw
    }
    throw ("PDO lane child failed at stage $Stage.")
  } finally {
    $process.Dispose()
  }
}

function Invoke-PdoReceiptHelperProcess {
  param(
    [Parameter(Mandatory = $true)][string[]] $Arguments,
    [switch] $SecretStdoutRetainedInMemory
  )
  $repoRoot = Get-PdoLaneRepoRoot
  $python = Get-PdoLaneApiPython
  $serviceRoot = Join-Path $repoRoot "services\api"
  $allArgs = @("-B", "scripts/pdo_test_run_receipt.py") + $Arguments
  return (Invoke-PdoCapturedProcess -FilePath $python -Arguments $allArgs -WorkingDirectory $serviceRoot -Stage ("receipt:" + $Arguments[0]) -RetainRawStdout:$SecretStdoutRetainedInMemory)
}

function Invoke-PdoTestRunReceiptHelper {
  param(
    [Parameter(Mandatory = $true)]
    [string[]] $Arguments,
    [switch] $CaptureStdout,
    [switch] $SecretStdoutRetainedInMemory,
    [switch] $AllowNonZero
  )

  $result = Invoke-PdoReceiptHelperProcess -Arguments $Arguments -SecretStdoutRetainedInMemory:$SecretStdoutRetainedInMemory
  if ($result.ExitCode -ne 0 -and -not $AllowNonZero) {
    $safeDetail = if ($result.StdErr) { $result.StdErr.Trim() } else { "exit code $($result.ExitCode)" }
    throw (Invoke-PdoRedactText -Text "PDO Windows Dev lane helper failed for '$($Arguments[0])' with exit code $($result.ExitCode): $safeDetail")
  }
  $lines = @($result.StdOut -split "\r?\n" | Where-Object { $_.Length -gt 0 })
  if ($AllowNonZero) {
    return [pscustomobject]@{ ExitCode = $result.ExitCode; Lines = $lines; StdOut = $result.StdOut; StdErr = $result.StdErr }
  }
  return $lines
}

function Get-PdoSupabaseTestDatabaseName {
  param(
    [string] $Purpose = "api"
  )

  $safePurpose = ($Purpose.ToLowerInvariant() -replace "[^a-z0-9]+", "_").Trim("_")
  if (-not $safePurpose) {
    $safePurpose = "api"
  }
  if ($safePurpose.Length -gt 16) {
    $safePurpose = $safePurpose.Substring(0, 16).TrimEnd("_")
  }

  $timestamp = (Get-Date).ToUniversalTime().ToString("yyyyMMddHHmmss")
  $nonce = [Guid]::NewGuid().ToString("N").Substring(0, 12)
  return "pdo_test_${safePurpose}_${timestamp}_${nonce}"
}

function Get-PdoSupabaseTestDatabaseUrl {
  param(
    [Parameter(Mandatory = $true)]
    [string] $DatabaseName
  )

  $baseUrl = [Environment]::GetEnvironmentVariable("PDO_TEST_DATABASE_ADMIN_URL", "Process")
  if (-not $baseUrl) {
    throw "PDO_TEST_DATABASE_ADMIN_URL is required. Load secrets/dev/pdo-supabase.yaml through SOPS."
  }
  if ($DatabaseName -notmatch "^pdo_test_[a-z0-9_]+$" -or $DatabaseName.Length -gt 63) {
    throw "Disposable test database names must use the pdo_test_ prefix and safe characters."
  }

  $lane = [Environment]::GetEnvironmentVariable("PDO_TEST_DATABASE_LANE", "Process")
  if ($lane -eq "windows-dev-pooler") {
    $rawLines = @(
      Invoke-PdoTestRunReceiptHelper -Arguments @("derive-url", "--database-name", $DatabaseName) -SecretStdoutRetainedInMemory
    ) | Where-Object { $_ -and $_.Trim() } | Select-Object -Last 1
    $derived = [string]$rawLines
    if ([string]::IsNullOrWhiteSpace($derived) -or $derived -notmatch "^postgresql") {
      throw "Windows Dev lane URL derivation failed."
    }
    return $derived.Trim()
  }

  try {
    $baseUri = [Uri]$baseUrl
  } catch {
    throw "PDO_TEST_DATABASE_ADMIN_URL is not a valid URL."
  }
  if ($baseUri.Scheme -notmatch "^postgres(?:ql)?$") {
    throw "PDO_TEST_DATABASE_ADMIN_URL must be a PostgreSQL URL."
  }
  if (-not $baseUri.Host.EndsWith(".supabase.co")) {
    throw "PDO_TEST_DATABASE_ADMIN_URL must use a direct Supabase endpoint."
  }
  if ($baseUri.Host -match "-pooler\.") {
    throw "PDO_TEST_DATABASE_ADMIN_URL must use a direct endpoint."
  }
  $basePath = $baseUri.AbsolutePath.TrimStart("/")
  if ($basePath -ne "pdo_test" -and $basePath -ne "postgres") {
    throw "PDO_TEST_DATABASE_ADMIN_URL must target a canonical base database (pdo_test or postgres)."
  }

  $builder = [UriBuilder]$baseUri
  $builder.Path = "/$DatabaseName"
  return $builder.Uri.AbsoluteUri
}

function Invoke-PdoSupabaseTestDatabaseManager {
  param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("create", "drop")]
    [string] $Action,

    [Parameter(Mandatory = $true)]
    [string] $DatabaseName,

    [string] $Purpose = ""
  )

  $repoRoot = Get-PdoLaneRepoRoot
  $python = Get-PdoLaneApiPython
  $serviceRoot = Join-Path $repoRoot "services\api"
  $arguments = @("-B", "scripts/supabase_test_database.py", $Action, "--database-name", $DatabaseName)
  if (-not [string]::IsNullOrWhiteSpace($Purpose)) {
    $arguments += @("--purpose", $Purpose)
  }
  $result = Invoke-PdoCapturedProcess -FilePath $python -Arguments $arguments -WorkingDirectory $serviceRoot -Stage ("database:" + $Action)
  if ($result.StdOut) {
    Write-Host $result.StdOut.TrimEnd()
  }
  if ($result.ExitCode -ne 0) {
    $safeDetail = if ($result.StdErr) { $result.StdErr.Trim() } else { "exit code $($result.ExitCode)" }
    throw (Invoke-PdoRedactText -Text "Disposable Supabase database $Action failed for $DatabaseName (exit $($result.ExitCode)): $safeDetail")
  }
}

function Initialize-PdoSupabaseTestDatabase {
  param(
    [Parameter(Mandatory = $true)]
    [string] $DatabaseUrl
  )

  $repoRoot = Get-PdoLaneRepoRoot
  $python = Get-PdoLaneApiPython
  $serviceRoot = Join-Path $repoRoot "services\api"
  $previousDatabaseUrl = [Environment]::GetEnvironmentVariable("PDO_DATABASE_URL", "Process")
  $previousMigrationUrl = [Environment]::GetEnvironmentVariable("PDO_MIGRATION_DATABASE_URL", "Process")
  try {
    $env:PDO_DATABASE_URL = $DatabaseUrl
    $env:PDO_MIGRATION_DATABASE_URL = $DatabaseUrl
    $result = Invoke-PdoCapturedProcess -FilePath $python -Arguments @("-B", "-m", "alembic", "upgrade", "head") -WorkingDirectory $serviceRoot -Stage "migrate"
    if ($result.StdOut) {
      Write-Host $result.StdOut.TrimEnd()
    }
    if ($result.ExitCode -ne 0) {
      $safeDetail = if ($result.StdErr) { $result.StdErr.Trim() } else { "exit code $($result.ExitCode)" }
      throw (Invoke-PdoRedactText -Text "Alembic failed for the disposable Supabase test database (exit $($result.ExitCode)): $safeDetail")
    }
  } finally {
    if ($null -ne $previousDatabaseUrl) {
      $env:PDO_DATABASE_URL = $previousDatabaseUrl
    } else {
      Remove-Item Env:PDO_DATABASE_URL -ErrorAction SilentlyContinue
    }
    if ($null -ne $previousMigrationUrl) {
      $env:PDO_MIGRATION_DATABASE_URL = $previousMigrationUrl
    } else {
      Remove-Item Env:PDO_MIGRATION_DATABASE_URL -ErrorAction SilentlyContinue
    }
  }
}

function Invoke-PdoLaneValidate {
  param([Parameter(Mandatory = $true)][string] $RunDir)
  $lines = Invoke-PdoTestRunReceiptHelper -Arguments @("validate-lane", "--run-dir", $RunDir)
  return $lines
}

function Get-PdoSafeFailure {
  param(
    [Parameter(Mandatory = $true)] $ErrorRecord,
    [Parameter(Mandatory = $true)][string] $Stage
  )
  $errorType = "Error"
  $rawMessage = "lane operation failed"
  $returnCode = $null
  try {
    if ($ErrorRecord.Exception) {
      $errorType = $ErrorRecord.Exception.GetType().Name
      if ($ErrorRecord.Exception.Message) {
        $rawMessage = [string]$ErrorRecord.Exception.Message
      }
    } elseif ($ErrorRecord -is [string]) {
      $rawMessage = $ErrorRecord
    }
  } catch {
    $errorType = "Error"
    $rawMessage = "lane operation failed"
  }
  if ($rawMessage -match "\(exit (\d+)\)") {
    $returnCode = [int]$Matches[1]
  }
  return [ordered]@{
    stage = $Stage
    error_type = $errorType
    return_code = $returnCode
    reason = (Invoke-PdoRedactText -Text $rawMessage)
  }
}

function Get-PdoFailureReasonText {
  param($Failure)
  if ($null -eq $Failure) {
    return "lane operation failed"
  }
  return (Invoke-PdoRedactText -Text ([string]$Failure["reason"]))
}

function Write-PdoHarnessResult {
  param(
    [Parameter(Mandatory = $true)][string] $ResultPath,
    [Parameter(Mandatory = $true)] $Result
  )
  $directory = [IO.Path]::GetDirectoryName([IO.Path]::GetFullPath($ResultPath))
  if ($directory -and -not (Test-Path -LiteralPath $directory)) {
    $null = New-Item -ItemType Directory -Force -Path $directory
  }
  $token = [Guid]::NewGuid().ToString("N")
  $safeTemp = Join-Path $directory ".pdo-harness-result-$token.safe.json"
  $finalTarget = [IO.Path]::GetFullPath($ResultPath)
  try {
    $json = $Result | ConvertTo-Json -Depth 12
    $safeJson = Invoke-PdoRedactText -Text $json
    if ([string]::IsNullOrEmpty($safeJson) -or $safeJson -eq "[REDACTION_FAILED]") {
      throw "PDO harness result redaction failed."
    }
    [IO.File]::WriteAllText($safeTemp, $safeJson, [Text.UTF8Encoding]::new($false))
    Move-Item -LiteralPath $safeTemp -Destination $finalTarget -Force
  } finally {
    if (Test-Path -LiteralPath $safeTemp) {
      Remove-Item -LiteralPath $safeTemp -Force -ErrorAction SilentlyContinue
    }
  }
}

function Get-PdoReceiptDigest {
  param([string] $RunDir)
  $receipt = Join-Path $RunDir "receipt.json"
  if ($RunDir -and (Test-Path -LiteralPath $receipt -PathType Leaf)) {
    return (Get-FileHash -LiteralPath $receipt -Algorithm SHA256).Hash.ToLowerInvariant()
  }
  return $null
}

function Get-PdoDatabaseOutcomeFromVerify {
  param($Capture, [string] $DatabaseName)
  $state = $null
  $terminal = $false
  if ($Capture -and $Capture.StdOut) {
    try {
      $summary = $Capture.StdOut | ConvertFrom-Json
      if ($summary.databases) {
        $entry = $summary.databases.PSObject.Properties[$DatabaseName]
        if ($entry -and $entry.Value) {
          $state = [string]$entry.Value.state
        }
      }
      if ($Capture.ExitCode -eq 0 -and $summary.terminal -eq $true) {
        $terminal = $true
      }
    } catch {
      $state = $null
      $terminal = $false
    }
  }
  if ($null -ne $state -and ($state -eq "never_created" -or $state -eq "dropped_verified_absent")) {
    $terminal = $true
  }
  return [ordered]@{
    state = $state
    terminal = $terminal
    source = "verify-run"
  }
}

function Invoke-PdoExplicitDirectHarness {
  param(
    [string] $Purpose,
    [scriptblock] $Body,
    [string] $ResultPath
  )
  $startedAt = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ss.fffZ")
  $databaseName = Get-PdoSupabaseTestDatabaseName -Purpose $Purpose
  $envNames = @("PDO_TEST_DATABASE_LANE", "PDO_TEST_RUN_DIR", "PDO_TEST_RUN_ID", "PDO_TEST_DATABASE_URL")
  $previousEnv = @{}
  foreach ($name in $envNames) {
    $previousEnv[$name] = [Environment]::GetEnvironmentVariable($name, "Process")
  }
  $created = $false
  $failure = $null
  $failureStage = $null
  $cleanupFailure = $null
  $bodyCompleted = $false
  $testDatabaseUrl = $null
  $stage = "validate"
  $result = [ordered]@{
    schema_version = "pdo.harness-result.v1"
    run_id = $null
    purpose = $Purpose
    lane = "direct"
    database_name = $databaseName
    phase = "database"
    stage = $stage
    outcome = "failed"
    primary_failure = $null
    database_outcome = [ordered]@{ state = $null; terminal = $false; source = "direct-manager" }
    role_outcome = $null
    cleanup = [ordered]@{ attempted = $false; database_state = $null; role_state = $null; secondary_failure = $null }
    receipt_path = $null
    receipt_sha256_after_terminal = $null
    body_completed = $false
    body_stdout_captured = $false
    started_at = $startedAt
    finished_at = $null
  }
  try {
    $env:PDO_TEST_DATABASE_LANE = "direct"
    Remove-Item Env:PDO_TEST_RUN_DIR -ErrorAction SilentlyContinue
    Remove-Item Env:PDO_TEST_RUN_ID -ErrorAction SilentlyContinue
    $stage = "derive"
    $testDatabaseUrl = Get-PdoSupabaseTestDatabaseUrl -DatabaseName $databaseName
    $stage = "create"
    Invoke-PdoSupabaseTestDatabaseManager -Action create -DatabaseName $databaseName -Purpose $Purpose
    $created = $true
    $stage = "migrate"
    Initialize-PdoSupabaseTestDatabase -DatabaseUrl $testDatabaseUrl
    $stage = "body"
    $previousTestUrl = [Environment]::GetEnvironmentVariable("PDO_TEST_DATABASE_URL", "Process")
    try {
      $env:PDO_TEST_DATABASE_URL = $testDatabaseUrl
      & $Body $databaseName
      $bodyCompleted = $true
    } catch {
      $failure = $_
      $failureStage = "body"
    } finally {
      if ($null -ne $previousTestUrl) {
        $env:PDO_TEST_DATABASE_URL = $previousTestUrl
      } else {
        Remove-Item Env:PDO_TEST_DATABASE_URL -ErrorAction SilentlyContinue
      }
    }
  } catch {
    if ($null -eq $failure) {
      $failure = $_
      $failureStage = $stage
    }
  } finally {
    if ($created) {
      $result["cleanup"]["attempted"] = $true
      $stage = "drop"
      try {
        Invoke-PdoSupabaseTestDatabaseManager -Action drop -DatabaseName $databaseName
        $result["database_outcome"]["state"] = "dropped_requested"
      } catch {
        $cleanupFailure = Get-PdoSafeFailure -ErrorRecord $_ -Stage "drop"
      }
    }
    $primaryFailure = $null
    $secondaryFailure = $null
    if ($null -ne $failure) {
      $primaryFailure = Get-PdoSafeFailure -ErrorRecord $failure -Stage $(if ($failureStage) { $failureStage } else { "body" })
    }
    if ($null -ne $cleanupFailure) {
      if ($null -eq $primaryFailure) {
        $primaryFailure = $cleanupFailure
      } else {
        $secondaryFailure = $cleanupFailure
      }
    }
    $result["primary_failure"] = $primaryFailure
    $result["cleanup"]["database_state"] = $result["database_outcome"]["state"]
    $result["cleanup"]["secondary_failure"] = $secondaryFailure
    $result["database_outcome"]["terminal"] = ($null -eq $cleanupFailure)
    $result["body_completed"] = $bodyCompleted
    $result["stage"] = if ($primaryFailure) { $primaryFailure["stage"] } else { "complete" }
    $result["outcome"] = if ($null -eq $primaryFailure) { "complete" } else { "failed" }
    $result["finished_at"] = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ss.fffZ")
    if (-not [string]::IsNullOrWhiteSpace($ResultPath)) {
      Write-PdoHarnessResult -ResultPath $ResultPath -Result $result
    }
    foreach ($name in $envNames) {
      $value = $previousEnv[$name]
      if ($null -ne $value) {
        [Environment]::SetEnvironmentVariable($name, $value, "Process")
      } else {
        Remove-Item "Env:$name" -ErrorAction SilentlyContinue
      }
    }
  }
  if ($null -ne $primaryFailure) {
    throw (Invoke-PdoRedactText -Text ("PDO harness direct phase failed at $($primaryFailure["stage"]): " + (Get-PdoFailureReasonText $primaryFailure)))
  }
}

function Invoke-PdoWindowsPoolerHarness {
  param(
    [string] $Purpose,
    [scriptblock] $Body,
    [string] $ResultPath
  )
  if ([string]::IsNullOrWhiteSpace($ResultPath)) {
    throw "ResultPath is required for standalone windows-dev-pooler harness calls."
  }
  $startedAt = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ss.fffZ")
  $localAppData = [Environment]::GetFolderPath([Environment+SpecialFolder]::LocalApplicationData)
  $runId = (Get-Date).ToUniversalTime().ToString("yyyyMMddTHHmmssZ") + "-" + [Guid]::NewGuid().ToString("N").Substring(0, 12)
  $runDir = Join-Path (Join-Path $localAppData "PDO\pdo-test-runs") $runId
  $selection = "harness:$Purpose"
  $databaseName = Get-PdoSupabaseTestDatabaseName -Purpose $Purpose
  $envNames = @("PDO_TEST_DATABASE_LANE", "PDO_TEST_RUN_DIR", "PDO_TEST_RUN_ID", "PDO_TEST_DATABASE_URL", "PDO_TASKER_EVIDENCE_DIR")
  $previousEnv = @{}
  foreach ($name in $envNames) {
    $previousEnv[$name] = [Environment]::GetEnvironmentVariable($name, "Process")
  }
  $liveLockStream = $null
  $created = $false
  $failure = $null
  $failureStage = $null
  $bodyCompleted = $false
  $stage = "validation"
  $result = [ordered]@{
    schema_version = "pdo.harness-result.v1"
    run_id = $runId
    purpose = $Purpose
    lane = "windows-dev-pooler"
    database_name = $databaseName
    selection = $selection
    phase = "database"
    stage = $stage
    outcome = "failed"
    primary_failure = $null
    database_outcome = [ordered]@{ state = $null; terminal = $false; source = "verify-run" }
    role_outcome = $null
    cleanup = [ordered]@{ attempted = $false; database_state = $null; role_state = $null; secondary_failure = $null }
    receipt_path = (Join-Path $runDir "receipt.json")
    receipt_sha256_after_terminal = $null
    body_completed = $false
    body_stdout_captured = $false
    created = $false
    started_at = $startedAt
    finished_at = $null
    run_dir = $runDir
    result_path = [IO.Path]::GetFullPath($ResultPath)
  }
  if ([Environment]::GetEnvironmentVariable("PDO_TEST_RUN_DIR", "Process") -or
      [Environment]::GetEnvironmentVariable("PDO_TEST_RUN_ID", "Process")) {
    $failure = [pscustomobject]@{ Exception = [System.InvalidOperationException]::new("standalone windows-dev-pooler lane refuses ambient run context") }
    $primaryFailure = Get-PdoSafeFailure -ErrorRecord $failure -Stage "validation"
    $result["primary_failure"] = $primaryFailure
    $result["stage"] = "validation"
    $result["outcome"] = "failed"
    $result["finished_at"] = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ss.fffZ")
    Write-PdoHarnessResult -ResultPath $ResultPath -Result $result
    throw (Invoke-PdoRedactText -Text ("PDO harness database phase failed at validation: " + (Get-PdoFailureReasonText $primaryFailure)))
  }
  try {
    $null = New-Item -ItemType Directory -Force -Path $runDir
    $liveLockPath = Join-Path $runDir "live.lock"
    $liveLockStream = [IO.File]::Open(
      $liveLockPath,
      [IO.FileMode]::OpenOrCreate,
      [IO.FileAccess]::ReadWrite,
      [IO.FileShare]::None
    )
    $liveLockStream.SetLength(1)
    $liveLockStream.WriteByte(0)
    $liveLockStream.Flush()
    $env:PDO_TEST_DATABASE_LANE = "windows-dev-pooler"
    $env:PDO_TEST_RUN_DIR = $runDir
    $env:PDO_TEST_RUN_ID = $runId
    if ($Purpose -eq "tasker") {
      $env:PDO_TASKER_EVIDENCE_DIR = Join-Path $runDir "tasker-evidence"
    }
    $stage = "init"
    $null = Invoke-PdoTestRunReceiptHelper -Arguments @(
      "init", "--run-dir", $runDir, "--run-id", $runId,
      "--lane", "windows-dev-pooler", "--selection", $selection
    )
    $stage = "validate"
    $null = Invoke-PdoLaneValidate -RunDir $runDir
    $stage = "derive"
    $testDatabaseUrl = Get-PdoSupabaseTestDatabaseUrl -DatabaseName $databaseName
    $stage = "create"
    Invoke-PdoSupabaseTestDatabaseManager -Action create -DatabaseName $databaseName -Purpose $Purpose
    $created = $true
    $result["created"] = $true
    $stage = "migrate"
    Initialize-PdoSupabaseTestDatabase -DatabaseUrl $testDatabaseUrl
    $stage = "body"
    try {
      $env:PDO_TEST_DATABASE_URL = $testDatabaseUrl
      & $Body $databaseName
      $bodyCompleted = $true
    } catch {
      $failure = $_
      $failureStage = "body"
    } finally {
      if ($null -ne $previousEnv["PDO_TEST_DATABASE_URL"]) {
        $env:PDO_TEST_DATABASE_URL = $previousEnv["PDO_TEST_DATABASE_URL"]
      } else {
        Remove-Item Env:PDO_TEST_DATABASE_URL -ErrorAction SilentlyContinue
      }
    }
  } catch {
    if ($null -eq $failure) {
      $failure = $_
      $failureStage = $stage
    }
  } finally {
    $primaryFailure = $null
    $cleanupFailure = $null
    $verifyFailure = $null
    $cleanupSecondary = $null
    $finalizationFailure = $null
    $originalFailure = $failure
    try {
      if ($created) {
        $result["cleanup"]["attempted"] = $true
        $stage = "drop"
        try {
          Invoke-PdoSupabaseTestDatabaseManager -Action drop -DatabaseName $databaseName
        } catch {
          $cleanupFailure = Get-PdoSafeFailure -ErrorRecord $_ -Stage "drop"
        }
      }
      $stage = "verify"
      $verifyCapture = $null
      try {
        $verifyCapture = Invoke-PdoReceiptHelperProcess -Arguments @("verify-run", "--run-dir", $runDir)
        $verifyOutcome = Get-PdoDatabaseOutcomeFromVerify -Capture $verifyCapture -DatabaseName $databaseName
        $result["database_outcome"] = $verifyOutcome
        if (-not $verifyOutcome["terminal"] -and $null -eq $cleanupFailure) {
          $verifyFailure = [ordered]@{
            stage = "verify"
            error_type = "ReceiptError"
            return_code = $null
            reason = (Invoke-PdoRedactText -Text "database receipt is not terminal after cleanup")
          }
        }
      } catch {
        $verifyFailure = Get-PdoSafeFailure -ErrorRecord $_ -Stage "verify"
        $result["database_outcome"] = [ordered]@{ state = $null; terminal = $false; source = "verify-run" }
      }
      $dbOutcome = $result["database_outcome"]
      if ($null -ne $originalFailure) {
        $primaryFailure = Get-PdoSafeFailure -ErrorRecord $originalFailure -Stage $(if ($failureStage) { $failureStage } else { "body" })
      }
      if ($null -eq $primaryFailure -and $null -ne $cleanupFailure) {
        $primaryFailure = $cleanupFailure
      }
      if ($null -eq $primaryFailure -and $null -ne $verifyFailure) {
        $primaryFailure = $verifyFailure
      }
      if ($null -ne $originalFailure) {
        if ($null -ne $cleanupFailure) { $cleanupSecondary = $cleanupFailure }
        elseif ($null -ne $verifyFailure) { $cleanupSecondary = $verifyFailure }
      }
      $result["cleanup"]["database_state"] = $dbOutcome["state"]
      $result["cleanup"]["secondary_failure"] = $cleanupSecondary
      $result["primary_failure"] = $primaryFailure
      $result["body_completed"] = $bodyCompleted
      $result["stage"] = if ($primaryFailure) { $primaryFailure["stage"] } else { "complete" }
      $result["outcome"] = if ($null -eq $primaryFailure -and $dbOutcome["terminal"] -eq $true) { "complete" } else { "failed" }
      if ($dbOutcome["terminal"] -eq $true) {
        $result["receipt_sha256_after_terminal"] = Get-PdoReceiptDigest -RunDir $runDir
      }
      $result["finished_at"] = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ss.fffZ")
      Write-PdoHarnessResult -ResultPath $ResultPath -Result $result
    } catch {
      $finalizationFailure = Get-PdoSafeFailure -ErrorRecord $_ -Stage "result"
      if ($null -eq $primaryFailure) {
        $primaryFailure = $finalizationFailure
        $result["primary_failure"] = $primaryFailure
        $result["stage"] = "result"
      } elseif ($null -ne $originalFailure -and $null -eq $cleanupSecondary) {
        $cleanupSecondary = $finalizationFailure
        $result["cleanup"]["secondary_failure"] = $cleanupSecondary
      }
      $result["outcome"] = "failed"
      $result["finished_at"] = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ss.fffZ")
    } finally {
      $disposeFailure = $null
      try {
        if ($liveLockStream) {
          try {
            $liveLockStream.Dispose()
          } catch {
            $disposeFailure = $_
          } finally {
            $liveLockStream = $null
          }
        }
      } finally {
        foreach ($name in $envNames) {
          $value = $previousEnv[$name]
          if ($null -ne $value) {
            [Environment]::SetEnvironmentVariable($name, $value, "Process")
          } else {
            Remove-Item "Env:$name" -ErrorAction SilentlyContinue
          }
        }
      }
      if ($null -ne $disposeFailure) {
        $disposeInfo = Get-PdoSafeFailure -ErrorRecord $disposeFailure -Stage "lock_dispose"
        if ($null -eq $primaryFailure) {
          $primaryFailure = $disposeInfo
          $result["primary_failure"] = $primaryFailure
          $result["stage"] = "lock_dispose"
        } elseif ($null -ne $originalFailure -and $null -eq $cleanupSecondary) {
          $cleanupSecondary = $disposeInfo
          $result["cleanup"]["secondary_failure"] = $cleanupSecondary
        }
        $result["outcome"] = "failed"
        $result["finished_at"] = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ss.fffZ")
      }
    }
  }
  if ($result["outcome"] -ne "complete") {
    $failureInfo = $result["primary_failure"]
    $failureStage = if ($failureInfo) { $failureInfo["stage"] } else { $result["stage"] }
    $failureReason = if ($failureInfo) { Get-PdoFailureReasonText $failureInfo } else { "database receipt is not terminal" }
    throw (Invoke-PdoRedactText -Text ("PDO harness database phase failed at $failureStage`: " + $failureReason))
  }
}

function Invoke-WithPdoSupabaseTestDatabase {
  param(
    [string] $Purpose = "api",

    [Parameter(Mandatory = $true)]
    [scriptblock] $Body,

    [Alias("TestDatabaseLane")]
    [ValidateSet("direct", "windows-dev-pooler")]
    [string] $HarnessDatabaseLane = "direct",

    [string] $ResultPath = ""
  )

  $explicitLane = $PSBoundParameters.ContainsKey("HarnessDatabaseLane")
  if ($explicitLane -and $HarnessDatabaseLane -eq "windows-dev-pooler") {
    Invoke-PdoWindowsPoolerHarness -Purpose $Purpose -Body $Body -ResultPath $ResultPath
    return
  }
  if ($explicitLane -and $HarnessDatabaseLane -eq "direct") {
    Invoke-PdoExplicitDirectHarness -Purpose $Purpose -Body $Body -ResultPath $ResultPath
    return
  }

  $databaseName = Get-PdoSupabaseTestDatabaseName -Purpose $Purpose
  $previousTestDatabaseUrl = [Environment]::GetEnvironmentVariable("PDO_TEST_DATABASE_URL", "Process")
  $created = $false
  $failure = $null

  try {
    $testDatabaseUrl = Get-PdoSupabaseTestDatabaseUrl -DatabaseName $databaseName
    Invoke-PdoSupabaseTestDatabaseManager -Action create -DatabaseName $databaseName
    $created = $true
    $env:PDO_TEST_DATABASE_URL = $testDatabaseUrl
    Initialize-PdoSupabaseTestDatabase -DatabaseUrl $testDatabaseUrl
    & $Body $databaseName
  } catch {
    $failure = $_
  } finally {
    if ($created) {
      try {
        Invoke-PdoSupabaseTestDatabaseManager -Action drop -DatabaseName $databaseName
      } catch {
        if ($null -eq $failure) {
          $failure = $_
        } else {
          Write-Warning "Test execution failed and cleanup also failed for $databaseName."
        }
      }
    }

    if ($null -ne $previousTestDatabaseUrl) {
      $env:PDO_TEST_DATABASE_URL = $previousTestDatabaseUrl
    } else {
      Remove-Item Env:PDO_TEST_DATABASE_URL -ErrorAction SilentlyContinue
    }
  }

  if ($null -ne $failure) {
    $safe = Get-PdoSafeFailure -ErrorRecord $failure -Stage "legacy"
    throw (Invoke-PdoRedactText -Text ("PDO Supabase test database lane failed: " + (Get-PdoFailureReasonText $safe)))
  }
}
