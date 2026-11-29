param([Parameter(Mandatory)][string]$Image, [string]$Interface = 'Wi-Fi', [string]$Prefix = 'CXOP-Eval', [switch]$Standalone)
$ErrorActionPreference = 'Stop'
$vbox = Join-Path $env:ProgramFiles 'Oracle\VirtualBox\VBoxManage.exe'
function VBox { & $vbox @args; if ($LASTEXITCODE) { throw "VirtualBox failed: $($args[0])" } }
$bridge = (Get-NetAdapter -Name $Interface).InterfaceDescription
$existing = (VBox list vms) -join "`n"
$nodes = if ($Standalone) { @(1) } else { @(2,1) }
foreach ($i in $nodes) {
    if ($existing.Contains(('"{0}-VM{1}"' -f $Prefix,$i))) { throw "VM name already in use: $Prefix-VM$i" }
}
$homeDir = Join-Path $env:LOCALAPPDATA ("CXOP\" + $Prefix)
New-Item -Type Directory -Force $homeDir | Out-Null
foreach ($i in $nodes) {
    $name = "$Prefix-VM$i"
    $log = Join-Path $homeDir ("$name-" + [guid]::NewGuid() + '.txt')
    VBox import $Image --vsys 0 --vmname $name
    $memory = if ($i -eq 2) { 1280 } else { 4096 }
    VBox modifyvm $name --cpus 1 --memory $memory --ioapic on --apic on --nic1 bridged --bridgeadapter1 $bridge --nictype1 virtio --uart1 0x3F8 4 --uartmode1 file $log
    if (!$Standalone) { VBox modifyvm $name --nic2 intnet --intnet2 "$Prefix-replication" --nictype2 virtio }
    VBox startvm $name --type headless
    Write-Host "$name started. DHCP discovery log: $log"
}
& (Join-Path $PSScriptRoot 'discover.ps1') -Prefix $Prefix -WaitSeconds 240 -Nodes $nodes

