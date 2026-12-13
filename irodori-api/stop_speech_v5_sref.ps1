$ErrorActionPreference = "Stop"

$root = $PSScriptRoot
$runtimeConfigPath = Join-Path $root "config\runtime.json"
$runtimeConfig = @{}
if (Test-Path -LiteralPath $runtimeConfigPath) {
    $runtimeConfig = Get-Content -LiteralPath $runtimeConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json
}

function Resolve-Configured([string]$value, [string]$fallback) {
    $selected = if ([string]::IsNullOrWhiteSpace($value)) { $fallback } else { $value }
    if ([IO.Path]::IsPathRooted($selected)) { return [IO.Path]::GetFullPath($selected) }
    return [IO.Path]::GetFullPath((Join-Path $root $selected))
}

$exe = Resolve-Configured $runtimeConfig.v5_sref_executable "speech-cpp\bin\speech.exe"
$port = if ($null -ne $runtimeConfig.v5_sref_port) { [int]$runtimeConfig.v5_sref_port } else { 18092 }
$runtimeDir = Join-Path $root "logs\speech_v5_sref"
$pidPath = Join-Path $runtimeDir "server.pid"

function Stop-IfOwnedSpeech([object]$process) {
    if ($null -eq $process -or [string]::IsNullOrWhiteSpace($process.ExecutablePath)) { return $false }
    try {
        $actual = [IO.Path]::GetFullPath($process.ExecutablePath)
        $line = [string]$process.CommandLine
        if ($actual -eq $exe -and ($line -match "(?:^|\s)--port\s+$port(?:\s|$)")) {
            Stop-Process -Id $process.ProcessId -Force -ErrorAction SilentlyContinue
            Write-Host "[speech.cpp] v5-sref server stopped (pid=$($process.ProcessId), port=$port)."
            return $true
        }
    } catch {}
    return $false
}

$stoppedAny = $false
if (Test-Path -LiteralPath $pidPath) {
    $serverPid = 0
    if ([int]::TryParse((Get-Content -LiteralPath $pidPath -Raw).Trim(), [ref]$serverPid)) {
        $proc = Get-CimInstance Win32_Process -Filter "ProcessId = $serverPid" -ErrorAction SilentlyContinue
        if (Stop-IfOwnedSpeech $proc) { $stoppedAny = $true }
    }
    Remove-Item -LiteralPath $pidPath -Force -ErrorAction SilentlyContinue
}

# Sweep port owner in case pid file was absent or stale (only matches exact exe + port)
$connections = @(Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue | Where-Object { $_.OwningProcess -gt 0 })
foreach ($conn in $connections) {
    $proc = Get-CimInstance Win32_Process -Filter "ProcessId = $($conn.OwningProcess)" -ErrorAction SilentlyContinue
    if (Stop-IfOwnedSpeech $proc) { $stoppedAny = $true }
}

if ($stoppedAny) {
    $deadline = [DateTime]::UtcNow.AddSeconds(10)
    while ([DateTime]::UtcNow -lt $deadline) {
        $remaining = @(Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue | Where-Object { $_.OwningProcess -gt 0 })
        if (-not $remaining.Count) { break }
        Start-Sleep -Milliseconds 200
    }
} else {
    Write-Host "[speech.cpp] v5-sref server on port $port was not running."
}
