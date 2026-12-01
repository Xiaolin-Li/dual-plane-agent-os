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
  [switch]$SkipSettingsMerge
)

$ErrorActionPreference = 'Stop'
$RepoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$CopilotHome = Join-Path $TargetHome '.copilot'
$AgentOsHome = Join-Path $TargetHome '.agent-os'
$ClaudeHome  = Join-Path $TargetHome '.claude'
$ModelsFile  = if ($Models) { $Models } else { Join-Path $RepoRoot 'core\models.example.json' }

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

# 4. Install Plane-0 verifiers, contracts, hooks, cockpit, and Tier-3 spawner into ~/.agent-os/
foreach ($sub in @('core\verifiers', 'core\contracts', 'core\bin', 'core\hooks')) {
  $srcDir = Join-Path $RepoRoot $sub
  $dstDir = Join-Path $AgentOsHome $sub
  New-Item -ItemType Directory -Force -Path $dstDir | Out-Null
  Get-ChildItem -Path $srcDir -File | ForEach-Object { Copy-Item $_.FullName $dstDir -Force }
}
Copy-Item (Join-Path $RepoRoot 'core\AGENTS.md') (Join-Path $AgentOsHome 'AGENTS.md') -Force
Copy-Item (Join-Path $RepoRoot 'core\copilot-instructions-snippet.md') (Join-Path $AgentOsHome 'copilot-instructions-snippet.md') -Force
Copy-Item (Join-Path $RepoRoot 'core\models.example.json') (Join-Path $AgentOsHome 'models.example.json') -Force
Write-Output "  [ok] Runtime verifiers, cockpit, hooks & spawner -> $AgentOsHome"

# 4b. Append Dual-Plane reflex to ~/.copilot/copilot-instructions.md if absent
$ciPath = Join-Path $CopilotHome 'copilot-instructions.md'
$snippetPath = Join-Path $RepoRoot 'core\copilot-instructions-snippet.md'
if (Test-Path $snippetPath) {
  $ciExisting = if (Test-Path $ciPath) { Get-Content $ciPath -Raw } else { '' }
  if ($ciExisting -notlike '*Dual-Plane Orchestration*') {
    $snippet = Get-Content $snippetPath -Raw
    Add-Content -Path $ciPath -Value ("`r`n" + $snippet) -Encoding UTF8
    Write-Output "  [ok] Added Dual-Plane orchestration reflex -> $ciPath"
  }
}

# 5. Safely merge subagents.agents routing into ~/.copilot/settings.json (with backup)
if (-not $SkipSettingsMerge) {
  $settingsPath = Join-Path $CopilotHome 'settings.json'
  $pyCode = @'
import json, pathlib, shutil, sys
from datetime import datetime, timezone

settings_path = pathlib.Path(sys.argv[1])
models_path = pathlib.Path(sys.argv[2])
settings_path.parent.mkdir(parents=True, exist_ok=True)
data = {}
if settings_path.exists():
    raw = settings_path.read_text(encoding='utf-8').strip()
    if raw:
        data = json.loads(raw)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    shutil.copy2(settings_path, settings_path.with_suffix(f'.json.bak.{stamp}'))

preset = json.loads(models_path.read_text(encoding='utf-8'))
preset_sub = preset.get('subagents', {})

data.setdefault('experimental', True)
data.setdefault('showReasoning', True)
sub = data.setdefault('subagents', {})
sub.setdefault('maxConcurrency', preset_sub.get('maxConcurrency', 4))
sub.setdefault('contextManagementTools', preset_sub.get('contextManagementTools', True))
agents = sub.setdefault('agents', {})
for k, v in preset_sub.get('agents', {}).items():
    agents.setdefault(k, v)

settings_path.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
print(f'  [ok] Merged subagents config -> {settings_path}')
'@
  $pyCode | python -B - $settingsPath $ModelsFile
}

Write-Output "Install complete. Open a new Copilot CLI session and run /subagents to pin your preferred models per role."
