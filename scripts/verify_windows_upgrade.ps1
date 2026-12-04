[CmdletBinding()]
param([Parameter(Mandatory)][string]$Setup)

$ErrorActionPreference = 'Stop'
if ($env:RUNNER_ENVIRONMENT -ne 'github-hosted' -or -not $env:RUNNER_TEMP) {
    throw 'Run the installer upgrade sequence on a fresh GitHub-hosted Windows runner.'
}
$serviceName = 'PACS-Perde Service'
$data = Join-Path $env:ProgramData 'PACS-Perde'
if ((Get-Service -Name $serviceName -ErrorAction SilentlyContinue) -or (Test-Path -LiteralPath $data)) {
    throw 'The upgrade fixture must start from a clean runner.'
}
$newSetup = (Resolve-Path -LiteralPath $Setup).Path
$oldSetup = Join-Path $env:RUNNER_TEMP 'pacs-perde-v1.0.2-setup.exe'
$baseline = 'https://github.com/borovacihan/pacs-perde/releases/download/v1.0.2/pacs-perde-setup.exe'
$baselineHash = '68e47614489f3b5c265b5e33b71fbc8e394b1f8d3d19cb5c98cf0256ba414ed8'
Write-Output 'Downloading the published v1.0.2 baseline.'
curl.exe --fail --silent --show-error --location --retry 3 --connect-timeout 15 --max-time 120 $baseline --output $oldSetup
if ($LASTEXITCODE -ne 0 -or (Get-FileHash -LiteralPath $oldSetup).Hash -ne $baselineHash) {
    throw 'The published v1.0.2 baseline failed SHA-256 verification.'
}

function Install-Setup([string]$Installer, [string]$Scenario) {
    $logFile = Join-Path $env:RUNNER_TEMP "pacs-perde-$Scenario-setup.log"
    Write-Output "Installing $Scenario."
    $result = Start-Process -FilePath $Installer -ArgumentList '/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART','/NOAUTOCUDA',"/LOG=`"$logFile`"" -PassThru -WindowStyle Hidden
    if (-not $result.WaitForExit(210000) -or $result.ExitCode -ne 0) {
        sc.exe queryex $serviceName | Write-Output
        if (Test-Path -LiteralPath $logFile) { Get-Content -LiteralPath $logFile -Tail 45 }
        throw "Setup did not finish successfully during $Scenario."
    }
    (Get-Service -Name $serviceName).WaitForStatus('Running', [TimeSpan]::FromSeconds(30))
    if (Select-String -LiteralPath $logFile -SimpleMatch 'Recovering the stalled PACS Perde service instance' -Quiet) {
        Write-Output 'Setup recovered a stalled service wrapper.'
    }
}

function Confirm-Dashboard([int]$Port) {
    curl.exe --fail --silent --show-error --retry 35 --retry-connrefused --retry-delay 2 --retry-max-time 70 --max-time 5 "http://127.0.0.1:$Port/dashboard/" --output NUL
    if ($LASTEXITCODE -ne 0) { throw "Dashboard did not start on port $Port." }
}

Install-Setup $oldSetup 'baseline'
Confirm-Dashboard 8000

Write-Output 'Seeding settings and a synthetic job while the baseline service is running.'
$configPath = Join-Path $data 'config.json'
$config = Get-Content -LiteralPath $configPath -Raw | ConvertFrom-Json
$config.PORT = 18083
$config.COMPUTE_MODE = 'cpu'
$config.ORTHANC_URL = 'http://127.0.0.1:9'
$config | ConvertTo-Json | Set-Content -LiteralPath $configPath -Encoding utf8NoBOM
$configHash = (Get-FileHash -LiteralPath $configPath).Hash

$env:PACS_UPGRADE_DB = Join-Path $data 'pacs_perde.db'
@'
import os
import sqlite3

with sqlite3.connect(os.environ["PACS_UPGRADE_DB"]) as db:
    db.execute(
        """INSERT INTO mask_jobs (id, status, mode, profile, created_at, resource_type, resource_ids_json)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        ("synthetic-upgrade-job", "review_required", "review", "test-fast-deid", "2026-01-01T00:00:00", "study", "[]"),
    )
'@ | python -
if ($LASTEXITCODE -ne 0) { throw 'Could not insert the synthetic v1.0.2 history fixture.' }
$baselineJob = Invoke-RestMethod 'http://127.0.0.1:8000/pacs-perde/jobs/synthetic-upgrade-job' -TimeoutSec 5
if ($baselineJob.jobId -ne 'synthetic-upgrade-job' -or $baselineJob.status -ne 'review_required') {
    throw 'The baseline service could not read the synthetic fixture.'
}

Install-Setup $newSetup 'upgrade'
Confirm-Dashboard 18083
if (Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue) {
    throw 'The baseline backend still listens after the upgrade.'
}
if ((Get-FileHash -LiteralPath $configPath).Hash -ne $configHash) {
    throw 'Setup modified the existing configuration.'
}
$serviceApp = (Get-ItemProperty -LiteralPath "HKLM:\SYSTEM\CurrentControlSet\Services\$serviceName\Parameters" -Name Application).Application
$version = [Diagnostics.FileVersionInfo]::GetVersionInfo($newSetup).ProductVersion.Trim()
if (-not $serviceApp.EndsWith("\cpu\v$version\pacs_perde_backend.exe", [StringComparison]::OrdinalIgnoreCase)) {
    throw 'The service did not switch to the requested version.'
}
$job = Invoke-RestMethod 'http://127.0.0.1:18083/pacs-perde/jobs/synthetic-upgrade-job' -TimeoutSec 5
if ($job.jobId -ne 'synthetic-upgrade-job' -or $job.status -ne 'review_required') {
    throw 'The original synthetic job was not available after upgrading.'
}
$os = Get-CimInstance Win32_OperatingSystem
Write-Output "Upgrade v1.0.2 -> v$version passed on $($os.Caption) build $($os.BuildNumber). Existing config, dashboard port, and synthetic job are preserved."
