"""CLI entry point for 先问再做 (Ask First, Build Later)."""

import sys
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from hooks.check_question import build_retry_instruction, check_question, clean_question
from hooks.check_quotes import parse_notes_json, render_notes_markdown
from llm_client import ConfigError, LLMConfig, LLMError, OpenAICompatibleClient, load_config

BASE_DIR = Path(__file__).resolve().parent
PROMPTS_DIR = BASE_DIR / "prompts"
SESSIONS_DIR = BASE_DIR / "sessions"
MAX_ROUNDS = 6
MIN_ROUNDS = 4

TARGET_TYPES: List[Tuple[str, str]] = [
    ("数字游民", "开场第 1 问必须询问：在大理远程工作时，这件事最近一次是怎么发生的。"),
    ("旅居者", "开场第 1 问必须询问：在大理停留期间，这件事最近一次是怎么处理的。"),
    ("当地居民", "开场第 1 问必须询问：在日常生活里，这件事最近一次是怎么发生的。"),
    (
        "小微商户",
        "开场第 1 问必须合并为一句单问号提问：在日常经营里，这件事最近一次是怎么处理、花了多少时间或成本的。",
    ),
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


def choose_target_type(
    input_fn: Callable[[str], str],
    output_fn: Callable[[str], None],
) -> Tuple[str, str]:
    output_fn("\n请选择访谈对象类型（只能四选一）：")
    for idx, (label, _) in enumerate(TARGET_TYPES, start=1):
        output_fn(f"  {idx}. {label}")

    by_name = {label: opening for label, opening in TARGET_TYPES}
    while True:
        choice = input_fn("请输入序号 (1-4) 或对象名称：").strip()
        if choice in ("1", "2", "3", "4"):
            return TARGET_TYPES[int(choice) - 1]
        if choice in by_name:
            return choice, by_name[choice]
        output_fn("输入无效，请输入 1-4 或「数字游民 / 旅居者 / 当地居民 / 小微商户」。")


def ask_next_question(
    client: OpenAICompatibleClient,
    messages: List[Dict[str, str]],
    round_num: int,
    hook_logs: List[str],
    returned_models: List[str],
) -> str:
    """Request the next interview question and run the deterministic question hook."""
    first_result = client.chat_completion(messages, temperature=0.4)
    if first_result.returned_model not in returned_models:
        returned_models.append(first_result.returned_model)
    question = clean_question(first_result.content) or first_result.content.strip()

    try:
        passed, reasons = check_question(question)
    except Exception as exc:
        hook_logs.append(f"第 {round_num} 轮问题检查异常，已退回仅使用提示词：{exc}")
        return question

    if passed:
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
        hook_logs.append(f"第 {round_num} 轮重问调用失败（{exc}），已使用首次提问继续")
        return question

    if retry_result.returned_model not in returned_models:
        returned_models.append(retry_result.returned_model)
    retry_question = clean_question(retry_result.content) or retry_result.content.strip()

    try:
        retry_passed, retry_reasons = check_question(retry_question)
    except Exception as exc:
        hook_logs.append(f"第 {round_num} 轮重问检查异常，已使用重问结果：{exc}")
        return retry_question

    if retry_passed:
        hook_logs.append(f"第 {round_num} 轮问题检查未过（{reason_summary}），重问 1 次后通过")
        return retry_question

    retry_reason_summary = "；".join(retry_reasons)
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
) -> str:
    """Generate the 4-column summary notes with JSON schema + verbatim quote verification."""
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
        hook_logs.append(
            f"纪要 JSON 与原话校验完成：通过 {len(verified_quotes)} 条，移除 {len(rejected_quotes)} 条"
        )
        return rendered
    except Exception as exc:
        hook_logs.append(f"原话校验异常，已退回未校验文本：{exc}")
        prefix = ""
        if len(transcript) < MIN_ROUNDS:
            prefix = f"> ⚠️ 样本不足（{len(transcript)} 轮）：不足 4 轮提前结束，以下结论仅供参考。\n\n"
        return (
            prefix
            + f"> ⚠️ 原话校验异常（{exc}）：以下为模型原始输出，请人工核对原话与四栏结构。\n\n"
            + raw_output
        )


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
) -> Path:
    sessions_dir.mkdir(parents=True, exist_ok=True)
    stem = now.strftime("%Y%m%d-%H%M%S")
    output_path = sessions_dir / f"{stem}.md"
    suffix = 1
    while output_path.exists():
        output_path = sessions_dir / f"{stem}-{suffix}.md"
        suffix += 1

    models_text = ", ".join(returned_models) if returned_models else config.model
    qa_lines: List[str] = []
    for idx, (question, answer) in enumerate(transcript, start=1):
        qa_lines.append(f"#### 第 {idx} 轮")
        qa_lines.append(f"- **AI 访谈员**：{question}")
        qa_lines.append(f"- **受访者**：{answer}")
        qa_lines.append("")

    log_lines = [f"- {entry}" for entry in hook_logs] if hook_logs else ["- （无）"]

    doc = "\n".join(
        [
            "# 访谈记录与纪要",
            "",
            "## 基本信息",
            f"- **记录时间**：{now.isoformat(timespec='seconds')}",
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
            "## Hook 与校验记录",
            "",
            *log_lines,
            "",
        ]
    )
    output_path.write_text(doc, encoding="utf-8")
    return output_path


def run_interview(
    client: OpenAICompatibleClient,
    config: LLMConfig,
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
    sessions_dir: Path = SESSIONS_DIR,
    now_fn: Callable[[], datetime] = lambda: datetime.now().astimezone(),
) -> Optional[Path]:
    """Run one full interactive CLI interview session and archive the result."""
    output_fn("========================================")
    output_fn("  先问再做｜AI 前期调研访谈员（命令行版）")
    output_fn("========================================")
    output_fn(f"当前模型：{config.model}（接口：{config.base_url}）")
    output_fn("[隐私提示] 请先告知受访者：对话会经过 AI 服务整理。")
    output_fn("[操作说明] 请由创作者在对话后录入受访者回答；任意时刻输入「结束」可提前生成纪要。\n")

    idea = ""
    while not idea:
        idea = input_fn("请输入要验证的想法：").strip()
        if not idea:
            output_fn("想法不能为空，请重新输入。")

    target_type, opening_instruction = choose_target_type(input_fn, output_fn)
    output_fn(f"\n已选择对象：{target_type}。开始第 1 轮访谈...\n")

    interviewer_template = load_prompt("interviewer.md")
    system_prompt = (
        interviewer_template.replace("{idea}", idea)
        .replace("{target_type}", target_type)
        .replace("{opening_instruction}", opening_instruction)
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
    stop_reason = "完成全部 6 轮访谈自动结束"

    try:
        for round_num in range(1, MAX_ROUNDS + 1):
            output_fn(f"（正在生成第 {round_num} 轮提问...）")
            question = ask_next_question(client, messages, round_num, hook_logs, returned_models)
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
            )
            output_fn(f"\n[抢救存档] 已将已录入的 {len(transcript)} 轮问答保存至：{rescued_path}")
        raise

    output_fn("\n================ 调研纪要 ================")
    output_fn(notes_markdown)
    output_fn("==========================================")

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
    )
    output_fn(f"\n完整访谈与纪要已保存至：{saved_path}")
    return saved_path


def main() -> int:
    try:
        config = load_config(BASE_DIR / ".env")
    except ConfigError as exc:
        print(f"[配置错误]\n{exc}", file=sys.stderr)
        return 1

    client = OpenAICompatibleClient(config)
    try:
        run_interview(client, config)
    except (KeyboardInterrupt, EOFError):
        print("\n已取消访谈。", file=sys.stderr)
        return 130
    except LLMError as exc:
        print(f"\n[模型调用失败] {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
