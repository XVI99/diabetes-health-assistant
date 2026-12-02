param([ValidateSet('Start', 'Stop', 'Status')][string]$Action = 'Status')

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$runtime = Join-Path $projectRoot 'artifacts/external-integration'
$privateEnv = Join-Path $runtime 'services.env'
$compose = Join-Path $projectRoot 'deploy/compose.integrations.yml'
$pidFile = Join-Path $runtime 'managed-mineru-process.json'
$runner = Join-Path $PSScriptRoot 'run_mineru_server.py'
$mineruPython = Join-Path $runtime 'mineru-venv/Scripts/python.exe'

function Test-ServiceUrl([string]$Url) {
    try {
        $null = Invoke-WebRequest -Uri $Url -TimeoutSec 2 -UseBasicParsing
        return $true
    } catch { return $false }
}

function Show-ServiceStatus {
    [pscustomobject]@{ Service = 'MinIO'; Ready = (Test-ServiceUrl 'http://127.0.0.1:19000/minio/health/ready'); Address = '127.0.0.1:19000' }
    [pscustomobject]@{ Service = 'Qdrant'; Ready = (Test-ServiceUrl 'http://127.0.0.1:16333/readyz'); Address = '127.0.0.1:16333' }
    [pscustomobject]@{ Service = 'MinerU'; Ready = (Test-ServiceUrl 'http://127.0.0.1:18000/v1/health'); Address = '127.0.0.1:18000' }
}

if ($Action -eq 'Status') {
    Show-ServiceStatus
    return
}
if (!(Test-Path -LiteralPath $privateEnv)) { throw '先运行 python -m scripts.configure_document_services。' }

if ($Action -eq 'Stop') {
    if (Test-Path -LiteralPath $pidFile) {
        $record = Get-Content -LiteralPath $pidFile -Raw | ConvertFrom-Json
        $owned = Get-CimInstance Win32_Process -Filter "ProcessId=$($record.pid)"
        if ($owned) {
            # PowerShell 7 may deserialize an ISO timestamp to DateTime.
            $recordedCreated = ([datetime]$record.created_utc).ToUniversalTime()
            if ($owned.CommandLine -notlike "*$runner*" -or $owned.CreationDate.ToUniversalTime() -ne $recordedCreated) {
                throw 'PID身份不符，拒绝停止非本脚本启动的进程。'
            }
            Stop-Process -Id $record.pid
        }
        Remove-Item -LiteralPath $pidFile
    }
    & docker compose --env-file $privateEnv -f $compose stop minio qdrant
    if ($LASTEXITCODE -ne 0) { throw 'Docker停止失败；数据目录没有删除。' }
    Show-ServiceStatus
    return
}

if (!(Test-Path -LiteralPath $mineruPython)) { throw '请先按第三阶段教程安装隔离的MinerU环境。' }
if (!(Test-Path -LiteralPath (Join-Path $runtime 'mineru-home/config.yaml'))) { throw '请先生成MinerU本机配置并下载basic模型。' }
& docker compose --env-file $privateEnv -f $compose up -d minio qdrant
if ($LASTEXITCODE -ne 0) { throw '服务启动失败；请确认Docker Desktop正在运行并查看Compose错误。' }

if (!(Test-ServiceUrl 'http://127.0.0.1:18000/v1/health')) {
    if (Get-NetTCPConnection -LocalPort 18000 -State Listen -ErrorAction SilentlyContinue) {
        throw '18000端口已被其他服务使用，未停止占用进程。'
    }
    $env:MINERU_HOME = Join-Path $runtime 'mineru-home'
    $env:MINERU_CONFIG = Join-Path $env:MINERU_HOME 'config.yaml'
    $env:MINERU_MODEL_SOURCE = 'local'
    $env:MINERU_MODEL_SMALL_BACKEND = 'onnx'
    $env:MINERU_INTRA_OP_NUM_THREADS = '2'
    $env:OMP_NUM_THREADS = '2'
    $env:PYTHONIOENCODING = 'utf-8'
    $arguments = @('"' + $runner + '"', '--host', '127.0.0.1', '--port', '18000', '--tier', 'basic', '--concurrency', '1', '--no-advanced')
    $null = Start-Process -FilePath $mineruPython -ArgumentList $arguments -WorkingDirectory $runtime -WindowStyle Hidden -RedirectStandardOutput (Join-Path $runtime 'managed-mineru.log') -RedirectStandardError (Join-Path $runtime 'managed-mineru.err.log') -PassThru
    $deadline = (Get-Date).AddSeconds(45)
    while (!(Test-ServiceUrl 'http://127.0.0.1:18000/v1/health')) {
        if ((Get-Date) -ge $deadline) { throw 'MinerU未就绪，请查看artifacts/external-integration/managed-mineru.err.log。' }
        Start-Sleep -Milliseconds 500
    }
    $listener = Get-NetTCPConnection -LocalPort 18000 -State Listen | Select-Object -First 1
    $owned = Get-CimInstance Win32_Process -Filter "ProcessId=$($listener.OwningProcess)"
    if ($owned.CommandLine -notlike "*$runner*") { throw '服务身份不符，未保存进程控制信息。' }
    @{pid=$owned.ProcessId; created_utc=$owned.CreationDate.ToUniversalTime().ToString('o')} | ConvertTo-Json | Set-Content -LiteralPath $pidFile -Encoding utf8
}
Show-ServiceStatus
