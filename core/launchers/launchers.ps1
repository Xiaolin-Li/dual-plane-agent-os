# core/launchers/launchers.ps1 - Portable 1-word PowerShell launchers for Dual-Plane Agent OS.
# Dot-sourced from $PROFILE by install.ps1. Compatible with Windows PowerShell 5.1 and PowerShell 7+.
# Override defaults via env vars: AGENT_OS_PRINCIPAL_MODEL, AGENT_OS_BUILDER_MODEL, AGENT_OS_CLI.

function _agent_os_native_args {
  param([string]$Command, [string[]]$CliArgs)
  if ($PSVersionTable.PSVersion -ge [version]'7.3' -and $PSNativeCommandArgumentPassing -ne 'Legacy') {
    return $CliArgs
  }
  $target = Get-Command -Name $Command -ErrorAction Stop | Select-Object -First 1
  if ($target.CommandType -ne 'Application' -or $target.Extension -ne '.exe') { return $CliArgs }
  # Legacy PowerShell flattens argv. Protect empty strings, quotes and trailing
  # backslashes without adding quoting characters to PowerShell function calls.
  foreach ($arg in $CliArgs) {
    if ($arg -eq '') { '""' }
    elseif ($PSVersionTable.PSVersion.Major -eq 5 -and $arg -match '\s') {
      '"' + ($arg -replace '(\\*)"', '$1$1""' -replace '(\\+)\z', '$1$1') + '"'
    } else { $arg -replace '(\\*)"', '$1$1\"' }
  }
}

function _agent_os_run_cli {
  param([string[]]$CliArgs)
  $cli = if ($env:AGENT_OS_CLI) { $env:AGENT_OS_CLI } else { 'copilot' }
  if ($cli -like '* *' -and -not (Test-Path -LiteralPath $cli -PathType Leaf)) {
    $parts = $cli -split '\s+'
    $exe = $parts[0]
    $prefix = $parts[1..($parts.Length - 1)]
    $CliArgs = @(_agent_os_native_args $exe $CliArgs)
    & $exe @prefix -- @CliArgs
  } else {
    $CliArgs = @(_agent_os_native_args $cli $CliArgs)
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

function _agent_os_read_role {
  param([ValidateSet('chief', 'eng', 'deep-builder')][string]$Role = 'deep-builder')
  $launcher = if ($Role -eq 'deep-builder') { 'eng' } else { $Role }
  $py = _agent_os_python
  $script = Join-Path $PSScriptRoot '..\bin\set_models.py'
  $routing = & $py -B $script $launcher
  if ($LASTEXITCODE -ne 0 -or -not $routing) { throw "Cannot resolve $launcher routing." }
  $values = $routing -split "`t"
  $cfg = @{model = $values[0]; effort = $values[1]; context = $values[2]}
  foreach ($key in 'model', 'effort', 'context') {
    if ($cfg[$key] -eq 'inherit') { $cfg[$key] = $null }
  }
  return $cfg
}

function _agent_os_launch_args {
  param([string]$Launcher, [object[]]$UserArgs)
  $cfg = _agent_os_read_role $Launcher
  $values = @($cfg.model, $cfg.effort, $cfg.context)
  $flags = @('--model', '--reasoning-effort', '--context')
  $overrides = @{}
  foreach ($arg in $UserArgs) {
    if ($arg -eq '--') { break }
    $overrides[([string]$arg -split '=', 2)[0]] = $true
  }
  for ($i = 0; $i -lt $flags.Count; $i++) {
    $flag = $flags[$i]
    if ($values[$i] -and -not $overrides.ContainsKey($flag)) {
      $flag
      $values[$i]
    }
  }
  '--yolo'
  $UserArgs
}

# A separately installed host wrapper can outlive an upgrade of the portable core.
function _agent_os_chief_args {
  param([object[]]$UserArgs)
  _agent_os_launch_args chief -UserArgs $UserArgs
}

function chief {
  $cliArgs = @(_agent_os_launch_args chief -UserArgs $args)
  _agent_os_run_cli -CliArgs $cliArgs
}

# Plane 2 Deep Builder (#2): follows deep-builder routing in ~/.copilot/settings.json
function eng {
  $cliArgs = @(_agent_os_launch_args eng -UserArgs $args)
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
