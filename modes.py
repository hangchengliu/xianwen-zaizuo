"""Interview modes and interviewee personas for 先问再做.

Two modes share one interviewer workflow:

* ``dali``    — 码力全开 AI 加速营 · 大理站决赛版，锁定 AI × 大理 的四类本地对象。
* ``general`` — HackFlows S1 通用版，去掉大理地域约束，支持预设 + 自定义受访者画像。

The module only holds data and pure helpers so it can be imported by the CLI,
the aggregator, the red-team pass, and the tests without any side effects.
"""

from dataclasses import dataclass
from typing import List, Optional, Tuple

CUSTOM_PERSONA_KEY = "自定义"

CUSTOM_OPENING_TEMPLATE = (
    "开场第 1 问必须贴着「{persona}」的真实工作或生活场景提问："
    "这件事最近一次是什么时候发生的、当时具体是怎么处理的。"
)


@dataclass(frozen=True)
class Persona:
    """One interviewee type with its mandatory opening instruction."""

    label: str
    opening_instruction: str
    hint: str = ""
    custom: bool = False


@dataclass(frozen=True)
class Mode:
    """An event-specific flavour of the same Mom Test interview workflow."""

    key: str
    label: str
    event: str
    summary: str
    context_block: str
    personas: Tuple[Persona, ...]
    allow_custom_persona: bool = False

    @property
    def persona_labels(self) -> List[str]:
        return [p.label for p in self.personas]


DALI_PERSONAS: Tuple[Persona, ...] = (
    Persona(
        label="数字游民",
        opening_instruction="开场第 1 问必须询问：在大理远程工作时，这件事最近一次是怎么发生的。",
        hint="在大理远程办公、对网络与安静环境敏感的人。",
    ),
    Persona(
        label="旅居者",
        opening_instruction="开场第 1 问必须询问：在大理停留期间，这件事最近一次是怎么处理的。",
        hint="中短期停留、生活服务信息零散的人。",
    ),
    Persona(
        label="当地居民",
        opening_instruction="开场第 1 问必须询问：在日常生活里，这件事最近一次是怎么发生的。",
        hint="长期生活在大理、把这里当家的人。",
    ),
    Persona(
        label="小微商户",
        opening_instruction=(
            "开场第 1 问必须合并为一句单问号提问：在日常经营里，这件事最近一次是怎么处理、花了多少时间或成本的。"
        ),
        hint="客栈、餐饮、手作等一线经营者，对时间与成本最敏感。",
    ),
)


GENERAL_PERSONAS: Tuple[Persona, ...] = (
    Persona(
        label="硬件买单方",
        opening_instruction=(
            "开场第 1 问必须合并为一句单问号提问：最近一次为这类硬件掏钱或走采购流程是什么时候、"
            "当时具体是怎么决定和付款的。"
        ),
        hint="真正签字付钱的人：采购、工厂负责人、设备主管、硬件创业者的客户。",
    ),
    Persona(
        label="B2B 老板",
        opening_instruction=(
            "开场第 1 问必须询问：在公司日常经营里，这件事最近一次是怎么发生的、当时是谁去处理的。"
        ),
        hint="中小企业主或业务负责人，关注人力成本、流程与续费。",
    ),
    Persona(
        label="独立开发者",
        opening_instruction=(
            "开场第 1 问必须询问：最近一次遇到这个问题是什么时候、当时你用什么工具或脚本顶过去的。"
        ),
        hint="自己写代码、自己掏钱买工具的个人开发者或小团队。",
    ),
    Persona(
        label="普通消费者",
        opening_instruction=(
            "开场第 1 问必须询问：最近一次遇到这件事是什么时候、当时你是怎么解决的。"
        ),
        hint="为自己花钱的终端用户，决策短、替代方案多。",
    ),
)


DALI_MODE = Mode(
    key="dali",
    label="大理站决赛版",
    event="码力全开 AI 加速营 · 造物码拉松 · 大理站决赛",
    summary="AI × 大理：锁定四类本地对象，验证「AI 重新生活于大理」方向的想法。",
    context_block=(
        "## 赛道场景约束（大理站）\n"
        "- 本次调研锚定「AI × 大理」场景：受访者的经历必须落在大理的真实生活、工作或经营里。\n"
        "- 追问时优先落到大理本地的具体地点、渠道、季节与人际网络（例如古城、床单厂、本地微信群、旺季淡季）。\n"
        "- 不要把话题引到泛化的全国性产品讨论上，也不要替受访者脑补大理的生活方式。"
    ),
    personas=DALI_PERSONAS,
    allow_custom_persona=False,
)


GENERAL_MODE = Mode(
    key="general",
    label="HackFlows 通用版",
    event="HackFlows S1 · 青岛 Gallery",
    summary="去掉地域约束的通用 Mom Test 访谈：预设四类买单方画像，并支持自定义受访者画像。",
    context_block=(
        "## 通用场景约束（HackFlows 通用版）\n"
        "- 本次调研没有地域限定：不要假设受访者在某个特定城市，也不要把话题往特定地区引。\n"
        "- 无论要验证的是硬件还是软件，都必须落到受访者最近一次的真实动作上："
        "当时用了什么替代方案、谁来做、花了多少时间或多少钱。\n"
        "- 如果受访者给的是对未来的承诺（「我会用」「我愿意付费」），下一问必须退回到已经发生的事实。"
    ),
    personas=GENERAL_PERSONAS,
    allow_custom_persona=True,
)


MODES = {DALI_MODE.key: DALI_MODE, GENERAL_MODE.key: GENERAL_MODE}
DEFAULT_MODE_KEY = DALI_MODE.key
MODE_KEYS: Tuple[str, ...] = (DALI_MODE.key, GENERAL_MODE.key)


def get_mode(key: Optional[str]) -> Mode:
    """Look up a mode by key, defaulting to the Dali competition mode."""
    normalized = (key or DEFAULT_MODE_KEY).strip().lower()
    if normalized not in MODES:
        raise ValueError(
            f"未知的模式「{key}」，可选值：{', '.join(MODE_KEYS)}"
        )
    return MODES[normalized]


def build_custom_persona(label: str) -> Persona:
    """Build a free-text persona so founders outside the presets can still run interviews."""
    clean = (label or "").strip()
    if not clean:
        raise ValueError("自定义受访者画像不能为空")
    return Persona(
        label=clean,
        opening_instruction=CUSTOM_OPENING_TEMPLATE.replace("{persona}", clean),
        hint="自定义受访者画像",
        custom=True,
    )


def resolve_persona(mode: Mode, raw: str) -> Optional[Persona]:
    """Resolve an index, a preset name, or (in general mode) free text into a persona.

    Returns ``None`` when the input matches nothing and custom personas are not allowed.
    """
    choice = (raw or "").strip()
    if not choice:
        return None

    if choice.isdigit():
        index = int(choice)
        if 1 <= index <= len(mode.personas):
            return mode.personas[index - 1]
        # Bare numbers are menu choices, not free-text personas.
        return None

    for persona in mode.personas:
        if choice == persona.label:
            return persona

    if mode.allow_custom_persona:
        return build_custom_persona(choice)
    return None


def describe_modes() -> str:
    """One-line-per-mode description used by ``--help`` text and the CLI banner."""
    return "\n".join(f"  {mode.key:<8}{mode.label}｜{mode.summary}" for mode in MODES.values())
