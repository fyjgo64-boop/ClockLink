param(
    [string]$Python = 'python',
    [string]$Cargo = 'cargo',
    [string]$OutputDirectory = (Join-Path $PSScriptRoot 'build-desktop'),
    [string]$CoreExecutable,
    [string]$FirmwarePackage = (Join-Path $PSScriptRoot '../release/ClockLink-1.7.5.clkfw'),
    [string]$FirmwareLabel
)

$ErrorActionPreference = 'Stop'
$desktopRoot = [IO.Path]::GetFullPath($OutputDirectory)
$distribution = Join-Path $desktopRoot 'ClockLink'
if (Test-Path -LiteralPath $distribution) {
    throw "Choose an output directory without an existing ClockLink build: $distribution"
}

& $Python -c 'import struct, sys; sys.exit(0 if sys.platform == "win32" and struct.calcsize("P") == 8 else 1)'
if ($LASTEXITCODE -ne 0) { throw 'Windows x64 Python is required.' }

$firmware = Get-Item -LiteralPath $FirmwarePackage
$firmwareDirectory = Join-Path $desktopRoot 'firmware'
New-Item -ItemType Directory -Path $firmwareDirectory -Force | Out-Null
$bundledFirmware = Join-Path $firmwareDirectory 'ClockLink.clkfw'
switch ($firmware.Extension) {
    '.hex' {
        & $Python (Join-Path $PSScriptRoot '../pack_app.py') $firmware.FullName -o $bundledFirmware
        if ($LASTEXITCODE -ne 0) { throw 'Firmware export failed.' }
    }
    '.clkfw' { Copy-Item -LiteralPath $firmware.FullName -Destination $bundledFirmware -Force }
    default { throw 'Select a ClockLink .clkfw package or a relocated APP .hex.' }
}
if ([string]::IsNullOrWhiteSpace($FirmwareLabel)) { $FirmwareLabel = $firmware.BaseName }
[IO.File]::WriteAllText((Join-Path $firmwareDirectory 'firmware-name.txt'), $FirmwareLabel.Trim())

if (-not $CoreExecutable) {
    $crate = Join-Path $PSScriptRoot 'rust-core'
    $target = Join-Path $desktopRoot 'rust'
    & $Cargo build --locked --release --manifest-path (Join-Path $crate 'Cargo.toml') --target-dir $target
    if ($LASTEXITCODE -ne 0) { throw 'Rust release build failed.' }
    $CoreExecutable = Join-Path $target 'release/clocklink-core.exe'
}
$core = (Get-Item -LiteralPath $CoreExecutable).FullName
$branding = Join-Path $desktopRoot 'branding'
$extension = Join-Path $PSScriptRoot 'ysu-course-extension'
& $Python (Join-Path $PSScriptRoot 'export_logo.py') $branding
if ($LASTEXITCODE -ne 0) { throw 'Icon export failed.' }

$previousCore = $env:CLOCKLINK_RELEASE_CORE
$previousIcon = $env:CLOCKLINK_RELEASE_ICON
$previousFirmware = $env:CLOCKLINK_RELEASE_FIRMWARE
try {
    $env:CLOCKLINK_RELEASE_CORE = $core
    $env:CLOCKLINK_RELEASE_ICON = Join-Path $branding 'ClockLink.ico'
    $env:CLOCKLINK_RELEASE_FIRMWARE = $bundledFirmware
    & $Python -m PyInstaller --distpath $desktopRoot --workpath (Join-Path $desktopRoot 'pyinstaller') (Join-Path $PSScriptRoot 'ClockLink.spec')
    if ($LASTEXITCODE -ne 0) { throw 'Packaging failed.' }
} finally {
    $env:CLOCKLINK_RELEASE_CORE = $previousCore
    $env:CLOCKLINK_RELEASE_ICON = $previousIcon
    $env:CLOCKLINK_RELEASE_FIRMWARE = $previousFirmware
}

Copy-Item -LiteralPath $extension -Destination (Join-Path $distribution 'Edge扩展') -Recurse
Copy-Item -LiteralPath (Join-Path $branding 'ClockLink.png'), (Join-Path $branding 'ClockLink.ico'), (Join-Path $PSScriptRoot '发布版说明.md') -Destination $distribution
$licenses = Join-Path $distribution 'Licenses'
New-Item -ItemType Directory -Path $licenses -Force | Out-Null
Copy-Item -Path (Join-Path $PSScriptRoot 'release-licenses/*') -Destination $licenses
$pythonLicense = & $Python -c 'from pathlib import Path; import sys; print(Path(sys.base_prefix) / "LICENSE.txt")'
if (Test-Path -LiteralPath $pythonLicense) {
    Copy-Item -LiteralPath $pythonLicense -Destination (Join-Path $licenses 'Python.txt')
}
Write-Output (Join-Path $distribution 'ClockLink.exe')
