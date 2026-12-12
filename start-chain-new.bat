@echo off
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0start-chain-new.ps1"
exit /b %errorlevel%
