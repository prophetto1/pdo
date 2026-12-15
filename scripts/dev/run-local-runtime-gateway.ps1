[CmdletBinding()]
param(
  [string] $BindHost = "127.0.0.1",

  [ValidateRange(1, 65535)]
  [int] $Port = 7110
)

$ErrorActionPreference = "Stop"

function Test-PdoPrivateBindHost {
  param([Parameter(Mandatory = $true)][string] $HostValue)

  $address = $null
  if (-not [System.Net.IPAddress]::TryParse($HostValue, [ref] $address)) {
    return $false
  }
  if ($address.IsIPv4MappedToIPv6) {
    $address = $address.MapToIPv4()
  }
  if (
    [System.Net.IPAddress]::IsLoopback($address) -or
    $address.Equals([System.Net.IPAddress]::Any) -or
    $address.Equals([System.Net.IPAddress]::IPv6Any)
  ) {
    return $true
  }

  $bytes = $address.GetAddressBytes()
  if ($address.AddressFamily -eq [System.Net.Sockets.AddressFamily]::InterNetwork) {
    return (
      $bytes[0] -eq 10 -or
      ($bytes[0] -eq 172 -and $bytes[1] -ge 16 -and $bytes[1] -le 31) -or
      ($bytes[0] -eq 192 -and $bytes[1] -eq 168) -or
      ($bytes[0] -eq 169 -and $bytes[1] -eq 254) -or
      ($bytes[0] -eq 100 -and $bytes[1] -ge 64 -and $bytes[1] -le 127)
    )
  }

  return (
    $address.IsIPv6LinkLocal -or
    $address.IsIPv6SiteLocal -or
    (($bytes[0] -band 0xFE) -eq 0xFC)
  )
}

if (-not (Test-PdoPrivateBindHost -HostValue $BindHost)) {
  throw "gateway_bind_host_invalid: supply a numeric loopback or private bind address"
}
if ([string]::IsNullOrWhiteSpace($env:PDO_DATABASE_URL)) {
  throw "database_url_missing: PDO_DATABASE_URL must be supplied by the approved caller"
}

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
. (Join-Path $PSScriptRoot "api-uv-env.ps1")

$env:PDO_LOCAL_RUNTIME_GATEWAY_HOST = $BindHost
$env:PDO_LOCAL_RUNTIME_GATEWAY_PORT = $Port.ToString(
  [System.Globalization.CultureInfo]::InvariantCulture
)

$processExitCode = 1
Push-Location $RepoRoot
try {
  & uv run --project services/api python -m app.local_runtime_gateway.server
  $processExitCode = $LASTEXITCODE
} finally {
  Pop-Location
}

exit $processExitCode
