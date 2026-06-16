$ErrorActionPreference = "Continue"

$toolsRoot = "$env:USERPROFILE\Documents\Codex\tools"
$ffmpegExe = Join-Path $toolsRoot "ffmpeg\bin\ffmpeg.exe"
$packageTarget = Join-Path $toolsRoot "course-recorder-packages"
$codexPython = Join-Path $env:USERPROFILE ".cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe"

Write-Host "Checking FFmpeg..."
if (Test-Path -LiteralPath $ffmpegExe) {
    & $ffmpegExe -version | Select-Object -First 1
}
else {
    Write-Host "FFmpeg not found: $ffmpegExe" -ForegroundColor Yellow
}

Write-Host ""
Write-Host "Checking Python..."
if (Test-Path -LiteralPath $codexPython) {
    & $codexPython -c "import sys; print(sys.executable); print(sys.version)"
}
else {
    $pythonCommand = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($pythonCommand) {
        & $pythonCommand.Source -c "import sys; print(sys.executable); print(sys.version)"
    }
    else {
        Write-Host "Python not found." -ForegroundColor Yellow
    }
}

Write-Host ""
Write-Host "Checking Whisper packages..."
if (Test-Path -LiteralPath $packageTarget) {
    $env:PYTHONPATH = $packageTarget
    $python = if (Test-Path -LiteralPath $codexPython) { $codexPython } else { "python" }
    & $python -c "import faster_whisper, whisper; print('faster-whisper OK'); print('openai-whisper OK')"
}
else {
    Write-Host "Package directory not found: $packageTarget" -ForegroundColor Yellow
}
