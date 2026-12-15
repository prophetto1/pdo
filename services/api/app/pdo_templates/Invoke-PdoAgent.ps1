[CmdletBinding(DefaultParameterSetName = 'List')]
param(
    [string]$RepositoryRoot,

    [Parameter(ParameterSetName = 'List')]
    [switch]$List,

    [Parameter(Mandatory = $true, ParameterSetName = 'Build')]
    [string]$Actor,

    [Parameter(Mandatory = $true, ParameterSetName = 'Build')]
    [string]$HarnessProfile,

    [Parameter(Mandatory = $true, ParameterSetName = 'Build')]
    [switch]$BuildLaunchOnly
)

$ErrorActionPreference = 'Stop'
if ([string]::IsNullOrWhiteSpace($RepositoryRoot)) {
    $PdoRoot = $PSScriptRoot
    $RepoRoot = Split-Path -Parent $PdoRoot
}
else {
    $RepositoryItem = Get-Item -LiteralPath $RepositoryRoot -Force
    if (-not $RepositoryItem.PSIsContainer) {
        throw "Repository root is not a directory."
    }
    $RepoRoot = $RepositoryItem.FullName
    $PdoRoot = Join-Path $RepoRoot '.pdo'
}
$FleetPath = Join-Path $PdoRoot 'fleet.json'

function Get-SafePdoItem {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][bool]$Directory
    )

    $item = Get-Item -LiteralPath $Path -Force
    if ([bool]($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "PDO paths cannot be reparse points."
    }
    if ([bool]$item.PSIsContainer -ne $Directory) {
        throw "A required PDO path has the wrong type."
    }
    return $item
}

function Read-PdoJson {
    param([Parameter(Mandatory = $true)][string]$Path)

    $null = Get-SafePdoItem -Path $Path -Directory $false
    return Get-Content -Raw -LiteralPath $Path -Encoding UTF8 | ConvertFrom-Json
}

function Get-PdoAgents {
    $fleet = Read-PdoJson -Path $FleetPath
    $AgentsRoot = Join-Path $PdoRoot 'agents'
    $null = Get-SafePdoItem -Path $AgentsRoot -Directory $true
    $agents = @()
    foreach ($entry in @($fleet.agents)) {
        $agentId = [string]$entry.agent_id
        if ($agentId -cnotmatch '^[a-z][a-z0-9-]{0,79}$') {
            throw "PDO fleet contains an invalid agent identity."
        }
        $expectedManifest = "agents/$agentId/agent.json"
        $expectedMemory = "agents/$agentId/memory.db"
        $expectedInstructions = "agents/$agentId/instructions.md"
        if (
            [string]$entry.manifest -cne $expectedManifest -or
            [string]$entry.memory -cne $expectedMemory -or
            [string]$entry.instructions -cne $expectedInstructions
        ) {
            throw "PDO fleet contains a non-canonical agent path."
        }
        $agentRoot = Join-Path $AgentsRoot $agentId
        $null = Get-SafePdoItem -Path $agentRoot -Directory $true
        $manifestPath = Join-Path $agentRoot 'agent.json'
        $manifest = Read-PdoJson -Path $manifestPath
        if (
            [string]$manifest.agent_id -cne $agentId -or
            [string]$manifest.paths.instructions -cne 'instructions.md' -or
            [string]$manifest.paths.memory -cne 'memory.db' -or
            [string]$manifest.paths.hooks -cne 'hooks' -or
            [string]$manifest.paths.backups -cne 'backups'
        ) {
            throw "PDO agent manifest contains a non-canonical identity path."
        }
        $null = Get-SafePdoItem -Path (Join-Path $agentRoot 'instructions.md') -Directory $false
        $null = Get-SafePdoItem -Path (Join-Path $agentRoot 'memory.db') -Directory $false
        $cliBase = [string]$manifest.harness.cli_base
        $runtimeHarness = switch ($cliBase.ToLowerInvariant()) {
            'codex' { 'codex' }
            'grok' { 'grok-build' }
            'grok-build' { 'grok-build' }
            default { $null }
        }
        $agents += [pscustomobject]@{
            Manifest = $manifest
            AgentRoot = $agentRoot
            RuntimeHarness = $runtimeHarness
        }
    }
    return $agents
}

$null = Get-SafePdoItem -Path $PdoRoot -Directory $true
$fleet = Read-PdoJson -Path $FleetPath
$agents = @(Get-PdoAgents)

if ($PSCmdlet.ParameterSetName -eq 'List') {
    $launchable = @($agents | Where-Object { $_.RuntimeHarness })
    $harnesses = @($launchable | ForEach-Object { $_.RuntimeHarness } | Sort-Object -Unique)
    $actorDocuments = @(
        $launchable | ForEach-Object {
            $manifest = $_.Manifest
            [pscustomobject]@{
                actorId = [string]$manifest.agent_id
                slot = [string]$manifest.agent_id
                role = [string]$manifest.role
                hostRole = [string]$manifest.label
                repoRoot = $RepoRoot
                memoryDb = Join-Path $_.AgentRoot ([string]$manifest.paths.memory)
            }
        }
    )
    [pscustomobject]@{
        repoId = [string]$fleet.repository_id
        repoRoot = $RepoRoot
        harnessProfiles = $harnesses
        actors = $actorDocuments
    } | ConvertTo-Json -Depth 10 -Compress
    exit 0
}

$selected = @($agents | Where-Object { [string]$_.Manifest.agent_id -eq $Actor })
if ($selected.Count -ne 1) {
    throw "Requested PDO agent was not found."
}
$selected = $selected[0]
$normalizedHarness = $HarnessProfile.Trim().ToLowerInvariant()
if ($selected.RuntimeHarness -ne $normalizedHarness) {
    throw "Requested harness is not configured for this PDO agent."
}
if ($normalizedHarness -ne 'codex') {
    throw "Requested PDO harness does not yet have a proven launch contract."
}

$manifest = $selected.Manifest
$agentRoot = $selected.AgentRoot
$memoryDb = Join-Path $agentRoot ([string]$manifest.paths.memory)
$backups = Join-Path $agentRoot ([string]$manifest.paths.backups)
$instructions = Join-Path $agentRoot ([string]$manifest.paths.instructions)
$codex = (Get-Command codex -CommandType Application -ErrorAction Stop).Source
$runtimeId = 'rt_' + [guid]::NewGuid().ToString('N')
$developerInstructions = $instructions
$profilesByRole = @{
    worker = 'agent-general'
    manager = 'agent-maintainer'
    principal = 'agent-principal'
}
$codexProfile = [string]$profilesByRole[[string]$manifest.role]
if ([string]::IsNullOrWhiteSpace($codexProfile)) {
    throw "Requested PDO agent role has no Codex profile."
}

$arguments = @(
    '-p', $codexProfile,
    '--enable', 'hooks',
    '-C', $RepoRoot,
    '-c', ('developer_instructions=' + ($developerInstructions | ConvertTo-Json -Compress)),
    '-a', 'native'
)

[pscustomobject]@{
    actorId = [string]$manifest.agent_id
    slot = [string]$manifest.agent_id
    role = [string]$manifest.role
    harnessProfile = $normalizedHarness
    harnessAdapter = 'codex'
    repoRoot = $RepoRoot
    workingDirectory = $RepoRoot
    memoryDb = $memoryDb
    executable = $codex
    arguments = $arguments
    environment = [ordered]@{
        PDO_REPO_ID = [string]$fleet.repository_id
        PDO_REPO_ROOT = $RepoRoot
        PDO_AGENT_SLOT = [string]$manifest.agent_id
        PDO_ACTOR_ID = [string]$manifest.agent_id
        PDO_AGENT_ID = [string]$manifest.agent_id
        PDO_AGENT_ROLE = [string]$manifest.role
        PDO_HARNESS_PROFILE = $normalizedHarness
        PDO_AGENT_HARNESS = $normalizedHarness
        PDO_RUNTIME_ID = $runtimeId
        PYTHONUTF8 = '1'
        PYTHONIOENCODING = 'utf-8'
    }
} | ConvertTo-Json -Depth 10 -Compress
