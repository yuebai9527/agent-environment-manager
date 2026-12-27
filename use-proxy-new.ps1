param(
    [Parameter(Mandatory = $true)][ValidateNotNullOrEmpty()][string]$ProxyHost,
    [Parameter(Mandatory = $true)][ValidateRange(1, 65535)][int]$SocksPort,
    [Parameter(Mandatory = $true)][ValidateRange(1, 65535)][int]$HttpPort,
    [string]$StartScript = (Join-Path $PSScriptRoot 'start-chain-new.bat'),
    [string]$ExpectedExitIp,
    [switch]$DynamicExit,
    [switch]$VerifySocks,
    [ValidateSet('claude', 'codex', 'gemini', 'antigravity', 'antigravity-acp')][string]$AgentName,
    [string]$AgentHomeBase64,
    [switch]$IsolateAgentLogin,
    [switch]$NativeAgentLogin,
    [string]$DeskLaunchBase64
)

# An interactive WT tab can inherit non-interactive defaults from the workbench launcher.
if ($env:WT_SESSION -and -not [Console]::IsInputRedirected -and -not [Console]::IsOutputRedirected) {
    [Environment]::SetEnvironmentVariable('NO_COLOR', $null, 'Process')
    if (-not $env:TERM -or $env:TERM -eq 'dumb') { $env:TERM = 'xterm-256color' }
    if (-not $env:COLORTERM) { $env:COLORTERM = 'truecolor' }
}

if ($DeskLaunchBase64) {
    # Exports keep user text out of the CMD command line. Reject stale node/port bindings.
    try {
        $plan = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($DeskLaunchBase64)) | ConvertFrom-Json -ErrorAction Stop
        $chain = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'chain-new.json') -Encoding UTF8 -Raw -ErrorAction Stop | ConvertFrom-Json -ErrorAction Stop
        $outbound = @($chain.outbounds | Where-Object { $_.tag -eq $plan.nodeTag -and $_.protocol -eq 'socks' })
        if ($outbound.Count -ne 1 -or $outbound[0].settings.servers[0].address -ne $plan.nodeHost -or
            $outbound[0].settings.servers[0].port -ne $plan.nodePort) { throw 'Node changed. Export the record again.' }
        foreach ($kind in 'socks','http') {
            $port = if ($kind -eq 'socks') { $SocksPort } else { $HttpPort }
            $local = @($chain.inbounds | Where-Object { $_.port -eq $port -and $_.protocol -eq $kind -and $_.listen -eq $ProxyHost })
            $rules = @($chain.routing.rules | Where-Object { $_.inboundTag -contains $local[0].tag })
            if ($local.Count -ne 1 -or $rules.Count -ne 1 -or $rules[0].outboundTag -ne $plan.nodeTag) { throw 'Port changed. Export the record again.' }
        }
        if (-not [IO.Directory]::Exists($plan.cwd)) { throw 'Working directory no longer exists.' }
        $env:PROXY_DESK_AGENT_WINDOW_RESTORE = $plan | ConvertTo-Json -Compress
        $env:PROXY_DESK_AGENT_WINDOW_STATE = $null
        . (Join-Path $PSScriptRoot 'agent-window-session.ps1')
    } catch {
        Write-Host "Launch ERROR: $($_.Exception.Message)" -ForegroundColor Red
        return
    }
} elseif ($env:PROXY_DESK_AGENT_WINDOW -match '^[0-9a-f]{32}$') {
    # Keep the initial title long enough for the workbench to identify this exact window.
    $windowMarker = "ProxyDesk-Agent-$($env:PROXY_DESK_AGENT_WINDOW)"
    try { $Host.UI.RawUI.WindowTitle = $windowMarker } catch {}
    try {
        $registeredWindow = [System.Threading.EventWaitHandle]::OpenExisting("Local\$windowMarker")
        try { [void]$registeredWindow.WaitOne(2200) }
        finally { $registeredWindow.Dispose() }
    } catch {}
    try { $Host.UI.RawUI.WindowTitle = $env:PROXY_DESK_AGENT_WINDOW_LABEL } catch {}
    if ($env:PROXY_DESK_AGENT_WINDOW_STATE) {
        . (Join-Path $PSScriptRoot 'agent-window-session.ps1')
    }
}

if ($IsolateAgentLogin) {
    . (Join-Path $PSScriptRoot 'agent-login-isolation.ps1')
}

function Set-AgentHomeEnvironment {
    param([string]$Name, [string]$EncodedPath, [switch]$IsolateLogin)
    if (-not $Name -or -not $EncodedPath) { throw 'AgentName and AgentHomeBase64 must be supplied together' }
    $environmentName = switch ($Name) {
        'claude' { 'CLAUDE_CONFIG_DIR' }
        'codex' { 'CODEX_HOME' }
        'gemini' { 'GEMINI_CLI_HOME' }
        default { throw 'Unknown agent name' }
    }
    $utf8 = New-Object System.Text.UTF8Encoding($false, $true)
    $agentHomePath = $utf8.GetString([Convert]::FromBase64String($EncodedPath))
    if (-not ($agentHomePath -match '^(?:[A-Za-z]:[\\/]|\\\\[^\\]+\\[^\\]+)') -or $agentHomePath -match '[\x00-\x1f<>"|?*]') {
        throw 'Agent configuration directory must be an absolute Windows path'
    }
    if ($NativeAgentLogin -and -not [IO.Directory]::Exists($agentHomePath)) { throw 'Registered profile is missing.' }
    [System.IO.Directory]::CreateDirectory($agentHomePath) | Out-Null
    [Environment]::SetEnvironmentVariable($environmentName, $agentHomePath, 'Process')
    if ($IsolateLogin) { Initialize-AgentLoginIsolation -Name $Name -ProfilePath $agentHomePath }
    $agentDisplayName = switch ($Name) {
        'claude' { 'Claude Code' }
        'codex' { 'Codex' }
        'gemini' { 'Gemini CLI' }
    }
    Write-Host "Agent: $agentDisplayName / $environmentName=$agentHomePath" -ForegroundColor Cyan
    if ($Name -eq 'gemini') {
        Write-Host "Gemini configuration: $(Join-Path $agentHomePath '.gemini')" -ForegroundColor Cyan
    }
}

if ($AgentName -eq 'antigravity') {
    if ($AgentHomeBase64 -or $IsolateAgentLogin) {
        Write-Host 'Agent ERROR: Antigravity CLI uses the Windows account login.' -ForegroundColor Red
        return
    }
    function global:agy {
        $command = Get-Command -Name agy.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        $executable = if ($command) { $command.Source } else { Join-Path $env:LOCALAPPDATA 'agy\bin\agy.exe' }
        if (-not [IO.File]::Exists($executable)) {
            $global:LASTEXITCODE = 1
            Write-Host 'Agent ERROR: Install Antigravity CLI (agy.exe) and try again.' -ForegroundColor Red
            return
        }
        & $executable @args
    }
    Write-Host 'Agent: Antigravity CLI / agy (uses current Windows account)' -ForegroundColor Cyan
} elseif ($AgentName -eq 'antigravity-acp') {
    try {
        $agentProfilePath = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($AgentHomeBase64))
        $helper = Join-Path $PSScriptRoot 'antigravity_acp.py'
        if (-not $agentProfilePath -or -not [IO.File]::Exists($helper)) { throw 'Antigravity ACP launcher or profile is missing.' }
        $login = {
            $python = Get-Command python.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
            if ($python) { & $python.Source -I $helper $AgentHomeBase64 $SocksPort $HttpPort --login --proxy-host $ProxyHost.Trim('[]') }
            else { & py.exe -3 -I $helper $AgentHomeBase64 $SocksPort $HttpPort --login --proxy-host $ProxyHost.Trim('[]') }
        }.GetNewClosure()
        Set-Item -Path 'Function:global:agy-acp-login' -Value $login
        Write-Host "Agent: Antigravity ACP / Profile=$agentProfilePath" -ForegroundColor Cyan
        Write-Host 'Run agy-acp-login after proxy verification to sign in to this profile.' -ForegroundColor Cyan
    } catch {
        Write-Host "Agent ERROR: $($_.Exception.Message)" -ForegroundColor Red
        return
    }
} elseif ($AgentName -or $AgentHomeBase64) {
    try { Set-AgentHomeEnvironment -Name $AgentName -EncodedPath $AgentHomeBase64 -IsolateLogin:$IsolateAgentLogin }
    catch {
        Write-Host "Agent ERROR: $($_.Exception.Message)" -ForegroundColor Red
        return
    }
}

function Test-ProxyPort {
    param([int]$Port)
    $client = New-Object System.Net.Sockets.TcpClient
    try { return $client.ConnectAsync($ProxyHost.Trim('[]'), $Port).Wait(300) -and $client.Connected }
    catch { return $false }
    finally { $client.Dispose() }
}

function Invoke-ProxyRequest {
    param([string]$ProxyUrl, [string]$Url)
    $bodyFile = $null
    $errorFile = $null
    try {
        $bodyFile = [System.IO.Path]::GetTempFileName()
        $errorFile = [System.IO.Path]::GetTempFileName()
        # Explicit proxy/bypass settings override inherited environment variables.
        # curl writes UTF-8 directly to disk, avoiding Windows PowerShell encoding issues.
        & curl.exe --disable --proxy $ProxyUrl --noproxy 'localhost,127.0.0.1' --fail --silent --show-error --connect-timeout 5 --max-time 12 --output $bodyFile --stderr $errorFile $Url
        $code = $LASTEXITCODE
        $detail = [System.IO.File]::ReadAllText($errorFile, [System.Text.Encoding]::UTF8).Trim()
        if ($code -ne 0) {
            $category = switch ($code) {
                5 { 'proxy DNS failure' }
                6 { 'target DNS failure' }
                7 { 'connection failed' }
                22 { 'HTTP error' }
                28 { 'request timed out' }
                35 { 'TLS handshake failed' }
                60 { 'TLS certificate verification failed' }
                97 { 'proxy handshake failed' }
                default { 'request failed' }
            }
            throw "$Url via ${ProxyUrl}: $category (curl $code). $detail"
        }
        return [System.IO.File]::ReadAllText($bodyFile, [System.Text.Encoding]::UTF8).Trim()
    } finally {
        foreach ($tempFile in @($bodyFile, $errorFile)) {
            if ($tempFile -and (Test-Path -LiteralPath $tempFile)) { Remove-Item -LiteralPath $tempFile -Force }
        }
    }
}

function Get-ProxyExitIp {
    param([string]$ProxyUrl)
    $failures = @()
    foreach ($endpoint in @('https://api.ipify.org', 'https://checkip.amazonaws.com')) {
        try {
            $text = Invoke-ProxyRequest -ProxyUrl $ProxyUrl -Url $endpoint
            $address = $null
            if (-not [System.Net.IPAddress]::TryParse($text, [ref]$address)) { throw "$endpoint returned an invalid IP address" }
            return $address.ToString()
        } catch { $failures += $_.Exception.Message }
    }
    throw ($failures -join "`n")
}

$proxyUrlHost = $ProxyHost
if ($ProxyHost.Contains(':') -and -not $ProxyHost.StartsWith('[')) { $proxyUrlHost = "[$ProxyHost]" }
$httpProxyUrl = "http://${proxyUrlHost}:$HttpPort"
$socksProxyUrl = "socks5://${proxyUrlHost}:$SocksPort"
$env:ALL_PROXY = $socksProxyUrl
$env:HTTP_PROXY = $httpProxyUrl
$env:HTTPS_PROXY = $httpProxyUrl
if ($AgentName -eq 'antigravity') {
    $env:NO_PROXY = 'localhost,127.0.0.1,::1'
}

try {
    if ($ExpectedExitIp) {
        if ($DynamicExit) { throw 'ExpectedExitIp and DynamicExit cannot be used together' }
        $expectedAddress = $null
        if (-not [System.Net.IPAddress]::TryParse($ExpectedExitIp, [ref]$expectedAddress)) { throw 'ExpectedExitIp is not a valid IP address' }
        $ExpectedExitIp = $expectedAddress.ToString()
    }
    if (-not (Get-Command curl.exe -ErrorAction SilentlyContinue)) { throw 'curl.exe is unavailable' }
    $portsToCheck = @($HttpPort)
    if ($VerifySocks) { $portsToCheck += $SocksPort }
    $portsReady = @($portsToCheck | Where-Object { -not (Test-ProxyPort -Port $_) }).Count -eq 0
    if (-not $portsReady -and $StartScript) {
        if (-not (Test-Path -LiteralPath $StartScript -PathType Leaf)) { throw "Startup script not found: $StartScript" }
        # Do not capture startup output: the background Xray must not inherit a captured pipe.
        $global:LASTEXITCODE = 0
        & $StartScript
        if (-not $?) { throw "Startup script failed (exit $LASTEXITCODE): $StartScript" }
        if ($LASTEXITCODE -ne 0) { throw "Startup script failed (exit $LASTEXITCODE): $StartScript" }
    }
    $deadline = [DateTime]::UtcNow.AddSeconds(10)
    do {
        $missingPorts = @($portsToCheck | Where-Object { -not (Test-ProxyPort -Port $_) })
        if (-not $missingPorts.Count) { break }
        if ([DateTime]::UtcNow -ge $deadline) { throw "Proxy ports not ready: $($missingPorts -join ', ') on $ProxyHost" }
        Start-Sleep -Milliseconds 200
    } while ($true)

    $proxyExitIp = Get-ProxyExitIp -ProxyUrl $httpProxyUrl
    try { $Host.UI.RawUI.WindowTitle = $proxyExitIp }
    catch { Write-Warning "Could not set window title: $($_.Exception.Message)" }
    if ($ExpectedExitIp -and $proxyExitIp -ne $ExpectedExitIp) { throw "HTTP exit mismatch: expected $ExpectedExitIp, actual $proxyExitIp" }
    $socksExitIp = $null
    if ($VerifySocks) {
        $socksExitIp = Get-ProxyExitIp -ProxyUrl $socksProxyUrl
        if (-not $DynamicExit -and $socksExitIp -ne $proxyExitIp) { throw "Exit mismatch: HTTP $proxyExitIp, SOCKS $socksExitIp" }
    }
    if ($DynamicExit) {
        $exits = "HTTP exit $proxyExitIp"
        if ($VerifySocks) { $exits += " / SOCKS exit $socksExitIp" }
        Write-Host "Proxy: connection verified ($exits; no fixed exit IP configured)" -ForegroundColor Green
    } else {
        $verified = if ($VerifySocks) { 'HTTP + SOCKS verified' } else { 'HTTP verified; SOCKS not tested' }
        Write-Host "Proxy: verified exit $proxyExitIp (host $ProxyHost / socks $SocksPort / http $HttpPort; $verified)" -ForegroundColor Green
    }
} catch {
    Write-Host "Proxy ERROR: $($_.Exception.Message)" -ForegroundColor Red
    return
}

try {
    $ipInfoText = Invoke-ProxyRequest -ProxyUrl $httpProxyUrl -Url 'https://myip.ipip.net'
    if ($ipInfoText -notmatch '^当前\s*IP[：:]\s*(?<ip>\S+)\s+来自于[：:]\s*(?<info>[^\r\n]+)$') { throw 'unrecognized response' }
    $info = $Matches.info.Trim()
    $ipInfoAddress = $null
    if (-not [System.Net.IPAddress]::TryParse($Matches.ip, [ref]$ipInfoAddress) -or $ipInfoAddress.ToString() -ne $proxyExitIp) { throw 'IPIP returned a different exit IP' }
    Write-Host "属地/运营商：$info（来源：myip.ipip.net）" -ForegroundColor Green
} catch {
    Write-Host "IPIP 属地/运营商查询失败：$($_.Exception.Message)；出口 IP 已通过验证。" -ForegroundColor Yellow
}

if (-not $NativeAgentLogin -and $env:PROXY_DESK_AGENT_WINDOW_STATE -and $env:PROXY_DESK_REPLY_PYTHON -and
    $AgentName -in @('codex', 'claude', 'gemini', 'antigravity')) {
    $replyProfile = switch ($AgentName) {
        'codex' { $env:CODEX_HOME }
        'claude' { $env:CLAUDE_CONFIG_DIR }
        'gemini' { $env:GEMINI_CLI_HOME }
        default { '-' }
    }
    if ($replyProfile -and [IO.File]::Exists($env:PROXY_DESK_REPLY_PYTHON)) {
        $replyHelper = Join-Path $PSScriptRoot 'agent_reply_signal.py'
        if ([IO.File]::Exists($replyHelper)) {
            & $env:PROXY_DESK_REPLY_PYTHON -I $replyHelper --install $AgentName $replyProfile
            if ($LASTEXITCODE -ne 0) { Write-Warning 'Could not set up reply notifications for this Agent profile.' }
        }
    }
}

if ($resumeWindow.launchArgs.Count -or $resumeWindow.startAgent) {
    if ($IsolateAgentLogin -or $NativeAgentLogin -or $AgentName -eq 'antigravity') {
        $agentDirectory = if ($resumeWindow.argumentCwd) { $resumeWindow.argumentCwd } else { $resumeWindow.cwd }
        Invoke-ProxyDeskSavedAgent -Name $AgentName -Arguments $resumeWindow.launchArgs -Directory $agentDirectory -StartAgent:([bool]$resumeWindow.startAgent)
    } else {
        Write-Warning 'Saved launch arguments require an isolated Agent launcher.'
    }
}
