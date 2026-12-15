"""Hook: check whether the AI interviewer's next question is single and concrete."""

import re
from typing import List, Tuple

SPECIFICITY_KEYWORDS = (
    "最近",
    "上次",
    "上一次",
    "那次",
    "当时",
    "那会儿",
    "当初",
    "上回",
    "上周",
    "上个月",
    "昨天",
    "前天",
    "什么时候",
    "哪天",
    "具体",
    "怎么做",
    "怎么找",
    "怎么找到",
    "怎么解决",
    "怎么处理",
    "怎么发生",
    "怎么选",
    "怎么定",
    "怎么判断",
    "怎么筛",
    "怎么联系",
    "花了",
    "耗时",
    "多久",
    "多长时间",
    "几小时",
    "几天",
    "多少钱",
    "多贵",
    "费用",
    "成本",
    "价格",
    "预算",
    "几次",
    "哪里",
    "哪个",
    "在哪",
    "哪一步",
    "用什么",
    "什么渠道",
    "什么平台",
    "什么工具",
    "什么方式",
    "过程",
    "步骤",
    "经历",
    "遇到过",
    "最麻烦",
)

INTERROGATIVE_HINTS = (
    "吗",
    "呢",
    "什么",
    "怎么",
    "哪",
    "多少",
    "几",
    "谁",
    "为什么",
    "是否",
    "能否",
    "有没有",
    "行不行",
    "对不对",
)


_LEADING_PREFIX_RE = re.compile(
    r"^(?:第\s*\d+\s*轮\s*[：:]\s*)?(?:AI\s*访谈员|访谈员|采访者|提问)\s*[：:]\s*",
    flags=re.IGNORECASE,
)


def clean_question(question: str) -> str:
    """Strip accidental speaker prefixes and outer quotation marks from a model question."""
    text = (question or "").strip()
    text = _LEADING_PREFIX_RE.sub("", text).strip()
    pairs = (("「", "」"), ("『", "』"), ("“", "”"), ('"', '"'), ("'", "'"))
    for left, right in pairs:
        if len(text) >= 2 and text.startswith(left) and text.endswith(right):
            text = text[1:-1].strip()
    return text


def check_question(question: str) -> Tuple[bool, List[str]]:
    """Validate that an interviewer turn asks one concrete experience question.

    Returns (passed, reasons).
    """
    text = clean_question(question)
    if not text:
        return False, ["模型输出为空"]

    reasons: List[str] = []

    q_count = text.count("？") + text.count("?")
    if q_count > 1:
        reasons.append(f"一次只能问一个问题（检测到 {q_count} 个问号）")

    if not any(kw in text for kw in SPECIFICITY_KEYWORDS):
        reasons.append("未包含对最近一次经历、具体做法或时间/金钱代价的追问")

    if q_count == 0 and not any(hint in text for hint in INTERROGATIVE_HINTS):
        reasons.append("未检测到明确提问句")

    return len(reasons) == 0, reasons


def build_retry_instruction(reasons: List[str]) -> str:
    """Build a corrective prompt telling the model how to rewrite an invalid question."""
    reason_text = "；".join(reasons)
    return (
        f"你刚才拟定的下一问未通过访谈规范检查（原因：{reason_text}）。\n"
        "请立刻重写，只输出一句简短自然的简体中文提问：\n"
        "1. 只能包含 1 个问题和最多 1 个问号；\n"
        "2. 必须追问「最近一次是什么时候」「当时具体是怎么做的」「用了什么渠道/工具」或「花了多少时间或金钱」；\n"
        "3. 不要问「你觉得好不好」「愿不愿意用」等态度题，不要加前缀或解释。"
    )


if __name__ == "__main__":
    import sys

    sample = " ".join(sys.argv[1:]).strip()
    ok, errs = check_question(sample)
    if ok:
        print("PASS")
        sys.exit(0)
    print("FAIL:", "；".join(errs))
    sys.exit(1)
