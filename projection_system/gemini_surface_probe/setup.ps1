param([string]$PythonExe = '', [switch]$ScenarioPC)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$environmentPath = Join-Path $projectRoot '.venv-gemini'
$environmentPython = Join-Path $environmentPath 'Scripts\python.exe'
$constraintsPath = Join-Path $PSScriptRoot 'constraints-windows-py312.txt'
if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) {
    throw 'This installer supports Windows x64 only.'
}
if (-not (Test-Path -LiteralPath $constraintsPath -PathType Leaf)) {
    throw 'constraints-windows-py312.txt is missing. Restore the complete projection_system folder.'
}

function Test-CompatiblePython([string]$Candidate) {
    if (-not $Candidate) { return $false }
    try {
        # No embedded quotes: Windows PowerShell 5 strips them in native arguments.
        & $Candidate -I -B -c 'import sys, sysconfig, tkinter, venv; sys.exit(0 if sys.version_info[:2] == (3,12) and sysconfig.get_platform() == sys.argv[1] else 1)' win-amd64 2>$null
        return ($LASTEXITCODE -eq 0)
    } catch { return $false }
}

if (-not (Test-Path -LiteralPath $environmentPython)) {
    $bootstrapPython = $null
    if ($PythonExe) {
        if (-not (Test-CompatiblePython $PythonExe)) {
            throw 'The supplied interpreter must be Python 3.12 x64 with Tcl/Tk and venv.'
        }
        $bootstrapPython = $PythonExe
    } else {
        foreach ($candidate in @(
            "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe",
            "$env:ProgramFiles\Python312\python.exe"
        )) {
            if ((Test-Path -LiteralPath $candidate -PathType Leaf) -and (Test-CompatiblePython $candidate)) {
                $bootstrapPython = $candidate
                break
            }
        }
        if (-not $bootstrapPython -and (Get-Command py -ErrorAction SilentlyContinue)) {
            try {
                $candidatePath = & py -3.12 -c 'import sys; print(sys.executable)' 2>$null
                if ($LASTEXITCODE -eq 0 -and (Test-CompatiblePython $candidatePath)) {
                    $bootstrapPython = $candidatePath
                }
            } catch { }
        }
        if (-not $bootstrapPython) {
            foreach ($cmd in (Get-Command python.exe -All -CommandType Application -ErrorAction SilentlyContinue)) {
                if ($cmd.Source -like '*\WindowsApps\python.exe') { continue }
                if (Test-CompatiblePython $cmd.Source) {
                    $bootstrapPython = $cmd.Source
                    break
                }
            }
        }
    }
    if (-not $bootstrapPython) {
        throw 'Install Python 3.12 x64 with Tcl/Tk and pip from python.org, or specify -PythonExe <path-to-python.exe>.'
    }
    Write-Host "Creating isolated environment: $environmentPath"
    & $bootstrapPython -m venv $environmentPath
    if ($LASTEXITCODE -ne 0) { throw 'Creating the environment failed.' }
}

if (-not (Test-CompatiblePython $environmentPython)) {
    throw 'The existing .venv-gemini is not a working Python 3.12 x64 environment. See README troubleshooting.'
}
& $environmentPython -m pip install --no-cache-dir --upgrade --constraint $constraintsPath pip setuptools
if ($LASTEXITCODE -ne 0) { throw 'Installing the pinned packaging tools failed. Check internet access and the error above.' }
$packageArgs = @('--constraint', $constraintsPath, '-r', (Join-Path $PSScriptRoot 'requirements.txt'))
if ($ScenarioPC) {
    # Install every package in the recorded environment, including PyAV for audio.
    $packageArgs = @('--only-binary=:all:', '-r', $constraintsPath)
}
& $environmentPython -m pip install --no-cache-dir @packageArgs
if ($LASTEXITCODE -ne 0) { throw 'Package installation failed. Check internet access and the error above.' }
& $environmentPython -m pip check
if ($LASTEXITCODE -ne 0) { throw 'Installed dependencies are inconsistent. Review the pip check output above.' }
& $environmentPython (Join-Path $PSScriptRoot 'prepare_model.py') --model all
if ($LASTEXITCODE -ne 0) { throw 'Model preparation failed. Check internet access and the error above.' }
$doctorArgs = @()
if ($ScenarioPC) {
    # The RGB camera workflow uses this separate SDK. Keep 2.1.3 in the venv.
    $rgbPath = Join-Path $projectRoot '.runtime\orbbec-2.0.15'
    & $environmentPython -m pip install --no-cache-dir --no-deps --only-binary=:all: --upgrade --target $rgbPath 'pyorbbecsdk2==2.0.15'
    if ($LASTEXITCODE -ne 0) { throw 'Installing the scenario RGB SDK failed.' }
    $doctorArgs = @('--scenario-pc')
}
& $environmentPython -X utf8 (Join-Path $projectRoot 'doctor_windows.py') @doctorArgs
if ($LASTEXITCODE -ne 0) { throw 'Environment validation failed. Review the doctor report above.' }
if (-not $ScenarioPC) {
    Write-Host 'Ready. Run projection_system\run_windows.cmd to open the unified scenario workbench.'
}
Write-Host 'This check does not confirm the physical camera/projector placement. Calibrate on this PC before projection.'
