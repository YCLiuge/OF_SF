function Wait-RealmUpdateWarning {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory=$true)][ValidatePattern('^[a-f0-9]{32}$')][string]$OperationId,
        [Parameter(Mandatory=$true)][string]$TokenFile,
        [ValidateRange(1,65535)][int]$AdminPort = 18991
    )

    $token = [IO.File]::ReadAllText((Resolve-Path -LiteralPath $TokenFile).Path).Trim()
    $headers = @{ Authorization = 'Bearer ' + $token }
    $body = @{ operation_id = $OperationId } | ConvertTo-Json -Compress
    $notice = Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:$AdminPort/admin/v1/operations/update-warning" `
        -ContentType 'application/json' -Headers $headers -Body $body -TimeoutSec 15 -ErrorAction Stop
    $seconds = $notice.result.remaining_seconds
    $recipients = $notice.result.recipients
    if ($notice.ok -ne $true -or ($seconds -isnot [int] -and $seconds -isnot [long]) -or $seconds -lt 0 -or $seconds -gt 120 -or
        ($recipients -isnot [int] -and $recipients -isnot [long]) -or $recipients -lt 0) {
        throw 'The realm did not confirm the update warning.'
    }
    $clock = [Diagnostics.Stopwatch]::StartNew()
    while ($clock.Elapsed.TotalSeconds -lt $seconds) {
        $left = [int][Math]::Ceiling($seconds - $clock.Elapsed.TotalSeconds)
        Start-Sleep -Seconds ([Math]::Min($left, 30))
    }
    return @{ operationId = $OperationId; recipients = $recipients; waitedSeconds = $seconds }
}
