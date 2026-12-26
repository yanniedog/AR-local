param(
  [ValidateSet("menu", "daily", "force", "rebuild", "dashboard", "schedule", "git-status", "pi-update-status", "db-summary")]
  [string]$Action = "menu"
)

$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ScriptDir

function Get-PythonCommand {
  $python = Get-Command python -ErrorAction SilentlyContinue
  if ($python) { return @{ Exe = $python.Source; Prefix = @() } }
  $py = Get-Command py -ErrorAction SilentlyContinue
  if ($py) { return @{ Exe = $py.Source; Prefix = @("-3") } }
  throw "Python was not found. Install Python 3.10+ or add it to PATH."
}

$cmd = Get-PythonCommand
$arguments = @($cmd.Prefix + @(".\start_here.py", "--action", $Action))
& $cmd.Exe @arguments
if ($Action -in @("pi-update-status", "git-status")) { exit $LASTEXITCODE }
if ($LASTEXITCODE -ne 0) {
  throw "start_here.py failed with exit code $LASTEXITCODE."
}
