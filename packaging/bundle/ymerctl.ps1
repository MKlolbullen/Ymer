# Manage a Ymer server bundle (Docker Compose) on Windows. Run: .\ymerctl.ps1 help
# No param() block on purpose: with one, PowerShell takes -v, -d or -c for itself (as
# -Verbose, -Debug or -Command), so "compose down -v" would keep the volumes. With plain
# $args, flags such as -v and -d reach docker compose as typed. One limit stays: PowerShell
# cuts an argument that starts with a dash at its first colon before the script sees it
# (-p8080:80 arrives as "-p8080:" and "80", or as "-p8080" and "80" with -File; with -File
# that also happens to --since=2024-01-01T10:00:00), so a value with a colon has to be its
# own argument: -p 8080:80. A bare -- typed in a session is taken away too, unless it is
# quoted. The arguments are copied as plain text because PowerShell 7.4 otherwise drops a
# cut flag on the way to docker.
# The copy is a cast, not "$_": typed in a session, a word that looks like a number
# arrives as a number, and only a cast gives back what was typed (30s, 1.10, 007) where
# "$_" would print the number (30, 1.1, 7).
$Words = @($args | ForEach-Object { [string] $_ })
# "menu" before a command is how the Stop and Update shortcuts run it. Their window closes
# when the script ends, so after an error it waits for Enter, as "launch" does.
$Pause = $Words.Count -gt 0 -and $Words[0] -eq "menu"
if ($Pause) { $Words = @($Words | Select-Object -Skip 1) }
$Command = if ($Words.Count) { $Words[0] } else { "help" }
$Rest = @($Words | Select-Object -Skip 1)
if ($Command -eq "launch") { $Pause = $true }
$ErrorActionPreference = "Stop"

$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$ComposeFile = Join-Path $Here "compose.yaml"
$EnvFile = if ($env:YMER_ENV_FILE) { $env:YMER_ENV_FILE } else { Join-Path $Here "ymer.env" }
$env:YMER_ENV_FILE = $EnvFile
$Compose = @("compose", "--project-directory", $Here, "-f", $ComposeFile, "--env-file", $EnvFile)

function Show-Usage {
  @"
Usage: ymerctl.ps1 <command>

  init      Create the settings file with fresh secrets (kept if it exists)
  start     Start Ymer (pulls images the first time) and wait until it is ready
  stop      Stop Ymer; data is kept
  restart   Stop, then start
  status    Show the services and their health
  logs      Follow the logs (ymerctl.ps1 logs api, for one service)
  update    Pull the images for this version, then restart (takes no backup)
  open      Open Ymer in the browser
  launch    Start Ymer, then open it (what the Start menu shortcut runs)
  url       Print the address Ymer is served on
  compose   Run docker compose for this bundle: ymerctl.ps1 compose ps --all
            (PowerShell cuts an argument that starts with a dash at its first colon, so
            a value with a colon goes in its own argument: -p 8080:80 and
            --since 2024-01-01T10:00:00, not -p8080:80 or --since=2024-01-01T10:00:00)
  help      Show this help

backup, backups, restore, check and https are only in the Linux ymerctl.

Settings: $EnvFile
"@
}

function Fail([string] $Message) {
  Write-Host "ymerctl: $Message" -ForegroundColor Red
  if ($Pause) { Read-Host "Press Enter to close" }
  exit 1
}

# Windows PowerShell 5.1 turns every stderr line of a native command into an error record
# when its output is redirected (or captured), and "Stop" makes the first one fatal.
# Compose writes its progress and Docker Desktop its warnings to stderr, so native calls
# run with "Continue" and are judged by their exit code only.
function Invoke-Compose {
  $ErrorActionPreference = "Continue"
  & docker @Compose @args
  if ($LASTEXITCODE -ne 0) { Fail "docker compose $($args -join ' ') failed." }
}

function Test-Docker {
  if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    Fail "Docker Desktop is not installed. Get it from https://www.docker.com/products/docker-desktop/"
  }
  $ErrorActionPreference = "Continue"  # see Invoke-Compose
  & docker info *> $null
  if ($LASTEXITCODE -ne 0) { Fail "Docker Desktop is not running. Start it, wait until it says it is running, then try again." }
}

function New-Secret {
  $bytes = New-Object byte[] 32
  [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
  ($bytes | ForEach-Object { $_.ToString("x2") }) -join ""
}

function Get-Setting([string] $Name) {
  if (-not (Test-Path $EnvFile)) { return $null }
  $line = Get-Content $EnvFile | Where-Object { $_ -match "^$Name=" } | Select-Object -Last 1
  if ($line) { return $line.Substring($Name.Length + 1) }
  return $null
}

function Initialize-Settings {
  if (Test-Path $EnvFile) { return }
  $dir = Split-Path -Parent $EnvFile
  if ($dir -and -not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir | Out-Null }
  $port = if ($env:YMER_HTTP_PORT) { $env:YMER_HTTP_PORT } else { "8080" }
  $bind = if ($env:YMER_HTTP_BIND) { $env:YMER_HTTP_BIND } else { "127.0.0.1" }
  $url = if ($env:YMER_PUBLIC_URL) { $env:YMER_PUBLIC_URL } else { "http://localhost:$port" }
  $secure = if ($url.StartsWith("https://")) { "true" } else { "false" }
  $text = @"
# Ymer settings. Restart after changing them: Stop Ymer, then Start Ymer.
# Keep this file private: it holds the secrets below.

# Where people open Ymer. File downloads are signed for this address.
YMER_PUBLIC_URL=$url
# 0.0.0.0 makes Ymer reachable from other machines on your network.
YMER_HTTP_BIND=$bind
YMER_HTTP_PORT=$port
YMER_COOKIE_SECURE=$secure

# Generated secrets. Leave the database and storage passwords as they are.
POSTGRES_PASSWORD=$(New-Secret)
MINIO_ROOT_PASSWORD=$(New-Secret)
YMER_SECRET_KEY=$(New-Secret)
YMER_COLLAB_SECRET=$(New-Secret)

# AI: fake = offline demo, anthropic = Claude, openai = any OpenAI-compatible server, off.
YMER_AI_PROVIDER=fake
# ANTHROPIC_API_KEY=
# YMER_AI_BASE_URL=http://host.docker.internal:11434/v1
YMER_AI_EMBEDDING_PROVIDER=fake

# Factory builds: fake, modal (set MODAL_TOKEN_ID and MODAL_TOKEN_SECRET) or off.
YMER_FACTORY_SANDBOX=fake
"@
  # UTF-8 without a byte order mark, which Docker Compose reads correctly.
  [System.IO.File]::WriteAllText($EnvFile, $text.Replace("`r`n", "`n"), (New-Object System.Text.UTF8Encoding $false))
  Write-Host "Created $EnvFile"
}

function Get-Url {
  $u = Get-Setting "YMER_PUBLIC_URL"
  if ($u) { return $u }
  return "http://localhost:8080"
}

# The workers this installation runs. A worker whose feature is switched off leaves at
# once ("Builds are off"), and Docker would restart it in a loop for nothing.
function Get-Workers {
  if ((Get-Setting "YMER_AI_EMBEDDING_PROVIDER") -cne "off") { "ai-worker" }
  if ((Get-Setting "YMER_FACTORY_SANDBOX") -cne "off") { "factory-worker" }
}

# Take away a worker that was started before its feature was switched off. Quietly, and
# whatever the result: most of the time there is nothing to take away.
function Remove-Worker([string] $Name) {
  $ErrorActionPreference = "Continue"  # see Invoke-Compose
  & docker @Compose rm -sf $Name *> $null
  $global:LASTEXITCODE = 0
}

function Start-Ymer {
  Test-Docker
  Initialize-Settings
  Write-Host "Starting Ymer (the first start downloads about 1 GB of images)..."
  Invoke-Compose up -d --wait --wait-timeout 600 web
  $workers = @(Get-Workers)
  foreach ($worker in "ai-worker", "factory-worker") {
    if ($worker -notin $workers) { Remove-Worker $worker }
  }
  if ($workers) { Invoke-Compose up -d @workers }
  Write-Host "Ymer is running at $(Get-Url)" -ForegroundColor Green
}

switch ($Command) {
  "init" { Initialize-Settings }
  { $_ -in "start", "up" } { Start-Ymer }
  { $_ -in "stop", "down" } { Test-Docker; Invoke-Compose stop }
  "restart" { Test-Docker; Invoke-Compose stop; Start-Ymer }
  { $_ -in "status", "ps" } { Test-Docker; Invoke-Compose ps --all }
  "logs" { Test-Docker; Invoke-Compose logs --follow --tail 200 @Rest }
  "update" { Test-Docker; Initialize-Settings; Invoke-Compose pull; Start-Ymer }
  "open" { Start-Process (Get-Url) }
  "launch" {
    try { Start-Ymer; Start-Process (Get-Url); Start-Sleep -Seconds 3 }
    catch { Write-Host $_ -ForegroundColor Red; Read-Host "Press Enter to close"; exit 1 }
  }
  "url" { Get-Url }
  "compose" { Test-Docker; Invoke-Compose @Rest }
  { $_ -in "help", "-h", "--help", "/?" } { Show-Usage }
  { $_ -in "backup", "backups", "restore", "check", "https" } {
    Write-Host "ymerctl: '$Command' is only in the Linux ymerctl; ymerctl.ps1 on Windows does not have it." -ForegroundColor Red
    exit 2
  }
  default {
    Write-Host "ymerctl: Unknown command '$Command'." -ForegroundColor Red
    Show-Usage
    exit 2
  }
}
