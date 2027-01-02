[CmdletBinding()]
param([string]$InstallRoot='',[switch]$CheckOnly,[ValidateSet('auto','cpu','cuda')][string]$Backend='auto',[switch]$NewEnvironment,[ValidateSet('prompt','chrome','firefox','both')][string]$Browsers='prompt',[switch]$Unattended,[string]$ModelPath='',[string]$ReferenceWav='',[switch]$NoOpenGuide,[string]$BackendDirectory='', [ValidateSet('prompt','skip','prebuilt','build')][string]$StableMode='prompt',[string]$StableBackendDirectory='', [ValidateSet('prompt','skip','pdd4','pdd2','both')][string]$PddMode='prompt',[string]$Pdd4ModelPath='',[string]$Pdd2ModelPath='', [ValidateSet('prompt','skip','install')][string]$SrefMode='prompt',[string]$SrefModelPath='', [string]$SessionDirectory='', [switch]$Repair)
. (Join-Path $PSScriptRoot 'common.ps1')
. (Join-Path $PSScriptRoot 'install-files.ps1')
. (Join-Path $PSScriptRoot 'browser-setup.ps1')
. (Join-Path $PSScriptRoot 'stable-addon.ps1')
$SourceRoot=Split-Path -Parent $PSScriptRoot
$manifest=Get-Content (Join-Path $SourceRoot 'distribution.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$InstallRootExplicit=$PSBoundParameters.ContainsKey('InstallRoot')
if(-not $InstallRoot){$InstallRoot=Join-Path $env:LOCALAPPDATA 'IrodoriVoiceReader\App'}
$InstallRoot=Assert-LocalDirectory $InstallRoot
$SessionRoot=Join-Path $env:LOCALAPPDATA 'IrodoriVoiceReader\Installer'
if($SessionDirectory){$SessionRoot=Assert-LocalDirectory $SessionDirectory}
$StateRoot=$SessionRoot
$statePath=Join-Path $StateRoot 'state.json'
$ApiPort=8765;$BackendPort=8091
$step='開始前';$ownedPids=@();$lock=$null;$stableInstalled=$false;$stableNoticeShown=$false;$pdd4Installed=$false;$pdd2Installed=$false;$srefInstalled=$false
$FirefoxXpiSigned=$false;$FirefoxXpiPath='';$FirefoxXpiUrl='https://github.com/rucks1989-blip/irodori-voice-reader/releases/download/v1.2.33/IrodoriVoiceReader-Firefox-1.2.33-signed.xpi';$FirefoxReleaseUrl='https://github.com/rucks1989-blip/irodori-voice-reader/releases/latest'
$gpu=[pscustomobject]@{name='未取得';arch='';driver=''}
$destinationConfirmed=$false
function Get-InstallBaseDefault {
    $locationPath=Join-Path $SessionRoot 'location.json'
    if(Test-Path -LiteralPath $locationPath){
        try{
            $saved=Get-Content $locationPath -Raw -Encoding UTF8 | ConvertFrom-Json
            if($saved.base -and (Test-Path -LiteralPath $saved.base -PathType Container)){return (Assert-LocalDirectory $saved.base)}
        }catch{}
    }
    return (Assert-LocalDirectory (Split-Path -Parent $InstallRoot))
}
function Get-FreeSpace([string]$Path){
    $drive=New-Object IO.DriveInfo([IO.Path]::GetPathRoot([IO.Path]::GetFullPath($Path)))
    return [long]$drive.AvailableFreeSpace
}
function Get-StorageSummary([string]$Path){
    $destinationDrive=[IO.Path]::GetPathRoot($Path)
    $lines=@("最終的な保存先: $Path")
    foreach($drive in @('C:\',$destinationDrive) | Select-Object -Unique){
        $driveName=$drive.Substring(0,1)+'ドライブ'
        try{
            $free=Get-FreeSpace $drive
            $lines+="$driveName の空き容量: $([Math]::Round($free/1GB,2)) GB"
            if($drive -eq 'C:\' -and $free -lt 1GB){$lines+='Cドライブの空き容量が1GB未満です。別ドライブへの導入でも、外部ツールの準備が容量不足で停止する場合があります。Windowsのストレージ設定などで空きを確保してから進めてください。既存モデル・Voiceは削除しません。'}
        }catch{$lines+="$driveName の空き容量: 取得できませんでした。エクスプローラーで確認してください。"}
    }
    $lines+='モデル・専用Python環境・エンジン・取得ファイルは選択した保存先を使用します。PythonやMicrosoft実行環境など外部ツールのインストールは、選択先が別ドライブでもCドライブやWindowsの一時領域を使う場合があります。Cドライブにも空きを確保してください。既存モデルやVoiceを削除する必要はありません。困った場合はAI-support.batで相談文を作成できます。'
    return ($lines -join "`r`n")
}
function Save-SetupContext {
    $root=if($destinationConfirmed){$InstallRoot}else{'未確定（エラー本文の選択先を確認してください）'}
    $storage=if($destinationConfirmed){Get-StorageSummary $InstallRoot}else{'保存先の確定前に停止しました。別ドライブへの導入は行っていません。'}
    Save-Json (Join-Path $StateRoot 'setup-context.json') @{installRoot=$root;drive=$(if($destinationConfirmed){[IO.Path]::GetPathRoot($InstallRoot)}else{''});browsers=$Browsers;apiPort=$ApiPort;backendPort=$BackendPort;gpu=$gpu;storage=$storage}
}
function Select-InstallBase([string]$DefaultBase,[switch]$Prompt,[switch]$KeepRoot){
    $candidate=Assert-LocalDirectory $DefaultBase
    if($Prompt){
        $choice=Show-SetupDialog 'directory' 'Irodori Voice Reader の保存先を選択してください。空き容量を確認し、この場所に専用フォルダーを作成します。' '' $candidate
        if($choice -eq 'cancel'){throw [OperationCanceledException]::new('保存先の選択を中止しました。')}
        $candidate=Assert-LocalDirectory $choice
    }
    while($true){
        if(-not $KeepRoot -and $candidate -match '^[A-Za-z]:\\$' -and (Split-Path -Leaf $candidate) -notmatch 'IrodoriVoiceReader'){
            $candidate=Assert-LocalDirectory (Join-Path $candidate 'IrodoriVoiceReader')
        }
        if((Get-FreeSpace $candidate) -ge 5GB){return $candidate}
        if($Unattended){throw "保存先 $candidate に最低5GBの空き容量が必要です。空き容量を確保するか、別の保存先を指定して再実行してください。既存データは削除しません。困った場合はAI-support.batで相談してください。"}
        [void](Show-SetupDialog 'notice' "選択した保存先の空き容量が5GB未満です。`r`n別のドライブまたはフォルダーを選択してください。`r`n`r`n現在の保存先: $candidate")
        $choice=Show-SetupDialog 'directory' 'Irodori Voice Reader の保存先を選択してください。空き容量を確認し、この場所に専用フォルダーを作成します。' '' $candidate
        if($choice -eq 'cancel'){throw [OperationCanceledException]::new('保存先の選択を中止しました。')}
        $candidate=Assert-LocalDirectory $choice
    }
}
function Show-StableAbsentNotice([switch]$Dialog){
    if($stableInstalled){return}
    $message='声質安定版はインストールされていません。通常版のみ利用できます。'
    if(-not $stableNoticeShown){Write-Host $message -ForegroundColor Yellow;$script:stableNoticeShown=$true}
    if($Dialog -and -not $Unattended){
        [void](Show-SetupDialog 'info' ($message+"`r`n`r`nインストール先の「声質安定版追加する.bat」をダブルクリックすると後から追加できます。`r`n既存のVoice設定は保持します。`r`n保存先: $InstallRoot"))
    }
}
function Set-FirefoxPackage {
    $signedSpec=@($manifest.assets | Where-Object {(Get-DownloadProperty $_ 'role') -eq 'signed-install'}) | Select-Object -First 1
    $specUrl=if($signedSpec){Get-DownloadProperty $signedSpec 'url'}else{''}
    $script:FirefoxXpiUrl=if($specUrl){$specUrl}else{'https://github.com/rucks1989-blip/irodori-voice-reader/releases/download/v1.2.33/IrodoriVoiceReader-Firefox-1.2.33-signed.xpi'}
    $script:FirefoxReleaseUrl='https://github.com/rucks1989-blip/irodori-voice-reader/releases/latest'
    $script:FirefoxXpiPath=''
    if($signedSpec){
        $localCandidate=Join-Path $InstallRoot $signedSpec.name
        if(Test-DownloadFile $localCandidate $signedSpec.sha256 ([long](Get-DownloadProperty $signedSpec 'bytes' '0'))){
            $script:FirefoxXpiPath=$localCandidate
        }
    }
    $script:FirefoxXpiSigned=$true
}
function Confirm-Install([string]$Message){
    if($Unattended){Write-Host ('承諾済みの通常セットアップ処理: '+$Message);return $true}
    return Confirm $Message
}
function Set-Step([string]$Name){
    Assert-SetupActive
    $script:step=$Name
    Write-Host "`n=== $Name ===" -ForegroundColor Cyan
    Save-Json $statePath @{version=$manifest.version;step=$Name;error='';completed=$false}
}
function Find-BackendAsset([string]$Kind,[string]$Arch){
    return @($manifest.assets | Where-Object {$_.kind -eq 'backend' -and (-not $_.PSObject.Properties['role'] -or $_.role -notin @('stable','pdd','pdd-cpu','sref')) -and $_.backend -eq $Kind -and ($Kind -eq 'cpu' -or $_.arch -eq '*' -or $_.arch -eq $Arch)}) | Select-Object -First 1
}
function Find-PddBackendAsset {
    return @($manifest.assets | Where-Object {$_.kind -eq 'backend' -and (Get-DownloadProperty $_ 'role') -eq 'pdd'}) | Select-Object -First 1
}
function Find-PddCpuBackendAsset {
    return @($manifest.assets | Where-Object {$_.kind -eq 'backend' -and (Get-DownloadProperty $_ 'role') -eq 'pdd-cpu'}) | Select-Object -First 1
}
function Find-SrefBackendAsset {
    return @($manifest.assets | Where-Object {$_.kind -eq 'backend' -and (Get-DownloadProperty $_ 'role') -eq 'sref'}) | Select-Object -First 1
}
function Find-FreePortBlock([int]$Start,[int]$Count=4){
    for($candidate=$Start;$candidate -lt ($Start+500);$candidate++){
        $listeners=@()
        $allOk=$true
        try{
            for($offset=0;$offset -lt $Count;$offset++){
                $listener=New-Object Net.Sockets.TcpListener([Net.IPAddress]::Loopback,($candidate+$offset))
                $listener.Start()
                $listeners+=,$listener
            }
        }catch{$allOk=$false}
        finally{foreach($l in $listeners){try{$l.Stop()}catch{}}}
        if($allOk){return $candidate}
    }
    return $Start
}
function Set-DefaultProperty($Obj,[string]$Name,$Value){
    if($Obj -is [hashtable]){
        if(-not $Obj.ContainsKey($Name) -or $null -eq $Obj[$Name] -or ($Obj[$Name] -is [string] -and [string]::IsNullOrWhiteSpace($Obj[$Name]))){$Obj[$Name]=$Value}
        return
    }
    if(-not $Obj.PSObject.Properties[$Name] -or $null -eq $Obj.$Name -or ($Obj.$Name -is [string] -and [string]::IsNullOrWhiteSpace([string]$Obj.$Name))){
        $Obj | Add-Member -NotePropertyName $Name -NotePropertyValue $Value -Force
    }
}
function Write-PddConfiguration([string]$ApiDir,[int]$PddBasePort=18093,[bool]$Pdd4Installed=$false,[bool]$Pdd2Installed=$false){
    $rtPath=Join-Path $ApiDir 'config\runtime.json'
    $runtimeObj=if(Test-Path -LiteralPath $rtPath){Get-Content $rtPath -Raw -Encoding UTF8 | ConvertFrom-Json}else{[pscustomobject]@{}}
    $p4g=if($runtimeObj.PSObject.Properties['v5_pdd4_gpu_port'] -and $null -ne $runtimeObj.v5_pdd4_gpu_port){[int]$runtimeObj.v5_pdd4_gpu_port}else{$PddBasePort}
    $p4c=if($runtimeObj.PSObject.Properties['v5_pdd4_cpu_port'] -and $null -ne $runtimeObj.v5_pdd4_cpu_port){[int]$runtimeObj.v5_pdd4_cpu_port}else{$PddBasePort+1}
    $p2g=if($runtimeObj.PSObject.Properties['v5_pdd2_gpu_port'] -and $null -ne $runtimeObj.v5_pdd2_gpu_port){[int]$runtimeObj.v5_pdd2_gpu_port}else{$PddBasePort+2}
    $p2c=if($runtimeObj.PSObject.Properties['v5_pdd2_cpu_port'] -and $null -ne $runtimeObj.v5_pdd2_cpu_port){[int]$runtimeObj.v5_pdd2_cpu_port}else{$PddBasePort+3}
    Set-DefaultProperty $runtimeObj 'v5_pdd_start_script' 'start_speech_v5_pdd.ps1'
    Set-DefaultProperty $runtimeObj 'v5_pdd_stop_script' 'stop_speech_v5_pdd.ps1'
    Set-DefaultProperty $runtimeObj 'v5_pdd_executable' 'speech-cpp-v0.19.0\bin\speech.exe'
    Set-DefaultProperty $runtimeObj 'v5_pdd_cpu_executable' 'irodori-cpu\irodori-cpu.exe'
    Set-DefaultProperty $runtimeObj 'v5_pdd4_model' 'models\gguf\Irodori-TTS-1.3B-PDD-4step-v5-Q8_0.gguf'
    Set-DefaultProperty $runtimeObj 'v5_pdd2_model' 'models\gguf\Irodori-TTS-1.3B-PDD-2step-v5-Q8_0.gguf'
    Set-DefaultProperty $runtimeObj 'v5_pdd_host' '127.0.0.1'
    Set-DefaultProperty $runtimeObj 'v5_pdd4_gpu_port' $p4g
    Set-DefaultProperty $runtimeObj 'v5_pdd4_cpu_port' $p4c
    Set-DefaultProperty $runtimeObj 'v5_pdd2_gpu_port' $p2g
    Set-DefaultProperty $runtimeObj 'v5_pdd2_cpu_port' $p2c
    Set-DefaultProperty $runtimeObj 'v5_pdd_codec_decoder' 'auto'
    Save-Json $rtPath $runtimeObj
    $pddCfgPath=Join-Path $ApiDir 'config\config.v5_pdd.json'
    if(-not(Test-Path -LiteralPath $pddCfgPath)){
        $pddExamplePath=Join-Path $ApiDir 'config\config.v5_pdd.example.json'
        $pddCfg=if(Test-Path -LiteralPath $pddExamplePath){Get-Content $pddExamplePath -Raw -Encoding UTF8 | ConvertFrom-Json}else{[pscustomobject]@{}}
        $pddCfg | Add-Member -NotePropertyName 'irodori_v5_pdd4_gpu_api_url' -NotePropertyValue ("http://127.0.0.1:$p4g/v1/audio/speech") -Force
        $pddCfg | Add-Member -NotePropertyName 'irodori_v5_pdd4_cpu_api_url' -NotePropertyValue ("http://127.0.0.1:$p4c/v1/audio/speech") -Force
        $pddCfg | Add-Member -NotePropertyName 'irodori_v5_pdd2_gpu_api_url' -NotePropertyValue ("http://127.0.0.1:$p2g/v1/audio/speech") -Force
        $pddCfg | Add-Member -NotePropertyName 'irodori_v5_pdd2_cpu_api_url' -NotePropertyValue ("http://127.0.0.1:$p2c/v1/audio/speech") -Force
        Set-DefaultProperty $pddCfg 'irodori_v5_pdd4_model' 'Irodori-TTS-1.3B-PDD-4step-v5-Q8_0.gguf'
        Set-DefaultProperty $pddCfg 'irodori_v5_pdd2_model' 'Irodori-TTS-1.3B-PDD-2step-v5-Q8_0.gguf'
        Set-DefaultProperty $pddCfg 'irodori_v5_pdd_duration_scale' 1.05
        Set-DefaultProperty $pddCfg 'irodori_v5_pdd_codec_decoder' 'auto'
        Set-DefaultProperty $pddCfg 'chunk_profile_name' '標準250文字'
        Save-Json $pddCfgPath $pddCfg
    }
    return @{pdd4GpuPort=$p4g;pdd4CpuPort=$p4c;pdd2GpuPort=$p2g;pdd2CpuPort=$p2c;v5_pdd4=$Pdd4Installed;v5_pdd2=$Pdd2Installed}
}
function Install-PddRuntime {
    $pddModelsSpec=if($manifest.PSObject.Properties['pddModels']){$manifest.pddModels}else{$null}
    $pddAsset=Find-PddBackendAsset
    if(-not $pddAsset -or -not $pddModelsSpec){return}
    $pddBinDir=Join-Path $api 'speech-cpp-v0.19.0\bin'
    $pddModelsDir=Join-Path $api 'models\gguf'
    $pdd4Spec=$pddModelsSpec.pdd4
    $pdd2Spec=$pddModelsSpec.pdd2
    $pdd4File=Join-Path $pddModelsDir $pdd4Spec.name
    $pdd2File=Join-Path $pddModelsDir $pdd2Spec.name
    $existingExe=Test-Path -LiteralPath (Join-Path $pddBinDir 'speech.exe') -PathType Leaf
    $existingPdd4=$existingExe -and (Test-Path -LiteralPath $pdd4File -PathType Leaf)
    $existingPdd2=$existingExe -and (Test-Path -LiteralPath $pdd2File -PathType Leaf)
    if($resume -and $PddMode -eq 'prompt' -and ($existingPdd4 -or $existingPdd2)){
        $script:pdd4Installed=$existingPdd4
        $script:pdd2Installed=$existingPdd2
        Write-Host '導入済みの v5-pdd4 / v5-pdd2 を保持・再利用します。再取得しません。'
        return
    }
    $chosen=$PddMode
    if($chosen -eq 'prompt'){
        if($Unattended){$chosen='skip'}
        else{
            $rec=Get-RecommendedPddMode $gpu
            $hasVulkan=if($gpu.PSObject.Properties['vulkan']){[bool]$gpu.vulkan}else{$false}
            $recLabel=if($gpu.arch -or $hasVulkan){'検出されたGPU（Vulkan対応）で高速動作するため「両方」または「v5-pdd4 / v5-pdd2」がおすすめです。'}else{'CPU環境のため、2ステップで高速な「v5-pdd2」がおすすめです。'}
            $promptMsg="高速な v5 蒸留モデル（v5-pdd4 / v5-pdd2・Voice Caption対応）も追加導入しますか？`r`n`r`n・公式 speech.cpp v0.19.0: 約 21 MB`r`n・モデル1本あたり: 約 1.76 GB（2本とも導入時: 約 3.54 GB）`r`n・$recLabel`r`n`r`n「いいえ」でも通常版（v3）のみでそのまま利用できます。"
            if(Confirm-Install $promptMsg){
                $chosen=Show-SetupDialog 'pdd' ("導入する v5 蒸留モデルを選んでください。`r`n$recLabel") '' $rec
                if($chosen -eq 'cancel'){$chosen='skip'}
            }else{$chosen='skip'}
        }
    }
    if($chosen -eq 'skip'){
        $script:pdd4Installed=$existingPdd4
        $script:pdd2Installed=$existingPdd2
        return
    }
    $want4=$chosen -in @('pdd4','both')
    $want2=$chosen -in @('pdd2','both')
    while($want4 -or $want2){
        $needBytes=[long]100MB
        if($want4 -and -not $existingPdd4){$needBytes+=[long]$pdd4Spec.bytes}
        if($want2 -and -not $existingPdd2){$needBytes+=[long]$pdd2Spec.bytes}
        $freeBytes=Get-FreeSpace $InstallRoot
        if($freeBytes -ge ($needBytes + 300MB)){break}
        if($Unattended){throw "v5蒸留モデルの導入に必要な空き容量（約$([Math]::Round(($needBytes+300MB)/1GB,2)) GB）が不足しています。"}
        if($want4 -and $want2){
            [void](Show-SetupDialog 'notice' ("空き容量が不足しているため、両方（約3.54GB）ではなく1モデルのみ導入またはスキップを確認します。`r`n現在の空き容量: $([Math]::Round($freeBytes/1GB,2)) GB"))
            $fallbackMode=Get-RecommendedPddMode $gpu
            $chosen=Show-SetupDialog 'pdd' '空き容量に合わせて1モデル（約1.78GB）またはスキップを選んでください。' '' $(if($fallbackMode -eq 'both'){'pdd2'}else{$fallbackMode})
            if($chosen -eq 'cancel' -or $chosen -eq 'skip'){$want4=$false;$want2=$false;break}
            $want4=$chosen -in @('pdd4','both')
            $want2=$chosen -in @('pdd2','both')
            if($want4 -and $want2){$want4=$false;$want2=$false;break}
        }else{
            [void](Show-SetupDialog 'notice' ("v5蒸留モデル用の空き容量が不足しているため、今回のv5導入はスキップして通常版（v3）のみで完了します。`r`n現在の空き容量: $([Math]::Round($freeBytes/1GB,2)) GB"))
            $want4=$false;$want2=$false;break
        }
    }
    if(-not $want4 -and -not $want2){
        $script:pdd4Installed=$existingPdd4
        $script:pdd2Installed=$existingPdd2
        return
    }
    Set-Step '4.5/7 v5-pdd4 / v5-pdd2（speech.cpp v0.19.0）を取得'
    if(-not $existingExe){
        $pddArchive=Get-Asset $pddAsset
        New-Item -ItemType Directory -Force -Path $pddBinDir | Out-Null
        Expand-Download $pddArchive $pddAsset $pddBinDir $venv
    }else{Write-Host '導入済みの speech.cpp v0.19.0 を再利用します。'}
    $pddCpuAsset=Find-PddCpuBackendAsset
    if($pddCpuAsset){
        $pddCpuDir=Join-Path $api 'irodori-cpu'
        $pddCpuExe=Join-Path $pddCpuDir 'irodori-cpu.exe'
        if(-not(Test-Path -LiteralPath $pddCpuExe -PathType Leaf)){
            try{
                $pddCpuArchive=Get-Asset $pddCpuAsset
                New-Item -ItemType Directory -Force -Path $pddCpuDir | Out-Null
                Expand-Download $pddCpuArchive $pddCpuAsset $pddCpuDir $venv
                if(-not(Test-Path -LiteralPath $pddCpuExe -PathType Leaf)){
                    Write-Host 'irodori-cpu.exe が展開後に見つからないため、CPU モードは speech.cpp へフォールバックします。' -ForegroundColor Yellow
                }
            }catch{
                Write-Host ('irodori-cpu の追加取得をスキップし、CPU モードは speech.cpp を使用します: '+$_.Exception.Message) -ForegroundColor Yellow
            }
        }else{Write-Host '導入済みの irodori-cpu を再利用します。'}
    }
    New-Item -ItemType Directory -Force -Path $pddModelsDir | Out-Null
    if($want4){
        $sel4=''
        if($Pdd4ModelPath){$sel4=[IO.Path]::GetFullPath($Pdd4ModelPath)}
        elseif(-not(Test-Path -LiteralPath $pdd4File) -and -not $Unattended){
            $sel4=Show-SetupDialog 'file' '既存の Irodori-TTS-1.3B-PDD-4step-v5-Q8_0.gguf を再利用できます。なければ「指定せず進む」で自動取得します。' 'Irodori PDD4 model|Irodori-TTS-1.3B-PDD-4step-v5-Q8_0.gguf'
            if($sel4 -eq 'cancel'){$sel4=''}
        }
        [void](Get-RequiredDownload $pdd4Spec $pdd4File -NonInteractive:$Unattended -Python $venv -Selected $sel4)
        $script:pdd4Installed=$true
    }else{$script:pdd4Installed=$existingPdd4}
    if($want2){
        $sel2=''
        if($Pdd2ModelPath){$sel2=[IO.Path]::GetFullPath($Pdd2ModelPath)}
        elseif(-not(Test-Path -LiteralPath $pdd2File) -and -not $Unattended){
            $sel2=Show-SetupDialog 'file' '既存の Irodori-TTS-1.3B-PDD-2step-v5-Q8_0.gguf を再利用できます。なければ「指定せず進む」で自動取得します。' 'Irodori PDD2 model|Irodori-TTS-1.3B-PDD-2step-v5-Q8_0.gguf'
            if($sel2 -eq 'cancel'){$sel2=''}
        }
        [void](Get-RequiredDownload $pdd2Spec $pdd2File -NonInteractive:$Unattended -Python $venv -Selected $sel2)
        $script:pdd2Installed=$true
    }else{$script:pdd2Installed=$existingPdd2}
}
function Write-SrefConfiguration([string]$ApiDir,[int]$SrefPort=18092,[bool]$SrefInstalled=$false){
    $rtPath=Join-Path $ApiDir 'config\runtime.json'
    $runtimeObj=if(Test-Path -LiteralPath $rtPath){Get-Content $rtPath -Raw -Encoding UTF8 | ConvertFrom-Json}else{[pscustomobject]@{}}
    $sp=if($runtimeObj.PSObject.Properties['v5_sref_port'] -and $null -ne $runtimeObj.v5_sref_port){[int]$runtimeObj.v5_sref_port}else{$SrefPort}
    Set-DefaultProperty $runtimeObj 'v5_sref_start_script' 'start_speech_v5_sref.ps1'
    Set-DefaultProperty $runtimeObj 'v5_sref_stop_script' 'stop_speech_v5_sref.ps1'
    Set-DefaultProperty $runtimeObj 'v5_sref_executable' 'speech-cpp\bin\speech.exe'
    Set-DefaultProperty $runtimeObj 'v5_sref_model' 'models\gguf\Irodori-TTS-1.3B-sref-v5-Q8_0.gguf'
    Set-DefaultProperty $runtimeObj 'v5_sref_host' '127.0.0.1'
    Set-DefaultProperty $runtimeObj 'v5_sref_port' $sp
    Set-DefaultProperty $runtimeObj 'v5_sref_device' 'auto'
    Save-Json $rtPath $runtimeObj
    $srefCfgPath=Join-Path $ApiDir 'config\config.v5_sref.json'
    if(-not(Test-Path -LiteralPath $srefCfgPath)){
        $srefExamplePath=Join-Path $ApiDir 'config\config.v5_sref.example.json'
        $srefCfg=if(Test-Path -LiteralPath $srefExamplePath){Get-Content $srefExamplePath -Raw -Encoding UTF8 | ConvertFrom-Json}else{[pscustomobject]@{}}
        $srefCfg | Add-Member -NotePropertyName 'irodori_v5_sref_api_url' -NotePropertyValue ("http://127.0.0.1:$sp/v1/audio/speech") -Force
        Set-DefaultProperty $srefCfg 'irodori_v5_sref_model' 'Irodori-TTS-1.3B-sref-v5-Q8_0.gguf'
        Set-DefaultProperty $srefCfg 'irodori_v5_sref_duration_scale' 1.05
        Set-DefaultProperty $srefCfg 'irodori_v5_sref_num_steps' 40
        Set-DefaultProperty $srefCfg 'chunk_profile_name' '標準250文字'
        Save-Json $srefCfgPath $srefCfg
    }
    return @{srefPort=$sp;v5_sref=$SrefInstalled}
}
function Install-SrefRuntime {
    $srefModelSpec=if($manifest.PSObject.Properties['srefModel']){$manifest.srefModel}else{$null}
    $srefAsset=Find-SrefBackendAsset
    if(-not $srefAsset -or -not $srefModelSpec){return}
    $srefBinDir=Join-Path $api 'speech-cpp\bin'
    $srefModelsDir=Join-Path $api 'models\gguf'
    $srefFile=Join-Path $srefModelsDir $srefModelSpec.name
    $existingExe=Test-Path -LiteralPath (Join-Path $srefBinDir 'speech.exe') -PathType Leaf
    $existingModel=Test-Path -LiteralPath $srefFile -PathType Leaf
    $existingSref=$existingExe -and $existingModel
    if($resume -and $SrefMode -eq 'prompt' -and $existingSref){
        $script:srefInstalled=$true
        Write-Host '導入済みの v5-sref を保持・再利用します。再取得しません。'
        return
    }
    $chosen=$SrefMode
    if($chosen -eq 'prompt'){
        if($Unattended){$chosen='skip'}
        else{
            $promptMsg="sref シード・ブレンド対応モデル（Irodori v5-sref）も追加導入しますか？`r`n`r`n・speech.cpp sref ブランチ（0.15.1系・voice_stable対応ビルド）: 約 30 MB 前後`r`n・モデル: 約 1.69 GB`r`n`r`n「いいえ」でも v3 / v5-pdd のみでそのまま利用できます。"
            $chosen=if(Confirm-Install $promptMsg){'install'}else{'skip'}
        }
    }
    if($chosen -eq 'skip'){
        $script:srefInstalled=$existingSref
        return
    }
    $needBytes=[long]$srefModelSpec.bytes + [long]400MB
    if($existingModel){$needBytes=[long]200MB}
    $freeBytes=Get-FreeSpace $InstallRoot
    if($freeBytes -lt $needBytes){
        if($Unattended){throw "v5-sref の導入に必要な空き容量（約$([Math]::Round($needBytes/1GB,2)) GB）が不足しています。"}
        [void](Show-SetupDialog 'notice' ("v5-sref 用の空き容量が不足しているため、今回の v5-sref 導入はスキップします。`r`n現在の空き容量: $([Math]::Round($freeBytes/1GB,2)) GB"))
        $script:srefInstalled=$existingSref
        return
    }
    Set-Step '4.6/7 v5-sref（speech.cpp sref ブランチ 0.15.1系）を取得'
    if(-not $existingExe){
        $srefArchive=Get-Asset $srefAsset
        New-Item -ItemType Directory -Force -Path $srefBinDir | Out-Null
        Expand-Download $srefArchive $srefAsset $srefBinDir $venv
    }else{Write-Host '導入済みの speech.cpp (v5-sref) を再利用します。'}
    New-Item -ItemType Directory -Force -Path $srefModelsDir | Out-Null
    $selSref=''
    if($SrefModelPath){$selSref=[IO.Path]::GetFullPath($SrefModelPath)}
    elseif(-not $existingModel -and -not $Unattended){
        $selSref=Show-SetupDialog 'file' '既存の Irodori-TTS-1.3B-sref-v5-Q8_0.gguf を再利用できます。なければ「指定せず進む」で自動取得します。' 'Irodori sref model|Irodori-TTS-1.3B-sref-v5-Q8_0.gguf'
        if($selSref -eq 'cancel'){$selSref=''}
    }
    [void](Get-RequiredDownload $srefModelSpec $srefFile -NonInteractive:$Unattended -Python $venv -Selected $selSref)
    $script:srefInstalled=$true
}
function Get-Asset($Asset){
    $local=Join-Path $SourceRoot ('assets\'+$Asset.name)
    if(Test-Path $local){
        if(Test-DownloadFile $local $Asset.sha256 ([long](Get-DownloadProperty $Asset 'bytes' '0'))){return $local}
        Write-Host '同梱アセットが必要な容量/SHA-256と異なります。元ファイルを保持し、自動取得または復旧画面から正しいファイルを指定できます。' -ForegroundColor Yellow
    }
    if($Asset.PSObject.Properties['url'] -and $Asset.url){
        $cache=Join-Path $StateRoot ('downloads\'+$Asset.name)
        Write-Host ('完成品を自動取得します: '+$Asset.name) -ForegroundColor Cyan
        $size=if($Asset.PSObject.Properties['bytes']){[long]$Asset.bytes}else{0}
        return (Get-RequiredDownload $Asset $cache -NonInteractive:$Unattended -Python (Get-Python))
    }
    return (Get-RequiredDownload $Asset (Join-Path $StateRoot ('downloads\'+$Asset.name)) -NonInteractive:$Unattended -Python (Get-Python))
}
function Write-Guide([bool]$VoiceReady,[switch]$Reused){
    $folder=Join-Path $InstallRoot 'docs'
    New-Item -ItemType Directory -Force -Path $folder | Out-Null
    $chrome=[Security.SecurityElement]::Escape((Join-Path $InstallRoot 'chrome-extension'))
    $hasPdd4=[bool](Get-Variable -Name pdd4Installed -ValueOnly -ErrorAction SilentlyContinue)
    $hasPdd2=[bool](Get-Variable -Name pdd2Installed -ValueOnly -ErrorAction SilentlyContinue)
    $hasSref=[bool](Get-Variable -Name srefInstalled -ValueOnly -ErrorAction SilentlyContinue)
    $voice=if($VoiceReady){'音声生成テスト：導入済みモードのWAV生成成功'}else{'音声生成テスト：未実施。使う声の登録が必要です（Voice Captionやsrefなら参照WAV不要でも利用できます）。'}
    if($Reused){$voice='音声生成テスト：前回の導入記録を使用しています。今回のブラウザー追加では再実行していません。API・Voiceの接続は下の手順で確認してください。'}
    $stableGuide=if($stableInstalled){'<p>声質安定版もインストールされています。</p>'}else{'<p><strong>声質安定版はインストールされていません。</strong>通常版のみ利用できます（任意で追加したい場合のみインストール先の「声質安定版追加する.bat」を使用してください）。既存のVoice設定は保持します。</p>'}
    $engineSummary='<section><h2>導入済みエンジン</h2><ul><li><strong>Irodori v3（標準）</strong>：導入済み</li><li><strong>Irodori v5-sref（sref シード・ブレンド対応）</strong>：'+$(if($hasSref){'導入済み'}else{'未導入（今回スキップ）'})+'</li><li><strong>Irodori v5-pdd4（4ステップ高品質・Voice Caption対応）</strong>：'+$(if($hasPdd4){'導入済み'}else{'未導入（今回スキップ）'})+'</li><li><strong>Irodori v5-pdd2（2ステップ超高速・CPU実用・Voice Caption対応）</strong>：'+$(if($hasPdd2){'導入済み'}else{'未導入（今回スキップ）'})+'</li></ul></section>'
    $pddGuide=@'
<section><h2>Irodori v5-pdd4 / v5-pdd2 の使い方</h2><ul>
<li><strong>2段階エンジン選択</strong>：サイドバー／詳細設定で「Irodori v3 / v5-pdd4 / v5-pdd2」を選び、v5-pdd系では実行デバイス（GPU / CPU）を切り替えられます（VRAM節約のため他エンジンは自動終了します）。</li>
<li><strong>Voice Caption（声質テキスト指定）</strong>：詳細設定のVoice管理で種別に「Voice Caption」を選ぶと、参照WAVなしで声質・話し方を登録でき、入力欄下の「▶ 試聴」ボタンで事前試聴できます。</li>
<li><strong>コーデックデコーダ設定</strong>：詳細設定の「コーデックデコーダ」は既定 <code>auto</code>（GPU: <code>w768-48k</code> / CPU: <code>w384-48k</code>）です。好みに応じて <code>original</code> などへ再起動なしで変更できます。</li>
<li><strong>高速 CPU エンジン（irodori-cpu）</strong>：v5-pdd4 / v5-pdd2 の CPU モードでは、導入済みの <code>irodori-cpu.exe</code>（AVX2 対応）が自動的に使用されます（非対応環境では <code>speech.cpp</code> CPU へ自動フォールバック）。</li>
</ul></section>
'@
    $xpiUrlVar=Get-Variable -Name FirefoxXpiUrl -ValueOnly -ErrorAction SilentlyContinue
    $relUrlVar=Get-Variable -Name FirefoxReleaseUrl -ValueOnly -ErrorAction SilentlyContinue
    $xpiUrl=if($xpiUrlVar){[string]$xpiUrlVar}else{'https://github.com/rucks1989-blip/irodori-voice-reader/releases/download/v1.2.33/IrodoriVoiceReader-Firefox-1.2.33-signed.xpi'}
    $relUrl=if($relUrlVar){[string]$relUrlVar}else{'https://github.com/rucks1989-blip/irodori-voice-reader/releases/latest'}
    $firefoxGuide=''
    if($Browsers -in @('firefox','both')){
        $xpiUrlEsc=[Security.SecurityElement]::Escape($xpiUrl)
        $relUrlEsc=[Security.SecurityElement]::Escape($relUrl)
        if($FirefoxXpiSigned){
            $firefoxGuide='<section><h2>Firefox：Mozilla署名済みXPI（GitHub Release直リンク）</h2><p><a href="'+$xpiUrlEsc+'" target="_blank" rel="noopener">IrodoriVoiceReader-Firefox-1.2.33-signed.xpi をインストール／ダウンロード</a> ／ <a href="'+$relUrlEsc+'" target="_blank" rel="noopener">GitHub Releases 最新版ページ</a></p><ol><li><strong>Firefoxでこのページを開いている場合</strong>：上の直リンクをクリックするだけで、そのままインストール／更新確認画面が開きます。</li><li><strong>別ブラウザー（Chrome / Edge等）で開いている場合</strong>：上の直リンクから <code>.xpi</code> をダウンロードし、Firefoxのウィンドウへドラッグ＆ドロップするか、Firefoxで <code>about:addons</code> → 歯車ボタン →「ファイルからアドオンをインストール」から読み込んでください。</li></ol><input id="xpiUrl" readonly value="'+$xpiUrlEsc+'"><button onclick="const e=document.getElementById(''xpiUrl'');e.select();try{document.execCommand(''copy'')}catch(x){}">XPIのURLをコピー</button><p>拡張IDは従来と同じです。同じFirefoxプロファイルへの更新では既存設定を保持します。XPIを展開・編集しないでください。接続先はFirefox専用Native Hostから取得します。</p></section>'
        }else{
            $firefoxGuide='<section><h2>Firefox：未署名</h2><p>firefox-isolated-unsigned.xpi は開発用の未署名ファイルです。署名済みXPIを <a href="'+$xpiUrlEsc+'" target="_blank" rel="noopener">GitHub Release</a> から取得してください。署名検証を無効にする必要はありません。</p></section>'
        }
    }
    $chromeGuide=if($Browsers -in @('chrome','both')){@"
<section><h2>Chrome</h2><ol><li>アドレス欄に <code>chrome://extensions/</code> と入力して開きます。</li><li>右上の「デベロッパー モード」をONにします。</li><li>「パッケージ化されていない拡張機能を読み込む」を押します。</li><li>下の場所をコピーし、フォルダー選択画面でこのフォルダーを選びます。</li></ol>
<input id="path" readonly value="$chrome"><button onclick="const e=document.getElementById('path');e.select();try{document.execCommand(''copy'')}catch(x){}">選ぶフォルダーをコピー</button><p>このフォルダーは削除・移動しないでください。ダウンロードした導入用フォルダーとは別の場所です。</p></section>
"@
    }else{''}
    $html=@"
<!doctype html><html lang="ja"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Irodori Voice Reader 導入の最後の手順</title>
<style>body{font:17px/1.8 system-ui;background:#f4f3fa;color:#252036;max-width:900px;margin:30px auto;padding:20px}section{background:white;padding:24px;border-radius:12px;margin:20px 0}button,a{padding:8px}input{width:80%;padding:10px;margin-right:8px}strong{color:#6032a5}code{background:#efedf7;padding:2px 6px;border-radius:4px}</style>
<h1>あと少し：拡張機能を自分で追加します</h1><p>ローカル環境の準備は終了しました。<strong>拡張機能の追加はまだです。</strong></p><p>$voice</p>
$engineSummary
$stableGuide
$chromeGuide

$firefoxGuide
$pddGuide
<section><h2>最後の確認</h2><ol><li>Irodori Voice Readerのサイドバーを開きます。</li><li>APIが接続済みになり、使うエンジン・Voiceが選べることを確認します。</li><li>使いたいサイト（ChatGPT / Gemini / Muse）と「音声を自動再生」をONにします。</li><li>対象サイトを再読み込みし、新しい短い質問を送ります。</li></ol><p>API Only版と同じサイトを両方ONにすると、二重に読み上げる場合があります。</p><p>参照WAVを使う場合は拡張のVoice管理で利用権限のあるWAVを追加してください（v5-pdd系ならVoice Captionだけでも利用できます）。</p></section>
<section><h2>うまくいかない場合</h2><p>まずREADMEの「困ったとき」を確認し、setup.batを再実行してください。解決しない場合だけ、配布フォルダーの <code>AI-support.bat</code> で相談文を作成できます。自動送信はしません。</p></section></html>
"@
    [IO.File]::WriteAllText((Join-Path $folder 'finish.html'),$html,$Utf8)
    $guidePath=Join-Path $folder 'finish.html'
    Write-Host ('導入手順: '+$guidePath)
    if($Browsers -in @('chrome','both')){Write-Host ('Chromeで選ぶフォルダー: '+(Join-Path $InstallRoot 'chrome-extension'))}
    if($Browsers -in @('firefox','both')){Write-Host ('Firefox 署名済みXPI直リンク: '+$xpiUrl)}
    if(-not $stableInstalled){Write-Host ('「声質安定版追加する.bat」をダブルクリックすると後から追加できます。保存先: '+$InstallRoot)}
    if(-not $NoOpenGuide -and -not $Unattended){Start-Process $guidePath}
}
try{
    if(-not[Environment]::Is64BitOperatingSystem -or $env:PROCESSOR_ARCHITECTURE -eq 'ARM64'){throw 'この試験版はWindows x64用です。ARM64版ではありません。'}
    $gpu=Get-Gpu
    Write-Host "Irodori Voice Reader セットアップ $($manifest.version)`nGPU: $($gpu.name)"
    if($CheckOnly){
        $vulkanReady = if($gpu.PSObject.Properties['vulkan']){[bool]$gpu.vulkan}else{$false}
        Write-Host "Vulkan (v5-pdd4/pdd2 GPU): $vulkanReady"
        Write-Host "Python 3.12 x64: $([bool](Get-Python))"
        foreach($port in @(8765,8091)){Write-Host "ポート$port 使用中: $([bool](Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue))"}
        Write-Host '診断のみ完了。ダウンロード・インストール・登録・サーバー起動は行っていません。';exit 0
    }
    if($Unattended -and $Browsers -eq 'prompt'){throw '自動実行では-Browsers chrome/firefox/bothを明示してください。'}
    if($Browsers -eq 'prompt'){$Browsers=Select-Browsers}
    $sessionFile=Join-Path $SessionRoot ($Browsers+'-session.json')
    $session=$null
    $candidates=@(Get-BrowserEnvironments $SessionRoot $(if($InstallRootExplicit){$InstallRoot}else{''}))
    if($InstallRootExplicit){$candidates=@($candidates | Where-Object { $_.installRoot -eq $InstallRoot })}
    elseif($Repair -and $SessionDirectory){
        # A repair launched from an installed snapshot is scoped to that
        # installation, not to other registered environments on the PC.
        $repairRecord=Join-Path $SessionRoot 'installation.json'
        if(-not(Test-Path $repairRecord)){$repairRecord=$sessionFile}
        if(Test-Path $repairRecord){
            $repairSession=Get-Content $repairRecord -Raw -Encoding UTF8 | ConvertFrom-Json
            $candidates=@($candidates | Where-Object {$_.installRoot -eq $repairSession.installRoot})
        }
    }
    if($InstallRootExplicit -and -not $NewEnvironment -and -not $candidates.Count -and (Test-Path -LiteralPath $InstallRoot)){
        throw "指定した既存フォルダーの導入記録を確認できません。新しい別環境は作成していません。-InstallRoot に導入済み環境の保存先を指定してください。保存先: $InstallRoot"
    }
    $resume=$false
    if($candidates.Count -and -not $NewEnvironment){
        if($Unattended -or ($Repair -and $SessionDirectory)){
            if($candidates.Count -ne 1){throw '既存環境が複数あります。-InstallRoot で接続する環境を明示してください。ブラウザー追加だけでは新規環境を作成しません。'}
            $session=$candidates[0];$resume=$true
        }else{
            $options=@($candidates | ForEach-Object {$_.installRoot})
            $selected=Show-SetupDialog 'environment' "ブラウザー ($Browsers) の接続先を選んでください。既存環境ならAPI・モデル・Voice・設定・ポートを再利用し、接続設定だけ追加します。別環境も保持します。" '' (ConvertTo-Json -InputObject $options -Compress)
            if($selected -eq 'new'){$NewEnvironment=$true}
            elseif($selected -eq 'cancel'){Write-Host '中止しました。';exit 0}
            else{$session=@($candidates | Where-Object {$_.installRoot -eq $selected}) | Select-Object -First 1;if(-not $session){throw '選択した環境が見つかりません。'};$resume=$true}
        }
    }
    if($resume){
        if($session.PSObject.Properties['version'] -and $session.version -ne $manifest.version){throw '前回のセットアップと版が異なります。新規作成はsetup.bat -NewEnvironmentで開始してください。'}
        $InstallRoot=Assert-LocalDirectory $session.installRoot
        $ApiPort=[int]$session.apiPort;$BackendPort=[int]$session.backendPort
        $InstallBase=Assert-LocalDirectory (Split-Path -Parent $InstallRoot)
        if(($Repair -or -not(Test-Path (Join-Path $InstallRoot 'irodori-api\config\runtime.json'))) -and (Get-FreeSpace $InstallRoot) -lt 5GB){
            $message="前回の保存先に5GB以上の空き容量がありません。`r`n既存環境は変更していません。`r`n空き容量を確保するか、setup.bat -NewEnvironment で別の保存先を選んでください。`r`n`r`n保存先: $InstallRoot"
            if($Unattended){throw $message}
            [void](Show-SetupDialog 'notice' $message)
            throw $message
        }
    }else{
        $InstallBase=if($InstallRootExplicit){Assert-LocalDirectory (Split-Path -Parent $InstallRoot)}elseif($session){Assert-LocalDirectory (Split-Path -Parent $session.installRoot)}else{Get-InstallBaseDefault}
        if(-not $Unattended -and -not $InstallRootExplicit){
            $InstallBase=Select-InstallBase $InstallBase -Prompt
        }else{
            $InstallBase=Select-InstallBase $InstallBase -KeepRoot:$InstallRootExplicit
        }
        $detected=@(Get-ExistingEnvironment)
        $detail=if($detected.Count){$detected -join "`r`n"}else{'既存環境は検出されませんでした。'}
        $InstallRoot=Join-Path $InstallBase (($Browsers+'-')+[guid]::NewGuid().ToString('N').Substring(0,12))
        $ApiPort=Find-FreePort 18765
        $BackendPort=Find-FreePort 18091
        if(-not(Confirm-Install "$detail`r`n`r`n既存環境を変更せず、選択したブラウザー ($Browsers) の新しい環境を作成しますか？`r`n保存先: $InstallRoot`r`nAPI: $ApiPort / audio.cpp: $BackendPort`r`nChromeは環境別の拡張ID、Firefoxは既存の署名済み拡張IDを使い、Native Hostに接続先を設定します。`r`n`r`n・モデル約1.09GB、専用Python環境、音声生成プログラムもこの保存先に準備します。`r`n・完成品を優先します。不足時は取得・任意ビルド・中止から選べます。`r`n・後半で確認後に現在のWindowsユーザーへブラウザー接続ヘルパーを登録します。`r`n・拡張機能の追加は最後にご自身で行います。`r`n・音声や診断情報を自動送信しません。`r`n`r`nLICENSEとTHIRD_PARTY_NOTICES.mdの利用条件、および利用権限のある音声のみを使うことを確認してください。")){Write-Host '中止しました。';exit 0}
        $session=@{installRoot=$InstallRoot;apiPort=$ApiPort;backendPort=$BackendPort;browsers=$Browsers;version=$manifest.version}
        Save-Json $sessionFile $session
        try{Save-Json (Join-Path $SessionRoot 'location.json') @{base=$InstallBase}}catch{}
    }
    $storageSummary=Get-StorageSummary $InstallRoot
    Write-Host $storageSummary -ForegroundColor Cyan
    if(-not $Unattended -and -not(Confirm-Install ($storageSummary+"`r`n`r`nこの保存先で続行しますか？"))){throw [OperationCanceledException]::new('保存先の最終確認で中止しました。')}
    $destinationConfirmed=$true
    New-Item -ItemType Directory -Force -Path $SessionRoot | Out-Null
    try{$lock=[IO.File]::Open((Join-Path $SessionRoot 'setup.lock'),'OpenOrCreate','ReadWrite','None')}catch{throw '別のセットアップが実行中です。終了後に再試行してください。'}
    $env:IVR_SETUP_LOG_ROOT=$SessionRoot
    Save-SetupContext
    Write-Host ("保存先: "+$InstallRoot)
    # A completed environment is not an invitation to initialize it again.
    # Refresh only maintenance files/guide on reuse, never the live runtime.
    # This path also works while its existing API is running.
    $completedMarker=Join-Path $InstallRoot '.ivr-install.json'
    $runtimePath=Join-Path $InstallRoot 'irodori-api\config\runtime.json'
    if($resume -and -not $Repair -and (Test-Path $completedMarker)){
        $completed=Get-Content $completedMarker -Raw -Encoding UTF8 | ConvertFrom-Json
        if($completed.state -eq 'runtime-ready'){
            if(-not(Test-Path -LiteralPath $runtimePath)){throw '既存の実行設定が見つかりません。ブラウザー追加では再インストールしません。必要なら setup.bat -Repair で修復してください。'}
            $savedRuntime=Get-Content $runtimePath -Raw -Encoding UTF8 | ConvertFrom-Json
            if(-not(Test-Path -LiteralPath $savedRuntime.audio_cpp_shared_executable -PathType Leaf)){throw '既存のエンジンが見つかりません。ブラウザー追加では再インストールしません。必要なら setup.bat -Repair で修復してください。'}
            $step='ブラウザー接続設定の追加・切り替え'
            $StateRoot=Join-Path $InstallRoot 'installer-state';$statePath=Join-Path $StateRoot 'browser-state.json'
            $env:IVR_SETUP_LOG_ROOT=$StateRoot
            New-Item -ItemType Directory -Force -Path $StateRoot | Out-Null
            Write-Host "接続先: $InstallRoot / API: $ApiPort / audio.cpp: $BackendPort"
            [void](Get-PackageFiles $SourceRoot)
            Assert-BrowserEnvironmentPorts $InstallRoot $ApiPort $BackendPort
            $stableInstalled=[bool]$completed.voiceStable
            if($completed.PSObject.Properties['pdd4Installed']){$pdd4Installed=[bool]$completed.pdd4Installed}
            if($completed.PSObject.Properties['pdd2Installed']){$pdd2Installed=[bool]$completed.pdd2Installed}
            if($Browsers -in @('firefox','both')){
                # Older completion markers lack firefoxXpiName, even though the
                # signed file exists. Resolve the pinned filename, not that field.
                Set-FirefoxPackage
                if($FirefoxXpiPath -and (Test-Path -LiteralPath $FirefoxXpiPath -PathType Leaf)){
                    $signedSpec=@($manifest.assets | Where-Object {(Get-DownloadProperty $_ 'role') -eq 'signed-install'}) | Select-Object -First 1
                    Run (Join-Path $InstallRoot 'irodori-api\.venv\Scripts\python.exe') @((Join-Path $PSScriptRoot 'verify-firefox-xpi.py'),$FirefoxXpiPath,'--sha256',$signedSpec.sha256,'--bytes',[string]$signedSpec.bytes,'--version',$signedSpec.version)
                }
            }
            & (Join-Path $PSScriptRoot 'register-hosts.ps1') -InstallRoot $InstallRoot -Browsers $Browsers -ConfirmSwitch:(-not $Unattended)
            Copy-MaintenanceFiles $SourceRoot $InstallRoot -SkipAssets
            if($session.browsers -ne $Browsers){$session.browsers='both'}
            $localSession=Join-Path $InstallRoot 'installer-session'
            Save-Json (Join-Path $localSession ($Browsers+'-session.json')) $session
            Save-Json (Join-Path $localSession 'installation.json') $session
            Save-SetupContext
            Save-Json $sessionFile $session
            Save-Json $statePath @{version=$manifest.version;step=$step;error='';completed=$true}
            Write-Host '既存環境を再利用し、選択したブラウザーの接続設定を追加しました。Voice・設定・実行中API・ポートは保持します。エンジンやモデルの再取得・再ビルドは行いません。修復／アプリ更新が必要な場合は setup.bat -Repair を使用してください。' -ForegroundColor Green
            Write-Guide ([bool]$completed.voiceTest) -Reused
            return
        }
    }
    $step='GPU検出結果の確認'
    Save-Json $statePath @{version=$manifest.version;step=$step;error='';completed=$false}
    $gpuMessage=Get-GpuSetupMessage $gpu
    $gpuMessage+="`r`n`r`n検出したGPU: $($gpu.name)`r`nGPU対応版の導入だけでは、実際のGPU動作確認が完了したとは限りません。明示的なCPU/GPU指定や、再開時の導入済み方式はその指定・設定を優先します。"
    Write-Host $gpuMessage -ForegroundColor Yellow
    if(-not $Unattended){
        [void](Show-SetupDialog 'info' $gpuMessage)
        if(-not $gpu.arch -and (Confirm-Install '既存のAI相談文の確認画面を開きますか？ GPU名が不明な場合は、ご自身で確認して相談文へ記入してください。自動送信はしません。')){& (Join-Path $PSScriptRoot 'support.ps1') -StateRoot $StateRoot}
    }
    if(-not $Unattended){Start-SetupCancellation}else{
        if(-not ('IvrSetupJob' -as [type])){Add-Type -Path (Join-Path $PSScriptRoot 'setup-job.cs')}
        $script:SetupJob=New-Object IvrSetupJob
    }
    Assert-FreePorts @($ApiPort,$BackendPort)
    # Copy-Application must see a new/empty target. The installer state folder
    # is created only after its marker has been written.
    $step='1/7 配布ファイルを検査して配置'
    Write-Host "`n=== $step ===" -ForegroundColor Cyan
    Copy-Application -SourceRoot $SourceRoot -InstallRoot $InstallRoot -Version $manifest.version
    $StateRoot=Join-Path $InstallRoot 'installer-state'
    $statePath=Join-Path $StateRoot 'state.json'
    New-Item -ItemType Directory -Force -Path $StateRoot | Out-Null
    New-Item -ItemType Directory -Force -Path (Join-Path $StateRoot 'temp') | Out-Null
    New-Item -ItemType Directory -Force -Path (Join-Path $StateRoot 'pip-cache') | Out-Null
    $env:IVR_SETUP_LOG_ROOT=$StateRoot
    Save-SetupContext
    $env:TEMP=Join-Path $StateRoot 'temp'
    $env:TMP=$env:TEMP
    $env:PIP_CACHE_DIR=Join-Path $StateRoot 'pip-cache'
    $env:PIP_TMPDIR=$env:TEMP
    $env:UV_CACHE_DIR=Join-Path $StateRoot 'pip-cache'
    Save-Json $statePath @{version=$manifest.version;step=$step;error='';completed=$false}
    $api=Join-Path $InstallRoot 'irodori-api'
    & (Join-Path $PSScriptRoot 'configure-chrome.ps1') -InstallRoot $InstallRoot -ApiPort $ApiPort -BackendPort $BackendPort -ChromeOnly:($Browsers -eq 'chrome')
    Set-Step '2/7 専用Pythonの準備'
    $python=Get-Python
    if(-not $python){
        if($Unattended){throw 'Python 3.12 x64が必要です。自動実行ではシステムへ追加しません。'}
        if(-not(Confirm-Install 'Python 3.12 x64がありません。Python公式パッケージをwinget経由で現在のWindowsユーザーにインストールしますか？')){throw 'Pythonの導入が許可されませんでした。'}
        Install-Winget 'Python.Python.3.12' @('--scope','user')
        $python=Get-Python
        if(-not $python){throw 'Pythonを確認できません。setup.batを再実行してください。'}
    }
    $venv=Join-Path $api '.venv\Scripts\python.exe'
    if(-not(Test-Path $venv)){Run $python @('-m','venv',(Join-Path $api '.venv'))}
    $installedJson=& $venv -c 'import importlib.metadata as m,json;print(json.dumps({d.name.lower().replace(chr(95),chr(45)):d.version for d in m.distributions()}))'
    if($LASTEXITCODE -ne 0){throw '専用Python環境のパッケージ検査に失敗しました。'}
    $installed=$installedJson | ConvertFrom-Json
    $dependenciesReady=$true
    foreach($wheel in $manifest.pythonWheels){
        if(-not $installed.PSObject.Properties[$wheel.package] -or $installed.($wheel.package) -ne $wheel.version){$dependenciesReady=$false}
    }
    if(-not $dependenciesReady){
        $wheelFolder=Join-Path $StateRoot 'downloads\python-wheels'
        foreach($wheel in $manifest.pythonWheels){
            $wheel | Add-Member NoteProperty title ($wheel.package+' '+$wheel.version+' Windows Python 3.12依存パッケージ') -Force
            $wheel | Add-Member NoteProperty pageUrl ('https://pypi.org/project/'+$wheel.package+'/'+$wheel.version+'/#files') -Force
            $wheel | Add-Member NoteProperty searchWords ('PyPI '+$wheel.package+' '+$wheel.version+' '+$wheel.name) -Force
            $wheel | Add-Member NoteProperty instructions ('PyPIの上記バージョンのページを開き、Download filesで '+$wheel.name+' を選びます。tar.gzや他のPython/GPU/OS向けファイルは選びません。保存先は自由です。.whlを展開せず、復旧画面の「ファイルを指定する」→「参照」で指定してください。セットアップが検証し、専用Python環境にのみ導入します。') -Force
            [void](Get-RequiredDownload $wheel (Join-Path $wheelFolder $wheel.name) -NonInteractive:$Unattended -Python $venv)
        }
        $requirementsLock=Join-Path $StateRoot 'verified-requirements.txt'
        $lockLines=@($manifest.pythonWheels | ForEach-Object {$_.package+'=='+$_.version+' --hash=sha256:'+$_.sha256})
        [IO.File]::WriteAllText($requirementsLock,($lockLines -join "`n"),$Utf8)
        # All network transfers above have pinned hashes. pip installs only
        # these verified wheels, including transitive dependencies, offline.
        Run $venv @('-m','pip','--isolated','--cache-dir',(Join-Path $StateRoot 'pip-cache'),'install','--disable-pip-version-check','--only-binary=:all:','--no-index','--require-hashes','--find-links',$wheelFolder,'-r',$requirementsLock)
    }else{Write-Host '専用Pythonの依存パッケージは検証済みバージョンです。再取得・再導入しません。'}
    Set-Step '3/7 モデルの取得（再開できます）'
    $model=Join-Path $api ('models\'+$manifest.model.name)
    $selected=''
    if($ModelPath){$selected=[IO.Path]::GetFullPath($ModelPath)}
    elseif(-not(Test-Path $model) -and -not $Unattended){
        $selected=Show-SetupDialog 'file' '既存の同一モデルを再利用できます。なければ「指定せず進む」で自動取得します。失敗時も参照から指定できます。' 'Irodori model|irodori-tts-500m-v3-q8_0.gguf'
        if($selected -eq 'cancel'){$selected=''}
    }
    [void](Get-RequiredDownload $manifest.model $model -NonInteractive:$Unattended -Python $venv -Selected $selected)
    Set-Step '4/7 通常版を準備（声質安定版は任意）'
    $runtimeMissing=@(@('vcruntime140.dll','vcruntime140_1.dll','msvcp140.dll','vcomp140.dll') | Where-Object {-not(Test-Path (Join-Path $env:WINDIR "System32\$_"))})
    if($runtimeMissing.Count){
        if($Unattended){throw 'Visual C++ x64実行環境が必要です。自動実行ではシステムへ追加しません。'}
        if(-not(Confirm-Install 'Microsoft Visual C++実行環境が不足しています。Microsoft公式のVisual C++ x64再頒布可能パッケージをwingetでインストールしますか？管理者確認が必要な場合があります。')){throw 'Visual C++実行環境が未導入です。CPU方式にも必要です。'}
        Install-Winget 'Microsoft.VCRedist.2015+.x64'
    }
    if($Backend -eq 'auto'){
        $savedServerPath=Join-Path $api 'config\audio_cpp_server.shared.json'
        if($resume -and (Test-Path $savedServerPath)){
            $savedServer=Get-Content $savedServerPath -Raw -Encoding UTF8 | ConvertFrom-Json
            if($savedServer.backend -in @('cpu','cuda')){$Backend=[string]$savedServer.backend}
        }
        $Backend=Get-BackendChoice $Backend $gpu.arch
        Write-Host "選択した実行方式: $Backend / GPU: $($gpu.name)"
    }
    $asset=Find-BackendAsset $Backend $gpu.arch
    $backendDir=Join-Path $api 'audio-cpp\bin'
    if(-not $BackendDirectory -and -not $asset -and -not $Unattended){
        $exeChoice=Show-SetupDialog 'file' '通常版のGPU完成品を指定できます。既存環境のaudiocpp_server.exeを選ぶと、必要DLLとともに独立環境へコピーします。未指定なら取得・任意ビルド・中止へ進みます。' 'audio.cpp|audiocpp_server.exe'
        if($exeChoice -ne 'cancel'){$BackendDirectory=Split-Path $exeChoice -Parent}
    }
    if($resume -and -not $BackendDirectory -and (Test-Path (Join-Path $backendDir 'audiocpp_server.exe'))){
        Write-Host '導入済みの通常版を保持・再利用します。再取得・再ビルドしません。'
    }elseif($BackendDirectory){
        if([IO.Path]::GetFullPath($BackendDirectory) -ne [IO.Path]::GetFullPath($backendDir)){Copy-BackendRuntime $BackendDirectory $backendDir}
    }elseif($asset){
        $archive=Get-Asset $asset
        New-Item -ItemType Directory -Force -Path $backendDir | Out-Null
        Expand-Download $archive $asset $backendDir $venv
        if($asset.PSObject.Properties['dependencies']){
            foreach($dependency in $asset.dependencies){
                $dependencyArchive=Get-Asset $dependency
                Expand-Download $dependencyArchive $dependency $backendDir $venv
            }
        }
    }else{
        if($Unattended){throw '対応する完成品がありません。対応完成品を準備して再実行してください。自動ビルドは行いません。'}
        $choice=Show-SetupDialog 'backend' '対応完成品がありません。取得して再開するか、任意ビルドを選んでください。'
        if($choice -ne 'build'){throw '完成品を準備して再実行できます。ビルドは開始していません。'}
        if(-not(Confirm-Install '開発者向けビルドを開始します。CUDA Toolkit、C++ツール、数十GBの空き容量と数十分以上が必要な場合があります。続けますか？')){throw '任意ビルドを中止しました。'}
        $buildArgs=@('-NoProfile','-ExecutionPolicy','Bypass','-File',(Join-Path $PSScriptRoot 'build-backend.ps1'),'-Python',$venv,'-WorkRoot',$StateRoot,'-CacheRoot',(Join-Path $InstallBase '.ivr-build-cache'),'-Backend',$Backend,'-AllowToolInstall','-StandardOnly')
        if($Backend -eq 'cuda'){$buildArgs+=@('-CudaArch',$gpu.arch)}
        Run 'powershell.exe' $buildArgs
        $built=Join-Path $StateRoot ('build-output\'+$Backend+$(if($Backend -eq 'cuda'){'-sm'+$gpu.arch}else{''}))
        if(-not(Test-Path (Join-Path $built 'audiocpp_server.exe'))){throw '任意ビルドの完成品が見つかりません。'}
        New-Item -ItemType Directory -Force -Path $backendDir | Out-Null
        Get-ChildItem $built -File | Copy-Item -Destination $backendDir -Force
    }
    $stableInstalled=$false
    if($resume -and (Test-Path (Join-Path $api 'config\capabilities.json')) -and (Test-Path $runtimePath) -and -not $StableBackendDirectory -and $StableMode -ne 'build'){
        $savedCapabilities=Get-Content (Join-Path $api 'config\capabilities.json') -Raw -Encoding UTF8 | ConvertFrom-Json
        $savedRuntime=Get-Content $runtimePath -Raw -Encoding UTF8 | ConvertFrom-Json
        if($savedCapabilities.voice_stable -and (Test-Path $savedRuntime.audio_cpp_shared_executable)){
            $StableMode='prebuilt';$StableBackendDirectory=Split-Path -Parent $savedRuntime.audio_cpp_shared_executable
            Write-Host '導入済みの声質安定版を保持・再利用します。通常版のみに初期化しません。'
        }
    }
    if($StableMode -eq 'prompt'){
        $StableMode='skip'
    }
    if($StableMode -in @('prebuilt','build')){
        $stableCandidate=Join-Path $StateRoot 'stable-candidate'
        try{
            if($StableMode -eq 'build'){throw '声質安定版の追加ではソースビルドを行いません。パッチ済み完成品を指定してください。'}
            $stableCandidate=Prepare-StableBackend -SourceRoot $SourceRoot -StateRoot $StateRoot -Python $venv -Backend $Backend -Arch $gpu.arch -Directory $StableBackendDirectory -ExistingDirectories @($backendDir) -CacheRoot (Join-Path $InstallBase '.ivr-build-cache') -Model $model -Port $BackendPort -Unattended:$Unattended
            $stableInstalled=$true
        }catch{
            Assert-SetupActive
            if($_.Exception -is [OperationCanceledException]){throw}
            Write-Host ('声質安定版の追加を見送り、通常版で継続します: '+$_.Exception.Message) -ForegroundColor Yellow
        }
    }
    if($stableInstalled){
        $standardRuntime=Join-Path $StateRoot 'standard-runtime'
        Copy-BackendRuntime $backendDir $standardRuntime
        $backendDir=$stableCandidate
    }
    $enabledModes=if($stableInstalled){@('standard','voice_stable')}else{@('standard')}
    $modelIds=if($stableInstalled){@('irodori-500m-v3-q8','irodori-500m-v3-q8-voice-stable-speaker')}else{@('irodori-500m-v3-q8')}
    foreach($name in @('config','config.voice_stable')){
        $path=Join-Path $api "config\$name.json"
        if(-not(Test-Path $path)){Copy-Item (Join-Path $api "config\$name.example.json") $path}
    }
    $voicesPath=Join-Path $api 'config\voices.json'
    if(-not(Test-Path $voicesPath)){Save-Json $voicesPath @{voices=@()}}
    if(-not(Test-Path $runtimePath)){
        Save-Json $runtimePath @{backend_start_script='start_audio_cpp_shared.ps1';backend_stop_script='stop_audio_cpp_shared.ps1';audio_cpp_shared_executable=(Join-Path $backendDir 'audiocpp_server.exe');audio_cpp_shared_config='config\audio_cpp_server.shared.json';audio_cpp_shared_cuda_bin=$backendDir;audio_cpp_shared_port=$BackendPort;stop_backend_with_api=$false}
    }elseif($stableInstalled){
        $existingRuntime=Get-Content $runtimePath -Raw -Encoding UTF8 | ConvertFrom-Json
        $existingRuntime.audio_cpp_shared_executable=Join-Path $backendDir 'audiocpp_server.exe'
        $existingRuntime.audio_cpp_shared_cuda_bin=$backendDir
        Save-Json $runtimePath $existingRuntime
    }
    Install-PddRuntime
    Install-SrefRuntime
    $srefPort=Find-FreePortBlock ($BackendPort+1) 1
    $pddBasePort=Find-FreePortBlock ([Math]::Max($BackendPort+2,$srefPort+1)) 4
    [void](Write-SrefConfiguration $api $srefPort $srefInstalled)
    [void](Write-PddConfiguration $api $pddBasePort $pdd4Installed $pdd2Installed)
    Save-Json (Join-Path $api 'config\capabilities.json') @{standard=$true;voice_stable=$stableInstalled;v5_sref=$srefInstalled;v5_pdd4=$pdd4Installed;v5_pdd2=$pdd2Installed}
    $models=@($modelIds) | ForEach-Object { @{id=$_;family='irodori_tts';path=$model;task='tts';mode='offline';session_options=@{'irodori_tts.mem_saver'='true';'irodori_tts.reference_cache_slots'='1'}} }
    $sharedConfig=Join-Path $api 'config\audio_cpp_server.shared.json'
    if(-not(Test-Path $sharedConfig)){
        Save-Json $sharedConfig @{host='127.0.0.1';port=$BackendPort;backend=$Backend;device=0;threads=4;lazy_load=$false;models=@($models)}
    }else{
        $existingServer=Get-Content $sharedConfig -Raw -Encoding UTF8 | ConvertFrom-Json
        if([int]$existingServer.port -ne $BackendPort){throw '既存の音声エンジン設定のポートが異なります。設定は変更しません。'}
        $missingModels=@($models | Where-Object {$_.id -notin @($existingServer.models.id)})
        if($missingModels.Count){$existingServer.models=@($existingServer.models)+$missingModels;Save-Json $sharedConfig $existingServer}
    }
    Set-Step '5/7 利用する声の登録と音声生成テスト'
    $voices=Get-Content $voicesPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $voiceReady=$false
    if(@($voices.voices).Count -eq 0 -and (-not $Unattended -or $ReferenceWav) -and (Confirm-Install '個人の声は配布物に含みません。利用権限のある短いWAVを選び、Voice「my-voice」としてこのPCだけに登録しますか？通常版・声質安定版のテストで使います。「いいえ」はVoice未設定のまま先へ進みます。')){
        $selected=if($ReferenceWav){[IO.Path]::GetFullPath($ReferenceWav)}else{Show-SetupDialog 'file' '本人の音声、または利用許可のあるWAVを選択' 'Reference WAV|*.wav'}
        if($selected -ne 'cancel'){
            Run $venv @('-c','import soundfile as s,sys; a,r=s.read(sys.argv[1]); assert 0.1 <= len(a)/r <= 30',$selected)
            $voiceFile=Join-Path $api 'voice_refs\my-voice.wav';New-Item -ItemType Directory -Force -Path (Split-Path $voiceFile) | Out-Null
            Copy-Item -LiteralPath $selected -Destination $voiceFile
            Save-Json $voicesPath @{voices=@(@{id='my-voice';name='自分のVoice';reference_wav='voice_refs/my-voice.wav';enabled=$true})}
        }
    }
    $retryNormal=$false
    do{
    $retryNormal=$false
    try{
    Assert-FreePorts @($ApiPort,$BackendPort)
    try{
        # Track only the processes started for this test. Do not touch foreign PIDs.
        $env:PATH=$backendDir+';'+$env:PATH
        $config=Join-Path $api 'config\audio_cpp_server.shared.json'
        $p=Start-Process (Join-Path $backendDir 'audiocpp_server.exe') -ArgumentList @('--config',('"'+$config+'"')) -WorkingDirectory $backendDir -PassThru -WindowStyle Hidden -RedirectStandardOutput (Join-Path $StateRoot 'backend.stdout.log') -RedirectStandardError (Join-Path $StateRoot 'backend.stderr.log')
        [void](Add-SetupProcess $p)
        $ownedPids+=,$p
        $deadline=[DateTime]::UtcNow.AddMinutes(8);$health=$null
        while([DateTime]::UtcNow -lt $deadline){
            Assert-SetupActive
            $p.Refresh();if($p.HasExited){$tail=(Get-Content (Join-Path $StateRoot 'backend.stderr.log') -Tail 16 -ErrorAction SilentlyContinue) -join "`r`n";throw "音声エンジンが終了しました (exit=$($p.ExitCode))。`r`n$tail"}
            try{$health=Invoke-RestMethod "http://127.0.0.1:$BackendPort/health" -TimeoutSec 2;if($health.status -eq 'ok'){break}}catch{}
            Start-Sleep -Milliseconds 500
        }
        if(-not $health -or $health.status -ne 'ok'){throw 'モデルの起動確認がタイムアウトしました。GPUメモリとドライバー、またはCPU方式を確認してください。'}
        $modelsReply=Invoke-RestMethod "http://127.0.0.1:$BackendPort/v1/models" -TimeoutSec 5
        foreach($id in $modelIds){if(@($modelsReply.data.id) -notcontains $id){throw '共有エンジンに必要なモデルIDがありません。'}}
        $apiProcess=Start-Process $venv -ArgumentList @('"'+(Join-Path $api 'kurisu_voice_api.py')+'"') -WorkingDirectory $api -PassThru -WindowStyle Hidden -RedirectStandardOutput (Join-Path $StateRoot 'api.stdout.log') -RedirectStandardError (Join-Path $StateRoot 'api.stderr.log')
        [void](Add-SetupProcess $apiProcess)
        $ownedPids+=,$apiProcess
        $deadline=[DateTime]::UtcNow.AddSeconds(30);$ready=$false
        while([DateTime]::UtcNow -lt $deadline){Assert-SetupActive;$apiProcess.Refresh();if($apiProcess.HasExited){$tail=(Get-Content (Join-Path $StateRoot 'api.stderr.log') -Tail 16 -ErrorAction SilentlyContinue) -join "`r`n";throw "APIが起動中に終了しました。`r`n$tail"};try{$h=Invoke-RestMethod "http://127.0.0.1:$ApiPort/health" -TimeoutSec 2;if($h.status -eq 'ok'){$ready=$true;break}}catch{};Start-Sleep -Milliseconds 500}
        if(-not $ready){throw 'APIの接続を確認できませんでした。'}
        $list=Invoke-RestMethod "http://127.0.0.1:$ApiPort/voices" -TimeoutSec 5
        $v3Voices=@($list.voices | Where-Object { $_.tts_supported -ne $false })
        if($v3Voices.Count -gt 0){
            $id=$v3Voices[0].id
            foreach($engine in $enabledModes){
                $wav=Join-Path $StateRoot "test-$engine.wav"
                $body=@{text='こんにちは。音声の動作確認です。';voice=$id;engine=$engine;speaker_tag_policy='preserve'} | ConvertTo-Json
                $origin='chrome-extension://'+(Get-Content (Join-Path $InstallRoot 'chrome-identity.json') -Raw | ConvertFrom-Json).extensionId
                Run $venv @((Join-Path $PSScriptRoot 'verify-tts.py'),"http://127.0.0.1:$ApiPort",$origin,$id,$engine,$wav)
                $bytes=[IO.File]::ReadAllBytes($wav)
                if($bytes.Length -le 44 -or [Text.Encoding]::ASCII.GetString($bytes,0,4) -ne 'RIFF' -or [Text.Encoding]::ASCII.GetString($bytes,8,4) -ne 'WAVE'){throw '正常なWAVを取得できませんでした。'}
            }
            $voiceReady=$true
            if(-not $Unattended -and (Confirm-Install '選択したモードの音声ファイルを生成できました。テスト音声を再生しますか？')){(New-Object Media.SoundPlayer((Join-Path $StateRoot 'test-standard.wav'))).PlaySync()}
        }
    }finally{
        foreach($process in @($ownedPids | Select-Object -Last 2)){$process.Refresh();if(-not $process.HasExited){$process.Kill();$process.WaitForExit(10000) | Out-Null}}
        $ownedPids=@()
    }
    }catch{
        Assert-SetupActive
        if(-not $stableInstalled){throw}
        Write-Host ('声質安定版の生成確認に失敗しました。保存済みの通常版で導入を続行します: '+$_.Exception.Message) -ForegroundColor Yellow
        $stableInstalled=$false
        $enabledModes=@('standard');$modelIds=@('irodori-500m-v3-q8')
        $backendDir=$standardRuntime
        Save-Json (Join-Path $api 'config\capabilities.json') @{standard=$true;voice_stable=$false;v5_sref=$srefInstalled;v5_pdd4=$pdd4Installed;v5_pdd2=$pdd2Installed}
        $runtime=Get-Content (Join-Path $api 'config\runtime.json') -Raw -Encoding UTF8 | ConvertFrom-Json
        $runtime.audio_cpp_shared_executable=Join-Path $backendDir 'audiocpp_server.exe'
        $runtime.audio_cpp_shared_cuda_bin=$backendDir
        Save-Json (Join-Path $api 'config\runtime.json') $runtime
        $server=Get-Content (Join-Path $api 'config\audio_cpp_server.shared.json') -Raw -Encoding UTF8 | ConvertFrom-Json
        $server.models=@($server.models | Where-Object {$_.id -eq 'irodori-500m-v3-q8'})
        Save-Json (Join-Path $api 'config\audio_cpp_server.shared.json') $server
        $retryNormal=$true
    }
    }while($retryNormal)
    $voicesNow=Get-Content $voicesPath -Raw -Encoding UTF8 | ConvertFrom-Json
    if(($pdd4Installed -or $pdd2Installed -or $srefInstalled) -and @($voicesNow.voices).Count -eq 0){
        $seedVoices=@()
        if($pdd4Installed -or $pdd2Installed){
            $seedVoices+=@{id='default-narrator';name='デフォルト（落ち着いた女性）';managed_by='irodori-voice-reader';voice_caption='落ち着いた女性ナレーター';enabled=$true}
        }
        if($srefInstalled){
            $seedVoices+=@{id='default-sref';name='デフォルト（v5-sref）';managed_by='irodori-voice-reader';sref='sref:9001';enabled=$true}
        }
        Save-Json $voicesPath @{version=1;voices=@($seedVoices);disabled_auto_voices=@()}
    }
    if(($pdd4Installed -or $pdd2Installed) -and -not $Unattended){
        $hasGpuForPdd=[bool]($gpu.arch -or ($gpu.PSObject.Properties['vulkan'] -and $gpu.vulkan))
        $testPddMode=if($pdd2Installed){if($hasGpuForPdd){'v5_pdd2_gpu'}else{'v5_pdd2_cpu'}}else{if($hasGpuForPdd){'v5_pdd4_gpu'}else{'v5_pdd4_cpu'}}
        if(Confirm-Install "導入した $testPddMode の動作確認（Voice Caption試聴テスト）も実行しますか？"){
            $pddTestProc=$null
            try{
                Assert-FreePorts @($ApiPort)
                $pddTestProc=Start-Process $venv -ArgumentList @('"'+(Join-Path $api 'kurisu_voice_api.py')+'"') -WorkingDirectory $api -PassThru -WindowStyle Hidden -RedirectStandardOutput (Join-Path $StateRoot 'api-pdd.stdout.log') -RedirectStandardError (Join-Path $StateRoot 'api-pdd.stderr.log')
                [void](Add-SetupProcess $pddTestProc)
                $ownedPids+=,$pddTestProc
                $deadline=[DateTime]::UtcNow.AddSeconds(30);$ready=$false
                while([DateTime]::UtcNow -lt $deadline){Assert-SetupActive;$pddTestProc.Refresh();if($pddTestProc.HasExited){throw 'APIが終了しました。'};try{$h=Invoke-RestMethod "http://127.0.0.1:$ApiPort/health" -TimeoutSec 2;if($h.status -eq 'ok'){$ready=$true;break}}catch{};Start-Sleep -Milliseconds 500}
                if(-not $ready){throw 'API接続を確認できませんでした。'}
                $origin='chrome-extension://'+(Get-Content (Join-Path $InstallRoot 'chrome-identity.json') -Raw | ConvertFrom-Json).extensionId
                $payload=@{text='こんにちは。v5モデルの動作確認です。';voice_caption='落ち着いた女性ナレーター';engine=$testPddMode} | ConvertTo-Json -Compress
                $pddWav=Join-Path $StateRoot "test-$testPddMode.wav"
                Invoke-WebRequest -Uri "http://127.0.0.1:$ApiPort/v1/preview/caption" -Method Post -Headers @{Origin=$origin} -ContentType 'application/json; charset=utf-8' -Body ([Text.Encoding]::UTF8.GetBytes($payload)) -OutFile $pddWav -TimeoutSec 180
                $bytes=[IO.File]::ReadAllBytes($pddWav)
                if($bytes.Length -le 44 -or [Text.Encoding]::ASCII.GetString($bytes,0,4) -ne 'RIFF'){throw '正常なWAVを取得できませんでした。'}
                $voiceReady=$true
                if(Confirm-Install "$testPddMode のテスト音声を生成できました。再生しますか？"){(New-Object Media.SoundPlayer($pddWav)).PlaySync()}
            }catch{
                Assert-SetupActive
                Write-Host ("PDD動作確認をスキップしました（v3環境は正常です）: "+$_.Exception.Message) -ForegroundColor Yellow
            }finally{
                $pddStop=Join-Path $api 'stop_speech_v5_pdd.ps1'
                if(Test-Path -LiteralPath $pddStop){try{& $pddStop}catch{}}
                if($pddTestProc){try{$pddTestProc.Refresh();if(-not $pddTestProc.HasExited){$pddTestProc.Kill();$pddTestProc.WaitForExit(10000) | Out-Null}}catch{}}
            }
        }
    }
    Set-Step '6/7 ブラウザー接続ヘルパーの登録'
    if($Browsers -in @('firefox','both')){
        Set-FirefoxPackage
        if($FirefoxXpiPath -and (Test-Path -LiteralPath $FirefoxXpiPath -PathType Leaf)){
            $signedSpec=@($manifest.assets | Where-Object {(Get-DownloadProperty $_ 'role') -eq 'signed-install'}) | Select-Object -First 1
            Run $venv @((Join-Path $PSScriptRoot 'verify-firefox-xpi.py'),$FirefoxXpiPath,'--sha256',$signedSpec.sha256,'--bytes',[string]$signedSpec.bytes,'--version',$signedSpec.version)
        }
        Write-Host ('Firefox署名済みXPI（GitHub Release直リンク）: '+$FirefoxXpiUrl)
    }
    if(-not(Confirm-Install "選択したブラウザー ($Browsers) の専用接続ヘルパーを現在のWindowsユーザーに登録しますか？`r`n接続先: $InstallRoot`r`n異なる既存登録がある場合は、登録先を表示して切り替えを別途確認します。確認なしでは上書きしません。")){throw 'ヘルパーは未登録です。setup.batから再開できます。'}
    & (Join-Path $PSScriptRoot 'register-hosts.ps1') -InstallRoot $InstallRoot -Browsers $Browsers -ConfirmSwitch:(-not $Unattended) -RefreshHostFiles:$Repair
    Set-Step '7/7 拡張機能を追加する案内'
    $localSession=Join-Path $InstallRoot 'installer-session'
    Save-Json (Join-Path $localSession ($Browsers+'-session.json')) $session
    Save-Json (Join-Path $localSession 'installation.json') $session
    Save-Json (Join-Path $InstallRoot '.ivr-install.json') @{version=$manifest.version;state='runtime-ready';voiceTest=$voiceReady;voiceStable=$stableInstalled;pdd4Installed=$pdd4Installed;pdd2Installed=$pdd2Installed;firefoxSigned=$FirefoxXpiSigned;firefoxXpiName=$(if($FirefoxXpiPath){[IO.Path]::GetFileName($FirefoxXpiPath)}else{'IrodoriVoiceReader-Firefox-1.2.33-signed.xpi'})}
    Save-Json $statePath @{version=$manifest.version;step='ローカル環境の準備完了・拡張機能の手動追加待ち';error='';completed=$true;voiceTest=$voiceReady;voiceStable=$stableInstalled;pdd4Installed=$pdd4Installed;pdd2Installed=$pdd2Installed}
    Show-StableAbsentNotice -Dialog
    Write-Guide $voiceReady
    Write-Host 'ローカル環境の準備が完了しました。ブラウザーで最後の追加手順を確認してください。' -ForegroundColor Green
}catch{
    $message=$_.Exception.Message
    if($_.Exception -is [OperationCanceledException]){
        Save-Json $statePath @{version=$manifest.version;step=$step;error='';completed=$false;canceled=$true}
        Write-Host '中止しました。再実行時に「再開」または「新しい別環境を作成」を選べます。' -ForegroundColor Yellow
        exit 0
    }
    Write-Host "`n停止した工程: $step`n$message" -ForegroundColor Red
    if(-not $CheckOnly){
        try{Save-Json $statePath @{version=$manifest.version;step=$step;error=$message;completed=$false}}catch{Write-Host 'エラー記録を保存できませんでした。上に表示された停止工程とエラーを相談文に追記してください。' -ForegroundColor Yellow}
        try{Save-SetupContext}catch{Write-Host '容量不足などにより相談用の追加情報を保存できませんでした。上のエラー・保存先・ブラウザー名をAI-support.batの相談文に追記してください。' -ForegroundColor Yellow}
        Write-Host 'まず上の対処を確認し、setup.batを再実行してください。解決しない場合のみAI-support.batで相談文を作成できます。'
        if(-not $Unattended -and (Confirm-Install 'エラー内容を含むAI相談文の確認画面を開きますか？ 自動送信はしません。')) {& (Join-Path $PSScriptRoot 'support.ps1') -StateRoot $StateRoot}
    }
    exit 1
}finally{
    foreach($process in $ownedPids){try{$process.Refresh();if(-not $process.HasExited){$process.Kill()}}catch{}}
    Stop-SetupCancellation
    if($lock){$lock.Dispose()}
}
