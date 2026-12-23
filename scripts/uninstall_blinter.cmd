@echo off
setlocal enabledelayedexpansion
REM Keep the caller's directory. The uninstaller switches to the system drive.
if not defined BLINTER_CALLER_DIR set "BLINTER_CALLER_DIR=%CD%"
REM cmd.exe stops finding labels in an LF-only script after about 12KB.
REM Rewrite this file with CRLF and run that copy.
if defined BLINTER_CRLF_REEXEC goto :blinter_crlf_ready
set "BLINTER_CRLF_REEXEC=1"
set "BLINTER_SELF=%~f0"
set "BLINTER_CRLF_COPY=%TEMP%\blinter_crlf_%RANDOM%_%RANDOM%.cmd"
set "BLINTER_CRLF_PS=%TEMP%\blinter_crlf_%RANDOM%_%RANDOM%.ps1"

:write_crlf_script
(
echo $bytes = [System.IO.File]::ReadAllBytes($env:BLINTER_SELF^)
echo if ($bytes -contains 13^) { exit 0 }
echo $list = New-Object System.Collections.Generic.List[byte]
echo foreach ($byte in $bytes^) {
echo     if ($byte -eq 10^) { $list.Add(13^) }
echo     $list.Add($byte^)
echo }
echo [System.IO.File]::WriteAllBytes($env:BLINTER_CRLF_COPY, $list.ToArray(^)^)
echo exit 3
) > "%BLINTER_CRLF_PS%"
PowerShell -NoProfile -ExecutionPolicy RemoteSigned -File "%BLINTER_CRLF_PS%"
set "BLINTER_CRLF_PS_EXIT=!errorlevel!"
del /F /Q "%BLINTER_CRLF_PS%" >nul 2>&1
if errorlevel 1 set "BLINTER_CRLF_PS_EXIT=!BLINTER_CRLF_PS_EXIT!"
if !BLINTER_CRLF_PS_EXIT! equ 3 goto :blinter_crlf_reexec
if !BLINTER_CRLF_PS_EXIT! neq 0 goto :blinter_crlf_failed
goto :blinter_crlf_ready

REM Run the CRLF copy and return its exit code.
:blinter_crlf_reexec
cmd /c call "%BLINTER_CRLF_COPY%"
set "BLINTER_REEXEC_EXIT=!errorlevel!"
if defined BLINTER_CRLF_COPY del /F /Q "%BLINTER_CRLF_COPY%" >nul 2>&1
if errorlevel 1 set "BLINTER_REEXEC_EXIT=!BLINTER_REEXEC_EXIT!"
REM The prefix runs from the original file, which may still be LF-only, so this
REM restore cannot call a label that sits past the 12KB label-lookup limit.
if defined BLINTER_CALLER_DIR cd /d "%BLINTER_CALLER_DIR%" >nul 2>&1
exit /b !BLINTER_REEXEC_EXIT!

REM Stop when the line-ending rewrite fails.
:blinter_crlf_failed
echo ERROR: Could not normalize the script line endings.
if defined BLINTER_CALLER_DIR cd /d "%BLINTER_CALLER_DIR%" >nul 2>&1
exit /b 1

REM Line endings are safe for label lookup.
:blinter_crlf_ready

REM ============================================================================
REM Blinter Uninstaller
REM Purpose: Remove Blinter from %LOCALAPPDATA% and user PATH
REM Author: tboy1337
REM Repository: https://github.com/BatchLang/Blinter
REM ============================================================================

REM Attempt to change to system drive to avoid issues with current directory/drive
cd /d "%SystemDrive%" >nul 2>&1
if "%errorlevel%" neq "0" (
    echo Failed to change to %SystemDrive%. Error code: %errorlevel%
)

REM Check if running as administrator (script should run as normal user)
net session >nul 2>&1
if "%errorlevel%" equ "0" (
    echo ERROR: This script is intended to be run as a user. Please run without administrator privileges.
    goto :error_exit
)

set "BLINTER_DIR=%LOCALAPPDATA%\Programs\Blinter"
set "BLINTER_BIN=%BLINTER_DIR%\bin"
set "BLINTER_RELEASE_FILE=%BLINTER_DIR%\installed_release.txt"
set "BLINTER_TEMP=%TEMP%\blinter_uninstall_%RANDOM%_%RANDOM%"

echo +=====================+
echo + Blinter Uninstaller +
echo +=====================+
echo.

REM A missing folder can still leave the bin directory on User PATH.
set FILES_FOUND=0
set REMOVAL_FAILED=0
if exist "%BLINTER_DIR%" set FILES_FOUND=1
if not exist "%BLINTER_DIR%" (
    echo Blinter installation not found at: %BLINTER_DIR%
    echo.
    echo Checking User PATH for a leftover Blinter folder...
    echo.
    goto :remove_from_path
)

REM Display current version if available
if exist "%BLINTER_BIN%\blinter.exe" (
    echo Current installed version:
    "%BLINTER_BIN%\blinter.exe" --version 2>nul
    echo.
)

if exist "%BLINTER_RELEASE_FILE%" (
    set /p INSTALLED_RELEASE=<"%BLINTER_RELEASE_FILE%"
    if not "!INSTALLED_RELEASE!"=="" (
        if /i not "!INSTALLED_RELEASE:~0,1!"=="v" set "INSTALLED_RELEASE="
    )
    if not "!INSTALLED_RELEASE!"=="" (
        echo Installed release: "!INSTALLED_RELEASE!"
        echo.
    )
)

echo Removing Blinter from: %BLINTER_DIR%
echo.

REM Terminate running Blinter processes before file removal
echo.
echo Checking for running Blinter processes...
echo.

set PROCESSES_KILLED=0
set "PS_STOP_BLINTER=%BLINTER_TEMP%_stop.ps1"
set "PS_STOP_OUT=%BLINTER_TEMP%_stop.out"
set "PS_STOP_ERR=%BLINTER_TEMP%_stop.err"
call :write_stop_blinter_script
powershell -NoProfile -ExecutionPolicy RemoteSigned -File "!PS_STOP_BLINTER!" > "!PS_STOP_OUT!" 2> "!PS_STOP_ERR!"
if !errorlevel! neq 0 (
    echo WARNING: Failed to stop the installed blinter.exe.
    if exist "!PS_STOP_ERR!" type "!PS_STOP_ERR!"
    echo.
)
for /f "usebackq delims=" %%p in ("!PS_STOP_OUT!") do (
    echo Terminated !BLINTER_BIN!\blinter.exe ^(PID %%p^)
    set PROCESSES_KILLED=1
)
if exist "!PS_STOP_BLINTER!" del /F /Q "!PS_STOP_BLINTER!" >nul 2>&1
if exist "!PS_STOP_OUT!" del /F /Q "!PS_STOP_OUT!" >nul 2>&1
if exist "!PS_STOP_ERR!" del /F /Q "!PS_STOP_ERR!" >nul 2>&1

if !PROCESSES_KILLED! equ 0 (
    echo No running Blinter processes found.
    echo.
)

REM Remove Blinter executables and release marker
echo Removing Blinter files...
echo.

set REMOVAL_FAILED=0
if exist "%BLINTER_BIN%\blinter.exe" (
    del /F /Q "%BLINTER_BIN%\blinter.exe" >nul 2>&1
    if !errorlevel! equ 0 (
        echo Removed blinter.exe
    ) else (
        echo ERROR: Failed to remove blinter.exe. Error code: !errorlevel!
        set REMOVAL_FAILED=1
    )
)

if exist "%BLINTER_RELEASE_FILE%" (
    del /F /Q "%BLINTER_RELEASE_FILE%" >nul 2>&1
    if !errorlevel! equ 0 (
        echo Removed installed_release.txt
    ) else (
        echo ERROR: Failed to remove installed_release.txt. Error code: !errorlevel!
        set REMOVAL_FAILED=1
    )
)

if !REMOVAL_FAILED! equ 1 (
    echo.
    echo WARNING: Some files could not be removed.
    echo This may be because they are still in use or protected.
    echo.
)

REM Remove Blinter from PATH
:remove_from_path
echo.
echo Removing Blinter from User PATH...
echo.
set PATH_REMOVED=0
set "PS_REMOVE_PATH=%BLINTER_TEMP%_remove_path.ps1"
set "PS_REMOVE_OUT=%BLINTER_TEMP%_remove.out"
call :write_remove_path_script
powershell -NoProfile -ExecutionPolicy RemoteSigned -File "!PS_REMOVE_PATH!" > "!PS_REMOVE_OUT!" 2>&1
set "PS_REMOVE_EXIT=!errorlevel!"
if exist "!PS_REMOVE_OUT!" type "!PS_REMOVE_OUT!"
REM LINT:IGNORE W011
findstr /C:"Blinter removed from User PATH" "!PS_REMOVE_OUT!" >nul 2>&1
if not errorlevel 1 set PATH_REMOVED=1
if !PS_REMOVE_EXIT! neq 0 (
    echo WARNING: Failed to remove Blinter from User PATH.
    echo You may need to manually remove it from your environment variables.
    echo.
    set REMOVAL_FAILED=1
)
if exist "!PS_REMOVE_PATH!" del /F /Q "!PS_REMOVE_PATH!" >nul 2>&1
if exist "!PS_REMOVE_OUT!" del /F /Q "!PS_REMOVE_OUT!" >nul 2>&1

REM Remove Blinter installation directory after file and PATH cleanup
if exist "%BLINTER_DIR%" (
    echo.
    echo Removing Blinter installation directory...
    echo.
    REM LINT:IGNORE SEC003
    rmdir /S /Q "%BLINTER_DIR%" >nul 2>&1
    if !errorlevel! equ 0 (
        echo Installation directory removed: !BLINTER_DIR!
        echo.
    ) else (
        echo WARNING: Failed to remove installation directory. Error code: !errorlevel!
        echo.
        echo This may be because files are in use or protected.
        echo You can manually delete: !BLINTER_DIR!
        echo.
        set REMOVAL_FAILED=1
    )
)

REM Display final status
if !FILES_FOUND! equ 0 if !PATH_REMOVED! equ 0 if !REMOVAL_FAILED! equ 0 (
    echo Nothing to uninstall.
    echo.
    goto :end
)
echo.
if !REMOVAL_FAILED! equ 1 (
    echo +========================================+
    echo + Uninstallation completed with warnings +
    echo +========================================+
    echo.
    echo Some files or directories could not be removed.
    echo Please review the warnings above and take manual action if needed.
) else (
    echo +============================================+
    echo + SUCCESS: Blinter uninstalled successfully^^! +
    echo +============================================+
)
echo.
echo Note: You may need to restart your terminal or IDE for PATH changes to take effect.
echo.
goto :end

REM Stop only the installed blinter.exe, not another copy earlier on PATH.
:write_stop_blinter_script
(
echo #Requires -Version 5.1
echo $ErrorActionPreference = 'Stop'
echo $target = Join-Path $env:BLINTER_BIN 'blinter.exe'
echo $processes = @(Get-CimInstance -ClassName Win32_Process -Filter "Name = 'blinter.exe'"^)
echo $stopped = $false
echo foreach ($process in $processes^) {
echo     $image = [string]$process.ExecutablePath
echo     if (-not $image^) { continue }
echo     if ($image -ine $target^) { continue }
echo     try {
echo         Stop-Process -Id $process.ProcessId -Force
echo         $stopped = $true
echo         Write-Output $process.ProcessId
echo     } catch {
echo         Write-Error $_
echo         exit 1
echo     }
echo }
echo if (-not $stopped^) { exit 0 }
echo $deadline = (Get-Date^).AddSeconds(5^)
echo do {
echo     try {
echo         $stream = [System.IO.File]::Open($target, 'Open', 'ReadWrite', 'None'^)
echo         $stream.Dispose(^)
echo         exit 0
echo     } catch {
echo         if ((Get-Date^) -ge $deadline^) {
echo             Write-Error 'blinter.exe is still in use.'
echo             exit 1
echo         }
echo         Start-Sleep -Milliseconds 100
echo     }
echo } while ($true^)
) > "!PS_STOP_BLINTER!"
exit /b 0

REM Write PowerShell script to remove Blinter bin directory from user PATH
:write_remove_path_script
(
echo #Requires -Version 5.1
echo function Send-BlinterSettingChange {
echo     if (-not ('Blinter.UserPathNotify' -as [type]^)^) {
echo         $member = @'
echo [System.Runtime.InteropServices.DllImport("user32.dll"^)]
echo public static extern System.IntPtr SendMessageTimeout(
echo  System.IntPtr hWnd, int msg, System.UIntPtr wParam,
echo  string lParam, int flags, int timeout,
echo  out System.UIntPtr result^);
echo '@
echo         Add-Type -Namespace Blinter -Name UserPathNotify -MemberDefinition $member
echo     }
echo     $result = [System.UIntPtr]::Zero
echo     $broadcast = [System.IntPtr]0xffff
echo     [void][Blinter.UserPathNotify]::SendMessageTimeout(
echo         $broadcast, 0x001A, [System.UIntPtr]::Zero,
echo         'Environment', 2, 1000, [ref]$result^)
echo }
echo try {
echo     $binPath = $env:BLINTER_BIN
echo     $kindName = 'String'
echo     $path = ''
echo     $key = $null
echo     if ($env:BLINTER_PATH_TEST_MODE -eq '1'^) {
echo         $path = [Environment]::GetEnvironmentVariable('Path', 'User'^)
echo     } else {
echo         try {
echo             $key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment', $true^)
echo             if ($key^) {
echo                 try {
echo                     $kind = $key.GetValueKind('Path'^)
echo                     $rawOptions = [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames
echo                     $raw = $key.GetValue('Path', '', $rawOptions^)
echo                     if ($null -ne $raw^) { $path = [string]$raw }
echo                     $expandKind = [Microsoft.Win32.RegistryValueKind]::ExpandString
echo                     if ($kind -eq $expandKind^) { $kindName = 'ExpandString' }
echo                 } catch {
echo                     $path = [Environment]::GetEnvironmentVariable('Path', 'User'^)
echo                 }
echo             } else {
echo                 $path = [Environment]::GetEnvironmentVariable('Path', 'User'^)
echo             }
echo         } catch {
echo             $path = [Environment]::GetEnvironmentVariable('Path', 'User'^)
echo         }
echo     }
echo     if (-not $path^) {
echo         if ($key^) { $key.Close(^) }
echo         Write-Host 'User PATH is empty'
echo         exit 0
echo     }
echo     $pathArray = @($path -split ';'^)
echo     if ($pathArray -contains $binPath^) {
echo         $kept = @($pathArray ^| Where-Object { $_ -ne $binPath }^)
echo         $newPath = ($kept -join ';'^)
echo         $emptyLeft = $false
echo         foreach ($segment in $kept^) {
echo             if ($segment -eq ''^) { $emptyLeft = $true }
echo         }
echo         if ($emptyLeft -and [string]::IsNullOrEmpty($newPath^)^) {
echo             if ($env:BLINTER_PATH_TEST_MODE -eq '1'^) {
echo                 $env:BLINTER_TEST_USER_PATH = ''
echo             } elseif ($key^) {
echo                 $valueKind = [Microsoft.Win32.RegistryValueKind]::String
echo                 if ($kindName -eq 'ExpandString'^) {
echo                     $valueKind = [Microsoft.Win32.RegistryValueKind]::ExpandString
echo                 }
echo                 $key.SetValue('Path', '', $valueKind^)
echo                 Send-BlinterSettingChange
echo             } else {
echo                 [Environment]::SetEnvironmentVariable('Path', $newPath, 'User'^)
echo             }
echo         } elseif ($kindName -eq 'ExpandString' -and $key^) {
echo             $key.SetValue('Path', $newPath, [Microsoft.Win32.RegistryValueKind]::ExpandString^)
echo             Send-BlinterSettingChange
echo         } else {
echo             [Environment]::SetEnvironmentVariable('Path', $newPath, 'User'^)
echo         }
echo         Write-Host 'Blinter removed from User PATH'
echo     }
echo     else {
echo         Write-Host 'Blinter not found in User PATH'
echo     }
echo     if ($key^) { $key.Close(^) }
echo     exit 0
echo }
echo catch {
echo     if ($key^) { $key.Close(^) }
echo     Write-Host "ERROR: $_"
echo     exit 1
echo }
) > "!PS_REMOVE_PATH!"
exit /b 0

REM Print failure message and exit with error code
:error_exit
echo.
echo +==========================================================+
echo + Uninstallation failed. Please review the errors above. +
echo +==========================================================+
echo.
timeout /t 5 /nobreak
call :restore_caller_dir
endlocal & exit /b 1

REM Successful completion
:end
call :restore_caller_dir
endlocal & exit /b 0

REM Put the caller back in the directory that started this script.
:restore_caller_dir
if defined BLINTER_CALLER_DIR cd /d "%BLINTER_CALLER_DIR%" >nul 2>&1
exit /b 0

