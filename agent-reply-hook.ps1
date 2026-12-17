param([Parameter(Mandatory = $true)][ValidateSet('codex', 'claude', 'gemini', 'antigravity')][string]$Agent)

# Only sessions launched by the workbench have a window checkpoint.
if ($env:PROXY_DESK_AGENT_WINDOW_STATE -and $env:PROXY_DESK_REPLY_PYTHON) {
    try {
        $OutputEncoding = [Text.UTF8Encoding]::new($false)
        $payload = [Console]::In.ReadToEnd()
        $payload | & $env:PROXY_DESK_REPLY_PYTHON -I (Join-Path $PSScriptRoot 'agent_reply_signal.py') $Agent
        if ($LASTEXITCODE -eq 0) { exit 0 }
    } catch {}
}
Write-Output '{}'
