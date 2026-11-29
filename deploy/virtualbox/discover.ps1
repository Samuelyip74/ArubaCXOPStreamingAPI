param([string]$Prefix = 'CXOP-Eval', [int]$WaitSeconds = 5)
$deadline = (Get-Date).AddSeconds($WaitSeconds)
do {
    $found = 0
    foreach ($i in 1,2) {
        $log = Get-ChildItem (Join-Path $env:LOCALAPPDATA "CXOP\$Prefix") -Filter "$Prefix-VM$i-*.txt" | Sort-Object LastWriteTime -Descending | Select-Object -First 1
        if (!$log) { continue }
        $line = Select-String -LiteralPath $log.FullName -Pattern 'CXOP management (https://[0-9.]+:9443/)' | Select-Object -Last 1
        if ($line) {
            $url = $line.Matches[0].Groups[1].Value
            Write-Output "$Prefix-VM$i  $url"
            $found++
        }
    }
    if ($found -eq 2) { return }
    Start-Sleep 5
} while ((Get-Date) -lt $deadline)
Write-Warning 'Still waiting for guest addresses. Check the Wi-Fi DHCP server and VM consoles.'

