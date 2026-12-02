param(
    [string]$ContainerName = 'bbagent-agent-crush',
    [Parameter(Mandatory = $true)][string]$OutputPath,
    [int]$IntervalSeconds = 1
)

$ErrorActionPreference = 'Stop'
"utc,container,cpu,memory,memory_percent" | Set-Content -LiteralPath $OutputPath
while ($true) {
    $exists = docker inspect $ContainerName --format '{{.State.Status}}' 2>$null
    if ($LASTEXITCODE -ne 0) { break }
    $stats = docker stats --no-stream --format '{{.Name}},{{.CPUPerc}},{{.MemUsage}},{{.MemPerc}}' $ContainerName 2>$null
    if ($stats) { Add-Content -LiteralPath $OutputPath -Value "$([DateTime]::UtcNow.ToString('o')),$stats" }
    Start-Sleep -Seconds $IntervalSeconds
}
