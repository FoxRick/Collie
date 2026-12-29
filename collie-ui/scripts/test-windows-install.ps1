# This mutates the current user's installation. Only run on a fresh GitHub-hosted VM.
$ErrorActionPreference = 'Stop'
if (!$IsWindows -or $env:GITHUB_ACTIONS -ne 'true' -or $env:COLLIE_RUNNER -ne 'github-hosted') {
    throw 'Installer tests require a disposable GitHub-hosted Windows runner.'
}

$version = (Get-Content "$PSScriptRoot\..\package.json" -Raw | ConvertFrom-Json).version
$setup = (Get-Item -LiteralPath "$PSScriptRoot\..\dist\Collie-Setup-$version.exe").FullName
# electron-builder derives the NSIS identity from com.collie.app. A change would break upgrades.
$id = '97d4dfa9-a699-54b9-aa18-ade3cd853180'
$registration = "HKCU:\Software\$id"
$uninstall = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\$id"
$custom = Join-Path $env:RUNNER_TEMP 'Collie Custom Path'
$default = Join-Path $env:LOCALAPPDATA 'Programs\collie'
$desktop = Join-Path ([Environment]::GetFolderPath('DesktopDirectory')) 'Collie.lnk'
$menu = Join-Path ([Environment]::GetFolderPath('Programs')) 'Collie.lnk'
$profiles = @("$env:APPDATA\Collie", "$env:USERPROFILE\.collie")

foreach ($path in @($registration, $uninstall, $custom, $default, $desktop, $menu) + $profiles) {
    if (Test-Path -LiteralPath $path) { throw "Expected a clean VM. Found $path" }
}
if (Get-Process -Name Collie -ErrorAction SilentlyContinue) { throw 'Collie is already running.' }
$shell = New-Object -ComObject WScript.Shell
foreach ($profilePath in $profiles) {
    New-Item -ItemType Directory -Path $profilePath | Out-Null
    Set-Content -LiteralPath "$profilePath\fixture.txt" -Value 'keep'
}

function Invoke-SilentSetup([string]$program, [string]$arguments) {
    $process = Start-Process -FilePath $program -ArgumentList $arguments -PassThru -Wait -WindowStyle Hidden
    if ($process.ExitCode -ne 0) { throw "$program failed with exit code $($process.ExitCode)" }
    if (Get-Process -Name Collie -ErrorAction SilentlyContinue) { throw 'Unexpected silent launch.' }
    foreach ($profilePath in $profiles) {
        if ((Get-Content -LiteralPath "$profilePath\fixture.txt" -Raw).Trim() -ne 'keep') {
            throw "Changed profile at $profilePath"
        }
    }
}

function Assert-Installation([string]$directory, [bool]$expectDesktop) {
    if ((Get-ItemPropertyValue -LiteralPath $registration -Name InstallLocation) -ne $directory) {
        throw "Wrong installation directory. Expected $directory"
    }
    if ((Get-ItemPropertyValue -LiteralPath $uninstall -Name DisplayVersion) -ne $version) {
        throw 'Wrong installed version.'
    }
    foreach ($file in 'Collie.exe', 'Uninstall Collie.exe', 'resources\app.asar', 'resources\collie-core\python\python.exe') {
        if (!(Test-Path -LiteralPath "$directory\$file" -PathType Leaf)) { throw "Missing $file" }
    }
    if ((Test-Path -LiteralPath $desktop) -ne $expectDesktop) { throw 'Desktop shortcut choice changed.' }
    foreach ($link in @($menu, $desktop)) {
        if ($link -eq $desktop -and !$expectDesktop) { continue }
        if (!(Test-Path -LiteralPath $link) -or $shell.CreateShortcut($link).TargetPath -ne "$directory\Collie.exe") {
            throw "Missing or incorrect shortcut at $link"
        }
    }
}

function Test-Uninstall([string]$directory) {
    Invoke-SilentSetup "$directory\Uninstall Collie.exe" '/currentuser /S'
    foreach ($path in $registration, $uninstall, $desktop, $menu, "$directory\Collie.exe", "$directory\resources") {
        if (Test-Path -LiteralPath $path) { throw "Uninstall left $path" }
    }
}

Write-Host 'Installing to a custom folder with spaces'
# NSIS expects /D last and unquoted.
Invoke-SilentSetup $setup "/S /D=$custom"
Assert-Installation $custom $true
Remove-Item -LiteralPath $desktop
# Simulate missing files after an interrupted install. A no-op update must fail.
$archive = "$custom\resources\app.asar"
$expected = (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash
Remove-Item -LiteralPath $archive
Write-Host 'Repairing a partial install in update mode, respecting the removed shortcut'
Invoke-SilentSetup $setup '/S --updated'
Assert-Installation $custom $false
if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash -ne $expected) {
    throw 'Update did not restore the original application archive.'
}

# Run the existing offline history, wheel integrity and authenticated IPC checks
# against the installed files. Only the harness may use the runner's Node.
$node = (Get-Command node.exe).Source
$originalPath = $env:PATH
try {
    $env:PATH = "$env:SystemRoot\System32;$env:SystemRoot"
    $env:COLLIE_PACKAGED_RESOURCES = "$custom\resources"
    & $node "$PSScriptRoot\smoke-packaged-core.cjs"
    if ($LASTEXITCODE -ne 0) { throw 'Installed core smoke failed.' }
} finally {
    $env:PATH = $originalPath
    $env:COLLIE_PACKAGED_RESOURCES = $null
}

Write-Host 'Uninstalling and reinstalling in the default folder'
Test-Uninstall $custom
Invoke-SilentSetup $setup '/S'
Assert-Installation $default $true
Test-Uninstall $default
Write-Host 'Silent install, update, uninstall and reinstall passed.'
