param(
  [ValidateSet("full", "cloud-authority", "cloud-authority-boundary", "project-authorization", "auth-fixtures", "endpoint-contracts", "project-files", "database-contract", "room-status", "room-attachment", "active-context", "default-project-removal", "host-folder-picker", "vertical-slice", "backend-trust", "project-workspace", "repository-inspector", "image-dock", "session-chats", "director-namespace", "provider-connections", "provider-foundation", "provider-regressions", "provider-packaging", "provider-process", "provider-subscription-security", "provider-runtime", "provider-system", "voice-system", "local-runtime-store", "local-runtime-api", "local-runtime-gateway", "local-runtime-system", "windows-dev-db-gate")]
  [string] $Profile = "full",
  [ValidateSet("direct", "windows-dev-pooler")]
  [string] $TestDatabaseLane = "direct",
  [switch] $ValidateLaneOnly,
  [string] $RecoverReceipt = ""
)

$ErrorActionPreference = "Stop"
$RepoRoot = Resolve-Path (Join-Path $PSScriptRoot "..\..")
. (Join-Path $PSScriptRoot "pdo-windows-dev-pytest.ps1")
$script:WindowsDevPytestStarted = $false
$script:WindowsDevPytestFinished = $false
$script:WindowsDevPytestExitCode = $null
if ($TestDatabaseLane -eq "windows-dev-pooler" -and @($args).Count -gt 0) {
  throw "The Windows Dev lane does not accept extra command-line arguments."
}
if ($Profile -ne "local-runtime-system" -or $TestDatabaseLane -eq "windows-dev-pooler") {
  . (Join-Path $PSScriptRoot "api-uv-env.ps1")
}
. (Join-Path $PSScriptRoot "supabase-test-database.ps1")

if ($TestDatabaseLane -eq "windows-dev-pooler" -and $Profile -eq "local-runtime-system") {
  throw "windows-dev-pooler lane cannot be combined with local-runtime-system profile."
}

if ($RecoverReceipt) {
  if ($TestDatabaseLane -ne "windows-dev-pooler") {
    throw "RecoverReceipt requires -TestDatabaseLane windows-dev-pooler."
  }
  $previousLane = [Environment]::GetEnvironmentVariable("PDO_TEST_DATABASE_LANE", "Process")
  $recoveryExit = 1
  try {
    $env:PDO_TEST_DATABASE_LANE = "windows-dev-pooler"
    $recoveryOutput = Invoke-PdoTestRunReceiptHelper -Arguments @("recover", "--receipt", $RecoverReceipt)
    $recoveryExit = $LASTEXITCODE
    if ($recoveryExit -ne 0) {
      $recoveryExit = 1
    }
  } catch {
    $recoveryExit = 1
  } finally {
    if ($null -ne $previousLane) {
      $env:PDO_TEST_DATABASE_LANE = $previousLane
    } else {
      Remove-Item Env:PDO_TEST_DATABASE_LANE -ErrorAction SilentlyContinue
    }
  }
  exit $recoveryExit
}

if ($Profile -eq "local-runtime-system") {
  $LocalRuntimeSystemLocalAppData = [Environment]::GetFolderPath(
    [Environment+SpecialFolder]::LocalApplicationData
  )
  $LocalRuntimeSystemUserProfile = [Environment]::GetFolderPath(
    [Environment+SpecialFolder]::UserProfile
  )
  $LocalRuntimeSystemRoamingAppData = [Environment]::GetFolderPath(
    [Environment+SpecialFolder]::ApplicationData
  )
  $LocalRuntimeSystemWindowsRoot = [Environment]::GetFolderPath(
    [Environment+SpecialFolder]::Windows
  )
  $LocalRuntimeSystemTempRoot = [IO.Path]::GetFullPath(
    [IO.Path]::GetTempPath()
  ).TrimEnd([IO.Path]::DirectorySeparatorChar)
  foreach ($knownFolder in @(
    $LocalRuntimeSystemLocalAppData,
    $LocalRuntimeSystemUserProfile,
    $LocalRuntimeSystemRoamingAppData,
    $LocalRuntimeSystemWindowsRoot,
    $LocalRuntimeSystemTempRoot
  )) {
    if ([string]::IsNullOrWhiteSpace($knownFolder)) {
      throw "local_runtime_system_known_folder_unavailable"
    }
  }

  $LocalRuntimeSystemApiRoot = Join-Path $RepoRoot "services\api"
  $LocalRuntimeSystemApiEnvironmentRoot = Join-Path `
    $LocalRuntimeSystemLocalAppData `
    "uv\envs\pdo-services-api"
  $LocalRuntimeSystemApiPython = Join-Path `
    $LocalRuntimeSystemApiEnvironmentRoot `
    "Scripts\python.exe"
  $LocalRuntimeSystemSupabaseManagerScript = Join-Path `
    $LocalRuntimeSystemApiRoot `
    "scripts\supabase_test_database.py"
  foreach ($authority in @(
    $LocalRuntimeSystemApiEnvironmentRoot,
    $LocalRuntimeSystemApiPython,
    $LocalRuntimeSystemSupabaseManagerScript
  )) {
    if (-not (Test-Path -LiteralPath $authority)) {
      throw "local_runtime_system_python_authority_missing"
    }
  }
  $resolvedApiEnvironmentRoot = [IO.Path]::GetFullPath(
    (Resolve-Path -LiteralPath $LocalRuntimeSystemApiEnvironmentRoot).Path
  ).TrimEnd([IO.Path]::DirectorySeparatorChar)
  $resolvedApiPython = [IO.Path]::GetFullPath(
    (Resolve-Path -LiteralPath $LocalRuntimeSystemApiPython).Path
  )
  $apiPythonItem = Get-Item -LiteralPath $LocalRuntimeSystemApiPython -Force
  $managerItem = Get-Item -LiteralPath $LocalRuntimeSystemSupabaseManagerScript -Force
  if (
    $resolvedApiEnvironmentRoot -ne `
      [IO.Path]::GetFullPath($LocalRuntimeSystemApiEnvironmentRoot).TrimEnd(
        [IO.Path]::DirectorySeparatorChar
      ) `
    -or $resolvedApiPython -ne [IO.Path]::GetFullPath($LocalRuntimeSystemApiPython) `
    -or [IO.Path]::GetDirectoryName([IO.Path]::GetDirectoryName($resolvedApiPython)) -ne `
      $resolvedApiEnvironmentRoot `
    -or ($apiPythonItem.Attributes -band [IO.FileAttributes]::ReparsePoint) `
    -or $managerItem.PSIsContainer `
    -or ($managerItem.Attributes -band [IO.FileAttributes]::ReparsePoint) `
    -or [IO.Path]::GetFullPath($managerItem.FullName) -ne `
      [IO.Path]::GetFullPath($LocalRuntimeSystemSupabaseManagerScript)
  ) {
    throw "local_runtime_system_python_authority_invalid"
  }
  $LocalRuntimeSystemApiPython = $resolvedApiPython
  $LocalRuntimeSystemApiEnvironmentRoot = $resolvedApiEnvironmentRoot
  $LocalRuntimeSystemHome = $null
  $LocalRuntimeSystemLogs = [System.Collections.Generic.List[string]]::new()
  $LocalRuntimeSystemSentinels = `
    [System.Collections.Generic.HashSet[string]]::new([StringComparer]::Ordinal)
  $LocalRuntimeSystemSupabaseDirectUrl = $null

  function Set-ExactLocalRuntimeSystemEnvironmentVariable {
    param(
      [Parameter(Mandatory = $true)][string] $Name,
      [AllowNull()][string] $Value
    )

    if ($null -eq $Value -or $Value.Length -gt 0) {
      [Environment]::SetEnvironmentVariable($Name, $Value, "Process")
      return
    }
    $nativeType = [System.Environment].Assembly.GetType(
      "Microsoft.Win32.Win32Native",
      $false
    )
    if ($null -eq $nativeType) {
      throw "local_runtime_system_empty_restore_unavailable"
    }
    $nativeSetter = $nativeType.GetMethod(
      "SetEnvironmentVariable",
      [Reflection.BindingFlags]"NonPublic,Public,Static",
      $null,
      [Type[]]@([string], [string]),
      $null
    )
    if (
      $null -eq $nativeSetter `
      -or -not [bool]$nativeSetter.Invoke($null, [object[]]@($Name, ""))
    ) {
      throw "local_runtime_system_empty_restore_failed"
    }
    $current = [Environment]::GetEnvironmentVariables("Process")
    if (-not $current.Contains($Name) -or [string]$current[$Name] -cne "") {
      throw "local_runtime_system_empty_restore_failed"
    }
  }

  function Invoke-WithLocalRuntimeSystemEnvironment {
    param(
      [Parameter(Mandatory = $true)][hashtable] $Values,
      [Parameter(Mandatory = $true)][scriptblock] $Body
    )

    $allowed = [System.Collections.Generic.HashSet[string]]::new(
      [StringComparer]::Ordinal
    )
    foreach ($name in @(
      "PDO_TEST_DATABASE_ADMIN_URL",
      "PDO_DATABASE_URL",
      "PDO_MIGRATION_DATABASE_URL",
      "PDO_TEST_DATABASE_URL"
    )) {
      $null = $allowed.Add($name)
    }
    foreach ($name in $Values.Keys) {
      if (-not $allowed.Contains([string]$name)) {
        throw "local_runtime_system_environment_override_rejected"
      }
    }
    $fixed = [ordered]@{
      SystemRoot = $LocalRuntimeSystemWindowsRoot
      WINDIR = $LocalRuntimeSystemWindowsRoot
      USERPROFILE = $LocalRuntimeSystemUserProfile
      LOCALAPPDATA = $LocalRuntimeSystemLocalAppData
      APPDATA = $LocalRuntimeSystemRoamingAppData
      TEMP = $LocalRuntimeSystemTempRoot
      TMP = $LocalRuntimeSystemTempRoot
      PYTHONNOUSERSITE = "1"
      PYTHONDONTWRITEBYTECODE = "1"
      PYTHONUTF8 = "1"
      PYTHONIOENCODING = "utf-8"
    }
    $snapshot = [System.Collections.Generic.Dictionary[string, string]]::new(
      [StringComparer]::OrdinalIgnoreCase
    )
    foreach ($entry in [Environment]::GetEnvironmentVariables("Process").GetEnumerator()) {
      $snapshot.Add([string]$entry.Key, [string]$entry.Value)
    }
    try {
      foreach ($entry in [Environment]::GetEnvironmentVariables("Process").GetEnumerator()) {
        [Environment]::SetEnvironmentVariable([string]$entry.Key, $null, "Process")
      }
      foreach ($name in $fixed.Keys) {
        [Environment]::SetEnvironmentVariable($name, [string]$fixed[$name], "Process")
      }
      foreach ($name in $Values.Keys) {
        if ($null -ne $Values[$name]) {
          [Environment]::SetEnvironmentVariable(
            [string]$name,
            [string]$Values[$name],
            "Process"
          )
        }
      }
      & $Body
    } finally {
      foreach ($entry in [Environment]::GetEnvironmentVariables("Process").GetEnumerator()) {
        [Environment]::SetEnvironmentVariable([string]$entry.Key, $null, "Process")
      }
      foreach ($name in $snapshot.Keys) {
        Set-ExactLocalRuntimeSystemEnvironmentVariable `
          -Name $name `
          -Value $snapshot[$name]
      }
      $restored = [System.Collections.Generic.Dictionary[string, string]]::new(
        [StringComparer]::OrdinalIgnoreCase
      )
      foreach ($entry in [Environment]::GetEnvironmentVariables("Process").GetEnumerator()) {
        $restored.Add([string]$entry.Key, [string]$entry.Value)
      }
      if ($restored.Count -ne $snapshot.Count) {
        throw "local_runtime_system_environment_restore_failed"
      }
      foreach ($name in $snapshot.Keys) {
        if (
          -not $restored.ContainsKey($name) `
          -or -not [string]::Equals(
            $restored[$name],
            $snapshot[$name],
            [StringComparison]::Ordinal
          )
        ) {
          throw "local_runtime_system_environment_restore_failed"
        }
      }
    }
  }

  function New-LocalRuntimeSystemHome {
    $candidate = Join-Path $LocalRuntimeSystemTempRoot `
      ("pdo-local-runtime-system-" + [Guid]::NewGuid().ToString("N"))
    New-Item -Path $candidate -ItemType Directory -ErrorAction Stop | Out-Null
    $item = Get-Item -LiteralPath $candidate -Force
    $resolved = [IO.Path]::GetFullPath((Resolve-Path -LiteralPath $candidate).Path)
    if (
      -not $item.PSIsContainer `
      -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) `
      -or [IO.Path]::GetDirectoryName($resolved) -ne $LocalRuntimeSystemTempRoot `
      -or [IO.Path]::GetFileName($resolved) -notmatch `
        "^pdo-local-runtime-system-[a-f0-9]{32}$"
    ) {
      throw "local_runtime_system_home_invalid"
    }
    return $resolved
  }

  function New-LocalRuntimeSystemOutputPaths {
    param([Parameter(Mandatory = $true)][string] $Category)

    if ($Category -notmatch "^[a-z][a-z0-9-]{0,31}$") {
      throw "local_runtime_system_log_category_invalid"
    }
    $nonce = [Guid]::NewGuid().ToString("N")
    $stdout = Join-Path $LocalRuntimeSystemHome "$Category-$nonce.stdout.log"
    $stderr = Join-Path $LocalRuntimeSystemHome "$Category-$nonce.stderr.log"
    $LocalRuntimeSystemLogs.Add($stdout)
    $LocalRuntimeSystemLogs.Add($stderr)
    return [pscustomobject]@{ StdoutPath = $stdout; StderrPath = $stderr }
  }

  function Add-LocalRuntimeSystemSentinel {
    param([AllowNull()][string] $Value)

    if ([string]::IsNullOrWhiteSpace($Value)) {
      return
    }
    $null = $LocalRuntimeSystemSentinels.Add($Value)
    try {
      $uri = [Uri]$Value
      if (-not [string]::IsNullOrWhiteSpace($uri.UserInfo)) {
        foreach ($part in $uri.UserInfo.Split(":", 2)) {
          if (-not [string]::IsNullOrWhiteSpace($part)) {
            $null = $LocalRuntimeSystemSentinels.Add(
              [Uri]::UnescapeDataString($part)
            )
          }
        }
      }
    } catch {
      $null = $_
    }
  }

  function Assert-LocalRuntimeSystemLogsSafe {
    $totalBytes = [int64]0
    foreach ($logPath in $LocalRuntimeSystemLogs) {
      if (-not (Test-Path -LiteralPath $logPath -PathType Leaf)) {
        continue
      }
      $item = Get-Item -LiteralPath $logPath -Force
      if (
        $item.DirectoryName -ne $LocalRuntimeSystemHome `
        -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) `
        -or $item.Length -gt 16MB
      ) {
        throw "local_runtime_system_log_invalid"
      }
      $totalBytes += $item.Length
      if ($totalBytes -gt 64MB) {
        throw "local_runtime_system_logs_too_large"
      }
      $content = Get-Content -LiteralPath $logPath -Raw
      foreach ($sentinel in $LocalRuntimeSystemSentinels) {
        if ($content.Contains($sentinel)) {
          throw "local_runtime_system_log_secret_detected"
        }
      }
      if (
        $content -match "(?i)postgres(?:ql)?://" `
        -or $content -match "(?i)authorization:\\s*bearer"
      ) {
        throw "local_runtime_system_log_authority_detected"
      }
    }
  }

  function Remove-LocalRuntimeSystemHome {
    if ($null -eq $LocalRuntimeSystemHome) {
      return
    }
    $item = Get-Item -LiteralPath $LocalRuntimeSystemHome -Force
    $resolved = [IO.Path]::GetFullPath(
      (Resolve-Path -LiteralPath $LocalRuntimeSystemHome).Path
    )
    if (
      -not $item.PSIsContainer `
      -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) `
      -or [IO.Path]::GetDirectoryName($resolved) -ne $LocalRuntimeSystemTempRoot `
      -or [IO.Path]::GetFileName($resolved) -notmatch `
        "^pdo-local-runtime-system-[a-f0-9]{32}$"
    ) {
      throw "local_runtime_system_home_cleanup_refused"
    }
    Remove-Item -LiteralPath $resolved -Recurse -Force -ErrorAction Stop
  }

  $localRuntimeSystemAuthoritySource = @'
import importlib
import importlib.util
import sys
from pathlib import Path

expected_executable, expected_environment, expected_api_root, expected_manager = sys.argv[1:]
executable = Path(sys.executable).resolve(strict=True)
environment = Path(expected_environment).resolve(strict=True)
api_root = Path(expected_api_root).resolve(strict=True)
manager = Path(expected_manager).resolve(strict=True)
if executable != Path(expected_executable).resolve(strict=True):
    raise RuntimeError("API executable authority mismatch")
if Path(sys.prefix).resolve(strict=True) != environment:
    raise RuntimeError("API environment authority mismatch")
if manager != api_root / "scripts" / "supabase_test_database.py":
    raise RuntimeError("Supabase manager authority mismatch")
app_spec = importlib.util.find_spec("app")
if app_spec is None or app_spec.origin is None:
    raise RuntimeError("API package authority missing")
app_root = api_root / "app"
locations = tuple(
    Path(location).resolve(strict=True)
    for location in (app_spec.submodule_search_locations or ())
)
if Path(app_spec.origin).resolve(strict=True) != app_root / "__init__.py":
    raise RuntimeError("API package authority mismatch")
if locations != (app_root,):
    raise RuntimeError("API package search authority mismatch")
for name in ("alembic", "pytest"):
    module = importlib.import_module(name)
    origin = Path(module.__file__).resolve(strict=True)
    if environment not in origin.parents:
        raise RuntimeError(f"{name} authority mismatch")
print("local_runtime_system_authority_ok")
'@
  $localRuntimeSystemAuthorityEncoded = [Convert]::ToBase64String(
    [Text.Encoding]::UTF8.GetBytes($localRuntimeSystemAuthoritySource)
  )
  $localRuntimeSystemAuthorityCode = `
    "__import__('builtins').exec(__import__('base64').b64decode('$localRuntimeSystemAuthorityEncoded'))"

  function Invoke-LocalRuntimeSystemAuthoritySmoke {
    $authorityOutputs = New-LocalRuntimeSystemOutputPaths -Category "authority"
    $managerHelpOutputs = New-LocalRuntimeSystemOutputPaths -Category "manager-help"
    $alembicHelpOutputs = New-LocalRuntimeSystemOutputPaths -Category "alembic-help"
    $pytestHelpOutputs = New-LocalRuntimeSystemOutputPaths -Category "pytest-help"
    $null = Invoke-WithLocalRuntimeSystemEnvironment -Values @{} -Body {
      Push-Location $LocalRuntimeSystemApiRoot
      try {
        & $LocalRuntimeSystemApiPython -c $localRuntimeSystemAuthorityCode `
          $LocalRuntimeSystemApiPython `
          $LocalRuntimeSystemApiEnvironmentRoot `
          $LocalRuntimeSystemApiRoot `
          $LocalRuntimeSystemSupabaseManagerScript `
          1> $authorityOutputs.StdoutPath `
          2> $authorityOutputs.StderrPath
        if (
          $LASTEXITCODE -ne 0 `
          -or (Get-Content -LiteralPath $authorityOutputs.StdoutPath -Raw).Trim() -cne `
            "local_runtime_system_authority_ok"
        ) {
          throw "local_runtime_system_authority_smoke_failed"
        }
        & $LocalRuntimeSystemApiPython $LocalRuntimeSystemSupabaseManagerScript --help `
          1> $managerHelpOutputs.StdoutPath `
          2> $managerHelpOutputs.StderrPath
        if ($LASTEXITCODE -ne 0) {
          throw "local_runtime_system_manager_help_failed"
        }
        & $LocalRuntimeSystemApiPython -m alembic --help `
          1> $alembicHelpOutputs.StdoutPath `
          2> $alembicHelpOutputs.StderrPath
        if ($LASTEXITCODE -ne 0) {
          throw "local_runtime_system_alembic_help_failed"
        }
        & $LocalRuntimeSystemApiPython -m pytest --version `
          1> $pytestHelpOutputs.StdoutPath `
          2> $pytestHelpOutputs.StderrPath
        if ($LASTEXITCODE -ne 0) {
          throw "local_runtime_system_pytest_help_failed"
        }
      } finally {
        Pop-Location
      }
    }
  }

  function Invoke-PdoSupabaseTestDatabaseManager {
    param(
      [Parameter(Mandatory = $true)]
      [ValidateSet("create", "drop")]
      [string] $Action,
      [Parameter(Mandatory = $true)][string] $DatabaseName
    )

    $outputs = New-LocalRuntimeSystemOutputPaths -Category "database-$Action"
    $null = Invoke-WithLocalRuntimeSystemEnvironment `
      -Values @{
        PDO_TEST_DATABASE_ADMIN_URL = $LocalRuntimeSystemSupabaseDirectUrl
        PDO_DATABASE_URL = $null
        PDO_MIGRATION_DATABASE_URL = $null
        PDO_TEST_DATABASE_URL = $null
      } `
      -Body {
        Push-Location $LocalRuntimeSystemApiRoot
        try {
          & $LocalRuntimeSystemApiPython `
            $LocalRuntimeSystemSupabaseManagerScript `
            $Action `
            --database-name $DatabaseName `
            1> $outputs.StdoutPath `
            2> $outputs.StderrPath
          if ($LASTEXITCODE -ne 0) {
            throw "local_runtime_system_database_manager_failed"
          }
        } finally {
          Pop-Location
        }
      }
  }

  function Initialize-PdoSupabaseTestDatabase {
    param([Parameter(Mandatory = $true)][string] $DatabaseUrl)

    $outputs = New-LocalRuntimeSystemOutputPaths -Category "migration"
    $null = Invoke-WithLocalRuntimeSystemEnvironment `
      -Values @{
        PDO_TEST_DATABASE_ADMIN_URL = $null
        PDO_DATABASE_URL = $DatabaseUrl
        PDO_MIGRATION_DATABASE_URL = $DatabaseUrl
        PDO_TEST_DATABASE_URL = $DatabaseUrl
      } `
      -Body {
        Push-Location $LocalRuntimeSystemApiRoot
        try {
          & $LocalRuntimeSystemApiPython -m alembic upgrade head `
            1> $outputs.StdoutPath `
            2> $outputs.StderrPath
          if ($LASTEXITCODE -ne 0) {
            throw "local_runtime_system_migration_failed"
          }
        } finally {
          Pop-Location
        }
      }
  }
}

$pytestArguments = @(switch ($Profile) {
  "cloud-authority" {
    @(
      "-q",
      "tests/test_cloud_project_creation.py",
      "tests/test_workspace_operator_authz.py",
      "tests/test_model_provider_operator_authz.py",
      "tests/test_auth_routes.py",
      "tests/test_single_owner_auth.py",
      "tests/test_endpoint_contract_registry.py"
    )
  }
  "cloud-authority-boundary" {
    @(
      "-q",
      "tests/test_terminal_human_lanes_authz.py",
      "tests/test_project_workspace.py",
      "tests/test_project_workspace_mutations.py",
      "tests/test_project_workspace_project_scope.py",
      "tests/test_project_workspace_watch.py",
      "tests/test_local_environment_routes.py",
      "tests/test_image_dock_routes.py",
      "tests/test_organization_voice_profiles_api.py",
      "tests/test_thread_browser_view.py",
      "tests/test_auth_session_tenancy.py",
      "tests/test_chat_primary_file_authorization.py",
      "tests/test_platform_api.py",
      "tests/test_model_providers_api.py"
    )
  }
  "project-authorization" {
    @(
      "-q",
      "tests/test_project_write_role_gate.py",
      "tests/test_auth_session_tenancy.py",
      "tests/test_project_issues.py"
    )
  }
  "auth-fixtures" {
    @(
      "-q",
      "tests/test_home_start_api.py",
      "tests/test_session_chats_routes.py",
      "tests/test_account_invitations.py"
    )
  }
  "endpoint-contracts" {
    @("-q", "tests/test_endpoint_contract_registry.py", "tests/test_observability_contract.py")
  }
  "project-files" {
    @(
      "-q",
      "tests/test_library_asset_content.py",
      "tests/test_library_upload_routes.py",
      "tests/test_library_project_scope.py",
      "tests/test_library_knowledge_base_boundary.py"
    )
  }
  "database-contract" {
    @("-q", "tests/test_supabase_test_database_script.py", "tests/test_postgres_support.py")
  }
  "windows-dev-db-gate" {
    @(
      "-q",
      "tests/test_database_runtime.py::test_sqlalchemy_stores_use_observable_database_engine_factory",
      "tests/test_database_runtime.py::test_alembic_recovers_initial_eof_and_runs_database_work_once",
      "tests/test_human_owner_credential_recovery.py",
      "tests/test_postgres_only_persistence_contract.py::test_product_store_factories_are_postgres_only",
      "tests/test_chat_submission_receipts.py::ReceiptPostgresTests::test_00_migration_populated_integer_max_and_restrictive_high_water",
      "tests/test_runtime_selected_chat_postgres.py::RuntimeSelectedChatPostgresTests::test_unique_main_backfill_and_unresolved_null",
      "tests/test_voice_profiles_migration_contract.py::test_voice_migration_rehearses_upgrade_downgrade_reupgrade_without_legacy_rewrite",
      "tests/test_supabase_test_database_script.py",
      "tests/test_postgres_support.py",
      "tests/test_windows_dev_test_lane.py"
    )
  }
  "room-status" {
    @(
      "-q",
      "tests/test_room_status_websocket_scope.py",
      "tests/test_agent_room_socket.py",
      "tests/test_wrapper_acp_queue.py",
      "tests/test_wrapper_api_scope.py"
    )
  }
  "room-attachment" {
    @(
      "-q",
      "tests/test_home_start_api.py::test_project_scoped_repository_attach_is_idempotent_and_listed"
    )
  }
  "active-context" {
    @(
      "-q",
      "tests/test_auth_routes.py",
      "tests/test_postgres_support.py::test_active_context_migration_downgrade_preserves_project_room_pdo_and_agent_data"
    )
  }
  "default-project-removal" {
    @(
      "-q",
      "tests/test_auth_routes.py",
      "tests/test_single_owner_auth.py",
      "tests/test_identity_foundation_db.py",
      "tests/test_postgres_support.py",
      "tests/test_auth_unification.py::test_local_session_mints_owner_session_idempotently",
      "tests/test_oauth_s1.py::test_verified_unknown_email_signs_up_with_personal_organization",
      "tests/test_project_session_scope.py::test_new_conversation_requires_an_explicit_project_even_after_an_existing_room",
      "tests/test_project_session_scope.py::test_conversation_moves_between_explicit_projects_and_rejects_null",
      "tests/test_project_session_scope.py::test_disabled_project_membership_cannot_create_a_room",
      "tests/test_project_session_scope.py::test_project_can_be_renamed_and_empty_legacy_default_deleted",
      "tests/test_home_start_api.py::test_register_local_repository_and_open_repository_bound_room",
      "tests/test_human_owner_credential_recovery.py::test_application_verification_adapter_never_bootstraps_context",
      "tests/test_retire_default_project.py"
    )
  }
  "host-folder-picker" {
    @(
      "-q",
      "tests/test_host_folder_picker.py",
      "tests/test_image_dock_routes.py"
    )
  }
  "vertical-slice" {
    @(
      "-q",
      "tests/test_pdo_project_agent_vertical_slice.py",
      "tests/test_home_start_api.py::test_project_scoped_repository_attach_is_idempotent_and_listed",
      "tests/test_pdo_repository.py",
      "tests/test_agent_definitions_routes.py",
      "tests/test_agent_definitions_store.py"
    )
  }
  "backend-trust" {
    @(
      "-q",
      "tests/test_runtime_invocation_options.py",
      "tests/test_home_start_api.py::test_project_initialize_reconciles_repository_agents_into_postgres",
      "tests/test_agent_definitions_store.py::test_reconcile_removes_index_rows_absent_from_repository_authority"
      "tests/test_project_session_scope.py::test_repository_attachment_cannot_move_across_project_boundary"
      "tests/test_agent_definitions_store.py::test_create_retry_adopts_bundle_after_database_commit_failure"
      "tests/test_home_start_api.py::test_project_create_retry_reuses_pdo_after_attachment_commit_failure"
      "tests/test_home_start_api.py::test_project_create_retry_reuses_committed_attachment_after_reconcile_failure"
    )
  }
  "project-workspace" {
    @(
      "-q",
      "tests/test_project_workspace.py",
      "tests/test_project_workspace_project_scope.py",
      "tests/test_project_workspace_authority.py",
      "tests/test_project_workspace_mutations.py",
      "tests/test_project_workspace_watch.py",
      "tests/test_workspace_mutations_windows.py",
      "tests/test_endpoint_contract_registry.py::test_project_workspace_mutation_surface_is_exactly_scoped_and_typed"
    )
  }
  "repository-inspector" {
    @(
      "-q",
      "tests/test_repository_inspector.py",
      "tests/test_repository_inspector_routes.py",
      "tests/test_repository_inspector_freshness.py",
      "tests/test_repository_inspector_path_safety.py",
      "tests/test_repository_inspector_cancellation.py",
      "tests/test_repository_inspector_observability.py",
      "tests/test_project_workspace_authority.py",
      "tests/test_project_workspace_watch.py",
      "tests/test_pdo_repository.py",
      "tests/test_project_workspace.py::test_canonical_workspace_reads_exact_room_attachment_without_global_root",
      "tests/test_project_workspace.py::test_explicit_root_file_reader_confines_paths",
      "tests/test_project_workspace.py::test_link_detection_handles_python_311_windows_reparse_points",
      "tests/test_project_workspace_mutations.py::test_path_validation_rejects_escape_and_internal_paths",
      "tests/test_repository_inspector_routes.py::test_repository_inspector_surface_is_exactly_scoped_and_typed"
    )
  }
  "image-dock" {
    @(
      "-q",
      "tests/test_host_folder_picker.py",
      "tests/test_image_dock_store.py",
      "tests/test_image_dock_service.py",
      "tests/test_image_dock_watch.py",
      "tests/test_image_dock_routes.py",
      "tests/test_mcp_image_dock_tools.py",
      "tests/test_mcp_right_rail_tools.py",
      "tests/test_migration_0045_contract.py",
      "tests/test_endpoint_contract_registry.py"
    )
  }
  "session-chats" {
    @(
      "-q",
      "tests/test_session_chats_routes.py",
      "tests/test_home_start_api.py::test_session_child_conversation_metadata_requires_project_editor",
      "tests/test_home_start_api.py::test_session_child_archive_obeys_shared_open_tab_invariants",
      "tests/test_home_start_api.py::test_session_child_cannot_move_out_of_its_parent_project",
      "tests/test_home_start_api.py::test_archived_conversation_cannot_materialize_an_empty_project_session",
      "tests/test_home_start_api.py::test_recent_history_lists_parent_session_not_child_as_parent",
        "tests/test_home_start_api.py::test_first_session_materialization_waits_for_chat_project_lock",
        "tests/test_home_start_api.py::test_archive_and_first_session_adoption_share_one_chat_lock",
        "tests/test_auth_routes.py",
      "tests/test_endpoint_contract_registry.py",
      "tests/test_ws_session_auth.py::test_room_ws_accepts_pdo_session",
      "tests/test_ws_session_auth.py::test_room_ws_accepts_allowed_origin"
    )
  }
  "director-namespace" {
    @(
      "-q",
      "--noconftest",
      "tests/test_director_source_custody.py",
      "tests/test_director_pdo_home.py",
      "tests/test_director_pdo_import_contract.py",
      "tests/test_director_runtime_closure_script.py"
    )
  }
  "provider-connections" {
    @(
      "-q",
      "tests/test_provider_connections_migration.py",
      "tests/test_provider_credentials.py"
    )
  }
  "provider-foundation" {
    @(
      "-q",
      "tests/test_provider_connections_migration.py",
      "tests/test_provider_credentials.py",
      "tests/test_provider_verification.py",
      "tests/test_provider_target_policies.py",
      "tests/test_service_roles.py",
      "tests/test_provider_actions.py",
      "tests/test_provider_catalog_routes.py",
      "tests/test_provider_connections_api.py",
      "tests/test_provider_target_policy_api.py",
      "tests/test_service_roles_api.py",
      "tests/test_provider_voice_convergence.py",
      "tests/test_provider_resolution.py",
      "tests/test_provider_observability.py",
      "tests/test_provider_execution_contract.py",
      "tests/test_agent_execution_contract.py",
      "tests/test_endpoint_contract_registry.py",
      "tests/test_agent_definitions_routes.py",
      "tests/test_agent_definitions_store.py",
      "tests/test_pdo_repository.py",
      "tests/test_runtime_invocation_options.py",
      "tests/test_home_start_api.py"
    )
  }
  "provider-regressions" {
    @(
      "-q",
      "tests/test_agent_definitions_routes.py::test_creation_rejects_incompatible_catalog_selection",
      "tests/test_agent_definitions_store.py::test_create_uses_repository_local_memory_even_when_object_storage_exists",
      "tests/test_home_start_api.py::test_project_scoped_repository_attach_is_idempotent_and_listed",
      "tests/test_home_start_api.py::test_invalid_existing_pdo_does_not_commit_project_binding",
      "tests/test_pdo_repository.py::test_nonempty_unrecognized_pdo_directory_fails_closed_without_data_loss"
    )
  }
  "provider-packaging" {
    @(
      "-q",
      "tests/test_provider_execution_contract.py"
    )
  }
  "provider-process" {
    @(
      "-q",
      "tests/test_provider_process.py"
    )
  }
  "provider-subscription-security" {
    @(
      "-q",
      "tests/test_subscription_runtime_security.py"
    )
  }
  "provider-runtime" {
    @(
      "-q",
      "tests/test_provider_verification.py",
      "tests/test_service_roles.py",
      "tests/test_provider_actions.py",
      "tests/test_provider_resolution.py",
      "tests/test_provider_execution_contract.py",
      "tests/test_agent_execution_contract.py",
      "tests/test_provider_protocol.py",
      "tests/test_provider_process.py",
      "tests/test_provider_chat_runner.py",
      "tests/test_provider_runtime_room_integration.py",
      "tests/test_agent_room_socket.py",
      "tests/test_runtime_invocation_options.py",
      "tests/test_runtime_invocations_api.py",
      "tests/test_runtime_observability.py",
      "tests/test_provider_observability.py",
      "tests/test_observability_contract.py"
    )
  }
  "provider-system" {
    @(
      "-q",
      "tests/test_provider_connections_migration.py",
      "tests/test_provider_credentials.py",
      "tests/test_provider_verification.py",
      "tests/test_provider_target_policies.py",
      "tests/test_service_roles.py",
      "tests/test_provider_actions.py",
      "tests/test_subscription_runtime_profiles.py",
      "tests/test_provider_connection_actions.py",
      "tests/test_subscription_runtime_security.py",
      "tests/test_provider_voice_convergence.py",
      "tests/test_provider_catalog_routes.py",
      "tests/test_provider_connections_api.py",
      "tests/test_provider_target_policy_api.py",
      "tests/test_service_roles_api.py",
      "tests/test_provider_resolution.py",
      "tests/test_provider_execution_contract.py",
      "tests/test_agent_execution_contract.py",
      "tests/test_provider_protocol.py",
      "tests/test_provider_process.py",
      "tests/test_provider_chat_runner.py",
      "tests/test_provider_runtime_room_integration.py",
      "tests/test_agent_room_socket.py",
      "tests/test_runtime_invocation_options.py",
      "tests/test_runtime_invocations_api.py",
      "tests/test_runtime_observability.py",
      "tests/test_provider_observability.py",
      "tests/test_observability_contract.py",
      "tests/test_agent_definitions_routes.py",
      "tests/test_agent_definitions_store.py",
      "tests/test_pdo_repository.py",
      "tests/test_home_start_api.py"
    )
  }
  "voice-system" {
    @(
      "-q",
      "tests/test_voice_profiles.py",
      "tests/test_organization_voice_profiles_api.py",
      "tests/test_voice_profiles_migration_contract.py",
      "tests/test_voice_sessions.py",
      "tests/test_voice_pipeline_fake.py",
      "tests/test_pdo_agent_bridge.py",
      "tests/test_voice_target_verification.py",
      "tests/test_neutts_voice_readiness.py",
      "tests/test_soniox_pipecat_services.py",
      "tests/test_tts_factory.py",
      "tests/test_voice_runtime_contracts.py",
      "tests/test_voice_catalog.py",
      "tests/test_voice_policy.py",
      "tests/test_voice_api.py",
      "tests/test_provider_voice_convergence.py",
      "tests/test_provider_resolution.py",
      "tests/test_service_roles.py",
      "tests/test_service_roles_api.py",
      "tests/test_agent_execution_contract.py",
      "tests/test_provider_actions.py",
      "tests/test_provider_connection_actions.py"
    )
  }
  "local-runtime-store" {
    @(
      "-q",
      "tests/test_migration_0050_contract.py",
      "tests/test_migration_0051_contract.py",
      "tests/test_local_runtime_bindings.py"
    )
  }
  "local-runtime-api" {
    @(
      "-q",
      "tests/test_local_runtime_routes.py",
      "tests/test_endpoint_contract_registry.py"
    )
  }
  "local-runtime-gateway" {
    @(
      "-q",
      "tests/test_local_runtime_gateway_auth.py",
      "tests/test_local_runtime_gateway_services.py",
      "tests/test_local_runtime_gateway_postgres_events.py",
      "tests/test_local_runtime_gateway_health.py",
      "tests/test_local_runtime_bindings.py"
    )
  }
  "local-runtime-system" {
    @(
      "-q",
      "tests/test_local_runtime_gateway_system.py",
      "tests/test_local_runtime_gateway_auth.py",
      "tests/test_local_runtime_gateway_services.py",
      "tests/test_local_runtime_gateway_postgres_events.py",
      "tests/test_local_runtime_gateway_health.py"
    )
  }
  default {
    @("-q")
  }
})

function Invoke-ApiTestProfile {
  param([string] $DatabaseName = "")

  $providerTestRuntime = Join-Path $RepoRoot "packages\provider-runtime\.test-dist"
  $prepareProviderTestRuntime = $Profile -in @(
    "provider-process",
    "provider-runtime",
    "provider-system"
  )

  if ($DatabaseName) {
    Write-Host "Running API test profile '$Profile' against disposable Supabase database $DatabaseName."
  } else {
    Write-Host "Running deterministic API test profile '$Profile' without database provisioning."
  }
  Push-Location (Join-Path $RepoRoot "services\api")
  try {
    if ($prepareProviderTestRuntime) {
      & node (Join-Path $RepoRoot "packages\provider-runtime\scripts\build.mjs") --prepare-tests
      if ($LASTEXITCODE -ne 0) {
        throw "Provider test runtime build failed with exit code $LASTEXITCODE."
      }
    }

    if ($Profile -eq "local-runtime-system") {
      $testDatabaseUrl = [Environment]::GetEnvironmentVariable(
        "PDO_TEST_DATABASE_URL",
        "Process"
      )
      $expectedTestDatabaseUrl = Get-PdoSupabaseTestDatabaseUrl `
        -DatabaseName $DatabaseName
      if ($testDatabaseUrl -cne $expectedTestDatabaseUrl) {
        throw "local_runtime_system_test_database_authority_invalid"
      }
      Add-LocalRuntimeSystemSentinel -Value $testDatabaseUrl
      $compileOutputs = New-LocalRuntimeSystemOutputPaths -Category "compile"
      $null = Invoke-WithLocalRuntimeSystemEnvironment `
        -Values @{
          PDO_TEST_DATABASE_ADMIN_URL = $null
          PDO_DATABASE_URL = $null
          PDO_MIGRATION_DATABASE_URL = $null
          PDO_TEST_DATABASE_URL = $null
        } `
        -Body {
          & $LocalRuntimeSystemApiPython -m compileall app -q `
            1> $compileOutputs.StdoutPath `
            2> $compileOutputs.StderrPath
          if ($LASTEXITCODE -ne 0) {
            throw "local_runtime_system_compile_failed"
          }
        }
      $pytestOutputs = New-LocalRuntimeSystemOutputPaths -Category "pytest"
      $null = Invoke-WithLocalRuntimeSystemEnvironment `
        -Values @{
          PDO_TEST_DATABASE_ADMIN_URL = $null
          PDO_DATABASE_URL = $null
          PDO_MIGRATION_DATABASE_URL = $null
          PDO_TEST_DATABASE_URL = $testDatabaseUrl
        } `
        -Body {
          & $LocalRuntimeSystemApiPython -m pytest @pytestArguments `
            1> $pytestOutputs.StdoutPath `
            2> $pytestOutputs.StderrPath
          if ($LASTEXITCODE -ne 0) {
            throw "local_runtime_system_pytest_failed"
          }
        }
    } else {
      & uv run python -m compileall app -q
      if ($LASTEXITCODE -ne 0) {
        throw "API compile check failed with exit code $LASTEXITCODE."
      }

      if ($TestDatabaseLane -eq "windows-dev-pooler") {
        $junitPath = Join-Path $env:PDO_TEST_RUN_DIR "pytest-results.xml"
        $collectionPath = Join-Path $env:PDO_TEST_RUN_DIR "collection.json"
        foreach ($laneArtifact in @($junitPath, $collectionPath)) {
          if (Test-Path -LiteralPath $laneArtifact) {
            Remove-Item -LiteralPath $laneArtifact -Force
          }
        }
        $laneSelection = if ($Profile -eq "full") { "full" } else { "profile:$Profile" }
        $env:PDO_GATE_COLLECTION_PATH = $collectionPath
        $env:PDO_GATE_SELECTION = $laneSelection
        $lanePytestArguments = @(
          "-p",
          "tests.pdo_gate_collection_plugin",
          "--junitxml=$junitPath"
        ) + $pytestArguments
        $script:WindowsDevPytestStarted = $true
        $script:WindowsDevPytestExitCode = [int](Invoke-PdoWindowsDevPytest `
          -RepoRoot $RepoRoot `
          -RunDirectory $env:PDO_TEST_RUN_DIR `
          -PytestArguments $lanePytestArguments)
        $script:WindowsDevPytestFinished = $true
        return
      }

      & uv run pytest @pytestArguments
      if ($LASTEXITCODE -ne 0) {
        throw "API pytest profile '$Profile' failed with exit code $LASTEXITCODE."
      }
    }
  } finally {
    Pop-Location
    if ($prepareProviderTestRuntime -and (Test-Path -LiteralPath $providerTestRuntime)) {
      Remove-Item -LiteralPath $providerTestRuntime -Recurse -Force
    }
  }
}

function Invoke-WindowsDevLaneRun {
  $localAppData = [Environment]::GetFolderPath([Environment+SpecialFolder]::LocalApplicationData)
  $runRoot = Join-Path $localAppData "PDO\pdo-test-runs"
  $null = New-Item -ItemType Directory -Force -Path $runRoot
  $runId = (Get-Date).ToUniversalTime().ToString("yyyyMMddTHHmmssZ") + "-" + [Guid]::NewGuid().ToString("N").Substring(0, 12)
  $runDir = [IO.Path]::GetFullPath((Join-Path $runRoot $runId))
  $null = New-Item -ItemType Directory -Force -Path $runDir
  $selection = if ($Profile -eq "full") { "full" } else { "profile:$Profile" }
  $startPath = Join-Path $runDir "candidate-start.json"
  $endPath = Join-Path $runDir "candidate-end.json"
  $junitPath = Join-Path $runDir "pytest-results.xml"
  $envNames = @(
    "PDO_TEST_DATABASE_LANE",
    "PDO_TEST_RUN_DIR",
    "PDO_TEST_RUN_ID",
    "PDO_GATE_COLLECTION_PATH",
    "PDO_GATE_SELECTION",
    "PYTEST_ADDOPTS",
    "PYTEST_PLUGINS"
  )
  $previousEnv = @{}
  foreach ($name in $envNames) {
    $previousEnv[$name] = [Environment]::GetEnvironmentVariable($name, "Process")
  }
  $liveLockStream = $null
  $exitCode = 1
  try {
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
    Remove-Item "Env:PYTEST_ADDOPTS" -ErrorAction SilentlyContinue
    Remove-Item "Env:PYTEST_PLUGINS" -ErrorAction SilentlyContinue
    $null = Invoke-PdoTestRunReceiptHelper -Arguments @(
      "init",
      "--run-dir", $runDir,
      "--run-id", $runId,
      "--lane", "windows-dev-pooler",
      "--selection", $selection
    )
    if ($ValidateLaneOnly) {
      try {
        $validation = Invoke-PdoTestRunReceiptHelper -Arguments @("validate-lane", "--run-dir", $runDir)
        Write-Host ($validation -join "`n")
        $exitCode = 0
      } catch {
        $exitCode = 1
      }
      return $exitCode
    }
    if ($Profile -eq "full") {
      $providerBundle = Join-Path $RepoRoot "packages\provider-runtime\.test-dist\pdo-provider-runtime.mjs"
      if (-not (Test-Path -LiteralPath $providerBundle)) {
        throw "Provider test runtime bundle is required before the full-lane start fingerprint."
      }
    }
    $null = Invoke-PdoTestRunReceiptHelper -Arguments @(
      "write-manifest",
      "--repo-root", $RepoRoot,
      "--output", $startPath
    )
    $runFailure = $null
    try {
      Invoke-WithPdoSupabaseTestDatabase -Purpose ("api_" + $Profile) -Body {
        param($DatabaseName)
        Invoke-ApiTestProfile -DatabaseName $DatabaseName
      }
    } catch {
      $runFailure = $_
    }
    $endManifestFailed = $false
    try {
      $null = Invoke-PdoTestRunReceiptHelper -Arguments @(
        "write-manifest",
        "--repo-root", $RepoRoot,
        "--output", $endPath
      )
    } catch {
      $endManifestFailed = $true
    }
    $dbReceiptFinalized = $false
    try {
      $null = Invoke-PdoTestRunReceiptHelper -Arguments @("verify-run", "--run-dir", $runDir)
      $dbReceiptFinalized = $true
    } catch {
      $dbReceiptFinalized = $false
    }
    $started = if ($script:WindowsDevPytestStarted) { "true" } else { "false" }
    $finished = if ($script:WindowsDevPytestFinished) { "true" } else { "false" }
    $exitArg = if ($null -ne $script:WindowsDevPytestExitCode) {
      [string]$script:WindowsDevPytestExitCode
    } else {
      "none"
    }
    $dbArg = if ($dbReceiptFinalized) { "true" } else { "false" }
    $finalArgs = @(
      "finalize-result",
      "--run-dir", $runDir,
      "--selection", $selection,
      "--pytest-started", $started,
      "--pytest-finished", $finished,
      "--pytest-exit-code", $exitArg,
      "--start-manifest", $startPath,
      "--end-manifest", $endPath,
      "--junit", $junitPath,
      "--db-receipt-finalized", $dbArg
    )
    if ($runFailure) {
      $finalArgs += @("--failure-stage", $runFailure.Exception.GetType().Name)
    }
    if (-not $endManifestFailed) {
      try {
        $null = Invoke-PdoTestRunReceiptHelper -Arguments $finalArgs
      } catch {
        $runFailure = $_
      }
    }
    Write-Host "PDO_WINDOWS_DEV_RUN_DIR $runDir"
    if ($runFailure) {
      $exitCode = 1
    } elseif ($null -ne $script:WindowsDevPytestExitCode) {
      $exitCode = [int]$script:WindowsDevPytestExitCode
    } else {
      $exitCode = 1
    }
  } finally {
    if ($null -ne $liveLockStream) {
      $liveLockStream.Dispose()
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
  return $exitCode
}

if ($Profile -eq "local-runtime-system") {
  $localRuntimeSystemFailed = $false
  $localRuntimeSystemLogScanFailed = $false
  $localRuntimeSystemHomeRemoved = $false
  try {
    $LocalRuntimeSystemHome = New-LocalRuntimeSystemHome
    foreach ($name in @(
      "PDO_DEV_DATABASE_URL",
      "PDO_TEST_DATABASE_ADMIN_URL",
      "PDO_DATABASE_URL",
      "PDO_MIGRATION_DATABASE_URL",
      "PDO_TEST_DATABASE_URL"
    )) {
      Add-LocalRuntimeSystemSentinel `
        -Value ([Environment]::GetEnvironmentVariable($name, "Process"))
    }
    $LocalRuntimeSystemSupabaseDirectUrl = [Environment]::GetEnvironmentVariable(
      "PDO_TEST_DATABASE_ADMIN_URL",
      "Process"
    )
    if ([string]::IsNullOrWhiteSpace($LocalRuntimeSystemSupabaseDirectUrl)) {
      throw "local_runtime_system_supabase_authority_missing"
    }
    Invoke-LocalRuntimeSystemAuthoritySmoke
    $null = Invoke-WithLocalRuntimeSystemEnvironment `
      -Values @{
        PDO_TEST_DATABASE_ADMIN_URL = $LocalRuntimeSystemSupabaseDirectUrl
        PDO_DATABASE_URL = $null
        PDO_MIGRATION_DATABASE_URL = $null
        PDO_TEST_DATABASE_URL = $null
      } `
      -Body {
        Invoke-WithPdoSupabaseTestDatabase -Purpose "api_$Profile" -Body {
          param($DatabaseName)
          Invoke-ApiTestProfile -DatabaseName $DatabaseName
        }
      }
  } catch {
    $localRuntimeSystemFailed = $true
  } finally {
    try {
      Assert-LocalRuntimeSystemLogsSafe
    } catch {
      $localRuntimeSystemLogScanFailed = $true
    }
    try {
      Remove-LocalRuntimeSystemHome
      $localRuntimeSystemHomeRemoved = `
        $null -eq $LocalRuntimeSystemHome `
        -or -not (Test-Path -LiteralPath $LocalRuntimeSystemHome)
    } catch {
      $localRuntimeSystemHomeRemoved = $false
    }
    $LocalRuntimeSystemSupabaseDirectUrl = $null
    $LocalRuntimeSystemSentinels.Clear()
  }
  if (
    $localRuntimeSystemFailed `
    -or $localRuntimeSystemLogScanFailed `
    -or -not $localRuntimeSystemHomeRemoved
  ) {
    throw "local_runtime_system_profile_failed"
  }
  Write-Host "Local runtime system profile passed."
} elseif ($Profile -eq "director-namespace") {
  Invoke-ApiTestProfile
} elseif ($TestDatabaseLane -eq "windows-dev-pooler") {
  $windowsDevExitCode = Invoke-WindowsDevLaneRun
  exit $windowsDevExitCode
} else {
  Invoke-WithPdoSupabaseTestDatabase -Purpose "api_$Profile" -Body {
    param($DatabaseName)
    Invoke-ApiTestProfile -DatabaseName $DatabaseName
  }
}
