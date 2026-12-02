#Requires -Version 5.1
param(
    [switch]$AddToStartup, [switch]$DesktopShortcut, [switch]$Silent, [switch]$Reconfigure,
    [switch]$ConfigureApps
)

$ErrorActionPreference = 'Stop'
$repoUrl = 'https://raw.githubusercontent.com/pechavarriaa/CrossPlatformAudioToggle/main'
$installDir = Join-Path $env:LOCALAPPDATA 'AudioToggle'
$scriptPath = Join-Path $installDir 'toggleAudio.ps1'
$configPath = Join-Path $installDir 'config.json'
$powerShell = Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'
$files = @('toggleAudio.ps1', 'AudioToggle.CoreAudio.cs', 'AudioToggle.Core.psm1',
    'AudioToggle.Apps.psm1', 'install.ps1', 'uninstall.ps1')

function New-AudioShortcut {
    param([string]$Path)
    [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($Path)) | Out-Null
    $shell = New-Object -ComObject WScript.Shell
    $shortcut = $shell.CreateShortcut($Path)
    $shortcut.TargetPath = $powerShell
    $shortcut.Arguments = "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$scriptPath`""
    $shortcut.WindowStyle = 7
    $shortcut.IconLocation = "$(Join-Path $env:WINDIR 'System32\SndVol.exe'),0"
    $shortcut.Save()
}

function Test-AudioLocalSource {
    param([string]$SourceDirectory, [string]$InstallDirectory)
    if (-not $SourceDirectory) { return $false }
    $source = [IO.Path]::GetFullPath($SourceDirectory).TrimEnd([IO.Path]::DirectorySeparatorChar)
    $installed = [IO.Path]::GetFullPath($InstallDirectory).TrimEnd([IO.Path]::DirectorySeparatorChar)
    return ($source -ine $installed -and (Test-Path -LiteralPath (Join-Path $source 'AudioToggle.CoreAudio.cs')))
}

if (-not $Reconfigure -and -not $ConfigureApps) {
    [IO.Directory]::CreateDirectory($installDir) | Out-Null
    $localSource = Test-AudioLocalSource $PSScriptRoot $installDir
    $staging = Join-Path ([IO.Path]::GetTempPath()) ('audio-toggle-install-' + [Guid]::NewGuid().ToString('N'))
    try {
        [IO.Directory]::CreateDirectory($staging) | Out-Null
        foreach ($file in $files) {
            $destination = Join-Path $staging $file
            if ($localSource) {
                Copy-Item -LiteralPath (Join-Path $PSScriptRoot $file) -Destination $destination
            } else {
                Invoke-WebRequest -Uri "$repoUrl/$file" -OutFile $destination -UseBasicParsing
            }
            Unblock-File -LiteralPath $destination
        }
        Import-Module (Join-Path $staging 'AudioToggle.Core.psm1') -Force
        Initialize-AudioToggleNative
        Stop-AudioToggleProcesses -ScriptPath $scriptPath
        foreach ($file in $files) {
            Copy-Item -LiteralPath (Join-Path $staging $file) -Destination (Join-Path $installDir $file) -Force
        }
    } finally {
        if ([IO.Directory]::Exists($staging)) { [IO.Directory]::Delete($staging, $true) }
    }
    New-AudioShortcut (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Audio Toggle.lnk')
    if ($DesktopShortcut) { New-AudioShortcut (Join-Path ([Environment]::GetFolderPath('Desktop')) 'Audio Toggle.lnk') }
    if ($AddToStartup) {
        New-AudioShortcut (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Startup\Audio Toggle.lnk')
    }
    if (-not $Silent) { Write-Host "Installed to $installDir. Existing settings have been preserved." }
}

if (-not (Test-Path -LiteralPath (Join-Path $installDir 'AudioToggle.Core.psm1'))) {
    throw 'Install the complete current application before configuring it.'
}
Import-Module (Join-Path $installDir 'AudioToggle.Core.psm1') -Force
if ($ConfigureApps) { Start-AppConfiguration $configPath }
elseif (-not $Silent) {
    Start-AudioConfiguration $configPath
    if ((Read-Host 'Launch Audio Toggle now? (Y/n)') -ne 'n') {
        Start-Process -FilePath $powerShell -ArgumentList "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$scriptPath`""
    }
}
