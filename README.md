# Parlance

极简、纯本地的 Windows 实时双语会议翻译与 AI 会议参谋桌面端。

支持 **麦克风 + Windows WASAPI 系统内录双路采集**、**口音纠偏与口语化意译**、**单句原声 WAV 重听**、**增量参谋 / 纵轴脉络 / 综合复盘**、**独立多模态贴图对话** 以及 **一键打包导出完整会议档案（ZIP）**。所有录音、数据库与 API Key 仅留存本机。

---

## 工作台结构

| 区域 | 功能 | 模型槽位 |
| :--- | :--- | :--- |
| **左列 · 时间线** | 实时双语转写、说话人区分与整场一键合并、口音纠偏意译、单句原声回放与重听 | `stt` + 槽位 1 (`llm_refine`) + 槽位 4 (`llm_audio`) |
| **中列 · 参谋** | 增量水位线参谋（带录音区间跳转与可照念英文追问）、按时间推进的纵轴逻辑脉络、综合深度复盘与全资产 ZIP 打包导出 | 槽位 2 (`llm_advisor`)，默认开启深度思考且隔离私聊防污染 |
| **右列 · 对话** | 自由提问、引用发言、`Ctrl+V` 粘贴 PPT / 屏幕截图多轮追问 | 槽位 3 (`llm_vision`)，单向只读全场与参谋卡片 |
| **背景资料** | 纯文文档（`PDF / DOCX / MD / TXT`）一键提炼摘要与专业术语表 | 同时增强 STT 声学识别、左列纠偏与两列参谋 |

### 一键打包导出（ZIP）

在「复盘」页点击 **打包 ZIP**，自动生成整场会议归档压缩包：
- `01_完整会议总结报告.md`（综合实录、参谋、脉络、复盘、对话与背景资料生成的最终报告）
- `02_完整双语实录.md`（按时间轴排版的原文与译文全记录）
- `03_会议信息与术语表.md`（本场元信息、参会人映射与术语表）
- `04_完整会议录音.mp3`（双轨对齐混音 MP3；本机未安装 ffmpeg 时自动降级无损 WAV）
- `05_背景文档与截图/` + `06_原始数据备份.json`

---

## 快速开始

### 方式一：Windows 便携版（推荐，免环境解压即用）

1. 前往 [Releases](https://github.com/Will-hxw/parlance/releases/latest) 下载 `Parlance-Windows-Portable.zip` 并完整解压（包内仅含 `Parlance.exe`、`_internal/`、`使用说明.txt`，零预设隐私数据）。
2. 双击 `Parlance.exe` 秒开独立桌面窗口（无黑框，免装 Python / Node.js）。
3. 点击右上角设置图标填入你的 API Key 并一键「测通」即可开始使用；需要彻底结束后台进程时点击界面最右下角「退出」。

### 方式二：源码运行（Windows 10/11）

环境要求：Python 3.12（`uv`）、Node.js 20+（`pnpm`）。

```powershell
# 1. 安装后端依赖
cd backend
uv sync --python 3.12

# 2. 构建前端
cd ../frontend
pnpm install
pnpm build

# 3. 启动（无黑框独立窗口）
# 双击根目录「启动会议AI.vbs」或「start.bat」
```

如需彻底退出后台服务，直接点击客户端最右下角「退出」（或双击根目录 `停止后台服务.bat`）。

---

## API 与配置文件

推荐在客户端右上角「设置」中可视化填写并一键「测通」（自动保存至 `data/settings.json`）；也可复制根目录模板 [`settings.example.json`](./settings.example.json) 为 `settings.json` 使用：

```json
{
  "proxy_url": "",
  "stt": {
    "provider": "soniox",
    "api_key": "YOUR_STT_API_KEY",
    "rt_model": "stt-rt-v6",
    "async_model": "stt-async-v6"
  },
  "llm_refine": {
    "provider": "deepseek",
    "protocol": "openai",
    "base_url": "https://api.deepseek.com",
    "api_key": "YOUR_API_KEY",
    "model": "deepseek-flash"
  },
  "llm_advisor": {
    "provider": "minimax",
    "protocol": "openai",
    "base_url": "https://api.minimaxi.com/v1",
    "api_key": "YOUR_API_KEY",
    "model": "MiniMax-M4"
  },
  "llm_vision": {
    "provider": "minimax",
    "protocol": "openai",
    "base_url": "https://api.minimaxi.com/v1",
    "api_key": "YOUR_API_KEY",
    "model": "MiniMax-M4"
  },
  "llm_audio": {
    "provider": "dashscope_qwen",
    "protocol": "openai",
    "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
    "api_key": "YOUR_API_KEY",
    "model": "qwen3.5-omni-plus"
  }
}
```

> 支持任意 OpenAI 兼容协议、Gemini 协议或 Anthropic 协议的官方及中转接口，可自由修改 `base_url`、`model` 与 `api_key`。  
> 代理留空时，国内主流官方 API（DeepSeek / MiniMax / 阿里云百炼 / Kimi / 智谱等）自动直连，绕开本地系统代理以降低延迟并避免断流；海外接口继续走系统代理。  
> `settings.json` 与 `data/` 已列入 `.gitignore`，切勿提交真实密钥。

---

## 打包与测试

```powershell
# 运行后端单元测试
cd backend
.venv\Scripts\pytest.exe -v

# 重新构建 Windows 极简便携版（输出至 release/Parlance-Windows-Portable.zip）
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build_portable.ps1
```

## License

MIT
