param([string]$OutputDirectory = '.\artifacts\virtualbox')
$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$linuxRepo = (& wsl -d Ubuntu -- wslpath -u $repo.Replace('\','/')).Trim()
$id = [guid]::NewGuid().ToString('N')
$build = "/var/tmp/cxop-build-$id"
$ui = New-Item -Type Directory -Path (Join-Path $env:TEMP "cxop-ui-$id")
& npm.cmd install --prefix $ui.FullName --no-audit --no-fund react@19.2.4 react-dom@19.2.4 esbuild@0.25.12
if ($LASTEXITCODE) { throw 'React dependencies failed.' }
Copy-Item (Join-Path $PSScriptRoot 'portal.jsx') $ui.FullName
& (Join-Path $ui.FullName 'node_modules\.bin\esbuild.cmd') (Join-Path $ui.FullName 'portal.jsx') --bundle --minify "--outfile=$($ui.FullName)\portal.js"
if ($LASTEXITCODE) { throw 'Portal build failed.' }
$bundle = (& wsl -d Ubuntu -- wslpath -u ($ui.FullName.Replace('\','/') + '/portal.js')).Trim()
& wsl -d Ubuntu -u root -- mkdir $build
if ($LASTEXITCODE) { throw 'Build directory unavailable.' }
& wsl -d Ubuntu -u root -- cp $bundle "$build/portal.js"
if ($LASTEXITCODE) { throw 'Portal staging failed.' }
foreach ($step in 'base.sh','provision.sh') {
    & wsl -d Ubuntu -u root --cd $build -- bash "$linuxRepo/deploy/virtualbox/$step"
    if ($LASTEXITCODE) { throw "Image build failed at $step. Build directory: $build" }
}
& (Join-Path $PSScriptRoot 'export.ps1') -BuildDirectory $build -OutputDirectory $OutputDirectory

