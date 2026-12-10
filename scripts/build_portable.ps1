$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$FrontendDir = Join-Path $Root "frontend"
$BackendDir = Join-Path $Root "backend"
$ReleaseDir = Join-Path $Root "release"
$BuildDir = Join-Path $Root "build"
$DistBundle = Join-Path $ReleaseDir "Parlance"
$ZipPath = Join-Path $ReleaseDir "Parlance-Windows-Portable.zip"
$PythonExe = Join-Path $BackendDir ".venv\Scripts\python.exe"

function Invoke-Checked {
    param(
        [Parameter(Mandatory = $true)][string]$Label,
        [Parameter(Mandatory = $true)][scriptblock]$Action
    )
    $global:LASTEXITCODE = 0
    & $Action
    if ($LASTEXITCODE -ne 0) {
        throw "$Label failed with exit code $LASTEXITCODE"
    }
}

if (-not (Test-Path $PythonExe)) {
    throw "Backend virtualenv python not found: $PythonExe"
}

Write-Host "[1/5] Building production frontend (clean dist + strict exit check)..."
$FrontendDist = Join-Path $FrontendDir "dist"
if (Test-Path $FrontendDist) { Remove-Item -Recurse -Force $FrontendDist }
Push-Location $FrontendDir
try {
    Invoke-Checked "Frontend build (pnpm build)" { pnpm build }
} finally {
    Pop-Location
}
if (-not (Test-Path (Join-Path $FrontendDist "index.html"))) {
    throw "Frontend build did not produce dist\index.html"
}

Write-Host "[2/5] Generating native Windows app icon..."
New-Item -ItemType Directory -Force -Path $BuildDir | Out-Null
$IconPath = Join-Path $BuildDir "parlance.ico"
Invoke-Checked "Generate app icon" {
    & $PythonExe -c "from PIL import Image, ImageDraw; img = Image.new('RGBA', (256, 256), (0,0,0,0)); d = ImageDraw.Draw(img); d.rounded_rectangle([8,8,248,248], radius=64, fill=(17,19,24,255)); d.rounded_rectangle([66,104,86,152], radius=10, fill=(255,255,255,255)); d.rounded_rectangle([102,72,122,184], radius=10, fill=(255,255,255,255)); d.rounded_rectangle([138,88,158,168], radius=10, fill=(255,255,255,255)); d.rounded_rectangle([174,112,194,144], radius=10, fill=(255,255,255,255)); img.save(r'$IconPath', format='ICO', sizes=[(16,16),(32,32),(48,48),(64,64),(128,128),(256,256)])"
}

Write-Host "[3/5] Running PyInstaller to bundle zero-dependency Parlance.exe..."
if (Test-Path $ReleaseDir) { Remove-Item -Recurse -Force $ReleaseDir }
New-Item -ItemType Directory -Force -Path $ReleaseDir | Out-Null

Push-Location $BackendDir
try {
    $PyInstallerExe = Join-Path $BackendDir ".venv\Scripts\pyinstaller.exe"
    if (-not (Test-Path $PyInstallerExe)) {
        Invoke-Checked "Install PyInstaller into venv" { uv pip install --python $PythonExe pyinstaller }
    }

    Invoke-Checked "PyInstaller bundle" {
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
            --add-data "$FrontendDist;frontend\dist" `
            --collect-all "pyaudiowpatch" `
            --collect-data "docx" `
            --collect-data "certifi" `
            --hidden-import "socksio" `
            --hidden-import "multipart" `
            --hidden-import "uvicorn.logging" `
            --hidden-import "uvicorn.loops" `
            --hidden-import "uvicorn.loops.auto" `
            --hidden-import "uvicorn.protocols" `
            --hidden-import "uvicorn.protocols.http" `
            --hidden-import "uvicorn.protocols.http.auto" `
            --hidden-import "uvicorn.protocols.http.h11_impl" `
            --hidden-import "uvicorn.protocols.websockets" `
            --hidden-import "uvicorn.protocols.websockets.auto" `
            --hidden-import "uvicorn.protocols.websockets.websockets_impl" `
            --hidden-import "uvicorn.lifespan" `
            --hidden-import "uvicorn.lifespan.on" `
            --hidden-import "app.main" `
            desktop_entry.py
    }
} finally {
    Pop-Location
}

if (-not (Test-Path (Join-Path $DistBundle "Parlance.exe"))) {
    throw "PyInstaller finished without producing Parlance.exe"
}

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
   - 槽位 1 · 纠偏意译（左列时间线）：推荐 DeepSeek deepseek-flash（非思考极速约 1 秒顺句纠偏 + Soniox 原生实时译文秒上屏）；
   - 槽位 2 · 参谋复盘（中列主动把关参谋、降噪主题脉络 Memory、7 节终极复盘 Report）：推荐 DeepSeek deepseek-flash（最高强度 max 深度思考 + 大 max_tokens）；
   - 槽位 3 · 对话与看图（右列全知对话与 Ctrl+V 贴图）：推荐 DeepSeek deepseek-flash（原生读图 + max 思考 + 全量吃满 KV Cache + 超长会/长文档渐进式披露工具）；
     （槽位 1/2/3 共用同一个 DeepSeek Key 时，填完槽位 1 点右上角「复用槽位 1 Key 到槽位 2/3」即可一键填好）
   - 槽位 4 · 原声重听（单句 WAV 听音复核）：推荐阿里云百炼 qwen3.5-omni-plus 或 Google Gemini Flash（选填，不填也可正常使用核心功能）。

【三、开会使用流程】
1. 选音频源（顶栏中间按钮）
   - 线上会议戴耳机：选「双路」，关闭「外放防回声」；
   - 线上会议电脑外放：选「双路」，开启「外放防回声」；
   - 线下会议室多人围坐：选「线下麦」，单麦自动按声纹区分多位现场说话人。
   * 蓝牙耳机提示：建议系统声音选蓝牙立体声、麦克风选电脑内置麦或外接 USB 麦，避免触发低音质免提模式。
2. 会前注入资料（顶栏「资料」）
   - 支持右上角一键「复制 JSON」与「粘贴 JSON」快速无损复用会议背景信息与术语表；
   - 上传纯文背景文档（PDF / DOCX / MD / TXT）后，后台 AI 自动完成详细整理转写并注入 L1 底层记忆（界面保持清爽不刷明文）；也可点「AI 提炼」一键抽出专业术语表。
3. 会中高频操作
   - 点击时间线上的说话人标签（如 Speaker 1）：可改名、设角色，若出现重复编号可一键「整场合并」；
   - 中列「参谋」（纯主动把关）：听糊涂、准备提问或想把关时点「理清 & 把关」，基于全场实录、详细文档、脉络与过往参谋，按事件拆成极简两块：逻辑链条剖析（潜台词与风险内置）+ 0~N 个地道 easy 中英文追问（最新一张淡金黄高亮）；
   - 中列「脉络」（会议核心 Memory）：每 5 分钟自动过滤闲聊垃圾时间并按议题聚类更新（绕回旧议题自动归并，点击任意时间胶囊直跳左栏原文）；
   - 右列「对话」：全知助手随时回答全场早期细节（回复里的 [MM:SS] 均可直接点击跳左栏原文）或 Ctrl+V 贴图解读；
   - 中列「复盘」页：会后点「生成报告」流式产出终极专业 Report，点「打包 ZIP」一键导出：
     01_完整会议总结报告.md（即本份终极复盘报告）+ 02_完整双语实录.md + 03_会议信息与术语表.md + 04_完整会议录音.mp3 + 05_背景文档与截图 + 06_原始数据备份.json。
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
