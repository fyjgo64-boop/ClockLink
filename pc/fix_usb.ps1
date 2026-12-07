# 重启 CH32 的 USB 复合设备（需要管理员）。用于 U1 复位后 VCOM 回传卡住的恢复。
# 双击 修复USB链路.bat 会自动请求管理员权限。

$ErrorActionPreference = "Stop"

$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    $args = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$PSCommandPath`"")
    Start-Process powershell -Verb RunAs -ArgumentList $args
    exit
}

$dev = Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue |
    Where-Object { $_.InstanceId -like 'USB\VID_1A86&PID_7021\*' -and $_.Class -eq 'USB' } |
    Select-Object -First 1

if (-not $dev) {
    Write-Host "没有找到 CH32 复合设备（VID_1A86&PID_7021）。" -ForegroundColor Red
    Write-Host "请确认 USB 线/电源/CH32 固件。"
    Read-Host "按回车退出"
    exit 1
}

Write-Host "找到：$($dev.FriendlyName)"
Write-Host "实例：$($dev.InstanceId)"
Write-Host "正在重启 USB 设备..."
& "$env:SystemRoot\System32\pnputil.exe" /restart-device "$($dev.InstanceId)"
Start-Sleep -Seconds 3

Write-Host ""
Write-Host "重启完成。现在测试 PING..."
Set-Location $PSScriptRoot
$env:PYTHONPATH = $PSScriptRoot
python -m clocklink.check_usb
Read-Host "按回车退出"
