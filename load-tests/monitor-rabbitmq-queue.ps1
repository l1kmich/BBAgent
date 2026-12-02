param(
    [Parameter(Mandatory = $true)][string]$OutputPath,
    [int]$DurationSeconds = 180,
    [int]$IntervalSeconds = 2,
    [string]$QueueName = 'ai.steps'
)

$ErrorActionPreference = 'Stop'
if ($DurationSeconds -lt 1 -or $IntervalSeconds -lt 1) { throw 'DurationSeconds and IntervalSeconds must be positive.' }
if ($QueueName -notmatch '^[A-Za-z0-9._-]+$') { throw 'QueueName contains unsupported characters.' }

'utc,queue,messages_ready,messages_unacknowledged,consumers' | Set-Content -LiteralPath $OutputPath
$endAt = [DateTime]::UtcNow.AddSeconds($DurationSeconds)
while ([DateTime]::UtcNow -lt $endAt) {
    $rows = docker exec bbagent-rabbitmq-1 rabbitmqctl -q list_queues name messages_ready messages_unacknowledged consumers 2>$null
    if ($LASTEXITCODE -eq 0) {
        foreach ($row in $rows) {
            $fields = ([string]$row).Trim() -split '\s+'
            if ($fields.Count -ge 4 -and $fields[0] -eq $QueueName) {
                Add-Content -LiteralPath $OutputPath -Value "$([DateTime]::UtcNow.ToString('o')),$QueueName,$($fields[1]),$($fields[2]),$($fields[3])"
                break
            }
        }
    }
    Start-Sleep -Seconds $IntervalSeconds
}
