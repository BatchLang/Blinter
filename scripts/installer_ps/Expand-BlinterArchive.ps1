#Requires -Version 5.1
# Expand-Archive -Force calls ZipFile.ExtractToDirectory with an overwrite flag.
# Windows PowerShell 5.1 on current GitHub-hosted images loads an Archive module
# that uses that overload, and .NET Framework does not provide it. The
# two-argument method exists on .NET Framework and on modern .NET. An earlier
# destination is removed first so a second extract does not stop on files
# already present.
try {
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $archivePath = "$($env:BLINTER_TEMP).zip"
    $destinationPath = $env:BLINTER_TEMP
    if (Test-Path -LiteralPath $destinationPath) {
        Remove-Item -LiteralPath $destinationPath -Recurse -Force
    }
    [System.IO.Compression.ZipFile]::ExtractToDirectory($archivePath, $destinationPath)
    exit 0
}
catch {
    Write-Host "ERROR: $_"
    exit 1
}
