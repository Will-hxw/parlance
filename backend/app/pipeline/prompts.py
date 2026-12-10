"""Production prompt templates and Pydantic strict output schemas."""

from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, Field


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


class RelistenOutputSchema(BaseModel):
    heard_original: str = Field(..., min_length=1)
    audio_correction_note: str = ""
    semantic_translation: str = Field(..., min_length=1)
    confidence: Literal["high", "medium", "low"] = "high"


class AdvisorTopicSection(BaseModel):
    """One distinct topic/matter discussed since the previous advisor check."""
    title: str = Field(..., min_length=1)
    time_range: str = ""
    start_ms: int = 0
    tldr: str = Field(..., min_length=1)
    logic_points: list[str] = Field(default_factory=list)
    subtext_and_risks: list[str] = Field(default_factory=list)


class AdvisorQuestion(BaseModel):
    kind: Literal["unclear", "risk", "contradiction", "followup"] = "followup"
    angle_zh: str = Field(..., min_length=1)
    ask_zh: str = ""
    speakable_en: str = Field(..., min_length=1)


class AdvisorCardSchema(BaseModel):
    topic_tag: str = "阶段把关"
    insight_zh: str = Field(..., min_length=1)
    sections: list[AdvisorTopicSection] = Field(default_factory=list)
    gaps_and_advice: list[str] = Field(default_factory=list)
    questions: list[AdvisorQuestion] = Field(default_factory=list)
    perspective_zh: str = ""


class DigestNode(BaseModel):
    point: str = Field(..., min_length=1)
    details: list[str] = Field(default_factory=list)
    tag: Literal["", "core", "decision", "risk", "tension", "metric"] = ""


class DigestKeyPoint(BaseModel):
    # Topic-clustered hierarchical memory block (primary)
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
    "【表达风格与可读性铁律（必须严格遵守）】\n"
    "- 像一个脑子极清醒、刚跟你一起听完会的聪明同龄同事，用清晰、接地气的大白话把复杂绕圈的话剥干净，3 秒能扫懂。\n"
    "- 严禁使用长破折号（——），改用逗号、句号、冒号或自然换行。\n"
    "- 严禁老登官话与 AI 腔词汇（如：旨在、鉴于、呈现、凸显、深度剖析、赋能、抓手、闭环、底层逻辑、维度、层面、胜负手、干货、综上所述、值得注意的是、换言之、简而言之、进行深入探讨）。\n"
    "- 善用 `**加粗词**` 高亮每一条里最关键的 1~2 个词、数字或结论（绝不要把一整句加粗）；关键型号/指标/专词可用反引号 `` `128K` `` 标出，提升扫读视觉层次。\n"
    "- 句子短而干脆，绝不写密密麻麻不分层的文字墙。\n"
)

_EASY_ENGLISH_RULES = (
    "【口语英文硬标准（必须地道且 Easy！）】\n"
    "- 只用母语者开会随口说的简单高频词（日常四级难度），每句 10~22 词，让用户扫一眼就能顺口念出来，绝不卡壳。\n"
    "- 严禁任何 GRE / 书面公文词（绝对禁止：facilitate, leverage, mitigate, elucidate, delineate, paradigm, extrapolate, ramifications, notwithstanding, pertaining to, in terms of, with regard to, ascertain）。\n"
    "- 多用自然开场：'Quick check...', 'Just to make sure I got this right...', 'Wait, earlier you mentioned X — how does that fit with Y?', 'So if we go with X, what happens to Y?', 'What's the catch if...?'（注意英文里也不要写长破折号，改用逗号或问号）。\n"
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
        "   - 英文发言 -> 译成【自然、朴实、偏口语、像同事当面转述】的流畅中文，避免公文腔（进行/实现/层面/维度/鉴于），专业术语对齐词表。\n"
        "   - 中文/中英混说发言 -> 译成【自然地道、简洁干练、开会直接能说】的日常英文，避免书面长难句（furthermore / facilitate / in terms of）。\n"
        "   - 若中英混说，按主体语言翻向另一语言（中文为主翻口语英文；英文为主翻口语中文）。\n\n"
        "你必须严格输出合法 JSON 对象，禁止输出任何多余文字：\n"
        '{\n'
        '  "language": "en | zh | mixed",\n'
        '  "corrected_original": "去口癖顺句与纠偏后的清晰原文",\n'
        '  "has_correction": true或false,\n'
        '  "correction_reason": "仅当存在同音/专词误识纠偏时用一句话说明；纯去口癖顺句留空字符串",\n'
        '  "semantic_translation": "干净流畅的高质量口语意译"\n'
        '}'
    )
    user = (
        f"【当前会议阶段脉络】\n{l2_rolling_digest}\n\n"
        f"【最近双语对话历史】\n{l3_recent_window}\n\n"
        f"【待纠偏与意译的当前发言】\n"
        f"- 说话人：{speaker_name}（角色：{speaker_role}）\n"
        f"- 初步识别语种：{detected_lang}\n"
        f"- 原始 ASR 文本：{raw_asr_text}\n\n"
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
    previous_digest_json: str,
    new_utterances_text: str,
    previous_range_label: str = "",
    new_range_label: str = "",
) -> list[dict]:
    """
    Topic-clustered, noise-filtering Live Meeting Memory builder.
    System holds frozen L1 + append-only full transcript for maximum DeepSeek KV Cache hits
    AND full retroactive awareness across the entire meeting.
    """
    system = (
        "你是顶级的实时会议认知架构师。你正在维护本场会议最核心的 **Memory（全局逻辑脉络框架）**。\n"
        "这份 Memory 既是用户开会中途 3 秒扫一眼就能深刻掌握全局的地图，也是后续全知对话与终极复盘的骨架。\n\n"
        f"{_HUMAN_STYLE_RULES}\n"
        "【脉络 Memory 黄金法则（对标顶级会议 AI 标准）】\n"
        "1. **彻底过滤垃圾时间（Noise Filtering）**：\n"
        "   - 真实会议里随时会出现开空调、试麦、连投影、等外卖、寒暄、纯客套或无意义口水重复。\n"
        "   - 这些垃圾时间**绝对不能**建议题、**绝对不能**写进任何要点！\n"
        "   - 如果「本次新增发言」里全都是垃圾时间、没有任何实质新信息，直接设 `has_substantive_update: false`，并原样保留上一版 `key_points` 和 `anchors`。\n"
        "2. **按实质议题板块组织（Topic-Driven，绝不机械按时间硬切！）**：\n"
        "   - 绝对不要按说话人流水账罗列（不写 Speaker 1 说、Speaker 2 说），也不要堆砌冗长的“共识/待办/待确认”大块。\n"
        "   - 如果前半段聊议题 A，后半段切到完全无关的议题 B：**各自独立成块**，绝不强行编造 A 和 B 的因果承接。\n"
        "   - 如果会议中途或后期又**绕回补充了前面的议题 A**：不要零散重开新块，而是**直接归并回议题 A 的板块**，把该板块 `status` 设为 `\"revisited\"`，在 `stage` 里记下多段时间锚点（如 `01:20–12:40, 34:10–36:50`），把新结论融进 A 的层次节点里！\n"
        "   - 同样，如果你从完整实录里发现刚聊到的新信息让前面某个早期细节变得关键，可以顺手补进对应早期议题板块。\n"
        "3. **每个议题板块的可视化层次结构**：\n"
        "   - `id`: 稳定短 ID（如 `topic_1`, `topic_2`，归并时保持原 ID 不变）\n"
        "   - `topic_index`: 序号 1, 2, 3...\n"
        "   - `status`: `active`（当前正聚焦讨论）| `concluded`（已聊完或阶段收敛）| `revisited`（刚有回绕补充）\n"
        "   - `stage`: 精确录音时间区间（如 `02:15–11:40` 或 `02:15–11:40, 29:00–31:20`）\n"
        "   - `start_ms`: 该议题第一条实质发言对应的毫秒数（方便前端一键点击定位原文）\n"
        "   - `title`: 直击本质的议题标题（6~16 字）\n"
        "   - `summary`: 1 句大白话定性概括（20~52 字，带 `**1~2个关键词**`）\n"
        "   - `nodes`: 2~5 个有清晰层次的逻辑分支，每条包含：\n"
        "     * `point`: 核心论点/机制/结论（12~40 字，用 `**关键词**` 与 `` `指标` `` 标出视觉重点）\n"
        "     * `details`: 0~3 条二级缩进子细节（具体数据、因果理由、对比方案或边界条件；无需展开则 `[]`）\n"
        "     * `tag`: 语义微标（`core` 核心观点 | `decision` 拍板定调 | `metric` 硬数字指标 | `risk` 风险卡点 | `tension` 争议分歧 | `\"\"` 普通）\n"
        "4. `anchors`（0~6 条，宁缺毋滥）：只拎出全场最硬的数字红线、选型定调或硬约束（每条 10~32 字，带 `**高亮**`），没有就留空数组 `[]`。\n\n"
        "=== L1 固定会议资料、详细文档与术语底座 ===\n"
        f"{l1_static_anchor}\n\n"
        "=== 本场会议完整改良双语实录（从开场至今，只追加不修改） ===\n"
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
    prev_hdr = (
        f"【上一版会议脉络 Memory（已覆盖：{previous_range_label}）】"
        if previous_range_label
        else "【上一版会议脉络 Memory】"
    )
    new_hdr = (
        f"【本次新增的会议发言窗口（重点审视区间：{new_range_label}）】"
        if new_range_label
        else "【本次新增的会议发言窗口】"
    )
    user = (
        f"{prev_hdr}\n{previous_digest_json or '（首次建立 Memory，尚无历史版本）'}\n\n"
        f"{new_hdr}\n{new_utterances_text}\n\n"
        "请过滤垃圾时间，按议题聚类增量演化这份会议 Memory，严格返回合法 json 对象。"
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def build_advisor_card_messages(
    *,
    l1_static_anchor: str,
    full_transcript: str,
    was_truncated: bool = False,
    l2_rolling_digest: str = "",
    recent_cards_summary: str = "",
    focus_utterances_text: str = "",
    target_range_label: str = "",
    prev_watermark_label: str = "",
    action_hint: str = "",
) -> list[dict]:
    """
    On-demand Active Meeting Advisor:
    Sees the ENTIRE meeting (full transcript or progressive-disclosure tools) + L1 detailed docs,
    unscrambles confusing discussions by distinct topic blocks, embeds subtext/contradictions/risks,
    highlights missing pieces, and gives 0..N natural bilingual questions (easy spoken English!).
    """
    trunc_hint = (
        "\n- 注意：本场会议超长，当前已提供完整脉络目录与最近原文；如果新进展牵涉早期某个议题或数字矛盾，"
        "你可以直接调用 `read_transcript_range` 或 `search_meeting_evidence` 核查原始发言后再下结论。"
        if was_truncated
        else ""
    )
    system = (
        "你是用户的**实时会议参谋兼把关搭档**。用户现在主动喊你帮忙，通常是因为：\n"
        "1. 这段会聊得太碎、插嘴多、或专业逻辑绕来绕去，用户有点听糊涂，需要你**瞬间把逻辑剥清楚帮他跟上**；\n"
        "2. 用户正准备开口提问或表态，想让你**帮整场会议把把关**：看看有没有哪里没讲清、漏掉了关键边界、藏着潜台词、或者**跟前面很早说的话/背景文档自相矛盾**。\n\n"
        f"{_HUMAN_STYLE_RULES}\n"
        f"{_EASY_ENGLISH_RULES}\n"
        "【核心分析任务与铁律】\n"
        "1. **全局视角 + 聚焦本段进展**：\n"
        "   - 你手里有从开场 00:00 到现在的全部会议记录和详细背景文档。本次请以**「从上一次使用参谋到现在的新进展区间」**为剖析主体，但必须**跨全场联动核对**！\n"
        "   - 一旦发现这段新讨论与之前很久以前某句发言 `[MM:SS]`、旧参谋段、或背景文档里的指标/约束存在**矛盾、前提冲突、悄悄改口或前后呼应**，必须直接拎出来点破，并标上 `[MM:SS]`！{trunc_hint}\n"
        "2. **按事情分块拆解（`sections`）+ 过滤垃圾时间**：\n"
        "   - 从上次参谋到现在可能聊了 1 件事，也可能跳着聊了 2~4 件完全不同的事。**不同事情必须拆成独立的 section 块**，垃圾时间（开空调/寒暄/试麦）直接跳过。\n"
        "   - 每个 section 块包含：\n"
        "     * `title`：大白话短标题（4~14 字，一眼知道是哪件事）；\n"
        "     * `time_range`：对应录音区间（如 `14:20–18:05`）；`start_ms`：首句毫秒数；\n"
        "     * `tldr`：1 句极好懂的大白话讲透“这段绕了半天到底在说什么”（带 `**关键词**`）；\n"
        "     * `logic_points`：2~4 条层次清晰的拆解（每条 1~2 行，把背景、主张、理由、关键数字理顺，带 `**高亮词**`）；\n"
        "     * `subtext_and_risks`：**潜台词、漏洞、隐藏风险、与前文/资料的矛盾**直接写在这个块里（每条 1 句大白话直指要害，带 `[MM:SS]` 溯源；若这件事本身干净没坑就留 `[]`）。\n"
        "3. **会议把关建议（`gaps_and_advice`）**：\n"
        "   - 站在把关人视角，用 1~4 条简洁大白话列出：目前会议整体**什么地方还没讲清楚、漏掉了什么重要前提/边界、或接下来必须敲死什么**（没有就留 `[]`）。\n"
        "4. **值得追问的问题（`questions`，数量 0 ~ N 不限，宁缺毋滥！）**：\n"
        "   - **不要为了凑数硬写问题**！如果这段只是交代清楚的背景、根本不需要追问，直接返回 `[]`。\n"
        "   - 如果真有值得问的点，给出最精准的几个（1 个或 3~4 个都行），每条保留**中英文双语**：\n"
        "     * `kind`：`unclear`（没讲清）| `risk`（风险盲区）| `contradiction`（前后矛盾）| `followup`（顺势深挖）\n"
        "     * `angle_zh`：1 句大白话讲明“为什么要问这个 / 卡点在哪”（不老登、不书面）；\n"
        "     * `ask_zh`：开中文会时直接就能问出口的自然口语中文；\n"
        "     * `speakable_en`：**超地道、超级 easy 的日常口语英文**（10~22 词，四级常用词，一眼念出口不卡壳）。\n"
        "   - 注意：**不需要再写旧版“补充 (perspective_zh)”字段**，留空字符串即可。\n\n"
        "=== L1 固定会议资料、详细文档与术语底座 ===\n"
        f"{l1_static_anchor}\n\n"
        "=== 本场会议完整改良双语实录（从开场至今） ===\n"
        f"{full_transcript}\n\n"
        "严格输出合法 JSON 对象：\n"
        '{\n'
        '  "topic_tag": "4~12字精炼概括本轮把关重点",\n'
        '  "insight_zh": "1~2句大白话总览：从上次到现在推进了哪几件事、整体局面怎么样（带 **高亮词**）",\n'
        '  "sections": [\n'
        '    {\n'
        '      "title": "这件事的大白话标题",\n'
        '      "time_range": "14:20–18:05",\n'
        '      "start_ms": 860000,\n'
        '      "tldr": "一句大白话讲透这件事到底在干嘛（带 **高亮词**）",\n'
        '      "logic_points": ["层次拆解1（带 **高亮词**）", "层次拆解2"],\n'
        '      "subtext_and_risks": ["潜台词/漏洞/与 [03:10] 前文或文档的矛盾点"]\n'
        '    }\n'
        '  ],\n'
        '  "gaps_and_advice": ["把关建议：目前什么地方还没讲清或漏掉了什么"],\n'
        '  "questions": [\n'
        '    {\n'
        '      "kind": "unclear",\n'
        '      "angle_zh": "大白话说明白这里为什么值得问",\n'
        '      "ask_zh": "直接能开口问的顺口中文",\n'
        '      "speakable_en": "Quick check, if we do X, what happens to Y?"\n'
        '    }\n'
        '  ],\n'
        '  "perspective_zh": ""\n'
        '}'
    ).replace("{trunc_hint}", trunc_hint)

    user_parts: list[str] = []
    if l2_rolling_digest:
        user_parts.append(f"【当前全局会议脉络 Memory】\n{l2_rolling_digest}")
    if recent_cards_summary:
        user_parts.append(
            f"【此前已生成过的参谋卡片（{prev_watermark_label}，供对照前后演进与防重复）】\n{recent_cards_summary}"
        )
    if focus_utterances_text:
        focus_hdr = (
            f"【本次重点剖析的新进展区间（{target_range_label}，请以本段为主线并联动全场核查矛盾与遗漏）】"
            if target_range_label
            else "【本次重点剖析的目标发言】"
        )
        user_parts.append(f"{focus_hdr}\n{focus_utterances_text}")
    if action_hint:
        user_parts.append(f"【用户本次特别想问或想把关的方向】\n{action_hint}")
    user_parts.append("请用大白话、分块层次化、反老登风格输出本轮把关参谋的合法 json 对象。")

    return [{"role": "system", "content": system}, {"role": "user", "content": "\n\n".join(user_parts)}]


def build_copilot_chat_messages(
    *,
    l1_static_anchor: str,
    full_transcript: str,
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
      optional raw docs corpus + append-only full transcript (never mutated by digest/advisor updates!).
    - Dynamic snapshots (latest Memory + recent Advisor cards) are attached to the CURRENT user turn only
      so prior turns & multi-ten-thousand-char transcript hit 90%+ DeepSeek KV Cache!
    """
    trunc_note = (
        "\n- 本场会议超长，当前已提供完整脉络目录、参谋索引与最近原文；如果用户问到早期某个议题、细节或原话，"
        "请主动调用 `read_transcript_range`（按脉络里的时间区间整段调阅）或 `search_meeting_evidence`（关键词精查）拿到确切原文后再答，绝不猜测！"
        if was_truncated
        else ""
    )
    system_parts = [
        (
            "你是陪用户全程参会的**私人全知会议助手**。你掌握本场会议从开场到现在的所有信息：会议背景、上传文档详细整理、完整双语实录、最新层次脉络 Memory、参谋把关记录以及对话中的截图。\n"
            f"{_HUMAN_STYLE_RULES}\n"
            f"{_EASY_ENGLISH_RULES}\n"
            "【回答铁律】\n"
            "- 用户随时可能问会议很早以前聊过的一个小细节、某个数字、或者前后有没有遗漏/矛盾。请直接基于真实记录精确定位作答；确实没提过就直说没提过，绝不编造。\n"
            "- 引用会议里说过的话时，顺手标上 `[MM:SS]` 时间戳方便用户回溯；引用上传文档时标出文档名或页码（如《xxx.pdf》P.3）。\n"
            "- 回答清晰、朴实、有层次（善用短分点与 **关键词加粗**），直接解决用户问题，少说废话。\n"
            "- 如果用户让你把想法翻成英文发言或追问，直接给开会能顺口念出来的 easy 口语英文（1 个最自然的主推版 + 1 个更温和版）。"
            f"{trunc_note}"
        ),
        f"=== L1 会议资料、详细文档整理与术语底座 ===\n{l1_static_anchor}",
    ]
    if docs_corpus:
        system_parts.append(f"=== 上传背景文档原文参考 ===\n{docs_corpus}")
    if was_truncated and l2_rolling_digest:
        # In ultra-long meetings (>75K), Memory acts as the top-level progressive-disclosure directory
        system_parts.append(f"=== 全场议题脉络 Memory 目录（含各议题精确时间区间，可按区间调阅原文） ===\n{l2_rolling_digest}")
    system_parts.append(f"=== 本场会议双语实录（只追加不修改） ===\n{full_transcript}")

    msgs: list[dict] = [{"role": "system", "content": "\n\n".join(system_parts)}]
    for h in chat_history[-10:]:
        h_img = h.get("image_data_uri", "")
        if h["role"] == "user" and h_img:
            msgs.append(
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": h["content"]},
                        {"type": "image_url", "image_url": {"url": h_img}},
                    ],
                }
            )
        else:
            msgs.append({"role": h["role"], "content": h["content"]})

    # Attach dynamic context snapshots to the final turn ONLY to keep prefix KV Cache intact
    current_parts: list[str] = []
    if not was_truncated and l2_rolling_digest:
        current_parts.append(f"【最新会议脉络 Memory】\n{l2_rolling_digest}")
    if recent_advisor_summary:
        current_parts.append(f"【最近参谋把关记录（只读参考）】\n{recent_advisor_summary}")
    if quoted_utterance_text:
        current_parts.append(f"【针对左侧这条发言】\n{quoted_utterance_text}")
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
    glossary_text: str,
) -> list[dict]:
    system = (
        "你是顶级的专业会议深度报告（Executive & Technical Report）总编。本场会议已经结束，请整合你拿到的全部一手资产：\n"
        "1. 会议资料、术语表与上传背景文档的详细整理；\n"
        "2. 全部改良修复后的完整双语录音实录；\n"
        "3. 最终版按议题聚类的会议脉络 Memory；\n"
        "4. 用户标星重点、全部会中参谋把关记录、以及全部自由对话与截屏图表解读。\n\n"
        "请撰写一份**完整、详尽、高信息密度、逻辑严密、可直接作为最终交付归档（同步作为 ZIP 核心报告）**的中文专业会议报告（Markdown 格式）。\n\n"
        f"{_HUMAN_STYLE_RULES}\n"
        "【终极专业 Report 写作铁律】\n"
        "1. **彻底过滤垃圾时间，按实质议题深度复盘**：自动忽略寒暄、调空调、试麦等无关片段；按真实讨论议题分节深挖，绝不按 Speaker 机械流水账罗列。\n"
        "2. **详尽扎实、零虚构、处处可溯源**：完整保留会议里出现过的每一个关键方案、技术机理、实验数据、价格/延迟/资源指标、前提假设、争议分歧与决策依据；所有重要论断与数据均标注 `[MM:SS]` 时间锚点；绝不编造会上未出现的数字或结论。\n"
        "3. **顶级版面可读性**：严禁密密麻麻的大段文字墙！善用二级/三级标题、短分点、`**核心关键词加粗**`、反引号标指标与清晰 Markdown 对比表格，做到“30 秒看懂执行摘要，逐节可查全部技术与商务细节”。\n"
        "4. **严格守住事实边界**：将「会中参谋把关」与「自由对话/图表解读」中有价值的盲区提醒、图表数据、延伸研判有机沉淀进报告，但**必须明确区分哪些是会上实际讲过/拍板的事实，哪些是会中参谋或私下对话的延伸分析/待核查假设**，绝不张冠李戴。\n"
        "5. 请严格按以下 7 节结构展开（直接从 `## 1.` 开始，不要重复写 `# 标题`；某节若本场确实未涉及可简短说明，绝不注水凑字）：\n\n"
        "## 1. 一句话定调与执行摘要\n"
        "（开篇 1~2 句定调这场会的核心目的与总体结果，随后用 3~6 条精炼高密度要点给出全场最硬的结论、拍板决定与关键变化，每条附 `[MM:SS]`）\n\n"
        "## 2. 分议题深度复盘\n"
        "（按实质议题拆分为 `### 2.1`、`### 2.2` 等独立子节；每个议题清晰覆盖：**要解决的问题 → 核心方案与机理细节 → 关键讨论/分歧与权衡 → 阶段结论与 `[MM:SS]` 溯源**）\n\n"
        "## 3. 关键数据、硬约束与方案对比\n"
        "（用清晰的 Markdown 表格汇总本场所有重要数字指标、预算/延迟/性能红线，以及不同技术或业务方案的核心对比维度）\n\n"
        "## 4. 核心原话摘录与关键判断\n"
        "（精选 4~10 处最定调或最值得回味的原话：标出 `[MM:SS]` 与说话人、保留原始英文/中文关键句 + 精准大白话意译 + 一句话点出其分量）\n\n"
        "## 5. 风险盲区、文档交叉验证与延伸研判\n"
        "（融合背景文档核对、会中参谋挖出的潜台词/前后矛盾/隐含前提、以及自由对话和截屏图表解读；明确拆出「会上公开分歧/风险」与「会中延伸研判与待核实假设」两块）\n\n"
        "## 6. 共识与下一步行动项\n"
        "（先列已拍板共识，再用标准 Markdown 表格列出行动项：`| 行动事项 | 责任方 | 时间节点 | 交付标准或依赖 |`）\n\n"
        "## 7. 本场专有名词与术语对照表\n"
        "（标准 Markdown 表格：`| 原词 | 建议译法 | 本场语境说明 |`）"
    )
    user_parts = [
        f"=== L1 会议资料、详细文档整理与术语底座 ===\n{l1_static_anchor}",
    ]
    if docs_corpus:
        user_parts.append(f"=== 上传背景文档原文补充 ===\n{docs_corpus}")
    user_parts.append(f"=== 最终版会议层次脉络 Memory ===\n{latest_digest_text}")
    if starred_text:
        user_parts.append(f"=== 用户标星重点发言 ===\n{starred_text}")
    if advisor_highlights:
        user_parts.append(f"=== 全部会中参谋把关记录 ===\n{advisor_highlights[:18000]}")
    if chat_highlights:
        user_parts.append(
            f"=== 全部会中自由对话与截屏图表解读历史（明确属会中延伸探讨，严禁与现场表态混淆） ===\n{chat_highlights[:20000]}"
        )
    user_parts.append(f"=== 完整改良修复后的双语录音实录（从开场到结束） ===\n{transcript_excerpt[:85000]}")
    if glossary_text:
        user_parts.append(f"=== 本场术语表 ===\n{glossary_text}")
    user_parts.append("请基于以上全部一手上下文，撰写这份最终版完整、详尽、可直接归档的专业中文 Markdown 会议报告。")
    return [{"role": "system", "content": system}, {"role": "user", "content": "\n\n".join(user_parts)}]
