param(
    [string]$Python = 'python',
    [string]$ArmCompilerBin
)

$ErrorActionPreference = 'Stop'
if ($ArmCompilerBin) {
    $env:CLOCKLINK_ARMCC_BIN = (Resolve-Path -LiteralPath $ArmCompilerBin).Path
}

& $Python (Join-Path $PSScriptRoot 'build-boot.py')
if ($LASTEXITCODE -ne 0) { throw 'Bootloader build failed.' }
& $Python (Join-Path $PSScriptRoot 'build-app.py') -DFW_FACTORY_IMAGE
if ($LASTEXITCODE -ne 0) { throw 'Factory application build failed.' }

$factory = Join-Path $PSScriptRoot 'factory-app'
$app = Join-Path $PSScriptRoot 'device/MDK-ARM/StdPeriph'
New-Item -ItemType Directory -Force -Path $factory | Out-Null
foreach ($extension in 'axf','bin','hex','map') {
    Copy-Item -LiteralPath (Join-Path $app "ClockLink-STM32.$extension") -Destination $factory -Force
}

& $Python (Join-Path $PSScriptRoot 'build-app.py')
if ($LASTEXITCODE -ne 0) { throw 'Update application build failed.' }
& $Python (Join-Path $PSScriptRoot 'pack-images.py')
if ($LASTEXITCODE -ne 0) { throw 'Firmware package creation failed.' }
