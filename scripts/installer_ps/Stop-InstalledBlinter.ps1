#Requires -Version 5.1
$ErrorActionPreference = 'Stop'
$target = Join-Path $env:BLINTER_BIN 'blinter.exe'
$processes = @(Get-CimInstance -ClassName Win32_Process -Filter "Name = 'blinter.exe'")
$stopped = $false
foreach ($process in $processes) {
    $image = [string]$process.ExecutablePath
    if (-not $image) { continue }
    if ($image -ine $target) { continue }
    try {
        Stop-Process -Id $process.ProcessId -Force
        $stopped = $true
        Write-Output $process.ProcessId
    } catch {
        Write-Error $_
        exit 1
    }
}
if (-not $stopped) { exit 0 }
$deadline = (Get-Date).AddSeconds(5)
do {
    try {
        $stream = [System.IO.File]::Open($target, 'Open', 'ReadWrite', 'None')
        $stream.Dispose()
        exit 0
    } catch {
        if ((Get-Date) -ge $deadline) {
            Write-Error 'blinter.exe is still in use.'
            exit 1
        }
        Start-Sleep -Milliseconds 100
    }
} while ($true)
