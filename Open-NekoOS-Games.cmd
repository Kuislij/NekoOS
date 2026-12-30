@echo off
rem Steam and Discord launchers are available only in the private Linux gaming profile.
wsl.exe -d Ubuntu -u neko --cd /home/neko/src/NekoOS -- bash os arch personal window --games
if errorlevel 1 (
    echo Check Ubuntu, WSLg and docs/steam.md.
    pause
    exit /b 1
)
