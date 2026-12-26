# Reproducible local environment setup for Universal Offline Document Intelligence System.
# Everything is installed strictly inside the project root (d:\New folder\ocr).

$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $PSScriptRoot
$VenvDir = Join-Path $ProjectRoot ".venv"
$CacheRoot = Join-Path $ProjectRoot ".cache"
$PipCache = Join-Path $CacheRoot "pip"
$LockFile = Join-Path $ProjectRoot "requirements.lock"
$WheelsDir = Join-Path $ProjectRoot "offline_packages\wheels"

$Dirs = @(
    ".cache\pip", ".cache\hf", ".cache\paddle", ".cache\tmp",
    "config",
    "models\llm", "models\embeddings", "models\paddleocr", "models\tesseract", "models\layout",
    "data\originals", "data\rendered_pages", "data\extracted", "data\indexes", "data\exports", "data\temp",
    "offline_packages\wheels", "offline_packages\system_installers",
    "scripts",
    "benchmarks\documents", "benchmarks\ground_truth", "benchmarks\reports",
    "docs"
)

foreach ($d in $Dirs) {
    New-Item -ItemType Directory -Force -Path (Join-Path $ProjectRoot $d) | Out-Null
}

# Isolate caches inside project root
$env:PIP_CACHE_DIR = $PipCache
$env:HF_HOME = Join-Path $CacheRoot "hf"
$env:PADDLE_HOME = Join-Path $CacheRoot "paddle"
$env:TMP = Join-Path $CacheRoot "tmp"
$env:TEMP = Join-Path $CacheRoot "tmp"

if (-not (Test-Path (Join-Path $VenvDir "Scripts\python.exe"))) {
    Write-Host "Creating virtual environment at $VenvDir ..."
    python -m venv $VenvDir
}

$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
$VenvPip = Join-Path $VenvDir "Scripts\pip.exe"

Write-Host "Using Python: $VenvPython"
& $VenvPython --version

if (Test-Path $LockFile) {
    if ((Test-Path $WheelsDir) -and ((Get-ChildItem $WheelsDir -Filter "*.whl").Count -gt 0)) {
        Write-Host "Installing from local offline wheels in $WheelsDir ..."
        & $VenvPip install --no-index --find-links $WheelsDir -r $LockFile
    } else {
        Write-Host "Installing from requirements.lock (cache: $PipCache) ..."
        & $VenvPip install -r $LockFile
    }
} else {
    Write-Host "requirements.lock not found. Please install packages and generate requirements.lock."
    exit 1
}

Write-Host "Running offline verification..."
& $VenvPython (Join-Path $ProjectRoot "scripts\verify_offline.py")
