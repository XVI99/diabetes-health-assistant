param([ValidateSet('Start', 'Stop', 'Status')][string]$Action = 'Status')

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$privateEnv = Join-Path $projectRoot 'artifacts/metadata-stack/services.env'
$compose = Join-Path $projectRoot 'deploy/compose.analytics.yml'
if ($Action -eq 'Start' -or $Action -eq 'Stop') {
    if (!(Test-Path -LiteralPath $privateEnv)) { throw '先运行 python -m scripts.configure_analytics_stack --prepare-only。' }
    if ($Action -eq 'Start') {
        # Database and search first; starting embeddings after them avoids
        # simultaneous model/JVM startup peaks on a 16GB learning machine.
        & docker compose --env-file $privateEnv -f $compose up -d mysql elasticsearch kibana
        if ($LASTEXITCODE -ne 0) { throw '数据库与检索服务启动失败。' }
        & docker compose --env-file $privateEnv -f $compose up -d tei-base tei-large
    } else {
        & docker compose --env-file $privateEnv -f $compose stop
    }
    if ($LASTEXITCODE -ne 0) { throw '本工程分析服务操作失败；没有删除数据目录。' }
}
$urls = @{
    Elasticsearch = 'http://127.0.0.1:19200'
    Kibana = 'http://127.0.0.1:15601/api/status'
    'TEI base' = 'http://127.0.0.1:18081/health'
    'TEI large' = 'http://127.0.0.1:18082/health'
}
foreach ($item in $urls.GetEnumerator()) {
    $ready = $false
    try { $null = Invoke-WebRequest -Uri $item.Value -TimeoutSec 3 -UseBasicParsing; $ready = $true } catch { }
    [pscustomobject]@{Service=$item.Key; Ready=$ready; Address=$item.Value}
}
try { $mysqlReady = Test-NetConnection -ComputerName 127.0.0.1 -Port 13306 -InformationLevel Quiet -WarningAction SilentlyContinue } catch { $mysqlReady = $false }
[pscustomobject]@{Service='MySQL TCP'; Ready=$mysqlReady; Address='127.0.0.1:13306'}
