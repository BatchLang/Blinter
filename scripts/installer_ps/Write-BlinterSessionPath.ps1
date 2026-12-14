#Requires -Version 5.1
$ErrorActionPreference = 'Stop'
$bin = [string]$env:BLINTER_BIN
$path = [string][Environment]::GetEnvironmentVariable('Path', 'Process')
$present = $false
foreach ($segment in @($path -split ';')) {
    if ($segment -ieq $bin) { $present = $true }
}
if ($present) {
    $new = $path
} elseif ([string]::IsNullOrEmpty($path)) {
    $new = $bin
} else {
    $new = $path + ';' + $bin
}
$quote = [char]34
$percent = [char]37
if ($new.IndexOf($quote) -ge 0) { exit 2 }
if ($new.IndexOf([char]10) -ge 0) { exit 2 }
if ($new.IndexOf([char]13) -ge 0) { exit 2 }
$doubled = [string]$percent + [string]$percent
$escaped = $new.Replace([string]$percent, $doubled)
$line = 'set "PATH=' + $escaped + '"'
if ($line.Length -gt (8 * 1000)) { exit 2 }
$codePage = [Console]::OutputEncoding.CodePage
if ($codePage -lt 1) {
    $codePage = [System.Globalization.CultureInfo]::CurrentCulture.TextInfo.OEMCodePage
}
$encoding = [System.Text.Encoding]::GetEncoding($codePage)
$prefix = "@echo off`r`n"
$payload = $prefix + $line + "`r`n"
$encoded = $encoding.GetBytes($payload)
if ($encoding.GetString($encoded) -ne $payload) { exit 2 }
[System.IO.File]::WriteAllBytes([string]$env:BLINTER_PATH_CMD, $encoded)
$env:Path = $new
$whereExe = Join-Path $env:SystemRoot 'System32\where.exe'
$cmdExe = Join-Path $env:SystemRoot 'System32\cmd.exe'
$rawWhere = & $cmdExe /d /c "`"$whereExe`" blinter 2>nul"
$found = @($rawWhere | Where-Object { $_ })
$first = ''
if ($found.Count -gt 0) { $first = [string]$found[0] }
$target = Join-Path $bin 'blinter.exe'
if ($first -and ($first -ine $target)) {
    $warning = 'WARNING: Another blinter is earlier on PATH and will run instead:'
    $warning = $warning + "`r`n" + $first
    $warning = $warning + "`r`n" + 'The standalone folder was appended and will not win:'
    $warning = $warning + "`r`n" + $bin + "`r`n"
    $warnBytes = $encoding.GetBytes($warning)
    if ($encoding.GetString($warnBytes) -ne $warning) {
        $warning = 'WARNING: Another blinter is earlier on PATH and will run instead.'
        $warning = $warning + "`r`n" + 'That path could not be shown in this console code page.'
        $warning = $warning + "`r`n" + 'The standalone folder was appended and will not win:'
        $warning = $warning + "`r`n"
        $warnBytes = $encoding.GetBytes($warning)
        if ($encoding.GetString($warnBytes) -ne $warning) { exit 0 }
    }
    [System.IO.File]::WriteAllBytes([string]$env:BLINTER_WHERE_WARN, $warnBytes)
}
exit 0
