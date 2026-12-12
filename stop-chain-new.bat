@echo off
setlocal
rem Stop only Xray processes whose command line contains this chain-new.json path.
set "CHAIN_NEW_CONFIG=%~dp0chain-new.json"
powershell -NoProfile -Command "$ErrorActionPreference = 'Stop'; try { $pattern = '(?i)(?:^|[\s\x22])' + [regex]::Escape($env:CHAIN_NEW_CONFIG) + '(?=$|[\s\x22])'; $processes = @(Get-CimInstance Win32_Process -Filter \"Name='xray.exe'\" | Where-Object { $_.CommandLine -match $pattern }); if (-not $processes.Count) { 'chain-new is not running'; exit 0 }; foreach ($process in $processes) { Stop-Process -Id $process.ProcessId -ErrorAction Stop; 'chain-new stopped (PID ' + $process.ProcessId + ')' } } catch { Write-Host ('ERROR: ' + $_.Exception.Message) -ForegroundColor Red; exit 1 }"
exit /b %errorlevel%
