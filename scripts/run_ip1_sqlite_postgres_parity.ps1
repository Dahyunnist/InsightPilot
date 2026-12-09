param([string]$ArtifactDirectory)

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$compose = Join-Path $root 'docker-compose.ip1-parity.yml'
$python = if ($env:IP1_PYTHON) { $env:IP1_PYTHON } else { Join-Path $root '.venv\Scripts\python.exe' }
$project = 'insightpilot-ip1-parity-' + [guid]::NewGuid().ToString('N')
$appRole = 'ip1_parity_app_' + [guid]::NewGuid().ToString('N').Substring(0, 12)
$envNames = @('IP1_PARITY_ADMIN_PASSWORD', 'IP1_PARITY_PORT', 'IP1_PARITY_ADMIN_DSN',
    'IP1_PARITY_APP_ROLE', 'IP1_PARITY_APP_PASSWORD', 'IP1_PARITY_APP_DSN',
    'IP1_PARITY_SOURCE_GIT_SHA')
$oldValues = @{}
foreach ($name in $envNames) { $oldValues[$name] = [Environment]::GetEnvironmentVariable($name, 'Process') }
$scriptExitCode = 0
$composeStarted = $false
$artifactRoot = if ($ArtifactDirectory) { [IO.Path]::GetFullPath($ArtifactDirectory) } else {
    Join-Path $root ('.tmp\ip1-sqlite-postgres-parity-' + [guid]::NewGuid().ToString('N'))
}
if (Test-Path -LiteralPath $artifactRoot) { throw 'Artifact directory exists; refusing to overwrite.' }
$null = New-Item -ItemType Directory -Path $artifactRoot -Force
$envFile = Join-Path $artifactRoot 'compose-empty.env'
[IO.File]::WriteAllText($envFile, '', [Text.UTF8Encoding]::new($false))
$reportPath = Join-Path $artifactRoot 'parity.json'
$cleanupPath = Join-Path $artifactRoot 'cleanup.json'

function Get-FreeLoopbackPort {
    $listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, 0)
    try {
        $listener.Start()
        return ([Net.IPEndPoint]$listener.LocalEndpoint).Port
    } finally { $listener.Stop() }
}

function Invoke-BoundedProcess {
    param([string]$FilePath, [string[]]$Arguments, [string]$Stdout, [string]$Stderr, [int]$TimeoutMs)
    $process = Start-Process -FilePath $FilePath -ArgumentList $Arguments -WorkingDirectory $root `
        -PassThru -WindowStyle Hidden -RedirectStandardOutput $Stdout -RedirectStandardError $Stderr
    if (-not $process.WaitForExit($TimeoutMs)) {
        try { $process.Kill($true); $process.WaitForExit(5000) | Out-Null } catch { }
        return 124
    }
    # The timed overload can report completion before ExitCode is materialized
    # by some PowerShell/.NET combinations. Reap once without a timeout first.
    $process.WaitForExit()
    return $process.ExitCode
}

try {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) { throw 'Docker CLI is required.' }
    if (-not (Test-Path -LiteralPath $python)) { throw 'Project Python is required; set IP1_PYTHON if needed.' }
    $sourceSha = (& git -C $root rev-parse HEAD).Trim()
    if ($LASTEXITCODE -ne 0 -or $sourceSha -notmatch '^[0-9a-f]{40}$') {
        throw 'Cannot record source commit SHA.'
    }
    $dockerVersion = & docker version --format '{{.Server.Version}}'
    $dockerVersionExitCode = $LASTEXITCODE
    if ($dockerVersionExitCode -ne 0 -or -not $dockerVersion) { throw 'Docker engine is unavailable.' }
    $postgresImageId = & docker image inspect 'postgres:16-alpine' --format '{{.Id}}'
    $postgresImageExitCode = $LASTEXITCODE
    if ($postgresImageExitCode -ne 0 -or -not $postgresImageId) {
        throw 'Local postgres:16-alpine image is missing; runner will not pull it.'
    }

    $port = Get-FreeLoopbackPort
    $adminPassword = [guid]::NewGuid().ToString('N')
    $appPassword = [guid]::NewGuid().ToString('N')
    $env:IP1_PARITY_ADMIN_PASSWORD = $adminPassword
    $env:IP1_PARITY_PORT = [string]$port
    $env:IP1_PARITY_ADMIN_DSN = "postgresql://postgres:$adminPassword@127.0.0.1:$port/insightpilot_ip1_parity?connect_timeout=5"
    $env:IP1_PARITY_APP_ROLE = $appRole
    $env:IP1_PARITY_APP_PASSWORD = $appPassword
    $env:IP1_PARITY_APP_DSN = "postgresql://$appRole`:$appPassword@127.0.0.1:$port/insightpilot_ip1_parity?connect_timeout=5"
    $env:IP1_PARITY_SOURCE_GIT_SHA = $sourceSha

    & docker compose --env-file $envFile --project-name $project -f $compose config --quiet
    if ($LASTEXITCODE -ne 0) { throw 'Parity Compose configuration is invalid.' }
    $composeStarted = $true
    & docker compose --env-file $envFile --project-name $project -f $compose up -d --wait --wait-timeout 60 --pull never postgres
    if ($LASTEXITCODE -ne 0) { throw 'Dedicated synthetic PostgreSQL did not become healthy within 60 seconds.' }

    $stdout = Join-Path $artifactRoot 'verifier.stdout.log'
    $stderr = Join-Path $artifactRoot 'verifier.stderr.log'
    $args = @('scripts\verify_ip1_sqlite_postgres_parity.py',
        '--sqlite-a', (Join-Path $artifactRoot 'tenant-a.sqlite'),
        '--sqlite-b', (Join-Path $artifactRoot 'tenant-b.sqlite'),
        '--output', $reportPath)
    $verifyCode = Invoke-BoundedProcess -FilePath $python -Arguments $args `
        -Stdout $stdout -Stderr $stderr -TimeoutMs 60000
    if ($verifyCode -eq 124) { throw 'Parity verifier exceeded its 60-second deadline.' }
    $verifierStatus = $null
    if (Test-Path -LiteralPath $reportPath) {
        try {
            $verifierReportText = [IO.File]::ReadAllText($reportPath)
            $verifierStatus = (ConvertFrom-Json -InputObject $verifierReportText).status
        } catch { $verifierStatus = $null }
    }
    if ($verifyCode -ne 0 -and $verifierStatus -ne 'passed') {
        throw "Parity verifier failed (exit code: $verifyCode; report status: $verifierStatus)."
    }
    if ($verifierStatus -ne 'passed') { throw 'Parity verifier did not write a passed report.' }
    $reportObject = Get-Content -LiteralPath $reportPath -Raw | ConvertFrom-Json
    $reportObject | Add-Member -NotePropertyName runner_sha256 `
        -NotePropertyValue (Get-FileHash -LiteralPath $PSCommandPath -Algorithm SHA256).Hash.ToLowerInvariant()
    $reportObject | ConvertTo-Json -Depth 20 | Set-Content -LiteralPath $reportPath -Encoding utf8
    Write-Output 'Synthetic SQLite/PostgreSQL metric parity and tenant RLS probes passed.'
} catch {
    $scriptExitCode = 1
    $failure = [ordered]@{ status = 'failed'; error_type = $_.Exception.GetType().Name; model_calls = 0 }
    $failure | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath (Join-Path $artifactRoot 'runner-failure.json') -Encoding utf8
    Write-Error -Message $_.Exception.Message -ErrorAction Continue
} finally {
    if ($composeStarted) {
        $dockerPath = (Get-Command docker -ErrorAction SilentlyContinue).Source
        $downOut = Join-Path $artifactRoot 'compose-down.stdout.log'
        $downErr = Join-Path $artifactRoot 'compose-down.stderr.log'
        $downCode = Invoke-BoundedProcess -FilePath $dockerPath `
            -Arguments @('compose', '--env-file', $envFile, '--project-name', $project, '-f', $compose,
                         'down', '--remove-orphans') -Stdout $downOut -Stderr $downErr -TimeoutMs 30000
        $containerIds = @(& docker ps -a -q --filter "label=com.docker.compose.project=$project" 2>$null)
        $containerCheck = $LASTEXITCODE -eq 0
        $networkNames = @(& docker network ls --filter "label=com.docker.compose.project=$project" --format '{{.Name}}' 2>$null)
        $networkCheck = $LASTEXITCODE -eq 0
        $resourcesEmpty = $containerCheck -and $networkCheck -and
            $containerIds.Count -eq 0 -and $networkNames.Count -eq 0
        $clean = ($downCode -eq 0 -or $resourcesEmpty) -and $resourcesEmpty
        $cleanup = [ordered]@{
            status = if ($clean) { 'passed' } else { 'failed' }
            project = $project
            compose_down_exit_code = $downCode
            empty_resources_verified = $resourcesEmpty
            container_check = if ($containerCheck) { 'passed' } else { 'failed' }
            container_count = if ($containerCheck) { $containerIds.Count } else { $null }
            network_check = if ($networkCheck) { 'passed' } else { 'failed' }
            network_count = if ($networkCheck) { $networkNames.Count } else { $null }
            volumes_removed = $false
        }
        $cleanup | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $cleanupPath -Encoding utf8
        if (-not $clean) {
            $scriptExitCode = 1
            Write-Warning "専用 Compose 清理未核验通过；保留资源和报告：$cleanupPath"
        }
    }
    foreach ($name in $envNames) {
        if ($null -eq $oldValues[$name]) { Remove-Item -LiteralPath "Env:$name" -ErrorAction SilentlyContinue }
        else { [Environment]::SetEnvironmentVariable($name, $oldValues[$name], 'Process') }
    }
}

Write-Output "ARTIFACT=$artifactRoot"
if ($scriptExitCode -ne 0) { exit $scriptExitCode }
