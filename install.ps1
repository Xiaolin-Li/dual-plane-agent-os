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
$AgentOsHome = Join-Path $TargetHome '.agent-os'
$ClaudeHome  = Join-Path $TargetHome '.claude'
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

# 1. Install 4 portable custom agents into ~/.copilot/agents/ (and ~/.claude/agents/ if Claude exists)
$agentTargets = @((Join-Path $CopilotHome 'agents'))
if (Test-Path $ClaudeHome) { $agentTargets += (Join-Path $ClaudeHome 'agents') }
foreach ($dst in $agentTargets) {
  New-Item -ItemType Directory -Force -Path $dst | Out-Null
  Copy-Item (Join-Path $RepoRoot 'core\agents\*.agent.md') $dst -Force
  Write-Output "  [ok] Agents -> $dst"
}

# 2. Install human-grade-engineering skill into ~/.copilot/skills/
$skillDst = Join-Path $CopilotHome 'skills\human-grade-engineering'
New-Item -ItemType Directory -Force -Path $skillDst | Out-Null
Copy-Item (Join-Path $RepoRoot 'core\skills\human-grade-engineering\*') $skillDst -Force
Write-Output "  [ok] Skill  -> $skillDst"

# 3. Install native Copilot CLI Dynamic Workflow extension into ~/.copilot/extensions/
$extDst = Join-Path $CopilotHome 'extensions\dual-plane-mission'
New-Item -ItemType Directory -Force -Path $extDst | Out-Null
Copy-Item (Join-Path $RepoRoot 'core\workflows\dual-plane-mission\extension.mjs') (Join-Path $extDst 'extension.mjs') -Force
Write-Output "  [ok] Workflow extension -> $extDst"

# 4. Install Plane-0 verifiers, contracts, hooks, launchers, presets, cockpit, and Tier-3 spawner into ~/.agent-os/
foreach ($sub in @('core\verifiers', 'core\contracts', 'core\bin', 'core\hooks', 'core\launchers')) {
  $srcDir = Join-Path $RepoRoot $sub
  $dstDir = Join-Path $AgentOsHome $sub
  New-Item -ItemType Directory -Force -Path $dstDir | Out-Null
  Get-ChildItem -Path $srcDir -File | ForEach-Object { Copy-Item $_.FullName $dstDir -Force }
}
$coreDst = Join-Path $AgentOsHome 'core'
New-Item -ItemType Directory -Force -Path $coreDst | Out-Null
Get-ChildItem -Path (Join-Path $RepoRoot 'core') -Filter 'models.*.json' -File | ForEach-Object {
  Copy-Item $_.FullName $coreDst -Force
}
Copy-Item (Join-Path $RepoRoot 'core\AGENTS.md') (Join-Path $AgentOsHome 'AGENTS.md') -Force
Copy-Item (Join-Path $RepoRoot 'core\copilot-instructions-snippet.md') (Join-Path $AgentOsHome 'copilot-instructions-snippet.md') -Force
Copy-Item (Join-Path $RepoRoot 'core\models.default.json') (Join-Path $AgentOsHome 'models.default.json') -Force
Write-Output "  [ok] Runtime verifiers, presets, cockpit, hooks, launchers & spawner -> $AgentOsHome"

# 4b. Safely update marker-managed Dual-Plane block in ~/.copilot/copilot-instructions.md
$ciPath = Join-Path $CopilotHome 'copilot-instructions.md'
$snippetPath = Join-Path $RepoRoot 'core\copilot-instructions-snippet.md'
$syncScript = Join-Path $AgentOsHome 'core\bin\sync_instructions.py'
& $Py -B $syncScript --target $ciPath --snippet $snippetPath
if ($LASTEXITCODE -ne 0) { throw "sync_instructions.py failed with exit code $LASTEXITCODE" }

# 5. Safely merge model routing into ~/.copilot/settings.json (fill missing by default; -SyncModels applies preset)
if (-not $SkipSettingsMerge) {
  $setModelsScript = Join-Path $AgentOsHome 'core\bin\set_models.py'
  $smArgs = @('-B', $setModelsScript, '--target-home', $TargetHome, '--preset-dir', $coreDst, 'apply', $ModelsFile)
  if (-not $SyncModels) { $smArgs += '--fill-missing' }
  & $Py @smArgs
  if ($LASTEXITCODE -ne 0) { throw "set_models.py failed with exit code $LASTEXITCODE" }
}

# 6. Wire 1-word PowerShell launchers (chief, eng, agent-os-preset, cockpit, wt-new) into PS 7 & PS 5.1 profiles
if (-not $SkipProfile -and $TargetHome -eq $env:USERPROFILE) {
  $launcherPath = Join-Path $AgentOsHome 'core\launchers\launchers.ps1'
  $marker = '# >>> dual-plane-agent-os launchers >>>'
  $endMarker = '# <<< dual-plane-agent-os launchers <<<'
  $block = "`r`n$marker`r`nif (Test-Path '$launcherPath') { . '$launcherPath' }`r`n$endMarker`r`n"

  $profiles = @($PROFILE)
  $docsDir = [Environment]::GetFolderPath('MyDocuments')
  if ($docsDir) {
    $profiles += (Join-Path $docsDir 'PowerShell\Microsoft.PowerShell_profile.ps1')
    $profiles += (Join-Path $docsDir 'WindowsPowerShell\Microsoft.PowerShell_profile.ps1')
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
    Write-Output "  [ok] Wired launchers (chief, eng, agent-os-preset, cockpit, wt-new) -> $prof"
  }
}

Write-Output "Install complete! Open a new terminal and type: chief, eng, agent-os-preset, or cockpit."
