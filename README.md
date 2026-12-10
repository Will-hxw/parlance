# Parlance

极简、纯本地的 Windows 实时双语会议翻译与 AI 会议参谋桌面端。

支持 **麦克风 + Windows WASAPI 系统内录双路 / 线下会议室单麦多人声纹分离**、**Soniox 零延迟实时双向译文草稿 + AI 顺句纠偏意译**、**单句原声 WAV 重听**、**增量参谋 / 层次脉络 Memory / 全知对话与看图** 以及 **终极复盘报告（即 ZIP 完整档案核心报告）**。所有录音、数据库与 API Key 仅留存本机。

---

## 工作台结构

| 区域 | 功能 | 模型槽位与思考策略 |
| :--- | :--- | :--- |
| **左列 · 时间线** | 实时双语转写（Soniox 零延迟双向译文秒上屏 + 约 1 秒顺句纠偏意译）、线上双路与线下多人声纹分离、单句原声回放与重听 | `stt` + 槽位 1 (`deepseek-flash` 非思考极速) + 槽位 4 (`qwen3.5-omni-plus`) |
| **中列 · 参谋 / 脉络 / 复盘** | **参谋**（纯主动把关、最新淡金黄高亮、不同事情分块拆解、潜台词与跨全场矛盾内置、0~N 句地道 easy 中英双语追问）、**脉络 Memory**（每 5 分钟过滤垃圾时间 + 主题聚类可回绕合并 + 语义微标 + 点时间跳左栏）、**终极专业复盘 Report**（= ZIP `01` 报告） | 槽位 2 (`deepseek-flash`，全员 `max` 最高思考强度，隔离私聊防污染) |
| **右列 · 对话** | 全知会议助手（≤ 7.5 万字直接全量原文吃满 DeepSeek KV Cache；超长大会自动开启两阶段渐进式披露工具调阅早期整段原文）、引用发言与 `Ctrl+V` 贴图多轮追问 | 槽位 3 (`deepseek-flash` 原生读图 + `max` 最高思考强度) |
| **背景资料** | 会议信息与术语表支持一键「复制 JSON / 粘贴 JSON」；上传文档（`PDF / DOCX / MD / TXT`）后台自动详细 AI 整理转写进 L1 底层记忆（界面清爽隐藏明文） | 同时增强 STT 声学识别、左列纠偏、脉络、参谋、全知对话与终极复盘 |

### 终极复盘与一键打包（ZIP）

在「复盘」页点击 **生成报告** 或直接点击 **打包 ZIP**，AI 基于**全部改良修复后的录音实录、背景文档、层次脉络 Memory、全部参谋历史与全部对话记录**生成最终版专业 Report，并直接写入 ZIP 归档：
- `01_完整会议总结报告.md`（与「复盘」页完全一致的最终专业 Report）
- `02_完整双语实录.md`（按时间轴排版的原文与译文全记录）
- `03_会议信息与术语表.md`（本场元信息、参会人统计与术语表）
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
    "provider": "deepseek",
    "protocol": "openai",
    "base_url": "https://api.deepseek.com",
    "api_key": "YOUR_API_KEY",
    "model": "deepseek-flash"
  },
  "llm_vision": {
    "provider": "deepseek",
    "protocol": "openai",
    "base_url": "https://api.deepseek.com",
    "api_key": "YOUR_API_KEY",
    "model": "deepseek-flash"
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
