param([Parameter(Mandatory)][string]$BuildDirectory, [Parameter(Mandatory)][string]$OutputDirectory)
$ErrorActionPreference = 'Stop'
$vbox = Join-Path $env:ProgramFiles 'Oracle\VirtualBox\VBoxManage.exe'
function VBox { & $vbox @args; if ($LASTEXITCODE) { throw "VirtualBox failed: $($args[0])" } }
New-Item -Type Directory -Force -Path $OutputDirectory | Out-Null
$out = (Resolve-Path $OutputDirectory).Path
$ova = Join-Path $out 'CXOP-Laptop-unsigned.ova'
if (Test-Path $ova) { throw "Output already exists: $ova" }
$work = New-Item -Type Directory -Path (Join-Path $env:TEMP ('cxop-export-' + [guid]::NewGuid()))
$disk = Join-Path $work.FullName 'appliance.vmdk'
$linuxDisk = (& wsl -d Ubuntu -- wslpath -u $disk.Replace('\','/')).Trim()
& wsl -d Ubuntu -u root -- qemu-img convert -f raw -O vmdk "$BuildDirectory/appliance.raw" $linuxDisk
if ($LASTEXITCODE) { throw 'Disk conversion failed.' }
$name = 'CXOP-Template-' + [guid]::NewGuid().ToString('N').Substring(0,8)
VBox createvm --name $name --ostype Ubuntu_64 --basefolder $work.FullName --register
try {
    VBox modifyvm $name --memory 2560 --cpus 2 --ioapic on --x2apic off --apic on --firmware bios --nic1 nat --nictype1 virtio --boot1 disk --boot2 none
    VBox storagectl $name --name SATA --add sata --controller IntelAhci --portcount 2
    VBox storageattach $name --storagectl SATA --port 0 --device 0 --type hdd --medium $disk
    VBox storageattach $name --storagectl SATA --port 1 --device 0 --type dvddrive --medium emptydrive
    $release = Get-Content (Join-Path $PSScriptRoot 'guest/release.json') -Raw | ConvertFrom-Json
    VBox export $name --output $ova --ovf20 --manifest --vsys 0 --product 'CXOP Laptop Emulator' --version ('{0} build {1:d2}' -f $release.version, [int]$release.build)
} finally {
    VBox unregistervm $name
    VBox closemedium disk $disk
}
(Get-FileHash $ova -Algorithm SHA256).Hash.ToLower() + '  ' + (Split-Path -Leaf $ova) | Set-Content -Encoding ascii "$ova.sha256"
foreach ($file in 'Deploy CXOP Pair.cmd','Deploy CXOP Standalone.cmd','deploy-pair.ps1','discover.ps1') {
    Copy-Item (Join-Path $PSScriptRoot $file) $out
}

