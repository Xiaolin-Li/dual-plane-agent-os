# core/launchers/launchers.ps1 — Portable 1-word PowerShell launchers for Dual-Plane Agent OS.
# Dot-sourced from $PROFILE by install.ps1. Works on Windows PowerShell 5.1 and PowerShell 7+.
# Override defaults via env vars: AGENT_OS_PRINCIPAL_MODEL, AGENT_OS_BUILDER_MODEL, AGENT_OS_CLI.

function _agent_os_run_cli {
  param([string[]]$CliArgs)
  $cli = if ($env:AGENT_OS_CLI) { $env:AGENT_OS_CLI } else { 'copilot' }
  if ($cli -like '* *') {
    $parts = $cli -split '\s+'
    $exe = $parts[0]
    $prefix = $parts[1..($parts.Length - 1)]
    & $exe @prefix -- @CliArgs
  } else {
    & $cli @CliArgs
  }
}

# Plane 1 Principal (#1): Gemini 4 Neon · Extra High · Long Context (983K)
function chief {
  $m = if ($env:AGENT_OS_PRINCIPAL_MODEL) { $env:AGENT_OS_PRINCIPAL_MODEL } else { 'gemini-4-neon' }
  $all = @('--model', $m, '--reasoning-effort', 'xhigh', '--context', 'long_context', '--yolo') + $args
  _agent_os_run_cli -CliArgs $all
}

# Plane 2 Deep Builder (#2): Gemini 4 Neon · High · Long Context (override via AGENT_OS_BUILDER_MODEL)
function eng {
  $m = if ($env:AGENT_OS_BUILDER_MODEL) { $env:AGENT_OS_BUILDER_MODEL } else { 'gemini-4-neon' }
  $all = @('--model', $m, '--reasoning-effort', 'high', '--context', 'long_context', '--yolo') + $args
  _agent_os_run_cli -CliArgs $all
}

# Unified Mission & Deliverable Cockpit (scans current directory by default)
function cockpit {
  $out = Join-Path $env:USERPROFILE '.agent-os\cockpit.html'
  $script = Join-Path $env:USERPROFILE '.agent-os\core\bin\cockpit.py'
  if ($args.Count -gt 0) {
    python $script --html $out @args
  } else {
    python $script --roots (Get-Location).Path --html $out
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
