# Parlance

轻量极简的 Windows 本地实时双语会议翻译与 AI 会议参谋桌面端。

支持 **麦克风 + Windows WASAPI 系统内录双路采集**、**口音同音纠偏与语境意译**、**单句原声 WAV 重听**、**实时参谋 / 脉络 / 复盘** 与 **独立多模态对话（支持 `Ctrl+V` 贴图多轮追问）**。所有录音、数据库与 API Key 仅保存在本机。

---

## 工作台结构

| 区域 | 功能 | 对应模型槽位 |
| :--- | :--- | :--- |
| **左列 · 时间线** | 实时双语转写、说话人区分、口音纠偏意译、单句原声重听 | `stt` + 槽位 1 (`llm_refine`) + 槽位 4 (`llm_audio`) |
| **中列 · 参谋** | 客观洞察与可照念英文追问、滚动脉络、会后深度复盘 | 槽位 2 (`llm_advisor`)，隔离私聊防事实污染 |
| **右列 · 对话** | 自由提问、引用发言、`Ctrl+V` 贴图多轮追问 | 槽位 3 (`llm_vision`)，单向同步全场与参谋卡片 |
| **背景资料** | 纯文文档（`PDF / DOCX / MD / TXT`）+ 术语表注入 | 同时增强 STT 声学识别、左列纠偏与两列参谋 |

---

## 快速开始

### 方式一：便携版（免环境，解压即用）

1. 下载并解压 `Parlance-Windows-Portable.zip`。
2. 双击 `Parlance.exe` 启动桌面窗口（无黑框）。
3. 点击右上角设置图标填入你的 API Key 并一键「测通」即可开始使用；需要完全结束后台进程时点击最右下角「退出」。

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

# 3. 启动（任选其一）
# 双击根目录「启动会议AI.vbs」（无黑框桌面窗口）或「start.bat」
```

如需彻底关闭后台服务，直接点击界面最右下角「退出」（或双击根目录 `停止后台服务.bat`）。

---

## 配置文件（JSON）

项目根目录提供完整模板 [`settings.example.json`](./settings.example.json)。你可以任选以下一种方式配置：

- **界面配置（推荐）**：启动后点右上角设置图标填写并一键「测通」，自动保存至 `data/settings.json`。
- **JSON 文件配置**：复制 `settings.example.json` 为根目录的 `settings.json`（或 `data/settings.json`），填入 `api_key` 与 `base_url`：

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
    "provider": "minimax",
    "protocol": "openai",
    "base_url": "https://api.minimaxi.com/v1",
    "api_key": "YOUR_API_KEY",
    "model": "MiniMax-M4"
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

> 所有支持 OpenAI 兼容协议、Gemini 协议或 Anthropic 协议的官方与中转接口均可自由修改 `base_url`、`model` 与 `api_key`。  
> `settings.json` 与 `data/` 已列入 `.gitignore`，切勿提交真实密钥。

---

## 本地测试

```powershell
cd backend
.venv\Scripts\pytest.exe -v
```

## License

MIT
