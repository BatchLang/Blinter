#Requires -Version 5.1
function Send-BlinterSettingChange {
    if (-not ('Blinter.UserPathNotify' -as [type])) {
        $member = @'
[System.Runtime.InteropServices.DllImport("user32.dll")]
public static extern System.IntPtr SendMessageTimeout(
 System.IntPtr hWnd, int msg, System.UIntPtr wParam,
 string lParam, int flags, int timeout,
 out System.UIntPtr result);
'@
        Add-Type -Namespace Blinter -Name UserPathNotify -MemberDefinition $member
    }
    $result = [System.UIntPtr]::Zero
    $broadcast = [System.IntPtr]0xffff
    [void][Blinter.UserPathNotify]::SendMessageTimeout(
        $broadcast, 0x001A, [System.UIntPtr]::Zero,
        'Environment', 2, 1000, [ref]$result)
}
try {
    $binPath = $env:BLINTER_BIN
    $kindName = 'String'
    $path = ''
    $key = $null
    if ($env:BLINTER_PATH_TEST_MODE -eq '1') {
        $path = [Environment]::GetEnvironmentVariable('Path', 'User')
    } else {
        try {
            $key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment', $true)
            if ($key) {
                try {
                    $kind = $key.GetValueKind('Path')
                    $rawOptions = [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames
                    $raw = $key.GetValue('Path', '', $rawOptions)
                    if ($null -ne $raw) { $path = [string]$raw }
                    $expandKind = [Microsoft.Win32.RegistryValueKind]::ExpandString
                    if ($kind -eq $expandKind) { $kindName = 'ExpandString' }
                } catch {
                    $path = [Environment]::GetEnvironmentVariable('Path', 'User')
                }
            } else {
                $path = [Environment]::GetEnvironmentVariable('Path', 'User')
            }
        } catch {
            $path = [Environment]::GetEnvironmentVariable('Path', 'User')
        }
    }
    if (-not $path) {
        if ($key) { $key.Close() }
        Write-Host 'User PATH is empty'
        exit 0
    }
    $pathArray = @($path -split ';')
    if ($pathArray -contains $binPath) {
        $kept = @($pathArray | Where-Object { $_ -ne $binPath })
        $newPath = ($kept -join ';')
        $emptyLeft = $false
        foreach ($segment in $kept) {
            if ($segment -eq '') { $emptyLeft = $true }
        }
        if ($emptyLeft -and [string]::IsNullOrEmpty($newPath)) {
            if ($env:BLINTER_PATH_TEST_MODE -eq '1') {
                $env:BLINTER_TEST_USER_PATH = ''
            } elseif ($key) {
                $valueKind = [Microsoft.Win32.RegistryValueKind]::String
                if ($kindName -eq 'ExpandString') {
                    $valueKind = [Microsoft.Win32.RegistryValueKind]::ExpandString
                }
                $key.SetValue('Path', '', $valueKind)
                Send-BlinterSettingChange
            } else {
                [Environment]::SetEnvironmentVariable('Path', $newPath, 'User')
            }
        } elseif ($kindName -eq 'ExpandString' -and $key) {
            $key.SetValue('Path', $newPath, [Microsoft.Win32.RegistryValueKind]::ExpandString)
            Send-BlinterSettingChange
        } else {
            [Environment]::SetEnvironmentVariable('Path', $newPath, 'User')
        }
        Write-Host 'Blinter removed from User PATH'
    }
    else {
        Write-Host 'Blinter not found in User PATH'
    }
    if ($key) { $key.Close() }
    exit 0
}
catch {
    if ($key) { $key.Close() }
    Write-Host "ERROR: $_"
    exit 1
}
