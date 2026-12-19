"""Cross-interview evidence & hypothesis board for 先问再做.

Reads many session archives (the structured ``.json`` sidecar, the embedded JSON block
inside a ``.md`` archive, or a legacy Markdown archive with no embedded block) and folds
them into one board: recurring pain points with verified verbatim quote counts,
hypotheses split into confirmed / unverified / falsified, the total number of
deterministic guardrail catches, and a Continue / Pivot / Drop evidence summary.

Everything here is deterministic — no model call, no network, standard library only —
so the same archives always produce the same board.

Usage:
    python3 aggregate.py sessions/ --out .
    python3 app.py --aggregate sessions/
"""

import argparse
import json
import re
import sys
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from guardrails import CATEGORY_LABELS, GuardrailStats

SESSION_SCHEMA = "xianwen-zaizuo/session@1"
BOARD_SCHEMA = "xianwen-zaizuo/board@1"
SESSION_JSON_MARKER = "<!-- XWZZ-SESSION-JSON -->"

CLUSTER_THRESHOLD = 0.2
EVIDENCE_THRESHOLD = 0.2
CONFIRM_MIN_SESSIONS = 2

DECISION_CONTINUE = "继续"
DECISION_PIVOT = "修改"
DECISION_DROP = "放下"
DECISION_SEVERITY = {DECISION_CONTINUE: 0, DECISION_PIVOT: 1, DECISION_DROP: 2}
DECISION_EN = {DECISION_CONTINUE: "Continue", DECISION_PIVOT: "Pivot", DECISION_DROP: "Drop"}

NEGATION_MARKERS = (
    "没有",
    "没花",
    "没遇到",
    "没必要",
    "不会",
    "不用",
    "不想",
    "不需要",
    "不愿意",
    "不值",
    "不买",
    "不付费",
    "不花钱",
    "不麻烦",
    "不重要",
    "从来不",
    "无所谓",
    "自己搞定",
    "免费",
)
# Interrogatives that contain a negation marker as a substring, e.g. 有没有 / 会不会.
INTERROGATIVE_NEGATION_COMPOUNDS = (
    "有没有",
    "会不会",
    "能不能",
    "是不是",
    "要不要",
    "可不可以",
    "行不行",
    "对不对",
)

_INFERRED_PREFIX_RE = re.compile(r"^\s*\[?归纳\]?\s*")
_BASIS_CLAUSE_RE = re.compile(r"[（(]\s*依据[^）)]*[）)]")


# --------------------------------------------------------------------------------------
# Serialization helpers shared with app.py
# --------------------------------------------------------------------------------------


def dump_session_json(record: Dict[str, Any]) -> str:
    """Serialize a session record, escaping backticks so it is safe inside a ``` fence.

    JSON syntax itself never contains a backtick, so every literal backtick comes from a
    string value and can be replaced by its ``\\u0060`` escape with an exact round trip.
    """
    return json.dumps(record, ensure_ascii=False, indent=2).replace("`", "\\u0060")


def embed_session_json(record: Dict[str, Any]) -> str:
    """Render the machine-readable archive section appended to each Markdown session."""
    return "\n".join(
        [
            "## 结构化数据（machine-readable）",
            "",
            "> 供 `aggregate.py` 跨访谈汇总使用，内容与同名 `.json` 存档一致。",
            "",
            SESSION_JSON_MARKER,
            "```json",
            dump_session_json(record),
            "```",
        ]
    )


def extract_session_json(markdown_text: str) -> Optional[Dict[str, Any]]:
    """Pull the embedded session record out of a Markdown archive, if present."""
    marker_at = markdown_text.find(SESSION_JSON_MARKER)
    if marker_at == -1:
        return None
    fence_start = markdown_text.find("```json", marker_at)
    if fence_start == -1:
        return None
    body_start = markdown_text.find("\n", fence_start)
    fence_end = markdown_text.find("```", body_start)
    if body_start == -1 or fence_end == -1:
        return None
    try:
        data = json.loads(markdown_text[body_start:fence_end])
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


# --------------------------------------------------------------------------------------
# Legacy Markdown parsing (archives written before the structured sidecar existed)
# --------------------------------------------------------------------------------------


def _meta_value(text: str, label: str) -> str:
    match = re.search(rf"^-\s*\*\*{re.escape(label)}\*\*\s*[:：]\s*(.+)$", text, flags=re.MULTILINE)
    return match.group(1).strip() if match else ""


def _section_items(text: str, heading: str) -> List[str]:
    pattern = rf"^#{{2,4}}\s*{re.escape(heading)}\s*$(.*?)(?=^#{{1,4}}\s|\Z)"
    match = re.search(pattern, text, flags=re.MULTILINE | re.DOTALL)
    if not match:
        return []
    items: List[str] = []
    for line in match.group(1).splitlines():
        stripped = line.strip()
        if not stripped.startswith("- "):
            continue
        item = stripped[2:].strip()
        item = re.sub(r"^[「『\"'“](.*)[」』\"'”]$", r"\1", item).strip()
        if item and not item.startswith("（") and not item.startswith("**"):
            items.append(item)
    return items


def _guardrails_from_logs(logs: Sequence[str]) -> GuardrailStats:
    """Reconstruct guardrail counters from the prose hook log of a legacy archive."""
    stats = GuardrailStats()
    for entry in logs:
        if "问题检查通过" in entry:
            stats.record_question_pass()
        elif "重问 1 次后通过" in entry:
            stats.question_checks += 1
            stats.question_retries += 1
            stats.question_retries_recovered += 1
        elif "重问后仍未满足" in entry or "警告：问题检查未过" in entry:
            stats.question_checks += 1
            stats.question_retries += 1
            stats.question_retries_failed += 1
        match = re.search(r"原话校验完成：通过\s*(\d+)\s*条，移除\s*(\d+)\s*条", entry)
        if match:
            stats.quotes_verified += int(match.group(1))
            stats.quotes_rejected += int(match.group(2))
    return stats


def parse_legacy_markdown(text: str, session_id: str) -> Dict[str, Any]:
    """Best-effort parse of a Markdown archive that has no embedded JSON block."""
    rounds_raw = _meta_value(text, "完成轮次")
    rounds_match = re.match(r"(\d+)", rounds_raw)

    transcript: List[Dict[str, Any]] = []
    for block in re.finditer(
        r"####\s*第\s*(\d+)\s*轮\s*\n-\s*\*\*AI 访谈员\*\*\s*[:：]\s*(.+?)\n-\s*\*\*受访者\*\*\s*[:：]\s*(.+?)(?=\n\n|\n####|\n##|\Z)",
        text,
        flags=re.DOTALL,
    ):
        transcript.append(
            {
                "round": int(block.group(1)),
                "question": block.group(2).strip(),
                "answer": block.group(3).strip(),
            }
        )

    decision = ""
    reason = ""
    decision_match = re.search(r"^-\s*\*\*建议方向\*\*\s*[:：]\s*(.+)$", text, flags=re.MULTILINE)
    if decision_match:
        decision = decision_match.group(1).strip()
    reason_match = re.search(r"^-\s*\*\*理由\*\*\s*[:：]\s*(.+)$", text, flags=re.MULTILINE)
    if reason_match:
        reason = reason_match.group(1).strip()

    logs = _section_items(text, "Hook 与校验记录")
    stats = _guardrails_from_logs(logs)
    quotes = _section_items(text, "原话")
    if not stats.quotes_verified:
        stats.quotes_verified = len(quotes)
    rejected = _section_items(text, "未通过原话校验")
    if rejected and not stats.quotes_rejected:
        stats.quotes_rejected = len(rejected)

    mode_raw = _meta_value(text, "访谈模式")
    if "general" in mode_raw.lower() or "HackFlows" in mode_raw or "通用" in mode_raw:
        mode_key, mode_label = "general", "HackFlows 通用版"
    else:
        mode_key, mode_label = "dali", "大理站决赛版"

    redteam = None
    redteam_decision = ""
    redteam_match = re.search(r"^-\s*\*\*红队建议方向\*\*\s*[:：]\s*(.+)$", text, flags=re.MULTILINE)
    if redteam_match:
        redteam_decision = redteam_match.group(1).strip()
        redteam = {"verdict": {"decision": redteam_decision, "reason": ""}}

    return {
        "schema": SESSION_SCHEMA,
        "session_id": session_id,
        "source": "legacy-markdown",
        "recorded_at": _meta_value(text, "记录时间"),
        "mode": mode_key,
        "mode_label": mode_label,
        "idea": _meta_value(text, "要验证的想法"),
        "persona": _meta_value(text, "访谈对象类型"),
        "persona_source": "preset",
        "rounds_completed": int(rounds_match.group(1)) if rounds_match else len(transcript),
        "stop_reason": rounds_raw,
        "transcript": transcript,
        "notes": {
            "quotes": quotes,
            "needs": _section_items(text, "需求"),
            "hypotheses": _section_items(text, "待验证假设"),
            "rejected_quotes": rejected,
            "recommendation": {"decision": decision, "reason": reason},
        },
        "guardrails": stats.to_dict(),
        "hook_logs": list(logs),
        "redteam": redteam,
    }


def load_session_file(path: Path) -> Optional[Dict[str, Any]]:
    """Load one archive from ``.json`` or ``.md``; returns ``None`` when unparseable."""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        return None

    record: Optional[Dict[str, Any]] = None
    if path.suffix.lower() == ".json":
        try:
            candidate = json.loads(text)
        except json.JSONDecodeError:
            return None
        if isinstance(candidate, dict) and ("transcript" in candidate or "notes" in candidate):
            record = candidate
    else:
        record = extract_session_json(text)
        if record is None:
            record = parse_legacy_markdown(text, path.stem)

    if not record:
        return None
    record.setdefault("session_id", path.stem)
    record.setdefault("source", path.suffix.lstrip(".").lower())
    record["source_path"] = str(path)
    return record


def iter_session_paths(inputs: Iterable[str]) -> List[Path]:
    """Expand files and directories into a stable, de-duplicated archive list.

    When a directory holds both ``x.json`` and ``x.md`` for one session, the richer JSON
    sidecar wins so the same interview is never counted twice.
    """
    collected: List[Path] = []
    for raw in inputs:
        path = Path(raw)
        if path.is_dir():
            collected.extend(sorted(p for p in path.glob("*.json") if p.is_file()))
            collected.extend(sorted(p for p in path.glob("*.md") if p.is_file()))
        elif path.is_file():
            collected.append(path)

    chosen: Dict[Tuple[str, str], Path] = {}
    ordered: List[Path] = []
    for path in collected:
        if path.stem.lower() in ("board", "readme"):
            continue
        key = (str(path.parent.resolve()), path.stem)
        existing = chosen.get(key)
        if existing is None:
            chosen[key] = path
            ordered.append(path)
        elif existing.suffix.lower() == ".md" and path.suffix.lower() == ".json":
            ordered[ordered.index(existing)] = path
            chosen[key] = path
    return ordered


def load_sessions(inputs: Iterable[str]) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Load every archive found under ``inputs``; returns (records, skipped_paths)."""
    records: List[Dict[str, Any]] = []
    skipped: List[str] = []
    for path in iter_session_paths(inputs):
        record = load_session_file(path)
        if record is None:
            skipped.append(str(path))
            continue
        records.append(record)
    return records, skipped


# --------------------------------------------------------------------------------------
# Deterministic text similarity
# --------------------------------------------------------------------------------------


def normalize_text(text: str) -> str:
    """Drop punctuation, whitespace, and the ``[归纳]`` / ``（依据：…）`` scaffolding."""
    cleaned = _INFERRED_PREFIX_RE.sub("", text or "")
    cleaned = _BASIS_CLAUSE_RE.sub("", cleaned)
    chars: List[str] = []
    for ch in cleaned:
        if ch.isspace():
            continue
        category = unicodedata.category(ch)
        if category and category[0] in ("P", "S", "Z"):
            continue
        chars.append(ch.lower())
    return "".join(chars)


def shingles(text: str, size: int = 2) -> Set[str]:
    normalized = normalize_text(text)
    if len(normalized) < size:
        return {normalized} if normalized else set()
    return {normalized[i : i + size] for i in range(len(normalized) - size + 1)}


def jaccard(left: Set[str], right: Set[str]) -> float:
    if not left or not right:
        return 0.0
    union = len(left | right)
    return len(left & right) / union if union else 0.0


def containment(left: Set[str], right: Set[str]) -> float:
    """Overlap coefficient — lets a short quote support a longer summarized need."""
    if not left or not right:
        return 0.0
    return len(left & right) / min(len(left), len(right))


def _display_text(text: str) -> str:
    return _BASIS_CLAUSE_RE.sub("", _INFERRED_PREFIX_RE.sub("", text or "")).strip()


def cluster_texts(
    items: List[Dict[str, Any]],
    threshold: float = CLUSTER_THRESHOLD,
) -> List[List[Dict[str, Any]]]:
    """Single-linkage greedy clustering over bigram Jaccard similarity."""
    clusters: List[List[Dict[str, Any]]] = []
    cluster_shingles: List[List[Set[str]]] = []
    for item in items:
        item_shingles = shingles(item["text"])
        if not item_shingles:
            continue
        best_index = -1
        best_score = threshold
        for index, members in enumerate(cluster_shingles):
            score = max(jaccard(item_shingles, member) for member in members)
            if score >= best_score:
                best_score = score
                best_index = index
        if best_index == -1:
            clusters.append([item])
            cluster_shingles.append([item_shingles])
        else:
            clusters[best_index].append(item)
            cluster_shingles[best_index].append(item_shingles)
    return clusters


def has_negation(text: str) -> bool:
    cleaned = text or ""
    for compound in INTERROGATIVE_NEGATION_COMPOUNDS:
        cleaned = cleaned.replace(compound, "")
    return any(marker in cleaned for marker in NEGATION_MARKERS)


# --------------------------------------------------------------------------------------
# Board construction
# --------------------------------------------------------------------------------------


def _session_meta(record: Dict[str, Any]) -> Dict[str, Any]:
    notes = record.get("notes") or {}
    rec = notes.get("recommendation") or {}
    guardrails = record.get("guardrails") or {}
    redteam = record.get("redteam") or {}
    verdict = (redteam.get("verdict") or {}) if isinstance(redteam, dict) else {}
    return {
        "session_id": record.get("session_id", ""),
        "source": record.get("source", ""),
        "source_path": record.get("source_path", ""),
        "recorded_at": record.get("recorded_at", ""),
        "mode": record.get("mode", "dali"),
        "mode_label": record.get("mode_label", ""),
        "idea": record.get("idea", ""),
        "persona": record.get("persona", ""),
        "persona_source": record.get("persona_source", "preset"),
        "rounds_completed": int(record.get("rounds_completed") or 0),
        "decision": str(rec.get("decision", "")).strip(),
        "reason": str(rec.get("reason", "")).strip(),
        "verified_quotes": len(notes.get("quotes") or []),
        "guardrail_catches": int(guardrails.get("total_catches") or 0),
        "redteam_decision": str(verdict.get("decision", "")).strip(),
    }


def _collect_quotes(records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    quotes: List[Dict[str, Any]] = []
    for record in records:
        notes = record.get("notes") or {}
        for quote in notes.get("quotes") or []:
            if isinstance(quote, str) and quote.strip():
                quotes.append(
                    {
                        "text": quote.strip(),
                        "session_id": record.get("session_id", ""),
                        "persona": record.get("persona", ""),
                        "mode": record.get("mode", "dali"),
                        "shingles": shingles(quote),
                    }
                )
    return quotes


def build_pain_points(
    records: List[Dict[str, Any]],
    quotes: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Cluster summarized needs across sessions and attach verified supporting quotes."""
    items: List[Dict[str, Any]] = []
    for record in records:
        notes = record.get("notes") or {}
        for need in notes.get("needs") or []:
            if isinstance(need, str) and need.strip():
                items.append(
                    {
                        "text": need.strip(),
                        "session_id": record.get("session_id", ""),
                        "persona": record.get("persona", ""),
                        "mode": record.get("mode", "dali"),
                    }
                )

    pain_points: List[Dict[str, Any]] = []
    for cluster in cluster_texts(items):
        label = min((_display_text(m["text"]) for m in cluster), key=len)
        cluster_shingles: Set[str] = set()
        for member in cluster:
            cluster_shingles |= shingles(member["text"])
        session_ids = sorted({m["session_id"] for m in cluster if m["session_id"]})
        personas = sorted({m["persona"] for m in cluster if m["persona"]})

        supporting = [
            {"text": q["text"], "session_id": q["session_id"], "persona": q["persona"]}
            for q in quotes
            if containment(q["shingles"], cluster_shingles) >= EVIDENCE_THRESHOLD
        ]
        quote_sessions = sorted({q["session_id"] for q in supporting if q["session_id"]})
        pain_points.append(
            {
                "label": label,
                "mentions": len(cluster),
                "sessions": len(session_ids),
                "session_ids": session_ids,
                "personas": personas,
                "modes": sorted({m["mode"] for m in cluster if m["mode"]}),
                "verified_quote_count": len(supporting),
                "verified_quote_sessions": len(quote_sessions),
                "quotes": supporting,
                "variants": [_display_text(m["text"]) for m in cluster],
                "recurring": len(session_ids) >= 2,
            }
        )

    pain_points.sort(
        key=lambda p: (-p["sessions"], -p["verified_quote_count"], -p["mentions"], p["label"])
    )
    return pain_points


def classify_hypotheses(
    records: List[Dict[str, Any]],
    quotes: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Split hypotheses into confirmed / unverified / falsified using verified quotes only.

    * confirmed — supporting verbatim quotes from at least ``CONFIRM_MIN_SESSIONS`` sessions.
    * falsified — contradicting quotes (overlapping text carrying a negation the hypothesis
      does not have) from at least as many sessions as support it.
    * unverified — everything else, including single-session support.
    """
    items: List[Dict[str, Any]] = []
    for record in records:
        notes = record.get("notes") or {}
        for hypothesis in notes.get("hypotheses") or []:
            if isinstance(hypothesis, str) and hypothesis.strip():
                items.append(
                    {
                        "text": hypothesis.strip(),
                        "session_id": record.get("session_id", ""),
                        "persona": record.get("persona", ""),
                        "mode": record.get("mode", "dali"),
                    }
                )

    results: List[Dict[str, Any]] = []
    for cluster in cluster_texts(items):
        label = min((_display_text(m["text"]) for m in cluster), key=len)
        cluster_shingles: Set[str] = set()
        for member in cluster:
            cluster_shingles |= shingles(member["text"])
        raised_by = sorted({m["session_id"] for m in cluster if m["session_id"]})
        hypothesis_negated = any(has_negation(m["text"]) for m in cluster)

        supporting: List[Dict[str, Any]] = []
        contradicting: List[Dict[str, Any]] = []
        for quote in quotes:
            if containment(quote["shingles"], cluster_shingles) < EVIDENCE_THRESHOLD:
                continue
            entry = {
                "text": quote["text"],
                "session_id": quote["session_id"],
                "persona": quote["persona"],
            }
            if has_negation(quote["text"]) and not hypothesis_negated:
                contradicting.append(entry)
            else:
                supporting.append(entry)

        support_sessions = sorted({q["session_id"] for q in supporting if q["session_id"]})
        contra_sessions = sorted({q["session_id"] for q in contradicting if q["session_id"]})

        if contra_sessions and len(contra_sessions) >= len(support_sessions):
            status = "falsified"
        elif len(support_sessions) >= CONFIRM_MIN_SESSIONS:
            status = "confirmed"
        else:
            status = "unverified"

        results.append(
            {
                "label": label,
                "status": status,
                "raised_in_sessions": raised_by,
                "support_sessions": support_sessions,
                "contradiction_sessions": contra_sessions,
                "supporting_quotes": supporting,
                "contradicting_quotes": contradicting,
                "verified_quote_count": len(supporting),
                "modes": sorted({m["mode"] for m in cluster if m["mode"]}),
                "variants": [_display_text(m["text"]) for m in cluster],
            }
        )

    order = {"falsified": 0, "confirmed": 1, "unverified": 2}
    results.sort(key=lambda h: (order[h["status"]], -len(h["support_sessions"]), h["label"]))
    return results


def aggregate_guardrails(records: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Sum the deterministic guardrail telemetry across every loaded session."""
    totals = GuardrailStats()
    examples: List[Dict[str, Any]] = []
    removed_quotes: List[Dict[str, str]] = []
    for record in records:
        stats = GuardrailStats.from_dict(record.get("guardrails"))
        totals.question_checks += stats.question_checks
        totals.question_passed_first_try += stats.question_passed_first_try
        totals.question_retries += stats.question_retries
        totals.question_retries_recovered += stats.question_retries_recovered
        totals.question_retries_failed += stats.question_retries_failed
        totals.question_check_errors += stats.question_check_errors
        totals.quotes_verified += stats.quotes_verified
        totals.quotes_rejected += stats.quotes_rejected
        totals.notes_json_retries += stats.notes_json_retries
        totals.notes_json_failures += stats.notes_json_failures
        totals.redteam_quotes_verified += stats.redteam_quotes_verified
        totals.redteam_quotes_rejected += stats.redteam_quotes_rejected
        totals.redteam_questions_verified += stats.redteam_questions_verified
        totals.redteam_questions_rejected += stats.redteam_questions_rejected
        totals.redteam_json_failures += stats.redteam_json_failures
        for key, value in stats.reason_counts.items():
            totals.reason_counts[key] = totals.reason_counts.get(key, 0) + value
        for catch in stats.question_catches:
            item = dict(catch)
            item["session_id"] = record.get("session_id", "")
            examples.append(item)
        for quote in stats.rejected_quotes:
            removed_quotes.append({"quote": quote, "session_id": record.get("session_id", "")})
        for quote in stats.redteam_rejected_quotes:
            removed_quotes.append(
                {"quote": quote, "session_id": record.get("session_id", ""), "origin": "redteam"}
            )

    summary = totals.to_dict()
    summary["question_catch_examples"] = examples
    summary["removed_quotes"] = removed_quotes
    summary["reason_labels"] = {
        key: CATEGORY_LABELS.get(key, key) for key in sorted(totals.reason_counts)
    }
    return summary


def build_evidence_summary(
    records: List[Dict[str, Any]],
    hypotheses: List[Dict[str, Any]],
    metas: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Fold session recommendations + hypothesis status into one Continue/Pivot/Drop call."""
    votes = {DECISION_CONTINUE: 0, DECISION_PIVOT: 0, DECISION_DROP: 0}
    redteam_votes = {DECISION_CONTINUE: 0, DECISION_PIVOT: 0, DECISION_DROP: 0}
    for meta in metas:
        if meta["decision"] in votes:
            votes[meta["decision"]] += 1
        if meta["redteam_decision"] in redteam_votes:
            redteam_votes[meta["redteam_decision"]] += 1

    sessions = len(metas)
    confirmed = sum(1 for h in hypotheses if h["status"] == "confirmed")
    falsified = sum(1 for h in hypotheses if h["status"] == "falsified")
    unverified = sum(1 for h in hypotheses if h["status"] == "unverified")
    verified_quotes = sum(meta["verified_quotes"] for meta in metas)

    reasons: List[str] = []
    if sessions == 0:
        return {
            "decision": "数据不足",
            "decision_en": "No data",
            "confidence": "无",
            "votes": votes,
            "redteam_votes": redteam_votes,
            "confirmed": 0,
            "falsified": 0,
            "unverified": 0,
            "verified_quotes": 0,
            "sessions": 0,
            "reasons": ["未读取到任何访谈存档"],
        }

    if sum(votes.values()) == 0:
        return {
            "decision": "数据不足",
            "decision_en": "No data",
            "confidence": "无",
            "votes": votes,
            "redteam_votes": redteam_votes,
            "confirmed": confirmed,
            "falsified": falsified,
            "unverified": unverified,
            "verified_quotes": verified_quotes,
            "sessions": sessions,
            "reasons": ["没有任何一场给出 继续/修改/放下 的单场建议，不能默认成「继续」"],
        }

    decision = max(votes, key=lambda key: (votes[key], -DECISION_SEVERITY[key]))
    if votes[DECISION_PIVOT] == votes[decision] and votes[DECISION_PIVOT] > 0:
        decision = DECISION_PIVOT
    reasons.append(
        f"{sessions} 场访谈的单场建议分布：继续 {votes[DECISION_CONTINUE]}／"
        f"修改 {votes[DECISION_PIVOT]}／放下 {votes[DECISION_DROP]}"
    )

    if falsified >= 2 and falsified > confirmed:
        decision = DECISION_DROP
        reasons.append(f"{falsified} 条假设被受访者原话直接证伪，且多于被证实的 {confirmed} 条")
    elif falsified >= 1 and confirmed == 0 and sessions >= 3:
        decision = DECISION_PIVOT
        reasons.append("已有假设被证伪，且没有任何假设获得跨场次原话证实")
    elif confirmed == 0 and sessions >= 3 and decision == DECISION_CONTINUE:
        decision = DECISION_PIVOT
        reasons.append(f"{sessions} 场访谈后仍无跨场次（≥{CONFIRM_MIN_SESSIONS} 场）原话互证的假设")

    redteam_total = sum(redteam_votes.values())
    if redteam_total:
        redteam_decision = max(
            redteam_votes, key=lambda key: (redteam_votes[key], DECISION_SEVERITY[key])
        )
        if DECISION_SEVERITY[redteam_decision] > DECISION_SEVERITY[decision]:
            reasons.append(
                f"红队独立结论更保守（{redteam_decision}），已按更保守的一方收敛"
            )
            decision = redteam_decision

    if sessions >= 5 and confirmed >= 2 and verified_quotes >= 10:
        confidence = "高"
    elif sessions >= 3 and verified_quotes >= 5:
        confidence = "中"
    else:
        confidence = "低"
    if sessions < 3:
        reasons.append("样本不足（少于 3 场访谈），该结论仅供参考")

    return {
        "decision": decision,
        "decision_en": DECISION_EN.get(decision, decision),
        "confidence": confidence,
        "votes": votes,
        "redteam_votes": redteam_votes,
        "confirmed": confirmed,
        "falsified": falsified,
        "unverified": unverified,
        "verified_quotes": verified_quotes,
        "sessions": sessions,
        "reasons": reasons,
    }


def _build_mode_board(records: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Cluster pains, classify hypotheses, and vote within one interview mode."""
    metas = [_session_meta(record) for record in records]
    quotes = _collect_quotes(records)
    pain_points = build_pain_points(records, quotes)
    hypotheses = classify_hypotheses(records, quotes)
    return {
        "sessions": metas,
        "pain_points": pain_points,
        "hypotheses": {
            "confirmed": [h for h in hypotheses if h["status"] == "confirmed"],
            "unverified": [h for h in hypotheses if h["status"] == "unverified"],
            "falsified": [h for h in hypotheses if h["status"] == "falsified"],
        },
        "guardrails": aggregate_guardrails(records),
        "evidence_summary": build_evidence_summary(records, hypotheses, metas),
        "hypothesis_list": hypotheses,
    }


def build_board(
    records: List[Dict[str, Any]],
    generated_at: Optional[str] = None,
    mode_filter: Optional[str] = None,
) -> Dict[str, Any]:
    """Build the full cross-interview board structure from loaded session records.

    Dali and general interviews are never mixed into one Continue/Pivot/Drop vote.
    When both modes are present, the board keeps per-mode sections.
    """
    if mode_filter:
        wanted = mode_filter.strip().lower()
        records = [record for record in records if str(record.get("mode") or "dali") == wanted]

    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for record in records:
        key = str(record.get("mode") or "dali")
        grouped.setdefault(key, []).append(record)

    by_mode = {key: _build_mode_board(group) for key, group in grouped.items()}
    mixed = len(by_mode) > 1
    if mixed:
        # Keep coverage across every loaded session, but do not invent one mixed verdict.
        metas = [_session_meta(record) for record in records]
        primary = {
            "sessions": metas,
            "pain_points": [],
            "hypotheses": {"confirmed": [], "unverified": [], "falsified": []},
            "guardrails": aggregate_guardrails(records),
            "evidence_summary": {
                "decision": "分模式查看",
                "decision_en": "See per-mode boards",
                "confidence": "分模式",
                "votes": {DECISION_CONTINUE: 0, DECISION_PIVOT: 0, DECISION_DROP: 0},
                "redteam_votes": {DECISION_CONTINUE: 0, DECISION_PIVOT: 0, DECISION_DROP: 0},
                "confirmed": 0,
                "falsified": 0,
                "unverified": 0,
                "verified_quotes": sum(meta["verified_quotes"] for meta in metas),
                "sessions": len(metas),
                "reasons": [
                    "本次汇总同时包含多个访谈模式，痛点、假设和继续/修改/放下结论已按模式分开，避免互相污染。"
                ],
            },
        }
    elif by_mode:
        primary = next(iter(by_mode.values()))
        metas = primary["sessions"]
    else:
        metas = []
        primary = {
            "sessions": [],
            "pain_points": [],
            "hypotheses": {"confirmed": [], "unverified": [], "falsified": []},
            "guardrails": aggregate_guardrails([]),
            "evidence_summary": build_evidence_summary([], [], []),
        }

    modes: Dict[str, int] = {}
    personas: Dict[str, int] = {}
    ideas: List[str] = []
    for meta in metas:
        modes[meta["mode"]] = modes.get(meta["mode"], 0) + 1
        if meta["persona"]:
            personas[meta["persona"]] = personas.get(meta["persona"], 0) + 1
        if meta["idea"] and meta["idea"] not in ideas:
            ideas.append(meta["idea"])

    redteam_sessions = [m for m in metas if m["redteam_decision"]]
    board = {
        "schema": BOARD_SCHEMA,
        "generated_at": generated_at or datetime.now().astimezone().isoformat(timespec="seconds"),
        "mixed_modes": mixed,
        "mode_filter": mode_filter,
        "coverage": {
            "sessions": len(metas),
            "modes": modes,
            "personas": personas,
            "ideas": ideas,
            "rounds_total": sum(meta["rounds_completed"] for meta in metas),
            "verified_quotes_total": sum(meta["verified_quotes"] for meta in metas),
            "redteam_sessions": len(redteam_sessions),
        },
        "sessions": metas,
        "pain_points": primary["pain_points"],
        "hypotheses": primary["hypotheses"],
        "guardrails": primary["guardrails"],
        "evidence_summary": primary["evidence_summary"],
        "by_mode": {
            key: {
                "pain_points": value["pain_points"],
                "hypotheses": value["hypotheses"],
                "guardrails": value["guardrails"],
                "evidence_summary": value["evidence_summary"],
                "sessions": value["sessions"],
            }
            for key, value in by_mode.items()
        },
    }
    return board


# --------------------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------------------


def _render_hypothesis_group(title: str, entries: List[Dict[str, Any]], empty: str) -> List[str]:
    lines = [f"### {title}", ""]
    if not entries:
        lines.append(f"- （{empty}）")
        lines.append("")
        return lines
    for entry in entries:
        lines.append(f"- **{entry['label']}**")
        lines.append(
            f"  - 提出于 {len(entry['raised_in_sessions'])} 场；"
            f"支撑原话 {entry['verified_quote_count']} 条（来自 {len(entry['support_sessions'])} 场）；"
            f"反证原话 {len(entry['contradicting_quotes'])} 条（来自 {len(entry['contradiction_sessions'])} 场）"
        )
        for quote in entry["supporting_quotes"][:2]:
            lines.append(f"  - 支撑：「{quote['text']}」（{quote['session_id']}）")
        for quote in entry["contradicting_quotes"][:2]:
            lines.append(f"  - 反证：「{quote['text']}」（{quote['session_id']}）")
    lines.append("")
    return lines


def render_board_markdown(board: Dict[str, Any]) -> str:
    """Render the board as the human-facing `board.md`."""
    coverage = board["coverage"]
    summary = board["evidence_summary"]
    guardrails = board["guardrails"]

    lines: List[str] = [
        "# 跨访谈证据与假设看板（Cross-Interview Evidence & Hypothesis Board）",
        "",
        f"> 生成时间：{board['generated_at']}｜由 `aggregate.py` 确定性汇总，不调用任何模型。",
        "",
        "## 1. 覆盖情况",
        "",
        f"- **访谈场次**：{coverage['sessions']} 场，共 {coverage['rounds_total']} 轮问答",
        f"- **通过校验的原话总数**：{coverage['verified_quotes_total']} 条",
        "- **模式分布**："
        + ("、".join(f"{k} {v} 场" for k, v in coverage["modes"].items()) or "（无）"),
        "- **受访者画像**："
        + ("、".join(f"{k} {v} 场" for k, v in coverage["personas"].items()) or "（无）"),
        f"- **含红队复核的场次**：{coverage['redteam_sessions']} 场",
        "",
        "## 2. 证据结论（Continue / Pivot / Drop）",
        "",
        f"- **汇总建议**：**{summary['decision']}**（{summary['decision_en']}）",
        f"- **证据强度**：{summary['confidence']}"
        f"（证实 {summary['confirmed']} 条／待验证 {summary['unverified']} 条／证伪 {summary['falsified']} 条）",
        "- **判定依据**：",
    ]
    for reason in summary["reasons"]:
        lines.append(f"  - {reason}")

    mode_sections = board.get("by_mode") or {}
    if board.get("mixed_modes") and mode_sections:
        lines += ["", "## 3–4. 分模式痛点与假设（大理 / HackFlows 不混算）", ""]
        for mode_key, section in mode_sections.items():
            mode_summary = section["evidence_summary"]
            lines.append(f"### 模式 `{mode_key}`")
            lines.append(
                f"- **本模式建议**：**{mode_summary['decision']}**（{mode_summary['decision_en']}）"
            )
            lines.append("")
            lines.append("#### 痛点")
            if not section["pain_points"]:
                lines.append("- （暂无可汇总的痛点）")
            for index, pain in enumerate(section["pain_points"], start=1):
                flag = "🔁 跨场复现" if pain["recurring"] else "单场出现"
                lines.append(
                    f"{index}. **{pain['label']}** — {flag}｜{pain['sessions']} 场提到｜"
                    f"通过校验的支撑原话 {pain['verified_quote_count']} 条"
                )
                for quote in pain["quotes"][:3]:
                    lines.append(f"   - 「{quote['text']}」（{quote['session_id']}）")
            lines.append("")
            lines += _render_hypothesis_group(
                f"✅ `{mode_key}` 已证实",
                section["hypotheses"]["confirmed"],
                "尚无跨场次互证的假设",
            )
            lines += _render_hypothesis_group(
                f"❌ `{mode_key}` 已证伪", section["hypotheses"]["falsified"], "暂无被证伪的假设"
            )
            lines += _render_hypothesis_group(
                f"🟡 `{mode_key}` 待验证", section["hypotheses"]["unverified"], "暂无待验证假设"
            )
    else:
        lines += ["", "## 3. 反复出现的痛点（按跨场次复现度排序）", ""]
        if not board["pain_points"]:
            lines.append("- （暂无可汇总的痛点）")
        for index, pain in enumerate(board["pain_points"], start=1):
            flag = "🔁 跨场复现" if pain["recurring"] else "单场出现"
            lines.append(
                f"{index}. **{pain['label']}** — {flag}｜{pain['sessions']} 场提到｜"
                f"通过校验的支撑原话 {pain['verified_quote_count']} 条"
            )
            if pain["personas"]:
                lines.append(f"   - 画像：{'、'.join(pain['personas'])}")
            for quote in pain["quotes"][:3]:
                lines.append(f"   - 「{quote['text']}」（{quote['session_id']}）")

        lines += ["", "## 4. 假设看板", ""]
        lines += _render_hypothesis_group(
            f"✅ 已证实（≥{CONFIRM_MIN_SESSIONS} 场原话互证）",
            board["hypotheses"]["confirmed"],
            "尚无跨场次互证的假设",
        )
        lines += _render_hypothesis_group(
            "❌ 已证伪（有反证原话）", board["hypotheses"]["falsified"], "暂无被证伪的假设"
        )
        lines += _render_hypothesis_group(
            "🟡 待验证", board["hypotheses"]["unverified"], "暂无待验证假设"
        )

    lines += [
        "## 5. 确定性护栏累计拦截",
        "",
        f"- **累计拦截总数**：{guardrails['total_catches']} 次",
        f"- **提问检查**：共 {guardrails['question_checks']} 次，"
        f"首次通过 {guardrails['question_passed_first_try']} 次，"
        f"触发重问 {guardrails['question_retries']} 次"
        f"（改写后通过 {guardrails['question_retries_recovered']} 次）",
        f"- **原话防伪**：通过 {guardrails['quotes_verified']} 条，"
        f"移除编造／改写 {guardrails['quotes_rejected']} 条",
    ]
    if guardrails["redteam_quotes_verified"] or guardrails["redteam_quotes_rejected"]:
        lines.append(
            f"- **红队原话防伪**：通过 {guardrails['redteam_quotes_verified']} 条，"
            f"移除 {guardrails['redteam_quotes_rejected']} 条；"
            f"引用提问未命中 {guardrails['redteam_questions_rejected']} 条"
        )
    if guardrails["reason_counts"]:
        detail = "；".join(
            f"{guardrails['reason_labels'].get(key, key)} {count} 次"
            for key, count in sorted(
                guardrails["reason_counts"].items(), key=lambda kv: (-kv[1], kv[0])
            )
        )
        lines.append(f"- **拦截原因分布**：{detail}")
    if guardrails["question_catch_examples"]:
        lines.append("- **拦截样例（原问 → 改写）**：")
        for example in guardrails["question_catch_examples"][:5]:
            lines.append(f"  - 原问：「{example.get('before', '')}」")
            lines.append(f"    - 原因：{'；'.join(example.get('reasons', []))}")
            if example.get("after"):
                lines.append(f"    - 改写：「{example['after']}」")
    if guardrails["removed_quotes"]:
        lines.append("- **被移除的编造原话**：")
        for item in guardrails["removed_quotes"][:5]:
            origin = "（红队）" if item.get("origin") == "redteam" else ""
            lines.append(f"  - {origin}{item['quote']}（{item['session_id']}）")

    lines += ["", "## 6. 场次明细", "", "| 存档 | 模式 | 画像 | 轮次 | 单场建议 | 护栏拦截 |", "| --- | --- | --- | --- | --- | --- |"]
    for meta in board["sessions"]:
        lines.append(
            f"| {meta['session_id']} | {meta['mode']} | {meta['persona'] or '-'} | "
            f"{meta['rounds_completed']} | {meta['decision'] or '-'} | {meta['guardrail_catches']} |"
        )
    lines.append("")
    return "\n".join(lines)


def write_board(board: Dict[str, Any], out_dir: Path, formats: Sequence[str] = ("md", "json")) -> List[Path]:
    """Write `board.md` / `board.json` into ``out_dir`` and return the written paths."""
    out_dir.mkdir(parents=True, exist_ok=True)
    written: List[Path] = []
    if "json" in formats:
        json_path = out_dir / "board.json"
        json_path.write_text(
            json.dumps(board, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        written.append(json_path)
    if "md" in formats:
        md_path = out_dir / "board.md"
        md_path.write_text(render_board_markdown(board) + "\n", encoding="utf-8")
        written.append(md_path)
    return written


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="aggregate.py",
        description="把多份访谈存档汇总成跨访谈证据与假设看板（board.md / board.json）",
    )
    parser.add_argument("paths", nargs="+", help="访谈存档目录或文件（支持 .json 与 .md）")
    parser.add_argument("-o", "--out", default=None, help="看板输出目录（默认：第一个输入目录）")
    parser.add_argument(
        "--format",
        choices=("md", "json", "both"),
        default="both",
        help="输出格式，默认 both",
    )
    parser.add_argument("--stdout", action="store_true", help="同时把 board.md 打印到标准输出")
    parser.add_argument("--quiet", action="store_true", help="只输出错误信息")
    parser.add_argument(
        "--mode",
        choices=("dali", "general"),
        default=None,
        help="只汇总指定模式的存档；省略时若同时存在多种模式，会按模式分开出结论",
    )
    return parser


def run_aggregate(argv: Optional[Sequence[str]] = None, output_fn=print) -> int:
    """Entry point shared by ``aggregate.py`` and ``app.py --aggregate``."""
    args = build_parser().parse_args(argv)
    records, skipped = load_sessions(args.paths)

    if not records:
        print(
            "未在指定路径下找到可解析的访谈存档："
            + "、".join(args.paths)
            + "\n请先用 python3 app.py 完成至少 1 场访谈，或指定包含 .md/.json 存档的目录。",
            file=sys.stderr,
        )
        return 1

    board = build_board(records, mode_filter=args.mode)
    if not board["sessions"]:
        print(
            "过滤后没有可汇总的访谈存档"
            + (f"（--mode {args.mode}）" if args.mode else "")
            + "。",
            file=sys.stderr,
        )
        return 1
    first = Path(args.paths[0])
    out_dir = Path(args.out) if args.out else (first if first.is_dir() else Path.cwd())
    formats = ("md", "json") if args.format == "both" else (args.format,)
    written = write_board(board, out_dir, formats)

    if args.stdout:
        output_fn(render_board_markdown(board))

    if not args.quiet:
        summary = board["evidence_summary"]
        output_fn(
            f"已汇总 {len(board['sessions'])} 场访谈："
            f"痛点 {len(board['pain_points'])} 组，"
            f"证实 {summary['confirmed']} / 待验证 {summary['unverified']} / 证伪 {summary['falsified']}，"
            f"护栏累计拦截 {board['guardrails']['total_catches']} 次。"
        )
        output_fn(f"汇总建议：{summary['decision']}（证据强度：{summary['confidence']}）")
        for path in written:
            output_fn(f"已写入：{path}")
        for path in skipped:
            output_fn(f"[跳过] 无法解析的存档：{path}")
    return 0


def main() -> int:
    return run_aggregate()


if __name__ == "__main__":
    sys.exit(main())
