param(
    [string]$ToolsRoot = "$env:USERPROFILE\Documents\Codex\tools",
    [switch]$SkipFFmpeg,
    [switch]$SkipWhisper
)

$ErrorActionPreference = "Stop"

function Write-Step {
    param([string]$Message)
    Write-Host ""
    Write-Host "==> $Message" -ForegroundColor Cyan
}

function Find-Python {
    $candidates = @()

    if ($env:PYTHON -and (Test-Path -LiteralPath $env:PYTHON)) {
        $candidates += $env:PYTHON
    }

    $codexPython = Join-Path $env:USERPROFILE ".cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe"
    if (Test-Path -LiteralPath $codexPython) {
        $candidates += $codexPython
    }

    $pythonCommand = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($pythonCommand) {
        $candidates += $pythonCommand.Source
    }

    foreach ($candidate in @($candidates | Select-Object -Unique)) {
        try {
            $version = & $candidate -c "import sys; print('.'.join(map(str, sys.version_info[:3])))" 2>$null
            if ($LASTEXITCODE -eq 0 -and $version) {
                return $candidate
            }
        }
        catch {
        }
    }

    throw "Python was not found. Open Codex once so bundled Python is available, or install Python 3.10+."
}

function Add-UserPath {
    param([string]$PathToAdd)

    $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
    if (-not $userPath) {
        $userPath = ""
    }

    $parts = @($userPath -split ";" | Where-Object { $_ -and $_.Trim() })
    $alreadyExists = $false
    foreach ($part in $parts) {
        if ($part.TrimEnd("\") -ieq $PathToAdd.TrimEnd("\")) {
            $alreadyExists = $true
            break
        }
    }

    if (-not $alreadyExists) {
        $newPath = (($parts + $PathToAdd) -join ";")
        [Environment]::SetEnvironmentVariable("Path", $newPath, "User")
        $env:Path = "$PathToAdd;$env:Path"
    }
}

function Send-EnvironmentChanged {
    try {
        Add-Type -Namespace Win32 -Name NativeMethods -MemberDefinition '[System.Runtime.InteropServices.DllImport("user32.dll", SetLastError=true, CharSet=System.Runtime.InteropServices.CharSet.Auto)] public static extern System.IntPtr SendMessageTimeout(System.IntPtr hWnd, uint Msg, System.IntPtr wParam, string lParam, uint fuFlags, uint uTimeout, out System.IntPtr lpdwResult);' -ErrorAction SilentlyContinue
        $result = [IntPtr]::Zero
        [Win32.NativeMethods]::SendMessageTimeout([IntPtr]0xffff, 0x001A, [IntPtr]::Zero, "Environment", 2, 5000, [ref]$result) | Out-Null
    }
    catch {
    }
}

New-Item -ItemType Directory -Force -Path $ToolsRoot | Out-Null

if (-not $SkipFFmpeg) {
    Write-Step "Download and install FFmpeg"
    $ffmpegRoot = Join-Path $ToolsRoot "ffmpeg"
    $ffmpegBin = Join-Path $ffmpegRoot "bin"
    $ffmpegExe = Join-Path $ffmpegBin "ffmpeg.exe"
    $tempRoot = Join-Path ([IO.Path]::GetTempPath()) "course-recorder-ffmpeg"
    $zipPath = Join-Path $tempRoot "ffmpeg-release-essentials.zip"
    $extractDir = Join-Path $tempRoot "extract"

    if (Test-Path -LiteralPath $tempRoot) {
        Remove-Item -LiteralPath $tempRoot -Recurse -Force
    }
    New-Item -ItemType Directory -Force -Path $tempRoot | Out-Null

    Invoke-WebRequest -Uri "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip" -OutFile $zipPath
    Expand-Archive -LiteralPath $zipPath -DestinationPath $extractDir -Force

    $buildDir = Get-ChildItem -LiteralPath $extractDir -Directory |
        Where-Object { Test-Path -LiteralPath (Join-Path $_.FullName "bin\ffmpeg.exe") } |
        Select-Object -First 1

    if (-not $buildDir) {
        throw "The downloaded FFmpeg archive did not contain bin\ffmpeg.exe."
    }

    if (Test-Path -LiteralPath $ffmpegRoot) {
        Remove-Item -LiteralPath $ffmpegRoot -Recurse -Force
    }
    New-Item -ItemType Directory -Force -Path $ffmpegRoot | Out-Null
    Copy-Item -Path (Join-Path $buildDir.FullName "*") -Destination $ffmpegRoot -Recurse -Force
    Add-UserPath $ffmpegBin
    Send-EnvironmentChanged

    & $ffmpegExe -version | Select-Object -First 1
}

if (-not $SkipWhisper) {
    Write-Step "Install faster-whisper and openai-whisper"
    $python = Find-Python
    $packageTarget = Join-Path $ToolsRoot "course-recorder-packages"

    if (Test-Path -LiteralPath $packageTarget) {
        Remove-Item -LiteralPath $packageTarget -Recurse -Force
    }
    New-Item -ItemType Directory -Force -Path $packageTarget | Out-Null

    & $python -m pip install --upgrade --target $packageTarget faster-whisper openai-whisper
    $env:COURSE_RECORDER_PACKAGES = $packageTarget
    $env:PYTHONPATH = $packageTarget
    & $python -c "import faster_whisper, whisper; print('faster-whisper OK'); print('openai-whisper OK')"
}

Write-Step "Install complete"
Write-Host "Tools root: $ToolsRoot"
Write-Host "Run run_course_recorder.bat from this repository to start the recorder."
