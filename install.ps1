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
  [switch]$SkipSettingsMerge,
  [switch]$SkipProfile
)

$ErrorActionPreference = 'Stop'
$RepoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$CopilotHome = Join-Path $TargetHome '.copilot'
$AgentOsHome = Join-Path $TargetHome '.agent-os'
$ClaudeHome  = Join-Path $TargetHome '.claude'
$ModelsFile  = if ($Models) { $Models } else { Join-Path $RepoRoot 'core\models.default.json' }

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

# 4. Install Plane-0 verifiers, contracts, hooks, launchers, cockpit, and Tier-3 spawner into ~/.agent-os/
foreach ($sub in @('core\verifiers', 'core\contracts', 'core\bin', 'core\hooks', 'core\launchers')) {
  $srcDir = Join-Path $RepoRoot $sub
  $dstDir = Join-Path $AgentOsHome $sub
  New-Item -ItemType Directory -Force -Path $dstDir | Out-Null
  Get-ChildItem -Path $srcDir -File | ForEach-Object { Copy-Item $_.FullName $dstDir -Force }
}
Copy-Item (Join-Path $RepoRoot 'core\AGENTS.md') (Join-Path $AgentOsHome 'AGENTS.md') -Force
Copy-Item (Join-Path $RepoRoot 'core\copilot-instructions-snippet.md') (Join-Path $AgentOsHome 'copilot-instructions-snippet.md') -Force
Copy-Item (Join-Path $RepoRoot 'core\models.default.json') (Join-Path $AgentOsHome 'models.default.json') -Force
Write-Output "  [ok] Runtime verifiers, cockpit, hooks, launchers & spawner -> $AgentOsHome"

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
data.setdefault('effortLevel', preset.get('effortLevel', 'xhigh'))
data.setdefault('contextTier', preset.get('contextTier', 'long_context'))
footer = data.setdefault('footer', {})
footer.setdefault('showModelEffort', preset.get('footer', {}).get('showModelEffort', True))

sub = data.setdefault('subagents', {})
sub.setdefault('maxConcurrency', preset_sub.get('maxConcurrency', 4))
sub.setdefault('contextManagementTools', preset_sub.get('contextManagementTools', True))
agents = sub.setdefault('agents', {})
for k, v in preset_sub.get('agents', {}).items():
    cur = agents.get(k)
    if not isinstance(cur, dict) or cur.get('model') in (None, '', 'inherit'):
        agents[k] = dict(v)
    else:
        for fk, fv in v.items():
            cur.setdefault(fk, fv)

settings_path.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
print(f'  [ok] Configured default heterogeneous models -> {settings_path}')
'@
  $pyCode | python -B - $settingsPath $ModelsFile
}

# 6. Wire 1-word PowerShell launchers (chief, eng, cockpit, wt-new) into $PROFILE
if (-not $SkipProfile -and $TargetHome -eq $env:USERPROFILE) {
  $launcherPath = Join-Path $AgentOsHome 'core\launchers\launchers.ps1'
  $marker = '# >>> dual-plane-agent-os core launchers >>>'
  $endMarker = '# <<< dual-plane-agent-os core launchers <<<'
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
    if ($existing -like '*custom launchers*' -or $existing -like '*dual-plane-agent-os*launchers*') {
      Write-Output "  [ok] Launchers already wired -> $prof"
      continue
    }
    Add-Content -Path $prof -Value $block -Encoding UTF8
    Write-Output "  [ok] Wired launchers (chief, eng, cockpit, wt-new) -> $prof"
  }
}

Write-Output "Install complete! Open a new terminal and type: chief (Gemini 4 Neon #1), eng (GPT-6.2 Astra #2), or cockpit."
