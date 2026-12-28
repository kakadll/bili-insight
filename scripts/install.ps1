# bili-insight one-shot installer (PowerShell, Windows)
#
# Creates ./venv, installs the Python dependencies, and downloads the
# offline models (~275 MB). Safe to re-run: every step is skipped when it
# is already done.
#
#   powershell -ExecutionPolicy Bypass -File scripts\install.ps1
#
# Optional arguments:
#   -RefreshModels    re-download models even if they already exist
#   -SkipModels       skip the model download step

param(
    [switch]$RefreshModels,
    [switch]$SkipModels
)

$ErrorActionPreference = "Stop"

# --- locate paths -----------------------------------------------------------
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$skillDir = Split-Path -Parent $scriptDir
$venvDir = Join-Path $skillDir "venv"
$modelsDir = Join-Path $skillDir "models"

function Write-Step($msg) { Write-Host "==> $msg" }

# --- python ---------------------------------------------------------------
Write-Step "Checking Python"
$python = Get-Command python -ErrorAction SilentlyContinue
if (-not $python) {
    Write-Host "ERROR: python not found on PATH. Install Python 3.10+ first." -ForegroundColor Red
    exit 1
}
Write-Host "    using $($python.Source)"
& python --version
if ($LASTEXITCODE -ne 0) {
    Write-Host "ERROR: 'python --version' failed. Is Python installed correctly?" -ForegroundColor Red
    exit 1
}

# --- venv -----------------------------------------------------------------
$vpy = Join-Path $venvDir "Scripts\python.exe"
if (-not (Test-Path $vpy)) {
    Write-Step "Creating venv at $venvDir"
    & python -m venv $venvDir
    if ($LASTEXITCODE -ne 0) {
        Write-Host "ERROR: 'python -m venv' failed. See the message above." -ForegroundColor Red
        exit 1
    }
} else {
    Write-Step "venv already exists, skipping creation"
}

# --- dependencies ---------------------------------------------------------
Write-Step "Installing Python dependencies (sherpa-onnx av imageio-ffmpeg numpy pillow pypinyin)"
& $vpy -m pip install --upgrade pip --quiet
& $vpy -m pip install --upgrade sherpa-onnx av imageio-ffmpeg numpy pillow pypinyin
if ($LASTEXITCODE -ne 0) {
    Write-Host "ERROR: pip install failed. Check your network / package mirror." -ForegroundColor Red
    exit 1
}

# --- models ---------------------------------------------------------------
if (-not $SkipModels) {
    Write-Step "Downloading models (~275 MB, hf-mirror)"
    if ($RefreshModels) {
        & $vpy (Join-Path $scriptDir "download_models.py") --refresh
    } else {
        & $vpy (Join-Path $scriptDir "download_models.py")
    }
    if ($LASTEXITCODE -ne 0) {
        Write-Host "ERROR: model download failed. Re-run with -SkipModels to install only the dependencies." -ForegroundColor Red
        exit 1
    }
} else {
    Write-Step "-SkipModels given, not downloading models"
}

# --- done -----------------------------------------------------------------
Write-Step "Install complete"
Write-Host ""
Write-Host "  venv : $vpy"
Write-Host "  next : (optional) put your Bilibili SESSDATA into:"
Write-Host "         $skillDir\sessdata"
Write-Host ""
Write-Host "  quick check:"
Write-Host "    & '$vpy' scripts\bili_fetch.py meta BV1fUkCz2EZq"
