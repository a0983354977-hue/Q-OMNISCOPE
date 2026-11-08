$ErrorActionPreference = "Stop"
$ProjectRoot = $PSScriptRoot
$RunDirectory = Join-Path $env:LOCALAPPDATA "Q-OMNISCOPE"
$LatestRunFile = Join-Path $RunDirectory "latest-run.json"

Set-Location $ProjectRoot
$env:PYTHONUTF8 = "1"
chcp 65001 *> $null
[Console]::InputEncoding = New-Object System.Text.UTF8Encoding($false)
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$OutputEncoding = New-Object System.Text.UTF8Encoding($false)

function Get-StudioExecutable {
    foreach ($configuration in @("release", "debug")) {
        $candidate = Join-Path $ProjectRoot "qomniscope-studio\src-tauri\target\$configuration\qomniscope-studio.exe"
        if (Test-Path -LiteralPath $candidate -PathType Leaf) {
            return $candidate
        }
    }
    return $null
}

function Open-Studio {
    $executable = Get-StudioExecutable
    if (-not $executable) {
        Write-Host "尚未建置 Studio，請先執行 .\build-studio.ps1。" -ForegroundColor Yellow
        return
    }
    Start-Process -FilePath $executable -WorkingDirectory (Split-Path -Parent $executable)
    Write-Host "Studio 已開啟，會顯示最近一次終端機執行結果。"
}

function Get-SampleCircuits {
    Get-ChildItem -LiteralPath (Join-Path $ProjectRoot "samples") -Filter "*.qasm" -File |
        Sort-Object Name
}

function Format-RunReport {
    param(
        [Parameter(Mandatory = $true)]$Report,
        [Parameter(Mandatory = $true)][string]$ArtifactDirectory
    )

    $lines = [System.Collections.Generic.List[string]]::new()
    $lines.Add("Q-OMNISCOPE / qomni $($Report.version)")
    $statusLabels = @{
        "ok" = "成功"
        "verified" = "已驗證"
        "verification_failed" = "驗證失敗"
        "load_failed" = "載入失敗"
        "no_candidates" = "沒有候選電路"
        "partial" = "部分完成（動態區段未驗證）"
        "skipped" = "略過"
        "error" = "錯誤"
        "not_equivalent" = "不等價"
    }
    $stageLabels = @{
        "load" = "載入電路"
        "explore" = "搜尋候選"
        "select" = "選擇候選"
        "compile" = "後端編譯"
        "verify" = "等價性驗證"
        "pyzx" = "PyZX"
        "quartz" = "Quartz"
        "quartz.bin" = "外部 Quartz"
        "eqsat" = "Rust EqSat"
        "lean.proof" = "Lean 證明"
    }
    $objectiveLabels = @{
        "balanced" = "均衡"
        "gate" = "閘數"
        "tcount" = "T 閘數"
        "depth" = "電路深度"
    }
    $displayStatus = if ($statusLabels.ContainsKey([string]$Report.status)) { $statusLabels[[string]$Report.status] } else { $Report.status }
    $displayObjective = if ($objectiveLabels.ContainsKey([string]$Report.objective)) { $objectiveLabels[[string]$Report.objective] } else { $Report.objective }
    $lines.Add("執行狀態：$displayStatus")
    $lines.Add("輸入電路：$($Report.input)")
    $lines.Add("最佳化目標：$displayObjective")
    $lines.Add("")
    $lines.Add("執行階段：")

    foreach ($stage in $Report.stages) {
        $detail = $stage.detail
        if (-not $detail) { $detail = $stage.reason }
        if (-not $detail) { $detail = $stage.error }
        $displayStage = if ($stageLabels.ContainsKey([string]$stage.stage)) { $stageLabels[[string]$stage.stage] } else { $stage.stage }
        $displayStageStatus = if ($statusLabels.ContainsKey([string]$stage.status)) { $statusLabels[[string]$stage.status] } else { $stage.status }
        $lines.Add("  [$displayStageStatus] $displayStage $detail")
        foreach ($engine in $stage.engines) {
            $engineDetail = $engine.detail
            if (-not $engineDetail) { $engineDetail = $engine.reason }
            if (-not $engineDetail) { $engineDetail = $engine.error }
            $displayEngine = if ($stageLabels.ContainsKey([string]$engine.stage)) { $stageLabels[[string]$engine.stage] } else { $engine.stage }
            $displayEngineStatus = if ($statusLabels.ContainsKey([string]$engine.status)) { $statusLabels[[string]$engine.status] } else { $engine.status }
            $lines.Add("    - [$displayEngineStatus] $displayEngine $engineDetail")
        }
    }

    if ($Report.candidates) {
        $lines.Add("")
        $lines.Add("候選電路：")
        foreach ($candidate in $Report.candidates) {
            $selected = if ($candidate.label -eq $Report.selected) { " *" } else { "" }
            $lines.Add(("  {0}{1}：成本={2:N2}，閘數={3}，T 閘數={4}，深度={5}，路由成本={6}" -f
                $candidate.label, $selected, $candidate.cost, $candidate.gates,
                $candidate.t_count, $candidate.depth, $candidate.routing))
        }
    }

    if ($Report.metrics -and $null -ne $Report.metrics.gates_before) {
        $metrics = $Report.metrics
        $lines.Add("")
        $lines.Add("電路指標：")
        $lines.Add(("  閘數：{0} → {1}（{2:+0.00;-0.00;0.00}%）" -f
            $metrics.gates_before, $metrics.gates_after, $metrics.gate_reduction_pct))
        if ($null -ne $metrics.t_count_before) {
            $lines.Add("  T 閘數：$($metrics.t_count_before) → $($metrics.t_count_after)")
            $lines.Add("  電路深度：$($metrics.depth_before) → $($metrics.depth_after)")
        }
    }

    if ($Report.verification) {
        $verification = $Report.verification
        $verdict = $verification.equivalence
        if (-not $verdict) { $verdict = $verification.detail }
        $lines.Add("")
        $displayVerification = if ($statusLabels.ContainsKey([string]$verification.status)) { $statusLabels[[string]$verification.status] } else { $verification.status }
        $lines.Add("QCEC 等價性驗證：$displayVerification（$verdict）")
    }

    $lines.Add("")
    $lines.Add("產物資料夾：$ArtifactDirectory")
    return $lines -join [Environment]::NewLine
}

function Save-LatestRun {
    param([Parameter(Mandatory = $true)]$RunData)

    New-Item -ItemType Directory -Path $RunDirectory -Force | Out-Null
    $temporaryFile = "$LatestRunFile.tmp"
    $json = ConvertTo-Json -InputObject $RunData -Depth 100
    $utf8WithoutBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($temporaryFile, $json, $utf8WithoutBom)
    if (Test-Path -LiteralPath $LatestRunFile -PathType Leaf) {
        $backupFile = "$LatestRunFile.$([guid]::NewGuid().ToString('N')).bak"
        [System.IO.File]::Replace($temporaryFile, $LatestRunFile, $backupFile)
        Remove-Item -LiteralPath $backupFile -ErrorAction Stop
    } else {
        [System.IO.File]::Move($temporaryFile, $LatestRunFile)
    }
}

function Start-Optimization {
    Write-Host "內建 QASM 範例："
    foreach ($sample in Get-SampleCircuits) {
        Write-Host ("  {0}" -f $sample.FullName.Substring($ProjectRoot.Length + 1))
    }

    $enteredPath = Read-Host "請輸入 QASM 檔案路徑（直接按 Enter 使用 samples\bell.qasm）"
    if (-not $enteredPath) { $enteredPath = "samples\bell.qasm" }
    $circuitPath = if ([System.IO.Path]::IsPathRooted($enteredPath)) {
        [System.IO.Path]::GetFullPath($enteredPath)
    } else {
        [System.IO.Path]::GetFullPath((Join-Path $ProjectRoot $enteredPath))
    }
    if (-not (Test-Path -LiteralPath $circuitPath -PathType Leaf)) {
        throw "找不到電路檔案：$circuitPath"
    }
    if ([System.IO.Path]::GetExtension($circuitPath) -ine ".qasm") {
        throw "輸入檔案必須是 OpenQASM .qasm 檔案。"
    }

    Write-Host "最佳化目標：1) 均衡  2) 減少閘數  3) 減少 T 閘  4) 降低深度"
    $objectiveChoice = Read-Host "請選擇目標 [1]"
    if (-not $objectiveChoice) { $objectiveChoice = "1" }
    $objectiveMap = @{ "1" = "balanced"; "2" = "gate"; "3" = "tcount"; "4" = "depth" }
    if (-not $objectiveMap.ContainsKey($objectiveChoice)) {
        throw "請輸入 1、2、3 或 4。"
    }
    $objective = $objectiveMap[$objectiveChoice]

    $engines = Read-Host "候選引擎 [預設 pyzx,quartz；可選擇加入 eqsat]"
    if (-not $engines) { $engines = "pyzx,quartz" }
    $supportedEngines = @("pyzx", "quartz", "eqsat", "input")
    $chosenEngines = @($engines.Split(",") | ForEach-Object { $_.Trim() } | Where-Object { $_ })
    $unknownEngines = @($chosenEngines | Where-Object { $_ -notin $supportedEngines })
    if ($chosenEngines.Count -eq 0 -or $unknownEngines.Count -gt 0) {
        throw "支援的引擎為 pyzx、quartz、eqsat、input。"
    }
    $engines = $chosenEngines -join ","

    $extraAnalysis = Read-Host "是否執行選用的 GUDHI 拓樸分析與 Lean 證明檢查？[y/N]"
    $runOptionalAnalysis = $extraAnalysis -match "^(y|yes)$"
    $timestamp = Get-Date -Format "yyyyMMdd-HHmmss-fff"
    $safeStem = [System.IO.Path]::GetFileNameWithoutExtension($circuitPath) -replace "[^A-Za-z0-9._-]+", "-"
    $artifactDirectory = Join-Path $ProjectRoot "out\runs\$timestamp-$safeStem"
    $pythonArguments = @(
        "-m", "qomni", "optimize", $circuitPath,
        "--objective", $objective,
        "--engines", $engines,
        "--json",
        "--out-dir", $artifactDirectory
    )
    if ($runOptionalAnalysis) {
        $pythonArguments += @("--topology", "--lean")
    }

    Write-Host "`n正在執行電路最佳化與等價性驗證……" -ForegroundColor Cyan
    $jsonOutput = (& python @pythonArguments | Out-String)
    $pythonExitCode = $LASTEXITCODE
    if ($pythonExitCode -ne 0) {
        try {
            $failedReport = ConvertFrom-Json -InputObject $jsonOutput -ErrorAction Stop
        } catch {
            throw "最佳化程式以代碼 $pythonExitCode 結束，且未輸出有效的錯誤報告：$($_.Exception.Message)"
        }
        $failureDetails = @(
            $failedReport.stages |
                Where-Object { $_.status -eq "error" } |
                ForEach-Object {
                    if ($_.error) { $_.error }
                    elseif ($_.reason) { $_.reason }
                    else { $_.detail }
                } |
                Where-Object { $_ }
        ) -join "；"
        if ($failureDetails) {
            throw "最佳化程式以代碼 $pythonExitCode 結束：$failureDetails"
        }
        throw "最佳化程式以代碼 $pythonExitCode 結束；狀態：$($failedReport.status)。"
    }

    try {
        $report = ConvertFrom-Json -InputObject $jsonOutput -ErrorAction Stop
    } catch {
        throw "無法解析最佳化程式輸出的 JSON：$($_.Exception.Message)"
    }

    $consoleOutput = Format-RunReport -Report $report -ArtifactDirectory $artifactDirectory
    $runData = [ordered]@{
        run_at = (Get-Date).ToString("o")
        input = $circuitPath
        objective = $objective
        console_output = $consoleOutput
        report = $report
    }
    Save-LatestRun -RunData $runData

    Write-Host ""
    Write-Host $consoleOutput
    Write-Host "`nStudio 共用結果檔：$LatestRunFile"
    $openStudioNow = Read-Host "是否開啟 Studio 查看這次結果？[Y/n]"
    if ($openStudioNow -notmatch "^(n|no)$") {
        Open-Studio
    }
}

function Start-QomniConsole {
    while ($true) {
        Write-Host ""
        Write-Host "========================================" -ForegroundColor Cyan
        Write-Host "       Q-OMNISCOPE PowerShell 操作介面" -ForegroundColor Cyan
        Write-Host "========================================" -ForegroundColor Cyan
        Write-Host "1. 最佳化 OpenQASM 電路並驗證"
        Write-Host "2. 開啟 Studio 查看最近一次結果"
        Write-Host "3. 列出內建 QASM 範例"
        Write-Host "4. 檢查工具版本與結果檔位置"
        Write-Host "0. 離開"
        $choice = Read-Host "請輸入選項"

        try {
            switch ($choice) {
                "1" { Start-Optimization }
                "2" { Open-Studio }
                "3" {
                    foreach ($sample in Get-SampleCircuits) {
                        Write-Host ("  {0}" -f $sample.FullName.Substring($ProjectRoot.Length + 1))
                    }
                }
                "4" {
                    $python = Get-Command python -ErrorAction SilentlyContinue
                    $studio = Get-StudioExecutable
                    Write-Host ("Python：{0}" -f $(if ($python) { $python.Source } else { "未加入 PATH" }))
                    Write-Host ("Studio：{0}" -f $(if ($studio) { $studio } else { "尚未建置" }))
                    Write-Host "最近執行結果：$LatestRunFile"
                }
                "0" { break }
                default { Write-Host "請輸入 0、1、2、3 或 4。" -ForegroundColor Yellow }
            }
        } catch {
            Write-Host "`n操作失敗：$($_.Exception.Message)" -ForegroundColor Red
        }

        if ($choice -eq "0") { break }
    }
}

if ($MyInvocation.InvocationName -ne ".") {
    Start-QomniConsole
}
