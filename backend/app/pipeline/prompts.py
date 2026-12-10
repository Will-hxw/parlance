"""Production prompt templates and resilient Pydantic strict output schemas."""

from __future__ import annotations

from typing import Any, Literal
from pydantic import BaseModel, Field, field_validator


# ───────────────────────── Structured Output Schemas ─────────────────────────

class ExtractedGlossaryItem(BaseModel):
    source_term: str = Field(..., min_length=1)
    target_term: str = ""
    note: str = ""


class ExtractContextSchema(BaseModel):
    background_summary: str = ""
    domain: str = ""
    glossary: list[ExtractedGlossaryItem] = Field(default_factory=list)


class RefineOutputSchema(BaseModel):
    language: Literal["en", "zh", "mixed"] = "en"
    corrected_original: str = Field(..., min_length=1)
    has_correction: bool = False
    correction_reason: str = ""
    semantic_translation: str = Field(..., min_length=1)

    @field_validator("language", mode="before")
    @classmethod
    def _norm_lang(cls, v: Any) -> str:
        s = str(v or "en").strip().lower()
        if s in ("en", "zh", "mixed"):
            return s
        if "zh" in s or "cn" in s:
            return "zh"
        if "en" in s:
            return "en"
        return "mixed"


class RelistenOutputSchema(BaseModel):
    heard_original: str = Field(..., min_length=1)
    audio_correction_note: str = ""
    semantic_translation: str = Field(..., min_length=1)
    confidence: Literal["high", "medium", "low"] = "high"

    @field_validator("confidence", mode="before")
    @classmethod
    def _norm_conf(cls, v: Any) -> str:
        s = str(v or "high").strip().lower()
        return s if s in ("high", "medium", "low") else "medium"


class AdvisorQuestion(BaseModel):
    kind: Literal["unclear", "risk", "contradiction", "followup"] = "followup"
    angle_zh: str = Field(..., min_length=1)
    ask_zh: str = ""
    speakable_en: str = ""

    @field_validator("kind", mode="before")
    @classmethod
    def _norm_kind(cls, v: Any) -> str:
        s = str(v or "followup").strip().lower()
        return s if s in ("unclear", "risk", "contradiction", "followup") else "followup"


class AdvisorTopicSection(BaseModel):
    """
    One distinct matter discussed since the previous advisor check.
    Pure 2-part product taste:
      1) Logic chain summary (with subtext, hidden risks, contradictions naturally woven in)
      2) 0..N bilingual follow-up questions attached directly to this matter.
    """
    title: str = Field(..., min_length=1)
    time_range: str = ""
    start_ms: int = 0
    tldr: str = Field(..., min_length=1)
    logic_points: list[str] = Field(default_factory=list)
    questions: list[AdvisorQuestion] = Field(default_factory=list)
    # Legacy optional field kept only for reading pre-upgrade cards gracefully
    subtext_and_risks: list[str] = Field(default_factory=list)


class AdvisorCardSchema(BaseModel):
    topic_tag: str = "阶段把关"
    insight_zh: str = Field(..., min_length=1)
    sections: list[AdvisorTopicSection] = Field(default_factory=list)
    # Optional card-level questions / legacy fields (kept empty in new v2 output unless cross-topic)
    gaps_and_advice: list[str] = Field(default_factory=list)
    questions: list[AdvisorQuestion] = Field(default_factory=list)
    perspective_zh: str = ""


class DigestNode(BaseModel):
    point: str = Field(..., min_length=1)
    details: list[str] = Field(default_factory=list)
    tag: Literal["", "core", "decision", "risk", "tension", "metric"] = ""

    @field_validator("tag", mode="before")
    @classmethod
    def _norm_tag(cls, v: Any) -> str:
        s = str(v or "").strip().lower()
        mapping = {
            "core": "core",
            "key": "core",
            "main": "core",
            "decision": "decision",
            "consensus": "decision",
            "metric": "metric",
            "data": "metric",
            "number": "metric",
            "risk": "risk",
            "warning": "risk",
            "gap": "risk",
            "tension": "tension",
            "conflict": "tension",
            "debate": "tension",
        }
        return mapping.get(s, "")


class DigestKeyPoint(BaseModel):
    id: str = ""
    topic_index: int = 1
    status: Literal["active", "concluded", "revisited"] = "active"
    stage: str = ""
    start_ms: int = 0
    title: str = ""
    summary: str = ""
    nodes: list[DigestNode] = Field(default_factory=list)
    # Legacy fallback fields (kept for reading older meetings cleanly)
    points: list[str] = Field(default_factory=list)
    speaker: str = ""
    point: str = ""

    @field_validator("status", mode="before")
    @classmethod
    def _norm_status(cls, v: Any) -> str:
        s = str(v or "active").strip().lower()
        return s if s in ("active", "concluded", "revisited") else "active"


class DigestActionItem(BaseModel):
    owner: str = "待定"
    task: str = ""
    deadline: str = "待定"


class LiveDigestSchema(BaseModel):
    has_substantive_update: bool = True
    filtered_noise_note: str = ""
    current_topic: str = "讨论进行中"
    key_points: list[DigestKeyPoint] = Field(default_factory=list)
    anchors: list[str] = Field(default_factory=list)
    # Legacy fields kept optional for backward compatibility
    consensus: list[str] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    action_items: list[DigestActionItem] = Field(default_factory=list)


_HUMAN_STYLE_RULES = (
    "【表达风格、人话与可读性宪法（必须严格遵守）】\n"
    "- 像一个脑子极清醒、刚跟你并肩开完会的聪明同龄同事，用锋利、朴实、自然顺畅的大白话直接把事讲清楚，让人一眼秒懂。\n"
    "- **彻底消灭防御性 / 免责式 AI 废话**：严禁出现“尚未有证据说明”、“尚无充分信息证实”、“材料/记录中未提及”、“无法完全确认”、“根据现有记录来看”、“从目前信息推断”、“仅供参考”、“需要指出的是”、“值得注意的是”、“换言之”、“综上所述”等任何 ChatGPT 式的免责话术！\n"
    "- **判断标准**：如果一句话只是为了保护 AI 自己不被挑刺，而对读者理解事情没有实质帮助，它就是垃圾，直接删掉！没聊到的事默认闭嘴；只有它本身是一个影响后续决策的关键盲点时，才直白说一句“这块对方没提，先记着下次确认”。\n"
    "- 严禁使用长破折号（——），改用逗号、句号、冒号或自然换行。\n"
    "- 严禁一切老登官话与 AI 腔词汇（如：旨在、鉴于、呈现、凸显、深度剖析、赋能、抓手、闭环、底层逻辑、维度、层面、胜负手、干货、进行深入探讨、有机结合、全方位）。\n"
    "- 适度使用 `**加粗词**` 突出每一条里最核心的 1~2 个关键词或反转点（绝不要把整句加粗）；关键数字/参数可用反引号标出，句子短而利落，逻辑顺畅，绝不写文字墙。\n"
)

_EASY_ENGLISH_RULES = (
    "【口语英文硬标准（必须地道且 Easy！）】\n"
    "- 只用母语者开会随口说的简单高频词（日常四级难度），每句 10~22 词，让用户扫一眼就能顺口念出来，绝不卡壳。\n"
    "- 严禁任何 GRE / 书面公文词（绝对禁止：facilitate, leverage, mitigate, elucidate, delineate, paradigm, extrapolate, ramifications, notwithstanding, pertaining to, in terms of, with regard to, ascertain, suboptimal）。\n"
    "- 多用自然开场：'Quick check...', 'Just to make sure I got this right...', 'Wait, earlier you mentioned X, how does that fit with Y?', 'So if we go with X, what happens to Y?', 'What is the catch if...?'（英文里也绝不用长破折号，改用逗号或问号）。\n"
)


# ───────────────────────── Prompt Builders ─────────────────────────

def build_extract_context_messages(
    title: str, topic: str, goal: str, docs_combined: str
) -> list[dict]:
    system = (
        "你是顶级的专业双语会议筹备助理。请从用户上传的会议资料中提炼出两份直接服务于"
        "「语音识别防误识」和「会议翻译/参谋」的结构化资产。\n"
        "严禁输出废话或泛泛而谈。重点抓取容易因重口音被语音识别听错的英文缩写、人名、机构名、技术专有名词、实验指标。\n"
        "你必须严格输出合法 JSON 对象，字段如下：\n"
        '{\n'
        '  "background_summary": "300~600字高密度中文会议背景摘要（核心问题、关键数据结论、我方关注点）",\n'
        '  "domain": "2~8字核心专业领域",\n'
        '  "glossary": [\n'
        '    {"source_term": "原始英文或中文术语", "target_term": "建议对应中文/英文译法", "note": "极简说明"}\n'
        '  ]\n'
        '}'
    )
    user = (
        f"会议标题：{title}\n会议主题：{topic}\n会议目标：{goal}\n\n"
        f"【上传资料内容】\n{docs_combined[:28000]}\n\n"
        "请提炼背景摘要和 5~30 个最高价值的候选术语表，严格以 json 格式返回。"
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def build_refine_messages(
    *,
    l1_static_anchor: str,
    l2_rolling_digest: str,
    l3_recent_window: str,
    speaker_name: str,
    speaker_role: str,
    raw_asr_text: str,
    detected_lang: str,
    forced_target_note: str = "",
) -> list[dict]:
    """
    Prefix-frozen prompt for high DeepSeek disk cache hit rate:
    system message holds ONLY static instructions + L1 anchor (incl. detailed doc notes).
    """
    system = (
        "你是精通中英双语、深谙本次会议领域的顶级会议速记编辑与交替传译译员，同时具备极强的非母语口音听感纠偏能力。\n"
        "真实会议语音转文字往往很碎，夹杂大量口癖（uh/um/like/you know/呃/嗯/那个/就是/然后）、结巴和重复绕圈强调。\n\n"
        "=== 固定会议背景、详细文档与术语底座 ===\n"
        f"{l1_static_anchor}\n"
        "=== 底座结束 ===\n\n"
        "【你的两项任务（一步到位）】\n"
        "1. 原文顺畅改写 + 专词纠偏（corrected_original）：\n"
        "   - 清除无意义口癖和结巴（如“我，我放到那个上面。放到上面。”→“我放到那个上面。”，“so, so, if, if”→“so if”，删除句中/句尾多余的“呃、嗯、那个、就是、uh、um”）。\n"
        "   - 说话人反复重复强调同一意思、语序打结或句子碎裂时，在不丢失任何事实、数字、人名、专有名词的前提下，合并重复并理顺为紧凑、通顺、一眼可读的自然原话（保持原语种，严禁凭空编造未说内容）。\n"
        "   - 结合术语表与上下文，若确信存在明显同音/近音专词误识（如 'LoRA' 听成 'Laura'、'KV Cache' 听成 'KV catch'、“研究”听成“研造”），同步还原正确词，设置 has_correction=true，并在 correction_reason 用一句极简中文写明将什么纠正为了什么。\n"
        "   - 若只是常规去口癖顺句、没有专词或同音误识，置 has_correction=false 且 correction_reason 为空字符串。\n"
        "2. 干净、自然、偏口语的高质量语境意译（semantic_translation）：\n"
        "   - 严格基于整理顺畅后的核心原意直接翻译，彻底禁止在译文中保留 uh / um / well / 呃 / 嗯 / 结巴重复 / 长破折号（——）。\n"
        "   - 绝对禁止同语种回翻（英文绝不能翻成英文，中文绝不能翻成中文）！\n"
        "   - 英文发言（或英文为主的中英混说）-> 译成【自然、朴实、偏口语、像同事当面转述】的流畅中文，避免公文腔（进行/实现/层面/维度/鉴于），专业术语对齐词表。\n"
        "   - 中文发言（或中文为主的中英混说）-> 译成【自然地道、简洁干练、开会直接能说】的日常英文，避免书面长难句（furthermore / facilitate / in terms of）。\n\n"
        "你必须严格输出合法 JSON 对象，禁止输出任何多余文字：\n"
        '{\n'
        '  "language": "en | zh | mixed",\n'
        '  "corrected_original": "去口癖顺句与纠偏后的清晰原文",\n'
        '  "has_correction": true或false,\n'
        '  "correction_reason": "仅当存在同音/专词误识纠偏时用一句话说明；纯去口癖顺句留空字符串",\n'
        '  "semantic_translation": "干净流畅的高质量跨语种口语意译"\n'
        '}'
    )
    extra = f"\n- 强制翻译方向提醒：{forced_target_note}" if forced_target_note else ""
    user = (
        f"【当前会议阶段脉络】\n{l2_rolling_digest}\n\n"
        f"【最近双语对话历史（严格时间前文）】\n{l3_recent_window}\n\n"
        f"【待纠偏与意译的当前发言】\n"
        f"- 说话人：{speaker_name}（角色：{speaker_role}）\n"
        f"- 初步识别语种：{detected_lang}\n"
        f"- 原始 ASR 文本：{raw_asr_text}{extra}\n\n"
        "请严格返回 json 对象。"
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def build_relisten_messages(
    *,
    l1_static_anchor: str,
    neighbor_context: str,
    speaker_name: str,
    raw_asr_text: str,
    audio_base64_wav: str,
) -> list[dict]:
    system = (
        "你是拥有超强听音辨识能力的顶级中英会议口译专家。\n"
        "初版自动语音转写可能因为说话人口音极重、语速不均或专业词连读而出现严重误识。\n"
        "请务必【以你亲耳听到的原始音频为准】，结合会议背景、术语词表与前后对话上下文，"
        "忠实还原说话人真正说出的原话，并输出自然、准确的语境意译。\n"
        "若音频中确有听不清之处，请在 audio_correction_note 中坦诚说明，严禁强行编造。\n"
        "必须严格输出合法 JSON 对象：\n"
        '{\n'
        '  "heard_original": "根据原声忠实听写还原的准确原文",\n'
        '  "audio_correction_note": "一句话说明原声与初版 ASR 的关键修正点或存疑处",\n'
        '  "semantic_translation": "基于原声的偏口语自然意译（英文翻像同事当面转述的大白话专业中文；中文翻开会直接能说的地道口语英文）",\n'
        '  "confidence": "high | medium | low"\n'
        '}'
    )
    text_prompt = (
        f"=== 会议背景与术语词表 ===\n{l1_static_anchor}\n\n"
        f"=== 前后相邻对话上下文 ===\n{neighbor_context}\n\n"
        f"说话人：{speaker_name}\n"
        f"初版 ASR 转写（仅供参考，可能存在重口音误识）：{raw_asr_text}\n\n"
        "请聆听附带的 WAV 原声切片，严格返回 json 对象。"
    )
    return [
        {"role": "system", "content": system},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": text_prompt},
                {
                    "type": "input_audio",
                    "input_audio": {
                        "data": f"data:audio/wav;base64,{audio_base64_wav}",
                        "format": "wav",
                    },
                },
            ],
        },
    ]


def build_live_digest_messages(
    *,
    l1_static_anchor: str,
    full_transcript: str,
    pending_tail: str = "",
    previous_digest_json: str,
    new_utterances_text: str,
    previous_range_label: str = "",
    new_range_label: str = "",
    is_initial_full_pass: bool = False,
) -> list[dict]:
    """
    Topic-clustered, noise-filtering Live Meeting Memory builder.
    System holds frozen L1 + append-only settled transcript for high DeepSeek KV Cache hits
    AND full retroactive awareness across the entire meeting (for topic revisits & cross-links).
    """
    system = (
        "你是顶级的实时会议认知架构师。你正在维护本场会议最核心的 **Memory（全局逻辑脉络框架）**。\n"
        "这份 Memory 既是用户开会中途 3 秒扫一眼就能深刻掌握全局的地图，也是后续参谋、全知对话与终极复盘的骨架。\n\n"
        f"{_HUMAN_STYLE_RULES}\n"
        "【脉络 Memory 黄金法则】\n"
        "1. **彻底过滤垃圾时间（Noise Filtering）**：\n"
        "   - 真实会议里随时会出现开空调、试麦、连投影、等外卖、寒暄、纯客套或无意义口水重复。\n"
        "   - 这些垃圾时间**绝对不能**建议题、**绝对不能**写进任何要点！\n"
        "   - 如果「本次新增发言」全都是垃圾时间、没有任何实质新信息，直接设 `has_substantive_update: false`，在 `filtered_noise_note` 用极简一句说明过滤了什么，`key_points` 和 `anchors` 可直接留空 `[]`（后端会自动保留上一版框架并推进水位，无需重复抄写）。\n"
        "2. **按实质议题板块组织（Topic-Driven，绝不按说话人流水账！）**：\n"
        "   - 绝对不要写“Speaker 1 说、Speaker 2 说”，也不要堆砌冗长的“共识/待办/待确认”表格。\n"
        "   - 如果前半段聊议题 A，后半段切到完全无关的议题 B：**各自独立成块**，绝不强行编造 A 和 B 的因果承接。\n"
        "   - 如果会议中途或后期又**绕回补充了前面的议题 A**：不要零散重开新块，而是**直接归并回议题 A 的板块**，把 `status` 设为 `\"revisited\"`，在 `stage` 里记下多段时间锚点（如 `01:20–12:40, 34:10–36:50`），把新进展融进 A 的层次节点里！\n"
        "   - 既然你能看到从开场至今的完整实录，若新讨论让早期某个被忽略的细节变得关键，也可顺手补进对应早期议题块，避免增量总结常见的信息滚雪球失真。\n"
        "3. **每个议题板块的清晰层次**：\n"
        "   - `id`: 稳定短 ID（如 `topic_1`, `topic_2`，归并时保持原 ID 不变）\n"
        "   - `topic_index`: 序号 1, 2, 3...\n"
        "   - `status`: `active`（当前正聚焦讨论）| `concluded`（已聊完或阶段收敛）| `revisited`（刚有回绕补充）\n"
        "   - `stage`: 精确录音时间区间（如 `02:15–11:40` 或 `02:15–11:40, 29:00–31:20`）\n"
        "   - `start_ms`: 该议题首条实质发言对应的毫秒数（例如 02:15 对应 135000，必须准确）\n"
        "   - `title`: 直击本质的议题标题（6~16 字）\n"
        "   - `summary`: 1 句大白话定性概括（20~52 字，带 `**1~2个关键词**`）\n"
        "   - `nodes`: 2~5 个有清晰因果/层次的逻辑分支：\n"
        "     * `point`: 核心论点/机制/结论（12~42 字，用 `**关键词**` 与 `` `指标` `` 标出视觉重点，关键论断可附 `[MM:SS]`）\n"
        "     * `details`: 0~3 条二级缩进子细节（具体数据、因果理由、对比方案或边界条件；无需展开则 `[]`）\n"
        "     * `tag`: 语义微标（`core` 核心 | `decision` 拍板 | `metric` 硬指标 | `risk` 风险 | `tension` 分歧 | `\"\"` 普通）\n"
        "4. `anchors`（0~6 条，宁缺毋滥）：只拎出全场最硬的数字红线、选型定调或硬约束（每条 10~32 字，带 `**高亮**`），没有就留空 `[]`。\n\n"
        "=== L1 固定会议资料、详细文档与术语底座 ===\n"
        f"{l1_static_anchor}\n\n"
        "=== 本场会议已定稿双语实录（从开场至今，只追加不修改） ===\n"
        f"{full_transcript}\n\n"
        "严格输出合法 JSON 对象：\n"
        '{\n'
        '  "has_substantive_update": true,\n'
        '  "filtered_noise_note": "若过滤了明显闲聊/空调/试麦等垃圾时间可极简注明，否则空字符串",\n'
        '  "current_topic": "一句话概括整场已展开的议题与当下焦点（14~34字）",\n'
        '  "key_points": [\n'
        '    {\n'
        '      "id": "topic_1",\n'
        '      "topic_index": 1,\n'
        '      "status": "active",\n'
        '      "stage": "00:15–08:40",\n'
        '      "start_ms": 15000,\n'
        '      "title": "议题标题",\n'
        '      "summary": "一句话讲清这一块的核心判断（带 **高亮词**）",\n'
        '      "nodes": [\n'
        '        {\n'
        '          "tag": "core",\n'
        '          "point": "一级核心论点或结论（带 **高亮词**）",\n'
        '          "details": ["二级具体数据、因果或边界细节"]\n'
        '        }\n'
        '      ]\n'
        '    }\n'
        '  ],\n'
        '  "anchors": ["硬指标或核心定调（可选）"]\n'
        '}'
    )

    user_parts: list[str] = []
    if pending_tail:
        user_parts.append(f"【刚结束、正在精译中的最新几句发言】\n{pending_tail}")
    prev_hdr = (
        f"【上一版会议脉络 Memory（已覆盖：{previous_range_label}）】"
        if previous_range_label
        else "【上一版会议脉络 Memory】"
    )
    user_parts.append(f"{prev_hdr}\n{previous_digest_json or '（首次建立 Memory，尚无历史版本）'}")
    if is_initial_full_pass:
        user_parts.append(
            f"【本次构建区间（{new_range_label}）】\n"
            "这是首次构建本场会议 Memory，请直接基于上方已给出的完整双语实录，彻底过滤闲聊噪音，按实质议题板块建立清晰的初始层次 Memory。"
        )
    else:
        new_hdr = (
            f"【本次新增的会议发言窗口（重点审视区间：{new_range_label}）】"
            if new_range_label
            else "【本次新增的会议发言窗口】"
        )
        user_parts.append(f"{new_hdr}\n{new_utterances_text}")
    user_parts.append("请过滤垃圾时间，按议题聚类演化这份会议 Memory，严格返回合法 json 对象。")
    return [{"role": "system", "content": system}, {"role": "user", "content": "\n\n".join(user_parts)}]


def build_advisor_card_messages(
    *,
    l1_static_anchor: str,
    full_transcript: str,
    pending_tail: str = "",
    starred_overlay: str = "",
    has_tools: bool = False,
    was_truncated: bool = False,
    l2_rolling_digest: str = "",
    recent_cards_summary: str = "",
    focus_utterances_text: str = "",
    target_range_label: str = "",
    prev_watermark_label: str = "",
    action_hint: str = "",
) -> list[dict]:
    """
    On-demand Active Meeting Advisor (v2 — Refined 2-part per-event taste):
    Context: L1 + L1 detailed docs + full transcript (+ progressive tools if ultra-long / long docs)
             + Memory digest + prior advisor cards + current new progress window.
    Output per event section: strictly 2 clean blocks:
      1) Logic chain summary (with subtext, hidden risks, contradictions & gaps woven naturally into the chain)
      2) 0..N natural bilingual follow-up questions attached directly to that event.
    """
    tool_hint = ""
    if has_tools:
        if was_truncated:
            tool_hint = (
                "\n- 工具调阅权限：本场会议超长，当前已提供完整脉络目录与最近实录；如果新进展牵涉早期某个议题、数字矛盾或背景文档原文细节，"
                "请直接调用 `read_transcript_range`、`search_meeting_evidence` 或 `read_document_section` 拿到确切原文后再下结论！"
            )
        else:
            tool_hint = (
                "\n- 工具调阅权限：若需要核查较长上传背景文档中的具体页码、表格或原文措辞，可直接调用 `read_document_section` 或 `search_meeting_evidence`。"
            )

    system = (
        "你是用户的**实时会议参谋兼把关搭档**。用户现在主动喊你帮忙，通常是因为：\n"
        "1. 这段会聊得太碎、插嘴多、或专业逻辑绕来绕去，用户有点听糊涂，需要你**3 秒把整条逻辑链条剥干净**；\n"
        "2. 用户准备开口提问或表态，想让你**帮他把把关**：看穿对方没直说的潜台词、揪出没讲清的前提漏洞、或戳破**跟前面早先发言 `[MM:SS]` / 背景文档自相矛盾的地方**。\n\n"
        f"{_HUMAN_STYLE_RULES}\n"
        f"{_EASY_ENGLISH_RULES}\n"
        "【核心设计品味与铁律（必须严格遵守）】\n"
        "1. **全局视角 + 聚焦本段新进展**：\n"
        "   - 你手里有从开场 00:00 到现在的全部会议实录、详细背景文档、最新脉络 Memory 和过往参谋记录。\n"
        "   - 本次以**「从上次参谋到现在的新进展区间」**为剖析主体，但必须**跨全场联动核查**！凡是跟前面 `[MM:SS]` 发言、过往参谋留下的悬念、或背景文档里的数据/边界冲突的地方，直接拎出来点破并标 `[MM:SS]`；过往参谋已经讲过且无新进展的内容绝不炒冷饭。{tool_hint}\n"
        "2. **按不同事情分块，每个事件严格只要最干净的「两块」**：\n"
        "   - 从上次参谋到现在可能聊了 1 件事，也可能跳着聊了 2~4 件不相关的事。**不同事件必须拆成独立的 `sections` 块**；垃圾时间（开空调/寒暄/试麦）直接跳过。\n"
        "   - 每个事件板块只包含干净利落的两块：\n"
        "     * **第一块：逻辑链条剖析（`tldr` + `logic_points`）**：\n"
        "       - `tldr`：1 句极清醒的大白话，直接说破“这段绕了半天到底在聊什么、局面走到了哪”（带 `**关键词**`）；\n"
        "       - `logic_points`：2~5 条层次清晰、反官话的大白话推演链条。**潜台词点破、隐含前提、漏洞风险、前后矛盾 `[MM:SS]`、还没讲清的盲区，全部自然融进这条逻辑链条里**（比如直接写「**漏洞：**他们只测了 `32K`，没验证 `128K` 显存会不会炸」「**与 [04:15] 矛盾：**前面说预算卡死 50 万，这里方案隐含要加倍」「**潜台词：**对方嘴上说再评估，实际是怕接背锅责任」）。绝不要拆成一堆重复啰嗦的标签栏目！\n"
        "     * **第二块：0 ~ N 个中英文追问（直接挂在该事件的 `questions` 下）**：\n"
        "       - **宁缺毋滥，可以 0 个**！如果这件事只是交代清楚了背景或已经讲透没坑，直接返回 `\"questions\": []`。\n"
        "       - 如果真有值得追问的点，紧跟在这个事件下面给出 1~N 个最精准的追问，每条包含：\n"
        "         · `kind`：`unclear`（没讲清）| `risk`（漏洞风险）| `contradiction`（前后矛盾）| `followup`（顺势深挖）\n"
        "         · `angle_zh`：1 句极简大白话说明“为什么要问 / 卡点在哪”；\n"
        "         · `ask_zh`：开中文会时直接就能顺口问出的大白话中文；\n"
        "         · `speakable_en`：**超地道、超级 Easy 的日常口语英文**（10~22 词，四级常用词，一眼念出口不卡壳；若是纯中文内部会且无需英文可留空字符串）。\n"
        "3. **卡片顶层极简约束**：\n"
        "   - `insight_zh` 只写 1 句极短导读（15~45 字，告诉用户这段覆盖了哪几件事或整体节奏，绝不与下方事件块重复车轱辘话）；\n"
        "   - `gaps_and_advice`、卡片级 `questions`、`perspective_zh` 全部留空（`[]` / `\"\"`），所有判断与追问全部精准归属到对应事件板块中！\n\n"
        "=== L1 固定会议资料、详细文档与术语底座 ===\n"
        f"{l1_static_anchor}\n\n"
        "=== 本场会议已定稿双语实录（从开场至今） ===\n"
        f"{full_transcript}\n\n"
        "严格输出合法 JSON 对象：\n"
        '{\n'
        '  "topic_tag": "4~12字精炼概括本轮把关重点",\n'
        '  "insight_zh": "1句极短大白话导读：这段推进了哪几件事、整体局面如何（带 **高亮词**）",\n'
        '  "sections": [\n'
        '    {\n'
        '      "title": "这件事的大白话短标题（4~14字）",\n'
        '      "time_range": "14:20–18:05",\n'
        '      "start_ms": 860000,\n'
        '      "tldr": "1句大白话定性这件事的核心进展或僵局（带 **高亮词**）",\n'
        '      "logic_points": [\n'
        '        "核心逻辑与论据推进（带 **关键词** 和 `指标`）",\n'
        '        "**潜台词 / 漏洞：**直接点破隐藏前提、没讲清的边界或与 [03:10] 前文/文档的矛盾"\n'
        '      ],\n'
        '      "questions": [\n'
        '        {\n'
        '          "kind": "unclear",\n'
        '          "angle_zh": "大白话一句点明为什么要问这个",\n'
        '          "ask_zh": "直接能开口问的顺口中文",\n'
        '          "speakable_en": "Quick check, if we go with X, what happens to Y?"\n'
        '        }\n'
        '      ]\n'
        '    }\n'
        '  ],\n'
        '  "gaps_and_advice": [],\n'
        '  "questions": [],\n'
        '  "perspective_zh": ""\n'
        '}'
    ).replace("{tool_hint}", tool_hint)

    user_parts: list[str] = []
    if pending_tail:
        user_parts.append(f"【刚说完、正在精译中的最新几句发言】\n{pending_tail}")
    if starred_overlay:
        user_parts.append(f"【用户标星重点发言】\n{starred_overlay}")
    if l2_rolling_digest:
        user_parts.append(f"【当前全局会议脉络 Memory】\n{l2_rolling_digest}")
    if recent_cards_summary:
        user_parts.append(
            f"【此前已生成过的参谋记录（{prev_watermark_label}，供追踪承接与防重复）】\n{recent_cards_summary}"
        )
    if focus_utterances_text:
        focus_hdr = (
            f"【本次重点剖析的新进展区间（{target_range_label}，请以本段为主线并联动全场核查潜台词、漏洞与矛盾）】"
            if target_range_label
            else "【本次重点剖析的目标发言】"
        )
        user_parts.append(f"{focus_hdr}\n{focus_utterances_text}")
    if action_hint:
        user_parts.append(f"【用户本次特别想把关或想问的方向】\n{action_hint}")
    user_parts.append("请严格按「每个事件 = 逻辑链条剖析（内置潜台词与漏洞） + 0~N 中英文追问」输出合法 json 对象。")

    return [{"role": "system", "content": system}, {"role": "user", "content": "\n\n".join(user_parts)}]


def _sanitize_chat_history(chat_history: list[dict], max_total_chars: int = 18000) -> list[dict]:
    """
    Ensure strict alternating user/assistant history within char budget so upstream
    APIs never reject consecutive same-role turns or overflow 128K context.
    """
    trimmed: list[dict] = []
    used = 0
    for h in reversed(chat_history[-12:]):
        role = h.get("role")
        if role not in ("user", "assistant"):
            continue
        content = (h.get("content") or "").strip()
        if not content and not h.get("image_data_uri"):
            continue
        # Cap individual historical assistant turn so a long past reply doesn't crowd out recent turns
        if role == "assistant" and len(content) > 3200:
            content = content[:3000] + "\n…（过长历史回答已节选）"
        if used + len(content) > max_total_chars and trimmed:
            break
        item = dict(h)
        item["content"] = content
        trimmed.append(item)
        used += len(content)
    trimmed.reverse()

    # Merge consecutive same-role messages defensively (e.g. legacy orphan turns)
    merged: list[dict] = []
    for item in trimmed:
        if merged and merged[-1]["role"] == item["role"] and not item.get("image_data_uri") and not merged[-1].get("image_data_uri"):
            merged[-1]["content"] = (merged[-1]["content"] + "\n\n" + item["content"]).strip()
        else:
            merged.append(item)
    # History must start with 'user' if non-empty
    while merged and merged[0]["role"] != "user":
        merged.pop(0)
    # Never leave a trailing 'user' immediately before the new 'user' turn
    while merged and merged[-1]["role"] == "user":
        merged.pop()
    return merged


def build_copilot_chat_messages(
    *,
    l1_static_anchor: str,
    full_transcript: str,
    pending_tail: str = "",
    starred_overlay: str = "",
    has_tools: bool = False,
    was_truncated: bool = False,
    docs_corpus: str = "",
    l2_rolling_digest: str = "",
    recent_advisor_summary: str = "",
    chat_history: list[dict],
    user_question: str,
    quoted_utterance_text: str = "",
    image_data_uri: str = "",
) -> list[dict]:
    """
    Omniscient meeting copilot prompt optimized for DeepSeek Disk KV Cache:
    - System holds ONLY frozen/append-only content: rules + L1 (with detailed doc notes) +
      optional supplementary long-doc text + append-only settled transcript.
      (Dynamic L2 Memory & Advisor cards are NEVER placed before the transcript so KV Cache stays hot!)
    - Dynamic snapshots (latest Memory, recent Advisor cards, pending unrefined tail, starred list)
      are attached to the CURRENT user turn only.
    """
    tool_note = ""
    if has_tools:
        if was_truncated:
            tool_note = (
                "\n- 渐进式证据调阅：本场会议超长，当前已附完整脉络目录、参谋索引与最近分代实录；"
                "如果用户问到早期某个议题、细节、数字或文档某页原文，请主动调用 `read_transcript_range`、"
                "`search_meeting_evidence` 或 `read_document_section` 拿到确切原文后再答，绝不猜测！"
            )
        else:
            tool_note = (
                "\n- 文档原文深潜工具：如用户核对较长背景文档的特定页码、原文表格或细节，可主动调用 "
                "`read_document_section` 或 `search_meeting_evidence` 精准翻查原页，绝不凭印象编造。"
            )

    system_parts = [
        (
            "你是陪用户全程参会的**私人全知会议搭档**。你掌握本场会议从开场到现在的所有信息：会议资料、上传文档详细整理、完整双语实录、最新层次脉络 Memory、参谋把关记录以及用户贴来的截屏图表。\n"
            f"{_HUMAN_STYLE_RULES}\n"
            f"{_EASY_ENGLISH_RULES}\n"
            "【回答品味与铁律】\n"
            "- 说人话、零防御！直接抛结论，再讲清楚原因与关键细节，绝不写“好的，根据现有会议记录我们可以看到”、“尚未有充分证据说明”、“仅供参考”这类 ChatGPT 味防御套话。\n"
            "- 用户随时可能追问很早以前闪过的一个细节、数字、人名、或“刚才参谋里说的那个点”，直接基于真实内容干脆作答；会上确实没聊到就直接说“会上没提这事”，绝不编造也不啰嗦免责。\n"
            "- 引用会议里说过的话时，顺手附 `[MM:SS]` 时间锚点（前端可一键直跳左栏原文）；引用背景文档时可提一句文档名方便核对。\n"
            "- 如果用户让你把想法翻成开会能直接说的英文（拟英文/改写追问），直接给 **1 个最顺口自然的主推版 + 1 个更温和委婉版**（四级简单词、地道好念），必要时附一句简短语境提示即可。"
            f"{tool_note}"
        ),
        f"=== L1 会议资料、详细文档整理与术语底座 ===\n{l1_static_anchor}",
    ]
    if docs_corpus:
        system_parts.append(f"=== 较长背景文档原文补充 ===\n{docs_corpus}")
    system_parts.append(f"=== 本场会议已定稿双语实录（从开场至今，只追加不修改） ===\n{full_transcript}")

    msgs: list[dict] = [{"role": "system", "content": "\n\n".join(system_parts)}]

    clean_history = _sanitize_chat_history(chat_history)
    for h in clean_history:
        h_img = h.get("image_data_uri", "")
        if h["role"] == "user" and h_img:
            msgs.append(
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": h["content"] or "请帮我解读这张截图。"},
                        {"type": "image_url", "image_url": {"url": h_img}},
                    ],
                }
            )
        else:
            msgs.append({"role": h["role"], "content": h["content"]})

    # Attach ALL dynamic snapshots to the final turn ONLY so prefix + history KV Cache stay intact
    current_parts: list[str] = []
    if pending_tail:
        current_parts.append(f"【刚说完、正在精译中的最新几句发言】\n{pending_tail}")
    if l2_rolling_digest:
        hdr = (
            "【全场议题脉络 Memory 目录（含各议题精确时间区间，可按区间调阅早期原文）】"
            if was_truncated
            else "【最新会议脉络 Memory】"
        )
        current_parts.append(f"{hdr}\n{l2_rolling_digest}")
    if recent_advisor_summary:
        current_parts.append(f"【最近参谋把关记录（参考，用户可能据此追问）】\n{recent_advisor_summary}")
    if starred_overlay:
        current_parts.append(f"【用户标星发言】\n{starred_overlay}")
    if quoted_utterance_text:
        current_parts.append(f"【用户引用的左侧发言】\n{quoted_utterance_text}")
    current_parts.append(f"【我的问题】\n{user_question}")
    text_body = "\n\n".join(current_parts)

    if image_data_uri:
        msgs.append(
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": text_body},
                    {"type": "image_url", "image_url": {"url": image_data_uri}},
                ],
            }
        )
    else:
        msgs.append({"role": "user", "content": text_body})
    return msgs


def build_post_meeting_review_messages(
    *,
    l1_static_anchor: str,
    docs_corpus: str = "",
    latest_digest_text: str,
    starred_text: str,
    advisor_highlights: str,
    chat_highlights: str = "",
    transcript_excerpt: str,
) -> list[dict]:
    system = (
        "你是极擅长提炼精华的**顶级结构化会议笔记作者**。本场会议已经结束，你手里有这场会的全部一手资料：\n"
        "会议背景与详细文档整理、完整改良后的双语实录、最终会议脉络、用户标星重点、会中参谋记录与全部自由对话。\n\n"
        "请你把整场会议消化整理成一份**像「学完一堂高密度课程后写出的顶级结构化复盘笔记」**（Markdown 格式，同步归档进 ZIP）。\n"
        "目标只有一个：让用户会后随时翻开，**30 秒抓住核心判断，3 分钟完整吸收整场逻辑与全部干货，读起来无比顺畅舒服**。\n\n"
        f"{_HUMAN_STYLE_RULES}\n"
        "【终极复盘笔记的五大减法红线（必须严格遵守，坚决砍掉一切无用垃圾！）】\n"
        "1. **零防御性、零免责废话**：绝对不写“尚未有证据说明”、“材料未提及”、“目前无法完全确认”、“仅供参考”、“从现有信息来看”等任何防御性措辞。对读者没用的话一律删掉。\n"
        "2. **不贴来源、不堆溯源标签**：会议已经结束了，读者在复盘里只关心**真实的结论、清晰的逻辑与准确的事实数据**，不需要到处贴“来源：某文档”或满屏挂 `[01:35]` 录音时间戳（想查出处读者随时会在旁边对话里问）。表格里也**绝不要加「来源」列**！\n"
        "3. **不要「核心原话摘录」**：不要流水账式摘抄谁说了哪句英文/中文原话，直接把关键信息消化成精炼通顺的笔记。\n"
        "4. **不要审计式的“交叉验证 / 证据叠加 / 刻意切割参谋与对话来源”**：自然融合所有上下文里真正有价值的事实、判断与盲点，一气呵成把事讲透，不搞免责切割。\n"
        "5. **不要写“下次拿到会上可以照念的原话”或提问话术脚本**：遇到还没拍板或没讲清的事，平实写清楚“**这点还没敲定，先记着，下次需要跟进确认**”即可，绝不替用户写开会台词。\n\n"
        "【版面与结构规范】\n"
        "- 彻底过滤空调、外卖、寒暄、试麦等闲聊噪音，不按说话人记流水账。\n"
        "- 逻辑清晰、层级干净：善用小标题、短分点、`**重点加粗**` 与标准 Markdown 表格（确保每个表格有完整表头与 `| --- |` 分隔行），拒绝密密麻麻文字墙。\n"
        "- 实事求是，绝不凭空编造数字或结论；如果某节本场确实没有内容（例如完全没出现需要记的专业术语），直接省略该节，绝不凑字数。\n"
        "- 请直接从 `## 1.` 开始输出（不要重复写 `# 总标题`），严格按以下 6 节从最重要到次重要展开：\n\n"
        "## 1. 核心结论与关键判断\n"
        "（把全场最值钱的东西放最前面！先用 1~2 句大白话定调这场会聊成了什么、整体局面如何；紧接着用 3~6 条高密度短要点给出全场最核心的结论与关键判断，看完这一节就能掌握 80% 精髓）\n\n"
        "## 2. 会议脉络与核心内容\n"
        "（像一份极高质量的课程笔记，按实质议题拆成 `### 2.1`、`### 2.2` 等独立子节；每个议题自然讲清：背景/要解决什么问题 → 核心方案、观点与背后的逻辑 → 达成什么共识或卡在什么分歧上；主线顺畅好读，绝不贴来源噪音）\n\n"
        "## 3. 关键数据与硬性约束\n"
        "（用一张干净直观的标准 Markdown 表格汇总本场关键数字、价格、性能/排期指标、硬底线或方案对比：`| 核心项 | 具体数据 / 约束 | 说明与影响 |`。注意：**不要加「来源」列**，只写事实结果与影响）\n\n"
        "## 4. 未定事项与风险盲点\n"
        "（直白列出本场还没敲定的关键点、对方含糊带过的坑、以及容易忽略的风险盲点；每条清晰说清“卡在哪 / 风险是什么，先记着下次跟进确认”，**绝不写提问话术或“下次可说的原话”**，绝不写防御性废话）\n\n"
        "## 5. 待办与后续跟进\n"
        "（标准 Markdown 表格：`| 跟进事项 | 负责人 | 时间节点 / 备注 |`，实事求是，没提时间写“待定”）\n\n"
        "## 6. 核心概念与术语\n"
        "（可选：仅当本场确实出现值得记住的专有名词或缩写时，用简明表格 `| 概念 / 术语 | 大白话解释 |` 列出；如果没有直接省略本节）"
    )
    user_parts = [
        f"=== L1 会议资料、详细文档整理与术语底座 ===\n{l1_static_anchor}",
    ]
    if docs_corpus:
        user_parts.append(f"=== 较长背景文档原文补充 ===\n{docs_corpus}")
    user_parts.append(f"=== 最终版会议层次脉络 Memory ===\n{latest_digest_text}")
    if starred_text:
        user_parts.append(f"=== 用户标星重点发言 ===\n{starred_text[:8000]}")
    if advisor_highlights:
        user_parts.append(f"=== 全部会中参谋把关记录 ===\n{advisor_highlights[:16000]}")
    if chat_highlights:
        user_parts.append(f"=== 全部会中自由对话与截屏图表解读 ===\n{chat_highlights[:18000]}")
    user_parts.append(f"=== 完整改良修复后的双语录音实录（从开场到结束） ===\n{transcript_excerpt[:80000]}")
    user_parts.append("请整合以上全部信息，写出一份彻底去防御、零垃圾、逻辑顺畅、极高可读性的结构化中文复盘笔记（Markdown）。")
    return [{"role": "system", "content": system}, {"role": "user", "content": "\n\n".join(user_parts)}]
