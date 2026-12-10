param([string]$PythonExe = '')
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
        & $Candidate -c 'import sys, struct; sys.exit(0 if sys.version_info[:2] == (3,12) and struct.calcsize("P") == 8 else 1)' 2>$null
        return ($LASTEXITCODE -eq 0)
    } catch { return $false }
}

if (-not (Test-Path -LiteralPath $environmentPython)) {
    $bootstrapPython = $null
    if ($PythonExe) {
        if (-not (Test-CompatiblePython $PythonExe)) {
            throw 'The supplied interpreter must be Python 3.12 (64-bit).'
        }
        $bootstrapPython = $PythonExe
    } else {
        if (Get-Command py -ErrorAction SilentlyContinue) {
            try {
                $candidatePath = & py -3.12 -c 'import sys; print(sys.executable)' 2>$null
                if ($LASTEXITCODE -eq 0 -and (Test-CompatiblePython $candidatePath)) {
                    $bootstrapPython = $candidatePath
                }
            } catch { }
        }
        if (-not $bootstrapPython) {
            $candidateCommand = Get-Command python -ErrorAction SilentlyContinue
            if ($candidateCommand -and (Test-CompatiblePython $candidateCommand.Source)) {
                $bootstrapPython = $candidateCommand.Source
            }
        }
    }
    if (-not $bootstrapPython) {
        throw 'Python 3.12 (64-bit) was not found. Install it from python.org, then run setup.ps1 -PythonExe <path-to-python.exe>.'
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
& $environmentPython -m pip install --no-cache-dir --constraint $constraintsPath -r (Join-Path $PSScriptRoot 'requirements.txt')
if ($LASTEXITCODE -ne 0) { throw 'Package installation failed. Check internet access and the error above.' }
& $environmentPython -m pip check
if ($LASTEXITCODE -ne 0) { throw 'Installed dependencies are inconsistent. Review the pip check output above.' }
& $environmentPython (Join-Path $PSScriptRoot 'prepare_model.py') --model all
if ($LASTEXITCODE -ne 0) { throw 'Model preparation failed. Check internet access and the error above.' }
& $environmentPython -X utf8 (Join-Path $projectRoot 'doctor_windows.py')
if ($LASTEXITCODE -ne 0) { throw 'Environment validation failed. Review the doctor report above.' }
Write-Host 'Ready. Run projection_system\run_windows.cmd to open the unified scenario workbench.'
Write-Host 'This check does not confirm the physical camera/projector placement. Calibrate on this PC before projection.'
