#Requires -Version 5.1
$ErrorActionPreference = 'Stop'
$root = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..'))
Import-Module (Join-Path $root 'AudioToggle.Core.psm1') -Force
Import-Module (Join-Path $root 'AudioToggle.Apps.psm1') -Force
$script:failures = @()
$script:passed = 0

function Assert-Equal($Actual, $Expected) {
    if ($Actual -cne $Expected) { throw "Expected '$Expected', got '$Actual'." }
}
function Assert-Throws([scriptblock]$Action, [string]$Pattern) {
    $message = $null
    try { & $Action | Out-Null } catch { $message = $_.Exception.Message }
    if (-not $message -or $message -notmatch $Pattern) { throw "Expected error matching '$Pattern'; got '$message'." }
}
function Test-Case([string]$Name, [scriptblock]$Action) {
    try { & $Action; $script:passed++; Write-Host "PASS $Name" }
    catch { $script:failures += "$Name`: $($_.Exception.Message)"; Write-Host "FAIL $($script:failures[-1])" }
}
function New-TestConfig([switch]$NoInput) {
    return @{
        profile1 = @{ output = @{ id = 'a'; name = 'Speakers' }; input = $null }
        profile2 = @{ output = @{ id = 'b'; name = 'Headphones' }; input = $null }
    } | ForEach-Object {
        if (-not $NoInput) {
            $_.profile1.input = @{ id = 'm1'; name = 'Desk mic' }
            $_.profile2.input = @{ id = 'm2'; name = 'Headset mic' }
        }
        $_
    }
}
function New-TestBackend {
    $state = @{
        Devices = @{
            Render = @(@{ Id = 'a'; Name = 'Speakers' }, @{ Id = 'b'; Name = 'Headphones' })
            Capture = @(@{ Id = 'm1'; Name = 'Desk mic' }, @{ Id = 'm2'; Name = 'Headset mic' })
        }
        Routes = @{}; Sets = (New-Object 'Collections.Generic.List[string]')
        Queries = (New-Object 'Collections.Generic.List[string]')
        FailId = ''; IgnoreId = ''; RollbackFail = ''; AppResult = $null; Syncs = 0
    }
    foreach ($role in @('Console', 'Multimedia', 'Communications')) {
        $state.Routes["Render/$role"] = 'a'
        $state.Routes["Capture/$role"] = 'm1'
    }
    return @{
        State = $state
        Devices = { param($flow) $state.Queries.Add($flow); return $state.Devices[$flow] }.GetNewClosure()
        Current = {
            param($flow, $role)
            $state.Queries.Add("$flow/$role")
            return @{ Id = $state.Routes["$flow/$role"]; Name = $state.Routes["$flow/$role"] }
        }.GetNewClosure()
        Set = {
            param($id, $flow, $role)
            $state.Sets.Add("$flow/$role=$id")
            if ($id -ne $state.IgnoreId) { $state.Routes["$flow/$role"] = $id }
            if ($id -eq $state.FailId -or $id -eq $state.RollbackFail) { throw "Failed setting $id" }
        }.GetNewClosure()
        Sync = { param($profile, $config) $state.Syncs++; return $state.AppResult }.GetNewClosure()
    }
}

Test-Case 'PowerShell parsing and native interop compile without touching audio hardware' {
    foreach ($file in @('toggleAudio.ps1', 'install.ps1', 'uninstall.ps1', 'AudioToggle.Core.psm1', 'AudioToggle.Apps.psm1')) {
        $tokens = $null; $errors = $null
        [Management.Automation.Language.Parser]::ParseFile((Join-Path $root $file), [ref]$tokens, [ref]$errors) | Out-Null
        Assert-Equal $errors.Count 0
    }
    Initialize-AudioToggleNative
}
Test-Case 'Stable endpoint IDs survive renames and do not fall back to another device' {
    $device = Resolve-AudioDevice @{ id = 'b'; name = 'Old name' } @(@{ Id = 'b'; Name = 'Renamed' })
    Assert-Equal $device.Name 'Renamed'
    Assert-Throws { Resolve-AudioDevice @{ id = 'missing'; name = 'Renamed' } @($device) } 'unavailable'
    Assert-Throws { Resolve-AudioDevice 'Same' @(@{ Id = 'a'; Name = 'Same' }, @{ Id = 'b'; Name = 'Same' }) } 'Ambiguous'
}
Test-Case 'Legacy parenthesized numeric prefixes are normalized without hiding ambiguity' {
    $device = @{ Id = 'mic'; Name = 'Microphone (4- USB Audio Device)' }
    Assert-Equal (Resolve-AudioDevice 'Microphone (USB Audio Device)' @($device)).Id 'mic'
    Assert-Equal (Resolve-AudioDevice 'A - Microphone (9- USB Audio Device)' @($device)).Id 'mic'
    $duplicate = @{ Id = 'other'; Name = 'Microphone (USB Audio Device)' }
    Assert-Throws { Resolve-AudioDevice $duplicate.Name @($device, $duplicate) } 'Ambiguous'
    Assert-Throws { Resolve-AudioDevice 'Microphone (Media)' @(@{ Id = 'c'; Name = 'Microphone (C-Media)' }) } 'unavailable'
}
Test-Case 'Output-only profiles never inspect or switch microphones' {
    $backend = New-TestBackend
    $result = Invoke-AudioProfileToggle (New-TestConfig -NoInput) $backend
    Assert-Equal $result.ProfileIndex 1
    Assert-Equal $backend.State.Sets.Count 3
    Assert-Equal @($backend.State.Queries | Where-Object { $_ -like 'Capture*' }).Count 0
}
Test-Case 'Microphones beyond letter labels remain selectable and empty input leaves them unchanged' {
    $devices = @(0..29 | ForEach-Object { @{ Id = "mic-$_"; Name = "Mic $_" } })
    $device = Read-AudioChoice $devices 'Input' -Optional -Read { return '29' }
    Assert-Equal $device.Id 'mic-29'
    $device = Read-AudioChoice @() 'Input' -Optional -Read { return '' }
    Assert-Equal $device $null
    Assert-Throws { Read-AudioChoice $devices 'Input' -Optional -Read { return $null } } 'cancelled'
}
Test-Case 'Shared outputs toggle using microphones and last successful profile' {
    $config = New-TestConfig
    $config.profile2.output = $config.profile1.output
    $backend = New-TestBackend
    $result = Invoke-AudioProfileToggle $config $backend
    Assert-Equal $result.ProfileIndex 1
    $result = Invoke-AudioProfileToggle $config $backend -LastProfile 1
    Assert-Equal $result.ProfileIndex 0
    $config.profile1.input = $null
    $backend.State.Routes['Capture/Communications'] = 'm2'
    $result = Invoke-AudioProfileToggle $config $backend -LastProfile 0
    Assert-Equal $result.ProfileIndex 1
}
Test-Case 'Identical profiles are rejected before making changes' {
    $config = New-TestConfig -NoInput
    $config.profile2.output = $config.profile1.output
    $backend = New-TestBackend
    Assert-Throws { Invoke-AudioProfileToggle $config $backend } 'identical'
    Assert-Equal $backend.State.Sets.Count 0
}
Test-Case 'Disconnected microphones fail before changing any route' {
    $backend = New-TestBackend
    $backend.State.Devices.Capture = @($backend.State.Devices.Capture[0])
    Assert-Throws { Invoke-AudioProfileToggle (New-TestConfig) $backend } 'unavailable'
    Assert-Equal $backend.State.Sets.Count 0
}
Test-Case 'A partial switch restores every attempted role and never syncs apps' {
    $backend = New-TestBackend
    $backend.State.FailId = 'm2'
    Assert-Throws { Invoke-AudioProfileToggle (New-TestConfig) $backend } 'Previous routing restored'
    foreach ($role in @('Console', 'Multimedia', 'Communications')) {
        Assert-Equal $backend.State.Routes["Render/$role"] 'a'
        Assert-Equal $backend.State.Routes["Capture/$role"] 'm1'
    }
    Assert-Equal $backend.State.Syncs 0
}
Test-Case 'Ignored native changes and rollback failures are not reported as success' {
    $backend = New-TestBackend
    $backend.State.IgnoreId = 'b'
    Assert-Throws { Invoke-AudioProfileToggle (New-TestConfig) $backend } 'Readback.*Previous routing restored'
    $backend = New-TestBackend
    $backend.State.FailId = 'm2'
    $backend.State.RollbackFail = 'a'
    Assert-Throws { Invoke-AudioProfileToggle (New-TestConfig) $backend } 'Rollback needs attention'
}
Test-Case 'Invalid app opt-in settings are rejected before system changes' {
    $config = New-TestConfig
    $config.managed_apps = @{ teams = @{ enabled = 'false' } }
    $backend = New-TestBackend
    Assert-Throws { Invoke-AudioProfileToggle $config $backend } 'Invalid managed-app'
    Assert-Equal $backend.State.Queries.Count 0
}
Test-Case 'App failures keep the verified system profile and report partial success' {
    $backend = New-TestBackend
    $backend.State.AppResult = @{ Status = 'failed'; Detail = 'Unsupported Teams layout' }
    $result = Invoke-AudioProfileToggle (New-TestConfig) $backend
    Assert-Equal $result.Success $true
    Assert-Equal $backend.State.Routes['Render/Console'] 'b'
    Assert-Equal ($result.Message -match 'Teams needs attention') $true
}
Test-Case 'Fresh atomic configuration merges preserve app aliases and device profiles' {
    $directory = Join-Path ([IO.Path]::GetTempPath()) ([Guid]::NewGuid().ToString('N'))
    $path = Join-Path $directory 'config.json'
    try {
        Update-AudioToggleConfig $path @{ managed_apps = @{ teams = @{ enabled = $true; device_names = @{ b = 'USB' } } } }
        Update-AudioToggleConfig $path (New-TestConfig -NoInput)
        Update-AudioToggleConfig $path @{ managed_apps = @{ teams = @{ enabled = $false } } }
        $saved = Read-AudioToggleConfig $path
        Assert-Equal $saved.profile2.output.id 'b'
        Assert-Equal $saved.managed_apps.teams.enabled $false
        Assert-Equal $saved.managed_apps.teams.device_names.b 'USB'
        [IO.File]::WriteAllText($path, '{"broken"')
        Assert-Throws { Update-AudioToggleConfig $path @{ replacement = $true } } '.'
        Assert-Equal ([IO.File]::ReadAllText($path)) '{"broken"'
    } finally { if ([IO.Directory]::Exists($directory)) { [IO.Directory]::Delete($directory, $true) } }
}
Test-Case 'Teams aliases, optional microphone, and app rollback are verified without a live app' {
    $state = @{ Speaker = 'Old speaker'; Microphone = 'Old mic'; Fail = $false; MicReads = 0 }
    $adapter = @{
        Open = { param($labels) return 'settings-root' }
        Current = {
            param($window, $label)
            if ($label -eq 'Microphone') { $state.MicReads++ }
            return $state[$label]
        }.GetNewClosure()
        Select = {
            param($window, $label, $target)
            $state[$label] = $target
            if ($state.Fail -and $label -eq 'Microphone' -and $target -eq 'New mic') { throw 'Selection failed' }
        }.GetNewClosure()
    }
    $options = @{ labels = @{ speaker = 'Speaker'; microphone = 'Microphone' }; device_names = @{ b = 'Teams USB' } }
    $profile = @{ Output = @{ Id = 'b'; Name = 'New speaker' }; Input = $null }
    $result = Invoke-TeamsDeviceSelection $profile $options $adapter
    Assert-Equal $result.Status 'synced'
    Assert-Equal $state.Speaker 'Teams USB'
    Assert-Equal $state.MicReads 0
    $state.Speaker = 'Another old speaker'
    $state.Fail = $true
    $profile.Input = @{ Id = 'm2'; Name = 'New mic' }
    Assert-Throws { Invoke-TeamsDeviceSelection $profile $options $adapter } 'Previous Teams selections restored'
    Assert-Equal $state.Speaker 'Another old speaker'
    Assert-Equal $state.Microphone 'Old mic'
}
Test-Case 'The actual Teams helper refuses disabled automation without opening any app' {
    $directory = Join-Path ([IO.Path]::GetTempPath()) ([Guid]::NewGuid().ToString('N'))
    [IO.Directory]::CreateDirectory($directory) | Out-Null
    $request = Join-Path $directory 'request.json'
    $result = Join-Path $directory 'result.json'
    $process = $null
    try {
        @{ Profile = @{}; Config = @{ managed_apps = @{ teams = @{ enabled = $false } } } } |
            ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $request -Encoding UTF8
        $start = New-Object Diagnostics.ProcessStartInfo
        $start.FileName = Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'
        $entry = Join-Path $root 'toggleAudio.ps1'
        $start.Arguments = "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$entry`" -TeamsWorker -RequestPath `"$request`" -ResultPath `"$result`""
        $start.UseShellExecute = $false
        $start.CreateNoWindow = $true
        $process = [Diagnostics.Process]::Start($start)
        if (-not $process.WaitForExit(15000)) { $process.Kill(); throw 'Disabled helper timed out.' }
        Assert-Equal $process.ExitCode 1
        $saved = [IO.File]::ReadAllText($result) | ConvertFrom-Json
        Assert-Equal $saved.Status 'failed'
        Assert-Equal ($saved.Detail -match 'not enabled') $true
    } finally {
        if ($process) { $process.Dispose() }
        [IO.Directory]::Delete($directory, $true)
    }
}
Test-Case 'Shutdown targets only verified script invocations and rechecks PID identity' {
    $path = Join-Path $root 'toggleAudio.ps1'
    $state = @{ Processes = @{}; Stopped = @() }
    $candidate = @{ ProcessId = 987654; CommandLine = "`"C:\Program Files\PowerShell\7\pwsh.exe`" -NoProfile -ExecutionPolicy Bypass -File `"$path`" -ToggleOnce"; CreationDate = 'original' }
    $decoys = @(
        'powershell.exe -Command unrelated',
        "powershell.exe -File C:\Tools\backup.ps1 -File `"$path`"",
        "powershell.exe -Command `"Write-Output -File '$path'`"",
        "pwsh.exe -NoProfile C:\Tools\backup.ps1 -File `"$path`"",
        "powershell.exe -WindowStyle `"-File $path`" -File C:\Tools\backup.ps1",
        "powershell.exe -EncodedCommand ignored -File `"$path`""
    )
    $candidates = @($candidate)
    foreach ($command in $decoys) {
        $candidates += @{ ProcessId = 987654 + $candidates.Count; CommandLine = $command; CreationDate = 'other' }
    }
    foreach ($process in $candidates) { $state.Processes[$process.ProcessId] = $process }
    $list = { return $candidates }.GetNewClosure()
    $read = { param($id) return $state.Processes[$id] }.GetNewClosure()
    $stop = { param($id) $state.Stopped += $id; $state.Processes.Remove($id) }.GetNewClosure()
    Stop-AudioToggleProcesses $path -List $list -Read $read -Stop $stop
    Assert-Equal ($state.Stopped -join ',') '987654'
    $state.Stopped = @()
    $read = { param($id) return @{ CommandLine = $candidate.CommandLine; CreationDate = 'reused' } }.GetNewClosure()
    Stop-AudioToggleProcesses $path -List $list -Read $read -Stop $stop
    Assert-Equal $state.Stopped.Count 0
}
Test-Case 'CLI toggles and app synchronization share one per-user operation lock across configurations' {
    $directory = Join-Path ([IO.Path]::GetTempPath()) ([Guid]::NewGuid().ToString('N'))
    [IO.Directory]::CreateDirectory($directory) | Out-Null
    try {
        Invoke-AudioOperation {
            foreach ($mode in @('ToggleOnce', 'SyncApps')) {
                $config = Join-Path $directory "$mode.json"
                $result = Join-Path $directory "$mode-result.json"
                [IO.File]::WriteAllText($config, '{"broken"')
                $start = New-Object Diagnostics.ProcessStartInfo
                $start.FileName = Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'
                $entry = Join-Path $root 'toggleAudio.ps1'
                $start.Arguments = "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$entry`" -$mode -ConfigPath `"$config`" -ResultPath `"$result`""
                $start.UseShellExecute = $false
                $start.CreateNoWindow = $true
                $process = [Diagnostics.Process]::Start($start)
                try {
                    if (-not $process.WaitForExit(15000)) { $process.Kill(); throw 'Contending worker timed out.' }
                    Assert-Equal $process.ExitCode 1
                    $saved = [IO.File]::ReadAllText($result) | ConvertFrom-Json
                    Assert-Equal ($saved.Message -match 'Another audio operation') $true
                } finally { $process.Dispose() }
            }
        }
        Assert-Throws { Invoke-AudioOperation { throw 'Simulated operation failure' } } 'Simulated operation failure'
        Assert-Equal (Invoke-AudioOperation { 'lock released' }) 'lock released'
    } finally { [IO.Directory]::Delete($directory, $true) }
}
Test-Case 'An installed installer downloads upgrades while a separate checkout remains a local source' {
    $tokens = $null; $errors = $null
    $ast = [Management.Automation.Language.Parser]::ParseFile((Join-Path $root 'install.ps1'), [ref]$tokens, [ref]$errors)
    $function = $ast.Find({ param($node) $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Test-AudioLocalSource' }, $true)
    . ([scriptblock]::Create($function.Extent.Text))
    $directory = Join-Path ([IO.Path]::GetTempPath()) ([Guid]::NewGuid().ToString('N'))
    $installed = Join-Path $directory 'installed'
    $checkout = Join-Path $directory 'checkout'
    try {
        foreach ($path in @($installed, $checkout)) {
            [IO.Directory]::CreateDirectory($path) | Out-Null
            [IO.File]::WriteAllText((Join-Path $path 'AudioToggle.CoreAudio.cs'), 'source')
        }
        Assert-Equal (Test-AudioLocalSource $installed $installed) $false
        Assert-Equal (Test-AudioLocalSource ($installed.ToUpperInvariant() + '\') $installed) $false
        Assert-Equal (Test-AudioLocalSource $checkout $installed) $true
        Assert-Equal (Test-AudioLocalSource '' $installed) $false
    } finally { [IO.Directory]::Delete($directory, $true) }
}
Test-Case 'Deferred exit logs errors even when notifications are suppressed' {
    $tokens = $null; $errors = $null
    $ast = [Management.Automation.Language.Parser]::ParseFile((Join-Path $root 'toggleAudio.ps1'), [ref]$tokens, [ref]$errors)
    $function = $ast.Find({ param($node) $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Show-AudioResult' }, $true)
    . ([scriptblock]::Create($function.Extent.Text))
    $script:quitRequested = $true
    $script:logPath = Join-Path ([IO.Path]::GetTempPath()) ([Guid]::NewGuid().ToString('N') + '.log')
    try {
        Show-AudioResult 'Rollback needs attention' | Out-Null
        Assert-Equal ([IO.File]::ReadAllText($script:logPath) -match 'Rollback needs attention') $true
    } finally { [IO.File]::Delete($script:logPath) }
}

Write-Host "$script:passed Windows regression cases passed; $($script:failures.Count) failed."
if ($script:failures.Count) { throw ($script:failures -join "`n") }
