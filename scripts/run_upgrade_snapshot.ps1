$ErrorActionPreference = 'Stop'
$name = "ip-snapshot-" + [guid]::NewGuid().ToString('N')
$env:POSTGRES_PASSWORD = [guid]::NewGuid().ToString('N')
$id = docker run --pull never -d --rm --name $name --tmpfs /var/lib/postgresql/data -e POSTGRES_PASSWORD -e POSTGRES_DB=insightpilot_ip1_parity -p 127.0.0.1::5432 postgres:16-alpine
if ($LASTEXITCODE -ne 0 -or $id -notmatch '^[a-f0-9]{64}$') { throw 'isolated startup failed' }
try {
    $binding = docker port $id 5432/tcp
    if ($LASTEXITCODE -ne 0 -or $binding -notmatch '^127\.0\.0\.1:(\d+)$') { throw 'unexpected port' }
    $env:SNAPSHOT_PORT = $Matches[1]
    & .\.venv\Scripts\python.exe -m scripts.upgrade_snapshot
    if ($LASTEXITCODE -ne 0) { throw 'snapshot verification failed' }
} finally {
    docker stop $id
    if ($LASTEXITCODE -ne 0) { throw 'stop failed' }
    $left = docker ps -aq --filter "id=$id"
    if ($LASTEXITCODE -ne 0 -or $left) { throw 'cleanup unconfirmed' }
    Write-Output 'dedicated container removed'
}
