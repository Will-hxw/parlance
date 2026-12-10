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

Write-Host "[4/5] Writing clean Usage Guide (minimal bundle: Parlance.exe + _internal + 使用说明.txt)..."

$QuickStart = @"
Parlance · 实时双语会议翻译与 AI 会议参谋（Windows 便携版）
============================================================

【一、快速启动】
1. 完整解压本压缩包到任意文件夹（注意：_internal 文件夹是程序运行核心，请与 Parlance.exe 保持在同一目录，不要删除）。
2. 双击 Parlance.exe，等待 1~2 秒即会自动弹出独立桌面窗口（全程无黑色命令行窗口，免安装 Python / Node.js）。
   提示：可右键 Parlance.exe →「发送到 → 桌面快捷方式」，以后直接从桌面打开。

【二、首次配置 API（全部在客户端内完成）】
打开客户端后，点击右上角「设置」齿轮图标，依次填入你自己的 API Key 并点「测通」→「保存」即可：

1. 语音 API（负责实时听写与说话人区分）
   - 推荐：Soniox（模型 stt-rt-v6 / stt-async-v6），中英混说与非母语重口音识别极强；
   - 国内直连备选：阿里云百炼（Paraformer）。
   - 代理留空时：国内主流官方 API（DeepSeek / MiniMax / 阿里云百炼等）自动直连，海外接口自动跟随系统代理；如需指定固定代理可在下方填写（如 http://127.0.0.1:7897）。

2. 大模型（四个功能槽位，均支持 OpenAI / Gemini / Claude 兼容协议及任意官方/中转 Base URL）
   - 槽位 1 · 纠偏意译（左列时间线）：推荐 DeepSeek deepseek-flash（高思考兼顾速度与精准纠偏）；
   - 槽位 2 · 参谋复盘（中列参谋、脉络、复盘）：推荐 MiniMax-M4（high 深度思考）；
   - 槽位 3 · 对话与看图（右列自由对话与 Ctrl+V 贴图）：推荐 MiniMax-M4（支持原生读图）；
     （若多个槽位用同一厂商 Key，可点右上角「复用槽位 1 Key 到槽位 2/3」一键填好）
   - 槽位 4 · 原声重听（单句 WAV 听音复核）：推荐阿里云百炼 qwen3.5-omni-plus 或 Google Gemini Flash（选填，不填也可正常使用核心功能）。

【三、开会使用流程】
1. 选音频源（顶栏中间按钮）
   - 线上会议戴耳机：选「双路」，关闭「外放防回声」；
   - 线上会议电脑外放：选「双路」，开启「外放防回声」；
   - 线下会议室：选「麦克风」即可。
   * 蓝牙耳机提示：建议系统声音选蓝牙立体声、麦克风选电脑内置麦或外接 USB 麦，避免触发低音质免提模式。
2. 会前注入资料（顶栏「资料」）
   - 上传纯文背景文档（PDF / DOCX / MD / TXT），点击「AI 提炼」一键生成会议摘要与专业术语表，显著提升听写与翻译准确度。
3. 会中高频操作
   - 点击时间线上的说话人标签（如 Speaker 1）：可改名、设角色，若出现重复编号可一键「整场合并」；
   - 悬停某条发言：可回放原声、重听纠错、让参谋单独拆解/拟追问、引用到右列对话或标星；
   - 右列对话窗：随时提问或直接 Ctrl+V 粘贴屏幕/PPT 截图多轮追问；
   - 中列「复盘」页：点「生成总结」流式输出综合总结报告，点「打包 ZIP」一键导出：
     完整总结报告 MD + 精美双语实录 MD + 会议信息与术语表 MD + 完整混音录音 MP3 + 原始背景文档与截图 + JSON 备份。
     （注：导出 MP3 需要系统装有 ffmpeg；若电脑未安装 ffmpeg，程序会自动无损导出 WAV 格式录音，不影响使用。）

【四、关闭与彻底退出】
- 直接点窗口右上角 X 关闭界面时，后台录音与转写不会中断（防误关）；再次双击 Parlance.exe 可立刻唤回窗口。
- 如需彻底结束后台进程，点击客户端最右下角的「退出」按钮确认即可。

【五、隐私与本地数据】
- 本便携包不含任何预设 API Key、历史记录或个人隐私信息。
- 运行后产生的所有配置、会议数据库、录音与上传资料仅保存在同目录自动生成的 data\ 文件夹内，100% 留存本机。
"@
[System.IO.File]::WriteAllText((Join-Path $DistBundle "使用说明.txt"), $QuickStart, [System.Text.UTF8Encoding]::new($false))

# Guarantee zero private data inside portable bundle
$BundleDataDir = Join-Path $DistBundle "data"
if (Test-Path $BundleDataDir) { Remove-Item -Recurse -Force $BundleDataDir }

Write-Host "[5/5] Creating portable ZIP archive..."
Compress-Archive -Path $DistBundle -DestinationPath $ZipPath -Force
$SizeMB = [Math]::Round((Get-Item $ZipPath).Length / 1MB, 1)
Write-Host "Done! Portable package ready: $ZipPath ($SizeMB MB)"
