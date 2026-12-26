@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"
set "NO_PAUSE="
set "BUILD_ARGS="
for %%A in (%*) do (
    if /i "%%~A"=="--no-pause" (
        set "NO_PAUSE=1"
    ) else (
        set "BUILD_ARGS=!BUILD_ARGS! %%A"
    )
)
echo Building FLUX for Windows x64. This does not publish a release.
py -3.13 -V >nul 2>&1
if errorlevel 1 (
    python scripts\windows\build.py !BUILD_ARGS!
) else (
    py -3.13 scripts\windows\build.py !BUILD_ARGS!
)
set "result=%errorlevel%"
if not "%result%"=="0" echo Build failed. Check the messages above. Requires Python 3.13 x64 and Node.js 24 with npm.
if not defined NO_PAUSE pause
exit /b %result%
