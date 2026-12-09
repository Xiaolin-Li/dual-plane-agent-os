# core/launchers/launchers.ps1 - Portable 1-word PowerShell launchers for Dual-Plane Agent OS.
# Dot-sourced from $PROFILE by install.ps1. Compatible with Windows PowerShell 5.1 and PowerShell 7+.
# Override defaults via env vars: AGENT_OS_PRINCIPAL_MODEL, AGENT_OS_BUILDER_MODEL, AGENT_OS_CLI.

function _agent_os_run_cli {
  param([string[]]$CliArgs)
  $cli = if ($env:AGENT_OS_CLI) { $env:AGENT_OS_CLI } else { 'copilot' }
  if ($cli -like '* *' -and -not (Test-Path -LiteralPath $cli -PathType Leaf)) {
    $parts = $cli -split '\s+'
    $exe = $parts[0]
    $prefix = $parts[1..($parts.Length - 1)]
    & $exe @prefix -- @CliArgs
  } else {
    & $cli @CliArgs
  }
}

function _agent_os_python {
  if ($env:AGENT_OS_PYTHON -and (Test-Path $env:AGENT_OS_PYTHON)) { return $env:AGENT_OS_PYTHON }
  foreach ($cand in @('python', 'python3')) {
    $cmd = Get-Command $cand -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
  }
  return 'python'
}

function _agent_os_apply_setting($data, $name, [hashtable]$result, $key) {
  $property = $data.PSObject.Properties[$name]
  if ($property -and $property.Value) {
    if ($property.Value -eq 'inherit') { $result[$key] = $null }
    else { $result[$key] = [string]$property.Value }
  }
}

function _agent_os_read_role {
  param(
    [string]$Role = 'deep-builder',
    [string]$FallbackModel = 'gpt-6.2-astra',
    [string]$FallbackEffort = 'xhigh',
    [string]$FallbackContext = 'long_context'
  )
  $copilotHome = if ($env:COPILOT_HOME) { $env:COPILOT_HOME } else { Join-Path $env:USERPROFILE '.copilot' }
  $settingsPath = Join-Path $copilotHome 'settings.json'
  $res = @{ model = $FallbackModel; effort = $FallbackEffort; context = $FallbackContext }
  if (-not (Test-Path $settingsPath)) { return $res }
  try {
    $data = Get-Content -Path $settingsPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $context = $data.PSObject.Properties['contextTier']
    if ($context -and $context.Value -and $context.Value -ne 'inherit') { $res.context = [string]$context.Value }
    $subagents = $data.PSObject.Properties['subagents']
    $agents = if ($subagents -and $subagents.Value -and $subagents.Value.PSObject.Properties['agents']) {
      $subagents.Value.agents
    }
    if ($agents -and $agents.PSObject.Properties[$Role]) {
      $rcfg = $agents.PSObject.Properties[$Role].Value
      _agent_os_apply_setting $rcfg 'model' $res 'model'
      _agent_os_apply_setting $rcfg 'effortLevel' $res 'effort'
      _agent_os_apply_setting $rcfg 'contextTier' $res 'context'
    }
  } catch { }
  return $res
}

function _agent_os_read_principal {
  $homeDir = if ($env:COPILOT_HOME) { $env:COPILOT_HOME } else { Join-Path $env:USERPROFILE '.copilot' }
  $cfg = @{ effort = 'xhigh'; context = 'long_context' }
  try {
    $data = Get-Content -LiteralPath (Join-Path $homeDir 'settings.json') -Raw -Encoding UTF8 -ErrorAction Stop | ConvertFrom-Json
    _agent_os_apply_setting $data 'effortLevel' $cfg 'effort'
    _agent_os_apply_setting $data 'contextTier' $cfg 'context'
  } catch { }
  return $cfg
}

# Plane 1 Principal (#1): top-level routing, independent of subagent settings
function chief {
  $m = if ($env:AGENT_OS_PRINCIPAL_MODEL) { $env:AGENT_OS_PRINCIPAL_MODEL } else { 'gemini-4-neon' }
  $cfg = _agent_os_read_principal
  $all = @('--model', $m)
  if ($cfg.effort) { $all += @('--reasoning-effort', $cfg.effort) }
  if ($cfg.context) { $all += @('--context', $cfg.context) }
  $all += @('--yolo') + $args
  _agent_os_run_cli -CliArgs $all
}

# Plane 2 Deep Builder (#2): follows deep-builder routing in ~/.copilot/settings.json
function eng {
  $cfg = _agent_os_read_role -Role 'deep-builder'
  $m = if ($env:AGENT_OS_BUILDER_MODEL) { $env:AGENT_OS_BUILDER_MODEL } else { $cfg.model }
  $cliArgs = @()
  if ($m) { $cliArgs += @('--model', $m) }
  if ($cfg.effort) { $cliArgs += @('--reasoning-effort', $cfg.effort) }
  if ($cfg.context) { $cliArgs += @('--context', $cfg.context) }
  $cliArgs += @('--yolo') + $args
  $previousRole = $env:AGENT_OS_ROLE
  try {
    $env:AGENT_OS_ROLE = 'builder'
    _agent_os_run_cli -CliArgs $cliArgs
  } finally {
    $env:AGENT_OS_ROLE = $previousRole
  }
}

# Inspect or switch Dual-Plane Agent OS model presets (updates ~/.copilot/settings.json cleanly)
function agent-os-preset {
  $py = _agent_os_python
  $script = Join-Path $env:USERPROFILE '.agent-os\core\bin\set_models.py'
  if ($args.Count -eq 0) {
    & $py -B $script status
  } elseif ($args[0] -in @('status', 'list', 'apply', '-h', '--help')) {
    & $py -B $script @args
  } else {
    & $py -B $script apply @args
  }
}

function agent-os-doctor {
  $py = _agent_os_python
  $script = Join-Path $env:USERPROFILE '.agent-os\core\bin\session_doctor.py'
  & $py -B $script @args
}

# Unified Mission & Deliverable Cockpit (scans current directory by default)
function cockpit {
  $out = Join-Path $env:USERPROFILE '.agent-os\cockpit.html'
  $script = Join-Path $env:USERPROFILE '.agent-os\core\bin\cockpit.py'
  if (-not (Test-Path -LiteralPath $script -PathType Leaf)) {
    Write-Output "Cockpit is optional. Re-run install with --with-optional (-WithOptional on Windows) to enable it."
    $global:LASTEXITCODE = 1
    return
  }
  $py = _agent_os_python
  if ($args.Count -gt 0) {
    & $py -B $script --html $out @args
  } else {
    & $py -B $script --roots (Get-Location).Path --html $out
  }
  if ($LASTEXITCODE -eq 0 -and (Test-Path $out)) {
    Write-Output "Cockpit ready: file:///$($out -replace '\\','/')"
  }
}

# Create an isolated git worktree under ~/wt (outside current workspace root)
function wt-new {
  param(
    [Parameter(Mandatory)][string]$RepoPath,
    [Parameter(Mandatory)][string]$Branch,
    [string]$Name,
    [string]$BaseRef = 'origin/main'
  )
  $repoName = Split-Path -Leaf (Resolve-Path $RepoPath)
  $slug = if ($Name) { $Name } else { ($Branch -replace '[^a-zA-Z0-9._-]', '-') }
  $wtRoot = Join-Path $env:USERPROFILE 'wt'
  $target = Join-Path $wtRoot ("$repoName-$slug")
  New-Item -ItemType Directory -Force -Path $wtRoot | Out-Null
  git -C $RepoPath fetch origin --quiet
  git -C $RepoPath worktree add -b $Branch $target $BaseRef
  if ($LASTEXITCODE -eq 0) {
    Set-Location $target
    Write-Output "Ready in clean worktree: $target"
  }
}
