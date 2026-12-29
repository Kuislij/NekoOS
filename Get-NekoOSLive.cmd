@echo off
rem Interactive Live ISO download. No build, VM or USB writes.
powershell.exe -NoLogo -NoProfile -STA -File "%~dp0Get-NekoOSLive.ps1"
if errorlevel 1 (
    echo Check GitHub CLI, Windows PowerShell and docs/live-iso.md.
    pause
    exit /b 1
)
