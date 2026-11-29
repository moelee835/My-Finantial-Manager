# 자산관리 봇 설치 (Windows). 저장소 폴더에서 PowerShell로 실행:
#   powershell -ExecutionPolicy Bypass -File scripts\install_windows.ps1
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$py = Get-Command py -ErrorAction SilentlyContinue
if (-not $py) { $py = Get-Command python -ErrorAction SilentlyContinue }
if (-not $py) { throw "Python 3.10 이상이 필요합니다: https://www.python.org/downloads/ (설치 시 'Add to PATH' 체크)" }

if (-not (Test-Path ".venv")) { & $py.Source -m venv .venv }
& .\.venv\Scripts\python.exe -m pip install --upgrade pip -q
& .\.venv\Scripts\python.exe -m pip install -e . -q

if (-not (Test-Path ".env")) { Copy-Item ".env.example" ".env" }
if (-not (Test-Path "config\portfolio.yaml")) { Copy-Item "config\portfolio.example.yaml" "config\portfolio.yaml" }

# 로그인 시 자동 시작 (작업 스케줄러)
$bat = Join-Path $Root "scripts\run_bot_windows.bat"
$action = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$bat`"" -WorkingDirectory $Root
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
            -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName "FinAgentBot" -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null

Write-Host ""
Write-Host "설치 완료. 다음 단계:" -ForegroundColor Green
Write-Host "  1) notepad .env                     (키/토큰 입력)"
Write-Host "  2) notepad config\portfolio.yaml    (계좌/목표 비중 입력)"
Write-Host "  3) .venv\Scripts\fin-agent doctor   (설정 점검 + 키움에 등록할 공인 IP 확인)"
Write-Host "  4) Start-ScheduledTask FinAgentBot  (지금 시작, 이후 로그인 때마다 자동 시작)"
Write-Host "  로그: data\bot.log"
