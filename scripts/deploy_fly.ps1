<#
.SYNOPSIS
  One-command Fly.io deployment helper for RolePulse (https://rolepulse.app).
#>
param(
  [string]$AppName = "rolepulse",
  [string]$Region = "fra",
  [string]$Domain = "rolepulse.app",
  [string]$DbName = "rolepulse-db",
  [switch]$SkipDb,
  [switch]$AddDomain,
  [string]$ImportEnvFile = ".env"
)

$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)

$fly = Get-Command fly -ErrorAction SilentlyContinue
if (-not $fly) {
  $fly = Get-Command flyctl -ErrorAction SilentlyContinue
}
if (-not $fly) {
  Write-Host "Fly.io CLI (flyctl) is not installed." -ForegroundColor Yellow
  Write-Host "Install it in PowerShell with:" -ForegroundColor Cyan
  Write-Host '  pwsh -Command "iwr https://fly.io/install.ps1 -useb | iex"'
  Write-Host "Then run: fly auth login"
  exit 1
}
$flyExe = $fly.Source

# PowerShell 5.1 treats native stderr with $ErrorActionPreference="Stop" + redirection as a terminating error.
function Invoke-FlyCheck {
  param([string[]]$FlyArgs)
  $prevPref = $ErrorActionPreference
  $ErrorActionPreference = "Continue"
  try {
    $out = & $flyExe @FlyArgs 2>&1
    $code = $LASTEXITCODE
  } finally {
    $ErrorActionPreference = $prevPref
  }
  return [pscustomobject]@{
    ExitCode = $code
    Output   = (($out | ForEach-Object { "$_" }) -join "`n")
  }
}

# 1. Create app if it does not exist yet
$appStatus = Invoke-FlyCheck @("status", "--app", $AppName)
if ($appStatus.ExitCode -ne 0) {
  Write-Host "Creating Fly.io app '$AppName'..." -ForegroundColor Cyan
  & $flyExe apps create $AppName
  if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} else {
  Write-Host "Fly.io app '$AppName' already exists." -ForegroundColor Green
}

# 2. Provision and attach PostgreSQL unless skipped
if (-not $SkipDb) {
  $dbStatus = Invoke-FlyCheck @("status", "--app", $DbName)
  if ($dbStatus.ExitCode -ne 0) {
    Write-Host "Creating Fly Postgres cluster '$DbName' in region '$Region'..." -ForegroundColor Cyan
    & $flyExe postgres create --name $DbName --region $Region --initial-cluster-size 1 --vm-size shared-cpu-1x --volume-size 1
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    $dbMachines = Invoke-FlyCheck @("machine", "list", "--app", $DbName, "--json")
    if ($dbMachines.ExitCode -eq 0 -and $dbMachines.Output) {
      try {
        foreach ($m in ($dbMachines.Output | ConvertFrom-Json)) {
          & $flyExe machine update $m.id --app $DbName --env FLY_SCALE_TO_ZERO="" --yes | Out-Null
        }
      } catch {
        # Best effort only
      }
    }
  }
  Write-Host "Attaching Postgres '$DbName' to '$AppName' (sets DATABASE_URL secret)..." -ForegroundColor Cyan
  $attachRes = Invoke-FlyCheck @("postgres", "attach", $DbName, "--app", $AppName)
  if ($attachRes.ExitCode -ne 0) {
    if ($attachRes.Output -match "already exists|already attached|DATABASE_URL") {
      Write-Host "Postgres '$DbName' already attached to '$AppName' - continuing." -ForegroundColor Green
    } else {
      Write-Host $attachRes.Output -ForegroundColor Yellow
      Write-Host "Warning: postgres attach returned exit code $($attachRes.ExitCode); continuing." -ForegroundColor Yellow
    }
  }
}

# 3. Ensure persistent volume exists
$volRes = Invoke-FlyCheck @("volumes", "list", "--app", $AppName)
if (-not ($volRes.Output -match "rolepulse_data")) {
  Write-Host "Creating persistent volume 'rolepulse_data' (3GB) in '$Region'..." -ForegroundColor Cyan
  & $flyExe volumes create rolepulse_data --app $AppName --region $Region --size 3 --yes
  if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} else {
  Write-Host "Persistent volume 'rolepulse_data' already exists." -ForegroundColor Green
}

# 4. Import allowlisted secret keys from .env (never prints secret values)
$allowedKeys = @(
  "GOOZALI_API_KEY",
  "GEMINI_API_KEY",
  "ANTHROPIC_API_KEY",
  "OPENAI_API_KEY",
  "LLM_CUSTOM_API_KEY",
  "LLM_CUSTOM_BASE_URL",
  "LLM_PROVIDER",
  "GOOGLE_OAUTH_CLIENT_ID",
  "GOOGLE_OAUTH_CLIENT_SECRET",
  "LINKEDIN_OAUTH_CLIENT_ID",
  "LINKEDIN_OAUTH_CLIENT_SECRET",
  "FACEBOOK_OAUTH_CLIENT_ID",
  "FACEBOOK_OAUTH_CLIENT_SECRET",
  "LINKEDIN_ACCESS_TOKEN"
)
if ($ImportEnvFile -and (Test-Path $ImportEnvFile)) {
  $secretArgs = @()
  $importedNames = @()
  foreach ($line in (Get-Content -Path $ImportEnvFile -Encoding UTF8)) {
    $trim = $line.Trim()
    if (-not $trim -or $trim.StartsWith("#") -or ($trim -notmatch "=")) { continue }
    $parts = $trim.Split("=", 2)
    $k = $parts[0].Trim()
    $v = $parts[1].Trim().Trim('"').Trim("'")
    if (($allowedKeys -contains $k) -and $v) {
      $secretArgs += "$k=$v"
      $importedNames += $k
    }
  }
  if ($secretArgs.Count -gt 0) {
    Write-Host "Setting Fly secrets (names only): $($importedNames -join ', ')" -ForegroundColor Cyan
    & $flyExe secrets set --stage --app $AppName @secretArgs
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
  }
}

# 5. Deploy RolePulse (single machine to match persistent volume)
Write-Host "Deploying '$AppName' to Fly.io..." -ForegroundColor Cyan
& $flyExe deploy --app $AppName --remote-only --ha=false
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

# 6. Optionally add custom domain certificate & show DNS records
if ($AddDomain -and $Domain) {
  Write-Host "Requesting TLS certificate for '$Domain'..." -ForegroundColor Cyan
  $certRes = Invoke-FlyCheck @("certs", "add", $Domain, "--app", $AppName)
  if ($certRes.ExitCode -ne 0 -and -not ($certRes.Output -match "already exists")) {
    Write-Host $certRes.Output -ForegroundColor Yellow
  }
  Write-Host "`n=== Fly.io Public IPs (add A / AAAA records at your DNS registrar) ===" -ForegroundColor Green
  & $flyExe ips list --app $AppName
  Write-Host "`n=== Certificate Verification Status ===" -ForegroundColor Green
  & $flyExe certs show $Domain --app $AppName
}

Write-Host "`nDone! Check live health: https://$AppName.fly.dev/api/health" -ForegroundColor Green
Write-Host "Jobs data: Goozali"
