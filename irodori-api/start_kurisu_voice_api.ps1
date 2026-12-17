param(
    [string]$Backend = ""
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$root = $PSScriptRoot
$bundleTemp = Join-Path $root "cache\temp"
New-Item -ItemType Directory -Force -Path $bundleTemp | Out-Null
$env:TEMP = $bundleTemp
$env:TMP = $bundleTemp
$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $python)) {
    $python = "python"
}
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"

$runtimeConfigPath = Join-Path $root "config\runtime.json"
$backendStartScript = "start_audiocpp_irodori.ps1"
$v5StartScript = "start_speech_v5_sref.ps1"
$pddStartScript = "start_speech_v5_pdd.ps1"
if (Test-Path -LiteralPath $runtimeConfigPath) {
    $runtimeConfig = Get-Content -LiteralPath $runtimeConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($runtimeConfig.backend_start_script) {
        $backendStartScript = [string]$runtimeConfig.backend_start_script
    }
    if ($runtimeConfig.v5_sref_start_script) {
        $v5StartScript = [string]$runtimeConfig.v5_sref_start_script
    }
    if ($runtimeConfig.v5_pdd_start_script) {
        $pddStartScript = [string]$runtimeConfig.v5_pdd_start_script
    }
}
$selectedBackend = if (-not [string]::IsNullOrWhiteSpace($Backend)) {
    $Backend.Trim().ToLowerInvariant()
} elseif (-not [string]::IsNullOrWhiteSpace($env:IRODORI_BACKEND)) {
    $env:IRODORI_BACKEND.Trim().ToLowerInvariant()
} else {
    "v3"
}
$selectedBackend = $selectedBackend -replace "-", "_"
$pddBackends = @("v5_pdd4_gpu", "v5_pdd4_cpu", "v5_pdd2_gpu", "v5_pdd2_cpu")
$chosenScript = if ($selectedBackend -in $pddBackends) {
    $pddStartScript
} elseif ($selectedBackend -in @("v5_sref", "v5_sref_stable")) {
    $v5StartScript
} else {
    $backendStartScript
}
$backendStartPath = if ([IO.Path]::IsPathRooted($chosenScript)) {
    $chosenScript
} else {
    Join-Path $root $chosenScript
}
if (-not (Test-Path -LiteralPath $backendStartPath)) {
    throw "TTS backend start script not found: $backendStartPath"
}
if ($selectedBackend -in $pddBackends) {
    & $backendStartPath -Mode $selectedBackend
} else {
    & $backendStartPath
}
$apiPort=8765
$apiSettings=Join-Path $root 'config\api.json'
if(Test-Path $apiSettings){$apiPort=[int](Get-Content $apiSettings -Raw -Encoding UTF8 | ConvertFrom-Json).port}
$healthEngine = if ($selectedBackend -in $pddBackends) {
    $selectedBackend
} elseif ($selectedBackend -in @("v5_sref", "v5_sref_stable")) {
    "v5_sref"
} else {
    "standard"
}
$health = "http://127.0.0.1:$apiPort/health?engine=$healthEngine"
$existingConnection=Get-NetTCPConnection -LocalPort $apiPort -ErrorAction SilentlyContinue | Where-Object {$_.OwningProcess -gt 0} | Select-Object -First 1
if($existingConnection){
    $owner=Get-CimInstance Win32_Process -Filter "ProcessId = $($existingConnection.OwningProcess)" -ErrorAction SilentlyContinue
    $expectedScript=Join-Path $root 'kurisu_voice_api.py'
    if(-not $owner -or ([string]$owner.CommandLine).IndexOf($expectedScript,[StringComparison]::OrdinalIgnoreCase) -lt 0){throw "Port $apiPort belongs to another environment. It will not be reused or stopped."}
}
try {
    $ready = Invoke-RestMethod -Uri $health -TimeoutSec 2
    if ($ready.status -eq "ok") {
        Write-Host "[Kurisu Voice API] mode=unified port=$apiPort model=$($ready.model) reference=wav,speaker_embedding device=$($ready.device) (already ready)"
        return
    }
} catch {}

$logDir = Join-Path $root "logs\kurisu_voice_api"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$process = Start-Process `
    -FilePath $python `
    -ArgumentList @('"' + (Join-Path $root "kurisu_voice_api.py") + '"') `
    -WorkingDirectory $root `
    -RedirectStandardOutput (Join-Path $logDir "stdout.log") `
    -RedirectStandardError (Join-Path $logDir "stderr.log") `
    -WindowStyle Hidden `
    -PassThru
$pidPath = Join-Path $logDir "server.pid"
Set-Content -LiteralPath $pidPath -Value $process.Id -Encoding ASCII
$deadline = [DateTime]::UtcNow.AddSeconds(20)
while ([DateTime]::UtcNow -lt $deadline) {
    if ($process.HasExited) {
        throw "Kurisu Voice API exited during startup (exit=$($process.ExitCode))."
    }
    try {
        $ready = Invoke-RestMethod -Uri $health -TimeoutSec 3
        if ($ready.status -eq "ok") {
            Write-Host "[Kurisu Voice API] mode=unified port=$apiPort model=$($ready.model) reference=wav,speaker_embedding device=$($ready.device) pid=$($process.Id)"
            return
        }
    } catch {}
    Start-Sleep -Milliseconds 300
}
Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue
Remove-Item -LiteralPath $pidPath -Force -ErrorAction SilentlyContinue
throw "Kurisu Voice API startup timed out."
