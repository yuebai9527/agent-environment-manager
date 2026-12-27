# Keep the workbench window's last PowerShell working directory.
$global:ProxyDeskWindowCheckpoint = @{
    File = $env:PROXY_DESK_AGENT_WINDOW_STATE
    Cwd = ''
    LastWrite = ''
}
try { $resumeWindow = $env:PROXY_DESK_AGENT_WINDOW_RESTORE | ConvertFrom-Json -ErrorAction Stop }
catch { $resumeWindow = $null }

if ($resumeWindow.cwd) {
    try {
        if (-not [IO.Directory]::Exists($resumeWindow.cwd)) { throw 'Directory not found' }
        Set-Location -LiteralPath $resumeWindow.cwd -ErrorAction Stop
    } catch {
        Write-Warning "Saved working directory is unavailable: $($resumeWindow.cwd)"
    }
}

function global:Write-ProxyDeskWindowCheckpoint {
    $checkpoint = $global:ProxyDeskWindowCheckpoint
    if (-not $checkpoint -or -not [IO.File]::Exists($checkpoint.File)) { return }
    $location = Get-Location
    if ($location.Provider.Name -eq 'FileSystem') { $checkpoint.Cwd = $location.ProviderPath }
    $data = @{cwd = $checkpoint.Cwd} | ConvertTo-Json -Compress
    if ($data -eq $checkpoint.LastWrite) { return }
    $temporary = $checkpoint.File + '.tmp'
    try {
        [IO.File]::WriteAllText($temporary, $data, [Text.UTF8Encoding]::new($false))
        [IO.File]::Replace($temporary, $checkpoint.File, [NullString]::Value)
        $checkpoint.LastWrite = $data
    } catch {
        try { [IO.File]::Delete($temporary) } catch {}
    }
}

$previousProxyDeskPrompt = (Get-Command prompt -CommandType Function).ScriptBlock
$proxyDeskPrompt = {
    $lastNativeExit = $global:LASTEXITCODE
    Write-ProxyDeskWindowCheckpoint
    $global:LASTEXITCODE = $lastNativeExit
    & $previousProxyDeskPrompt
}.GetNewClosure()
Set-Item Function:global:prompt -Value $proxyDeskPrompt
Write-ProxyDeskWindowCheckpoint

function Invoke-ProxyDeskSavedAgent {
    param([string]$Name, [string[]]$Arguments, [string]$Directory, [switch]$StartAgent)
    if (-not $Arguments.Count -and -not $StartAgent) { return }
    if (-not $Arguments) { $Arguments = @() }
    $command = switch ($Name) {
        'codex' { 'codex' }
        'claude' { 'claude' }
        'gemini' { 'gemini' }
        'antigravity' { 'agy' }
    }
    if (-not $command) { return }
    if ($Name -eq 'codex' -and 'resume' -in $Arguments -and
        -not ($Arguments -match '^(?:--config=|-c)?tui\.resume_cwd\s*=')) {
        # Let Codex use the directory saved in the thread if it differs from the shell directory.
        $Arguments = @('-c', "tui.resume_cwd='session'") + $Arguments
    }
    if ($Directory -and -not [IO.Directory]::Exists($Directory)) {
        Write-Warning "Saved Agent directory is unavailable: $Directory"
        return
    }
    if ($Directory) {
        try { Push-Location -LiteralPath $Directory -ErrorAction Stop }
        catch { Write-Warning "Could not enter the saved Agent directory: $Directory"; return }
    }
    $previous = $global:ProxyDeskRunningSavedArguments
    try {
        $global:ProxyDeskRunningSavedArguments = $true
        $executable = Get-Command -Name $command -ErrorAction Stop
        if ($executable.Source -match '\.(cmd|bat)$' -and ($Arguments -match '[&|<>^()%!"\r\n]')) {
            Write-Warning 'These arguments require a native executable or a PowerShell launcher.'
            return
        }
        & $command @Arguments
    } finally {
        $global:ProxyDeskRunningSavedArguments = $previous
        if ($Directory) { Pop-Location }
    }
}
