# Published Ymer v1.0.0-rc.3 installation verification only.
# Matches release.yml at df3c99d31d5487bcda907849b2a1a92223b27a88.
# Run with pwsh -NoProfile -File ./ymer-published-windows-test.ps1 on windows-2022.
# The caller downloads public release assets and verifies pinned SHA256 and sizes.
# This script does not download, build, publish, or run the server/Docker backend.
[CmdletBinding()]
param(
    [string]$DistPath = (Join-Path (Get-Location).Path 'dist'),
    [string]$OutputPath = (Join-Path (Get-Location).Path 'output')
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

function Write-TestLog([string]$Message) {
    Write-Host ('[{0}] {1}' -f [DateTime]::UtcNow.ToString('o'), $Message)
}

function Assert-DesktopAbsent([string]$When, [string[]]$Roots) {
    $left = @($Roots | ForEach-Object { Join-Path $_ 'Ymer Desktop\ymer-desktop.exe' } |
        Where-Object { Test-Path -LiteralPath $_ })
    if ($left.Count -gt 0) {
        throw "${When}: ymer-desktop.exe is still present at $($left -join ', ')"
    }
    $running = @(Get-Process -Name ymer-desktop -ErrorAction SilentlyContinue)
    if ($running.Count -gt 0) {
        throw "${When}: ymer-desktop is already running; a fresh installation is required."
    }
    Write-TestLog "${When}: desktop absent at the workflow's known install locations."
}

function Invoke-CheckedInstaller {
    param(
        [string]$Label,
        [string]$FilePath,
        [string[]]$Arguments,
        [System.Collections.IDictionary]$Evidence,
        [string]$LogPath = ''
    )
    $Evidence['started_at_utc'] = [DateTime]::UtcNow.ToString('o')
    $Evidence['executable'] = $FilePath
    $Evidence['arguments'] = $Arguments
    $Evidence['status'] = 'running'
    $run = Start-Process -FilePath $FilePath -ArgumentList $Arguments -Wait -PassThru
    $Evidence['exit_code'] = $run.ExitCode
    $Evidence['finished_at_utc'] = [DateTime]::UtcNow.ToString('o')
    Write-TestLog "${Label}: installer exited with code $($run.ExitCode)."
    # Match the release smoke test: even reboot-required/nonzero codes fail closed.
    if ($run.ExitCode -ne 0) {
        $Evidence['status'] = 'failed'
        if ($LogPath -and (Test-Path -LiteralPath $LogPath -PathType Leaf)) {
            Get-Content -LiteralPath $LogPath -Tail 40 | ForEach-Object { Write-TestLog $_ }
        }
        throw "${Label}: installer exited with code $($run.ExitCode)."
    }
    $Evidence['status'] = 'passed'
}

function Save-DesktopScreenshot([string]$Path) {
    $bitmap = $null
    $graphics = $null
    try {
        Add-Type -AssemblyName System.Windows.Forms
        Add-Type -AssemblyName System.Drawing
        $screen = [System.Windows.Forms.SystemInformation]::VirtualScreen
        if ($screen.Width -le 0 -or $screen.Height -le 0) {
            throw 'No usable virtual screen is available.'
        }
        $bitmap = New-Object System.Drawing.Bitmap -ArgumentList $screen.Width, $screen.Height
        $graphics = [System.Drawing.Graphics]::FromImage($bitmap)
        $graphics.CopyFromScreen($screen.Left, $screen.Top, 0, 0, $bitmap.Size)
        $bitmap.Save($Path, [System.Drawing.Imaging.ImageFormat]::Png)
        Write-TestLog "Desktop screenshot saved: $Path"
        return [ordered]@{ status = 'captured'; path = $Path; error = $null }
    }
    catch {
        # A title and window handle are checked separately and remain mandatory.
        Write-TestLog "Screenshot unavailable (non-fatal): $($_.Exception.Message)"
        return [ordered]@{ status = 'unavailable'; path = $null; error = $_.Exception.Message }
    }
    finally {
        if ($null -ne $graphics) { $graphics.Dispose() }
        if ($null -ne $bitmap) { $bitmap.Dispose() }
    }
}

function Test-DesktopApp {
    param(
        [string]$Label,
        [string[]]$Roots,
        [System.Collections.IDictionary]$Evidence,
        [string]$ScreenshotPath
    )
    $exe = $Roots | ForEach-Object { Join-Path $_ 'Ymer Desktop\ymer-desktop.exe' } |
        Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
    if (-not $exe) {
        throw "${Label}: ymer-desktop.exe was not installed under $($Roots -join ', ')"
    }
    $Evidence['executable'] = $exe
    $Evidence['startup_wait_seconds'] = 20
    $app = $null
    try {
        $app = Start-Process -FilePath $exe -PassThru
        $Evidence['process_id'] = $app.Id
        $Evidence['started_at_utc'] = [DateTime]::UtcNow.ToString('o')
        Start-Sleep -Seconds 20
        $app.Refresh()
        $Evidence['has_exited'] = $app.HasExited
        $Evidence['observed_at_utc'] = [DateTime]::UtcNow.ToString('o')
        if ($app.HasExited) {
            $Evidence['exit_code'] = $app.ExitCode
            throw "${Label}: the app exited during start-up with code $($app.ExitCode)"
        }
        $Evidence['process_name'] = $app.ProcessName
        $Evidence['window_title'] = $app.MainWindowTitle
        $Evidence['window_handle'] = $app.MainWindowHandle.ToInt64()
        $Evidence['responding'] = $app.Responding
        $Evidence['working_set_bytes'] = $app.WorkingSet64
        if (-not $app.MainWindowTitle -or $app.MainWindowHandle -eq [IntPtr]::Zero) {
            throw "${Label}: the app is running but opened no window"
        }
        $Evidence['alive_after_wait'] = $true
        $Evidence['window_opened'] = $true
        Write-TestLog "${Label}: running from $exe (PID $($app.Id), window title: '$($app.MainWindowTitle)')."
        $Evidence['screenshot'] = Save-DesktopScreenshot -Path $ScreenshotPath
    }
    finally {
        # Match release.yml cleanup before uninstalling or testing the other installer.
        if ($null -ne $app) {
            $app.Refresh()
            if (-not $app.HasExited) {
                Stop-Process -Id $app.Id -Force
                if (-not $app.WaitForExit(20000)) {
                    throw "${Label}: the app did not stop within 20 seconds before installer cleanup."
                }
            }
            $app.Dispose()
        }
        Get-Process -Name msedgewebview2 -ErrorAction SilentlyContinue |
            Stop-Process -Force -ErrorAction SilentlyContinue
    }
}

$report = [ordered]@{
    schema_version = 1
    release_tag = 'v1.0.0-rc.3'
    source_sha = 'df3c99d31d5487bcda907849b2a1a92223b27a88'
    status = 'running'
    started_at_utc = [DateTime]::UtcNow.ToString('o')
    finished_at_utc = $null
    native_windows_execution_attempted = $false
    environment = [ordered]@{
        os = $env:OS
        powershell_version = $PSVersionTable.PSVersion.ToString()
        runner_os = $env:RUNNER_OS
        runner_name = $env:RUNNER_NAME
        runner_image = $env:ImageOS
        runner_image_version = $env:ImageVersion
    }
    input_integrity = 'Caller must verify published download URLs, pinned SHA256, and sizes before invoking this script; this script checks local input presence, not provenance.'
    inputs = @()
    server_bundle = [ordered]@{
        status = 'not_run'; fresh_install_precondition = $false; installer = [ordered]@{}
        install_directory = $null; required_files = @(); start_menu_shortcut = $null
        backend_started = $false
        backend_scope = 'Not tested: silent bundle installation only; no Docker Desktop/WSL/backend runtime claim.'
    }
    desktop_msi = [ordered]@{
        status = 'not_run'; fresh_install_precondition = $false; install = [ordered]@{}
        startup = [ordered]@{}; uninstall = [ordered]@{}; absent_after_uninstall = $false
    }
    desktop_nsis = [ordered]@{
        status = 'not_run'; fresh_install_precondition = $false; install = [ordered]@{}
        startup = [ordered]@{}; uninstaller = $null
        uninstall_scope = 'Uninstaller presence only; no NSIS removal claim, matching release.yml.'
    }
    failure = $null
}
$stage = 'preflight'
$failureRecord = $null
$transcriptStarted = $false
$reportPath = $null

try {
    if (-not (Test-Path -LiteralPath $OutputPath -PathType Container)) {
        New-Item -ItemType Directory -Path $OutputPath -Force | Out-Null
    }
    $OutputPath = (Resolve-Path -LiteralPath $OutputPath).Path
    $reportPath = Join-Path $OutputPath 'windows-installation.json'
    Start-Transcript -LiteralPath (Join-Path $OutputPath 'windows-installation.log') -Force | Out-Null
    $transcriptStarted = $true
    if ($env:OS -ne 'Windows_NT') {
        throw 'This installation test requires Windows; no native tests were executed.'
    }
    $report['native_windows_execution_attempted'] = $true
    $DistPath = (Resolve-Path -LiteralPath $DistPath).Path
    $names = @(
        'Ymer-Setup-1.0.0-rc.3.exe',
        'Ymer-Desktop-1.0.0-rc.3_x64_en-US.msi',
        'Ymer-Desktop-1.0.0-rc.3_x64-setup.exe'
    )
    foreach ($name in $names) {
        $path = Join-Path $DistPath $name
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "Missing published input: $path" }
        $file = Get-Item -LiteralPath $path
        if ($file.Length -le 0) { throw "Empty published input: $path" }
        $report['inputs'] += [ordered]@{ name = $name; path = $file.FullName; size_bytes = $file.Length }
    }
    $serverSetup = Join-Path $DistPath $names[0]
    $msi = Join-Path $DistPath $names[1]
    $nsis = Join-Path $DistPath $names[2]
    $desktopRoots = @($env:LOCALAPPDATA, $env:ProgramFiles)
    Assert-DesktopAbsent -When 'Before any installation' -Roots $desktopRoots

    $stage = 'server_bundle'
    $server = $report['server_bundle']
    $server['status'] = 'running'
    $serverApp = Join-Path $env:LOCALAPPDATA 'Programs\Ymer'
    $shortcut = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Ymer\Start Ymer.lnk'
    if ((Test-Path -LiteralPath $serverApp) -or (Test-Path -LiteralPath $shortcut)) {
        throw 'Server bundle or Start menu shortcut already exists; refusing a non-fresh installation.'
    }
    $server['fresh_install_precondition'] = $true
    $server['install_directory'] = $serverApp
    $serverLog = Join-Path $OutputPath 'server-setup.log'
    Invoke-CheckedInstaller -Label 'Server Setup.exe' -FilePath $serverSetup `
        -Arguments @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', ('/LOG="{0}"' -f $serverLog)) `
        -Evidence $server['installer'] -LogPath $serverLog
    foreach ($name in @('compose.yaml', 'ymerctl.ps1', 'ymer.env', 'unins000.exe')) {
        $path = Join-Path $serverApp $name
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "Missing $name after server bundle install." }
        $server['required_files'] += [ordered]@{ name = $name; path = $path; present = $true }
    }
    if (-not (Test-Path -LiteralPath $shortcut -PathType Leaf)) { throw 'Server bundle installed no Start menu shortcut.' }
    $server['start_menu_shortcut'] = $shortcut
    $server['status'] = 'passed'
    Write-TestLog 'Server bundle installed with required files and Start menu shortcut; backend was not started.'

    # MSI first, then uninstall it before the independent NSIS test (release.yml).
    $stage = 'desktop_msi'
    $msiResult = $report['desktop_msi']
    $msiResult['status'] = 'running'
    Assert-DesktopAbsent -When 'Before the MSI' -Roots $desktopRoots
    $msiResult['fresh_install_precondition'] = $true
    $msiLog = Join-Path $OutputPath 'msi-install.log'
    Invoke-CheckedInstaller -Label 'Desktop MSI install' -FilePath 'msiexec.exe' `
        -Arguments @('/i', ('"{0}"' -f $msi), '/qn', '/norestart', '/l*v', ('"{0}"' -f $msiLog)) `
        -Evidence $msiResult['install'] -LogPath $msiLog
    Test-DesktopApp -Label 'msi' -Roots @($env:ProgramFiles) -Evidence $msiResult['startup'] `
        -ScreenshotPath (Join-Path $OutputPath 'windows-desktop-msi.png')
    $uninstallLog = Join-Path $OutputPath 'msi-uninstall.log'
    Invoke-CheckedInstaller -Label 'Desktop MSI uninstall' -FilePath 'msiexec.exe' `
        -Arguments @('/x', ('"{0}"' -f $msi), '/qn', '/norestart', '/l*v', ('"{0}"' -f $uninstallLog)) `
        -Evidence $msiResult['uninstall'] -LogPath $uninstallLog
    Assert-DesktopAbsent -When 'After removing the MSI' -Roots $desktopRoots
    $msiResult['absent_after_uninstall'] = $true
    $msiResult['status'] = 'passed'

    $stage = 'desktop_nsis'
    $nsisResult = $report['desktop_nsis']
    $nsisResult['status'] = 'running'
    Assert-DesktopAbsent -When 'Before the NSIS setup EXE' -Roots $desktopRoots
    $nsisResult['fresh_install_precondition'] = $true
    Invoke-CheckedInstaller -Label 'Desktop NSIS setup EXE' -FilePath $nsis `
        -Arguments @('/S') -Evidence $nsisResult['install']
    Test-DesktopApp -Label 'setup.exe' -Roots $desktopRoots -Evidence $nsisResult['startup'] `
        -ScreenshotPath (Join-Path $OutputPath 'windows-desktop-nsis.png')
    $uninstaller = $desktopRoots | ForEach-Object { Join-Path $_ 'Ymer Desktop\uninstall.exe' } |
        Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
    if (-not $uninstaller) { throw 'The NSIS setup EXE installed no uninstaller.' }
    $nsisResult['uninstaller'] = $uninstaller
    $nsisResult['status'] = 'passed'
    $report['status'] = 'passed'
    Write-TestLog 'Published Windows installation checks passed (server backend and NSIS removal excluded).'
}
catch {
    $failureRecord = $_
    $report['status'] = 'failed'
    if ($report.Contains($stage)) { $report[$stage]['status'] = 'failed' }
    $report['failure'] = [ordered]@{
        stage = $stage
        message = $_.Exception.Message
        exception_type = $_.Exception.GetType().FullName
        script_stack_trace = $_.ScriptStackTrace
    }
    Write-TestLog "FAILED at ${stage}: $($_.Exception.Message)"
}
finally {
    $report['finished_at_utc'] = [DateTime]::UtcNow.ToString('o')
    try {
        if ($reportPath) {
            $report | ConvertTo-Json -Depth 16 | Set-Content -LiteralPath $reportPath -Encoding utf8
            Write-TestLog "Structured results saved: $reportPath"
        }
    }
    finally {
        if ($transcriptStarted) { Stop-Transcript | Out-Null }
    }
}
if ($null -ne $failureRecord) { throw $failureRecord }
