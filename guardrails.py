"""Deterministic guardrail telemetry for 先问再做.

The two code hooks (``hooks/check_question`` and ``hooks/check_quotes``) already run
without the model. This module counts what they caught so a session archive carries
auditable numbers instead of only prose log lines, and so ``aggregate.py`` can sum
guardrail catches across many interviews.
"""

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

REASON_CATEGORIES = (
    ("multi_question", "一次问了多个问题"),
    ("not_specific", "没有追问最近一次具体经历或代价"),
    ("no_question", "没有可识别的提问句"),
    ("empty_output", "模型输出为空"),
    ("other", "其他规范问题"),
)

CATEGORY_LABELS = dict(REASON_CATEGORIES)


def classify_reason(reason: str) -> str:
    """Map a free-text hook reason onto a stable telemetry category key."""
    text = reason or ""
    if "问号" in text:
        return "multi_question"
    if "提问句" in text:
        return "no_question"
    if "为空" in text:
        return "empty_output"
    if "最近一次经历" in text or "具体做法" in text:
        return "not_specific"
    return "other"


@dataclass
class GuardrailStats:
    """Structured per-session tally of everything the deterministic hooks caught."""

    question_checks: int = 0
    question_passed_first_try: int = 0
    question_retries: int = 0
    question_retries_recovered: int = 0
    question_retries_failed: int = 0
    question_check_errors: int = 0
    reason_counts: Dict[str, int] = field(default_factory=dict)
    question_catches: List[Dict[str, Any]] = field(default_factory=list)

    quotes_verified: int = 0
    quotes_rejected: int = 0
    rejected_quotes: List[str] = field(default_factory=list)

    notes_json_retries: int = 0
    notes_json_failures: int = 0

    redteam_quotes_verified: int = 0
    redteam_quotes_rejected: int = 0
    redteam_rejected_quotes: List[str] = field(default_factory=list)
    redteam_questions_verified: int = 0
    redteam_questions_rejected: int = 0
    redteam_rejected_questions: List[str] = field(default_factory=list)
    redteam_json_failures: int = 0

    def _count_reasons(self, reasons: List[str]) -> None:
        for reason in reasons:
            key = classify_reason(reason)
            self.reason_counts[key] = self.reason_counts.get(key, 0) + 1

    def record_question_pass(self) -> None:
        self.question_checks += 1
        self.question_passed_first_try += 1

    def record_question_catch(
        self,
        round_num: int,
        before: str,
        reasons: List[str],
        after: Optional[str] = None,
        recovered: bool = False,
        retry_reasons: Optional[List[str]] = None,
    ) -> None:
        """Record one caught question together with the before/after rewrite pair."""
        self.question_checks += 1
        self.question_retries += 1
        self._count_reasons(reasons)
        if recovered:
            self.question_retries_recovered += 1
        else:
            self.question_retries_failed += 1
        self.question_catches.append(
            {
                "round": round_num,
                "before": before,
                "reasons": list(reasons),
                "categories": sorted({classify_reason(r) for r in reasons}),
                "after": after,
                "recovered": recovered,
                "retry_reasons": list(retry_reasons or []),
            }
        )

    def record_question_check_error(self) -> None:
        self.question_checks += 1
        self.question_check_errors += 1

    def record_quote_verification(self, verified: List[str], rejected: List[str]) -> None:
        self.quotes_verified += len(verified)
        self.quotes_rejected += len(rejected)
        self.rejected_quotes.extend(rejected)

    def record_redteam_quote_verification(self, verified: List[str], rejected: List[str]) -> None:
        self.redteam_quotes_verified += len(verified)
        self.redteam_quotes_rejected += len(rejected)
        self.redteam_rejected_quotes.extend(rejected)

    def record_redteam_question_verification(self, verified: List[str], rejected: List[str]) -> None:
        """Count red-team citations of interviewer questions that were never actually asked."""
        self.redteam_questions_verified += len(verified)
        self.redteam_questions_rejected += len(rejected)
        self.redteam_rejected_questions.extend(rejected)

    @property
    def total_catches(self) -> int:
        """Every deterministic catch: question rewrites plus removed fabricated quotes."""
        return (
            self.question_retries
            + self.quotes_rejected
            + self.redteam_quotes_rejected
            + self.redteam_questions_rejected
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "question_checks": self.question_checks,
            "question_passed_first_try": self.question_passed_first_try,
            "question_retries": self.question_retries,
            "question_retries_recovered": self.question_retries_recovered,
            "question_retries_failed": self.question_retries_failed,
            "question_check_errors": self.question_check_errors,
            "reason_counts": dict(self.reason_counts),
            "question_catches": [dict(item) for item in self.question_catches],
            "quotes_verified": self.quotes_verified,
            "quotes_rejected": self.quotes_rejected,
            "rejected_quotes": list(self.rejected_quotes),
            "notes_json_retries": self.notes_json_retries,
            "notes_json_failures": self.notes_json_failures,
            "redteam_quotes_verified": self.redteam_quotes_verified,
            "redteam_quotes_rejected": self.redteam_quotes_rejected,
            "redteam_rejected_quotes": list(self.redteam_rejected_quotes),
            "redteam_questions_verified": self.redteam_questions_verified,
            "redteam_questions_rejected": self.redteam_questions_rejected,
            "redteam_rejected_questions": list(self.redteam_rejected_questions),
            "redteam_json_failures": self.redteam_json_failures,
            "total_catches": self.total_catches,
        }

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> "GuardrailStats":
        stats = cls()
        if not isinstance(data, dict):
            return stats
        for key in (
            "question_checks",
            "question_passed_first_try",
            "question_retries",
            "question_retries_recovered",
            "question_retries_failed",
            "question_check_errors",
            "quotes_verified",
            "quotes_rejected",
            "notes_json_retries",
            "notes_json_failures",
            "redteam_quotes_verified",
            "redteam_quotes_rejected",
            "redteam_questions_verified",
            "redteam_questions_rejected",
            "redteam_json_failures",
        ):
            value = data.get(key)
            if isinstance(value, int):
                setattr(stats, key, value)
        reason_counts = data.get("reason_counts")
        if isinstance(reason_counts, dict):
            stats.reason_counts = {
                str(k): int(v) for k, v in reason_counts.items() if isinstance(v, int)
            }
        catches = data.get("question_catches")
        if isinstance(catches, list):
            stats.question_catches = [dict(item) for item in catches if isinstance(item, dict)]
        for key, target in (
            ("rejected_quotes", "rejected_quotes"),
            ("redteam_rejected_quotes", "redteam_rejected_quotes"),
            ("redteam_rejected_questions", "redteam_rejected_questions"),
        ):
            value = data.get(key)
            if isinstance(value, list):
                setattr(stats, target, [str(item) for item in value])
        return stats

    def render_markdown(self) -> str:
        """Render the human-readable guardrail scoreboard embedded in the archive."""
        lines = [
            f"- **提问检查次数**：{self.question_checks} 次"
            f"（首次通过 {self.question_passed_first_try} 次，触发重问 {self.question_retries} 次）",
            f"- **重问结果**：改写后通过 {self.question_retries_recovered} 次，"
            f"仍未满足 {self.question_retries_failed} 次",
            f"- **原话校验**：通过 {self.quotes_verified} 条，移除 {self.quotes_rejected} 条",
        ]
        if self.reason_counts:
            detail = "；".join(
                f"{CATEGORY_LABELS.get(key, key)} {count} 次"
                for key, count in sorted(self.reason_counts.items(), key=lambda kv: (-kv[1], kv[0]))
            )
            lines.append(f"- **拦截原因分布**：{detail}")
        if self.notes_json_retries or self.notes_json_failures:
            lines.append(
                f"- **纪要 JSON 校验**：重试 {self.notes_json_retries} 次，"
                f"最终失败 {self.notes_json_failures} 次"
            )
        if self.redteam_quotes_verified or self.redteam_quotes_rejected or self.redteam_json_failures:
            lines.append(
                f"- **红队原话校验**：通过 {self.redteam_quotes_verified} 条，"
                f"移除 {self.redteam_quotes_rejected} 条"
            )
        if self.redteam_questions_verified or self.redteam_questions_rejected:
            lines.append(
                f"- **红队引用提问校验**：命中访谈记录 {self.redteam_questions_verified} 条，"
                f"未命中 {self.redteam_questions_rejected} 条"
            )
        lines.append(f"- **确定性护栏累计拦截**：{self.total_catches} 次")
        return "\n".join(lines)
