param(
    [int]$StartRps = 10,
    [int]$MaxRps = 1000000,
    [int]$StageSeconds = 15,
    [int]$WarmupRps = 25,
    [int]$WarmupSeconds = 30,
    [int]$MaxVUs = 2000,
    [int]$PreallocatedVUs = 2000,
    [switch]$ContinueOnTransientHealthFailures,
    [int]$GeneratorCpus = 4,
    [string]$GeneratorMemory = '2g',
    [string]$AgentMemory = '1g',
    [string]$AgentCpus = '1'
)

$ErrorActionPreference = 'Stop'
$containerName = 'bbagent-agent-crush'
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$resultDir = Join-Path $repoRoot 'load-tests\results'
$k6ScriptDir = $PSScriptRoot
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$runLog = Join-Path $resultDir "service-crush-$stamp.log"
$statsCsv = Join-Path $resultDir "service-container-stats-$stamp.csv"
$token = [guid]::NewGuid().ToString('N')
$lastPassRps = 0
$failedRps = $null
$firstErrorRps = $null
$stopReason = $null
$monitorJob = $null

if ($StartRps -lt 1 -or $StartRps -gt $MaxRps) { throw 'StartRps must be positive and no greater than MaxRps.' }
if ($MaxRps -gt 1000000) { throw 'MaxRps cannot exceed 1000000.' }
if ($StageSeconds -lt 5) { throw 'StageSeconds must be at least 5.' }
if ($WarmupRps -lt 1 -or $WarmupRps -gt 100) { throw 'WarmupRps must be between 1 and 100.' }
if ($WarmupSeconds -lt 5 -or $WarmupSeconds -gt 300) { throw 'WarmupSeconds must be between 5 and 300.' }
if ($MaxVUs -lt 10 -or $MaxVUs -gt 10000) { throw 'MaxVUs must be between 10 and 10000.' }
if ($PreallocatedVUs -lt 1 -or $PreallocatedVUs -gt $MaxVUs) { throw 'PreallocatedVUs must be between 1 and MaxVUs.' }
if ((docker ps -a --filter "name=^/$containerName$" --format '{{.Names}}')) { throw "Refusing to overwrite existing container $containerName." }

New-Item -ItemType Directory -Force -Path $resultDir | Out-Null
$targetImage = docker inspect bbagent-agent-1 --format '{{.Config.Image}}'
if ($LASTEXITCODE -ne 0 -or -not $targetImage) { throw 'Could not find the existing Agent image to clone into an isolated container.' }
docker image inspect grafana/k6:latest *> $null
if ($LASTEXITCODE -ne 0) { throw 'grafana/k6:latest is not installed locally; pull it before starting the crush test.' }

@(
    "started=$(Get-Date -Format o)"
    "agentImage=$targetImage"
    "agentLimit=cpus:$AgentCpus,memory:$AgentMemory,restart:no"
    "testPlan=start:$StartRps,max:$MaxRps,warmupRps:$WarmupRps,warmupSeconds:$WarmupSeconds,stageSeconds:$StageSeconds,maxVUs:$MaxVUs,preallocatedVUs:$PreallocatedVUs,generatorCpus:$GeneratorCpus,generatorMemory:$GeneratorMemory"
) | Set-Content -LiteralPath $runLog

try {
    $startArgs = @(
        'run', '--detach', '--name', $containerName, '--restart', 'no',
        '--cpus', $AgentCpus, '--memory', $AgentMemory, '--memory-swap', $AgentMemory,
        '--publish', '127.0.0.1:8182:8080',
        '--env', 'SPRING_PROFILES_ACTIVE=test', '--env', 'AGENT_LLM_PROVIDER=fake',
        '--env', 'AGENT_LLM_MODEL=local-model', '--env', "AGENT_SERVICE_TOKEN=$token",
        $targetImage
    )
    $null = & docker @startArgs 2>&1
    if ($LASTEXITCODE -ne 0) { throw 'Could not start the disposable Agent container.' }

    $healthy = $false
    for ($i = 0; $i -lt 60; $i++) {
        try {
            $health = Invoke-RestMethod -Uri 'http://127.0.0.1:8182/health' -TimeoutSec 2
            if ($health.status -eq 'ok') { $healthy = $true; break }
        } catch { Start-Sleep -Seconds 1 }
    }
    if (-not $healthy) { throw 'Disposable FakeLLM Agent did not become healthy within 60 seconds.' }

    $monitorJob = Start-Job -ArgumentList $containerName, $statsCsv -ScriptBlock {
        param($Name, $Path)
        'utc,container,cpu,memory,memory_percent,health' | Set-Content -LiteralPath $Path
        while ($true) {
            $state = docker inspect $Name --format '{{.State.Status}}' 2>$null
            if ($LASTEXITCODE -ne 0) { break }
            $stats = docker stats --no-stream --format '{{.Name}},{{.CPUPerc}},{{.MemUsage}},{{.MemPerc}}' $Name 2>$null
            try { $null = Invoke-RestMethod -Uri 'http://127.0.0.1:8182/health' -TimeoutSec 1; $healthState = 'ok' } catch { $healthState = 'unavailable' }
            if ($stats) { Add-Content -LiteralPath $Path -Value "$([DateTime]::UtcNow.ToString('o')),$stats,$healthState" }
            Start-Sleep -Seconds 1
        }
    }

    $warmupFile = "service-crush-$stamp-warmup.json"
    $warmupArgs = @(
        'run', "--summary-export=/results/$warmupFile", '--env', "AGENT_SERVICE_TOKEN=$token",
        '--env', 'AGENT_URL=http://host.docker.internal:8182', '--env', "TARGET_RPS=$WarmupRps",
        '--env', "DURATION=${WarmupSeconds}s", '--env', "MAX_VUS=$MaxVUs", '--env', "PREALLOCATED_VUS=$([Math]::Min(2000, $PreallocatedVUs))",
        '/scripts/service-throughput.js'
    )
    Add-Content -LiteralPath $runLog -Value "warmup=$WarmupRps started=$(Get-Date -Format o)"
    & docker run --rm --cpus=$GeneratorCpus --memory=$GeneratorMemory --memory-swap=$GeneratorMemory --env K6_LOG_LEVEL=error --volume "${k6ScriptDir}:/scripts:ro" --volume "${resultDir}:/results" grafana/k6:latest @warmupArgs 2>&1 | Tee-Object -FilePath $runLog -Append
    $warmupExit = $LASTEXITCODE
    Add-Content -LiteralPath $runLog -Value "warmup=$WarmupRps exit=$warmupExit summary=$warmupFile"
    if ($warmupExit -ne 0) { throw 'The disposable Agent warm-up did not complete cleanly.' }

    $targetRps = $StartRps
    while ($targetRps -le $MaxRps) {
        $stageName = "service-crush-$stamp-rps-$targetRps"
        $summaryFile = "$stageName.json"
        $summaryPath = "/results/$summaryFile"
        $stageStartedUtc = [DateTime]::UtcNow
        Add-Content -LiteralPath $runLog -Value "stage=$targetRps started=$(Get-Date -Format o)"

        $k6Args = @(
            'run', "--summary-export=$summaryPath", '--env', "AGENT_SERVICE_TOKEN=$token",
            '--env', 'AGENT_URL=http://host.docker.internal:8182', '--env', "TARGET_RPS=$targetRps",
            '--env', "DURATION=${StageSeconds}s", '--env', "MAX_VUS=$MaxVUs", '--env', "PREALLOCATED_VUS=$PreallocatedVUs",
            '/scripts/service-throughput.js'
        )
        & docker run --rm --cpus=$GeneratorCpus --memory=$GeneratorMemory --memory-swap=$GeneratorMemory --env K6_LOG_LEVEL=error --volume "${k6ScriptDir}:/scripts:ro" --volume "${resultDir}:/results" grafana/k6:latest @k6Args 2>&1 | Tee-Object -FilePath $runLog -Append
        $stageExit = $LASTEXITCODE
        $stats = docker stats --no-stream --format '{{.CPUPerc}},{{.MemUsage}},{{.MemPerc}}' $containerName 2>$null
        $summary = $null
        $summaryOnHost = Join-Path $resultDir $summaryFile
        if (Test-Path -LiteralPath $summaryOnHost) { $summary = Get-Content -LiteralPath $summaryOnHost -Raw | ConvertFrom-Json }
        $requestErrorRate = 0.0
        $dropped = 0
        if ($summary -and $summary.metrics.http_req_failed) { $requestErrorRate = [double]$summary.metrics.http_req_failed.value }
        if ($summary -and $summary.metrics.dropped_iterations) { $dropped = [int]$summary.metrics.dropped_iterations.count }
        $healthAfterStage = $true
        try { $null = Invoke-RestMethod -Uri 'http://127.0.0.1:8182/health' -TimeoutSec 2 } catch { $healthAfterStage = $false }
        $healthFailuresDuringStage = @()
        if (Test-Path -LiteralPath $statsCsv) {
            $healthFailuresDuringStage = @(Import-Csv -LiteralPath $statsCsv | Where-Object {
                try { ([DateTimeOffset]::Parse($_.utc).UtcDateTime -ge $stageStartedUtc) -and $_.health -ne 'ok' } catch { $false }
            })
        }
        Add-Content -LiteralPath $runLog -Value "stage=$targetRps exit=$stageExit errorRate=$requestErrorRate dropped=$dropped healthFailuresDuringStage=$($healthFailuresDuringStage.Count) healthAfterStage=$healthAfterStage containerStats=$stats finished=$(Get-Date -Format o) summary=$summaryFile"

        if ($requestErrorRate -gt 0 -and $null -eq $firstErrorRps) { $firstErrorRps = $targetRps }
        if (-not $healthAfterStage) { $failedRps = $targetRps; $stopReason = 'service_unavailable_at_stage_end'; break }
        if ($healthFailuresDuringStage.Count -gt 0 -and -not $ContinueOnTransientHealthFailures) { $failedRps = $targetRps; $stopReason = 'transient_service_unavailable'; break }
        if ($dropped -gt 0) { $failedRps = $targetRps; $stopReason = 'load_generator_saturated'; break }
        if ($requestErrorRate -eq 0 -and $stageExit -eq 0) { $lastPassRps = $targetRps }
        if ($targetRps -eq $MaxRps) {
            if ($requestErrorRate -gt 0 -or $stageExit -ne 0) { $failedRps = $targetRps; $stopReason = 'request_errors_at_max_rps'; break }
            break
        }
        $targetRps = [Math]::Min($targetRps * 2, $MaxRps)
    }

    docker logs $containerName 2>&1 | Set-Content -LiteralPath (Join-Path $resultDir "service-crush-$stamp-agent.log")
    $state = docker inspect $containerName --format '{{.State.Status}}'
    if ($failedRps) {
        $healthAfter = 'unavailable'
        try { $null = Invoke-RestMethod -Uri 'http://127.0.0.1:8182/health' -TimeoutSec 2; $healthAfter = 'responding' } catch { }
        Add-Content -LiteralPath $runLog -Value "result=stopped reason=$stopReason stopStageRps=$failedRps firstErrorStageRps=$firstErrorRps lastPassingStageRps=$lastPassRps containerState=$state healthAfter=$healthAfter"
        Write-Output "Stopped at $failedRps RPS ($stopReason); last fully passing stage: $lastPassRps RPS; first error stage: $firstErrorRps RPS; container: $state; health after stop: $healthAfter. Results: $resultDir"
    } else {
        Add-Content -LiteralPath $runLog -Value "result=maxRpsReached maxRps=$lastPassRps containerState=$state"
        Write-Output "Reached configured safety ceiling $lastPassRps RPS without an observed request failure. Results: $resultDir"
    }
} finally {
    docker logs $containerName 2>&1 | Set-Content -LiteralPath (Join-Path $resultDir "service-crush-$stamp-agent.log") -ErrorAction SilentlyContinue
    docker rm --force $containerName *> $null
    if ($monitorJob) { Stop-Job $monitorJob -ErrorAction SilentlyContinue; Remove-Job $monitorJob -Force -ErrorAction SilentlyContinue }
}
