# Process-scoped login isolation for newly generated Agent launchers.
# Does not modify Windows user/machine environment or existing credential stores.
function Initialize-AgentLoginIsolation {
    param([string]$Name, [string]$ProfilePath)

    $configuration = switch ($Name) {
        'claude' { Join-Path $ProfilePath 'settings.json' }
        'codex' { Join-Path $ProfilePath 'config.toml' }
        'gemini' { Join-Path $ProfilePath '.gemini\settings.json' }
    }
    if (-not $configuration -or -not [IO.File]::Exists($configuration)) {
        throw 'Agent login configuration is missing; generate a new Agent BAT.'
    }

    $environmentName = switch ($Name) {
        'claude' { 'CLAUDE_CONFIG_DIR' }
        'codex' { 'CODEX_HOME' }
        'gemini' { 'GEMINI_CLI_HOME' }
    }
    $credentialVariables = switch ($Name) {
        'claude' { @('ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'ANTHROPIC_BASE_URL',
            'ANTHROPIC_PROFILE', 'ANTHROPIC_CONFIG_DIR', 'CLAUDE_CODE_OAUTH_TOKEN',
            'CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR', 'CLAUDE_CODE_API_KEY_FILE_DESCRIPTOR',
            'CLAUDE_SECURESTORAGE_CONFIG_DIR', 'CLAUDE_CODE_FORCE_WINDOWS_CREDMAN',
            'CLAUDE_CODE_USE_BEDROCK', 'CLAUDE_CODE_USE_VERTEX', 'CLAUDE_CODE_USE_FOUNDRY') }
        'codex' { @('OPENAI_API_KEY', 'CODEX_API_KEY', 'CODEX_ACCESS_TOKEN',
            'OPENAI_IDENTITY_TOKEN_FILE', 'OPENAI_FEDERATION_RULE_ID', 'OPENAI_WORKLOAD_IDENTITY_CONTEXT',
            'OPENAI_BASE_URL', 'CHATGPT_BASE_URL', 'CODEX_SQLITE_HOME') }
        'gemini' { @('GEMINI_API_KEY', 'GOOGLE_API_KEY', 'GOOGLE_APPLICATION_CREDENTIALS',
            'GOOGLE_CLOUD_ACCESS_TOKEN', 'GOOGLE_OAUTH_ACCESS_TOKEN', 'GOOGLE_GENAI_USE_VERTEXAI',
            'GOOGLE_GENAI_USE_GCA', 'GOOGLE_CLOUD_PROJECT', 'GOOGLE_CLOUD_PROJECT_ID',
            'GOOGLE_CLOUD_LOCATION', 'GOOGLE_CLOUD_QUOTA_PROJECT', 'GEMINI_API_KEY_AUTH',
            'GEMINI_FORCE_ENCRYPTED_FILE_STORAGE', 'GEMINI_FORCE_FILE_STORAGE', 'CLOUD_SHELL',
            'GEMINI_CLI_SYSTEM_SETTINGS_PATH', 'GEMINI_CLI_SYSTEM_DEFAULTS_PATH') }
    }
    $prefixArguments = switch ($Name) {
        'claude' { @('--setting-sources', 'user', '--settings', (Join-Path $ProfilePath 'settings.json')) }
        'codex' { @('-c', 'cli_auth_credentials_store="file"', '-c', 'forced_login_method="chatgpt"', '-c', 'model_provider="openai"') }
        'gemini' { @() }
    }
    $resetEnvironment = {
        foreach ($variable in $credentialVariables) {
            [Environment]::SetEnvironmentVariable($variable, $null, 'Process')
        }
        [Environment]::SetEnvironmentVariable($environmentName, $ProfilePath, 'Process')
        if ($Name -eq 'gemini') {
            # Normal Google OAuth uses profile-local oauth_creds.json, not a shared keychain.
            [Environment]::SetEnvironmentVariable('GEMINI_FORCE_ENCRYPTED_FILE_STORAGE', 'false', 'Process')
            [Environment]::SetEnvironmentVariable('GEMINI_FORCE_FILE_STORAGE', 'true', 'Process')
        }
    }.GetNewClosure()

    $guardGeminiProject = {
        if ($Name -ne 'gemini') { return }
        # A project can otherwise reload credentials from .env or switch auth in its settings.
        # Refuse such a project rather than silently using another identity. Never edit it.
        $directory = [IO.Path]::GetFullPath((Get-Location).Path)
        while ($directory) {
            if ($directory.TrimEnd('\') -eq $ProfilePath.TrimEnd('\')) { break }
            foreach ($relative in @('.env', '.gemini\.env')) {
                $file = Join-Path $directory $relative
                if ([IO.File]::Exists($file)) {
                    $text = [IO.File]::ReadAllText($file)
                    $blocked = @($credentialVariables) + @('GEMINI_CLI_HOME', 'GEMINI_CLI_SYSTEM_SETTINGS_PATH')
                    foreach ($variable in $blocked) {
                        if ($text -match ('(?m)^\s*(?:export\s+)?["\x27]?' + [regex]::Escape($variable) + '["\x27]?\s*=')) {
                            throw "Project environment can override isolated login: $file ($variable). Choose a directory without auth overrides, or remove that project's auth override."
                        }
                    }
                }
            }
            $settings = Join-Path $directory '.gemini\settings.json'
            if ([IO.File]::Exists($settings) -and [IO.File]::ReadAllText($settings) -match '"auth"\s*:') {
                throw "Project settings can override isolated login: $settings. Choose a directory without auth overrides, or remove that project's auth override."
            }
            $parent = [IO.Directory]::GetParent($directory)
            $directory = if ($parent) { $parent.FullName } else { $null }
        }
    }.GetNewClosure()

    & $resetEnvironment

    # Standard command names still work. Re-apply isolation for every invocation,
    # and use the actual executable rather than a shell profile's alias/function.
    $launcher = {
        try {
            & $resetEnvironment
            & $guardGeminiProject
            $command = Get-Command -Name $Name -CommandType Application, ExternalScript -ErrorAction SilentlyContinue | Select-Object -First 1
            if (-not $command) { throw "$Name is not installed or is not on PATH. Install it, then run this BAT again." }
            if ($global:ProxyDeskRunningSavedArguments -and
                [IO.Path]::GetExtension($command.Source) -in @('.cmd', '.bat') -and
                ($args -match '[&|<>^()%!"\r\n]')) {
                throw 'These saved arguments need a native executable or PowerShell launcher instead of a CMD shim.'
            }
            if ($global:ProxyDeskWindowCheckpoint) { Write-ProxyDeskWindowCheckpoint }
            & $command.Source @prefixArguments @args
        } catch {
            $global:LASTEXITCODE = 1
            Write-Host "Agent isolation ERROR: $($_.Exception.Message)" -ForegroundColor Red
        }
    }.GetNewClosure()
    Set-Item -Path ("Function:global:" + $Name) -Value $launcher

}
