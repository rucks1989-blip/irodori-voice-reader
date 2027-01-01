param(
    [string]$Mode = ""
)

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

$pddConfigPath = Join-Path $root "config\config.v5_pdd.json"
$pddConfig = @{}
if (Test-Path -LiteralPath $pddConfigPath) {
    $pddConfig = Get-Content -LiteralPath $pddConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json
}

function Resolve-Configured([string]$value, [string]$fallback) {
    $selected = if ([string]::IsNullOrWhiteSpace($value)) { $fallback } else { $value }
    if ([IO.Path]::IsPathRooted($selected)) { return [IO.Path]::GetFullPath($selected) }
    return [IO.Path]::GetFullPath((Join-Path $root $selected))
}

$selectedMode = if (-not [string]::IsNullOrWhiteSpace($Mode)) {
    $Mode.Trim().ToLowerInvariant()
} elseif (-not [string]::IsNullOrWhiteSpace($env:IRODORI_BACKEND)) {
    $env:IRODORI_BACKEND.Trim().ToLowerInvariant()
} else {
    "v5_pdd4_gpu"
}
$selectedMode = $selectedMode -replace "-", "_"

switch ($selectedMode) {
    "v5_pdd4_gpu" {
        $model = Resolve-Configured $runtimeConfig.v5_pdd4_model "models\gguf\Irodori-TTS-1.3B-PDD-4step-v5-Q8_0.gguf"
        $port = if ($null -ne $runtimeConfig.v5_pdd4_gpu_port) { [int]$runtimeConfig.v5_pdd4_gpu_port } else { 18093 }
        $device = "gpu"
        $noWarmup = $false
    }
    "v5_pdd4_cpu" {
        $model = Resolve-Configured $runtimeConfig.v5_pdd4_model "models\gguf\Irodori-TTS-1.3B-PDD-4step-v5-Q8_0.gguf"
        $port = if ($null -ne $runtimeConfig.v5_pdd4_cpu_port) { [int]$runtimeConfig.v5_pdd4_cpu_port } else { 18094 }
        $device = "cpu"
        $noWarmup = $true
    }
    "v5_pdd2_gpu" {
        $model = Resolve-Configured $runtimeConfig.v5_pdd2_model "models\gguf\Irodori-TTS-1.3B-PDD-2step-v5-Q8_0.gguf"
        $port = if ($null -ne $runtimeConfig.v5_pdd2_gpu_port) { [int]$runtimeConfig.v5_pdd2_gpu_port } else { 18095 }
        $device = "gpu"
        $noWarmup = $false
    }
    "v5_pdd2_cpu" {
        $model = Resolve-Configured $runtimeConfig.v5_pdd2_model "models\gguf\Irodori-TTS-1.3B-PDD-2step-v5-Q8_0.gguf"
        $port = if ($null -ne $runtimeConfig.v5_pdd2_cpu_port) { [int]$runtimeConfig.v5_pdd2_cpu_port } else { 18096 }
        $device = "cpu"
        $noWarmup = $true
    }
    default {
        throw "未対応の PDD モードです: $selectedMode"
    }
}

$exe = Resolve-Configured $runtimeConfig.v5_pdd_executable "speech-cpp-v0.19.0\bin\speech.exe"
$irodoriCpuExe = Resolve-Configured $runtimeConfig.v5_pdd_cpu_executable "irodori-cpu\irodori-cpu.exe"
$irodoriCpuServer = Join-Path $root "irodori_cpu_server.py"
$venvPython = Join-Path $root ".venv\Scripts\python.exe"
$useIrodoriCpu = $false
if ($device -eq "cpu" -and (Test-Path -LiteralPath $irodoriCpuExe -PathType Leaf) -and (Test-Path -LiteralPath $irodoriCpuServer -PathType Leaf) -and (Test-Path -LiteralPath $venvPython -PathType Leaf)) {
    try {
        & $irodoriCpuExe --version *> $null
        if ($LASTEXITCODE -eq 0) {
            $useIrodoriCpu = $true
        }
    } catch {
        $useIrodoriCpu = $false
    }
}
$bindHost = if ([string]::IsNullOrWhiteSpace($runtimeConfig.v5_pdd_host)) { "127.0.0.1" } else { [string]$runtimeConfig.v5_pdd_host }
$defaultDecoder = if ($device -eq "cpu") { "w384-48k" } else { "w768-48k" }
$rawDecoder = if (-not [string]::IsNullOrWhiteSpace($runtimeConfig.v5_pdd_codec_decoder)) {
    [string]$runtimeConfig.v5_pdd_codec_decoder
} elseif (-not [string]::IsNullOrWhiteSpace($pddConfig.irodori_v5_pdd_codec_decoder)) {
    [string]$pddConfig.irodori_v5_pdd_codec_decoder
} else {
    "auto"
}
$rawDecoder = $rawDecoder.Trim()
$codecDecoder = if ([string]::IsNullOrWhiteSpace($rawDecoder) -or $rawDecoder.Equals("auto", [StringComparison]::OrdinalIgnoreCase)) {
    $defaultDecoder
} else {
    $rawDecoder
}
if ($codecDecoder -notin @("w384-48k", "w768-48k", "original")) {
    throw "未対応の codec_decoder です: $codecDecoder"
}

$healthUrl = "http://${bindHost}:${port}/health"
$runtimeDir = Join-Path $root ("logs\speech_v5_pdd\" + $selectedMode)
$pidPath = Join-Path $runtimeDir "server.pid"
New-Item -ItemType Directory -Force -Path $runtimeDir | Out-Null

if (-not (Test-Path -LiteralPath $model -PathType Leaf) -or (-not $useIrodoriCpu -and -not (Test-Path -LiteralPath $exe -PathType Leaf))) {
    throw "$selectedMode は未ダウンロード（未導入）です。セットアップから追加導入してください。"
}

# Exclusive 3-binary guard: stop v3 audio.cpp, v5-sref speech.exe (0.15.1), and other PDD ports
$v3StopScript = Resolve-Configured $runtimeConfig.backend_stop_script "stop_audio_cpp_shared.ps1"
$v3Port = if ($null -ne $runtimeConfig.audio_cpp_shared_port) { [int]$runtimeConfig.audio_cpp_shared_port } else { 18091 }
$v3Exe = Resolve-Configured $runtimeConfig.audio_cpp_shared_executable "audio-cpp\bin\audiocpp_server.exe"
$v3Config = Resolve-Configured $runtimeConfig.audio_cpp_shared_config "config\audio_cpp_server.shared.json"

if (Test-Path -LiteralPath $v3StopScript) {
    & $v3StopScript
}
$v5SrefStopScript = Resolve-Configured $runtimeConfig.v5_sref_stop_script "stop_speech_v5_sref.ps1"
if (Test-Path -LiteralPath $v5SrefStopScript) {
    & $v5SrefStopScript
}
$pddStopScript = Resolve-Configured $runtimeConfig.v5_pdd_stop_script "stop_speech_v5_pdd.ps1"
if (Test-Path -LiteralPath $pddStopScript) {
    & $pddStopScript -ExcludePort $port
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
        $actual = [IO.Path]::GetFullPath($process.ExecutablePath)
        if ($actual -eq $exe) { return $true }
        $line = [string]$process.CommandLine
        if (($actual -eq $venvPython -or $actual -match '(?i)\\python\.exe$') -and $line.IndexOf($irodoriCpuServer, [StringComparison]::OrdinalIgnoreCase) -ge 0) {
            return $true
        }
        return $false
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
        throw "Port $port responds but its $selectedMode process ownership cannot be verified."
    }
    Write-Host "[speech.cpp] $selectedMode server is already ready on port $port (pid=$($owner.ProcessId))."
    return
}

$resolvedDevice = $device
$resolvedDeviceKind = if ($device -eq "cpu") { "cpu" } else { "gpu" }
$resolvedDeviceName = if ($device -eq "cpu") { "CPU" } else { "" }

$process = $null
if ($useIrodoriCpu) {
    if (-not (Test-Path -LiteralPath $model -PathType Leaf)) {
        throw "$selectedMode は未ダウンロード（未導入）です。セットアップから追加導入してください。"
    }
    $cpuCacheDir = Join-Path $root "cache\irodori_cpu_voices"
    New-Item -ItemType Directory -Force -Path $cpuCacheDir | Out-Null
    $argList = @(
        ('"' + $irodoriCpuServer + '"'),
        "--exe", ('"' + $irodoriCpuExe + '"'),
        "--model", ('"' + $model + '"'),
        "--host", $bindHost,
        "--port", [string]$port,
        "--codec-decoder", $codecDecoder,
        "--cache-dir", ('"' + $cpuCacheDir + '"')
    )
    $launchExe = $venvPython
    $launchWorkDir = $root
    $engineTag = "irodori-cpu"
    $process = Start-Process `
        -FilePath $launchExe `
        -ArgumentList $argList `
        -WorkingDirectory $launchWorkDir `
        -RedirectStandardOutput (Join-Path $runtimeDir "stdout.log") `
        -RedirectStandardError (Join-Path $runtimeDir "stderr.log") `
        -WindowStyle Hidden `
        -PassThru
} else {
    if (-not (Test-Path -LiteralPath $exe -PathType Leaf) -or -not (Test-Path -LiteralPath $model -PathType Leaf)) {
        throw "$selectedMode は未ダウンロード（未導入）です。セットアップから追加導入してください。"
    }
    $launchExe = $exe
    $launchWorkDir = Split-Path $exe
    $engineTag = "speech.cpp"
    $hadShim = Test-Path Env:SHIM_MCCOMPAT
    $prevShim = if ($hadShim) { $env:SHIM_MCCOMPAT } else { $null }
    try {
        if ($device -eq "gpu") {
            $configuredGpuDevice = if ($runtimeConfig.PSObject.Properties['v5_pdd_gpu_device'] -and -not [string]::IsNullOrWhiteSpace([string]$runtimeConfig.v5_pdd_gpu_device)) {
                ([string]$runtimeConfig.v5_pdd_gpu_device).Trim()
            } else {
                "auto"
            }
            if (Get-Command Resolve-SpeechGpuDevice -ErrorAction SilentlyContinue) {
                if ((Test-ShouldUseHighPerfGpuShim $configuredGpuDevice) -and (-not $hadShim -or $prevShim -ieq '0x800000000')) {
                    $env:SHIM_MCCOMPAT = "0x800000001"
                }
                $gpuSel = Resolve-SpeechGpuDevice -SpeechExe $exe -ConfiguredDevice $configuredGpuDevice -FallbackDevice "gpu"
                $resolvedDevice = $gpuSel.Device
                $resolvedDeviceKind = $gpuSel.Kind
                $resolvedDeviceName = $gpuSel.AdapterName
            }
        }
        $argList = @(
            "serve",
            ('"' + $model + '"'),
            "--host", $bindHost,
            "--port", [string]$port,
            "--device", $resolvedDevice
        )
        if ($noWarmup) {
            $argList += "--no-warmup"
        }
        $argList += @("--codec-decoder", $codecDecoder)
        $process = Start-Process `
            -FilePath $launchExe `
            -ArgumentList $argList `
            -WorkingDirectory $launchWorkDir `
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
}
[void]$process.Handle
Set-Content -LiteralPath $pidPath -Value $process.Id -Encoding ASCII
try {
    $identity = Get-CimInstance Win32_Process -Filter "ProcessId = $($process.Id)" -ErrorAction Stop
    $record = @{
        pid = $process.Id
        createdUtc = $identity.CreationDate.ToUniversalTime().ToString('o')
        executable = $launchExe
        engine = $engineTag
        model = $model
        port = $port
        mode = $selectedMode
        device = $resolvedDevice
        deviceKind = $resolvedDeviceKind
        deviceName = $resolvedDeviceName
        codecDecoder = $codecDecoder
    }
    [IO.File]::WriteAllText((Join-Path $runtimeDir "server.owner.json"), ($record | ConvertTo-Json), (New-Object Text.UTF8Encoding($false)))
} catch {}

$deviceLabel = if ([string]::IsNullOrWhiteSpace($resolvedDeviceName)) { $resolvedDevice } else { "$resolvedDevice [$resolvedDeviceName]" }
$deadline = [DateTime]::UtcNow.AddSeconds(120)
while ([DateTime]::UtcNow -lt $deadline) {
    if (Test-SpeechServer) {
        Write-Host "[$engineTag] $selectedMode server is ready (port=$port, device=$deviceLabel, decoder=$codecDecoder, model=$(Split-Path $model -Leaf), pid=$($process.Id))."
        return
    }
    if ($process.HasExited) {
        throw "$selectedMode server exited before ready (exit=$($process.ExitCode)). log: $(Join-Path $runtimeDir 'stderr.log')"
    }
    Start-Sleep -Milliseconds 300
}
throw "$selectedMode server startup timed out (120s). log: $(Join-Path $runtimeDir 'stderr.log')"
