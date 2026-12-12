# Run ymerctl.ps1 against a stub docker and check the docker calls it makes and its exit
# codes. The release workflow runs it under Windows PowerShell 5.1 (what the Start menu
# shortcuts use) and PowerShell 7; it also runs on Linux with pwsh.
#
#   pwsh -File packaging/windows/test-ymerctl.ps1 -Script bundle/ymerctl.ps1 -Shell powershell
#
# The stub prints a warning to stderr for "docker info", as Docker Desktop often does, and
# writes progress to stderr for "docker compose", as Compose always does. "compose rm" has
# an exit code of its own: it is the eighth word, after the options ymerctl always passes.
param(
  [Parameter(Mandatory = $true)] [string] $Script,
  [string] $Shell = "pwsh"
)
$ErrorActionPreference = "Stop"

$Script = (Resolve-Path $Script).Path
$Bundle = Split-Path -Parent $Script
$ShellPath = (Get-Command $Shell -CommandType Application | Select-Object -First 1).Source
$OnWindows = [System.IO.Path]::DirectorySeparatorChar -eq "\"
$Work = Join-Path ([System.IO.Path]::GetTempPath()) ("ymerctl-test-" + [guid]::NewGuid().ToString("N"))
$StubDir = Join-Path $Work "bin"
$EmptyDir = Join-Path $Work "empty"
New-Item -ItemType Directory -Path $StubDir, $EmptyDir | Out-Null
$EnvFile = Join-Path $Work "ymer.env"
$Log = Join-Path $Work "docker.log"
$NoInput = Join-Path $Work "no-input"
New-Item -ItemType File -Path $NoInput | Out-Null

if ($OnWindows) {
  # A .cmd file is a native command in both shells, so its stderr goes through the same
  # path as docker.exe's. It leaves with "exit", not "exit /b": the shell starts a cmd.exe
  # for it, and "exit" makes that cmd.exe end with exactly this code, while cmd.exe does
  # not always pass on what "exit /b" sets.
  $stub = @'
@echo off
>>"%DOCKER_STUB_LOG%" echo %*
if "%~1"=="info" goto info
if "%~1"=="compose" goto compose
exit 0
:info
>&2 echo WARNING: daemon is not using the default seccomp profile
if "%DOCKER_STUB_INFO_EXIT%"=="0" goto running
>&2 echo Cannot connect to the Docker daemon. Is the docker daemon running?
exit %DOCKER_STUB_INFO_EXIT%
:running
echo Server Version: stub
exit 0
:compose
>&2 echo  Container ymer-web-1  Started
if "%~8"=="rm" exit %DOCKER_STUB_RM_EXIT%
exit %DOCKER_STUB_COMPOSE_EXIT%
'@
  $StubFile = Join-Path $StubDir "docker.cmd"
  [System.IO.File]::WriteAllText($StubFile, $stub.Replace("`r`n", "`n").Replace("`n", "`r`n"))
  # "launch" hands the address to the default program for it. The tests use the path of a
  # script that logs being opened instead of a browser address.
  $OpenUrl = Join-Path $StubDir "browser.cmd"
  [System.IO.File]::WriteAllText($OpenUrl, "@echo off`r`n>>`"%DOCKER_STUB_LOG%`" echo open %~nx0`r`n")
  $Opened = "open browser.cmd"
} else {
  $stub = @'
#!/bin/sh
printf '%s\n' "$*" >> "$DOCKER_STUB_LOG"
case "$1" in
  info)
    echo "WARNING: daemon is not using the default seccomp profile" >&2
    if [ "$DOCKER_STUB_INFO_EXIT" != 0 ]; then
      echo "Cannot connect to the Docker daemon. Is the docker daemon running?" >&2
      exit "$DOCKER_STUB_INFO_EXIT"
    fi
    echo "Server Version: stub" ;;
  compose)
    echo " Container ymer-web-1  Started" >&2
    if [ "$8" = rm ]; then exit "$DOCKER_STUB_RM_EXIT"; fi
    exit "$DOCKER_STUB_COMPOSE_EXIT" ;;
esac
'@
  $StubFile = Join-Path $StubDir "docker"
  [System.IO.File]::WriteAllText($StubFile, $stub)
  & chmod +x $StubFile
  # Start-Process opens an address with xdg-open on Linux.
  [System.IO.File]::WriteAllText((Join-Path $StubDir "xdg-open"), "#!/bin/sh`nprintf 'open %s\n' `"`$*`" >> `"`$DOCKER_STUB_LOG`"`n")
  & chmod +x (Join-Path $StubDir "xdg-open")
  $OpenUrl = "http://localhost:8080"
  $Opened = "open $OpenUrl"
}

$OriginalPath = $env:PATH
$env:PATH = $StubDir + [System.IO.Path]::PathSeparator + $OriginalPath
$env:YMER_ENV_FILE = $EnvFile
$env:YMER_PUBLIC_URL = $OpenUrl
$env:DOCKER_STUB_LOG = $Log
$Compose = "compose --project-directory $Bundle -f $(Join-Path $Bundle 'compose.yaml') --env-file $EnvFile"
$Failures = New-Object System.Collections.Generic.List[string]
$Checked = 0
$Passed = New-Object System.Collections.Generic.List[string]

# PowerShell 7 puts its own module folders first in PSModulePath and takes them out again
# only when its call operator starts powershell.exe, not in Start-Process. With them
# Windows PowerShell 5.1 would find PowerShell 7's copies of its built-in modules, which it
# never does from a Start menu shortcut. Without the variable it works out its own value.
$ClearModulePath = $OnWindows -and $PSVersionTable.PSEdition -eq "Core" -and
  [System.IO.Path]::GetFileNameWithoutExtension($ShellPath) -eq "powershell"

# Run the shell under test and wait for it. Redirected output and no console input, as in
# CI: the case where Windows PowerShell turns native stderr into error records. Empty input
# answers "Press Enter to close". Every run starts with an empty docker log.
function Start-Shell([string[]] $ArgumentList) {
  if (Test-Path $Log) { Remove-Item $Log }
  $out = Join-Path $Work "out.txt"
  $err = Join-Path $Work "err.txt"
  $modulePath = $env:PSModulePath
  if ($ClearModulePath) { $env:PSModulePath = $null }
  try {
    $p = Start-Process -FilePath $ShellPath -ArgumentList $ArgumentList -NoNewWindow -PassThru `
      -RedirectStandardInput $NoInput -RedirectStandardOutput $out -RedirectStandardError $err
    $null = $p.Handle
  } finally {
    $env:PSModulePath = $modulePath
  }
  # Long enough for the first search for a command that is not there: Windows PowerShell
  # then looks through every installed module.
  if (-not $p.WaitForExit(300000)) { $p.Kill(); throw "$ShellPath $ArgumentList did not finish in 5 minutes" }
  $stdout = Get-Content $out -Raw
  [pscustomobject]@{
    Code = $p.ExitCode
    Stdout = "$stdout".Trim()
    Output = ($stdout + (Get-Content $err -Raw))
  }
}

function Invoke-ShellCommand([string] $Command) {
  $encoded = [Convert]::ToBase64String([System.Text.Encoding]::Unicode.GetBytes($Command))
  Start-Shell @("-NoProfile", "-ExecutionPolicy", "Bypass", "-EncodedCommand", $encoded)
}

function Invoke-Ymerctl([string[]] $Arguments, [int] $InfoExit = 0, [int] $ComposeExit = 0, [int] $RemoveExit = 0,
    [switch] $Captured) {
  $env:DOCKER_STUB_INFO_EXIT = "$InfoExit"
  $env:DOCKER_STUB_COMPOSE_EXIT = "$ComposeExit"
  $env:DOCKER_STUB_RM_EXIT = "$RemoveExit"
  if ($Captured) {
    # Someone keeping the output (2>&1, Tee-Object): then even Compose's own stderr comes
    # back as error records.
    return Invoke-ShellCommand "`$out = & '$Script' $Arguments 2>&1 | Out-String; `$out; exit `$LASTEXITCODE"
  }
  Start-Shell (@("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$Script`"") + $Arguments)
}

function Read-DockerLog {
  if (-not (Test-Path $Log)) { return @() }
  @(Get-Content $Log | ForEach-Object { $_.Replace('"', '').Trim() } | Where-Object { $_ })
}

function Test-Case([string] $Name, [string[]] $Arguments, [int] $Code, [string[]] $Calls,
    [string] $Output = "", [string] $Absent = "", [int] $InfoExit = 0, [int] $ComposeExit = 0,
    [int] $RemoveExit = 0, [switch] $Captured) {
  $r = Invoke-Ymerctl $Arguments -InfoExit $InfoExit -ComposeExit $ComposeExit -RemoveExit $RemoveExit `
    -Captured:$Captured
  $problems = @()
  if ($r.Code -ne $Code) { $problems += "exit code $($r.Code), expected $Code" }
  # Compare the whole call list, so a missing or extra docker call fails the case. The
  # browser opens without ymerctl waiting for it, so give its log line a few seconds.
  $want = $Calls -join "`n"
  $tries = if ($want -match "(^|\n)open ") { 10 } else { 1 }
  for ($i = 1; $i -le $tries; $i++) {
    $got = Read-DockerLog
    if (($got -join "`n") -eq $want) { break }
    if ($i -lt $tries) { Start-Sleep -Seconds 1 }
  }
  if (($got -join "`n") -ne $want) {
    $problems += "docker calls:`n    " + ($got -join "`n    ") + "`n  expected:`n    " + ($Calls -join "`n    ")
  }
  if ($Output -and $r.Output -notmatch $Output) { $problems += "output does not match '$Output'" }
  if ($Absent -and $r.Output -match $Absent) { $problems += "output matches '$Absent'" }
  if ($problems) {
    $Failures.Add("$Name`n  " + ($problems -join "`n  ") + "`n  output:`n$($r.Output)")
    Write-Host "FAIL $Name" -ForegroundColor Red
  } else {
    Write-Host "ok   $Name"
    if ($Code -eq 0 -and -not ($InfoExit -or $ComposeExit -or $RemoveExit)) { $Passed.Add($Arguments -join " ") }
  }
  $script:Checked++
}

# A shortcut's window closes when the script ends, so "menu" and "launch" wait for Enter
# after an error, and nothing else may wait: the uninstaller runs "stop" hidden and waits
# for it. On Windows the prompt never shows in redirected output, so the wait is tested by
# what the process does. Its input is a pipe that stays open and silent, like a window
# nobody types in. Once the expected docker calls are in the log, all the script has left
# to do is print, and then wait or leave.
function Test-Wait([string] $Name, [string[]] $Arguments, [int] $Code, [string[]] $Calls,
    [int] $InfoExit = 0, [switch] $Waits) {
  $env:DOCKER_STUB_INFO_EXIT = "$InfoExit"
  $env:DOCKER_STUB_COMPOSE_EXIT = "0"
  $env:DOCKER_STUB_RM_EXIT = "0"
  if (Test-Path $Log) { Remove-Item $Log }
  $start = New-Object System.Diagnostics.ProcessStartInfo
  $start.FileName = $ShellPath
  $start.Arguments = "-NoProfile -ExecutionPolicy Bypass -File `"$Script`" $Arguments"
  $start.UseShellExecute = $false
  $start.RedirectStandardInput = $true
  $start.RedirectStandardOutput = $true
  $start.RedirectStandardError = $true
  $modulePath = $env:PSModulePath
  if ($ClearModulePath) { $env:PSModulePath = $null }
  try {
    $p = [System.Diagnostics.Process]::Start($start)
  } finally {
    $env:PSModulePath = $modulePath
  }
  # Read both in the background, so that the process never blocks on a full pipe.
  $stdout = $p.StandardOutput.ReadToEndAsync()
  $stderr = $p.StandardError.ReadToEndAsync()
  $want = $Calls -join "`n"
  $giveUp = [DateTime]::UtcNow.AddMinutes(5)
  while (-not $p.HasExited -and ((Read-DockerLog) -join "`n") -ne $want -and [DateTime]::UtcNow -lt $giveUp) {
    Start-Sleep -Milliseconds 200
  }
  $problems = @()
  if (-not $Waits) {
    if (-not $p.WaitForExit(60000)) { $problems += "still running a minute after its last docker call" }
  } elseif ($p.WaitForExit(5000)) {
    $problems += "ended without waiting for Enter"
  } else {
    # Only the line feed: after a carriage return PowerShell looks for one more character.
    # Writing fails when the process has just ended after all.
    try {
      $p.StandardInput.Write("`n")
      $p.StandardInput.Close()
    } catch {
      $problems += "ended without waiting for Enter"
    }
    if (-not $p.WaitForExit(60000)) { $problems += "still running a minute after Enter" }
  }
  if (-not $p.HasExited) {
    $p.Kill()
    $p.WaitForExit()
  } elseif ($p.ExitCode -ne $Code) {
    $problems += "exit code $($p.ExitCode), expected $Code"
  }
  $got = Read-DockerLog
  if (($got -join "`n") -ne $want) {
    $problems += "docker calls:`n    " + ($got -join "`n    ") + "`n  expected:`n    " + ($Calls -join "`n    ")
  }
  if ($problems) {
    $read = $stdout.Wait(10000) -and $stderr.Wait(10000)
    $output = if ($read) { $stdout.Result + $stderr.Result } else { "(not read)" }
    $Failures.Add("$Name`n  " + ($problems -join "`n  ") + "`n  output:`n$output")
    Write-Host "FAIL $Name" -ForegroundColor Red
  } else {
    Write-Host "ok   $Name"
  }
  $p.Dispose()
  $script:Checked++
}

try {
  # The cases are worth nothing unless "docker" is the stub in the shell under test,
  # started the way the cases start it. Ask that shell to run it and look for the call in
  # the log: comparing paths would trip over short names such as RUNNER~1 in TEMP.
  $r = Invoke-ShellCommand '(Get-Command docker).Source; & docker stub-check; exit $LASTEXITCODE'
  if ($r.Code -ne 0 -or ((Read-DockerLog) -join "`n") -ne "stub-check") {
    throw "docker is not the stub $StubFile in $ShellPath; it resolves to '$($r.Stdout)'"
  }
  $version = & $ShellPath -NoProfile -Command '$PSVersionTable.PSVersion.ToString()'
  Write-Host "Testing $Script with $ShellPath ($version)"

  $up = @("info", "$Compose up -d --wait --wait-timeout 600 web", "$Compose up -d ai-worker factory-worker")
  Test-Case "init" @("init") 0 @() -Output "Created"
  Test-Case "start" @("start") 0 $up -Output "Ymer is running"
  Test-Case "stop" @("stop") 0 @("info", "$Compose stop")
  Test-Case "status" @("status") 0 @("info", "$Compose ps --all")
  Test-Case "restart" @("restart") 0 (@("info", "$Compose stop") + $up)
  Test-Case "update" @("update") 0 (@("info", "$Compose pull") + $up)
  Test-Case "logs api" @("logs", "api") 0 @("info", "$Compose logs --follow --tail 200 api")
  Test-Case "compose down -v" @("compose", "down", "-v") 0 @("info", "$Compose down -v")
  Test-Case "compose up -d web" @("compose", "up", "-d", "web") 0 @("info", "$Compose up -d web")
  Test-Case "compose exec -T api sh -c true" @("compose", "exec", "-T", "api", "sh", "-c", "true") 0 `
    @("info", "$Compose exec -T api sh -c true")
  # A value with a colon passes as typed when it is its own argument. Glued to its flag
  # and typed in a session, PowerShell cuts it in two; both parts must still reach docker
  # (PowerShell 7.4 dropped the flag when the arguments were handed on as they came).
  Test-Case "compose run -p 8080:80 web" @("compose", "run", "-p", "8080:80", "web") 0 `
    @("info", "$Compose run -p 8080:80 web")
  Test-Case "compose run -p8080:80 web, typed in a session" @("compose", "run", "-p8080:80", "web") 0 `
    @("info", "$Compose run -p8080: 80 web") -Captured
  # Typed in a session, a word that looks like a number reaches the script as a number.
  # docker must still get what was typed, not the number printed again (30, 1.1, 7).
  Test-Case "compose logs --since 30s 1.10 007, typed in a session" `
    @("compose", "logs", "--since", "30s", "1.10", "007") 0 @("info", "$Compose logs --since 30s 1.10 007") -Captured
  Test-Case "launch" @("launch") 0 ($up + $Opened)
  Test-Case "url" @("url") 0 @() -Output ([regex]::Escape($OpenUrl))
  Test-Case "help" @("help") 0 @() -Output "Usage"
  Test-Case "status, output captured" @("status") 0 @("info", "$Compose ps --all") -Captured `
    -Output "Container ymer-web-1"
  Test-Case "compose fails" @("status") 1 @("info", "$Compose ps --all") -ComposeExit 3 `
    -Output "docker compose ps --all failed"
  foreach ($command in "start", "stop", "status", "update") {
    Test-Case "$command, Docker not running" @($command) 1 @("info") -InfoExit 1 `
      -Output "Docker Desktop is not running" -Absent "Press Enter"
  }
  # On Windows both shells write the Read-Host prompt to the console itself, never to
  # redirected output, so there the wait is only tested by the Test-Wait cases below.
  $prompt = if ($OnWindows) { "" } else { "(.|\n)*Press Enter to close" }
  Test-Case "launch, Docker not running" @("launch") 1 @("info") -InfoExit 1 `
    -Output "Docker Desktop is not running$prompt"
  # The Stop and Update shortcuts: the same commands, and the same wait after an error.
  Test-Case "menu stop" @("menu", "stop") 0 @("info", "$Compose stop") -Absent "Press Enter"
  Test-Case "menu update" @("menu", "update") 0 (@("info", "$Compose pull") + $up) -Absent "Press Enter"
  Test-Case "menu stop, Docker not running" @("menu", "stop") 1 @("info") -InfoExit 1 `
    -Output "Docker Desktop is not running$prompt"
  Test-Case "menu update, compose fails" @("menu", "update") 1 @("info", "$Compose pull") -ComposeExit 1 `
    -Output "docker compose pull failed$prompt"
  Test-Wait "stop, Docker not running, nobody to press Enter" @("stop") 1 @("info") -InfoExit 1
  Test-Wait "menu stop, nobody to press Enter" @("menu", "stop") 0 @("info", "$Compose stop")
  Test-Wait "menu stop, Docker not running, waits for Enter" @("menu", "stop") 1 @("info") -InfoExit 1 -Waits
  Test-Wait "launch, Docker not running, waits for Enter" @("launch") 1 @("info") -InfoExit 1 -Waits
  # A worker whose feature is switched off in the settings is not started, and one left
  # from before is removed. Failing to remove it does not fail the start, nor leave an
  # exit code behind for someone who typed the command in a session.
  $settings = [System.IO.File]::ReadAllText($EnvFile)
  $noFactory = $settings.Replace("YMER_FACTORY_SANDBOX=fake", "YMER_FACTORY_SANDBOX=off")
  $noEmbeddings = $settings.Replace("YMER_AI_EMBEDDING_PROVIDER=fake", "YMER_AI_EMBEDDING_PROVIDER=off")
  $web = @("info", "$Compose up -d --wait --wait-timeout 600 web")
  try {
    [System.IO.File]::WriteAllText($EnvFile, $noFactory)
    Test-Case "start, Factory off" @("start") 0 ($web + "$Compose rm -sf factory-worker" + "$Compose up -d ai-worker") `
      -Output "Ymer is running"
    [System.IO.File]::WriteAllText($EnvFile, $noEmbeddings)
    Test-Case "restart, embeddings off" @("restart") 0 `
      (@("info", "$Compose stop") + $web + "$Compose rm -sf ai-worker" + "$Compose up -d factory-worker")
    [System.IO.File]::WriteAllText($EnvFile, $noEmbeddings.Replace("YMER_FACTORY_SANDBOX=fake", "YMER_FACTORY_SANDBOX=off"))
    Test-Case "start, both off, the workers cannot be removed" @("start") 0 `
      ($web + "$Compose rm -sf ai-worker" + "$Compose rm -sf factory-worker") -RemoveExit 1 -Captured `
      -Output "Ymer is running"
  } finally {
    [System.IO.File]::WriteAllText($EnvFile, $settings)
  }
  foreach ($command in "backup", "backups", "restore", "check", "https") {
    Test-Case "$command (Linux only)" @($command) 2 @() -Output "only in the Linux ymerctl"
  }
  Test-Case "unknown command" @("frobnicate") 2 @() -Output "Unknown command(.|\n)*Usage"

  # The installer's shortcuts and steps must run commands that passed above ("launch" is
  # looked for to know the pattern still finds them).
  $installer = Get-Content (Join-Path $PSScriptRoot "ymer.iss") -Raw
  $used = @([regex]::Matches($installer, 'ymerctl\.ps1"" ([^"]+)"') | ForEach-Object { $_.Groups[1].Value } |
    Sort-Object -Unique)
  $untested = @($used | Where-Object { $_ -notin $Passed })
  if ("launch" -notin $used -or $untested) {
    $Failures.Add("ymer.iss runs: $($used -join ', ')`n  not among the passed cases: $($untested -join ', ')")
    Write-Host "FAIL ymer.iss commands" -ForegroundColor Red
  } else {
    Write-Host "ok   ymer.iss commands ($($used -join ', '))"
  }
  $Checked++

  # Without docker on PATH. Nothing else stays on PATH either: GitHub's Windows runners
  # have a docker.exe in System32, and both shells start by full path without it.
  $env:PATH = $EmptyDir
  $r = Invoke-ShellCommand 'if (Get-Command docker -ErrorAction SilentlyContinue) { (Get-Command docker).Source; exit 1 }'
  if ($r.Code -ne 0) { throw "docker is still found in $ShellPath with an empty PATH: '$($r.Stdout)'" }
  Test-Case "start, Docker not installed" @("start") 1 @() -Output "Docker Desktop is not installed"
} finally {
  $env:PATH = $OriginalPath
  Remove-Item -Recurse -Force $Work -ErrorAction SilentlyContinue
}

if ($Failures.Count) {
  $Failures | ForEach-Object { Write-Host $_ }
  Write-Host "$($Failures.Count) of $Checked cases failed" -ForegroundColor Red
  exit 1
}
if ($Checked -lt 42) { Write-Host "only $Checked cases ran" -ForegroundColor Red; exit 1 }
Write-Host "All $Checked cases passed"
