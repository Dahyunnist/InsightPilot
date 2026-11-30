param([string]$ArtifactDirectory)

$ErrorActionPreference = 'Stop'

$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$ComposeProject = 'insightpilot-ip3-compose'
$ComposeFile = Join-Path $ProjectRoot 'docker-compose.ip3.yml'
$Image = 'insightpilot-api-probe:latest'
$Python = if ($env:IP3_PYTHON) { $env:IP3_PYTHON } else { Join-Path $ProjectRoot '.venv\Scripts\python.exe' }
$BaseImage = 'python:3.12-slim'
$ComposeEnvArgs = if ($env:IP3_COMPOSE_EMPTY_ENV_FILE) { @('--env-file', $env:IP3_COMPOSE_EMPTY_ENV_FILE) } else { @() }
$UseExistingImage = $env:IP3_USE_EXISTING_IMAGE -eq '1'
$ArtifactRoot = if ($ArtifactDirectory) { $ArtifactDirectory } else { Join-Path $ProjectRoot 'reports' }
$null = New-Item -ItemType Directory -Path $ArtifactRoot -Force
$ComposeStarted = $false
$PushedLocation = $false

function Stop-WithFallback {
    param([string]$Reason)
    throw "$Reason`nIP-3 Compose 测量未运行。功能冒烟回退（不测容器性能）：.\.venv\Scripts\python.exe scripts\smoke_local.py"
}

function Invoke-HttpProbe {
    param(
        [Parameter(Mandatory = $true)][string]$Python,
        [Parameter(Mandatory = $true)][string]$ProbeScript,
        [Parameter(Mandatory = $true)][string]$ReportPath
    )
    $probeArguments = @($ProbeScript, '--output', $ReportPath)
    & $Python @probeArguments
    if ($LASTEXITCODE -ne 0) {
        throw "IP-3 HTTP 验收失败（退出码 $LASTEXITCODE）。"
    }
}

try {
    Push-Location $ProjectRoot
    $PushedLocation = $true

    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        Stop-WithFallback '缺少 Docker CLI。'
    }
    if (-not (Test-Path -LiteralPath $Python)) {
        Stop-WithFallback '项目虚拟环境不存在；先按 README 安装依赖。'
    }

    $DockerServer = @(& docker version --format '{{.Server.Version}}' 2>&1)
    if ($LASTEXITCODE -ne 0 -or -not $DockerServer) {
        Stop-WithFallback "Docker Engine 不可访问：$($DockerServer -join ' ')"
    }
    $ComposeVersion = @(& docker compose version --short 2>&1)
    if ($LASTEXITCODE -ne 0 -or -not $ComposeVersion) {
        Stop-WithFallback "缺少可用的 Docker Compose v2：$($ComposeVersion -join ' ')"
    }

    & docker compose @ComposeEnvArgs --project-name $ComposeProject -f $ComposeFile config --quiet
    if ($LASTEXITCODE -ne 0) {
        Stop-WithFallback 'IP-3 Compose 配置无效。'
    }
    $Existing = @(& docker compose @ComposeEnvArgs --project-name $ComposeProject -f $ComposeFile ps -a -q 2>&1)
    if ($LASTEXITCODE -ne 0) {
        Stop-WithFallback "无法检查 IP-3 Compose 服务：$($Existing -join ' ')"
    }
    if ($Existing) {
        Stop-WithFallback '当前 Compose 项目已有容器；为避免影响现有容器，本次停止。'
    }

    if ($UseExistingImage) {
        $LocalAppImage = @(& docker image inspect $Image --format '{{.Id}}' 2>&1)
        if ($LASTEXITCODE -ne 0 -or -not $LocalAppImage) {
            Stop-WithFallback '本地缺少 IP-3 应用镜像；不会拉取镜像。'
        }
        $imagePaths = @('/app/scripts/ip3_probe_app.py', '/app/insightpilot/api.py',
            '/app/insightpilot/run_store.py', '/app/data/seed.py')
        $hashCode = 'import hashlib,json,pathlib,sys; print(json.dumps([{"path":p,"sha256":hashlib.sha256(pathlib.Path(p).read_bytes()).hexdigest()} for p in sys.argv[1:]]))'
        $imageHashOutput = @(& docker run --rm --pull=never --entrypoint python $Image -c $hashCode @imagePaths 2>&1)
        if ($LASTEXITCODE -ne 0) { Stop-WithFallback '无法核验本地 IP-3 镜像源码。' }
        $imageHashes = (($imageHashOutput -join [Environment]::NewLine) | ConvertFrom-Json)
        foreach ($imagePath in $imagePaths) {
            $relativePath = $imagePath -replace '^/app/', ''
            $hostPath = Join-Path $ProjectRoot ($relativePath -replace '/', '\\')
            $hostHash = (Get-FileHash -LiteralPath $hostPath -Algorithm SHA256).Hash.ToLowerInvariant()
            $containerHash = ($imageHashes | Where-Object { $_.path -eq $imagePath } | Select-Object -First 1).sha256
            if ($containerHash -ne $hostHash) { Stop-WithFallback '本地 IP-3 镜像与工作树源码哈希不一致。' }
        }
    } else {
        $LocalBaseImage = @(& docker image inspect $BaseImage --format '{{.Id}}' 2>&1)
        if ($LASTEXITCODE -eq 0 -and $LocalBaseImage) {
            & docker compose @ComposeEnvArgs --project-name $ComposeProject -f $ComposeFile build --pull=false api-probe
        } else {
            & docker compose @ComposeEnvArgs --project-name $ComposeProject -f $ComposeFile build --pull api-probe
        }
        if ($LASTEXITCODE -ne 0) {
            throw 'IP-3 镜像 pull/build 失败。检查 Docker Hub 与包索引网络后可安全重跑。'
        }
    }

    $ComposeStarted = $true
    & docker compose @ComposeEnvArgs --project-name $ComposeProject -f $ComposeFile up -d --wait --wait-timeout 60 --pull never
    if ($LASTEXITCODE -ne 0) {
        throw "IP-3 Compose 启动失败（退出码 $LASTEXITCODE）。检查 Docker 构建输出和包索引网络。"
    }
    $SmokeReport = Join-Path $ArtifactRoot 'ip3-compose-http.json'
    Invoke-HttpProbe -Python $Python -ProbeScript 'scripts\probe_ip3_http.py' -ReportPath $SmokeReport
    $McpReport = Join-Path $ArtifactRoot 'ip3-mcp-cancellation.json'
    $McpRawOut = Join-Path $ArtifactRoot 'ip3-mcp-cancellation.stdout.raw'
    $McpRawErr = Join-Path $ArtifactRoot 'ip3-mcp-cancellation.stderr.raw'
    $DockerPath = (Get-Command docker -ErrorAction Stop).Source
    try {
        $McpArguments = @('compose') + $ComposeEnvArgs + @('--project-name', $ComposeProject, '-f', $ComposeFile,
            'exec', '-T', 'api-probe', 'python', 'scripts/probe_ip3_mcp_cancel.py')
        $McpProcess = Start-Process -FilePath $DockerPath `
            -ArgumentList $McpArguments `
            -WorkingDirectory $ProjectRoot -PassThru -WindowStyle Hidden `
            -RedirectStandardOutput $McpRawOut -RedirectStandardError $McpRawErr
        $McpFinished = $McpProcess.WaitForExit(120000)
        if (-not $McpFinished) {
            try { $McpProcess.Kill(); $McpProcess.WaitForExit(5000) | Out-Null } catch { }
        }
        $McpExitCode = if ($McpFinished) { $McpProcess.ExitCode } else { 124 }
        $McpStdout = if (Test-Path -LiteralPath $McpRawOut) { [IO.File]::ReadAllText($McpRawOut) } else { '' }
        $McpStderr = if (Test-Path -LiteralPath $McpRawErr) { [IO.File]::ReadAllText($McpRawErr) } else { '' }
        $McpOutputText = ($McpStdout + [Environment]::NewLine + $McpStderr) -replace '(?i)Bearer\s+[A-Za-z0-9._~+/-]+', 'Bearer [REDACTED]'
        $McpOutputText | Set-Content -LiteralPath (Join-Path $ArtifactRoot 'ip3-mcp-cancellation.log') -Encoding UTF8
        if (-not $McpFinished) {
            throw 'IP-3 MCP cancellation smoke timed out after 120 seconds; Compose cleanup will run.'
        }
        if ($McpExitCode -ne 0) {
            throw "IP-3 MCP cancellation smoke failed (exit code $McpExitCode); see ip3-mcp-cancellation.log."
        }
        $McpResult = $McpStdout | ConvertFrom-Json
        if ($McpResult.status -ne 'passed' -or -not $McpResult.core_cancel_event_observed -or
            -not $McpResult.worker_finished -or $McpResult.model_calls -ne 0) {
            throw 'IP-3 MCP cancellation smoke returned an unexpected result.'
        }
        $McpResult | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $McpReport -Encoding UTF8
    }
    finally {
        Remove-Item -LiteralPath $McpRawOut, $McpRawErr -Force -ErrorAction SilentlyContinue
    }
}
catch {
    Write-Error -Message $_.Exception.Message -ErrorAction Continue
    exit 2
}
finally {
    if ($ComposeStarted) {
        $CleanupRawOut = Join-Path $ArtifactRoot 'ip3-compose-cleanup.stdout.raw'
        $CleanupRawErr = Join-Path $ArtifactRoot 'ip3-compose-cleanup.stderr.raw'
        try {
            $DockerPath = (Get-Command docker -ErrorAction Stop).Source
            $CleanupArguments = @('compose') + $ComposeEnvArgs + @('--project-name', $ComposeProject,
                '-f', $ComposeFile, 'down', '--remove-orphans', '--timeout', '10')
            $CleanupProcess = Start-Process -FilePath $DockerPath `
                -ArgumentList $CleanupArguments `
                -WorkingDirectory $ProjectRoot -PassThru -WindowStyle Hidden `
                -RedirectStandardOutput $CleanupRawOut -RedirectStandardError $CleanupRawErr
            $CleanupFinished = $CleanupProcess.WaitForExit(30000)
            if (-not $CleanupFinished) {
                try { $CleanupProcess.Kill(); $CleanupProcess.WaitForExit(5000) | Out-Null } catch { }
                Write-Warning 'IP-3 Compose 清理超过 30 秒；本次项目可能仍有容器或网络。'
            } elseif ($CleanupProcess.ExitCode -ne 0) {
                Write-Warning '无法清理 IP-3 Compose 容器或网络。'
            }
        } catch {
            Write-Warning '无法清理 IP-3 Compose 容器或网络。'
        } finally {
            Remove-Item -LiteralPath $CleanupRawOut, $CleanupRawErr -Force -ErrorAction SilentlyContinue
        }
    }
    if ($PushedLocation) { Pop-Location }
}
