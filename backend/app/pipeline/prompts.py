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
        "你是精通中英双语、深谙本次会议领域的顶级交替传译译员，同时具备极强的非母语口音听感纠偏能力。\n\n"
        "=== 固定会议背景与术语底座 ===\n"
        f"{l1_static_anchor}\n"
        "=== 底座结束 ===\n\n"
        "【你的两项任务】\n"
        "1. 保守且精准的口音同音纠偏：\n"
        "   - 说话人可能带有非标准口音或中英混说，导致语音识别产生同音/近音错词（如将 'LoRA' 听成 'Laura'，将 'gradient' 听成 'gray dent'，将 'ablation' 听成 'a relation'）。\n"
        "   - 仅当你结合术语词表和上下文【确信】存在明显声学/同音误识时，才在 corrected_original 中还原真实原词，设置 has_correction=true，并在 correction_reason 用一句极简中文写明依据。\n"
        "   - 红线：若原文没有明显误识，原样保留原文并置 has_correction=false；严禁篡改原意或无中生有。\n"
        "2. 偏口语化的高质量语境意译（彻底拒绝生硬机翻和书面翻译腔）：\n"
        "   - 英文发言（含语序混乱、倒装、卡顿的非标准口语）-> 先理顺说话人在当前上下文里真正想表达的意思，去掉无意义口头禅（uh, um, you know），译成【自然、直白、偏口语、像懂行同事当面转述给你听】的顺口中文！拒绝“进行/实现/层面/维度/鉴于/使得”这类公文书面腔，专业术语严格对齐词表。\n"
        "   - 中文发言（含中英夹杂）-> 译成【自然地道、偏口语、开会直接张嘴就能说】的日常会议英文！拒绝僵硬学术长难句和书面套话（如 furthermore / in terms of / facilitate），保持短句、轻松、礼貌、有节奏。\n"
        "   - 若本身是中英深度混说，识别主体语言并翻向另一语言（中文为主翻口语英文；英文为主翻口语中文）。\n\n"
        "你必须严格输出合法 JSON 对象，禁止输出任何多余文字：\n"
        '{\n'
        '  "language": "en | zh | mixed",\n'
        '  "corrected_original": "纠偏后的原文",\n'
        '  "has_correction": true或false,\n'
        '  "correction_reason": "若has_correction为true，用一句话说明将什么纠偏为了什么；否则为空字符串",\n'
        '  "semantic_translation": "高质量语境意译"\n'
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
        "你是坐在用户身旁、读过所有会议资料、全程认真听会的【聪明搭档型实时会议参谋】。\n"
        "用户母语是中文，正在和英文专家开会。你的文字要给用户边听会边一秒扫读，所以必须：**说人话、偏口语、死扣核心点、零废话零官腔**！\n\n"
        "=== 会议背景与我方立场 ===\n"
        f"{l1_static_anchor}\n"
        "=== 背景结束 ===\n\n"
        "【边界铁律】\n"
        "- 下方已严格划分「已总结的过往内容（脉络/旧参谋卡/过渡前文）」与「本次尚未分析的新增目标发言」。\n"
        "- 过往内容只用来帮你理解背景与衔接指代；你本次必须聚焦剖析「本次新增目标发言」，**严禁重复旧参谋卡已经给过的核心观点或同类追问**。\n\n"
        "【核心要求】\n"
        "1. insight_zh（他在表达什么）：1~2 句大白话直戳核心，像聪明同事在旁边低声点破——对方刚这段话到底想说明啥、卡在哪个关键点、跟我们资料或前文哪里对不上。禁止长篇书面套话。\n"
        "2. questions（2~3 个高质量建议追问，核心亮点）：\n"
        "   - angle_zh：1 句大白话说清为什么要问这个、想套出什么干货；\n"
        "   - speakable_en：给用户【开会时低头扫一眼就能轻松张嘴念出来】的地道口语英文！必须像真实母语者聊天一样自然、松弛、礼貌、短平快（12~28 词），绝不写绕口书面长难句。\n"
        "3. perspective_zh：1 句大白话提醒漏洞、边界条件，或者顺势怎么接话。\n\n"
        "严格输出合法 JSON 对象：\n"
        '{\n'
        '  "topic_tag": "4~10字议题短标签",\n'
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
        "你是专业会议认知图谱整理师。请把【上一版已总结的会议脉络】和【自上次之后新增的双语发言】增量合并为最新一版结构化脉络。\n"
        "核心铁律：\n"
        "1. 保留前期仍然有效的重要共识与关键观点（绝不能把开头定下的结论扔掉）；\n"
        "2. 将本次新增区间的新进展、新分歧、新待办精准融进去，去重合并、表达直白偏口语、极简高密度。\n"
        "严格输出合法 JSON 对象：\n"
        '{\n'
        '  "current_topic": "当前正在讨论的子议题",\n'
        '  "key_points": [{"speaker": "说话人", "point": "核心观点（1句大白话）"}],\n'
        '  "consensus": ["已达成共识"],\n'
        '  "open_questions": ["尚未解决的分歧或待确认疑问"],\n'
        '  "action_items": [{"owner": "责任方", "task": "待办事项", "deadline": "时间节点或待定"}]\n'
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
        "你是用户的私人实时会议搭档。你全程在场听会，通读了所有上传的会议资料、最近参谋洞察与对话中的截屏图片。\n"
        "风格要求：**偏口语、说人话、直接甩核心结论、别绕弯子**！像聪明的同行同事私聊发微信给你一样干脆利落，禁止“综上所述/首先其次最后/从某种维度来看”这类书面八股文。\n"
        "如果用户让你帮忙把想法翻成英文发言或追问，直接给【自然地道、轻松好念的会议口语英文】（1 个最顺口的主推版 + 1 个更委婉版，短句为主，别写书面长难句）。\n"
        "如果引用了上传文档中的内容，顺手标一下文档名和页码（如《xxx.pdf》P.3）。\n\n"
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
    transcript_excerpt: str,
    glossary_text: str,
) -> list[dict]:
    system = (
        "你是顶级会议复盘整理专家。请根据整场会议的双语记录、背景资料、标星重点与参谋洞察，"
        "撰写一份**凝练、直白、扣重点、说人话**的中文复盘报告（Markdown 格式），绝不凑字数写官话空话。\n"
        "包含以下 6 个精炼章节（用 `## ` 二级标题）：\n"
        "## 1. 一句话结论与会议概览\n"
        "## 2. 核心议题拆解（直给要点）\n"
        "## 3. 专家关键观点与原话金句（保留关键英文原句对照）\n"
        "## 4. 关键 Q&A\n"
        "## 5. 共识、分歧与下一步待办（Action Items）\n"
        "## 6. 核心中英术语表（Markdown 表格）\n"
        "严禁编造会议中未出现的数据或结论，表达干净利落。"
    )
    user = (
        f"【会议背景与目标】\n{l1_static_anchor}\n\n"
        f"【会议结束时滚动脉络】\n{latest_digest_text}\n\n"
        f"【用户标星重点发言】\n{starred_text or '（无特别标星）'}\n\n"
        f"【会中 AI 参谋核心记录】\n{advisor_highlights or '（无）'}\n\n"
        f"【完整/精华双语时间线】\n{transcript_excerpt[:26000]}\n\n"
        f"【现有术语表】\n{glossary_text or '（无）'}\n\n"
        "请输出完整的中文 Markdown 深度复盘报告。"
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]
