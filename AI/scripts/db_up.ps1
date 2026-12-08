# Starts the FallGuard PostgreSQL container, waits until it is healthy, creates/updates the
# schema and prints how to connect.  Usage:
#     powershell -ExecutionPolicy Bypass -File .\scripts\db_up.ps1
#     powershell -ExecutionPolicy Bypass -File .\scripts\db_up.ps1 -Reset       # wipe data first
#     powershell -ExecutionPolicy Bypass -File .\scripts\db_up.ps1 -NoLaunch    # never start Docker Desktop itself
#     powershell -ExecutionPolicy Bypass -File .\scripts\db_up.ps1 -WaitSeconds 60

param(
    [switch]$Reset,
    [switch]$NoLaunch,
    [int]$WaitSeconds = 180
)

# Windows PowerShell 5.1 turns ANY stderr output of a native command into a terminating error when
# $ErrorActionPreference is "Stop" (docker prints progress and "engine not running" on stderr), so
# native commands are judged by their exit code instead.
$ErrorActionPreference = "Continue"

$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

# Docker's CLI is not on PATH of terminals opened before it was installed.
$dockerBin = "C:\Program Files\Docker\Docker\resources\bin"
if (-not (Get-Command docker -ErrorAction SilentlyContinue) -and (Test-Path $dockerBin)) {
    $env:Path = "$dockerBin;$env:Path"
}
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    Write-Error "Docker is not installed. Run .\scripts\install_docker.ps1 as administrator first."
    exit 1
}

function Test-Engine {
    docker info 2>&1 | Out-Null
    return ($LASTEXITCODE -eq 0)
}

if (-not (Test-Engine)) {
    $desktop = "C:\Program Files\Docker\Docker\Docker Desktop.exe"
    if (-not $NoLaunch -and (Test-Path $desktop)) {
        Write-Host "Starting Docker Desktop..."
        Start-Process $desktop
    }
    Write-Host "Waiting for the Docker engine (up to $WaitSeconds seconds)..."
    $deadline = (Get-Date).AddSeconds($WaitSeconds)
    while (-not (Test-Engine)) {
        if ((Get-Date) -gt $deadline) {
            Write-Error ("The Docker engine is not running. Open Docker Desktop, accept its terms and wait for " +
                "'Engine running' (after installing it, Windows must be rebooted once for WSL2), then run this script again.")
            exit 2
        }
        Start-Sleep -Seconds 3
    }
}

if ($Reset) {
    Write-Host "Removing the database volume (all data is deleted)..."
    docker compose down -v 2>&1 | Out-Host
}

docker compose up -d --wait 2>&1 | Out-Host
if ($LASTEXITCODE -ne 0) {
    Write-Error "docker compose up failed (see the messages above)."
    exit 3
}

$user = if ($env:FALLGUARD_DB_USER) { $env:FALLGUARD_DB_USER } else { "fallguard" }
$pass = if ($env:FALLGUARD_DB_PASSWORD) { $env:FALLGUARD_DB_PASSWORD } else { "fallguard_dev_password" }
$name = if ($env:FALLGUARD_DB_NAME) { $env:FALLGUARD_DB_NAME } else { "fallguard" }
$port = if ($env:FALLGUARD_DB_PORT) { $env:FALLGUARD_DB_PORT } else { "5432" }
$url = "postgresql+psycopg://${user}:${pass}@127.0.0.1:${port}/${name}"

$cli = Join-Path $root ".venv\Scripts\fallguard.exe"
if (Test-Path $cli) {
    & $cli db init --url $url
    if ($LASTEXITCODE -ne 0) {
        Write-Error "The container is up but 'fallguard db init' could not connect (see above)."
        exit 4
    }
}

Write-Host ""
Write-Host "PostgreSQL is running." -ForegroundColor Green
Write-Host "  Connect FallGuard:  `$env:FALLGUARD_DATABASE_URL = '$url'"
Write-Host "  Browse the data:    http://127.0.0.1:8081  (System PostgreSQL, Server db)"
Write-Host "  Stop:               docker compose down"
