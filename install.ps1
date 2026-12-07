<#
.SYNOPSIS
  Install Dual-Plane Agent OS on Windows (zero external dependencies).
.EXAMPLE
  pwsh -File .\install.ps1
  pwsh -File .\install.ps1 -Models .\my-models.json
  pwsh -File .\install.ps1 -TargetHome C:\temp\clean-test-home
#>
[CmdletBinding()]
param(
  [string]$TargetHome = $env:USERPROFILE,
  [string]$Models = '',
  [string]$PythonExe = '',
  [switch]$SyncModels,
  [switch]$AdoptLegacy,
  [switch]$WithOptional,
  [switch]$PruneOptional,
  [switch]$NoHooks,
  [switch]$PruneHooks,
  [switch]$SkipSettingsMerge,
  [switch]$SkipProfile
)

$ErrorActionPreference = 'Stop'
$RepoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$CopilotHome = if ($TargetHome -ne $env:USERPROFILE) {
  Join-Path $TargetHome '.copilot'
} elseif ($env:COPILOT_HOME) {
  $env:COPILOT_HOME
} else {
  Join-Path $TargetHome '.copilot'
}
if ($CopilotHome -in @('~', '~/', '~\')) {
  $CopilotHome = $env:USERPROFILE
} elseif ($CopilotHome -match '^~[\\/]') {
  $CopilotHome = Join-Path $env:USERPROFILE $CopilotHome.Substring(2)
}
$CopilotHome = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($CopilotHome)
$AgentOsHome = Join-Path $TargetHome '.agent-os'
$ModelsFile  = if ($Models) { $Models } else { Join-Path $RepoRoot 'core\models.default.json' }

function Resolve-Python {
  param([string]$Explicit)
  if ($Explicit -and (Test-Path $Explicit)) { return $Explicit }
  if ($env:AGENT_OS_PYTHON -and (Test-Path $env:AGENT_OS_PYTHON)) { return $env:AGENT_OS_PYTHON }
  foreach ($cand in @('python', 'python3')) {
    $cmd = Get-Command $cand -ErrorAction SilentlyContinue
    if ($cmd) {
      & $cmd.Source -c "import sys; assert sys.version_info >= (3, 9)" 2>$null
      if ($LASTEXITCODE -eq 0) { return $cmd.Source }
    }
  }
  throw "Python 3.9+ not found on PATH. Pass -PythonExe <path> or install Python 3."
}

$Py = Resolve-Python -Explicit $PythonExe
Write-Output "Installing Dual-Plane Agent OS -> $TargetHome"

$coreDst = Join-Path $AgentOsHome 'core'
$payloadArgs = @('--target-home', $TargetHome, '--copilot-home', $CopilotHome)
if ($WithOptional) { $payloadArgs += '--with-optional' }
if ($PruneOptional) { $payloadArgs += '--prune-optional' }
if ($NoHooks) { $payloadArgs += '--no-hooks' }
if ($PruneHooks) { $payloadArgs += '--prune-hooks' }
$payload = Join-Path $RepoRoot 'scripts\install_payload.py'
& $Py -B $payload @payloadArgs
if ($LASTEXITCODE -ne 0) { throw "Payload installation failed with exit code $LASTEXITCODE" }

# 4b. Safely update marker-managed Dual-Plane block in ~/.copilot/copilot-instructions.md
$ciPath = Join-Path $CopilotHome 'copilot-instructions.md'
$snippetPath = Join-Path $RepoRoot 'core\copilot-instructions-snippet.md'
$syncScript = Join-Path $AgentOsHome 'core\bin\sync_instructions.py'
& $Py -B $syncScript --target $ciPath --snippet $snippetPath
if ($LASTEXITCODE -ne 0) { throw "sync_instructions.py failed with exit code $LASTEXITCODE" }

# 5. Safely merge model routing into ~/.copilot/settings.json (fill missing by default; -AdoptLegacy upgrades untouched legacy; -SyncModels forces preset)
if (-not $SkipSettingsMerge) {
  $setModelsScript = Join-Path $AgentOsHome 'core\bin\set_models.py'
  $smArgs = @('-B', $setModelsScript, '--copilot-home', $CopilotHome, '--preset-dir', $coreDst, 'apply', $ModelsFile)
  if ($SyncModels) {
    # Force-sync all managed routing fields
  } elseif ($AdoptLegacy) {
    $smArgs += '--adopt-legacy'
  } else {
    $smArgs += '--fill-missing'
  }
  & $Py @smArgs
  if ($LASTEXITCODE -ne 0) { throw "set_models.py failed with exit code $LASTEXITCODE" }
}
& $Py -B $payload @payloadArgs --retire-only
if ($LASTEXITCODE -ne 0) { throw "Preset cleanup failed with exit code $LASTEXITCODE" }

# 6. Wire the shared launcher file into PS 7 & PS 5.1 profiles
if (-not $SkipProfile -and $TargetHome -eq $env:USERPROFILE) {
  $launcherPath = Join-Path $AgentOsHome 'core\launchers\launchers.ps1'
  $marker = '# >>> dual-plane-agent-os launchers >>>'
  $endMarker = '# <<< dual-plane-agent-os launchers <<<'
  $escapedLauncherPath = $launcherPath.Replace("'", "''")
  $block = "`r`n$marker`r`nif (Test-Path -LiteralPath '$escapedLauncherPath') { . '$escapedLauncherPath' }`r`n$endMarker`r`n"

  $profiles = @($PROFILE)
  $docsDir = [Environment]::GetFolderPath('MyDocuments')
  if ($docsDir) {
    $profileName = Split-Path -Leaf $PROFILE
    $profiles += (Join-Path (Join-Path $docsDir 'PowerShell') $profileName)
    $profiles += (Join-Path (Join-Path $docsDir 'WindowsPowerShell') $profileName)
  }
  $uniqueProfiles = $profiles | Where-Object { $_ } | Select-Object -Unique
  foreach ($prof in $uniqueProfiles) {
    $profDir = Split-Path -Parent $prof
    New-Item -ItemType Directory -Force -Path $profDir | Out-Null
    $existing = if (Test-Path $prof) { Get-Content $prof -Raw } else { '' }
    if ($existing -like '*# >>> dual-plane-agent-os*') {
      Write-Output "  [ok] Launchers already wired -> $prof"
      continue
    }
    Add-Content -Path $prof -Value $block -Encoding UTF8
    Write-Output "  [ok] Wired launchers (chief, eng, agent-os-preset, agent-os-doctor, cockpit, wt-new) -> $prof"
  }
}

Write-Output "Install complete! Open a new terminal and type: chief, eng, or agent-os-preset."
