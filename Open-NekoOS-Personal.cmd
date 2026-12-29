@echo off
rem Open the WSLg profile window. Credentials are never command-line arguments.
wsl.exe -d Ubuntu -u neko --cd /home/neko/src/NekoOS -- bash os arch personal window
if errorlevel 1 (
    echo Check Ubuntu, WSLg and docs/personal-profile.md.
    pause
    exit /b 1
)
