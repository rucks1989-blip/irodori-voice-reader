$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

$root = $PSScriptRoot
$gpuHelper = Join-Path $root "resolve_speech_gpu.ps1"
if (Test-Path -LiteralPath $gpuHelper -PathType Leaf) {
    . $gpuHelper
}
$bundleTemp = Join-Path $root "cache\temp"
New-Item -ItemType Directory -Force -Path $bundleTemp | Out-Null
$env:TEMP = $bundleTemp
$env:TMP = $bundleTemp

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
$model = Resolve-Configured $runtimeConfig.v5_sref_model "models\gguf\Irodori-TTS-1.3B-sref-v5-Q8_0.gguf"
$bindHost = if ([string]::IsNullOrWhiteSpace($runtimeConfig.v5_sref_host)) { "127.0.0.1" } else { [string]$runtimeConfig.v5_sref_host }
$port = if ($null -ne $runtimeConfig.v5_sref_port) { [int]$runtimeConfig.v5_sref_port } else { 18092 }
$device = if ([string]::IsNullOrWhiteSpace($runtimeConfig.v5_sref_device)) { "auto" } else { [string]$runtimeConfig.v5_sref_device }
$healthUrl = "http://${bindHost}:${port}/health"
$runtimeDir = Join-Path $root "logs\speech_v5_sref"
$pidPath = Join-Path $runtimeDir "server.pid"
New-Item -ItemType Directory -Force -Path $runtimeDir | Out-Null

if (-not (Test-Path -LiteralPath $exe -PathType Leaf) -or -not (Test-Path -LiteralPath $model -PathType Leaf)) {
    throw "v5-sref は未ダウンロード（未導入）です。セットアップから追加導入してください。"
}

# Exclusive 3-binary VRAM guard: stop v3 audio.cpp and v5-pdd speech.exe before starting v5-sref
$v3StopScript = Resolve-Configured $runtimeConfig.backend_stop_script "stop_audio_cpp_shared.ps1"
$v3Port = if ($null -ne $runtimeConfig.audio_cpp_shared_port) { [int]$runtimeConfig.audio_cpp_shared_port } else { 18091 }
$v3Exe = Resolve-Configured $runtimeConfig.audio_cpp_shared_executable "audio-cpp\bin\audiocpp_server.exe"
$v3Config = Resolve-Configured $runtimeConfig.audio_cpp_shared_config "config\audio_cpp_server.shared.json"

if (Test-Path -LiteralPath $v3StopScript) {
    & $v3StopScript
}
$pddStopScript = Resolve-Configured $runtimeConfig.v5_pdd_stop_script "stop_speech_v5_pdd.ps1"
if (Test-Path -LiteralPath $pddStopScript) {
    & $pddStopScript
}
$v3Deadline = [DateTime]::UtcNow.AddSeconds(12)
while ([DateTime]::UtcNow -lt $v3Deadline) {
    $v3Conn = @(Get-NetTCPConnection -LocalPort $v3Port -State Listen -ErrorAction SilentlyContinue | Where-Object { $_.OwningProcess -gt 0 })
    if (-not $v3Conn.Count) { break }
    foreach ($conn in $v3Conn) {
        $proc = Get-CimInstance Win32_Process -Filter "ProcessId = $($conn.OwningProcess)" -ErrorAction SilentlyContinue
        if ($null -ne $proc -and $proc.ExecutablePath -and ([IO.Path]::GetFullPath($proc.ExecutablePath) -eq $v3Exe) -and ([string]$proc.CommandLine).IndexOf($v3Config, [StringComparison]::OrdinalIgnoreCase) -ge 0) {
            Stop-Process -Id $proc.ProcessId -Force -ErrorAction SilentlyContinue
        }
    }
    Start-Sleep -Milliseconds 250
}
Start-Sleep -Milliseconds 500

function Test-SameSpeechExe([object]$process) {
    if ($null -eq $process -or [string]::IsNullOrWhiteSpace($process.ExecutablePath)) { return $false }
    try {
        return ([IO.Path]::GetFullPath($process.ExecutablePath) -eq $exe)
    } catch {
        return $false
    }
}

function Test-SamePortArg([object]$process) {
    $line = [string]$process.CommandLine
    return ($line -match "(?:^|\s)--port\s+$port(?:\s|$)")
}

function Get-PortOwner {
    $connections = @(Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue | Where-Object { $_.OwningProcess -gt 0 })
    foreach ($connection in $connections) {
        $candidate = Get-CimInstance Win32_Process -Filter "ProcessId = $($connection.OwningProcess)" -ErrorAction SilentlyContinue
        if ($candidate) { return $candidate }
    }
    $ownerPath = Join-Path $runtimeDir "server.owner.json"
    if (Test-Path -LiteralPath $ownerPath) {
        try {
            $record = Get-Content -LiteralPath $ownerPath -Raw -Encoding UTF8 | ConvertFrom-Json
            $candidate = Get-CimInstance Win32_Process -Filter "ProcessId = $($record.pid)" -ErrorAction SilentlyContinue
            if ($candidate -and (Test-SameSpeechExe $candidate) -and (Test-SamePortArg $candidate)) {
                return $candidate
            }
        } catch {}
    }
    return $null
}

function Test-SpeechServer {
    try {
        $health = Invoke-RestMethod -Uri $healthUrl -TimeoutSec 2
        return ($null -ne $health)
    } catch {
        return $false
    }
}

$initialOwner = Get-PortOwner
if ($null -ne $initialOwner -and (-not (Test-SameSpeechExe $initialOwner) -or -not (Test-SamePortArg $initialOwner))) {
    throw "Port $port is in use by another process (pid=$($initialOwner.ProcessId), $($initialOwner.ExecutablePath))."
}

if (Test-SpeechServer) {
    $owner = Get-PortOwner
    if ($null -eq $owner) {
        throw "Port $port responds but its v5-sref process ownership cannot be verified."
    }
    Write-Host "[speech.cpp] v5-sref server is already ready on port $port (pid=$($owner.ProcessId))."
    return
}

if (-not (Test-Path -LiteralPath $exe -PathType Leaf) -or -not (Test-Path -LiteralPath $model -PathType Leaf)) {
    throw "v5-sref は未ダウンロード（未導入）です。セットアップから追加導入してください。"
}

$configuredDevice = if ([string]::IsNullOrWhiteSpace($runtimeConfig.v5_sref_device)) { "auto" } else { ([string]$runtimeConfig.v5_sref_device).Trim() }
$resolvedDevice = $configuredDevice
$resolvedDeviceKind = ""
$resolvedDeviceName = ""
$hadShim = Test-Path Env:SHIM_MCCOMPAT
$prevShim = if ($hadShim) { $env:SHIM_MCCOMPAT } else { $null }
try {
    if (Get-Command Resolve-SpeechGpuDevice -ErrorAction SilentlyContinue) {
        if ((Test-ShouldUseHighPerfGpuShim $configuredDevice) -and (-not $hadShim -or $prevShim -ieq '0x800000000')) {
            $env:SHIM_MCCOMPAT = "0x800000001"
        }
        $gpuSel = Resolve-SpeechGpuDevice -SpeechExe $exe -ConfiguredDevice $configuredDevice -FallbackDevice "auto"
        $resolvedDevice = $gpuSel.Device
        $resolvedDeviceKind = $gpuSel.Kind
        $resolvedDeviceName = $gpuSel.AdapterName
    }
    $argList = @(
        "serve",
        ('"' + $model + '"'),
        "--host", $bindHost,
        "--port", [string]$port
    )
    if ($resolvedDevice -and $resolvedDevice -ne "auto") {
        $argList += @("--device", $resolvedDevice)
    }

    $process = Start-Process `
        -FilePath $exe `
        -ArgumentList $argList `
        -WorkingDirectory (Split-Path $exe) `
        -RedirectStandardOutput (Join-Path $runtimeDir "stdout.log") `
        -RedirectStandardError (Join-Path $runtimeDir "stderr.log") `
        -WindowStyle Hidden `
        -PassThru
} finally {
    if ($hadShim) {
        $env:SHIM_MCCOMPAT = $prevShim
    } else {
        Remove-Item Env:SHIM_MCCOMPAT -ErrorAction SilentlyContinue
    }
}
[void]$process.Handle
Set-Content -LiteralPath $pidPath -Value $process.Id -Encoding ASCII
try {
    $identity = Get-CimInstance Win32_Process -Filter "ProcessId = $($process.Id)" -ErrorAction Stop
    $record = @{
        pid = $process.Id
        createdUtc = $identity.CreationDate.ToUniversalTime().ToString('o')
        executable = $exe
        model = $model
        port = $port
        device = $resolvedDevice
        deviceKind = $resolvedDeviceKind
        deviceName = $resolvedDeviceName
    }
    [IO.File]::WriteAllText((Join-Path $runtimeDir "server.owner.json"), ($record | ConvertTo-Json), (New-Object Text.UTF8Encoding($false)))
} catch {}

$deviceLabel = if ([string]::IsNullOrWhiteSpace($resolvedDeviceName)) { $resolvedDevice } else { "$resolvedDevice [$resolvedDeviceName]" }
$deadline = [DateTime]::UtcNow.AddSeconds(120)
while ([DateTime]::UtcNow -lt $deadline) {
    if (Test-SpeechServer) {
        Write-Host "[speech.cpp] v5-sref server is ready (port=$port, device=$deviceLabel, model=$(Split-Path $model -Leaf), pid=$($process.Id))."
        return
    }
    if ($process.HasExited) {
        throw "v5-sref server exited before ready (exit=$($process.ExitCode)). log: $(Join-Path $runtimeDir 'stderr.log')"
    }
    Start-Sleep -Milliseconds 300
}
throw "v5-sref server startup timed out (120s). log: $(Join-Path $runtimeDir 'stderr.log')"
