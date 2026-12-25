# Runs one catalog update: pull config changes, crawl/match/publish, push to GitHub Pages.
# Invoked by Windows Task Scheduler (see install-task.ps1). Plan §4.6.1.
$ErrorActionPreference = "Continue"
$repo = Split-Path -Parent $PSScriptRoot
Set-Location $repo

# Publish only from main. If this folder is switched to another branch (e.g. to work on the phone indexer),
# skip the run instead of publishing that branch's code to every TV. Do side work in a separate worktree.
$branch = (git -C $repo branch --show-current 2>$null | Out-String).Trim()
if ($branch -ne "main") {
    $shown = if ($branch) { $branch } else { "a detached commit" }
    "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') skipped: folder is on $shown, not main" |
        Add-Content (Join-Path $repo "logs\scheduled.log")
    exit 0
}

$lock = Join-Path $repo "data\run.lock"
if (Test-Path $lock) {
    $age = (Get-Date) - (Get-Item $lock).LastWriteTime
    if ($age.TotalMinutes -lt 60) { exit 0 }   # another run is active
}
New-Item -ItemType File -Force -Path $lock | Out-Null

try {
    # lower our priority so the PC stays responsive
    (Get-Process -Id $PID).PriorityClass = "BelowNormal"
    git -C $repo pull --ff-only --quiet 2>&1 | Out-Null
    # Exclusive/On Demand episodes (config/sources.yaml, id: ondemand): start their file server when it isn't running.
    # A second copy can't take the port, so starting it twice does no harm.
    $od = Select-String -Path "$repo\config\sources.yaml" -Pattern 'base_url: http://([\d.]+):(\d+)/' | Select-Object -First 1
    if ($od) {
        $odIp, $odPort = $od.Matches[0].Groups[1].Value, $od.Matches[0].Groups[2].Value
        if (-not (Get-NetTCPConnection -State Listen -LocalPort $odPort -ErrorAction SilentlyContinue)) {
            Start-Process -WindowStyle Hidden "$repo\.venv\Scripts\python.exe" "`"$repo\scripts\ondemand_server.py`" --bind $odIp --port $odPort"
            Start-Sleep -Seconds 3
        }
    }
    & "$repo\.venv\Scripts\python.exe" -m catalog run --budget-minutes 20 *>> (Join-Path $repo "logs\scheduled.log")
}
finally {
    Remove-Item $lock -ErrorAction SilentlyContinue
    # keep 14 days of logs
    Get-ChildItem (Join-Path $repo "logs") -Filter "run-*.log" | Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-14) } | Remove-Item -ErrorAction SilentlyContinue
}
