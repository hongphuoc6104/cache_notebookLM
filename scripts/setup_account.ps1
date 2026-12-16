#Requires -Version 5.1
$ErrorActionPreference = "Stop"
$ScriptsDir = Split-Path -Parent $MyInvocation.MyCommand.Definition
$PluginDir = Split-Path -Parent $ScriptsDir
$VenvPy = Join-Path $PluginDir ".venv\Scripts\python.exe"
$Target = Join-Path $ScriptsDir "setup_account.py"

if (Test-Path $VenvPy) {
    & $VenvPy $Target @args
    exit $LASTEXITCODE
}
if (Get-Command py -ErrorAction SilentlyContinue) {
    & py -3 $Target @args
    exit $LASTEXITCODE
}
& python $Target @args
exit $LASTEXITCODE
