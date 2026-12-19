"""Multi-model adversarial red-team pass over a finished interview.

A second, independently configured OpenAI-compatible model re-reads the transcript and
the 4-column notes as a skeptical Design Thinking / Mom Test reviewer. Everything it
cites is then re-checked by the same deterministic hooks used for the primary model, so
a red-team hallucination cannot sneak into the archive either.

Configuration precedence per field: ``REDTEAM_*`` -> ``LLM_*`` (clean fallback).
"""

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from hooks.check_quotes import (
    normalize_for_match,
    strip_code_fence,
    strip_outer_quotes,
    verify_quotes,
)
from llm_client import (
    ConfigError,
    LLMConfig,
    LLMError,
    OpenAICompatibleClient,
    PLACEHOLDER_KEYS,
    load_dotenv,
)

DEFAULT_REDTEAM_BASE_URL = "https://api.openai-next.com/v1"
DEFAULT_REDTEAM_MODEL = "gpt-6.3-astra"
SUGGESTED_REDTEAM_MODELS = (DEFAULT_REDTEAM_MODEL, "claude-opus-5-5")
VALID_DECISIONS = ("继续", "修改", "放下")
MAX_FATAL_ASSUMPTIONS = 3


@dataclass
class RedTeamSettings:
    """Resolved red-team model configuration plus where each field came from."""

    config: LLMConfig
    sources: Dict[str, str]
    primary_model: str
    primary_base_url: str

    @property
    def is_distinct_model(self) -> bool:
        return self.config.model.strip().lower() != (self.primary_model or "").strip().lower()

    @property
    def is_distinct_endpoint(self) -> bool:
        return self.config.base_url.rstrip("/") != (self.primary_base_url or "").rstrip("/")

    def describe(self) -> str:
        kind = "独立第二模型" if (self.is_distinct_model or self.is_distinct_endpoint) else "与主模型同源（未配置 REDTEAM_*，已回退）"
        return f"{self.config.model} @ {self.config.base_url}（{kind}）"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "configured_model": self.config.model,
            "base_url": self.config.base_url,
            "sources": dict(self.sources),
            "distinct_from_primary": self.is_distinct_model or self.is_distinct_endpoint,
            "primary_model": self.primary_model,
        }


def load_redteam_settings(
    primary: Optional[LLMConfig] = None,
    env_path: Optional[Path] = None,
) -> RedTeamSettings:
    """Resolve the red-team model, falling back to ``LLM_*`` when ``REDTEAM_*`` is unset."""
    if env_path is not None:
        load_dotenv(env_path)

    def pick(field: str, primary_value: str) -> Tuple[str, str]:
        raw = os.environ.get(f"REDTEAM_{field}", "").strip()
        if raw and raw not in PLACEHOLDER_KEYS:
            return raw, f"REDTEAM_{field}"
        if primary_value:
            return primary_value, f"LLM_{field}（回退）"
        fallback = os.environ.get(f"LLM_{field}", "").strip()
        return fallback, f"LLM_{field}（回退）"

    base_url, base_src = pick("BASE_URL", primary.base_url if primary else "")
    model, model_src = pick("MODEL", primary.model if primary else "")
    api_key, key_src = pick("API_KEY", primary.api_key if primary else "")

    missing = []
    if not base_url:
        missing.append("REDTEAM_BASE_URL 或 LLM_BASE_URL")
    if not model:
        missing.append("REDTEAM_MODEL 或 LLM_MODEL")
    if not api_key or api_key in PLACEHOLDER_KEYS:
        missing.append("REDTEAM_API_KEY 或 LLM_API_KEY")
    if missing:
        raise ConfigError(
            "红队复核缺少必需的环境变量：" + ", ".join(missing) + "\n"
            f"示例：export REDTEAM_BASE_URL={DEFAULT_REDTEAM_BASE_URL}\n"
            f"      export REDTEAM_MODEL={DEFAULT_REDTEAM_MODEL}\n"
            "      export REDTEAM_API_KEY=<你的第二模型密钥>\n"
            "未配置 REDTEAM_* 时会自动回退到 LLM_*，但此时红队与主模型同源，对抗性会下降。"
        )

    if not (base_url.startswith("http://") or base_url.startswith("https://")):
        raise ConfigError(f"REDTEAM_BASE_URL 必须以 http:// 或 https:// 开头，当前值：{base_url}")

    thinking = os.environ.get("REDTEAM_THINKING", "").strip().lower()
    if not thinking and primary is not None:
        thinking = primary.thinking
    timeout_raw = os.environ.get("REDTEAM_TIMEOUT", "").strip()
    try:
        timeout = max(5, int(timeout_raw)) if timeout_raw else (primary.timeout if primary else 60)
    except ValueError:
        timeout = primary.timeout if primary else 60

    config = LLMConfig(
        base_url=base_url,
        model=model,
        api_key=api_key,
        thinking=thinking,
        timeout=timeout,
    )
    return RedTeamSettings(
        config=config,
        sources={"base_url": base_src, "model": model_src, "api_key": key_src},
        primary_model=primary.model if primary else os.environ.get("LLM_MODEL", "").strip(),
        primary_base_url=primary.base_url if primary else os.environ.get("LLM_BASE_URL", "").strip(),
    )


def build_redteam_payload(
    idea: str,
    mode_label: str,
    persona: str,
    transcript: List[Tuple[str, str]],
    notes_markdown: str,
) -> str:
    """Assemble the user message handed to the red-team model."""
    lines: List[str] = []
    for idx, (question, answer) in enumerate(transcript, start=1):
        lines.append(f"第 {idx} 轮：")
        lines.append(f"AI 访谈员：{question}")
        lines.append(f"受访者：{answer}")
    return (
        f"要验证的想法：{idea}\n"
        f"访谈模式：{mode_label}\n"
        f"访谈对象画像：{persona}\n"
        f"完成轮次：{len(transcript)}\n\n"
        "完整访谈问答记录：\n"
        + "\n".join(lines)
        + "\n\n已通过原话校验的四栏纪要：\n"
        + notes_markdown
        + "\n\n请按要求输出红队复核 JSON。"
    )


def _coerce_entry(item: Any, text_key: str) -> Optional[Dict[str, Any]]:
    if isinstance(item, str):
        text = item.strip()
        return {text_key: text} if text else None
    if isinstance(item, dict):
        return dict(item)
    return None


def parse_redteam_json(raw_text: str) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Parse and validate the red-team JSON, tolerating plain-string list entries."""
    cleaned = strip_code_fence(raw_text)
    if not cleaned:
        return None, "红队输出为空"

    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError:
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start == -1 or end <= start:
            return None, "未找到合法 JSON 对象"
        try:
            data = json.loads(cleaned[start : end + 1])
        except json.JSONDecodeError as exc:
            return None, f"JSON 解析失败：{exc}"

    if not isinstance(data, dict):
        return None, "红队输出根节点不是 JSON 对象"

    raw_fatal = data.get("fatal_assumptions")
    if not isinstance(raw_fatal, list) or not raw_fatal:
        return None, "缺少必需字段：fatal_assumptions（至少 1 条）"

    fatal: List[Dict[str, Any]] = []
    for item in raw_fatal[:MAX_FATAL_ASSUMPTIONS]:
        entry = _coerce_entry(item, "assumption")
        if entry is None:
            continue
        assumption = str(entry.get("assumption", "")).strip()
        if not assumption:
            continue
        test = entry.get("falsification_test")
        if isinstance(test, str):
            test = {"action": test.strip()}
        if not isinstance(test, dict):
            test = {}
        action = str(test.get("action", "")).strip()
        kill = str(test.get("kill_criteria", "")).strip()
        if not action:
            return None, f"致命假设「{assumption}」缺少 falsification_test.action"
        if not kill:
            return None, f"致命假设「{assumption}」缺少 falsification_test.kill_criteria（必须写清证伪判据）"
        quotes = entry.get("evidence_quotes")
        if isinstance(quotes, str):
            quotes = [quotes]
        if not isinstance(quotes, list):
            quotes = []
        fatal.append(
            {
                "rank": len(fatal) + 1,
                "assumption": assumption,
                "why_fatal": str(entry.get("why_fatal", "")).strip(),
                "evidence_quotes": [str(q) for q in quotes if isinstance(q, str)],
                "falsification_test": {
                    "action": action,
                    "kill_criteria": kill,
                    "cost": str(test.get("cost", "")).strip(),
                    "time": str(test.get("time", "")).strip(),
                },
            }
        )

    if not fatal:
        return None, "fatal_assumptions 中没有一条包含有效的 assumption"

    leading: List[Dict[str, Any]] = []
    raw_leading = data.get("leading_questions") or []
    if not isinstance(raw_leading, list):
        raw_leading = []
    for item in raw_leading:
        entry = _coerce_entry(item, "question")
        if entry is None:
            continue
        question = str(entry.get("question", "")).strip()
        if not question:
            continue
        leading.append(
            {
                "round": entry.get("round"),
                "question": question,
                "issue": str(entry.get("issue", "")).strip(),
                "rewrite": str(entry.get("rewrite", "")).strip(),
            }
        )

    bias: List[Dict[str, Any]] = []
    raw_bias = data.get("survivorship_bias") or []
    if not isinstance(raw_bias, list):
        raw_bias = []
    for item in raw_bias:
        entry = _coerce_entry(item, "risk")
        if entry is None:
            continue
        risk = str(entry.get("risk", "")).strip()
        if not risk:
            continue
        bias.append(
            {
                "risk": risk,
                "missing_voice": str(entry.get("missing_voice", "")).strip(),
                "why": str(entry.get("why", "")).strip(),
            }
        )

    verdict_raw = data.get("verdict")
    if not isinstance(verdict_raw, dict):
        return None, "缺少必需字段：verdict"
    decision = str(verdict_raw.get("decision", "")).strip()
    if decision not in VALID_DECISIONS:
        return None, f"verdict.decision 必须为 继续/修改/放下 之一，实际为：{decision}"
    reason = str(verdict_raw.get("reason", "")).strip()
    if not reason:
        return None, "verdict.reason 不能为空"

    return (
        {
            "leading_questions": leading,
            "survivorship_bias": bias,
            "fatal_assumptions": fatal,
            "verdict": {"decision": decision, "reason": reason},
        },
        None,
    )


def verify_cited_questions(
    leading_questions: List[Dict[str, Any]],
    interviewer_questions: List[str],
) -> Tuple[List[Dict[str, Any]], List[str], List[str]]:
    """Check that every quoted interviewer question really appears in the transcript."""
    normalized_asked = [normalize_for_match(q) for q in interviewer_questions]
    normalized_asked = [q for q in normalized_asked if q]

    annotated: List[Dict[str, Any]] = []
    verified: List[str] = []
    rejected: List[str] = []
    for entry in leading_questions:
        quoted = strip_outer_quotes(str(entry.get("question", "")))
        norm = normalize_for_match(quoted)
        # Citation must appear inside an actual interviewer question. The reverse
        # containment would accept a fabricated sentence that merely embeds the real one.
        found = bool(norm) and any(norm in asked for asked in normalized_asked)
        item = dict(entry)
        item["question"] = quoted
        item["verified_in_transcript"] = found
        annotated.append(item)
        (verified if found else rejected).append(quoted)
    return annotated, verified, rejected


def verify_redteam_output(
    parsed: Dict[str, Any],
    interviewee_answers: List[str],
    interviewer_questions: List[str],
) -> Dict[str, Any]:
    """Run the deterministic quote/question checks over the red-team JSON."""
    leading, q_verified, q_rejected = verify_cited_questions(
        parsed.get("leading_questions", []), interviewer_questions
    )

    fatal: List[Dict[str, Any]] = []
    all_verified: List[str] = []
    all_rejected: List[str] = []
    for entry in parsed.get("fatal_assumptions", []):
        verified, rejected = verify_quotes(entry.get("evidence_quotes", []), interviewee_answers)
        all_verified.extend(verified)
        all_rejected.extend(rejected)
        item = dict(entry)
        item["evidence_quotes"] = verified
        item["unverified_quotes"] = rejected
        fatal.append(item)

    return {
        "leading_questions": leading,
        "survivorship_bias": parsed.get("survivorship_bias", []),
        "fatal_assumptions": fatal,
        "verdict": parsed.get("verdict", {}),
        "verification": {
            "quotes_verified": all_verified,
            "quotes_rejected": all_rejected,
            "questions_verified": q_verified,
            "questions_rejected": q_rejected,
        },
    }


def render_redteam_markdown(audit: Dict[str, Any], model_label: str = "") -> str:
    """Render the red-team audit as the Markdown block appended to the archive."""
    lines: List[str] = []
    if model_label:
        lines.append(f"> 复核模型：`{model_label}`（与主访谈模型独立配置，输出同样经过确定性原话校验）")
        lines.append("")

    lines.append("### Top 3 致命未验证假设与最便宜的证伪实验")
    fatal = audit.get("fatal_assumptions", [])
    if not fatal:
        lines.append("- （红队未给出有效的致命假设）")
    for entry in fatal:
        lines.append("")
        lines.append(f"**#{entry.get('rank')} {entry.get('assumption', '')}**")
        if entry.get("why_fatal"):
            lines.append(f"- **为什么致命**：{entry['why_fatal']}")
        test = entry.get("falsification_test", {})
        lines.append(f"- **最便宜的证伪实验**：{test.get('action', '')}")
        lines.append(f"- **证伪判据（看到就推翻）**：{test.get('kill_criteria', '')}")
        cost = test.get("cost") or "未给出"
        time_cost = test.get("time") or "未给出"
        lines.append(f"- **预计成本 / 耗时**：{cost} / {time_cost}")
        if entry.get("evidence_quotes"):
            lines.append("- **已通过原话校验的支撑原话**：")
            for quote in entry["evidence_quotes"]:
                lines.append(f"  - 「{quote}」")
        if entry.get("unverified_quotes"):
            lines.append("- **⚠️ 未通过原话校验（已剔除）**：")
            for quote in entry["unverified_quotes"]:
                lines.append(f"  - {quote}")

    lines.append("")
    lines.append("### 疑似诱导性提问")
    leading = audit.get("leading_questions", [])
    if not leading:
        lines.append("- （红队未发现诱导性提问）")
    for entry in leading:
        marker = "" if entry.get("verified_in_transcript") else "⚠️ 未在访谈记录中找到该提问（疑似红队编造）："
        round_text = f"第 {entry['round']} 轮｜" if entry.get("round") else ""
        lines.append(f"- {marker}{round_text}原问：「{entry.get('question', '')}」")
        if entry.get("issue"):
            lines.append(f"  - 问题：{entry['issue']}")
        if entry.get("rewrite"):
            lines.append(f"  - 中立改写：「{entry['rewrite']}」")

    lines.append("")
    lines.append("### 幸存者偏差与样本盲区")
    bias = audit.get("survivorship_bias", [])
    if not bias:
        lines.append("- （红队未指出样本盲区）")
    for entry in bias:
        lines.append(f"- **{entry.get('risk', '')}**")
        if entry.get("missing_voice"):
            lines.append(f"  - 缺席人群：{entry['missing_voice']}")
        if entry.get("why"):
            lines.append(f"  - 影响：{entry['why']}")

    verdict = audit.get("verdict", {})
    lines.append("")
    lines.append("### 红队独立结论")
    lines.append(f"- **红队建议方向**：{verdict.get('decision', '')}")
    lines.append(f"- **理由**：{verdict.get('reason', '')}")
    return "\n".join(lines)


def run_redteam(
    client: OpenAICompatibleClient,
    settings: RedTeamSettings,
    idea: str,
    mode_label: str,
    persona: str,
    transcript: List[Tuple[str, str]],
    notes_markdown: str,
    stats: Any = None,
    hook_logs: Optional[List[str]] = None,
    prompt_text: Optional[str] = None,
) -> Dict[str, Any]:
    """Run one red-team pass and return the verified audit (never raises on model errors)."""
    logs = hook_logs if hook_logs is not None else []
    try:
        return _run_redteam_inner(
            client=client,
            settings=settings,
            idea=idea,
            mode_label=mode_label,
            persona=persona,
            transcript=transcript,
            notes_markdown=notes_markdown,
            stats=stats,
            hook_logs=logs,
            prompt_text=prompt_text,
        )
    except Exception as exc:
        logs.append(f"红队复核异常（{exc}），已跳过红队环节")
        if stats is not None:
            stats.redteam_json_failures += 1
        return {
            "status": "error",
            "error": str(exc),
            "model": settings.to_dict(),
            "markdown": f"> ⚠️ 红队复核未完成（{exc}）。四栏纪要不受影响。",
        }


def _run_redteam_inner(
    client: OpenAICompatibleClient,
    settings: RedTeamSettings,
    idea: str,
    mode_label: str,
    persona: str,
    transcript: List[Tuple[str, str]],
    notes_markdown: str,
    stats: Any,
    hook_logs: List[str],
    prompt_text: Optional[str],
) -> Dict[str, Any]:
    logs = hook_logs
    system_prompt = prompt_text
    if system_prompt is None:
        system_prompt = (Path(__file__).resolve().parent / "prompts" / "redteam.md").read_text(
            encoding="utf-8"
        )

    messages = [
        {"role": "system", "content": system_prompt},
        {
            "role": "user",
            "content": build_redteam_payload(idea, mode_label, persona, transcript, notes_markdown),
        },
    ]

    try:
        result = client.chat_completion(
            messages, temperature=0.3, response_format={"type": "json_object"}
        )
    except LLMError as exc:
        logs.append(f"红队复核调用失败（{exc}），已跳过红队环节")
        if stats is not None:
            stats.redteam_json_failures += 1
        return {
            "status": "error",
            "error": str(exc),
            "model": settings.to_dict(),
            "markdown": f"> ⚠️ 红队复核未完成（{exc}）。四栏纪要不受影响。",
        }

    parsed, err = parse_redteam_json(result.content)
    if parsed is None:
        logs.append(f"红队输出 JSON 校验失败（{err}），已按降级格式保留原始文本")
        if stats is not None:
            stats.redteam_json_failures += 1
        model_info = settings.to_dict()
        model_info["returned_model"] = result.returned_model
        return {
            "status": "invalid",
            "error": err,
            "model": model_info,
            "raw_output": result.content,
            "markdown": (
                f"> ⚠️ 红队输出格式校验未通过（{err}）：以下为复核模型原始输出，请人工核对。\n\n"
                + result.content
            ),
        }

    interviewer_questions = [q for q, _ in transcript]
    interviewee_answers = [a for _, a in transcript]
    audit = verify_redteam_output(parsed, interviewee_answers, interviewer_questions)

    verification = audit["verification"]
    if stats is not None:
        stats.record_redteam_quote_verification(
            verification["quotes_verified"], verification["quotes_rejected"]
        )
        stats.record_redteam_question_verification(
            verification["questions_verified"], verification["questions_rejected"]
        )
    logs.append(
        "红队原话校验完成：支撑原话通过 "
        f"{len(verification['quotes_verified'])} 条，移除 {len(verification['quotes_rejected'])} 条；"
        f"引用提问命中 {len(verification['questions_verified'])} 条，"
        f"未命中 {len(verification['questions_rejected'])} 条"
    )

    model_info = settings.to_dict()
    model_info["returned_model"] = result.returned_model
    audit["status"] = "ok"
    audit["model"] = model_info
    audit["markdown"] = render_redteam_markdown(audit, model_label=result.returned_model)
    return audit


def _transcript_from_record(record: Dict[str, Any]) -> List[Tuple[str, str]]:
    pairs: List[Tuple[str, str]] = []
    for item in record.get("transcript") or []:
        if isinstance(item, dict):
            pairs.append((str(item.get("question", "")), str(item.get("answer", ""))))
        elif isinstance(item, (list, tuple)) and len(item) >= 2:
            pairs.append((str(item[0]), str(item[1])))
    return pairs


def main(argv: Optional[List[str]] = None) -> int:
    """Re-run the red-team pass on an existing session archive."""
    import argparse
    import sys

    from aggregate import load_session_file

    parser = argparse.ArgumentParser(
        prog="redteam.py",
        description="对一份已完成的访谈存档做多模型红队复核（不重新访谈）",
    )
    parser.add_argument("session", help="访谈存档路径（.json 或 .md）")
    args = parser.parse_args(argv)

    record = load_session_file(Path(args.session))
    if record is None:
        print(f"无法解析访谈存档：{args.session}", file=sys.stderr)
        return 1

    transcript = _transcript_from_record(record)
    if not transcript:
        print("存档中没有可用的问答记录，无法做红队复核。", file=sys.stderr)
        return 1

    notes = record.get("notes") or {}
    notes_markdown = "\n".join(
        [
            "### 原话",
            *[f"- 「{q}」" for q in notes.get("quotes") or []],
            "",
            "### 需求",
            *[f"- {n}" for n in notes.get("needs") or []],
            "",
            "### 待验证假设",
            *[f"- {h}" for h in notes.get("hypotheses") or []],
            "",
            "### 建议",
            f"- **建议方向**：{(notes.get('recommendation') or {}).get('decision', '')}",
            f"- **理由**：{(notes.get('recommendation') or {}).get('reason', '')}",
        ]
    )

    try:
        settings = load_redteam_settings(env_path=Path(__file__).resolve().parent / ".env")
    except ConfigError as exc:
        print(f"[配置错误]\n{exc}", file=sys.stderr)
        return 1

    client = OpenAICompatibleClient(settings.config)
    print(f"红队模型：{settings.describe()}")
    audit = run_redteam(
        client=client,
        settings=settings,
        idea=str(record.get("idea") or ""),
        mode_label=str(record.get("mode_label") or record.get("mode") or ""),
        persona=str(record.get("persona") or ""),
        transcript=transcript,
        notes_markdown=notes_markdown,
    )
    print(audit.get("markdown") or audit.get("error") or "")
    return 0 if audit.get("status") == "ok" else 2


if __name__ == "__main__":
    import sys

    sys.exit(main())
