#Requires -Version 5.1

function Get-ManagedAppSettings {
    param([hashtable]$Config)
    if ($null -eq $Config.managed_apps) { return $null }
    if ($Config.managed_apps -isnot [hashtable]) { throw 'managed_apps must be an object.' }
    foreach ($name in $Config.managed_apps.Keys) {
        $options = $Config.managed_apps[$name]
        if ($options -isnot [hashtable] -or
            ($null -ne $options.enabled -and $options.enabled -isnot [bool])) {
            throw "Invalid managed-app settings for '$name'."
        }
        if ($options.enabled -and $name -ne 'teams') { throw "No adapter is available for '$name'." }
    }
    $teams = $Config.managed_apps.teams
    if (-not $teams -or -not $teams.enabled) { return $null }
    $labels = @{
        menu = 'Settings and more'; settings = 'Settings'; devices = 'Devices'
        speaker = 'Speaker'; microphone = 'Microphone'
    }
    if ($null -ne $teams.labels) {
        if ($teams.labels -isnot [hashtable]) { throw 'Teams labels must be an object.' }
        foreach ($name in $teams.labels.Keys) {
            if (-not $labels.ContainsKey($name) -or $teams.labels[$name] -isnot [string] -or
                [string]::IsNullOrWhiteSpace($teams.labels[$name])) { throw 'Invalid Teams control label.' }
            $labels[$name] = $teams.labels[$name]
        }
    }
    $aliases = @{}
    if ($null -ne $teams.device_names) {
        if ($teams.device_names -isnot [hashtable]) { throw 'Teams device_names must be an object.' }
        foreach ($id in $teams.device_names.Keys) {
            if ($teams.device_names[$id] -isnot [string] -or
                [string]::IsNullOrWhiteSpace($teams.device_names[$id])) { throw 'Invalid Teams device alias.' }
            $aliases[$id] = $teams.device_names[$id]
        }
    }
    return @{ labels = $labels; device_names = $aliases }
}

function Invoke-TeamsDeviceSelection {
    param([hashtable]$Profile, [hashtable]$Options, [hashtable]$Adapter)
    $root = & $Adapter.Open $Options.labels
    $changes = @()
    foreach ($field in @('speaker', 'microphone')) {
        $device = if ($field -eq 'speaker') { $Profile.Output } else { $Profile.Input }
        if ($null -eq $device) { continue }
        $target = $device.Name
        if ($Options.device_names.ContainsKey($device.Id)) { $target = $Options.device_names[$device.Id] }
        $previous = & $Adapter.Current $root $Options.labels[$field]
        if ([string]::IsNullOrWhiteSpace($previous)) { throw "Cannot read the Teams $field selection." }
        $changes += @{ Label = $Options.labels[$field]; Previous = $previous; Target = $target }
    }
    $attempted = @()
    try {
        foreach ($change in $changes) {
            if ($change.Previous -ceq $change.Target) { continue }
            $attempted += $change
            & $Adapter.Select $root $change.Label $change.Target
        }
        foreach ($change in $changes) {
            if ((& $Adapter.Current $root $change.Label) -cne $change.Target) {
                throw "Teams did not confirm the $($change.Label) selection."
            }
        }
    } catch {
        $failure = $_.Exception.Message
        $rollback = @()
        [array]::Reverse($attempted)
        foreach ($change in $attempted) {
            try { & $Adapter.Select $root $change.Label $change.Previous }
            catch { $rollback += $_.Exception.Message }
        }
        foreach ($change in $changes) {
            try {
                if ((& $Adapter.Current $root $change.Label) -cne $change.Previous) {
                    $rollback += "$($change.Label) was not restored."
                }
            } catch { $rollback += $_.Exception.Message }
        }
        if ($rollback.Count) { throw "$failure Teams rollback needs attention: $($rollback -join '; ')" }
        throw "$failure Previous Teams selections restored."
    }
    return @{ Status = 'synced'; Detail = 'Teams device selections verified (not meeting audio delivery).' }
}

function Get-RunningTeams {
    $session = [Diagnostics.Process]::GetCurrentProcess().SessionId
    return @(Get-Process -Name 'ms-teams', 'Teams' -ErrorAction SilentlyContinue |
        Where-Object { $_.SessionId -eq $session })
}

function Get-TeamsWindows {
    $ids = @(Get-RunningTeams | ForEach-Object { $_.Id })
    if (-not $ids.Count) { throw 'Teams is not running. It will not be launched automatically.' }
    $elements = [System.Windows.Automation.AutomationElement]::RootElement.FindAll(
        [System.Windows.Automation.TreeScope]::Children,
        [System.Windows.Automation.Condition]::TrueCondition)
    return @($elements | Where-Object { $_.Current.ProcessId -in $ids })
}

function Find-TeamsControl {
    param([array]$Roots, [string]$Name, [array]$Types, [switch]$Optional)
    $found = @()
    foreach ($root in $Roots) {
        $elements = $root.FindAll([System.Windows.Automation.TreeScope]::Subtree,
            [System.Windows.Automation.Condition]::TrueCondition)
        if ($elements.Count -gt 5000) { throw 'Teams UI is too large to inspect safely.' }
        foreach ($element in $elements) {
            $current = $element.Current
            if ($current.IsOffscreen -or -not $current.IsEnabled -or $current.ControlType -notin $Types) { continue }
            $label = $current.Name
            if (-not $label -and $current.LabeledBy) { $label = $current.LabeledBy.Current.Name }
            if ($label -ceq $Name) { $found += $element }
        }
    }
    if ($found.Count -eq 1) { return $found[0] }
    if (-not $found.Count -and $Optional) { return $null }
    throw "Expected one visible Teams '$Name' control; found $($found.Count). Open Settings > Devices or configure localized labels."
}

function Invoke-TeamsControl {
    param($Element)
    $pattern = $null
    if ($Element.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$pattern)) {
        $pattern.Invoke()
    } elseif ($Element.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$pattern)) {
        $pattern.Select()
    } else { throw 'This Teams navigation control does not support accessible invocation.' }
}

function Get-TeamsSettingsRoot {
    param([hashtable]$Labels)
    $windows = @(Get-TeamsWindows)
    $roots = @($windows | Where-Object { $_.Current.Name.StartsWith($Labels.settings, [StringComparison]::Ordinal) })
    if ($roots.Count -eq 1) { return $roots[0] }
    return Find-TeamsControl $windows $Labels.settings @(
        [System.Windows.Automation.ControlType]::Pane,
        [System.Windows.Automation.ControlType]::Group) -Optional
}

function Open-TeamsDeviceSettings {
    param([hashtable]$Labels)
    $root = Get-TeamsSettingsRoot $Labels
    if (-not $root) {
        $menu = Find-TeamsControl @(Get-TeamsWindows) $Labels.menu @([System.Windows.Automation.ControlType]::Button)
        Invoke-TeamsControl $menu
        Start-Sleep -Milliseconds 200
        $settings = Find-TeamsControl @(Get-TeamsWindows) $Labels.settings @(
            [System.Windows.Automation.ControlType]::MenuItem,
            [System.Windows.Automation.ControlType]::Button)
        Invoke-TeamsControl $settings
        for ($attempt = 0; $attempt -lt 15 -and -not $root; $attempt++) {
            Start-Sleep -Milliseconds 100
            $root = Get-TeamsSettingsRoot $Labels
        }
    }
    if (-not $root) { throw 'Unsupported Teams Settings layout. Open Settings > Devices and retry.' }
    $devices = Find-TeamsControl @($root) $Labels.devices @(
        [System.Windows.Automation.ControlType]::TabItem, [System.Windows.Automation.ControlType]::Button,
        [System.Windows.Automation.ControlType]::TreeItem, [System.Windows.Automation.ControlType]::ListItem) -Optional
    if ($devices) { Invoke-TeamsControl $devices; Start-Sleep -Milliseconds 200 }
    return $root
}

function Read-TeamsSelection {
    param($Root, [string]$Label)
    $combo = Find-TeamsControl @($Root) $Label @([System.Windows.Automation.ControlType]::ComboBox)
    $pattern = $null
    if ($combo.TryGetCurrentPattern([System.Windows.Automation.SelectionPattern]::Pattern, [ref]$pattern)) {
        $selected = $pattern.GetCurrentSelection()
        if ($selected.Count -eq 1) { return $selected[0].Current.Name }
    }
    if ($combo.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$pattern)) {
        return $pattern.Current.Value
    }
    throw "Cannot verify the Teams '$Label' value on this layout."
}

function Set-TeamsSelection {
    param($Root, [string]$Label, [string]$Target)
    $combo = Find-TeamsControl @($Root) $Label @([System.Windows.Automation.ControlType]::ComboBox)
    $pattern = $null
    if (-not $combo.TryGetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern, [ref]$pattern)) {
        throw "Teams '$Label' does not expose an accessible dropdown."
    }
    $pattern.Expand()
    Start-Sleep -Milliseconds 150
    $item = Find-TeamsControl @($Root) $Target @(
        [System.Windows.Automation.ControlType]::ListItem, [System.Windows.Automation.ControlType]::MenuItem)
    $selection = $null
    if (-not $item.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$selection)) {
        throw 'Teams device options do not expose accessible selection.'
    }
    $selection.Select()
    for ($attempt = 0; $attempt -lt 5; $attempt++) {
        if ((Read-TeamsSelection $Root $Label) -ceq $Target) { return }
        Start-Sleep -Milliseconds 100
    }
    throw "Teams did not confirm '$Target'."
}

function Invoke-TeamsWorker {
    param([hashtable]$Profile, [hashtable]$Config)
    $options = Get-ManagedAppSettings $Config
    if (-not $options) { throw 'Teams management is not enabled.' }
    Add-Type -AssemblyName UIAutomationClient
    Add-Type -AssemblyName UIAutomationTypes
    return Invoke-TeamsDeviceSelection $Profile $options @{
        Open = { param($labels) Open-TeamsDeviceSettings $labels }
        Current = { param($root, $label) Read-TeamsSelection $root $label }
        Select = { param($root, $label, $target) Set-TeamsSelection $root $label $target }
    }
}

function Invoke-ManagedAppSync {
    param([hashtable]$Profile, [hashtable]$Config)
    if (-not (Get-ManagedAppSettings $Config)) { return $null }
    if (-not @(Get-RunningTeams).Count) { return @{ Status = 'skipped'; Detail = 'Teams is not running; skipped.' } }
    $prefix = Join-Path ([IO.Path]::GetTempPath()) ('audio-toggle-' + [Guid]::NewGuid().ToString('N'))
    $request = "$prefix.request.json"
    $result = "$prefix.result.json"
    $process = $null
    try {
        [IO.File]::WriteAllText($request, (@{ Profile = $Profile; Config = $Config } | ConvertTo-Json -Depth 20),
            (New-Object Text.UTF8Encoding($false)))
        $start = New-Object Diagnostics.ProcessStartInfo
        $start.FileName = Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'
        $script = Join-Path $PSScriptRoot 'toggleAudio.ps1'
        $start.Arguments = "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$script`" -TeamsWorker -RequestPath `"$request`" -ResultPath `"$result`""
        $start.UseShellExecute = $false
        $start.CreateNoWindow = $true
        $process = [Diagnostics.Process]::Start($start)
        if (-not $process.WaitForExit(20000)) {
            $process.Kill()
            $process.WaitForExit(2000) | Out-Null
            throw 'Teams automation timed out. Its device settings may need attention.'
        }
        if (-not [IO.File]::Exists($result) -or (Get-Item -LiteralPath $result).Length -gt 65536) {
            throw 'Teams helper did not return a valid result.'
        }
        return [IO.File]::ReadAllText($result, [Text.Encoding]::UTF8) | ConvertFrom-Json
    } catch { return @{ Status = 'failed'; Detail = $_.Exception.Message } }
    finally {
        if ($process) { $process.Dispose() }
        foreach ($path in @($request, $result)) {
            if ([IO.File]::Exists($path)) { [IO.File]::Delete($path) }
        }
    }
}

Export-ModuleMember -Function Get-ManagedAppSettings, Invoke-TeamsDeviceSelection, Invoke-TeamsWorker,
    Invoke-ManagedAppSync
