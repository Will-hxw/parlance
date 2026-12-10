$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$FrontendDir = Join-Path $Root "frontend"
$BackendDir = Join-Path $Root "backend"
$ReleaseDir = Join-Path $Root "release"
$BuildDir = Join-Path $Root "build"
$DistBundle = Join-Path $ReleaseDir "Parlance"
$ZipPath = Join-Path $ReleaseDir "Parlance-Windows-Portable.zip"
$PythonExe = Join-Path $BackendDir ".venv\Scripts\python.exe"

Write-Host "[1/5] Building production frontend..."
Push-Location $FrontendDir
pnpm build
Pop-Location

Write-Host "[2/5] Generating native Windows app icon..."
New-Item -ItemType Directory -Force -Path $BuildDir | Out-Null
$IconPath = Join-Path $BuildDir "parlance.ico"
& $PythonExe -c "from PIL import Image, ImageDraw; img = Image.new('RGBA', (256, 256), (0,0,0,0)); d = ImageDraw.Draw(img); d.rounded_rectangle([8,8,248,248], radius=64, fill=(17,19,24,255)); d.rounded_rectangle([66,104,86,152], radius=10, fill=(255,255,255,255)); d.rounded_rectangle([102,72,122,184], radius=10, fill=(255,255,255,255)); d.rounded_rectangle([138,88,158,168], radius=10, fill=(255,255,255,255)); d.rounded_rectangle([174,112,194,144], radius=10, fill=(255,255,255,255)); img.save(r'$IconPath', format='ICO', sizes=[(16,16),(32,32),(48,48),(64,64),(128,128),(256,256)])"

Write-Host "[3/5] Running PyInstaller to bundle zero-dependency Parlance.exe..."
if (Test-Path $ReleaseDir) { Remove-Item -Recurse -Force $ReleaseDir }
New-Item -ItemType Directory -Force -Path $ReleaseDir | Out-Null

Push-Location $BackendDir
$PyInstallerExe = Join-Path $BackendDir ".venv\Scripts\pyinstaller.exe"
if (-not (Test-Path $PyInstallerExe)) {
    uv pip install pyinstaller
}

& $PyInstallerExe `
    --noconfirm `
    --clean `
    --onedir `
    --noconsole `
    --name "Parlance" `
    --icon "$IconPath" `
    --distpath "$ReleaseDir" `
    --workpath "$BuildDir\pyinstaller" `
    --specpath "$BuildDir" `
    --paths "$BackendDir" `
    --add-data "$FrontendDir\dist;frontend\dist" `
    --collect-all "pyaudiowpatch" `
    --hidden-import "uvicorn.logging" `
    --hidden-import "uvicorn.loops" `
    --hidden-import "uvicorn.loops.auto" `
    --hidden-import "uvicorn.protocols" `
    --hidden-import "uvicorn.protocols.http" `
    --hidden-import "uvicorn.protocols.http.auto" `
    --hidden-import "uvicorn.protocols.websockets" `
    --hidden-import "uvicorn.protocols.websockets.auto" `
    --hidden-import "uvicorn.lifespan" `
    --hidden-import "uvicorn.lifespan.on" `
    --hidden-import "app.main" `
    desktop_entry.py
Pop-Location

Write-Host "[4/5] Copying clean user config template & helper scripts (ZERO private data)..."
Copy-Item (Join-Path $Root "settings.example.json") (Join-Path $DistBundle "settings.example.json")
Copy-Item (Join-Path $Root "停止后台服务.bat") (Join-Path $DistBundle "停止Parlance.bat")

$QuickStart = @"
Parlance · 实时双语会议翻译与 AI 会议参谋（Windows 便携版）
============================================================

一、三步开箱即用（免安装 Python / Node.js）
1. 双击 Parlance.exe 启动桌面客户端（无黑框，自动弹出独立窗口）。
2. 点击右上角齿轮「设置」，填入你的 API Key 并点「测通」即可使用；
   或者直接把同目录的 settings.example.json 复制重命名为 settings.json，
   用记事本填入 base_url / api_key / model 后重启 Parlance.exe。
3. 如需彻底退出后台服务，双击 停止Parlance.bat。

二、隐私说明
- 本压缩包不包含任何预设密钥、历史记录或个人数据。
- 运行后产生的录音、会议数据库与配置仅保存在本目录 data\ 文件夹内。
"@
[System.IO.File]::WriteAllText((Join-Path $DistBundle "使用说明.txt"), $QuickStart, [System.Text.UTF8Encoding]::new($false))

# Guarantee zero private data inside portable bundle
$BundleDataDir = Join-Path $DistBundle "data"
if (Test-Path $BundleDataDir) { Remove-Item -Recurse -Force $BundleDataDir }

Write-Host "[5/5] Creating portable ZIP archive..."
Compress-Archive -Path $DistBundle -DestinationPath $ZipPath -Force
$SizeMB = [Math]::Round((Get-Item $ZipPath).Length / 1MB, 1)
Write-Host "Done! Portable package ready: $ZipPath ($SizeMB MB)"
