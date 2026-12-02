#Requires -Version 5.1
param(
    [switch]$Configure, [switch]$ConfigureApps, [switch]$ToggleOnce, [switch]$SyncApps,
    [switch]$TeamsWorker, [switch]$Json,
    [string]$ConfigPath = (Join-Path $env:LOCALAPPDATA 'AudioToggle\config.json'),
    [string]$RequestPath, [string]$ResultPath, [int]$LastProfile = -1
)

$ErrorActionPreference = 'Stop'
$Global:AUDIO_TOGGLE_INSTANCE_ID = 'AudioToggle-pechavarriaa-CrossPlatformAudioToggle-v1.0'
$Global:AUDIO_TOGGLE_INSTALL_PATH = $PSScriptRoot
Import-Module (Join-Path $PSScriptRoot 'AudioToggle.Core.psm1') -Force

if ($Configure) { Start-AudioConfiguration $ConfigPath; return }
if ($ConfigureApps) { Start-AppConfiguration $ConfigPath; return }

if ($ToggleOnce -or $SyncApps -or $TeamsWorker) {
    try {
        if ($TeamsWorker) {
            Import-Module (Join-Path $PSScriptRoot 'AudioToggle.Apps.psm1') -Force
            $request = Read-AudioToggleConfig $RequestPath
            $result = Invoke-TeamsWorker $request.Profile $request.Config
        } else {
            $result = Invoke-AudioOperation {
                if ($ToggleOnce) {
                    Invoke-AudioProfileToggle (Read-AudioToggleConfig $ConfigPath) -LastProfile $LastProfile
                } else {
                    $config = Read-AudioToggleConfig $ConfigPath
                    $backend = New-AudioBackend
                    $profile = @{ Output = & $backend.Current 'Render' 'Console'; Input = $null }
                    if (@(& $backend.Devices 'Capture').Count) {
                        $profile.Input = & $backend.Current 'Capture' 'Communications'
                    }
                    $apps = & $backend.Sync $profile $config
                    if (-not $apps) { throw 'No managed apps are enabled. Choose Manage App Audio first.' }
                    @{ Success = ($apps.Status -ne 'failed'); Message = $apps.Detail; ProfileIndex = $LastProfile }
                }
            }
        }
    } catch {
        if ($TeamsWorker) { $result = @{ Status = 'failed'; Detail = $_.Exception.Message } }
        else { $result = @{ Success = $false; Message = $_.Exception.Message; ProfileIndex = $LastProfile } }
    }
    $serialized = $result | ConvertTo-Json -Depth 20 -Compress
    if ($ResultPath) {
        $stream = [IO.File]::Open($ResultPath, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
        try {
            $bytes = (New-Object Text.UTF8Encoding($false)).GetBytes($serialized)
            $stream.Write($bytes, 0, $bytes.Length)
            $stream.Flush($true)
        } finally { $stream.Dispose() }
    } elseif ($Json) { Write-Output $serialized }
    elseif ($TeamsWorker) { Write-Output $result.Detail }
    else { Write-Output $result.Message }
    if (($TeamsWorker -and $result.Status -eq 'failed') -or
        (-not $TeamsWorker -and -not $result.Success)) { exit 1 }
    return
}

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$hash = [Security.Cryptography.MD5]::Create()
try { $key = [BitConverter]::ToString($hash.ComputeHash([Text.Encoding]::UTF8.GetBytes($PSScriptRoot))).Replace('-', '').Substring(0, 16) }
finally { $hash.Dispose() }
$mutex = New-Object Threading.Mutex($false, "Global\AudioToggle_$key")
$owned = $false
try {
    try { $owned = $mutex.WaitOne(0) }
    catch [Threading.AbandonedMutexException] { $owned = $true }
    if (-not $owned) { Write-Output 'Audio Toggle is already running.'; return }

    $script:worker = $null
    $script:quitRequested = $false
    $script:lastProfileIndex = -1
    $script:powerShell = Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $script:entry = $PSCommandPath
    $script:settingsPath = [IO.Path]::GetFullPath($ConfigPath)
    $script:logPath = Join-Path ([IO.Path]::GetDirectoryName($script:settingsPath)) 'audio_toggle.log'
    $script:notifyIcon = New-Object Windows.Forms.NotifyIcon
    $script:notifyIcon.Icon = [Drawing.Icon]::ExtractAssociatedIcon((Join-Path $env:WINDIR 'System32\SndVol.exe'))
    $script:notifyIcon.Text = 'Audio Toggle'
    $script:notifyIcon.Visible = $true
    $script:menu = New-Object Windows.Forms.ContextMenuStrip
    $script:status = $script:menu.Items.Add('Ready')
    $script:status.Enabled = $false
    $script:toggle = $script:menu.Items.Add('Toggle Audio')
    $script:sync = $script:menu.Items.Add('Sync Managed Apps Now')
    $script:configure = $script:menu.Items.Add('Configure Devices...')
    $script:apps = $script:menu.Items.Add('Manage App Audio...')
    $script:menu.Items.Add((New-Object Windows.Forms.ToolStripSeparator)) | Out-Null
    $script:exitItem = $script:menu.Items.Add('Exit')
    $script:notifyIcon.ContextMenuStrip = $script:menu

    function Show-AudioResult([string]$Message) {
        try {
            [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($script:logPath)) | Out-Null
            Add-Content -LiteralPath $script:logPath -Value "[$([DateTime]::Now.ToString('s'))] $Message" -Encoding UTF8
        } catch { Write-Warning "Could not write Audio Toggle log: $_" }
        Write-Output $Message
        if ($script:quitRequested) { return }
        $headline = ($Message -split "`r?`n")[0]
        $script:status.Text = $headline.Substring(0, [Math]::Min(90, $headline.Length))
        $script:notifyIcon.BalloonTipTitle = 'Audio Toggle'
        $script:notifyIcon.BalloonTipText = $Message.Substring(0, [Math]::Min(250, $Message.Length))
        $script:notifyIcon.ShowBalloonTip(3000)
    }

    function Start-AudioWork([string]$Mode) {
        if ($script:worker -or $script:quitRequested) { return }
        $resultFile = Join-Path ([IO.Path]::GetTempPath()) ('audio-toggle-' + [Guid]::NewGuid().ToString('N') + '.json')
        $start = New-Object Diagnostics.ProcessStartInfo
        $start.FileName = $script:powerShell
        $start.Arguments = "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$script:entry`" -$Mode -ConfigPath `"$script:settingsPath`" -LastProfile $script:lastProfileIndex -ResultPath `"$resultFile`""
        $start.UseShellExecute = $false
        $start.CreateNoWindow = $true
        try {
            $process = [Diagnostics.Process]::Start($start)
            $script:worker = @{ Process = $process; Path = $resultFile; Started = [DateTime]::UtcNow }
            $script:toggle.Enabled = $false
            $script:sync.Enabled = $false
            $script:status.Text = 'Working...'
        } catch { Show-AudioResult "Could not start audio worker: $($_.Exception.Message)" }
    }

    function Open-AudioConfiguration([string]$Mode) {
        if ($script:quitRequested) { return }
        Start-Process -FilePath $script:powerShell -ArgumentList "-NoProfile -NoExit -ExecutionPolicy Bypass -File `"$script:entry`" -$Mode -ConfigPath `"$script:settingsPath`""
    }

    $script:timer = New-Object Windows.Forms.Timer
    $script:timer.Interval = 200
    $script:timer.Add_Tick({
        if (-not $script:worker) { return }
        $work = $script:worker
        if (-not $work.Process.HasExited -and ([DateTime]::UtcNow - $work.Started).TotalSeconds -lt 60) { return }
        try {
            if (-not $work.Process.HasExited) {
                $work.Process.Kill()
                $work.Process.WaitForExit(2000) | Out-Null
                throw 'Audio operation timed out; routing may need attention.'
            }
            if (-not [IO.File]::Exists($work.Path) -or (Get-Item -LiteralPath $work.Path).Length -gt 65536) {
                throw 'The audio worker did not return a valid result.'
            }
            $result = [IO.File]::ReadAllText($work.Path, [Text.Encoding]::UTF8) | ConvertFrom-Json
            if ($result.Success) { $script:lastProfileIndex = $result.ProfileIndex }
            Show-AudioResult $result.Message
        } catch { Show-AudioResult $_.Exception.Message }
        finally {
            $work.Process.Dispose()
            if ([IO.File]::Exists($work.Path)) { [IO.File]::Delete($work.Path) }
            $script:worker = $null
            $script:toggle.Enabled = -not $script:quitRequested
            $script:sync.Enabled = -not $script:quitRequested
        }
        if ($script:quitRequested) { [Windows.Forms.Application]::Exit() }
    })
    $script:toggle.Add_Click({ Start-AudioWork 'ToggleOnce' })
    $script:sync.Add_Click({ Start-AudioWork 'SyncApps' })
    $script:configure.Add_Click({ Open-AudioConfiguration 'Configure' })
    $script:apps.Add_Click({ Open-AudioConfiguration 'ConfigureApps' })
    $script:exitItem.Add_Click({
        $script:quitRequested = $true
        $script:configure.Enabled = $false
        $script:apps.Enabled = $false
        if ($script:worker) { $script:status.Text = 'Quitting after the current operation finishes...' }
        else { [Windows.Forms.Application]::Exit() }
    })
    $script:notifyIcon.Add_MouseClick({
        if ($_.Button -eq [Windows.Forms.MouseButtons]::Left) { Start-AudioWork 'ToggleOnce' }
    })
    $script:timer.Start()
    if (-not [IO.File]::Exists($script:settingsPath)) {
        Show-AudioResult 'Choose Configure Devices to select your two profiles.'
    }
    [Windows.Forms.Application]::Run()
} finally {
    if ($script:timer) { $script:timer.Stop(); $script:timer.Dispose() }
    if ($script:notifyIcon) { $script:notifyIcon.Visible = $false; $script:notifyIcon.Dispose() }
    if ($owned) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}
