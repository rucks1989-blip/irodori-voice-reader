# Helper for selecting a discrete GPU over an integrated GPU when launching
# Vulkan-based speech.cpp binaries on dual-GPU Windows systems.

function Test-ShouldUseHighPerfGpuShim {
    param(
        [string]$ConfiguredDevice = "auto"
    )
    $trimmed = if ($null -eq $ConfiguredDevice) { "" } else { $ConfiguredDevice.Trim() }
    if ([string]::IsNullOrWhiteSpace($trimmed)) { return $true }
    return ($trimmed.Equals("auto", [StringComparison]::OrdinalIgnoreCase) -or $trimmed.Equals("gpu", [StringComparison]::OrdinalIgnoreCase))
}

function Parse-SpeechDeviceLines {
    param(
        [string[]]$Lines = @()
    )
    $results = @()
    $index = 0
    foreach ($line in @($Lines)) {
        if ($null -eq $line) { continue }
        $text = [string]$line
        $match = [regex]::Match($text, '^\s*(?<name>\S+)\s+(?<kind>gpu|igpu|cpu)\s+(?<desc>.+?)\s*$', [Text.RegularExpressions.RegexOptions]::IgnoreCase)
        if (-not $match.Success) { continue }
        $name = $match.Groups['name'].Value.Trim()
        $kind = $match.Groups['kind'].Value.Trim().ToLowerInvariant()
        $desc = $match.Groups['desc'].Value.Trim()
        $adapterName = ($desc -split ',')[0].Trim()
        if ([string]::IsNullOrWhiteSpace($adapterName)) {
            $adapterName = $desc
        }
        $vramGb = 0.0
        $vramMatch = [regex]::Match($desc, ',\s*([0-9]+(?:\.[0-9]+)?)\s*(GB|GiB|MB|MiB)\b', [Text.RegularExpressions.RegexOptions]::IgnoreCase)
        if ($vramMatch.Success) {
            try {
                $amount = [double]::Parse($vramMatch.Groups[1].Value, [Globalization.CultureInfo]::InvariantCulture)
                $unit = $vramMatch.Groups[2].Value.ToLowerInvariant()
                if ($unit -eq 'mb' -or $unit -eq 'mib') {
                    $vramGb = $amount / 1024.0
                } else {
                    $vramGb = $amount
                }
            } catch {
                $vramGb = 0.0
            }
        }
        $results += [pscustomobject]@{
            Name = $name
            Kind = $kind
            AdapterName = $adapterName
            Description = $desc
            VramGb = $vramGb
            Index = $index
        }
        $index++
    }
    return $results
}

function Resolve-SpeechGpuDevice {
    param(
        [string]$SpeechExe = "",
        [string]$ConfiguredDevice = "auto",
        [string]$FallbackDevice = "gpu",
        [string[]]$DevicesOutput = $null
    )
    $trimmed = if ($null -eq $ConfiguredDevice) { "" } else { $ConfiguredDevice.Trim() }
    if (-not (Test-ShouldUseHighPerfGpuShim $trimmed)) {
        $isCpu = $trimmed.Equals("cpu", [StringComparison]::OrdinalIgnoreCase)
        return [pscustomobject]@{
            Device = $trimmed
            Kind = $(if ($isCpu) { "cpu" } else { "" })
            AdapterName = $(if ($isCpu) { "CPU" } else { "" })
            Explicit = $true
            Candidates = @()
        }
    }

    $rawLines = @()
    if ($null -ne $DevicesOutput) {
        $rawLines = @($DevicesOutput)
    } elseif (-not [string]::IsNullOrWhiteSpace($SpeechExe) -and (Test-Path -LiteralPath $SpeechExe -PathType Leaf)) {
        $prevEap = $ErrorActionPreference
        try {
            $ErrorActionPreference = "Continue"
            $global:LASTEXITCODE = 0
            $probe = @(& $SpeechExe devices 2>$null | ForEach-Object { [string]$_ })
            if ($null -eq $LASTEXITCODE -or $LASTEXITCODE -eq 0) {
                $rawLines = $probe
            }
        } catch {
            $rawLines = @()
        } finally {
            $ErrorActionPreference = $prevEap
        }
    }

    $parsed = @(Parse-SpeechDeviceLines -Lines $rawLines)
    $gpuCandidates = @($parsed | Where-Object { $_.Kind -in @("gpu", "igpu") })
    if ($gpuCandidates.Count -eq 0) {
        return [pscustomobject]@{
            Device = $FallbackDevice
            Kind = ""
            AdapterName = ""
            Explicit = $false
            Candidates = $parsed
        }
    }

    $swRegex = '(?i)Microsoft Basic Render|llvmpipe|lavapipe|SwiftShader|WARP|Virtual'
    $igpuNameRegex = '(?i)\bIntel\b.*\b(UHD|HD|Iris)\b|\bIntel\(R\)\s+Graphics\b|\bAMD\s+Radeon\(TM\)\s+Graphics$'
    $preferredVendorRegex = '(?i)NVIDIA|GeForce|RTX|GTX|Quadro|Tesla|AMD|Radeon'

    $hwGpus = @($gpuCandidates | Where-Object { $_.AdapterName -notmatch $swRegex })
    if ($hwGpus.Count -eq 0) {
        $hwGpus = $gpuCandidates
    }

    $tier1 = @($hwGpus | Where-Object { $_.Kind -eq 'gpu' -and $_.AdapterName -notmatch $igpuNameRegex })
    if ($tier1.Count -gt 0) {
        $chosen = $tier1 | Sort-Object `
            @{ Expression = { if ($_.AdapterName -match $preferredVendorRegex) { 0 } else { 1 } }; Ascending = $true }, `
            @{ Expression = { $_.VramGb }; Descending = $true }, `
            @{ Expression = { $_.Index }; Ascending = $true } | Select-Object -First 1
        return [pscustomobject]@{
            Device = $chosen.Name
            Kind = $chosen.Kind
            AdapterName = $chosen.AdapterName
            Explicit = $false
            Candidates = $parsed
        }
    }

    $tier2 = @($hwGpus | Where-Object { $_.Kind -eq 'gpu' })
    if ($tier2.Count -gt 0) {
        $chosen = $tier2 | Sort-Object `
            @{ Expression = { $_.VramGb }; Descending = $true }, `
            @{ Expression = { $_.Index }; Ascending = $true } | Select-Object -First 1
        return [pscustomobject]@{
            Device = $chosen.Name
            Kind = $chosen.Kind
            AdapterName = $chosen.AdapterName
            Explicit = $false
            Candidates = $parsed
        }
    }

    $tier3 = @($hwGpus | Where-Object { $_.Kind -eq 'igpu' })
    if ($tier3.Count -gt 0) {
        $chosen = $tier3 | Select-Object -First 1
        return [pscustomobject]@{
            Device = $chosen.Name
            Kind = $chosen.Kind
            AdapterName = $chosen.AdapterName
            Explicit = $false
            Candidates = $parsed
        }
    }

    return [pscustomobject]@{
        Device = $FallbackDevice
        Kind = ""
        AdapterName = ""
        Explicit = $false
        Candidates = $parsed
    }
}
