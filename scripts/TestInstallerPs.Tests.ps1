#Requires -Version 5.1
BeforeAll {
    . (Join-Path $PSScriptRoot 'InstallerPs.Helpers.ps1')
    $script:ScriptsRoot = $PSScriptRoot
    $script:InstallerPsRoot = Join-Path $PSScriptRoot 'installer_ps'
}

Describe 'Installer batch PowerShell parity' {
    It 'matches fixture content for each write_*_script block' {
        $pairs = Get-InstallerPsParityPair -ScriptsRoot $script:ScriptsRoot -InstallerPsRoot $script:InstallerPsRoot
        $pairs.Count | Should -Be 11

        foreach ($pair in $pairs) {
            $normalizedExtracted = ConvertTo-InstallerPsNormalizedText -Content $pair.Extracted
            $normalizedFixture = ConvertTo-InstallerPsNormalizedText -Content $pair.FixtureBody
            $normalizedExtracted | Should -Be $normalizedFixture `
                -Because "parity failed for $($pair.CmdFile):$($pair.Label) -> $($pair.Fixture)"
        }
    }
}

Describe 'Get-LatestBlinterRelease.ps1' {
    BeforeAll {
        $script:SavedBlinterArch = $env:BLINTER_ARCH
    }

    AfterAll {
        if ($null -eq $script:SavedBlinterArch) {
            Remove-Item Env:BLINTER_ARCH -ErrorAction SilentlyContinue
        } else {
            $env:BLINTER_ARCH = $script:SavedBlinterArch
        }
    }

    BeforeEach {
        $env:BLINTER_ARCH = 'x64'
    }

    It 'outputs NOT_FOUND when no release is available' {
        $fixturePath = Join-Path $script:InstallerPsRoot 'Get-LatestBlinterRelease.ps1'
        Mock Invoke-RestMethod { return @() }

        $output = & $fixturePath
        $LASTEXITCODE | Should -Be 0
        $output | Should -Be 'NOT_FOUND'
    }

    It 'retries a failed lookup and then returns the release' {
        $fixturePath = Join-Path $script:InstallerPsRoot 'Get-LatestBlinterRelease.ps1'
        $lookup = @{ Calls = 0 }
        $release = {
            $lookup.Calls++
            if ($lookup.Calls -lt 2) {
                throw 'temporary failure'
            }
            return @(
                [PSCustomObject]@{
                    prerelease = $false
                    draft      = $false
                    tag_name   = 'v1.1.6'
                    assets     = @(
                        [PSCustomObject]@{
                            name                 = 'Blinter-v1.1.6-Windows-x64.zip'
                            browser_download_url = 'https://example.com/Blinter-v1.1.6-Windows-x64.zip'
                            digest               = 'sha256:abc123'
                        }
                    )
                }
            )
        }.GetNewClosure()
        Mock Invoke-RestMethod -MockWith $release

        $output = & $fixturePath
        $LASTEXITCODE | Should -Be 0
        $lookup.Calls | Should -Be 2
        $output | Should -Be 'https://example.com/Blinter-v1.1.6-Windows-x64.zip v1.1.6 sha256:abc123'
    }

    It 'outputs URL tag and digest when a matching asset exists' {
        $fixturePath = Join-Path $script:InstallerPsRoot 'Get-LatestBlinterRelease.ps1'
        Mock Invoke-RestMethod {
            return @(
                [PSCustomObject]@{
                    prerelease = $false
                    draft      = $false
                    tag_name   = 'v1.1.6'
                    assets     = @(
                        [PSCustomObject]@{
                            name                 = 'Blinter-v1.1.6-Windows-x64.zip'
                            browser_download_url = 'https://example.com/Blinter-v1.1.6-Windows-x64.zip'
                            digest               = 'sha256:abc123'
                        }
                    )
                }
            )
        }

        $output = & $fixturePath
        $LASTEXITCODE | Should -Be 0
        $output | Should -Be 'https://example.com/Blinter-v1.1.6-Windows-x64.zip v1.1.6 sha256:abc123'
    }

    It 'outputs MISSING_DIGEST when the asset has no digest' {
        $fixturePath = Join-Path $script:InstallerPsRoot 'Get-LatestBlinterRelease.ps1'
        Mock Invoke-RestMethod {
            return @(
                [PSCustomObject]@{
                    prerelease = $false
                    draft      = $false
                    tag_name   = 'v1.1.6'
                    assets     = @(
                        [PSCustomObject]@{
                            name                 = 'Blinter-v1.1.6-Windows-x64.zip'
                            browser_download_url = 'https://example.com/Blinter-v1.1.6-Windows-x64.zip'
                        }
                    )
                }
            )
        }

        $output = & $fixturePath
        $LASTEXITCODE | Should -Be 0
        $output | Should -Be 'MISSING_DIGEST'
    }

    It 'selects the x64 asset when both architectures are published' {
        $fixturePath = Join-Path $script:InstallerPsRoot 'Get-LatestBlinterRelease.ps1'
        Mock Invoke-RestMethod {
            return @(
                [PSCustomObject]@{
                    prerelease = $false
                    draft      = $false
                    tag_name   = 'v1.1.6'
                    assets     = @(
                        [PSCustomObject]@{
                            name                 = 'Blinter-v1.1.6-Windows-arm64.zip'
                            browser_download_url = 'https://example.com/Blinter-v1.1.6-Windows-arm64.zip'
                            digest               = 'sha256:arm'
                        },
                        [PSCustomObject]@{
                            name                 = 'Blinter-v1.1.6-Windows-x64.zip'
                            browser_download_url = 'https://example.com/Blinter-v1.1.6-Windows-x64.zip'
                            digest               = 'sha256:x64'
                        }
                    )
                }
            )
        }

        $output = & $fixturePath
        $LASTEXITCODE | Should -Be 0
        $output | Should -Be 'https://example.com/Blinter-v1.1.6-Windows-x64.zip v1.1.6 sha256:x64'
    }

    It 'selects the arm64 asset when both architectures are published' {
        $fixturePath = Join-Path $script:InstallerPsRoot 'Get-LatestBlinterRelease.ps1'
        $env:BLINTER_ARCH = 'arm64'
        Mock Invoke-RestMethod {
            return @(
                [PSCustomObject]@{
                    prerelease = $false
                    draft      = $false
                    tag_name   = 'v1.1.6'
                    assets     = @(
                        [PSCustomObject]@{
                            name                 = 'Blinter-v1.1.6-Windows-x64.zip'
                            browser_download_url = 'https://example.com/Blinter-v1.1.6-Windows-x64.zip'
                            digest               = 'sha256:x64'
                        },
                        [PSCustomObject]@{
                            name                 = 'Blinter-v1.1.6-Windows-arm64.zip'
                            browser_download_url = 'https://example.com/Blinter-v1.1.6-Windows-arm64.zip'
                            digest               = 'sha256:arm'
                        }
                    )
                }
            )
        }

        $output = & $fixturePath
        $LASTEXITCODE | Should -Be 0
        $output | Should -Be 'https://example.com/Blinter-v1.1.6-Windows-arm64.zip v1.1.6 sha256:arm'
    }

    It 'outputs NOT_FOUND when the requested architecture was not published' {
        $fixturePath = Join-Path $script:InstallerPsRoot 'Get-LatestBlinterRelease.ps1'
        $env:BLINTER_ARCH = 'arm64'
        Mock Invoke-RestMethod {
            return @(
                [PSCustomObject]@{
                    prerelease = $false
                    draft      = $false
                    tag_name   = 'v1.1.6'
                    assets     = @(
                        [PSCustomObject]@{
                            name                 = 'Blinter-v1.1.6-Windows-x64.zip'
                            browser_download_url = 'https://example.com/Blinter-v1.1.6-Windows-x64.zip'
                            digest               = 'sha256:x64'
                        }
                    )
                }
            )
        }

        $output = & $fixturePath
        $LASTEXITCODE | Should -Be 0
        $output | Should -Be 'NOT_FOUND'
    }

    It 'outputs NOT_FOUND without calling GitHub when the architecture is unset or invalid' {
        $fixturePath = Join-Path $script:InstallerPsRoot 'Get-LatestBlinterRelease.ps1'
        Mock Invoke-RestMethod { throw 'should not be called' }

        Remove-Item Env:BLINTER_ARCH -ErrorAction SilentlyContinue
        $unset = & $fixturePath
        $unset | Should -Be 'NOT_FOUND'

        $env:BLINTER_ARCH = 'sparc'
        $invalid = & $fixturePath
        $invalid | Should -Be 'NOT_FOUND'
        Should -Invoke -CommandName Invoke-RestMethod -Times 0 -Exactly
    }
}

Describe 'Test-BlinterArchiveHash.ps1' {
    It 'exits 0 when the archive hash matches the GitHub digest' {
        $tempFile = Join-Path $TestDrive 'archive.zip'
        Set-Content -LiteralPath $tempFile -Value 'blinter-archive' -NoNewline
        $sha = [System.Security.Cryptography.SHA256]::Create()
        try {
            $stream = [System.IO.File]::OpenRead($tempFile)
            try {
                $hash = [System.BitConverter]::ToString($sha.ComputeHash($stream)).Replace('-', '')
            } finally { $stream.Dispose() }
        } finally { $sha.Dispose() }
        $env:BLINTER_TEMP = ($tempFile -replace '\.zip$', '')
        $env:BLINTER_SHA256 = "sha256:$hash"
        try {
            & (Join-Path $script:InstallerPsRoot 'Test-BlinterArchiveHash.ps1')
            $LASTEXITCODE | Should -Be 0
        } finally {
            Remove-Item Env:BLINTER_TEMP -ErrorAction SilentlyContinue
            Remove-Item Env:BLINTER_SHA256 -ErrorAction SilentlyContinue
        }
    }

    It 'exits 1 when the archive hash does not match' {
        $tempFile = Join-Path $TestDrive 'archive.zip'
        Set-Content -LiteralPath $tempFile -Value 'blinter-archive' -NoNewline
        $env:BLINTER_TEMP = ($tempFile -replace '\.zip$', '')
        $env:BLINTER_SHA256 = 'sha256:deadbeef'
        try {
            & (Join-Path $script:InstallerPsRoot 'Test-BlinterArchiveHash.ps1')
            $LASTEXITCODE | Should -Be 1
        } finally {
            Remove-Item Env:BLINTER_TEMP -ErrorAction SilentlyContinue
            Remove-Item Env:BLINTER_SHA256 -ErrorAction SilentlyContinue
        }
    }
}

Describe 'Installer batch hash helper emission' {
    It 'writes a working verifier and can goto :error_restore (<Name>)' -ForEach @(
        @{ Name = 'CRLF'; Newline = "`r`n" }
        @{ Name = 'LF'; Newline = "`n" }
    ) {
        $tempStem = Join-Path $TestDrive "hash-$Name"
        $zipPath = "$tempStem.zip"
        $payload = [byte[]](1, 2, 3, 4, 5)
        [System.IO.File]::WriteAllBytes($zipPath, $payload)
        $sha = [System.Security.Cryptography.SHA256]::Create()
        try {
            $hash = [System.BitConverter]::ToString($sha.ComputeHash($payload)).Replace('-', '').ToLowerInvariant()
        } finally {
            $sha.Dispose()
        }

        $outFile = Join-Path $TestDrive "hash-verify-$Name.ps1"
        $cmdPath = Join-Path $TestDrive "hash-verify-$Name.cmd"
        Write-InstallerBatchLabelScript `
            -CmdFilePath (Join-Path $script:ScriptsRoot 'install_blinter.cmd') `
            -LabelName 'write_hash_verify_script' `
            -DestinationPath $cmdPath `
            -Newline $Newline `
            -Variables @{
                PS_HASH_VERIFY = $outFile
                BLINTER_TEMP   = $tempStem
                BLINTER_SHA256 = "sha256:$hash"
            } | Out-Null

        $output = & cmd.exe /d /c "call `"$cmdPath`""
        $LASTEXITCODE | Should -Be 0
        $text = @($output) -join "`n"
        $text | Should -Match 'RESTORE_OK'
        $text | Should -Not -Match 'cannot find the batch label'
        $text | Should -Not -Match 'SHA256::Create'

        $fixtureLines = @(Get-Content -LiteralPath (Join-Path $script:InstallerPsRoot 'Test-BlinterArchiveHash.ps1'))
        @(Get-Content -LiteralPath $outFile) | Should -Be $fixtureLines

        $env:BLINTER_TEMP = $tempStem
        $env:BLINTER_SHA256 = "sha256:$hash"
        try {
            $verifyOutput = & $outFile
        } finally {
            Remove-Item Env:BLINTER_TEMP -ErrorAction SilentlyContinue
            Remove-Item Env:BLINTER_SHA256 -ErrorAction SilentlyContinue
        }
        $LASTEXITCODE | Should -Be 0
        $verifyOutput | Should -Be 'OK'
    }
}

Describe 'Update-BlinterUserPath.ps1' {
    AfterEach {
        Remove-Item Env:BLINTER_TEST_USER_PATH -ErrorAction SilentlyContinue
    }

    It 'keeps a trailing empty segment when it appends the bin directory' {
        $result = Invoke-InstallerPsPathFixture `
            -FixturePath (Join-Path $script:InstallerPsRoot 'Update-BlinterUserPath.ps1') `
            -BinPath 'C:\Test\Blinter\bin' `
            -InitialUserPath 'C:\Alpha;' `
            -TempScriptPath (Join-Path $TestDrive 'update-path-trailing-empty.ps1')
        $result.ExitCode | Should -Be 0
        $result.UserPath | Should -Be 'C:\Alpha;;C:\Test\Blinter\bin'
    }

    It 'appends the bin directory when it is missing from User PATH' {
        $result = Invoke-InstallerPsPathFixture `
            -FixturePath (Join-Path $script:InstallerPsRoot 'Update-BlinterUserPath.ps1') `
            -BinPath 'C:\Test\Blinter\bin' `
            -InitialUserPath 'C:\Existing' `
            -TempScriptPath (Join-Path $TestDrive 'update-path.ps1')
        $result.ExitCode | Should -Be 0
        $result.UserPath | Should -Be 'C:\Existing;C:\Test\Blinter\bin'
    }

    It 'leaves User PATH unchanged when the bin directory is already present' {
        $result = Invoke-InstallerPsPathFixture `
            -FixturePath (Join-Path $script:InstallerPsRoot 'Update-BlinterUserPath.ps1') `
            -BinPath 'C:\Test\Blinter\bin' `
            -InitialUserPath 'C:\Test\Blinter\bin;C:\Other' `
            -TempScriptPath (Join-Path $TestDrive 'update-path-present.ps1')
        $result.ExitCode | Should -Be 0
        $result.UserPath | Should -Be 'C:\Test\Blinter\bin;C:\Other'
    }

    It 'appends the bin directory when PATH only contains it as a substring' {
        $result = Invoke-InstallerPsPathFixture `
            -FixturePath (Join-Path $script:InstallerPsRoot 'Update-BlinterUserPath.ps1') `
            -BinPath 'C:\Test\Blinter\bin' `
            -InitialUserPath 'C:\Test\Blinter\bin-extra' `
            -TempScriptPath (Join-Path $TestDrive 'update-path-substring.ps1')
        $result.ExitCode | Should -Be 0
        $result.UserPath | Should -Be 'C:\Test\Blinter\bin-extra;C:\Test\Blinter\bin'
    }

    It 'uses the bin directory as User PATH when the current value is empty' {
        $result = Invoke-InstallerPsPathFixture `
            -FixturePath (Join-Path $script:InstallerPsRoot 'Update-BlinterUserPath.ps1') `
            -BinPath 'C:\Test\Blinter\bin' `
            -InitialUserPath '' `
            -TempScriptPath (Join-Path $TestDrive 'update-path-empty.ps1')
        $result.ExitCode | Should -Be 0
        $result.UserPath | Should -Be 'C:\Test\Blinter\bin'
    }
}

Describe 'Write-BlinterSessionPath.ps1' {
    It 'does not append the install folder when it is already on PATH' {
        $fixture = Join-Path $script:InstallerPsRoot 'Write-BlinterSessionPath.ps1'
        $cmdFile = Join-Path $TestDrive 'session-present.cmd'
        $start = New-Object System.Diagnostics.ProcessStartInfo
        $start.FileName = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
        $start.Arguments = "-NoProfile -ExecutionPolicy Bypass -File `"$fixture`""
        $start.UseShellExecute = $false
        $start.RedirectStandardOutput = $true
        $start.RedirectStandardError = $true
        $start.CreateNoWindow = $true
        $start.EnvironmentVariables['BLINTER_BIN'] = 'C:\Blinter\bin'
        $start.EnvironmentVariables['BLINTER_PATH_CMD'] = $cmdFile
        $start.EnvironmentVariables['BLINTER_WHERE_WARN'] = Join-Path $TestDrive 'present-where.txt'
        $start.EnvironmentVariables['Path'] = 'C:\Tools;C:\Blinter\bin'
        $process = [System.Diagnostics.Process]::Start($start)
        $null = $process.StandardOutput.ReadToEnd()
        $null = $process.StandardError.ReadToEnd()
        $process.WaitForExit()
        $process.ExitCode | Should -Be 0
        $written = @(Get-Content -LiteralPath $cmdFile)
        $written[1] | Should -Be 'set "PATH=C:\Tools;C:\Blinter\bin"'
    }

    It 'writes a SET line that keeps !, percent, ampersand, and a trailing empty segment' {
        $fixture = Join-Path $script:InstallerPsRoot 'Write-BlinterSessionPath.ps1'
        $cmdFile = Join-Path $TestDrive 'session.cmd'
        $warnFile = Join-Path $TestDrive 'where.txt'
        $want = 'C:\Tools!;C:\A & B;C:\100% done;C:\Alpha;;C:\Blinter\bin'
        $start = New-Object System.Diagnostics.ProcessStartInfo
        $start.FileName = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
        $start.Arguments = "-NoProfile -ExecutionPolicy Bypass -File `"$fixture`""
        $start.UseShellExecute = $false
        $start.RedirectStandardOutput = $true
        $start.RedirectStandardError = $true
        $start.CreateNoWindow = $true
        $start.EnvironmentVariables['BLINTER_BIN'] = 'C:\Blinter\bin'
        $start.EnvironmentVariables['BLINTER_PATH_CMD'] = $cmdFile
        $start.EnvironmentVariables['BLINTER_WHERE_WARN'] = $warnFile
        $start.EnvironmentVariables['Path'] = 'C:\Tools!;C:\A & B;C:\100% done;C:\Alpha;'
        $process = [System.Diagnostics.Process]::Start($start)
        $null = $process.StandardOutput.ReadToEnd()
        $null = $process.StandardError.ReadToEnd()
        $process.WaitForExit()
        $process.ExitCode | Should -Be 0

        $written = @(Get-Content -LiteralPath $cmdFile)
        $written[0] | Should -Be '@echo off'
        $written[1] | Should -Be ('set "PATH=' + $want.Replace('%', '%%') + '"')

        $wantFile = Join-Path $TestDrive 'want.txt'
        $check = Join-Path $TestDrive 'check-session.ps1'
        $harness = Join-Path $TestDrive 'harness.cmd'
        [System.IO.File]::WriteAllText($wantFile, $want)
        $checkText = @'
$got = [Environment]::GetEnvironmentVariable('Path', 'Process')
$expected = [System.IO.File]::ReadAllText($env:BLINTER_WANT).Trim()
if ($got -eq $expected) { exit 0 }
Write-Output $got
exit 1
'@
        [System.IO.File]::WriteAllText($check, $checkText)
        $powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
        $harnessText = @(
            '@echo off'
            'setlocal EnableDelayedExpansion'
            'setlocal DisableDelayedExpansion'
            "call `"$cmdFile`""
            'endlocal & endlocal & set "PATH=%PATH%"'
            "set `"BLINTER_WANT=$wantFile`""
            "`"$powershell`" -NoProfile -ExecutionPolicy Bypass -File `"$check`""
            'exit /b %errorlevel%'
        ) -join "`r`n"
        [System.IO.File]::WriteAllText($harness, $harnessText + "`r`n")
        $cmd = New-Object System.Diagnostics.ProcessStartInfo
        $cmd.FileName = Join-Path $env:SystemRoot 'System32\cmd.exe'
        $cmd.Arguments = "/d /c `"$harness`""
        $cmd.UseShellExecute = $false
        $cmd.RedirectStandardOutput = $true
        $cmd.RedirectStandardError = $true
        $cmd.CreateNoWindow = $true
        $roundTrip = [System.Diagnostics.Process]::Start($cmd)
        $roundOutput = $roundTrip.StandardOutput.ReadToEnd()
        $roundError = $roundTrip.StandardError.ReadToEnd()
        $roundTrip.WaitForExit()
        $roundTrip.ExitCode | Should -Be 0 -Because ($roundOutput + $roundError)
    }

    It 'exits 2 when the session PATH contains a quote' {
        $fixture = Join-Path $script:InstallerPsRoot 'Write-BlinterSessionPath.ps1'
        $start = New-Object System.Diagnostics.ProcessStartInfo
        $start.FileName = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
        $start.Arguments = "-NoProfile -ExecutionPolicy Bypass -File `"$fixture`""
        $start.UseShellExecute = $false
        $start.RedirectStandardOutput = $true
        $start.RedirectStandardError = $true
        $start.CreateNoWindow = $true
        $start.EnvironmentVariables['BLINTER_BIN'] = 'C:\Blinter\bin'
        $start.EnvironmentVariables['BLINTER_PATH_CMD'] = Join-Path $TestDrive 'quoted.cmd'
        $start.EnvironmentVariables['BLINTER_WHERE_WARN'] = Join-Path $TestDrive 'quoted-where.txt'
        $start.EnvironmentVariables['Path'] = 'C:\A"B'
        $process = [System.Diagnostics.Process]::Start($start)
        $null = $process.StandardOutput.ReadToEnd()
        $null = $process.StandardError.ReadToEnd()
        $process.WaitForExit()
        $process.ExitCode | Should -Be 2
    }

    It 'round-trips a non-ASCII folder through the console code page' {
        $fixture = Join-Path $script:InstallerPsRoot 'Write-BlinterSessionPath.ps1'
        $accent = [char]0x00E9
        $folder = 'C:\Users\Jos' + $accent
        $cmdFile = Join-Path $TestDrive 'session-accent.cmd'
        $want = $folder + ';C:\Blinter\bin'
        $start = New-Object System.Diagnostics.ProcessStartInfo
        $start.FileName = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
        $start.Arguments = "-NoProfile -ExecutionPolicy Bypass -File `"$fixture`""
        $start.UseShellExecute = $false
        $start.RedirectStandardOutput = $true
        $start.RedirectStandardError = $true
        $start.CreateNoWindow = $true
        $start.EnvironmentVariables['BLINTER_BIN'] = 'C:\Blinter\bin'
        $start.EnvironmentVariables['BLINTER_PATH_CMD'] = $cmdFile
        $start.EnvironmentVariables['BLINTER_WHERE_WARN'] = Join-Path $TestDrive 'accent-where.txt'
        $start.EnvironmentVariables['Path'] = $folder
        $process = [System.Diagnostics.Process]::Start($start)
        $null = $process.StandardOutput.ReadToEnd()
        $null = $process.StandardError.ReadToEnd()
        $process.WaitForExit()
        $process.ExitCode | Should -Be 0

        $wantFile = Join-Path $TestDrive 'want-accent.txt'
        $check = Join-Path $TestDrive 'check-accent.ps1'
        $harness = Join-Path $TestDrive 'harness-accent.cmd'
        $utf8 = New-Object System.Text.UTF8Encoding $false
        [System.IO.File]::WriteAllText($wantFile, $want, $utf8)
        $checkText = @'
$utf8 = New-Object System.Text.UTF8Encoding $false
$got = [Environment]::GetEnvironmentVariable('Path', 'Process')
$expected = [System.IO.File]::ReadAllText($env:BLINTER_WANT, $utf8).Trim()
if ($got -eq $expected) { exit 0 }
[System.IO.File]::WriteAllText($env:BLINTER_GOT, $got, $utf8)
exit 1
'@
        [System.IO.File]::WriteAllText($check, $checkText, $utf8)
        $powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
        $gotFile = Join-Path $TestDrive 'got-accent.txt'
        $harnessText = @(
            '@echo off'
            'setlocal EnableDelayedExpansion'
            'setlocal DisableDelayedExpansion'
            "call `"$cmdFile`""
            'endlocal & endlocal & set "PATH=%PATH%"'
            "set `"BLINTER_WANT=$wantFile`""
            "set `"BLINTER_GOT=$gotFile`""
            "`"$powershell`" -NoProfile -ExecutionPolicy Bypass -File `"$check`""
            'exit /b %errorlevel%'
        ) -join "`r`n"
        $oem = [System.Text.Encoding]::GetEncoding(
            [System.Globalization.CultureInfo]::CurrentCulture.TextInfo.OEMCodePage
        )
        [System.IO.File]::WriteAllBytes($harness, $oem.GetBytes($harnessText + "`r`n"))
        $cmd = New-Object System.Diagnostics.ProcessStartInfo
        $cmd.FileName = Join-Path $env:SystemRoot 'System32\cmd.exe'
        $cmd.Arguments = "/d /c `"$harness`""
        $cmd.UseShellExecute = $false
        $cmd.RedirectStandardOutput = $true
        $cmd.RedirectStandardError = $true
        $cmd.CreateNoWindow = $true
        $roundTrip = [System.Diagnostics.Process]::Start($cmd)
        $roundOutput = $roundTrip.StandardOutput.ReadToEnd()
        $roundError = $roundTrip.StandardError.ReadToEnd()
        $roundTrip.WaitForExit()
        $detail = $roundOutput + $roundError
        if (Test-Path -LiteralPath $gotFile) {
            $detail = $detail + [System.IO.File]::ReadAllText($gotFile, $utf8)
        }
        $roundTrip.ExitCode | Should -Be 0 -Because $detail
    }
}

Describe 'Remove-BlinterUserPath.ps1' {
    AfterEach {
        Remove-Item Env:BLINTER_TEST_USER_PATH -ErrorAction SilentlyContinue
    }

    It 'removes the bin directory from User PATH' {
        $result = Invoke-InstallerPsPathFixture `
            -FixturePath (Join-Path $script:InstallerPsRoot 'Remove-BlinterUserPath.ps1') `
            -BinPath 'C:\Test\Blinter\bin' `
            -InitialUserPath 'C:\Alpha;C:\Test\Blinter\bin;C:\Beta' `
            -TempScriptPath (Join-Path $TestDrive 'remove-path.ps1')
        $result.ExitCode | Should -Be 0
        $result.UserPath | Should -Be 'C:\Alpha;C:\Beta'
    }

    It 'leaves User PATH unchanged when the bin directory is absent' {
        $result = Invoke-InstallerPsPathFixture `
            -FixturePath (Join-Path $script:InstallerPsRoot 'Remove-BlinterUserPath.ps1') `
            -BinPath 'C:\Test\Blinter\bin' `
            -InitialUserPath 'C:\Alpha;C:\Beta' `
            -TempScriptPath (Join-Path $TestDrive 'remove-path-absent.ps1')
        $result.ExitCode | Should -Be 0
        $result.UserPath | Should -Be 'C:\Alpha;C:\Beta'
    }

    It 'removes a bin directory whose path contains wildcard brackets' {
        $result = Invoke-InstallerPsPathFixture `
            -FixturePath (Join-Path $script:InstallerPsRoot 'Remove-BlinterUserPath.ps1') `
            -BinPath 'C:\Users\a[1]\Blinter\bin' `
            -InitialUserPath 'C:\Alpha;C:\Users\a[1]\Blinter\bin;C:\Beta' `
            -TempScriptPath (Join-Path $TestDrive 'remove-path-brackets.ps1')
        $result.ExitCode | Should -Be 0
        $result.UserPath | Should -Be 'C:\Alpha;C:\Beta'
    }

    It 'does not touch a different directory that merely contains the bin path' {
        $result = Invoke-InstallerPsPathFixture `
            -FixturePath (Join-Path $script:InstallerPsRoot 'Remove-BlinterUserPath.ps1') `
            -BinPath 'C:\Test\Blinter\bin' `
            -InitialUserPath 'C:\Alpha;C:\Test\Blinter\bin2;C:\Beta' `
            -TempScriptPath (Join-Path $TestDrive 'remove-path-superstring.ps1')
        $result.ExitCode | Should -Be 0
        $result.UserPath | Should -Be 'C:\Alpha;C:\Test\Blinter\bin2;C:\Beta'
    }

    It 'keeps empty User PATH segments when it removes the bin directory' {
        $result = Invoke-InstallerPsPathFixture `
            -FixturePath (Join-Path $script:InstallerPsRoot 'Remove-BlinterUserPath.ps1') `
            -BinPath 'C:\Test\Blinter\bin' `
            -InitialUserPath ';C:\Alpha;C:\Test\Blinter\bin;C:\Beta;' `
            -TempScriptPath (Join-Path $TestDrive 'remove-path-empty-segments.ps1')
        $result.ExitCode | Should -Be 0
        $result.UserPath | Should -Be ';C:\Alpha;C:\Beta;'
    }

    It 'keeps a lone empty segment after the bin directory is removed' {
        $result = Invoke-InstallerPsPathFixture `
            -FixturePath (Join-Path $script:InstallerPsRoot 'Remove-BlinterUserPath.ps1') `
            -BinPath 'C:\Test\Blinter\bin' `
            -InitialUserPath 'C:\Test\Blinter\bin;' `
            -TempScriptPath (Join-Path $TestDrive 'remove-path-lone-empty.ps1')
        $result.ExitCode | Should -Be 0
        $result.UserPath | Should -Be ''
    }

    It 'keeps a lone leading empty segment after the bin directory is removed' {
        $result = Invoke-InstallerPsPathFixture `
            -FixturePath (Join-Path $script:InstallerPsRoot 'Remove-BlinterUserPath.ps1') `
            -BinPath 'C:\Test\Blinter\bin' `
            -InitialUserPath ';C:\Test\Blinter\bin' `
            -TempScriptPath (Join-Path $TestDrive 'remove-path-lone-leading.ps1')
        $result.ExitCode | Should -Be 0
        $result.UserPath | Should -Be ''
    }

    It 'exits 0 when User PATH is empty' {
        $result = Invoke-InstallerPsPathFixture `
            -FixturePath (Join-Path $script:InstallerPsRoot 'Remove-BlinterUserPath.ps1') `
            -BinPath 'C:\Test\Blinter\bin' `
            -InitialUserPath '' `
            -TempScriptPath (Join-Path $TestDrive 'remove-path-empty.ps1')
        $result.ExitCode | Should -Be 0
        $result.UserPath | Should -Be ''
    }
}

Describe 'Expand-BlinterArchive.ps1' {
    It 'extracts the zip to the destination directory' {
        $payloadDir = Join-Path $TestDrive 'payload-src'
        New-Item -ItemType Directory -Path $payloadDir | Out-Null
        $payloadFile = Join-Path $payloadDir 'readme.txt'
        Set-Content -LiteralPath $payloadFile -Value 'blinter-payload' -NoNewline

        $tempStem = Join-Path $TestDrive 'blinter-temp'
        Compress-Archive -LiteralPath $payloadFile -DestinationPath "$tempStem.zip" -Force

        $env:BLINTER_TEMP = $tempStem
        try {
            & (Join-Path $script:InstallerPsRoot 'Expand-BlinterArchive.ps1')
        } finally {
            Remove-Item Env:BLINTER_TEMP -ErrorAction SilentlyContinue
        }
        $LASTEXITCODE | Should -Be 0
        $extracted = Join-Path $tempStem 'readme.txt'
        Test-Path -LiteralPath $extracted | Should -BeTrue
        (Get-Content -LiteralPath $extracted -Raw) | Should -Be 'blinter-payload'
    }

    It 'replaces an existing destination directory' {
        $payloadFile = Join-Path $TestDrive 'payload.txt'
        Set-Content -LiteralPath $payloadFile -Value 'fresh-payload' -NoNewline
        $tempStem = Join-Path $TestDrive 'blinter-replace'
        Compress-Archive -LiteralPath $payloadFile -DestinationPath "$tempStem.zip" -Force

        $staleFile = Join-Path $tempStem 'stale.txt'
        New-Item -ItemType Directory -Path $tempStem | Out-Null
        Set-Content -LiteralPath $staleFile -Value 'stale' -NoNewline

        $env:BLINTER_TEMP = $tempStem
        try {
            & (Join-Path $script:InstallerPsRoot 'Expand-BlinterArchive.ps1')
        } finally {
            Remove-Item Env:BLINTER_TEMP -ErrorAction SilentlyContinue
        }
        $LASTEXITCODE | Should -Be 0
        Test-Path -LiteralPath $staleFile | Should -BeFalse
        $extracted = Join-Path $tempStem 'payload.txt'
        Test-Path -LiteralPath $extracted | Should -BeTrue
        (Get-Content -LiteralPath $extracted -Raw) | Should -Be 'fresh-payload'
    }

    It 'exits 1 when the archive is missing' {
        $env:BLINTER_TEMP = Join-Path $TestDrive 'missing-archive'
        try {
            & (Join-Path $script:InstallerPsRoot 'Expand-BlinterArchive.ps1')
        } finally {
            Remove-Item Env:BLINTER_TEMP -ErrorAction SilentlyContinue
        }
        $LASTEXITCODE | Should -Be 1
    }
}

Describe 'Get-DownloadedFileSize.ps1' {
    It 'writes the zip file length' {
        $tempStem = Join-Path $TestDrive 'size-archive'
        [System.IO.File]::WriteAllBytes("$tempStem.zip", [byte[]](1..20))

        $env:BLINTER_TEMP = $tempStem
        try {
            $output = & (Join-Path $script:InstallerPsRoot 'Get-DownloadedFileSize.ps1')
        } finally {
            Remove-Item Env:BLINTER_TEMP -ErrorAction SilentlyContinue
        }
        $output | Should -Be 20
    }

    It 'throws when the zip is missing' {
        $env:BLINTER_TEMP = Join-Path $TestDrive 'missing-size'
        try {
            { & (Join-Path $script:InstallerPsRoot 'Get-DownloadedFileSize.ps1') } | Should -Throw
        } finally {
            Remove-Item Env:BLINTER_TEMP -ErrorAction SilentlyContinue
        }
    }
}

Describe 'Stop-InstalledBlinter.ps1' {
    It 'waits until the stopped blinter.exe can be replaced' {
        $bin = Join-Path $TestDrive 'stop-bin'
        New-Item -ItemType Directory -Path $bin | Out-Null
        $target = Join-Path $bin 'blinter.exe'
        Copy-Item -LiteralPath (Join-Path $env:SystemRoot 'System32\cmd.exe') -Destination $target
        $proc = Start-Process -FilePath $target -ArgumentList '/d','/c','ping -n 30 127.0.0.1 >nul' -PassThru -WindowStyle Hidden
        Start-Sleep -Milliseconds 200
        $env:BLINTER_BIN = $bin
        try {
            & (Join-Path $script:InstallerPsRoot 'Stop-InstalledBlinter.ps1')
            $LASTEXITCODE | Should -Be 0
            $stream = [System.IO.File]::Open($target, 'Open', 'ReadWrite', 'None')
            $stream.Dispose()
        } finally {
            Remove-Item Env:BLINTER_BIN -ErrorAction SilentlyContinue
            if (-not $proc.HasExited) { Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue }
        }
    }
}

Describe 'Write-BlinterSessionPath.ps1 shadow warning' {
    It 'keeps the session PATH file when another blinter is earlier' {
        $root = Join-Path $TestDrive 'shadow'
        $earlier = Join-Path $root 'earlier'
        $bin = Join-Path $root 'bin'
        New-Item -ItemType Directory -Path $earlier, $bin | Out-Null
        Set-Content -LiteralPath (Join-Path $earlier 'blinter.cmd') -Value "@echo off`r`n" -Encoding ASCII
        $cmdFile = Join-Path $root 'session.cmd'
        $warnFile = Join-Path $root 'where.txt'
        $start = New-Object System.Diagnostics.ProcessStartInfo
        $start.FileName = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
        $fixture = Join-Path $script:InstallerPsRoot 'Write-BlinterSessionPath.ps1'
        $start.Arguments = "-NoProfile -ExecutionPolicy Bypass -File `"$fixture`""
        $start.UseShellExecute = $false
        $start.RedirectStandardOutput = $true
        $start.RedirectStandardError = $true
        $start.CreateNoWindow = $true
        $start.EnvironmentVariables['Path'] = $earlier
        $start.EnvironmentVariables['BLINTER_BIN'] = $bin
        $start.EnvironmentVariables['BLINTER_PATH_CMD'] = $cmdFile
        $start.EnvironmentVariables['BLINTER_WHERE_WARN'] = $warnFile
        $proc = [System.Diagnostics.Process]::Start($start)
        $null = $proc.StandardOutput.ReadToEnd()
        $err = $proc.StandardError.ReadToEnd()
        $proc.WaitForExit()
        $proc.ExitCode | Should -Be 0 -Because $err
        Test-Path -LiteralPath $cmdFile | Should -BeTrue
        $warning = Get-Content -LiteralPath $warnFile -Raw
        $warning | Should -Match 'earlier on PATH'
    }
}
