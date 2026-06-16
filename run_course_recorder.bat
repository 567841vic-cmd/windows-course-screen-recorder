@echo off
setlocal
set "CODEX_PYTHON=%USERPROFILE%\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe"
set "COURSE_RECORDER_PACKAGES=%USERPROFILE%\Documents\Codex\tools\course-recorder-packages"
set "PATH=%USERPROFILE%\Documents\Codex\tools\ffmpeg\bin;%PATH%"

if exist "%CODEX_PYTHON%" (
    set "PYTHON_EXE=%CODEX_PYTHON%"
) else (
    set "PYTHON_EXE=python"
)

"%PYTHON_EXE%" "%~dp0windows_course_recorder.py"
if errorlevel 1 pause
