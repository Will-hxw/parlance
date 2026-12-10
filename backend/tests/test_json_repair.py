"""Unit tests for resilient JSON extraction & thinking-block stripping."""

from app.llm.json_repair import parse_json_resilient, parse_structured
from app.pipeline.prompts import RefineOutputSchema


def test_strips_think_block_and_markdown_fence():
    raw = """
    <think>
    The speaker said "Laura" which is clearly "LoRA" in this fine-tuning context.
    </think>
    Here is the structured output:
    ```json
    {
      "language": "en",
      "corrected_original": "We use LoRA adapters.",
      "has_correction": true,
      "correction_reason": "将 Laura 纠偏为 LoRA",
      "semantic_translation": "我们使用低秩自适应微调（LoRA）适配器。",
    }
    ```
    """
    parsed = parse_structured(raw, RefineOutputSchema)
    assert parsed.has_correction is True
    assert "LoRA" in parsed.corrected_original
    assert "低秩" in parsed.semantic_translation


def test_repairs_unescaped_newlines_inside_string():
    raw = '{"a": "line1\nline2", "b": 2,}'
    data = parse_json_resilient(raw)
    assert data["a"] == "line1\nline2"
    assert data["b"] == 2
