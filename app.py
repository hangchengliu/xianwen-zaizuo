"""CLI entry point for 先问再做 (Ask First, Build Later)."""

import argparse
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from aggregate import SESSION_SCHEMA, dump_session_json, embed_session_json, run_aggregate
from guardrails import GuardrailStats
from hooks.check_question import build_retry_instruction, check_question, clean_question
from hooks.check_quotes import parse_notes_json, render_notes_markdown
from llm_client import ConfigError, LLMConfig, LLMError, OpenAICompatibleClient, load_config
from modes import (
    DALI_MODE,
    DEFAULT_MODE_KEY,
    MODE_KEYS,
    Mode,
    Persona,
    describe_modes,
    get_mode,
    resolve_persona,
)
from redteam import load_redteam_settings, run_redteam

BASE_DIR = Path(__file__).resolve().parent
PROMPTS_DIR = BASE_DIR / "prompts"
SESSIONS_DIR = BASE_DIR / "sessions"
MAX_ROUNDS = 6
MIN_ROUNDS = 4

# Kept for backwards compatibility: the Dali personas as (label, opening_instruction) pairs.
TARGET_TYPES: List[Tuple[str, str]] = [
    (persona.label, persona.opening_instruction) for persona in DALI_MODE.personas
]

END_COMMANDS = {"结束", "结束访谈", "结束了", "/end", "end", "quit", "exit"}
CONTINUE_COMMANDS = {"", "继续", "继续下一问", "下一问", "c", "continue", "y", "yes"}
_TRAILING_PUNCT = "。！!.，,？?~～；;"


def normalize_command(raw: str) -> str:
    return (raw or "").strip().rstrip(_TRAILING_PUNCT).strip().lower()


def is_end_command(raw: str) -> bool:
    return normalize_command(raw) in END_COMMANDS


def is_continue_command(raw: str) -> bool:
    return normalize_command(raw) in CONTINUE_COMMANDS


def load_prompt(filename: str) -> str:
    return (PROMPTS_DIR / filename).read_text(encoding="utf-8")


def choose_persona(
    mode: Mode,
    input_fn: Callable[[str], str],
    output_fn: Callable[[str], None],
) -> Persona:
    """Prompt for an interviewee persona; general mode also accepts free-text personas."""
    count = len(mode.personas)
    if mode.allow_custom_persona:
        output_fn(f"\n请选择访谈对象画像（1-{count}），或直接输入自定义画像：")
    else:
        # Keep the original Dali wording so existing operators and tests stay familiar.
        output_fn("\n请选择访谈对象类型（只能四选一）：")
    for idx, persona in enumerate(mode.personas, start=1):
        hint = f"——{persona.hint}" if (mode.allow_custom_persona and persona.hint) else ""
        output_fn(f"  {idx}. {persona.label}{hint}")

    if mode.allow_custom_persona:
        prompt = f"请输入序号 (1-{count})、画像名称，或自定义画像（例如「做跨境电商的运营负责人」）："
    else:
        prompt = "请输入序号 (1-4) 或对象名称："

    while True:
        choice = input_fn(prompt).strip()
        persona = resolve_persona(mode, choice)
        if persona is not None:
            if persona.custom:
                output_fn(f"已使用自定义画像：{persona.label}")
            return persona
        if mode.allow_custom_persona:
            output_fn(
                f"输入无效，请输入 1-{count}、预设画像「{' / '.join(mode.persona_labels)}」，或一段自定义画像。"
            )
        else:
            output_fn("输入无效，请输入 1-4 或「数字游民 / 旅居者 / 当地居民 / 小微商户」。")


def choose_target_type(
    input_fn: Callable[[str], str],
    output_fn: Callable[[str], None],
    mode: Mode = DALI_MODE,
) -> Tuple[str, str]:
    """Backwards-compatible wrapper returning the (label, opening_instruction) pair."""
    persona = choose_persona(mode, input_fn, output_fn)
    return persona.label, persona.opening_instruction


def ask_next_question(
    client: OpenAICompatibleClient,
    messages: List[Dict[str, str]],
    round_num: int,
    hook_logs: List[str],
    returned_models: List[str],
    stats: Optional[GuardrailStats] = None,
) -> str:
    """Request the next interview question and run the deterministic question hook."""
    first_result = client.chat_completion(messages, temperature=0.4)
    if first_result.returned_model not in returned_models:
        returned_models.append(first_result.returned_model)
    question = clean_question(first_result.content) or first_result.content.strip()

    try:
        passed, reasons = check_question(question)
    except Exception as exc:
        if stats is not None:
            stats.record_question_check_error()
        hook_logs.append(f"第 {round_num} 轮问题检查异常，已退回仅使用提示词：{exc}")
        return question

    if passed:
        if stats is not None:
            stats.record_question_pass()
        hook_logs.append(f"第 {round_num} 轮问题检查通过")
        return question

    reason_summary = "；".join(reasons)
    retry_messages = messages + [
        {"role": "assistant", "content": question},
        {"role": "user", "content": build_retry_instruction(reasons)},
    ]
    try:
        retry_result = client.chat_completion(retry_messages, temperature=0.3)
    except LLMError as exc:
        if stats is not None:
            stats.record_question_catch(round_num, question, reasons, after=None, recovered=False)
        hook_logs.append(f"第 {round_num} 轮重问调用失败（{exc}），已使用首次提问继续")
        return question

    if retry_result.returned_model not in returned_models:
        returned_models.append(retry_result.returned_model)
    retry_question = clean_question(retry_result.content) or retry_result.content.strip()

    try:
        retry_passed, retry_reasons = check_question(retry_question)
    except Exception as exc:
        if stats is not None:
            stats.record_question_catch(
                round_num, question, reasons, after=retry_question, recovered=False
            )
        hook_logs.append(f"第 {round_num} 轮重问检查异常，已使用重问结果：{exc}")
        return retry_question

    if retry_passed:
        if stats is not None:
            stats.record_question_catch(
                round_num, question, reasons, after=retry_question, recovered=True
            )
        hook_logs.append(f"第 {round_num} 轮问题检查未过（{reason_summary}），重问 1 次后通过")
        return retry_question

    retry_reason_summary = "；".join(retry_reasons)
    if stats is not None:
        stats.record_question_catch(
            round_num,
            question,
            reasons,
            after=retry_question,
            recovered=False,
            retry_reasons=retry_reasons,
        )
    hook_logs.append(
        f"第 {round_num} 轮警告：问题检查未过（{reason_summary}），"
        f"重问后仍未满足（{retry_reason_summary}），已照常继续"
    )
    return retry_question


def generate_summary_notes(
    client: OpenAICompatibleClient,
    idea: str,
    target_type: str,
    transcript: List[Tuple[str, str]],
    hook_logs: List[str],
    returned_models: List[str],
    stats: Optional[GuardrailStats] = None,
    structured_out: Optional[Dict[str, Any]] = None,
) -> str:
    """Generate the 4-column summary notes with JSON schema + verbatim quote verification.

    When ``structured_out`` is provided it is filled in-place with the machine-readable
    note fields so the archive and ``aggregate.py`` can reuse them without re-parsing.
    """
    notes_system_prompt = load_prompt("notes.md")
    transcript_lines: List[str] = []
    interviewee_answers: List[str] = []
    for idx, (question, answer) in enumerate(transcript, start=1):
        transcript_lines.append(f"第 {idx} 轮：")
        transcript_lines.append(f"AI 访谈员：{question}")
        transcript_lines.append(f"受访者：{answer}")
        interviewee_answers.append(answer)

    user_payload = (
        f"要验证的想法：{idea}\n"
        f"访谈对象类型：{target_type}\n"
        f"完成轮次：{len(transcript)}\n\n"
        "完整对话记录：\n"
        + "\n".join(transcript_lines)
        + "\n\n请严格按照要求输出 JSON 格式纪要。"
    )

    messages = [
        {"role": "system", "content": notes_system_prompt},
        {"role": "user", "content": user_payload},
    ]

    first_result = client.chat_completion(
        messages,
        temperature=0.2,
        response_format={"type": "json_object"},
    )
    if first_result.returned_model not in returned_models:
        returned_models.append(first_result.returned_model)
    raw_output = first_result.content

    parsed, parse_err = parse_notes_json(raw_output)
    if parsed is None:
        retry_messages = messages + [
            {"role": "assistant", "content": raw_output},
            {
                "role": "user",
                "content": (
                    f"你刚才的纪要输出格式校验失败（原因：{parse_err}）。\n"
                    "请严格只输出合法的 JSON 对象，包含 quotes、needs、hypotheses、"
                    "recommendation（含 decision: 继续/修改/放下 与 reason）。"
                ),
            },
        ]
        if stats is not None:
            stats.notes_json_retries += 1
        try:
            retry_result = client.chat_completion(
                retry_messages,
                temperature=0.1,
                response_format={"type": "json_object"},
            )
            if retry_result.returned_model not in returned_models:
                returned_models.append(retry_result.returned_model)
            raw_output = retry_result.content
            parsed, parse_err = parse_notes_json(raw_output)
        except LLMError as exc:
            hook_logs.append(f"纪要 JSON 重试调用失败（{exc}），已降级输出首次原始文本")

    if parsed is None:
        if stats is not None:
            stats.notes_json_failures += 1
        if structured_out is not None:
            structured_out.update(
                {
                    "quotes": [],
                    "needs": [],
                    "hypotheses": [],
                    "rejected_quotes": [],
                    "recommendation": {"decision": "", "reason": ""},
                    "parse_error": parse_err,
                    "raw_output": raw_output,
                }
            )
        hook_logs.append(f"纪要 JSON 校验失败（{parse_err}），已按降级格式输出原始文本")
        prefix = ""
        if len(transcript) < 4:
            prefix = f"> ⚠️ 样本不足（{len(transcript)} 轮）：不足 4 轮提前结束，以下结论仅供参考。\n\n"
        return (
            prefix
            + f"> ⚠️ 格式校验未通过（{parse_err}）：以下为模型原始输出，请人工核对原话与四栏结构。\n\n"
            + raw_output
        )

    try:
        rendered, verified_quotes, rejected_quotes = render_notes_markdown(
            parsed,
            interviewee_answers,
            len(transcript),
        )
        if stats is not None:
            stats.record_quote_verification(verified_quotes, rejected_quotes)
        if structured_out is not None:
            structured_out.update(
                {
                    "quotes": verified_quotes,
                    "needs": [str(n) for n in parsed.get("needs", [])],
                    "hypotheses": [str(h) for h in parsed.get("hypotheses", [])],
                    "rejected_quotes": rejected_quotes,
                    "recommendation": {
                        "decision": str(parsed.get("recommendation", {}).get("decision", "")).strip(),
                        "reason": str(parsed.get("recommendation", {}).get("reason", "")).strip(),
                    },
                    "parse_error": None,
                }
            )
        hook_logs.append(
            f"纪要 JSON 与原话校验完成：通过 {len(verified_quotes)} 条，移除 {len(rejected_quotes)} 条"
        )
        return rendered
    except Exception as exc:
        if structured_out is not None:
            structured_out.update(
                {
                    "quotes": [],
                    "needs": [],
                    "hypotheses": [],
                    "rejected_quotes": [],
                    "recommendation": {"decision": "", "reason": ""},
                    "parse_error": f"原话校验异常：{exc}",
                    "raw_output": raw_output,
                }
            )
        hook_logs.append(f"原话校验异常，已退回未校验文本：{exc}")
        prefix = ""
        if len(transcript) < MIN_ROUNDS:
            prefix = f"> ⚠️ 样本不足（{len(transcript)} 轮）：不足 4 轮提前结束，以下结论仅供参考。\n\n"
        return (
            prefix
            + f"> ⚠️ 原话校验异常（{exc}）：以下为模型原始输出，请人工核对原话与四栏结构。\n\n"
            + raw_output
        )


def build_session_record(
    now: datetime,
    config: LLMConfig,
    returned_models: List[str],
    idea: str,
    target_type: str,
    stop_reason: str,
    transcript: List[Tuple[str, str]],
    notes_structured: Optional[Dict[str, Any]],
    hook_logs: List[str],
    stats: Optional[GuardrailStats],
    mode: Mode,
    persona_source: str,
    redteam_audit: Optional[Dict[str, Any]],
    session_id: str,
) -> Dict[str, Any]:
    """Assemble the machine-readable session record used by aggregate.py."""
    notes = notes_structured or {
        "quotes": [],
        "needs": [],
        "hypotheses": [],
        "rejected_quotes": [],
        "recommendation": {"decision": "", "reason": ""},
    }
    record: Dict[str, Any] = {
        "schema": SESSION_SCHEMA,
        "session_id": session_id,
        "source": "json",
        "recorded_at": now.isoformat(timespec="seconds"),
        "mode": mode.key,
        "mode_label": mode.label,
        "idea": idea,
        "persona": target_type,
        "persona_source": persona_source,
        "rounds_completed": len(transcript),
        "stop_reason": stop_reason,
        "model": {
            "configured": config.model,
            "returned": list(returned_models),
            "base_url": config.base_url,
        },
        "transcript": [
            {"round": idx, "question": question, "answer": answer}
            for idx, (question, answer) in enumerate(transcript, start=1)
        ],
        "notes": {
            "quotes": list(notes.get("quotes") or []),
            "needs": list(notes.get("needs") or []),
            "hypotheses": list(notes.get("hypotheses") or []),
            "rejected_quotes": list(notes.get("rejected_quotes") or []),
            "recommendation": dict(notes.get("recommendation") or {"decision": "", "reason": ""}),
            "parse_error": notes.get("parse_error"),
        },
        "guardrails": (stats or GuardrailStats()).to_dict(),
        "hook_logs": list(hook_logs),
        "redteam": None,
    }
    if redteam_audit:
        record["redteam"] = {
            "status": redteam_audit.get("status"),
            "model": redteam_audit.get("model"),
            "leading_questions": redteam_audit.get("leading_questions") or [],
            "survivorship_bias": redteam_audit.get("survivorship_bias") or [],
            "fatal_assumptions": redteam_audit.get("fatal_assumptions") or [],
            "verdict": redteam_audit.get("verdict") or {},
            "verification": redteam_audit.get("verification") or {},
            "error": redteam_audit.get("error"),
        }
    return record


def save_session_markdown(
    sessions_dir: Path,
    now: datetime,
    config: LLMConfig,
    returned_models: List[str],
    idea: str,
    target_type: str,
    stop_reason: str,
    transcript: List[Tuple[str, str]],
    notes_markdown: str,
    hook_logs: List[str],
    mode: Optional[Mode] = None,
    persona_source: str = "preset",
    stats: Optional[GuardrailStats] = None,
    notes_structured: Optional[Dict[str, Any]] = None,
    redteam_markdown: str = "",
    redteam_audit: Optional[Dict[str, Any]] = None,
) -> Path:
    sessions_dir.mkdir(parents=True, exist_ok=True)
    stem = now.strftime("%Y%m%d-%H%M%S")
    output_path = sessions_dir / f"{stem}.md"
    suffix = 1
    while output_path.exists() or output_path.with_suffix(".json").exists():
        output_path = sessions_dir / f"{stem}-{suffix}.md"
        suffix += 1

    active_mode = mode or DALI_MODE
    models_text = ", ".join(returned_models) if returned_models else config.model
    qa_lines: List[str] = []
    for idx, (question, answer) in enumerate(transcript, start=1):
        qa_lines.append(f"#### 第 {idx} 轮")
        qa_lines.append(f"- **AI 访谈员**：{question}")
        qa_lines.append(f"- **受访者**：{answer}")
        qa_lines.append("")

    log_lines = [f"- {entry}" for entry in hook_logs] if hook_logs else ["- （无）"]
    stats_block = (stats or GuardrailStats()).render_markdown()

    sections = [
        "# 访谈记录与纪要",
        "",
        "## 基本信息",
        f"- **记录时间**：{now.isoformat(timespec='seconds')}",
        f"- **访谈模式**：{active_mode.label}（`--mode {active_mode.key}`）",
        f"- **要验证的想法**：{idea}",
        f"- **访谈对象类型**：{target_type}",
        f"- **完成轮次**：{len(transcript)} 轮（{stop_reason}）",
        f"- **配置模型（LLM_MODEL）**：`{config.model}`",
        f"- **接口返回模型（response.model）**：`{models_text}`",
        f"- **接口地址（LLM_BASE_URL）**：`{config.base_url}`",
        "- **隐私确认**：已在访谈开始前提示操作者告知受访者「对话会经过 AI 服务整理」。",
        "",
        "## 访谈问答记录",
        "",
        *qa_lines,
        "## 调研纪要",
        "",
        notes_markdown,
        "",
    ]
    if redteam_markdown:
        sections.extend(["## 红队复核", "", redteam_markdown, ""])
    sections.extend(
        [
            "## 护栏统计",
            "",
            stats_block,
            "",
            "## Hook 与校验记录",
            "",
            *log_lines,
            "",
        ]
    )

    record = build_session_record(
        now=now,
        config=config,
        returned_models=returned_models,
        idea=idea,
        target_type=target_type,
        stop_reason=stop_reason,
        transcript=transcript,
        notes_structured=notes_structured,
        hook_logs=hook_logs,
        stats=stats,
        mode=active_mode,
        persona_source=persona_source,
        redteam_audit=redteam_audit,
        session_id=output_path.stem,
    )
    sections.extend([embed_session_json(record), ""])
    output_path.write_text("\n".join(sections), encoding="utf-8")
    json_path = output_path.with_suffix(".json")
    json_path.write_text(dump_session_json(record) + "\n", encoding="utf-8")
    return output_path


def run_interview(
    client: OpenAICompatibleClient,
    config: LLMConfig,
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
    sessions_dir: Path = SESSIONS_DIR,
    now_fn: Callable[[], datetime] = lambda: datetime.now().astimezone(),
    mode: Optional[Mode] = None,
    persona: Optional[Persona] = None,
    enable_redteam: bool = False,
    redteam_client: Optional[OpenAICompatibleClient] = None,
) -> Optional[Path]:
    """Run one full interactive CLI interview session and archive the result."""
    active_mode = mode or DALI_MODE
    output_fn("========================================")
    output_fn("  先问再做｜AI 前期调研访谈员（命令行版）")
    output_fn("========================================")
    output_fn(f"当前模式：{active_mode.label}（--mode {active_mode.key}）｜{active_mode.event}")
    output_fn(f"当前模型：{config.model}（接口：{config.base_url}）")
    output_fn("[隐私提示] 请先告知受访者：对话会经过 AI 服务整理。")
    output_fn("[操作说明] 请由创作者在对话后录入受访者回答；任意时刻输入「结束」可提前生成纪要。\n")

    idea = ""
    while not idea:
        idea = input_fn("请输入要验证的想法：").strip()
        if not idea:
            output_fn("想法不能为空，请重新输入。")

    if persona is None:
        persona = choose_persona(active_mode, input_fn, output_fn)
    target_type = persona.label
    opening_instruction = persona.opening_instruction
    persona_source = "custom" if persona.custom else "preset"
    output_fn(f"\n已选择对象：{target_type}。开始第 1 轮访谈...\n")

    interviewer_template = load_prompt("interviewer.md")
    system_prompt = (
        interviewer_template.replace("{idea}", idea)
        .replace("{target_type}", target_type)
        .replace("{opening_instruction}", opening_instruction)
        .replace("{mode_context}", active_mode.context_block)
    )

    messages: List[Dict[str, str]] = [
        {"role": "system", "content": system_prompt},
        {
            "role": "user",
            "content": "请开始第 1 轮访谈，提出符合该对象类型的开场问题。",
        },
    ]

    transcript: List[Tuple[str, str]] = []
    hook_logs: List[str] = []
    returned_models: List[str] = []
    stats = GuardrailStats()
    notes_structured: Dict[str, Any] = {}
    stop_reason = "完成全部 6 轮访谈自动结束"

    try:
        for round_num in range(1, MAX_ROUNDS + 1):
            output_fn(f"（正在生成第 {round_num} 轮提问...）")
            question = ask_next_question(
                client, messages, round_num, hook_logs, returned_models, stats=stats
            )
            messages.append({"role": "assistant", "content": question})

            output_fn(f"[第 {round_num}/{MAX_ROUNDS} 轮] AI 访谈员：{question}")
            while True:
                try:
                    answer = input_fn("受访者回答（输入「结束」可提前整理纪要）：").strip()
                except EOFError:
                    answer = "结束"
                if answer:
                    break
                output_fn("回答不能为空，请录入受访者的回答（或输入「结束」）。")

            if is_end_command(answer):
                stop_reason = f"第 {round_num} 轮提问后由操作者输入「{answer}」结束"
                break

            transcript.append((question, answer))
            messages.append({"role": "user", "content": answer})

            if round_num == MAX_ROUNDS:
                output_fn("\n已完成 6 轮访谈，正在自动生成纪要...")
            elif round_num >= MIN_ROUNDS:
                # Ask before generating the next question so ending does not waste an API call.
                pending_extra: Optional[str] = None
                should_end = False
                while True:
                    try:
                        decision = input_fn(
                            f"已完成 {round_num} 轮。直接回车继续下一问，输入「结束」生成纪要："
                        ).strip()
                    except EOFError:
                        decision = "结束"

                    if is_end_command(decision):
                        stop_reason = f"完成 {round_num} 轮后由操作者输入「{decision}」结束"
                        should_end = True
                        break
                    if is_continue_command(decision):
                        break
                    if normalize_command(decision) == "补充" and pending_extra:
                        prev_q, prev_a = transcript[-1]
                        merged_a = f"{prev_a}\n{pending_extra}"
                        transcript[-1] = (prev_q, merged_a)
                        messages[-1]["content"] = merged_a
                        output_fn(f"已将刚才的内容追加到第 {round_num} 轮回答中。")
                        pending_extra = None
                        continue

                    pending_extra = decision
                    output_fn(
                        f"未能识别指令「{decision}」：请直接回车（或输入「继续」）进入下一问，"
                        f"输入「结束」生成纪要，或输入「补充」将这句话追加到第 {round_num} 轮回答。"
                    )

                if should_end:
                    break

        if not transcript:
            output_fn("\n尚未录入任何受访者回答，本次访谈未生成纪要与存档。")
            return None

        output_fn("\n正在整理四栏调研纪要并核对原话...")
        notes_markdown = generate_summary_notes(
            client,
            idea,
            target_type,
            transcript,
            hook_logs,
            returned_models,
            stats=stats,
            structured_out=notes_structured,
        )
    except (LLMError, KeyboardInterrupt) as exc:
        if transcript:
            interrupt_desc = (
                "操作者手动中断（Ctrl+C）"
                if isinstance(exc, KeyboardInterrupt)
                else f"访谈或纪要生成中途发生模型调用失败：{exc}"
            )
            fallback_notes = (
                f"> ⚠️ 未完成纪要生成（{interrupt_desc}），以下仅抢救保存已录入的 {len(transcript)} 轮原始问答。"
            )
            hook_logs.append(f"异常中断抢救存档：{interrupt_desc}")
            rescued_path = save_session_markdown(
                sessions_dir=sessions_dir,
                now=now_fn(),
                config=config,
                returned_models=returned_models,
                idea=idea,
                target_type=target_type,
                stop_reason=interrupt_desc,
                transcript=transcript,
                notes_markdown=fallback_notes,
                hook_logs=hook_logs,
                mode=active_mode,
                persona_source=persona_source,
                stats=stats,
            )
            output_fn(f"\n[抢救存档] 已将已录入的 {len(transcript)} 轮问答保存至：{rescued_path}")
        raise

    output_fn("\n================ 调研纪要 ================")
    output_fn(notes_markdown)
    output_fn("==========================================")

    redteam_audit: Optional[Dict[str, Any]] = None
    redteam_markdown = ""
    if enable_redteam:
        output_fn("\n正在用第二模型做红队复核...")
        try:
            settings = load_redteam_settings(config, BASE_DIR / ".env")
            rt_client = redteam_client or OpenAICompatibleClient(settings.config)
            redteam_audit = run_redteam(
                client=rt_client,
                settings=settings,
                idea=idea,
                mode_label=active_mode.label,
                persona=target_type,
                transcript=transcript,
                notes_markdown=notes_markdown,
                stats=stats,
                hook_logs=hook_logs,
            )
            redteam_markdown = str(redteam_audit.get("markdown") or "")
            output_fn(f"红队模型：{settings.describe()}")
            output_fn("\n================ 红队复核 ================")
            output_fn(redteam_markdown)
            output_fn("==========================================")
        except ConfigError as exc:
            hook_logs.append(f"红队复核未启动：{exc}")
            output_fn(f"[红队复核跳过] {exc}")
        except KeyboardInterrupt:
            hook_logs.append("红队复核被操作者中断，已保留四栏纪要并继续存档")
            output_fn("[红队复核中断] 已保留四栏纪要并继续存档。")
        except Exception as exc:
            hook_logs.append(f"红队复核异常（{exc}），已跳过红队环节并继续存档")
            output_fn(f"[红队复核跳过] {exc}")

    saved_path = save_session_markdown(
        sessions_dir=sessions_dir,
        now=now_fn(),
        config=config,
        returned_models=returned_models,
        idea=idea,
        target_type=target_type,
        stop_reason=stop_reason,
        transcript=transcript,
        notes_markdown=notes_markdown,
        hook_logs=hook_logs,
        mode=active_mode,
        persona_source=persona_source,
        stats=stats,
        notes_structured=notes_structured,
        redteam_markdown=redteam_markdown,
        redteam_audit=redteam_audit,
    )
    output_fn(f"\n完整访谈与纪要已保存至：{saved_path}")
    json_sidecar = saved_path.with_suffix(".json")
    if json_sidecar.is_file():
        output_fn(f"结构化存档已保存至：{json_sidecar}")
    return saved_path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="app.py",
        description="先问再做：AI 前期调研访谈员。默认 --mode dali；HackFlows 通用版用 --mode general。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="可用模式：\n" + describe_modes(),
    )
    parser.add_argument(
        "--mode",
        choices=MODE_KEYS,
        default=None,
        help="访谈模式：dali（大理站决赛版，默认）或 general（HackFlows 通用版）。与 --aggregate 一起使用时只汇总该模式。",
    )
    parser.add_argument(
        "--persona",
        default=None,
        help="跳过交互选择，直接指定受访者画像；general 模式支持自定义文本",
    )
    parser.add_argument(
        "--redteam",
        action="store_true",
        help="纪要生成后，用 REDTEAM_*（未配置则回退 LLM_*）第二模型做对抗复核",
    )
    parser.add_argument(
        "--aggregate",
        nargs="+",
        metavar="PATH",
        help="不启动访谈，把指定目录/文件中的多份存档汇总为 board.md 与 board.json",
    )
    parser.add_argument(
        "--out",
        default=None,
        help="与 --aggregate 一起使用：看板输出目录",
    )
    parser.add_argument(
        "--list-modes",
        action="store_true",
        help="打印可用模式后退出",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)

    if args.list_modes:
        print(describe_modes())
        return 0

    if args.aggregate:
        agg_argv: List[str] = list(args.aggregate)
        if args.out:
            agg_argv.extend(["--out", args.out])
        if args.mode:
            agg_argv.extend(["--mode", args.mode])
        return run_aggregate(agg_argv)

    try:
        mode = get_mode(args.mode or DEFAULT_MODE_KEY)
    except ValueError as exc:
        print(f"[参数错误] {exc}", file=sys.stderr)
        return 1

    persona: Optional[Persona] = None
    if args.persona:
        try:
            persona = resolve_persona(mode, args.persona)
        except ValueError as exc:
            print(f"[参数错误] {exc}", file=sys.stderr)
            return 1
        if persona is None:
            print(
                f"[参数错误] 模式 {mode.key} 不接受画像「{args.persona}」。"
                f"可选：{' / '.join(mode.persona_labels)}"
                + ("，或任意自定义文本" if mode.allow_custom_persona else ""),
                file=sys.stderr,
            )
            return 1

    try:
        config = load_config(BASE_DIR / ".env")
    except ConfigError as exc:
        print(f"[配置错误]\n{exc}", file=sys.stderr)
        return 1

    client = OpenAICompatibleClient(config)
    try:
        run_interview(
            client,
            config,
            mode=mode,
            persona=persona,
            enable_redteam=args.redteam,
        )
    except (KeyboardInterrupt, EOFError):
        print("\n已取消访谈。", file=sys.stderr)
        return 130
    except LLMError as exc:
        print(f"\n[模型调用失败] {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
