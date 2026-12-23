#Requires -Version 5.1
<#
.SYNOPSIS
    Install and uninstall Blinter by running the real batch scripts.

.DESCRIPTION
    Used by Windows CI. Runs the README install and uninstall one-liners
    against the checkout scripts, then repeats with Unix line endings.
    GitHub-hosted Windows runners are elevated, and both scripts refuse an
    administrator token. RunLevel Limited scheduled tasks stay elevated there,
    so an elevated caller starts the scripts with
    runas /trustlevel:0x20000 (basic user, same account).
#>
[CmdletBinding()]
param(
    [string]$RepoRoot = ""
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
$PSNativeCommandUseErrorActionPreference = $false

if (-not $RepoRoot) {
    $RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
}

function Write-InstallerTestLog {
    param([Parameter(Mandatory)][string]$Message)
    Write-Host "installer-test: $Message"
}

function Get-BlinterInstallLayout {
    $root = Join-Path $env:LOCALAPPDATA "Programs\Blinter"
    $bin = Join-Path $root "bin"
    return [PSCustomObject]@{
        Root        = $root
        Bin         = $bin
        Exe         = Join-Path $bin "blinter.exe"
        ReleaseFile = Join-Path $root "installed_release.txt"
    }
}

function Test-BlinterSessionElevated {
    & cmd.exe /d /c "net session >nul 2>&1"
    return $LASTEXITCODE -eq 0
}

function ConvertTo-BlinterMediumIntegrity {
    param([Parameter(Mandatory)][string]$Path)

    # An elevated parent labels this directory High. The basic-user child cannot create files there.
    $output = & icacls.exe $Path "/setintegritylevel" "(OI)(CI)M"
    if ($LASTEXITCODE -ne 0) {
        $detail = ($output | Out-String).Trim()
        throw "Could not mark $Path medium integrity (exit $LASTEXITCODE): $detail"
    }
    Write-InstallerTestLog "Marked medium integrity: $Path"
}

function Invoke-BlinterBasicUser {
    param([Parameter(Mandatory)][string]$LauncherPath)

    # runas returns before the child exits and always reports exit code 0.
    # The wrapper records the launcher's exit code for the parent to read.
    $exitFile = "$LauncherPath.exit"
    $wrapperPath = "$LauncherPath.basic.cmd"
    $stdoutPath = "$LauncherPath.runas.out"
    $stderrPath = "$LauncherPath.runas.err"
    foreach ($path in @($exitFile, $stdoutPath, $stderrPath)) {
        if (Test-Path -LiteralPath $path) {
            Remove-Item -LiteralPath $path -Force
        }
    }
    if ($wrapperPath.Contains(" ")) {
        throw "Basic-user launcher path contains spaces: $wrapperPath"
    }
    ConvertTo-BlinterMediumIntegrity -Path (Split-Path -Parent $LauncherPath)

    Initialize-BlinterLauncherFile -Destination $wrapperPath -Body @"
@echo off
call "$LauncherPath"
set "RC=%ERRORLEVEL%"
> "$exitFile" echo %RC%
exit /b %RC%
"@
    $cmd = "$env:SystemRoot\System32\cmd.exe"
    $argument = "/trustlevel:0x20000 `"$cmd /d /c $wrapperPath`""
    Write-InstallerTestLog "Starting basic-user process: $argument"
    $process = Start-Process `
        -FilePath "$env:SystemRoot\System32\runas.exe" `
        -ArgumentList $argument `
        -WorkingDirectory "$env:SystemDrive\" `
        -PassThru `
        -NoNewWindow `
        -RedirectStandardOutput $stdoutPath `
        -RedirectStandardError $stderrPath
    if (-not $process.WaitForExit(15000)) {
        Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue
        throw "runas.exe did not return within 15 seconds for $LauncherPath"
    }

    $runasError = ""
    if (Test-Path -LiteralPath $stderrPath) {
        $runasError = ([System.IO.File]::ReadAllText($stderrPath)).Trim()
    }
    if ($runasError) {
        Write-InstallerTestLog "runas stderr: $runasError"
    }
    if ($runasError -match "RUNAS ERROR|Unable to run") {
        throw "Could not start a basic-user process. $runasError"
    }

    $deadline = (Get-Date).AddMinutes(12)
    while (-not (Test-Path -LiteralPath $exitFile) -and (Get-Date) -lt $deadline) {
        Start-Sleep -Milliseconds 250
    }
    if (-not (Test-Path -LiteralPath $exitFile)) {
        $needle = [System.Management.Automation.WildcardPattern]::Escape($wrapperPath)
        $processes = Get-CimInstance -ClassName Win32_Process -Filter "Name = 'cmd.exe'"
        foreach ($item in $processes) {
            if ($item.CommandLine -and $item.CommandLine -like "*$needle*") {
                Stop-Process -Id $item.ProcessId -Force -ErrorAction SilentlyContinue
            }
        }
        throw "Basic-user process did not finish within 12 minutes for $LauncherPath. $runasError"
    }

    $recorded = ([System.IO.File]::ReadAllText($exitFile)).Trim()
    $childExit = 0
    if (-not [int]::TryParse($recorded, [ref]$childExit)) {
        throw "Basic-user exit file contained '$recorded'."
    }
    Write-InstallerTestLog "Basic-user exit=$childExit"
    return $childExit
}

function Invoke-BlinterLauncher {
    param([Parameter(Mandatory)][string]$LauncherPath)

    if (-not (Test-BlinterSessionElevated)) {
        Write-InstallerTestLog "Starting cmd directly: $LauncherPath"
        $output = & cmd.exe /d /c $LauncherPath
        if ($output) {
            Write-InstallerTestLog (($output | Out-String).Trim())
        }
        return $LASTEXITCODE
    }

    return Invoke-BlinterBasicUser -LauncherPath $LauncherPath
}

function Initialize-BlinterLauncherFile {
    param(
        [Parameter(Mandatory)][string]$Destination,
        [Parameter(Mandatory)][string]$Body
    )

    $normalized = $Body -replace "`r`n", "`n" -replace "`r", "`n"
    $crlf = ($normalized.TrimEnd("`n") + "`n") -replace "`n", "`r`n"
    $encoding = [System.Text.UTF8Encoding]::new($false)
    [System.IO.File]::WriteAllText($Destination, $crlf, $encoding)
}

function Invoke-BlinterBatch {
    param(
        [Parameter(Mandatory)][string]$ScriptPath,
        [Parameter(Mandatory)][string]$Mode,
        [Parameter(Mandatory)][string]$TempRoot,
        [Parameter(Mandatory)][string]$Label,
        [string]$Arguments = ""
    )

    $logPath = Join-Path $TempRoot ($Label + ".log")
    $launcherPath = Join-Path $TempRoot ($Label + ".cmd")
    $call = 'call "{0}"' -f $ScriptPath
    if ($Arguments) {
        $call = '{0} {1}' -f $call, $Arguments
    }
    if ($Mode -ne "direct") {
        throw "Unknown installer invocation mode: $Mode"
    }
    $body = @"
@echo off
$call > "$logPath" 2>&1
exit /b %ERRORLEVEL%
"@

    Initialize-BlinterLauncherFile -Destination $launcherPath -Body $body
    Write-InstallerTestLog "Running $ScriptPath mode=$Mode"
    $exitCode = Invoke-BlinterLauncher -LauncherPath $launcherPath
    if (-not (Test-Path -LiteralPath $logPath)) {
        throw "Installer log was not created: $logPath (exit $exitCode)"
    }
    $logBytes = [System.IO.File]::ReadAllBytes($logPath)
    $log = [System.Text.Encoding]::ASCII.GetString($logBytes)
    Write-InstallerTestLog "Finished $Label exit=$exitCode"
    return [PSCustomObject]@{
        ExitCode = $exitCode
        Log      = $log
    }
}

function Get-BlinterReadmeOneLiner {
    param([Parameter(Mandatory)][string]$ScriptFileName)

    $readmePath = Join-Path $RepoRoot "README.md"
    $needle = "scripts/$ScriptFileName"
    $found = @(
        [System.IO.File]::ReadAllLines($readmePath) |
            Where-Object { $_.StartsWith("curl ") -and $_.Contains($needle) }
    )
    if ($found.Count -ne 1) {
        throw "README.md must contain exactly one curl one-liner for $ScriptFileName."
    }
    return $found[0]
}

function Get-BlinterReadmeRemainder {
    param(
        [Parameter(Mandatory)][string]$OneLiner,
        [Parameter(Mandatory)][string]$StartToken,
        [string]$Arguments = ""
    )

    $index = $OneLiner.IndexOf($StartToken)
    if ($index -lt 0) {
        throw "README one-liner does not contain '$StartToken': $OneLiner"
    }
    $remainder = $OneLiner.Substring($index)
    if ($Arguments) {
        $remainder = $remainder.Replace($StartToken, "$StartToken $Arguments")
    }
    return $remainder
}

function Get-BlinterPathSegment {
    param([Parameter(Mandatory)][string]$PathText)

    return @(
        $PathText.Trim() -split ";" |
            Where-Object { $_ -ne "" }
    )
}

function Assert-BlinterPathPreserved {
    param(
        [Parameter(Mandatory)][string]$BeforePath,
        [Parameter(Mandatory)][string]$AfterPath
    )

    $before = Get-BlinterPathSegment -PathText $BeforePath
    $after = Get-BlinterPathSegment -PathText $AfterPath
    foreach ($segment in $before) {
        $kept = $false
        foreach ($candidate in $after) {
            if ($candidate -eq $segment) {
                $kept = $true
                break
            }
        }
        if (-not $kept) {
            throw "PATH lost segment '$segment'."
        }
    }
    $windowsApps = @(
        $before | Where-Object { $_ -like "*\WindowsApps" -or $_ -like "*\WindowsApps\" }
    )
    foreach ($segment in $windowsApps) {
        $kept = $false
        foreach ($candidate in $after) {
            if ($candidate -eq $segment) {
                $kept = $true
                break
            }
        }
        if (-not $kept) {
            throw "PATH lost WindowsApps segment '$segment'."
        }
    }
}

function Invoke-BlinterReadmeCommand {
    param(
        [Parameter(Mandatory)][string]$ScriptFileName,
        [Parameter(Mandatory)][string]$StartToken,
        [Parameter(Mandatory)][string]$WorkDir,
        [Parameter(Mandatory)][string]$TempRoot,
        [Parameter(Mandatory)][string]$Label,
        [string]$Arguments = ""
    )

    $oneLiner = Get-BlinterReadmeOneLiner -ScriptFileName $ScriptFileName
    $remainder = Get-BlinterReadmeRemainder -OneLiner $oneLiner -StartToken $StartToken -Arguments $Arguments
    $logPath = Join-Path $TempRoot ($Label + ".log")
    $launcherPath = Join-Path $TempRoot ($Label + ".cmd")
    $cwdBeforePath = Join-Path $TempRoot ($Label + ".cwd-before")
    $cwdAfterPath = Join-Path $TempRoot ($Label + ".cwd-after")
    $pathBeforePath = Join-Path $TempRoot ($Label + ".path-before")
    $pathAfterPath = Join-Path $TempRoot ($Label + ".path-after")
    $downloadPath = Join-Path $WorkDir $ScriptFileName
    $body = @"
@echo off
cd /d "$WorkDir"
if errorlevel 1 exit /b 1
> "$cwdBeforePath" echo %CD%
> "$pathBeforePath" echo %PATH%
($remainder) > "$logPath" 2>&1
set "ERR=%ERRORLEVEL%"
> "$cwdAfterPath" echo %CD%
> "$pathAfterPath" echo %PATH%
exit /b %ERR%
"@
    Initialize-BlinterLauncherFile -Destination $launcherPath -Body $body
    Write-InstallerTestLog "Running README remainder '$remainder'"
    $exitCode = Invoke-BlinterLauncher -LauncherPath $launcherPath
    if (-not (Test-Path -LiteralPath $logPath)) {
        throw "Installer log was not created: $logPath (exit $exitCode)"
    }
    foreach ($required in @($cwdBeforePath, $cwdAfterPath, $pathBeforePath, $pathAfterPath)) {
        if (-not (Test-Path -LiteralPath $required)) {
            throw "README launcher did not write $required (exit $exitCode)"
        }
    }
    $logBytes = [System.IO.File]::ReadAllBytes($logPath)
    $log = [System.Text.Encoding]::ASCII.GetString($logBytes)
    $cwdBefore = ([System.IO.File]::ReadAllText($cwdBeforePath)).Trim()
    $cwdAfter = ([System.IO.File]::ReadAllText($cwdAfterPath)).Trim()
    $pathBefore = [System.IO.File]::ReadAllText($pathBeforePath)
    $pathAfter = [System.IO.File]::ReadAllText($pathAfterPath)
    if ($cwdAfter -ne $cwdBefore) {
        throw "Working directory changed from '$cwdBefore' to '$cwdAfter'.`n$log"
    }
    if ($cwdAfter -ne $WorkDir) {
        throw "Working directory '$cwdAfter' is not the README work folder '$WorkDir'.`n$log"
    }
    Assert-BlinterPathPreserved -BeforePath $pathBefore -AfterPath $pathAfter
    Write-InstallerTestLog "Finished $Label exit=$exitCode"
    return [PSCustomObject]@{
        ExitCode     = $exitCode
        Log          = $log
        DownloadPath = $downloadPath
    }
}

function Assert-BlinterLog {
    param(
        [Parameter(Mandatory)][string]$Log,
        [Parameter(Mandatory)][string[]]$Required,
        [Parameter(Mandatory)][string[]]$Forbidden
    )

    foreach ($pattern in $Required) {
        if ($Log -notmatch $pattern) {
            throw "Log did not match '$pattern'.`n$Log"
        }
    }
    foreach ($pattern in $Forbidden) {
        if ($Log -match $pattern) {
            throw "Log matched forbidden pattern '$pattern'.`n$Log"
        }
    }
}

function Test-BlinterBinOnUserPath {
    param([Parameter(Mandatory)][string]$BinPath)

    $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
    if (-not $userPath) {
        return $false
    }
    $segments = @($userPath -split ";" | Where-Object { $_ -ne "" })
    foreach ($segment in $segments) {
        if ($segment -eq $BinPath) {
            return $true
        }
    }
    return $false
}

function Assert-BlinterInstalled {
    $layout = Get-BlinterInstallLayout
    if (-not (Test-Path -LiteralPath $layout.Exe)) {
        throw "blinter.exe was not installed at $($layout.Exe)"
    }
    # Width keeps a long package path on one line. Line 1 of the release
    # marker is the vX.Y.Z tag. Line 2 is x64 or arm64.
    $versionOutput = (& $layout.Exe --version 2>&1 | Out-String -Width 4096).Trim()
    Write-InstallerTestLog "Installed version: $versionOutput"
    $versionPattern = '^v(\d+\.\d+\.\d+) \((standalone exe|Python \d+\.\d+, .+)\)$'
    if ($versionOutput -notmatch $versionPattern) {
        throw "Unexpected blinter --version output: $versionOutput"
    }
    $versionTag = "v$($Matches[1])"
    $markerText = [System.IO.File]::ReadAllText($layout.ReleaseFile)
    $markerLines = @($markerText -split "`r`n|`n|`r" | Where-Object { $_ -ne "" })
    if ($markerLines.Count -lt 2 -or $markerLines[0] -ne $versionTag) {
        throw "Release marker '$markerText' does not match blinter version '$versionTag' from '$versionOutput'"
    }
    if ($markerLines[1] -notin @("x64", "arm64")) {
        throw "Release marker build '$($markerLines[1])' is not x64 or arm64"
    }
    if (-not (Test-BlinterBinOnUserPath -BinPath $layout.Bin)) {
        throw "User PATH does not contain $($layout.Bin)"
    }
}

function Assert-BlinterRemoved {
    $layout = Get-BlinterInstallLayout
    if (Test-Path -LiteralPath $layout.Exe) {
        throw "blinter.exe still exists at $($layout.Exe)"
    }
    if (Test-Path -LiteralPath $layout.Root) {
        throw "Install directory still exists at $($layout.Root)"
    }
    if (Test-BlinterBinOnUserPath -BinPath $layout.Bin) {
        throw "User PATH still contains $($layout.Bin)"
    }
    Write-InstallerTestLog "Install directory and User PATH entry removed"
}

function Assert-BlinterChildIsUnelevated {
    param([Parameter(Mandatory)][string]$TempRoot)

    $probePath = Join-Path $TempRoot "elevation-probe.cmd"
    $markerPath = Join-Path $TempRoot "elevation-probe-ran.txt"
    Initialize-BlinterLauncherFile -Destination $probePath -Body @"
@echo off
> "$markerPath" echo RAN
whoami /groups | findstr /c:"Mandatory Label" >> "$markerPath"
net session >nul 2>&1
exit /b %ERRORLEVEL%
"@
    $exitCode = Invoke-BlinterLauncher -LauncherPath $probePath
    $markerText = ""
    if (Test-Path -LiteralPath $markerPath) {
        $markerText = ([System.IO.File]::ReadAllText($markerPath)).Trim()
    }
    Write-InstallerTestLog "Unelevated probe exit=$exitCode marker=$markerText"
    if (-not $markerText) {
        throw "Unelevated probe did not run (exit $exitCode)."
    }
    if ($exitCode -eq 0) {
        throw "Installer process is still elevated. install_blinter.cmd refuses administrator tokens. $markerText"
    }
}

function Invoke-BlinterCleanupUninstall {
    param(
        [Parameter(Mandatory)][string]$ScriptPath,
        [Parameter(Mandatory)][string]$TempRoot
    )

    $result = Invoke-BlinterBatch -ScriptPath $ScriptPath -Mode "direct" -TempRoot $TempRoot -Label "cleanup-uninstall"
    if ($result.ExitCode -ne 0) {
        Write-InstallerTestLog "Cleanup uninstall exited $($result.ExitCode)"
        Write-Host $result.Log
    }
}

function Assert-BlinterInstallRefused {
    param(
        [Parameter(Mandatory)][string]$InstallScript,
        [Parameter(Mandatory)][string]$TempRoot,
        [Parameter(Mandatory)][string]$Label,
        [string]$Arguments = "",
        [Parameter(Mandatory)][string]$RequiredPattern
    )

    $layout = Get-BlinterInstallLayout
    $rootExisted = Test-Path -LiteralPath $layout.Root
    $result = Invoke-BlinterBatch -ScriptPath $InstallScript -Mode "direct" -TempRoot $TempRoot -Label $Label -Arguments $Arguments
    if ($result.ExitCode -eq 0) {
        throw "Install with arguments '$Arguments' should have failed.`n$($result.Log)"
    }
    if ($result.Log -notmatch $RequiredPattern) {
        throw "Log did not match '$RequiredPattern'.`n$($result.Log)"
    }
    if ($result.Log -match "Installed blinter.exe|Extracting Blinter") {
        throw "Refused install still downloaded or extracted.`n$($result.Log)"
    }
    if (-not $rootExisted -and (Test-Path -LiteralPath $layout.Root)) {
        throw "Refused install created $($layout.Root)"
    }
    Write-InstallerTestLog "Refused install $Label"
}

function Get-BlinterHostArch {
    # PROCESSOR_ARCHITEW6432 names the real CPU for 32-bit and emulated processes.
    $hostArch = $env:PROCESSOR_ARCHITEW6432
    if (-not $hostArch) {
        $hostArch = $env:PROCESSOR_ARCHITECTURE
    }
    return $hostArch
}

function Get-BlinterNativeBuild {
    $hostArch = Get-BlinterHostArch
    if ($hostArch -eq "ARM64") {
        return "arm64"
    }
    if ($hostArch -eq "AMD64") {
        return "x64"
    }
    throw "Unsupported processor architecture for this test: $hostArch"
}

function Invoke-BlinterInstallScenario {
    param(
        [Parameter(Mandatory)][string]$Name,
        [Parameter(Mandatory)][string]$InstallScript,
        [Parameter(Mandatory)][string]$UninstallScript,
        [Parameter(Mandatory)][string]$WorkDir,
        [Parameter(Mandatory)][string]$TempRoot,
        [Parameter(Mandatory)][AllowEmptyString()][string]$Arguments,
        [Parameter(Mandatory)][string]$ExpectedArch
    )

    Write-InstallerTestLog "Scenario $Name (readme) arguments='$Arguments' expecting $ExpectedArch"
    Copy-Item -LiteralPath $InstallScript -Destination (Join-Path $WorkDir "install_blinter.cmd") -Force
    $installed = Invoke-BlinterReadmeCommand `
        -ScriptFileName "install_blinter.cmd" `
        -StartToken "call install_blinter.cmd" `
        -WorkDir $WorkDir `
        -TempRoot $TempRoot `
        -Label "$Name-install" `
        -Arguments $Arguments
    if ($installed.ExitCode -ne 0) {
        throw "Install exited $($installed.ExitCode).`n$($installed.Log)"
    }
    if (Test-Path -LiteralPath $installed.DownloadPath) {
        throw "README install left $($installed.DownloadPath) in place.`n$($installed.Log)"
    }
    Assert-BlinterLog -Log $installed.Log -Required @(
        "Selected build: $ExpectedArch",
        "Installing Blinter",
        "(?m)^OK\s*$",
        "SUCCESS: Blinter",
        "installed successfully"
    ) -Forbidden @(
        "Installation failed",
        "cannot find the batch label",
        "The batch file cannot be found",
        "SHA256 digest mismatch",
        "does not exist. Provide the path"
    )
    Assert-BlinterInstalled

    Copy-Item -LiteralPath $UninstallScript -Destination (Join-Path $WorkDir "uninstall_blinter.cmd") -Force
    $removed = Invoke-BlinterReadmeCommand `
        -ScriptFileName "uninstall_blinter.cmd" `
        -StartToken "call uninstall_blinter.cmd" `
        -WorkDir $WorkDir `
        -TempRoot $TempRoot `
        -Label "$Name-uninstall"
    if ($removed.ExitCode -ne 0) {
        throw "Uninstall exited $($removed.ExitCode).`n$($removed.Log)"
    }
    if (Test-Path -LiteralPath $removed.DownloadPath) {
        throw "README uninstall left $($removed.DownloadPath) in place.`n$($removed.Log)"
    }
    Assert-BlinterLog -Log $removed.Log -Required @(
        "SUCCESS: Blinter uninstalled successfully"
    ) -Forbidden @(
        "Uninstallation failed",
        "cannot find the batch label",
        "The batch file cannot be found",
        "completed with warnings",
        "Nothing to uninstall"
    )
    Assert-BlinterRemoved
    Write-InstallerTestLog "Scenario $Name passed"
}

function ConvertTo-BlinterLfScript {
    param(
        [Parameter(Mandatory)][string]$Source,
        [Parameter(Mandatory)][string]$Destination
    )

    $text = [System.IO.File]::ReadAllText($Source)
    $text = $text -replace "`r`n", "`n" -replace "`r", "`n"
    $encoding = [System.Text.UTF8Encoding]::new($false)
    [System.IO.File]::WriteAllText($Destination, $text, $encoding)
    $bytes = [System.IO.File]::ReadAllBytes($Destination)
    if ($bytes -contains 13) {
        throw "LF copy still contains CR bytes: $Destination"
    }
    Write-InstallerTestLog "Wrote LF copy $Destination"
}

# Executing the file runs the scenarios. Dot-sourcing only defines the helpers.
if ($MyInvocation.InvocationName -ne '.') {
if ($env:OS -ne "Windows_NT") {
    throw "Installer script tests require Windows."
}

$installScript = Join-Path $RepoRoot "scripts\install_blinter.cmd"
$uninstallScript = Join-Path $RepoRoot "scripts\uninstall_blinter.cmd"
foreach ($required in @($installScript, $uninstallScript)) {
    if (-not (Test-Path -LiteralPath $required)) {
        throw "Required script not found: $required"
    }
}

$tempRoot = Join-Path $env:TEMP ("blinter-install-ci-" + [Guid]::NewGuid().ToString("n"))
New-Item -ItemType Directory -Path $tempRoot | Out-Null
Write-InstallerTestLog "Work directory: $tempRoot"
Write-InstallerTestLog "Repository: $RepoRoot"
$callerElevated = Test-BlinterSessionElevated
Write-InstallerTestLog "Caller is elevated=$callerElevated"
if ($callerElevated) {
    ConvertTo-BlinterMediumIntegrity -Path $tempRoot
}

try {
    Assert-BlinterChildIsUnelevated -TempRoot $tempRoot
    Invoke-BlinterCleanupUninstall -ScriptPath $uninstallScript -TempRoot $tempRoot
    Assert-BlinterInstallRefused `
        -InstallScript $installScript `
        -TempRoot $tempRoot `
        -Label "refuse-bad-arg" `
        -Arguments "sparc" `
        -RequiredPattern "Usage: install_blinter\.cmd \[x64\|arm64\]"
    $hostArch = Get-BlinterHostArch
    $nativeBuild = Get-BlinterNativeBuild
    Write-InstallerTestLog "Host architecture: $hostArch, native build: $nativeBuild"
    if ($hostArch -ne "ARM64") {
        Assert-BlinterInstallRefused `
            -InstallScript $installScript `
            -TempRoot $tempRoot `
            -Label "refuse-arm64" `
            -Arguments "arm64" `
            -RequiredPattern "cannot be installed on this PC"
    }
    $readmeDir = Join-Path $tempRoot "readme work"
    New-Item -ItemType Directory -Path $readmeDir | Out-Null
    if ($callerElevated) {
        ConvertTo-BlinterMediumIntegrity -Path $readmeDir
    }
    if ($readmeDir.TrimEnd("\") -eq $env:SystemDrive) {
        throw "README work directory must not be the system drive root: $readmeDir"
    }
    if ($readmeDir -notmatch " ") {
        throw "README work directory must contain a space: $readmeDir"
    }
    Invoke-BlinterInstallScenario `
        -Name "repository" `
        -InstallScript $installScript `
        -UninstallScript $uninstallScript `
        -WorkDir $readmeDir `
        -TempRoot $tempRoot `
        -Arguments "" `
        -ExpectedArch $nativeBuild

    $lfDir = Join-Path $tempRoot "lf work"
    New-Item -ItemType Directory -Path $lfDir | Out-Null
    if ($callerElevated) {
        ConvertTo-BlinterMediumIntegrity -Path $lfDir
    }
    $lfInstall = Join-Path $tempRoot "lf-install_blinter.cmd"
    $lfUninstall = Join-Path $tempRoot "lf-uninstall_blinter.cmd"
    ConvertTo-BlinterLfScript -Source $installScript -Destination $lfInstall
    ConvertTo-BlinterLfScript -Source $uninstallScript -Destination $lfUninstall
    Invoke-BlinterInstallScenario `
        -Name "github-raw-lf" `
        -InstallScript $lfInstall `
        -UninstallScript $lfUninstall `
        -WorkDir $lfDir `
        -TempRoot $tempRoot `
        -Arguments "x64" `
        -ExpectedArch "x64"

    Write-InstallerTestLog "Installer and uninstaller passed"
} finally {
    try {
        Invoke-BlinterCleanupUninstall -ScriptPath $uninstallScript -TempRoot $tempRoot
    } catch {
        Write-InstallerTestLog "Cleanup uninstall failed: $($_.Exception.Message)"
    }
    if (Test-Path -LiteralPath $tempRoot) {
        Remove-Item -LiteralPath $tempRoot -Recurse -Force
    }
}
}
