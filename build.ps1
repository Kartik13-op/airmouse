[CmdletBinding()]
param(
    [switch]$NoTest
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$projectRoot = $PSScriptRoot
Set-Location $projectRoot

$venvDir = Join-Path $projectRoot '.venv'
$venvPython = Join-Path $venvDir 'Scripts\python.exe'
$modelPath = Join-Path $projectRoot 'models\hand_landmarker.task'
$modelUrl = 'https://storage.googleapis.com/mediapipe-models/hand_landmarker/hand_landmarker/float16/latest/hand_landmarker.task'
$buildDir = Join-Path $projectRoot 'build'
$distDir = Join-Path $projectRoot 'dist'
$exePath = Join-Path $distDir 'AirMouse.exe'
$appPath = Join-Path $projectRoot 'airmouse_app.py'
$uiDir = Join-Path $projectRoot 'ui'

Write-Host ''
Write-Host '=== AirMouse build ===' -ForegroundColor Cyan

# --- 1. Python 3.11 virtual environment --------------------------------
if (-not (Test-Path $venvPython)) {
    Write-Host 'Creating the Python 3.11 virtual environment...'
    & py -3.11 -c "import sys" 2>$null | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw 'Python 3.11 was not found. Install it with: py install 3.11'
    }
    & py -3.11 -m venv $venvDir
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $venvPython)) {
        throw 'Could not create the .venv environment.'
    }
}

# --- 2. App + build dependencies ---------------------------------------
& $venvPython -c "import mediapipe, cv2, pyautogui, PIL, pyportui, webview, PyInstaller" 2>$null | Out-Null
if ($LASTEXITCODE -ne 0) {
    Write-Host 'Installing app and build dependencies...'
    & $venvPython -m pip install --disable-pip-version-check `
        -r (Join-Path $projectRoot 'requirements.txt') `
        -r (Join-Path $projectRoot 'requirements-build.txt')
    if ($LASTEXITCODE -ne 0) {
        throw 'Package installation failed.'
    }
}
if (-not (Test-Path (Join-Path $uiDir 'index.html'))) {
    throw "Missing UI assets in $uiDir."
}

# --- 3. MediaPipe hand model -------------------------------------------
if (-not (Test-Path $modelPath) -or (Get-Item $modelPath).Length -lt 100000) {
    Write-Host 'Downloading the MediaPipe hand model...'
    New-Item -ItemType Directory -Force -Path (Split-Path $modelPath) | Out-Null
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    Invoke-WebRequest -Uri $modelUrl -OutFile $modelPath -UseBasicParsing
    if (-not (Test-Path $modelPath) -or (Get-Item $modelPath).Length -lt 100000) {
        throw 'Could not download models\hand_landmarker.task.'
    }
}

# --- 4. PyInstaller build ----------------------------------------------
$pyInstallerVersion = & $venvPython -m PyInstaller --version
Write-Host "Building AirMouse.exe with PyInstaller $pyInstallerVersion..."
New-Item -ItemType Directory -Force -Path $buildDir | Out-Null
New-Item -ItemType Directory -Force -Path $distDir | Out-Null
if (Test-Path $exePath) {
    Remove-Item $exePath -Force
}

$pyInstallerArgs = @(
    '-m', 'PyInstaller',
    '--noconfirm',
    '--clean',
    '--onefile',
    '--windowed',
    '--name', 'AirMouse',
    '--specpath', $buildDir,
    '--workpath', (Join-Path $buildDir 'work'),
    '--distpath', $distDir,
    '--paths', $projectRoot,
    '--add-data', "$modelPath;models",
    '--add-data', "$uiDir;ui",
    '--collect-all', 'mediapipe',
    '--collect-all', 'pywinauto',
    '--collect-all', 'comtypes',
    '--collect-all', 'pyportui',
    '--hidden-import', 'webview.platforms.winforms',
    '--hidden-import', 'webview.platforms.edgechromium',
    '--hidden-import', 'webview.platforms.mshtml',
    '--hidden-import', 'webview.platforms.win32',
    '--hidden-import', 'pythonnet',
    '--hidden-import', 'clr_loader',
    $appPath
)
& $venvPython @pyInstallerArgs
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller failed with exit code $LASTEXITCODE."
}
if (-not (Test-Path $exePath)) {
    throw "Build finished but $exePath was not created."
}

# --- 5. Verify the frozen executable -----------------------------------
if (-not $NoTest) {
    Write-Host 'Running the frozen executable self-test...'
    $logPath = Join-Path $buildDir 'selftest.log'
    if (Test-Path $logPath) {
        Remove-Item $logPath -Force
    }
    $env:AIRMOUSE_SELFTEST_LOG = $logPath
    try {
        $process = Start-Process -FilePath $exePath -ArgumentList '--self-test' -Wait -PassThru
    } finally {
        $env:AIRMOUSE_SELFTEST_LOG = $null
    }
    if (Test-Path $logPath) {
        Get-Content $logPath | ForEach-Object { Write-Host "  $_" }
    } else {
        Write-Warning 'The frozen self-test did not write a log file.'
    }
    $passed = (Test-Path $logPath) -and (Select-String -Path $logPath -Pattern '^SELFTEST: OK' -Quiet)
    if (-not $passed -or $process.ExitCode -ne 0) {
        throw "Frozen self-test failed (exit code $($process.ExitCode))."
    }
    Write-Host 'Frozen self-test passed.' -ForegroundColor Green
}

$sizeMb = [math]::Round((Get-Item $exePath).Length / 1MB, 1)
Write-Host ''
Write-Host "Built: $exePath ($sizeMb MB)" -ForegroundColor Green
Write-Host ''
