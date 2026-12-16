#Requires -Version 5.1
<#
.SYNOPSIS
    Thin Windows PowerShell wrapper around cross-OS install.py.
.EXAMPLE
    .\install.ps1
    .\install.ps1 --account
    .\install.ps1 --agent all
#>
$ErrorActionPreference = "Stop"
$RepoDir = Split-Path -Parent $MyInvocation.MyCommand.Definition
$InstallPy = Join-Path $RepoDir "install.py"

function Find-Python3 {
    # Prefer `py -3` (official Python Launcher for Windows; avoids WindowsApps Store stub)
    if (Get-Command py -ErrorAction SilentlyContinue) {
        & py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)" 2>$null
        if ($LASTEXITCODE -eq 0) {
            return @("py", "-3")
        }
    }
    foreach ($candidate in @("python", "python3")) {
        if (Get-Command $candidate -ErrorAction SilentlyContinue) {
            & $candidate -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)" 2>$null
            if ($LASTEXITCODE -eq 0) {
                return @($candidate)
            }
        }
    }
    return $null
}

$PyCmd = Find-Python3
if (-not $PyCmd) {
    [Console]::Error.WriteLine("[install.ps1] Error: Python 3.9+ not found. Install Python from https://www.python.org/downloads/ or via 'winget install Python.Python.3.12'.")
    exit 1
}

if ($PyCmd.Count -gt 1) {
    & $PyCmd[0] $PyCmd[1] $InstallPy @args
} else {
    & $PyCmd[0] $InstallPy @args
}
exit $LASTEXITCODE
