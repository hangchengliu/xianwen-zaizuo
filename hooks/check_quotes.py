"""Hook: validate summary JSON structure and verify quotes against interviewee answers."""

import json
import re
import unicodedata
from typing import Any, Dict, List, Optional, Set, Tuple

VALID_DECISIONS = ("继续", "修改", "放下")
_QUOTE_WRAPPERS = (("「", "」"), ("『", "』"), ("“", "”"), ('"', '"'), ("'", "'"))


def strip_outer_quotes(text: str) -> str:
    """Strip redundant outer quote characters so rendering does not double-wrap."""
    cleaned = (text or "").strip()
    changed = True
    while changed and len(cleaned) >= 2:
        changed = False
        for left, right in _QUOTE_WRAPPERS:
            if cleaned.startswith(left) and cleaned.endswith(right):
                cleaned = cleaned[1:-1].strip()
                changed = True
    return cleaned


def normalize_for_match(text: str) -> str:
    """Strip whitespace, punctuation, and symbols so verbatim substrings compare cleanly."""
    chars: List[str] = []
    for ch in text or "":
        if ch.isspace():
            continue
        cat = unicodedata.category(ch)
        if cat and cat[0] in ("P", "S", "Z"):
            continue
        chars.append(ch.lower())
    return "".join(chars)


def strip_code_fence(raw: str) -> str:
    """Unwrap a ```json ... ``` fence so JSON parsing works on fenced model output."""
    text = (raw or "").strip()
    fence_match = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, flags=re.DOTALL | re.IGNORECASE)
    if fence_match:
        return fence_match.group(1).strip()
    return text


def parse_notes_json(raw_text: str) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Parse and validate the 4-section JSON summary returned by the model."""
    cleaned = strip_code_fence(raw_text)
    if not cleaned:
        return None, "纪要输出为空"

    data = None
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end > start:
            try:
                data = json.loads(cleaned[start : end + 1])
            except json.JSONDecodeError as exc:
                return None, f"JSON 解析失败：{exc}"
        else:
            return None, "未找到合法 JSON 对象"

    if not isinstance(data, dict):
        return None, "纪要根节点不是 JSON 对象"

    required_keys = ("quotes", "needs", "hypotheses", "recommendation")
    missing = [k for k in required_keys if k not in data]
    if missing:
        return None, f"缺少必需字段：{', '.join(missing)}"

    for list_key in ("quotes", "needs", "hypotheses"):
        if not isinstance(data[list_key], list):
            return None, f"字段 {list_key} 必须为数组"
        cleaned_items = [item for item in data[list_key] if item is not None]
        if not all(isinstance(item, str) for item in cleaned_items):
            return None, f"字段 {list_key} 的元素必须为字符串"
        data[list_key] = cleaned_items

    rec = data["recommendation"]
    if not isinstance(rec, dict) or "decision" not in rec or "reason" not in rec:
        return None, "recommendation 必须包含 decision 和 reason"

    decision = str(rec["decision"]).strip()
    if decision not in VALID_DECISIONS:
        return None, f"recommendation.decision 必须为 继续/修改/放下 之一，实际为：{decision}"

    reason = str(rec["reason"]).strip()
    if not reason:
        return None, "recommendation.reason 不能为空"

    return data, None


def verify_quotes(quotes: List[Any], interviewee_answers: List[str]) -> Tuple[List[str], List[str]]:
    """Keep only deduplicated quotes that appear verbatim (ignoring punctuation/whitespace)."""
    norm_answers = [normalize_for_match(ans) for ans in interviewee_answers if normalize_for_match(ans)]
    verified: List[str] = []
    rejected: List[str] = []
    seen_verified: Set[str] = set()
    seen_rejected: Set[str] = set()

    for item in quotes:
        if not isinstance(item, str):
            continue
        quote_str = strip_outer_quotes(item)
        if not quote_str:
            continue
        norm_quote = normalize_for_match(quote_str)
        if norm_quote and any(norm_quote in ans for ans in norm_answers):
            if norm_quote not in seen_verified:
                seen_verified.add(norm_quote)
                verified.append(quote_str)
        else:
            key = norm_quote or quote_str
            if key not in seen_rejected:
                seen_rejected.add(key)
                rejected.append(quote_str)

    return verified, rejected


def ensure_inferred_needs(needs: List[Any]) -> List[str]:
    """Guarantee every summarized need explicitly marks that it is inferred."""
    result: List[str] = []
    for item in needs:
        if not isinstance(item, str):
            continue
        text = item.strip()
        if not text:
            continue
        if "归纳" not in text:
            text = f"[归纳] {text}"
        result.append(text)
    return result


def render_notes_markdown(
    notes: Dict[str, Any],
    interviewee_answers: List[str],
    rounds_completed: int,
) -> Tuple[str, List[str], List[str]]:
    """Validate quotes and render the 4-column Markdown summary.

    Returns (markdown_text, verified_quotes, rejected_quotes).
    """
    verified_quotes, rejected_quotes = verify_quotes(notes.get("quotes", []), interviewee_answers)
    needs = ensure_inferred_needs(notes.get("needs", []))
    hypotheses = [
        h.strip() for h in notes.get("hypotheses", []) if isinstance(h, str) and h.strip()
    ]
    rec = notes.get("recommendation", {})
    decision = str(rec.get("decision", "")).strip()
    reason = str(rec.get("reason", "")).strip()

    lines: List[str] = []
    if rounds_completed < 4:
        lines.append(f"> ⚠️ 样本不足（{rounds_completed} 轮）：不足 4 轮提前结束，以下结论仅供参考。")
        lines.append("")

    lines.append("### 原话")
    if verified_quotes:
        for q in verified_quotes:
            lines.append(f"- 「{q}」")
    else:
        lines.append("- （无通过原话校验的受访者原句）")

    lines.append("")
    lines.append("### 需求")
    if needs:
        for n in needs:
            lines.append(f"- {n}")
    else:
        lines.append("- （暂未从原话中归纳出明确需求）")

    lines.append("")
    lines.append("### 待验证假设")
    if hypotheses:
        for h in hypotheses:
            lines.append(f"- {h}")
    else:
        lines.append("- （暂无额外待验证假设）")

    lines.append("")
    lines.append("### 建议")
    lines.append(f"- **建议方向**：{decision}")
    lines.append(f"- **理由**：{reason}")

    if rejected_quotes:
        lines.append("")
        lines.append("### 未通过原话校验")
        lines.append("> 以下条目未在受访者回答中找到对应原文（已从「原话」栏移除）：")
        for rq in rejected_quotes:
            lines.append(f"- {rq}")

    return "\n".join(lines), verified_quotes, rejected_quotes
