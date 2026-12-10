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


class AdvisorQuestion(BaseModel):
    angle_zh: str = Field(..., min_length=1)
    speakable_en: str = Field(..., min_length=1)


class AdvisorCardSchema(BaseModel):
    topic_tag: str = "当前讨论"
    insight_zh: str = Field(..., min_length=1)
    questions: list[AdvisorQuestion] = Field(default_factory=list)
    perspective_zh: str = ""


class DigestKeyPoint(BaseModel):
    # Chronological logic-stage structure (primary)
    stage: str = ""
    title: str = ""
    summary: str = ""
    points: list[str] = Field(default_factory=list)
    # Legacy fallback fields (kept for compatibility)
    speaker: str = ""
    point: str = ""


class DigestActionItem(BaseModel):
    owner: str = "待定"
    task: str = ""
    deadline: str = "待定"


class LiveDigestSchema(BaseModel):
    current_topic: str = "讨论进行中"
    key_points: list[DigestKeyPoint] = Field(default_factory=list)
    consensus: list[str] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    action_items: list[DigestActionItem] = Field(default_factory=list)


_HUMAN_STYLE_RULES = (
    "【写作风格与可读性硬约束（必须严格遵守）】\n"
    "- 像一个头脑清醒、说话朴实的真同事写的工作备忘录：平实、克制、直接说事、好扫读。\n"
    "- 严禁使用长破折号（——），改用逗号、句号或自然分句。\n"
    "- 严禁使用 AI 腔和营销号词汇（如：胜负手、翻转、喂进去、套出、干货、直戳、颠覆、赋能、抓手、闭环、底层逻辑、维度、层面、综上所述、值得注意的是）。\n"
    "- 不要动不动给普通中文词加双引号强调，只有直接引用对方原词或专有名词时才加。\n"
    "- 句子尽量短而清楚，把复杂意思平铺直叙讲明白，可读性优先。\n"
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
        f"【上传资料内容】\n{docs_combined[:24000]}\n\n"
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
    system message holds ONLY static instructions + L1 anchor.
    """
    system = (
        "你是精通中英双语、深谙本次会议领域的顶级会议速记编辑与交替传译译员，同时具备极强的非母语口音听感纠偏能力。\n"
        "真实会议语音转文字往往很碎，夹杂大量口癖（uh/um/like/you know/呃/嗯/那个/就是/然后）、结巴和重复绕圈强调。\n\n"
        "=== 固定会议背景与术语底座 ===\n"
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


def build_advisor_card_messages(
    *,
    l1_static_anchor: str,
    l2_rolling_digest: str,
    l3_recent_window: str = "",
    l4_recalled: str = "",
    focus_utterances_text: str = "",
    recent_cards_summary: str = "",
    bridge_context_text: str = "",
    digest_range_label: str = "",
    target_range_label: str = "",
    action_hint: str = "",
) -> list[dict]:
    system = (
        "你是陪用户一起开会、读过所有会议资料的同事兼实时会议参谋。\n"
        "用户母语是中文，正在和英文专家开会。你的内容给用户边听会边快速扫读，务必朴实清楚、一看就懂。\n\n"
        f"{_HUMAN_STYLE_RULES}\n"
        "=== 会议背景与我方立场 ===\n"
        f"{l1_static_anchor}\n"
        "=== 背景结束 ===\n\n"
        "【边界要求】\n"
        "- 下方已明确区分「过往已总结内容（脉络/旧参谋卡/过渡前文）」与「本次新增目标发言」。\n"
        "- 过往内容仅用于理解上下文衔接；你本次只聚焦剖析「本次新增目标发言」，不要重复旧参谋卡已经提过的观点或同类追问。\n\n"
        "【输出内容要求】\n"
        "1. insight_zh（他在说什么）：用 1~2 句朴实平实的话（总共 40~85 字）把对方刚这段的核心意思讲透，顺带点出和前文或资料的关系。像真人随手记下的要点，不要用破折号，不要刻意造词。\n"
        "2. questions（给出 2 个最值得问的追问，宁缺毋滥）：\n"
        "   - angle_zh：1 句简单平实的中文（15~32 字），直接说清问这个想弄明白什么；\n"
        "   - speakable_en：开会时看着就能自然念出口的日常英文口语（12~26 词，礼貌、轻松、短句，不写书面长句）。\n"
        "3. perspective_zh：1 句朴实的补充提醒（20~50 字），指出对方没展开的细节、潜在风险或可顺手确认的点。\n\n"
        "严格输出合法 JSON 对象：\n"
        '{\n'
        '  "topic_tag": "3~8字朴实短标签",\n'
        '  "insight_zh": "...",\n'
        '  "questions": [\n'
        '    {"angle_zh": "...", "speakable_en": "..."},\n'
        '    {"angle_zh": "...", "speakable_en": "..."}\n'
        '  ],\n'
        '  "perspective_zh": "..."\n'
        '}'
    )
    digest_hdr = f"【已总结的历史会议脉络（{digest_range_label}，仅作背景）】" if digest_range_label else "【已总结的历史会议脉络（仅作背景）】"
    user_parts = [f"{digest_hdr}\n{l2_rolling_digest}"]
    if recent_cards_summary:
        user_parts.append(
            f"【此前已推送的参谋卡片（已分析过的录音区间与角度，严禁重复）】\n{recent_cards_summary}"
        )
    if bridge_context_text:
        user_parts.append(
            f"【紧邻本次新发言的过渡前文（已分析过，仅用于衔接上下文与代词指代）】\n{bridge_context_text}"
        )
    elif l3_recent_window:
        user_parts.append(f"【近期对话背景窗口】\n{l3_recent_window}")
    if l4_recalled:
        user_parts.append(f"【相关背景资料原文召回】\n{l4_recalled}")
    if focus_utterances_text:
        focus_hdr = (
            f"【本次尚未分析的新增目标发言（重点分析对象 · 录音区间 {target_range_label}）】"
            if target_range_label
            else "【本次重点分析的目标发言】"
        )
        user_parts.append(f"{focus_hdr}\n{focus_utterances_text}")
    if action_hint:
        user_parts.append(f"【用户特别指示】\n{action_hint}")
    user_parts.append("请严格针对「本次目标发言」输出高密度、偏口语的 json 参谋卡片。")

    return [{"role": "system", "content": system}, {"role": "user", "content": "\n\n".join(user_parts)}]


def build_live_digest_messages(
    *,
    l1_static_anchor: str,
    previous_digest_json: str,
    new_utterances_text: str,
    previous_range_label: str = "",
    new_range_label: str = "",
) -> list[dict]:
    system = (
        "你是会议逻辑整理师。请把【上一版已整理的会议脉络】与【本次新增的会议发言】增量合并，持续维护一整份按时间先后推进的会议逻辑主线。\n\n"
        f"{_HUMAN_STYLE_RULES}\n"
        "【脉络整理铁律】\n"
        "1. **绝对不要按说话人机械罗列**（不要在正文里写 Speaker 1 说、Speaker 2 说），这里不关心谁说了哪句，只关心整场会按时间先后是怎么一层层展开讨论的。\n"
        "2. 将整场会议按时间顺序归纳为 **2~6 个逻辑阶段**（放在 `key_points` 数组里）。每个阶段包含：\n"
        "   - `stage`：大致录音时间段（如 `00:00–02:10`）；\n"
        "   - `title`：简洁清晰的阶段标题（6~14 字，体现话题推进）；\n"
        "   - `summary`：1 句平实的话概括这一阶段的核心结论或承上启下的逻辑（20~55 字）；\n"
        "   - `points`：1~3 条极简短要点（每条 12~35 字，合并同类内容，绝不流水账重复）。\n"
        "3. 增量合并时：保留早期仍有效的主线阶段；如果新增发言仍在深化最后一个阶段，就融合进该阶段；如果聊到了新话题，就按时间顺序在末尾追加新阶段。\n"
        "4. `consensus` / `open_questions` / `action_items` 只填会议里确实提到的内容，没有就留空数组 `[]`，绝不硬凑。\n\n"
        "严格输出合法 JSON 对象：\n"
        '{\n'
        '  "current_topic": "一句话概括整场会议的核心主线（10~24字，朴实直白）",\n'
        '  "key_points": [\n'
        '    {\n'
        '      "stage": "00:00–02:10",\n'
        '      "title": "阶段标题",\n'
        '      "summary": "这一阶段的核心逻辑与结论（1句平实短话）",\n'
        '      "points": ["关键支撑点1", "关键支撑点2"]\n'
        '    }\n'
        '  ],\n'
        '  "consensus": ["已达成的共识（没有则为空数组）"],\n'
        '  "open_questions": ["还没聊透或待确认的问题（没有则为空数组）"],\n'
        '  "action_items": [{"owner": "责任方", "task": "待办", "deadline": "时间或待定"}]\n'
        '}'
    )
    prev_hdr = (
        f"【上一版已总结的会议脉络（已覆盖：{previous_range_label}）】"
        if previous_range_label
        else "【上一版已总结的会议脉络】"
    )
    new_hdr = (
        f"【本次新增尚未总结的会议发言（待融合区间：{new_range_label}）】"
        if new_range_label
        else "【本次新增尚未总结的会议发言】"
    )
    user = (
        f"【会议背景】\n{l1_static_anchor}\n\n"
        f"{prev_hdr}\n{previous_digest_json or '（首次生成，尚无历史脉络）'}\n\n"
        f"{new_hdr}\n{new_utterances_text}\n\n"
        "请增量融合并返回合法 json 对象。"
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def build_copilot_chat_messages(
    *,
    l1_static_anchor: str,
    l2_rolling_digest: str,
    l3_recent_window: str,
    l4_recalled: str,
    chat_history: list[dict],
    user_question: str,
    recent_advisor_summary: str = "",
    quoted_utterance_text: str = "",
    image_data_uri: str = "",
) -> list[dict]:
    system = (
        "你是陪用户一起开会的私人会议助手。你全程在场听会，通读了所有上传的背景文档、最近参谋记录与对话中的截屏图片。\n"
        f"{_HUMAN_STYLE_RULES}\n"
        "- 回复保持朴实、偏口语、直接讲重点，适当用短列表分段方便扫读，少废话。\n"
        "- 如果用户让你把想法翻成英文发言或追问，直接给自然好念的会议口语英文（1 个最顺口的主推版 + 1 个更委婉版，短句为主）。\n"
        "- 如果引用了上传文档中的内容，顺手标明文档名和页码（如《xxx.pdf》P.3）。\n\n"
        f"=== 会议静态背景与术语 ===\n{l1_static_anchor}\n\n"
        f"=== 当前滚动会议脉络 ===\n{l2_rolling_digest}\n\n"
        f"=== 最近对话记录 ===\n{l3_recent_window}"
        + (f"\n\n=== 中间栏最近推送的参谋洞察与建议追问（只读参考） ===\n{recent_advisor_summary}" if recent_advisor_summary else "")
        + (f"\n\n=== 检索召回的历史发言与文档原文 ===\n{l4_recalled}" if l4_recalled else "")
    )
    msgs: list[dict] = [{"role": "system", "content": system}]
    for h in chat_history[-8:]:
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

    text_body = user_question
    if quoted_utterance_text:
        text_body = f"【针对左侧这条发言】\n{quoted_utterance_text}\n\n【我的问题】\n{user_question}"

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
    latest_digest_text: str,
    starred_text: str,
    advisor_highlights: str,
    chat_highlights: str = "",
    transcript_excerpt: str,
    glossary_text: str,
) -> list[dict]:
    system = (
        "你是专业的会议总结报告撰写人。请综合利用本场会议的全部可用上下文（会议背景与文档、逻辑脉络、完整双语实录、标星重点、会中参谋分析、以及用户会中自由对话与图表解读），"
        "整理出一份**极其好读、朴实自然、逻辑严密、可直接归档发给团队**的完整中文会议总结报告（Markdown 格式）。\n\n"
        f"{_HUMAN_STYLE_RULES}\n"
        "【事实与排版铁律】\n"
        "- 绝不写大段密密麻麻的文字墙，全部拆成清晰的短分点（每点尽量 1~2 行，把核心词用 `**加粗**` 标出）。\n"
        "- 按议题逻辑推进来整理，不要按 Speaker 流水账堆砌；严禁编造会议中未出现的数据或结论。\n"
        "- 对于「会中自由对话与图表解读」里的内容：可将有价值的图表数据与延伸分析自然融入相应议题或专设小节，但**绝不能把用户私下假设误写成参会人在会上说出口的结论**。\n"
        "- 使用以下精炼结构（用 `## ` 二级标题，某节若本场确实没发生可一句话带过）：\n"
        "## 1. 一句话总结与核心结论\n"
        "## 2. 会议逻辑脉络与核心内容（按讨论推进分小节）\n"
        "## 3. 关键判断与原话摘录（保留最有价值的英文原句对照）\n"
        "## 4. 关键问答、延伸分析与图表要点\n"
        "## 5. 共识、待确认与下一步待办\n"
        "## 6. 本场核心术语（Markdown 表格）"
    )
    user_parts = [
        f"【会议背景与文档摘要】\n{l1_static_anchor}",
        f"【会议逻辑脉络】\n{latest_digest_text}",
        f"【用户标星重点发言】\n{starred_text or '（无特别标星）'}",
        f"【会中 AI 参谋核心洞察与建议追问】\n{advisor_highlights or '（无）'}",
    ]
    if chat_highlights:
        user_parts.append(
            f"【会中自由对话与图表解读记录（仅供参考与提炼，勿将私下假设写成现场发言）】\n{chat_highlights[:8000]}"
        )
    user_parts.append(f"【完整双语实录】\n{transcript_excerpt[:30000]}")
    user_parts.append(f"【本场术语表】\n{glossary_text or '（无）'}")
    user_parts.append("请输出完整的中文 Markdown 会议总结报告。")
    return [{"role": "system", "content": system}, {"role": "user", "content": "\n\n".join(user_parts)}]
