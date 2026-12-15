function Use-PdoDatabaseUrl {
  param(
    [ValidateSet("dev", "prod")]
    [string] $Environment = "dev",
    [switch] $RequireDirect
  )

  if ($env:PDO_DATABASE_URL) {
    if ($RequireDirect -and $env:PDO_DATABASE_URL -match "-pooler\.") {
      throw "Alembic migrations require a direct connection URL, not a pooled -pooler URL."
    }
    $env:PDO_DATABASE_MODE = "postgres"
    return
  }

  # PDO's Supabase project lanes live in secrets/dev/pdo-supabase.yaml.
  $laneName = if ($Environment -eq "prod") { "PDO_PROD_DATABASE_URL" } else { "PDO_DEV_DATABASE_URL" }
  $laneValue = [Environment]::GetEnvironmentVariable($laneName, "Process")
  if (-not $laneValue) {
    $repoRoot = Resolve-Path (Join-Path $PSScriptRoot "..\..")
    $pdoDbFile = Join-Path $repoRoot "secrets\dev\pdo-supabase.yaml"
    if (Test-Path -LiteralPath $pdoDbFile) {
      $json = & sops -d --output-type json $pdoDbFile
      if ($LASTEXITCODE -eq 0) {
        $lanes = $json | ConvertFrom-Json
        $laneValue = $lanes.PSObject.Properties[$laneName].Value
      }
    }
  }
  if (-not $laneValue) {
    throw "Missing $laneName in secrets/dev/pdo-supabase.yaml. Load it through SOPS."
  }
  if ($RequireDirect -and $laneValue -match "-pooler\.") {
    throw "$laneName must be a direct Supabase connection URL for Alembic migrations, not a pooled -pooler URL."
  }

  $env:PDO_DATABASE_URL = $laneValue
  $env:PDO_DATABASE_MODE = "postgres"
}

function Use-PdoStorageEnv {
  $repoRoot = Resolve-Path (Join-Path $PSScriptRoot "..\..")
  $secretsFile = Join-Path $repoRoot "secrets\dev\storage.yaml"

  if ($secretsFile -match '(^|[\\/])writing-system([\\/]|$)') {
    throw "PDO storage secrets must not be loaded from writing-system: $secretsFile"
  }
  if (-not (Test-Path -LiteralPath $secretsFile)) {
    throw "Missing PDO storage secrets file: $secretsFile"
  }

  $json = & sops -d --output-type json $secretsFile
  if ($LASTEXITCODE -ne 0) {
    throw "Failed to decrypt PDO storage secrets file: $secretsFile"
  }
  $storage = $json | ConvertFrom-Json

  foreach ($name in @(
      "PDO_OBJECT_STORAGE_MODE",
      "PDO_OBJECT_STORAGE_KEY_PREFIX",
      "PDO_R2_BUCKET",
      "PDO_R2_ENDPOINT_URL",
      "PDO_R2_ACCOUNT_ID",
      "PDO_R2_ACCESS_KEY_ID",
      "PDO_R2_SECRET_ACCESS_KEY"
    )) {
    $value = $storage.PSObject.Properties[$name].Value
    if ($value) {
      [Environment]::SetEnvironmentVariable($name, [string] $value, "Process")
    }
  }

  if ($env:PDO_OBJECT_STORAGE_MODE -ne "r2") {
    throw "PDO_OBJECT_STORAGE_MODE must be r2 in secrets/dev/storage.yaml."
  }
  foreach ($required in @(
      "PDO_R2_BUCKET",
      "PDO_R2_ENDPOINT_URL",
      "PDO_R2_ACCOUNT_ID",
      "PDO_R2_ACCESS_KEY_ID",
      "PDO_R2_SECRET_ACCESS_KEY"
    )) {
    if (-not [Environment]::GetEnvironmentVariable($required, "Process")) {
      throw "Missing $required in secrets/dev/storage.yaml."
    }
  }
}
