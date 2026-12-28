@echo off
rem The managed QEMU installation is separate from VirtualBox.
wsl.exe -d Ubuntu -u neko --cd /home/neko/src/NekoOS -- bash os arch update center
if errorlevel 1 (
    echo Check Ubuntu, WSLg and docs/update-center.md.
    pause
    exit /b 1
)
