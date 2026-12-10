@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo ============================================================
echo   会议 AI · 个人实时双语翻译与 AI 会议参谋桌面客户端
echo ============================================================

if not exist "backend\.venv\Scripts\python.exe" (
  echo [1/3] 首次运行：正在初始化 Python 3.12 后端环境...
  pushd backend
  uv sync --python 3.12
  popd
)

if not exist "frontend\dist\index.html" (
  echo [2/3] 首次运行：正在构建前端界面...
  pushd frontend
  call pnpm install
  call pnpm build
  popd
)

:: Check if backend is already running on 127.0.0.1:8765
powershell -NoProfile -Command "try { $r = Invoke-WebRequest -Uri 'http://127.0.0.1:8765/api/health' -UseBasicParsing -TimeoutSec 1; if ($r.StatusCode -eq 200) { exit 0 } else { exit 1 } } catch { exit 1 }"
if %errorlevel%==0 (
  echo [提示] 本地后台服务已在运行，正在直接打开桌面窗口...
  call :open_window
  goto :eof
)

echo [3/3] 正在启动本地服务 http://127.0.0.1:8765 ...
echo 提示：关闭本窗口即停止后台服务；平时最小化即可，刷新窗口不会中断录音。
echo       （如需完全无黑框启动，可直接双击「启动会议AI.vbs」）
echo.

:: Wait until /api/health returns 200 (up to 25s), then open clean desktop app window
start "" /b powershell -NoProfile -WindowStyle Hidden -Command "$url='http://127.0.0.1:8765'; for ($i=0; $i -lt 80; $i++) { try { $r = Invoke-WebRequest -Uri ($url + '/api/health') -UseBasicParsing -TimeoutSec 1; if ($r.StatusCode -eq 200) { break } } catch {}; Start-Sleep -Milliseconds 300 }; $browser = (Get-Command msedge.exe -ErrorAction SilentlyContinue).Source; if (-not $browser -and (Test-Path 'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe')) { $browser = 'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe' }; if (-not $browser -and (Test-Path 'C:\Program Files\Microsoft\Edge\Application\msedge.exe')) { $browser = 'C:\Program Files\Microsoft\Edge\Application\msedge.exe' }; if (-not $browser -and (Test-Path 'C:\Program Files\Google\Chrome\Application\chrome.exe')) { $browser = 'C:\Program Files\Google\Chrome\Application\chrome.exe' }; if ($browser) { Start-Process $browser -ArgumentList @('--app=' + $url, '--window-size=1440,860') } else { Start-Process $url }"

cd /d "%~dp0backend"
.venv\Scripts\uvicorn.exe app.main:app --host 127.0.0.1 --port 8765
goto :eof

:open_window
powershell -NoProfile -WindowStyle Hidden -Command "$url='http://127.0.0.1:8765'; $browser = (Get-Command msedge.exe -ErrorAction SilentlyContinue).Source; if (-not $browser -and (Test-Path 'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe')) { $browser = 'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe' }; if (-not $browser -and (Test-Path 'C:\Program Files\Microsoft\Edge\Application\msedge.exe')) { $browser = 'C:\Program Files\Microsoft\Edge\Application\msedge.exe' }; if (-not $browser -and (Test-Path 'C:\Program Files\Google\Chrome\Application\chrome.exe')) { $browser = 'C:\Program Files\Google\Chrome\Application\chrome.exe' }; if ($browser) { Start-Process $browser -ArgumentList @('--app=' + $url, '--window-size=1440,860') } else { Start-Process $url }"
endlocal
