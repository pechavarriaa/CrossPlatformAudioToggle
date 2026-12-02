#Requires -Version 5.1
Import-Module (Join-Path $PSScriptRoot 'AudioToggle.Apps.psm1') -Force

function Initialize-AudioToggleNative {
    if (-not ('AudioToggle.Native.Audio' -as [type])) {
        Add-Type -Path (Join-Path $PSScriptRoot 'AudioToggle.CoreAudio.cs') -ErrorAction Stop
    }
}

function New-AudioBackend {
    Initialize-AudioToggleNative
    return @{
        Devices = { param($flow) [AudioToggle.Native.Audio]::GetDevices($flow) }
        Current = { param($flow, $role) [AudioToggle.Native.Audio]::GetDefault($flow, $role) }
        Set = { param($id, $flow, $role) [AudioToggle.Native.Audio]::SetDefault($id, $flow, $role) }
        Sync = { param($profile, $config) Invoke-ManagedAppSync $profile $config }
    }
}

function ConvertTo-AudioDictionary {
    param($Value)
    if ($Value -is [System.Collections.IDictionary]) {
        $result = @{}
        foreach ($key in $Value.Keys) { $result[$key] = ConvertTo-AudioDictionary $Value[$key] }
        return $result
    }
    if ($Value -is [pscustomobject]) {
        $result = @{}
        foreach ($property in $Value.PSObject.Properties) {
            $result[$property.Name] = ConvertTo-AudioDictionary $property.Value
        }
        return $result
    }
    if ($Value -is [array]) { return ,@($Value | ForEach-Object { ConvertTo-AudioDictionary $_ }) }
    return $Value
}

function Read-AudioToggleConfig {
    param([string]$Path)
    if (-not [IO.File]::Exists($Path)) { return @{} }
    $value = [IO.File]::ReadAllText($Path, [Text.Encoding]::UTF8) | ConvertFrom-Json -ErrorAction Stop
    if ($value -isnot [pscustomobject]) { throw 'Configuration must be a JSON object.' }
    return ConvertTo-AudioDictionary $value
}

function Update-AudioToggleConfig {
    param([string]$Path, [hashtable]$Changes)
    $Path = [IO.Path]::GetFullPath($Path)
    $directory = [IO.Path]::GetDirectoryName($Path)
    [IO.Directory]::CreateDirectory($directory) | Out-Null
    $hash = [Security.Cryptography.SHA256]::Create()
    try { $key = [BitConverter]::ToString($hash.ComputeHash([Text.Encoding]::UTF8.GetBytes($Path.ToUpperInvariant()))).Replace('-', '') }
    finally { $hash.Dispose() }
    $mutex = New-Object Threading.Mutex($false, "Global\AudioToggleConfig_$key")
    $owned = $false
    $temporary = Join-Path $directory ([Guid]::NewGuid().ToString('N') + '.tmp')
    try {
        try { $owned = $mutex.WaitOne(5000) }
        catch [Threading.AbandonedMutexException] { $owned = $true }
        if (-not $owned) { throw 'Another configuration save is in progress. Please retry.' }
        $config = Read-AudioToggleConfig $Path
        function Merge-Settings($current, $updates) {
            foreach ($name in $updates.Keys) {
                if ($updates[$name] -is [hashtable] -and $current[$name] -is [hashtable]) {
                    Merge-Settings $current[$name] $updates[$name]
                } else { $current[$name] = $updates[$name] }
            }
        }
        Merge-Settings $config $Changes
        Get-ManagedAppSettings $config | Out-Null
        $bytes = (New-Object Text.UTF8Encoding($false)).GetBytes(($config | ConvertTo-Json -Depth 20))
        $stream = [IO.File]::Open($temporary, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
        try { $stream.Write($bytes, 0, $bytes.Length); $stream.Flush($true) }
        finally { $stream.Dispose() }
        if ([IO.File]::Exists($Path)) { [IO.File]::Replace($temporary, $Path, [NullString]::Value) }
        else { [IO.File]::Move($temporary, $Path) }
    } finally {
        if ([IO.File]::Exists($temporary)) { [IO.File]::Delete($temporary) }
        if ($owned) { $mutex.ReleaseMutex() }
        $mutex.Dispose()
    }
}

function Resolve-AudioDevice {
    param($Reference, [array]$Devices, [switch]$AllowUnavailable)
    if ($null -eq $Reference -or $Reference -eq '') { return $null }
    if ($Reference -is [string]) {
        function Get-LegacyAudioName([string]$name) {
            $name = $name -replace '^\s*(?:\d+|[A-Za-z])\s*[-:]\s*', ''
            $name = $name -replace '\(\s*\d+\s*-\s*', '('
            return ($name.Normalize() -replace '[^\p{L}\p{Nd}]', '').ToLowerInvariant()
        }
        $canonical = Get-LegacyAudioName $Reference
        $matches = @($Devices | Where-Object { (Get-LegacyAudioName $_.Name) -eq $canonical })
        if ($matches.Count -gt 1) { throw "Ambiguous device '$Reference'. Reconfigure using endpoint IDs." }
        if ($matches.Count -eq 1) { return $matches[0] }
        if ($AllowUnavailable) { return @{ Id = ''; Name = $Reference } }
    } elseif ($Reference.id -is [string] -and $Reference.id -and $Reference.name -is [string]) {
        $matches = @($Devices | Where-Object { $_.Id -eq $Reference.id })
        if ($matches.Count -eq 1) { return $matches[0] }
        if ($AllowUnavailable) { return @{ Id = $Reference.id; Name = $Reference.name } }
    } else { throw 'Invalid device reference. Please configure devices again.' }
    throw 'A selected endpoint is unavailable. Reconnect it or reconfigure devices.'
}

function Invoke-AudioOperation {
    param([scriptblock]$Operation)
    $user = [Security.Principal.WindowsIdentity]::GetCurrent()
    try { $sid = $user.User.Value } finally { $user.Dispose() }
    $mutex = New-Object Threading.Mutex($false, "Global\AudioToggleRouting_$sid")
    $owned = $false
    try {
        try { $owned = $mutex.WaitOne(5000) }
        catch [Threading.AbandonedMutexException] { $owned = $true }
        if (-not $owned) { throw 'Another audio operation is running. Please retry.' }
        & $Operation
    } finally {
        if ($owned) { $mutex.ReleaseMutex() }
        $mutex.Dispose()
    }
}

function Get-AudioTarget {
    param([array]$Profiles, $Output, $InputDevice, [int]$LastProfile = -1)
    if ($Profiles[0].Output.Id -and $Profiles[0].Output.Id -eq $Profiles[1].Output.Id -and
        $Profiles[0].Input.Id -eq $Profiles[1].Input.Id) {
        throw 'The two profiles are identical. Select different outputs or microphones.'
    }
    if ($LastProfile -in @(0, 1)) {
        $last = $Profiles[$LastProfile]
        if ($last.Output.Id -eq $Output.Id -and
            ($null -eq $last.Input -or $last.Input.Id -eq $InputDevice.Id)) {
            return 1 - $LastProfile
        }
    }
    $matching = @()
    for ($index = 0; $index -lt 2; $index++) {
        if ($Profiles[$index].Output.Id -eq $Output.Id -and
            ($null -eq $Profiles[$index].Input -or $Profiles[$index].Input.Id -eq $InputDevice.Id)) {
            $matching += $index
        }
    }
    if ($matching.Count -eq 2) {
        $specific = @($matching | Where-Object { $null -ne $Profiles[$_].Input })
        if ($specific.Count -eq 1) { return 1 - $specific[0] }
    }
    if ($matching.Count) { return 1 - $matching[0] }
    $outputs = @(0, 1 | Where-Object { $Profiles[$_].Output.Id -eq $Output.Id })
    if ($outputs.Count -eq 1) { return 1 - $outputs[0] }
    return 0
}

function Confirm-AudioRoute {
    param([hashtable]$Backend, [string]$Id, [string]$Flow, [string]$Role)
    for ($attempt = 0; $attempt -lt 5; $attempt++) {
        if ((& $Backend.Current $Flow $Role).Id -eq $Id) { return }
        Start-Sleep -Milliseconds 100
    }
    throw "Readback did not confirm the $Flow/$Role endpoint."
}

function Invoke-AudioProfileToggle {
    param([hashtable]$Config, [hashtable]$Backend, [int]$LastProfile = -1)
    Get-ManagedAppSettings $Config | Out-Null
    if (-not $Backend) { $Backend = New-AudioBackend }
    if (-not $Config.profile1.output -or -not $Config.profile2.output) {
        throw 'Please configure both output devices first.'
    }
    $outputs = @(& $Backend.Devices 'Render')
    $needsInput = $Config.profile1.input -or $Config.profile2.input
    $inputs = @()
    $currentInput = $null
    if ($needsInput) {
        $inputs = @(& $Backend.Devices 'Capture')
        try { $currentInput = & $Backend.Current 'Capture' 'Communications' } catch {}
    }
    $profiles = @()
    foreach ($number in @(1, 2)) {
        $settings = $Config["profile$number"]
        $profiles += @{
            Name = "Profile $number"; Index = $number - 1
            Output = Resolve-AudioDevice $settings.output $outputs -AllowUnavailable
            Input = Resolve-AudioDevice $settings.input $inputs -AllowUnavailable
        }
    }
    $current = & $Backend.Current 'Render' 'Console'
    $target = Get-AudioTarget $profiles $current $currentInput $LastProfile
    $profile = $profiles[$target]
    $settings = $Config["profile$($target + 1)"]
    $profile.Output = Resolve-AudioDevice $settings.output @(& $Backend.Devices 'Render')
    if ($null -ne $profile.Input) {
        $profile.Input = Resolve-AudioDevice $settings.input @(& $Backend.Devices 'Capture')
    }
    $routes = @()
    foreach ($flow in @('Render', 'Capture')) {
        if ($flow -eq 'Capture' -and $null -eq $profile.Input) { continue }
        $device = if ($flow -eq 'Render') { $profile.Output } else { $profile.Input }
        foreach ($role in @('Console', 'Multimedia', 'Communications')) {
            $previous = & $Backend.Current $flow $role
            $routes += @{ Flow = $flow; Role = $role; Previous = $previous.Id; Target = $device.Id }
        }
    }
    $attempted = @()
    try {
        foreach ($route in $routes) {
            $attempted += $route
            & $Backend.Set $route.Target $route.Flow $route.Role
            Confirm-AudioRoute $Backend $route.Target $route.Flow $route.Role
        }
    } catch {
        $failure = $_.Exception.Message
        $rollback = @()
        [array]::Reverse($attempted)
        foreach ($route in $attempted) {
            try {
                & $Backend.Set $route.Previous $route.Flow $route.Role
                Confirm-AudioRoute $Backend $route.Previous $route.Flow $route.Role
            } catch { $rollback += "$($route.Flow)/$($route.Role): $($_.Exception.Message)" }
        }
        if ($rollback.Count) { throw "$failure Rollback needs attention: $($rollback -join '; ')" }
        throw "$failure Previous routing restored."
    }
    $message = "$($profile.Name): $($profile.Output.Name)"
    if ($profile.Input) { $message += "`nMicrophone: $($profile.Input.Name)" }
    else { $message += "`nMicrophone unchanged" }
    try { $apps = & $Backend.Sync $profile $Config }
    catch { $apps = @{ Status = 'failed'; Detail = $_.Exception.Message } }
    if ($apps) {
        if ($apps.Status -eq 'failed') { $message += "`nSystem audio switched; Teams needs attention." }
        $message += "`n$($apps.Detail)"
    }
    return @{ Message = $message; ProfileIndex = $target; Success = $true }
}

function Read-AudioChoice {
    param([array]$Devices, [string]$Prompt, [switch]$Optional,
        [scriptblock]$Read = { param($message) Read-Host $message })
    while ($true) {
        $answer = & $Read $Prompt
        if ($null -eq $answer -or $answer -eq 'q') { throw 'Configuration cancelled.' }
        if ($Optional -and $answer -in @('', '-')) { return $null }
        $index = 0
        if ($Optional -and $answer -match '^[A-PR-Z]$') { $index = 'ABCDEFGHIJKLMNOPRSTUVWXYZ'.IndexOf($answer.ToUpperInvariant()) }
        elseif (-not [int]::TryParse($answer, [ref]$index)) { Write-Warning 'Enter a displayed number or letter.'; continue }
        if ($index -ge 0 -and $index -lt $Devices.Count) { return $Devices[$index] }
        Write-Warning 'Selection is out of range.'
    }
}

function Start-AudioConfiguration {
    param([string]$Path, [hashtable]$Backend)
    if (-not $Backend) { $Backend = New-AudioBackend }
    $outputs = @(& $Backend.Devices 'Render')
    $inputs = @(& $Backend.Devices 'Capture')
    if (-not $outputs.Count) { throw 'No active playback devices are available.' }
    Write-Host "`nOutput devices:"
    for ($index = 0; $index -lt $outputs.Count; $index++) {
        Write-Host "[$index] $($outputs[$index].Name) [$($outputs[$index].Id)]"
    }
    Write-Host "`nMicrophones (blank or - leaves the microphone unchanged):"
    $letters = 'ABCDEFGHIJKLMNOPRSTUVWXYZ'
    for ($index = 0; $index -lt $inputs.Count; $index++) {
        $label = if ($index -lt $letters.Length) { "$($letters[$index]) / $index" } else { "$index" }
        Write-Host "[$label] $($inputs[$index].Name)"
    }
    $changes = @{ schema_version = 2 }
    foreach ($number in @(1, 2)) {
        $output = Read-AudioChoice $outputs "Profile $number output (number, q cancels)"
        $inputDevice = Read-AudioChoice $inputs "Profile $number microphone (letter/number, blank = unchanged)" -Optional
        $changes["profile$number"] = @{
            output = @{ id = $output.Id; name = $output.Name }
            input = if ($inputDevice) { @{ id = $inputDevice.Id; name = $inputDevice.Name } } else { $null }
        }
    }
    $confirm = Read-Host 'Save these profiles? (Y/n)'
    if ($null -eq $confirm -or $confirm -eq 'n') { return }
    Update-AudioToggleConfig $Path $changes
    Write-Host 'Profiles saved. The running tray reloads them on the next toggle.'
}

function Start-AppConfiguration {
    param([string]$Path)
    $config = Read-AudioToggleConfig $Path
    Get-ManagedAppSettings $config | Out-Null
    Write-Host 'Teams management is experimental UI Automation, not a supported Teams routing API.'
    Write-Host 'Only running desktop Teams is managed. Settings may open; unsupported layouts report a warning.'
    Write-Host 'Other apps are not managed. No private preference files are edited.'
    $answer = Read-Host 'Enable Teams device management? (type yes to enable; n disables; q cancels)'
    if ($answer -eq 'q') { return }
    if ($answer -notin @('yes', 'n')) { Write-Host 'No changes saved.'; return }
    Update-AudioToggleConfig $Path @{ managed_apps = @{ teams = @{ enabled = ($answer -eq 'yes') } } }
    Write-Host 'App management saved.'
}

function Get-AudioEntryScript {
    param([string]$CommandLine)
    if (-not ('AudioToggle.HostArguments' -as [type])) {
        Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
namespace AudioToggle {
    public static class HostArguments {
        [DllImport("shell32.dll", SetLastError = true)]
        private static extern IntPtr CommandLineToArgvW(
            [MarshalAs(UnmanagedType.LPWStr)] string commandLine, out int count);
        [DllImport("kernel32.dll")]
        private static extern IntPtr LocalFree(IntPtr memory);
        public static string[] Parse(string commandLine) {
            int count;
            IntPtr memory = CommandLineToArgvW(commandLine, out count);
            if (memory == IntPtr.Zero)
                throw new System.ComponentModel.Win32Exception(Marshal.GetLastWin32Error());
            try {
                string[] arguments = new string[count];
                for (int i = 0; i < count; i++)
                    arguments[i] = Marshal.PtrToStringUni(Marshal.ReadIntPtr(memory, i * IntPtr.Size));
                return arguments;
            } finally { LocalFree(memory); }
        }
    }
}
'@ -ErrorAction Stop
    }
    if (-not $CommandLine) { return $null }
    $arguments = [AudioToggle.HostArguments]::Parse($CommandLine)
    for ($index = 1; $index -lt $arguments.Length; $index++) {
        $argument = $arguments[$index]
        if ($argument -in @('-File', '-f', '-fi', '-fil')) {
            if ($index + 1 -lt $arguments.Length) { return $arguments[$index + 1] }
            return $null
        }
        if ($argument -in @('-NoProfile', '-NoLogo', '-NonInteractive', '-NoExit', '-STA', '-MTA')) { continue }
        if ($argument -in @('-ExecutionPolicy', '-WindowStyle', '-InputFormat', '-OutputFormat',
            '-Version', '-WorkingDirectory', '-ConfigurationName', '-SettingsFile',
            '-CustomPipeName', '-PSConsoleFile')) {
            if ($index + 1 -ge $arguments.Length) { return $null }
            $index++
            continue
        }
        # Unknown host switches, command text, and script arguments are never searched.
        if (-not $argument.StartsWith('-')) { return $argument }
        return $null
    }
    return $null
}

function Stop-AudioToggleProcesses {
    param(
        [string]$ScriptPath,
        [scriptblock]$List = {
            $session = [Diagnostics.Process]::GetCurrentProcess().SessionId
            Get-CimInstance Win32_Process -Filter "(Name='powershell.exe' OR Name='pwsh.exe') AND SessionId=$session"
        },
        [scriptblock]$Read = { param($id) Get-CimInstance Win32_Process -Filter "ProcessId=$id" },
        [scriptblock]$Stop = { param($id) Stop-Process -Id $id -Force -ErrorAction Stop }
    )
    $expected = [IO.Path]::GetFullPath($ScriptPath)
    foreach ($process in @(& $List)) {
        if ($process.ProcessId -eq $PID) { continue }
        $entry = Get-AudioEntryScript $process.CommandLine
        if (-not $entry -or -not [IO.Path]::IsPathRooted($entry) -or
            [IO.Path]::GetFullPath($entry) -ine $expected) { continue }
        $current = & $Read $process.ProcessId
        if (-not $current -or $current.CommandLine -cne $process.CommandLine -or
            $current.CreationDate -ne $process.CreationDate) { continue }
        & $Stop $process.ProcessId
        $stopped = $false
        for ($attempt = 0; $attempt -lt 20; $attempt++) {
            $current = & $Read $process.ProcessId
            if (-not $current -or $current.CreationDate -ne $process.CreationDate) { $stopped = $true; break }
            Start-Sleep -Milliseconds 50
        }
        if (-not $stopped) { throw 'Audio Toggle is still running; no installation files were removed.' }
    }
}

Export-ModuleMember -Function Initialize-AudioToggleNative, New-AudioBackend, Read-AudioToggleConfig,
    Update-AudioToggleConfig, Resolve-AudioDevice, Get-AudioTarget, Invoke-AudioProfileToggle, Invoke-AudioOperation,
    Read-AudioChoice, Start-AudioConfiguration, Start-AppConfiguration, Stop-AudioToggleProcesses
