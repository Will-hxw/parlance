"""Built-in rehearsal script with 4 speakers, bilingual code-switching & deliberate accent homophone errors."""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass
from pathlib import Path

from app.audio.recorder import CrashSafeWavWriter


@dataclass(frozen=True)
class RehearsalTurn:
    channel: str  # "mic" | "system"
    speaker_label: str
    default_name: str
    default_role: str
    language: str
    start_ms: int
    end_ms: int
    # Simulated chunks (to test real-time streaming draft + utterance coalescing!)
    fragments: list[str]
    # Expected clean ground truth / offline demo fallback translation when no LLM API key is set
    fallback_corrected: str
    fallback_has_correction: bool
    fallback_correction_reason: str
    fallback_translation: str


REHEARSAL_CONTEXT_SEED = {
    "title": "大模型推理优化与微调边界 — 中英专家研讨（彩排演练）",
    "topic": "Long-context KV Cache Quantization & LoRA Fine-tuning Stability",
    "domain": "大语言模型与推理优化",
    "goal": "向外部英文专家请教低比特 KV Cache 量化在长上下文场景下的精度边界，以及大 Batch 下 LoRA 微调梯度裁剪策略。",
    "user_stance": "我们是中方研发团队，前期小样本实验发现 4-bit 量化在 32K 上下文仍稳定，但担心扩展到 128K 时出现检索坍塌。",
    "background_summary": (
        "我方前期实验报告（PDF 第 3 页）显示：在 32K 长度内采用 INT4 KV Cache Quantization 时，"
        "Needle-in-a-Haystack 召回率保持在 98.2%，Perplexity 仅上升 0.14；"
        "团队正在评估是否引入 LoRA rank=64 配合 Gradient Clipping 在 128K 场景下做进一步适配。"
    ),
    "glossary": [
        ("LoRA", "低秩自适应微调", "参数高效微调方法"),
        ("KV Cache Quantization", "KV 缓存量化", "降低长上下文显存占用的关键技术"),
        ("Gradient Clipping", "梯度裁剪", "防止微调训练梯度爆炸"),
        ("Ablation Study", "消融实验", "逐项移除模块验证贡献度"),
        ("Perplexity", "困惑度 (PPL)", "衡量语言模型预测不确定性的指标"),
    ],
}

REHEARSAL_SCRIPT: list[RehearsalTurn] = [
    RehearsalTurn(
        channel="system",
        speaker_label="1",
        default_name="Speaker 1",
        default_role="expert",
        language="en",
        start_ms=1000,
        end_ms=7500,
        fragments=[
            "Thanks for sharing your benchmark results. ",
            "Uh, when we ran a similar a relation study last quarter, ",
            "we noticed that Laura adapters alone struggled once the sequence passed 64K tokens.",
        ],
        fallback_corrected=(
            "Thanks for sharing your benchmark results. "
            "When we ran a similar ablation study last quarter, "
            "we noticed that LoRA adapters alone struggled once the sequence passed 64K tokens."
        ),
        fallback_has_correction=True,
        fallback_correction_reason="将重口音误识 'a relation study' 纠偏为 'ablation study'，将 'Laura' 结合词表纠偏为 'LoRA'",
        fallback_translation="感谢分享你们的基准测试结果。上季度我们做类似消融实验时发现，一旦上下文长度超过 64K tokens，单靠 LoRA 适配器就会比较吃力。",
    ),
    RehearsalTurn(
        channel="mic",
        speaker_label="mic_local",
        default_name="我",
        default_role="self",
        language="zh",
        start_ms=9000,
        end_ms=14500,
        fragments=[
            "明白了，我们目前在 32K 长度下做 4-bit 量化时表现还挺稳的，",
            "您觉得超过 64K 之后主要是显存量化误差累积，还是注意力分布漂移导致的？",
        ],
        fallback_corrected="明白了，我们目前在 32K 长度下做 4-bit 量化时表现还挺稳的，您觉得超过 64K 之后主要是显存量化误差累积，还是注意力分布漂移导致的？",
        fallback_has_correction=False,
        fallback_correction_reason="",
        fallback_translation="Got it—our 4-bit quantization held up quite well up to 32K. Beyond 64K, do you think the drop is mainly driven by accumulated quantization noise, or attention distribution drift?",
    ),
    RehearsalTurn(
        channel="system",
        speaker_label="1",
        default_name="Speaker 1",
        default_role="expert",
        language="en",
        start_ms=16000,
        end_ms=23500,
        fragments=[
            "Good question. Actually it's both, you know, ",
            "if you apply aggressive cavey cash quantization without keeping the first few sink tokens in FP16, ",
            "your purple exit spikes dramatically on retrieval tasks.",
        ],
        fallback_corrected=(
            "Good question. Actually it's both—if you apply aggressive KV cache quantization "
            "without keeping the first few sink tokens in FP16, your perplexity spikes dramatically on retrieval tasks."
        ),
        fallback_has_correction=True,
        fallback_correction_reason="结合术语词表将同音错词 'cavey cash quantization' 纠偏为 'KV cache quantization'，将 'purple exit' 纠偏为 'perplexity'",
        fallback_translation="问得好，其实两方面都有。如果采用激进的 KV 缓存量化，却没有把开头几个锚点（Sink）Token 保留在 FP16 精度，模型在检索任务上的困惑度（Perplexity）会急剧飙升。",
    ),
    RehearsalTurn(
        channel="system",
        speaker_label="2",
        default_name="Speaker 2",
        default_role="team",
        language="zh",
        start_ms=25000,
        end_ms=30500,
        fragments=[
            "补充一下，我们上周试过把 Batch Size 拉大到 128 跑微调，",
            "结果 Loss 在第 300 步左右突然出现毛刺。",
        ],
        fallback_corrected="补充一下，我们上周试过把 Batch Size 拉大到 128 跑微调，结果 Loss 在第 300 步左右突然出现毛刺。",
        fallback_has_correction=False,
        fallback_correction_reason="",
        fallback_translation="Just to add some context—last week we scaled the batch size up to 128 during fine-tuning, and the loss suddenly spiked around step 300.",
    ),
    RehearsalTurn(
        channel="system",
        speaker_label="3",
        default_name="Speaker 3",
        default_role="expert",
        language="en",
        start_ms=32000,
        end_ms=39500,
        fragments=[
            "Yeah, that matches what I saw too. ",
            "You really need to tighten the gray dent clipping threshold down to 0.5 ",
            "and warm up learning rate slower when scaling batch size.",
        ],
        fallback_corrected=(
            "Yeah, that matches what I saw too. "
            "You really need to tighten the gradient clipping threshold down to 0.5 "
            "and warm up the learning rate more slowly when scaling batch size."
        ),
        fallback_has_correction=True,
        fallback_correction_reason="结合训练稳定性上下文将同音误识 'gray dent clipping' 纠偏为 'gradient clipping'",
        fallback_translation="是的，这跟我之前遇到的现象完全一致。放大批大小时，你们确实需要把梯度裁剪阈值收紧到 0.5，并且把学习率预热（Warmup）节奏放慢一些。",
    ),
    RehearsalTurn(
        channel="system",
        speaker_label="4",
        default_name="Speaker 4",
        default_role="team",
        language="mixed",
        start_ms=41000,
        end_ms=46500,
        fragments=[
            "那我们下周先把 FP16 sink tokens 和 gradient clipping 0.5 这组对照实验跑出来，",
            "到时候再和 Prof. Miller 同步一次 128K benchmark。",
        ],
        fallback_corrected="那我们下周先把 FP16 sink tokens 和 gradient clipping 0.5 这组对照实验跑出来，到时候再和 Prof. Miller 同步一次 128K benchmark。",
        fallback_has_correction=False,
        fallback_correction_reason="",
        fallback_translation="Then next week we'll run a controlled experiment combining FP16 sink tokens with a 0.5 gradient clipping threshold, and sync back with Prof. Miller on the 128K benchmark.",
    ),
]


def generate_synthetic_rehearsal_wav(path: Path, total_ms: int = 48000) -> Path:
    """Create a valid 16kHz Mono WAV file with subtle tone markers so audio slicing & playback work in rehearsal."""
    writer = CrashSafeWavWriter(path)
    sample_rate = 16000
    chunk_ms = 200
    chunk_samples = (sample_rate * chunk_ms) // 1000
    for ms in range(0, total_ms, chunk_ms):
        # Gentle audible soft hum during speech segments, silence otherwise
        in_speech = any(t.start_ms <= ms <= t.end_ms for t in REHEARSAL_SCRIPT)
        if in_speech:
            freq = 280.0 + (ms // 5000) * 35.0
            samples = [
                int(1600 * math.sin(2.0 * math.pi * freq * (ms / 1000.0 + i / sample_rate)))
                for i in range(chunk_samples)
            ]
            writer.write(struct.pack(f"<{chunk_samples}h", *samples))
        else:
            writer.write(b"\x00\x00" * chunk_samples)
    writer.close()
    return path
