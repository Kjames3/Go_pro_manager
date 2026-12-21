# Installs everything needed to run the GoPro manager. Safe to run again.
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

function Find-Python {
    # The GoPro libraries need Python 3.11 to 3.13.
    $candidates = @(
        @('py', '-3.13'), @('py', '-3.12'), @('py', '-3.11'), @('python'),
        @("$env:LOCALAPPDATA\Programs\Python\Python313\python.exe")
    )
    foreach ($c in $candidates) {
        try {
            $exe = $c[0]; $extra = @($c | Select-Object -Skip 1)
            $v = & $exe @extra -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
            if ($LASTEXITCODE -eq 0 -and $v -in @('3.11', '3.12', '3.13')) { return ,$c }
        } catch { }
    }
    return $null
}

$python = Find-Python
if (-not $python) {
    Write-Host 'Python 3.11-3.13 not found. Installing Python 3.13 with winget...'
    winget install -e --id Python.Python.3.13 --accept-package-agreements --accept-source-agreements
    $python = Find-Python
    if (-not $python) { throw 'Python was installed but is not visible yet. Close this window, open a new one and run install.cmd again.' }
}
$exe = $python[0]; $extra = @($python | Select-Object -Skip 1)

if (-not (Test-Path .venv\Scripts\python.exe)) {
    Write-Host 'Creating the Python environment...'
    & $exe @extra -m venv .venv
}
Write-Host 'Installing the libraries (a few minutes the first time)...'
& .venv\Scripts\python.exe -m pip install --quiet --upgrade pip
& .venv\Scripts\python.exe -m pip install --quiet -r requirements.txt
if ($LASTEXITCODE -ne 0) { throw 'Installing the libraries failed.' }
& .venv\Scripts\python.exe -c "import cv2, open_gopro" 
if ($LASTEXITCODE -ne 0) { throw 'The libraries did not install correctly.' }

Write-Host ''
Write-Host 'Installed. Next:'
Write-Host '  1. Turn the cameras on, put each one in pairing mode (Preferences > Wireless Connections'
Write-Host '     > Connect Device > GoPro Quik app), and connect this laptop to the router.'
Write-Host '  2. .\gopro scan                          (shows each camera''s 4-digit ID)'
Write-Host '  3. .\gopro setup Cam1 --serial 1234      (one camera at a time, use its ID)'
Write-Host '  4. .\gopro run                           (live view and recording)'
