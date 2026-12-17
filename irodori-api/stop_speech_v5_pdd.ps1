param(
    [int]$ExcludePort = 0
)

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

$exe = Resolve-Configured $runtimeConfig.v5_pdd_executable "speech-cpp-v0.19.0\bin\speech.exe"
$modeMap = @(
    @{ Mode = "v5_pdd4_gpu"; Port = if ($null -ne $runtimeConfig.v5_pdd4_gpu_port) { [int]$runtimeConfig.v5_pdd4_gpu_port } else { 18093 } },
    @{ Mode = "v5_pdd4_cpu"; Port = if ($null -ne $runtimeConfig.v5_pdd4_cpu_port) { [int]$runtimeConfig.v5_pdd4_cpu_port } else { 18094 } },
    @{ Mode = "v5_pdd2_gpu"; Port = if ($null -ne $runtimeConfig.v5_pdd2_gpu_port) { [int]$runtimeConfig.v5_pdd2_gpu_port } else { 18095 } },
    @{ Mode = "v5_pdd2_cpu"; Port = if ($null -ne $runtimeConfig.v5_pdd2_cpu_port) { [int]$runtimeConfig.v5_pdd2_cpu_port } else { 18096 } }
)
$targetModes = @($modeMap | Where-Object { $_.Port -ne $ExcludePort })
$targetPorts = @($targetModes | ForEach-Object { $_.Port })

function Stop-IfOwnedSpeech([object]$process, [int[]]$ports) {
    if ($null -eq $process -or [string]::IsNullOrWhiteSpace($process.ExecutablePath)) { return $false }
    try {
        $actual = [IO.Path]::GetFullPath($process.ExecutablePath)
        if ($actual -ne $exe) { return $false }
        $line = [string]$process.CommandLine
        foreach ($p in $ports) {
            if ($line -match "(?:^|\s)--port\s+$p(?:\s|$)") {
                Stop-Process -Id $process.ProcessId -Force -ErrorAction SilentlyContinue
                Write-Host "[speech.cpp] v5-pdd server stopped (pid=$($process.ProcessId), port=$p)."
                return $true
            }
        }
    } catch {}
    return $false
}

$stoppedAny = $false
foreach ($entry in $targetModes) {
    $pidPath = Join-Path (Join-Path $root ("logs\speech_v5_pdd\" + $entry.Mode)) "server.pid"
    if (Test-Path -LiteralPath $pidPath) {
        $serverPid = 0
        if ([int]::TryParse((Get-Content -LiteralPath $pidPath -Raw).Trim(), [ref]$serverPid)) {
            $proc = Get-CimInstance Win32_Process -Filter "ProcessId = $serverPid" -ErrorAction SilentlyContinue
            if (Stop-IfOwnedSpeech $proc $targetPorts) { $stoppedAny = $true }
        }
        Remove-Item -LiteralPath $pidPath -Force -ErrorAction SilentlyContinue
    }
}

foreach ($p in $targetPorts) {
    $connections = @(Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction SilentlyContinue | Where-Object { $_.OwningProcess -gt 0 })
    foreach ($conn in $connections) {
        $proc = Get-CimInstance Win32_Process -Filter "ProcessId = $($conn.OwningProcess)" -ErrorAction SilentlyContinue
        if (Stop-IfOwnedSpeech $proc $targetPorts) { $stoppedAny = $true }
    }
}

if ($stoppedAny) {
    $deadline = [DateTime]::UtcNow.AddSeconds(10)
    while ([DateTime]::UtcNow -lt $deadline) {
        $anyAlive = $false
        foreach ($p in $targetPorts) {
            $remaining = @(Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction SilentlyContinue | Where-Object { $_.OwningProcess -gt 0 })
            if ($remaining.Count) { $anyAlive = $true; break }
        }
        if (-not $anyAlive) { break }
        Start-Sleep -Milliseconds 200
    }
} else {
    Write-Host "[speech.cpp] v5-pdd servers were not running."
}
