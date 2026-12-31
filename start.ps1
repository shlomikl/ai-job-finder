<#
.SYNOPSIS
  One-click local launcher for AI Job Finder (Windows PowerShell 5.1+).
#>
param(
  [int]$Port = 8765,
  [int]$RefreshInterval = 3600,
  [switch]$NoBrowser,
  [switch]$InstallPdf,
  [switch]$InstallPostgres,
  [switch]$NoAuth,
  [switch]$RefreshOnStart
)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$python = Get-Command python -ErrorAction SilentlyContinue
if (-not $python) {
  Write-Error "Python 3.11+ was not found on PATH. Install Python from https://www.python.org/downloads/ and try again."
  exit 1
}

if ($InstallPdf) {
  Write-Host "Installing optional PDF dependency (pypdf)..." -ForegroundColor Cyan
  python -m pip install "pypdf>=4.0"
}

if ($InstallPostgres) {
  Write-Host "Installing optional PostgreSQL driver (psycopg[binary])..." -ForegroundColor Cyan
  python -m pip install "psycopg[binary]>=3.2"
}

foreach ($dir in @("data", "reports", "resumes", "config")) {
  if (-not (Test-Path $dir)) {
    New-Item -ItemType Directory -Path $dir | Out-Null
  }
}

$argsList = @("-m", "job_finder", "serve", "--port", "$Port", "--refresh-interval", "$RefreshInterval")
if ($RefreshOnStart) { $argsList += "--refresh-on-start" }
if ($NoAuth) { $argsList += "--no-auth" }
if (-not $NoBrowser) { $argsList += "--open" }

Write-Host "Starting AI Job Finder on http://127.0.0.1:$Port (hourly refresh every ${RefreshInterval}s)..." -ForegroundColor Green
& python @argsList
