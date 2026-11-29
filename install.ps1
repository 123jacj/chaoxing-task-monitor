# chaoxing-task-monitor - one-line installer (Windows PowerShell)
#
#   irm https://raw.githubusercontent.com/123jacj/chaoxing-task-monitor/main/install.ps1 | iex
#   # or via jsDelivr (faster in CN):
#   irm https://cdn.jsdelivr.net/gh/123jacj/chaoxing-task-monitor@main/install.ps1 | iex
#
# What it does:
#   1. clone/update the skill into your agent skills dir (~/.workbuddy/skills by default)
#   2. install python deps (playwright + msedge channel) if missing
#   3. create a runnable project instance (~/chaoxing-auto by default)
#   4. print the next step (setup.py --guide)
#
# Options (pass as env vars when using irm|iex):
#   $env:CX_SKILLS_DIR = "D:\skills"      # override skills dir
#   $env:CX_PROJECT    = "D:\cx-auto"     # override runnable project dir
#   $env:CX_NO_DEPS    = "1"              # skip pip install
#   $env:CX_PYTHON     = "C:\...\python.exe"

$ErrorActionPreference = 'Continue'
$Repo = 'https://github.com/123jacj/chaoxing-task-monitor.git'
$Name = 'chaoxing-task-monitor'

function Say($msg) { Write-Host "[cx] $msg" -ForegroundColor Cyan }
function Warn($msg) { Write-Host "[cx] $msg" -ForegroundColor Yellow }
function Fail($msg) { Write-Host "[cx] $msg" -ForegroundColor Red; exit 1 }

# ---------- locate skills dir ----------
$skillsDir = $env:CX_SKILLS_DIR
if (-not $skillsDir) {
  $candidates = @(
    (Join-Path $HOME '.workbuddy\skills'),
    (Join-Path $HOME '.dsh\skills'),
    (Join-Path $HOME '.claude\skills')
  )
  foreach ($c in $candidates) { if (Test-Path $c) { $skillsDir = $c; break } }
  if (-not $skillsDir) { $skillsDir = Join-Path $HOME '.workbuddy\skills' }
}
if (-not (Test-Path $skillsDir)) { New-Item -ItemType Directory -Force -Path $skillsDir | Out-Null }
Say "skills dir : $skillsDir"

# ---------- clone or update ----------
$target = Join-Path $skillsDir $Name
if (Test-Path (Join-Path $target '.git')) {
  Say "updating existing skill ..."
  git -C $target pull --ff-only 2>&1 | Out-Null
  if ($LASTEXITCODE -ne 0) { Warn "git pull failed, keep current version" }
} else {
  if (-not (Get-Command git -ErrorAction SilentlyContinue)) { Fail "git not found, please install Git first" }
  Say "cloning into $target ..."
  git clone --depth 1 $Repo $target 2>&1 | Out-Null
  if ($LASTEXITCODE -ne 0) { Fail "git clone failed (exit $LASTEXITCODE)" }
}
if (-not (Test-Path (Join-Path $target 'scripts\init_project.py'))) { Fail "clone incomplete: scripts/init_project.py missing" }
Say "skill ready: $target"

# ---------- python ----------
$py = $env:CX_PYTHON
if (-not $py) {
  $pyCmd = Get-Command python -ErrorAction SilentlyContinue
  if ($pyCmd) { $py = $pyCmd.Source }
  elseif (Get-Command python3 -ErrorAction SilentlyContinue) { $py = (Get-Command python3).Source }
}
if (-not $py) { Fail "python not found, install Python 3.10+ first (or set CX_PYTHON)" }
Say "python     : $py"

# ---------- deps ----------
if ($env:CX_NO_DEPS -ne '1') {
  $has = (& $py -c "import playwright; print('ok')" 2>$null)
  if ($has -ne 'ok') {
    Say "installing playwright ..."
    & $py -m pip install --quiet --disable-pip-version-check playwright 2>&1 | Out-Null
  } else {
    Say "playwright already installed"
  }
  Say "ensuring msedge channel ..."
  & $py -m playwright install msedge 2>&1 | Out-Null
  if ($LASTEXITCODE -ne 0) { Warn "msedge channel failed; run: $py -m playwright install msedge" }
  # 章节测验题面解密依赖（缺失时测验会被跳过，其余功能不受影响）
  $hasDec = (& $py -c "import fontTools, PIL, numpy; print('ok')" 2>$null)
  if ($hasDec -ne 'ok') {
    Say "installing fonttools/pillow/numpy (quiz decoding) ..."
    & $py -m pip install --quiet --disable-pip-version-check fonttools pillow numpy 2>&1 | Out-Null
  }
} else {
  Warn "skip dependency install (CX_NO_DEPS=1)"
}

# ---------- runnable project ----------
$proj = $env:CX_PROJECT
if (-not $proj) { $proj = Join-Path $HOME 'chaoxing-auto' }
if (-not (Test-Path $proj)) { New-Item -ItemType Directory -Force -Path $proj | Out-Null }
Say "project dir: $proj"
Push-Location (Join-Path $target 'scripts')
& $py init_project.py $proj 2>&1 | Out-Null
Pop-Location
Say "project initialized: $proj"

# ---------- next steps ----------
Write-Host ""
Write-Host "  Installed. Next steps:" -ForegroundColor Green
Write-Host "    cd `"$proj`""
Write-Host "    $py setup.py --guide      # what you need to prepare"
Write-Host "    $py setup.py              # 14 settings (time window / speed / AI key ...)"
Write-Host "    $py login_once.py         # log in once in a real browser window"
Write-Host "    $py scan.py               # first scan (baseline)"
Write-Host "    $py daily.py --auto-plan --dry-run"
Write-Host ""
Write-Host "  Skill registered at: $target (agent reads its SKILL.md)" -ForegroundColor Green
