<#
.SYNOPSIS
  AZKi Moment Search の週次更新 (scripts/daily.sh) を実行し、結果を Windows トースト通知で知らせるラッパー。
  Windows タスクスケジューラから AI を介さず実行するためのスクリプト。
#>
param(
    [switch]$NotifyOnly
)

$ErrorActionPreference = "Continue"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$DailySh = Join-Path $PSScriptRoot "daily.sh"
$OutputDir = Join-Path $RepoRoot "output"
$DailyLog = Join-Path $OutputDir "daily_log.txt"
$PublishLog = Join-Path $OutputDir "publish_log.txt"
$HistoryDir = Join-Path $OutputDir "daily_history"

function Find-GitBash {
    $candidates = @(
        (Join-Path $env:ProgramFiles "Git\bin\bash.exe"),
        (Join-Path ${env:ProgramFiles(x86)} "Git\bin\bash.exe")
    )
    foreach ($p in $candidates) {
        if ($p -and (Test-Path $p)) {
            return $p
        }
    }
    $cmd = Get-Command bash -ErrorAction SilentlyContinue
    if ($cmd) {
        return $cmd.Source
    }
    return $null
}

function Wait-ForNetwork {
    param([int]$MaxAttempts = 12, [int]$WaitSeconds = 5)
    for ($i = 1; $i -le $MaxAttempts; $i++) {
        try {
            $null = [System.Net.Dns]::GetHostEntry("www.youtube.com")
            return $true
        } catch {
            if ($i -lt $MaxAttempts) {
                Start-Sleep -Seconds $WaitSeconds
            }
        }
    }
    return $false
}

function Show-Toast {
    param(
        [string]$Title,
        [string]$Body
    )
    try {
        [void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
        [void][Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime]

        $escTitle = [System.Security.SecurityElement]::Escape($Title)
        $escBody = [System.Security.SecurityElement]::Escape($Body)
        $xmlString = @"
<toast>
  <visual>
    <binding template="ToastGeneric">
      <text>$escTitle</text>
      <text>$escBody</text>
    </binding>
  </visual>
</toast>
"@
        $xml = New-Object Windows.Data.Xml.Dom.XmlDocument
        $xml.LoadXml($xmlString)
        $toast = [Windows.UI.Notifications.ToastNotification]::new($xml)
        $appId = "{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"
        [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($appId).Show($toast)
    } catch {
        Write-Warning "トースト通知の表示に失敗しました: $_"
    }
}

function Read-Utf8Text {
    param([string]$Path)
    if (-not (Test-Path $Path)) { return "" }
    return [System.IO.File]::ReadAllText($Path, [System.Text.Encoding]::UTF8)
}

function Save-LogHistory {
    param([string]$Stamp)
    try {
        if (-not (Test-Path $HistoryDir)) {
            New-Item -ItemType Directory -Path $HistoryDir -Force | Out-Null
        }
        if (Test-Path $DailyLog) {
            Copy-Item -Path $DailyLog -Destination (Join-Path $HistoryDir "${Stamp}_daily.txt") -Force
        }
        if (Test-Path $PublishLog) {
            Copy-Item -Path $PublishLog -Destination (Join-Path $HistoryDir "${Stamp}_publish.txt") -Force
        }
        # 古い履歴は直近 20 回分（40 ファイル）だけ残す
        Get-ChildItem -Path $HistoryDir -File |
            Sort-Object LastWriteTime -Descending |
            Select-Object -Skip 40 |
            Remove-Item -Force -ErrorAction SilentlyContinue
    } catch {
        # 履歴保存の失敗で本体の終了状態は変えない
    }
}

Set-Location $RepoRoot
$exitCode = 0
$elapsedText = ""

if (-not $NotifyOnly) {
    $bashPath = Find-GitBash
    if (-not $bashPath) {
        Show-Toast -Title "AZKi Moment Search 更新失敗" -Body "Git Bash (bash.exe) が見つかりませんでした。"
        exit 1
    }

    if (-not (Wait-ForNetwork)) {
        Show-Toast -Title "AZKi Moment Search 更新失敗" -Body "ネットワーク接続を確認できませんでした（起動直後タイムアウト）。"
        exit 1
    }

    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    $bashOut = & $bashPath $DailySh 2>&1
    $exitCode = $LASTEXITCODE
    $sw.Stop()

    if ($exitCode -eq 2 -and ($bashOut -join "`n") -match "already running") {
        Show-Toast -Title "AZKi Moment Search 更新スキップ" -Body "別の更新処理がすでに実行中のためスキップしました。"
        exit 0
    }

    $mins = [int][Math]::Floor($sw.Elapsed.TotalMinutes)
    $secs = $sw.Elapsed.Seconds
    $elapsedText = if ($mins -gt 0) { "${mins}分${secs}秒" } else { "${secs}秒" }

    $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
    Save-LogHistory -Stamp $stamp
}

$dailyText = Read-Utf8Text $DailyLog
$publishText = Read-Utf8Text $PublishLog

$warnings = @()
if ($dailyText -match "result sync=failed|sync 失敗:") {
    $warnings += "sync失敗"
}
if ($dailyText -match "result fetch=blocked|result comments=blocked") {
    $warnings += "429ブロック検知"
}
if ($publishText -match "古いものを片付けてください") {
    $warnings += "Vercelデプロイ上限注意"
}

$fetchOk = $null
if ($dailyText -match "fetch ok=(\d+)") {
    $fetchOk = $Matches[1]
}

$streams = $null
if ($publishText -match "本番を切り替えました: .*?（配信 (\d+) 本）") {
    $streams = $Matches[1]
} elseif ($dailyText -match "from (\d+) streams") {
    $streams = $Matches[1]
}

$deployInfo = $null
if ($publishText -match "(デプロイは \d+ 個（[^）]+）)") {
    $deployInfo = $Matches[1]
}

$noChange = ($publishText -match "公開中の DB と中身が同じなので、入れ替えません")
$buildFailed = ($dailyText -match "result build=failed")

$lines = @()
if ($exitCode -eq 0) {
    if ($warnings.Count -gt 0) {
        $title = "AZKi Moment Search 更新完了（要確認）"
    } elseif ($noChange) {
        $title = "AZKi Moment Search 更新なし（最新）"
    } else {
        $title = "AZKi Moment Search 更新完了"
    }

    $summaryParts = @()
    if ($null -ne $fetchOk) { $summaryParts += "新規字幕 ${fetchOk}件" }
    if ($null -ne $streams) { $summaryParts += "配信 ${streams}本" }
    if ($elapsedText) { $summaryParts += $elapsedText }
    if ($summaryParts.Count -gt 0) {
        $lines += ($summaryParts -join " / ")
    }
    if ($deployInfo) {
        $lines += $deployInfo
    }
    if ($warnings.Count -gt 0) {
        $lines += ("注意: " + ($warnings -join "・"))
    }
} else {
    $title = "AZKi Moment Search 更新失敗"
    if ($buildFailed) {
        $lines += "build に失敗しました（output/daily_log.txt を確認してください）"
    } else {
        $lines += "終了コード ${exitCode}（output/daily_log.txt・publish_log.txt を確認してください）"
    }
    if ($warnings.Count -gt 0) {
        $lines += ("注意: " + ($warnings -join "・"))
    }
}

$body = if ($lines.Count -gt 0) { $lines -join "`n" } else { "output/daily_log.txt を確認してください。" }
if ($NotifyOnly) {
    $title = "[テスト] $title"
}

Show-Toast -Title $title -Body $body
exit $exitCode
