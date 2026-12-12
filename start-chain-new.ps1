# Invoked in a separate PowerShell process by start-chain-new.bat.
$ErrorActionPreference = 'Stop'
$config = Join-Path $PSScriptRoot 'chain-new.json'
$coreSettings = Join-Path $PSScriptRoot 'chain-new.xray-path'
$mutex = $null
$locked = $false
$result = 0
try {
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try { $key = [BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($config.ToLowerInvariant()))).Replace('-', '') }
    finally { $sha.Dispose() }
    $mutex = New-Object System.Threading.Mutex($false, "Local\SocksChainStart-$key")
    try { $locked = $mutex.WaitOne(20000) }
    catch [System.Threading.AbandonedMutexException] { $locked = $true }
    if (-not $locked) { throw 'Timed out waiting for another chain startup' }
    if (-not (Test-Path -LiteralPath $config -PathType Leaf)) { throw "Config not found: $config" }
    $localCore = Join-Path $PSScriptRoot 'xray.exe'
    if (Test-Path -LiteralPath $coreSettings -PathType Leaf) {
        $core = (Get-Content -LiteralPath $coreSettings -Raw -Encoding UTF8).Trim()
    } elseif ($env:PROXY_DESK_XRAY) {
        $core = $env:PROXY_DESK_XRAY
    } elseif (Test-Path -LiteralPath $localCore -PathType Leaf) {
        $core = $localCore
    } else {
        $installed = Get-Command xray.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        $legacyCore = 'D:\v2rayN-With-Core\bin\Xray\xray.exe'
        $core = if ($installed) { $installed.Source }
                elseif (Test-Path -LiteralPath $legacyCore -PathType Leaf) { $legacyCore }
                else { $localCore }
    }
    if (-not $core -or -not [IO.Path]::IsPathRooted($core) -or [IO.Path]::GetFileName($core) -ine 'xray.exe') {
        throw "Invalid Xray executable path: $core"
    }
    if (-not (Test-Path -LiteralPath $core -PathType Leaf)) { throw "Xray not found: $core" }
    $ports = @((Get-Content -LiteralPath $config -Raw | ConvertFrom-Json).inbounds | ForEach-Object { [int]$_.port })
    $pattern = '(?i)(?:^|[\s\x22])' + [regex]::Escape($config) + '(?=$|[\s\x22])'
    $existing = @(Get-CimInstance Win32_Process -Filter "Name='xray.exe'" | Where-Object { $_.CommandLine -match $pattern })
    if ($existing.Count -gt 1) { throw 'Multiple chain-new processes found; stop duplicates before retrying' }
    $alreadyRunning = $existing.Count -eq 1
    if ($alreadyRunning) {
        $process = Get-Process -Id $existing[0].ProcessId
    } else {
        $busy = @(Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | Where-Object { $_.LocalPort -in $ports })
        if ($busy.Count) { throw "Ports already in use: $(($busy.LocalPort | Sort-Object -Unique) -join ', '). Stop the existing chain first." }
        & $core run -test -c $config
        if ($LASTEXITCODE -ne 0) { throw 'Xray configuration validation failed' }
        $arguments = 'run -c ' + [char]34 + $config + [char]34
        $process = Start-Process -FilePath $core -ArgumentList $arguments -WindowStyle Hidden -RedirectStandardOutput (Join-Path $PSScriptRoot 'chain-new.log') -RedirectStandardError (Join-Path $PSScriptRoot 'chain-new.err.log') -PassThru
    }
    $deadline = [DateTime]::UtcNow.AddSeconds(10)
    do {
        $process.Refresh()
        if ($process.HasExited) { throw 'chain-new exited; see chain-new.err.log' }
        $listeners = @(Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | Where-Object { $_.OwningProcess -eq $process.Id })
        $missing = @($ports | Where-Object { $_ -notin $listeners.LocalPort })
        if (-not $missing.Count) { break }
        if ([DateTime]::UtcNow -ge $deadline) { throw "chain-new ports not ready: $($missing -join ', '); see chain-new.err.log" }
        Start-Sleep -Milliseconds 200
    } while ($true)
    if ($alreadyRunning) { "chain-new already running and ready (PID $($process.Id))" }
    else { "chain-new started and ready (PID $($process.Id))" }
} catch {
    Write-Host "ERROR: $($_.Exception.Message)" -ForegroundColor Red
    $result = 1
} finally {
    if ($locked) { $mutex.ReleaseMutex() }
    if ($mutex) { $mutex.Dispose() }
}
exit $result
