# Installs Docker Desktop and the WSL2 backend it needs on Windows 10/11.
# Run in an ELEVATED PowerShell (Run as administrator):
#     powershell -ExecutionPolicy Bypass -File .\scripts\install_docker.ps1
#
# What it does
#   1. winget install Docker.DockerDesktop      (skipped when Docker is already installed)
#   2. wsl --install --no-distribution          (WSL2 + Virtual Machine Platform)
# Afterwards REBOOT once, start "Docker Desktop" (accept its terms on first launch) and run
#     .\scripts\db_up.ps1
# Docker Desktop is licensed under the Docker Subscription Service Agreement
# (free for personal use, education and small businesses).

$ErrorActionPreference = "Stop"

function Test-Admin {
    ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
    ).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}
if (-not (Test-Admin)) {
    throw "Open PowerShell with 'Run as administrator' and run this script again."
}

$dockerExe = "C:\Program Files\Docker\Docker\Docker Desktop.exe"
if (Test-Path $dockerExe) {
    Write-Host "Docker Desktop is already installed."
} else {
    Write-Host "Installing Docker Desktop with winget..."
    winget install -e --id Docker.DockerDesktop --accept-package-agreements --accept-source-agreements
}

Write-Host "Installing WSL2 (no Linux distribution is needed)..."
wsl --install --no-distribution

Write-Host ""
Write-Host "Done. REBOOT Windows now, then:" -ForegroundColor Green
Write-Host "  1. Start 'Docker Desktop' and accept its terms (wait until it says 'Engine running')."
Write-Host "  2. Run .\scripts\db_up.ps1"
