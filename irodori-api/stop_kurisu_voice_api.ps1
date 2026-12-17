$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
$pidPath = Join-Path $root "logs\kurisu_voice_api\server.pid"
if (Test-Path -LiteralPath $pidPath) {
    $apiPid = 0
    if ([int]::TryParse((Get-Content -LiteralPath $pidPath -Raw).Trim(), [ref]$apiPid)) {
        $process = Get-CimInstance Win32_Process -Filter "ProcessId = $apiPid" -ErrorAction SilentlyContinue
        if ($null -ne $process -and ([string]$process.CommandLine).IndexOf((Join-Path $root 'kurisu_voice_api.py'),[StringComparison]::OrdinalIgnoreCase) -ge 0 -and $process.Name -in @('python.exe','pythonw.exe')) {
            Stop-Process -Id $apiPid -Force -ErrorAction SilentlyContinue
        }
    }
    Remove-Item -LiteralPath $pidPath -Force -ErrorAction SilentlyContinue
}
$runtimeConfigPath = Join-Path $root "config\runtime.json"
$backendStopScript = "stop_audiocpp_irodori.ps1"
$stopBackendWithApi = $false
if (Test-Path -LiteralPath $runtimeConfigPath) {
    $runtimeConfig = Get-Content -LiteralPath $runtimeConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($runtimeConfig.backend_stop_script) {
        $backendStopScript = [string]$runtimeConfig.backend_stop_script
    }
    if ($null -ne $runtimeConfig.stop_backend_with_api) {
        $stopBackendWithApi = [bool]$runtimeConfig.stop_backend_with_api
    }
}
$backendStopPath = if ([IO.Path]::IsPathRooted($backendStopScript)) {
    $backendStopScript
} else {
    Join-Path $root $backendStopScript
}
if ($stopBackendWithApi) {
    if (Test-Path -LiteralPath $backendStopPath) {
        & $backendStopPath
    }
    $v5StopScript = if ($runtimeConfig -and $runtimeConfig.v5_sref_stop_script) { [string]$runtimeConfig.v5_sref_stop_script } else { "stop_speech_v5_sref.ps1" }
    $v5StopPath = if ([IO.Path]::IsPathRooted($v5StopScript)) { $v5StopScript } else { Join-Path $root $v5StopScript }
    if (Test-Path -LiteralPath $v5StopPath) {
        & $v5StopPath
    }
    $pddStopScript = if ($runtimeConfig -and $runtimeConfig.v5_pdd_stop_script) { [string]$runtimeConfig.v5_pdd_stop_script } else { "stop_speech_v5_pdd.ps1" }
    $pddStopPath = if ([IO.Path]::IsPathRooted($pddStopScript)) { $pddStopScript } else { Join-Path $root $pddStopScript }
    if (Test-Path -LiteralPath $pddStopPath) {
        & $pddStopPath
    }
}

