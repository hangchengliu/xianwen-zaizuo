"""Unit and end-to-end mock-server tests for 先问再做."""

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timezone, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Dict, List

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

from app import run_interview  # noqa: E402
from hooks.check_question import check_question, clean_question  # noqa: E402
from hooks.check_quotes import parse_notes_json, render_notes_markdown, verify_quotes  # noqa: E402
from llm_client import (  # noqa: E402
    ChatResult,
    ConfigError,
    LLMConfig,
    LLMError,
    OpenAICompatibleClient,
    build_completions_endpoint,
    load_config,
)


class TestQuestionHook(unittest.TestCase):
    def test_rejects_attitude_only_question(self) -> None:
        ok, reasons = check_question("你觉得做一个找短租和工位的助手好用吗？")
        self.assertFalse(ok)
        self.assertTrue(any("最近一次经历" in r or "具体做法" in r for r in reasons))

    def test_rejects_multiple_questions(self) -> None:
        ok, reasons = check_question("你最近一次找房是什么时候？花了多少钱？")
        self.assertFalse(ok)
        self.assertTrue(any("个问号" in r for r in reasons))

    def test_accepts_single_concrete_question(self) -> None:
        ok, reasons = check_question("在大理远程工作时，你最近一次找安静工位是怎么处理的？")
        self.assertTrue(ok, reasons)

    def test_clean_question_strips_prefix_and_quotes_and_accepts_colloquial_phrase(self) -> None:
        raw = "第 1 轮：AI 访谈员：「上个月你找房最后是怎么定下来的？」"
        cleaned = clean_question(raw)
        self.assertEqual(cleaned, "上个月你找房最后是怎么定下来的？")
        ok, reasons = check_question(raw)
        self.assertTrue(ok, reasons)


class TestQuotesHook(unittest.TestCase):
    def test_verify_quotes_ignores_punctuation_and_filters_hallucination(self) -> None:
        answers = [
            "上个月在古城南门找短租，中介费花了好几百，还经常吵。",
            "后来去咖啡馆写代码，每天点两杯美式差不多六十块。",
        ]
        quotes = [
            "上个月在古城南门找短租 中介费花了好几百",
            "受访者表示希望能用AI一键筛选安静民宿",
        ]
        verified, rejected = verify_quotes(quotes, answers)
        self.assertEqual(verified, ["上个月在古城南门找短租 中介费花了好几百"])
        self.assertEqual(rejected, ["受访者表示希望能用AI一键筛选安静民宿"])

    def test_render_notes_marks_sample_insufficient_under_4_rounds(self) -> None:
        raw = json.dumps(
            {
                "quotes": ["上个月在古城南门找短租"],
                "needs": ["筛选安静办公环境"],
                "hypotheses": ["游民愿意为此付费"],
                "recommendation": {"decision": "继续", "reason": "受访者确实在短租噪音上花了钱。"},
            },
            ensure_ascii=False,
        )
        parsed, err = parse_notes_json(raw)
        self.assertIsNone(err)
        assert parsed is not None
        md, verified, rejected = render_notes_markdown(
            parsed,
            ["上个月在古城南门找短租，确实很麻烦。"],
            rounds_completed=2,
        )
        self.assertIn("样本不足（2 轮）", md)
        self.assertIn("[归纳] 筛选安静办公环境", md)
        self.assertEqual(verified, ["上个月在古城南门找短租"])
        self.assertEqual(rejected, [])


class TestConfigSecurity(unittest.TestCase):
    def test_missing_env_raises_without_leaking(self) -> None:
        old = {k: os.environ.pop(k, None) for k in ("LLM_BASE_URL", "LLM_MODEL", "LLM_API_KEY")}
        try:
            with self.assertRaises(ConfigError) as ctx:
                load_config(None)
            self.assertIn("LLM_API_KEY", str(ctx.exception))
        finally:
            for k, v in old.items():
                if v is not None:
                    os.environ[k] = v

    def test_cli_exits_nonzero_when_unconfigured(self) -> None:
        env = {k: v for k, v in os.environ.items() if not k.startswith("LLM_")}
        with tempfile.TemporaryDirectory() as tmpdir:
            # Copy only app check via python -c importing load_config with empty dotenv
            proc = subprocess.run(
                [sys.executable, "-c", "from llm_client import load_config; load_config(None)"],
                cwd=PROJECT_DIR,
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("LLM_BASE_URL", proc.stderr)


class _MockHandler(BaseHTTPRequestHandler):
    recorded_payloads: List[Dict[str, Any]] = []
    turn_counter = 0

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        _MockHandler.recorded_payloads.append(body)
        _MockHandler.turn_counter += 1

        # Reject thinking on first call if present to verify compatibility fallback
        if "thinking" in body and _MockHandler.turn_counter == 1:
            self.send_response(400)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"error": {"message": "Unknown parameter: thinking"}}).encode("utf-8"))
            return

        # Note call vs interview turn
        is_notes = body.get("response_format", {}).get("type") == "json_object"
        if is_notes:
            content = json.dumps(
                {
                    "quotes": [
                        "上周四为了找能开会的安静咖啡馆，我跑了三家店花了一个半小时。",
                        "上个月短租到期前连着看了五套房，最后还是多花了五百块中介费。",
                        "这是模型编造的句子，受访者其实没说过。",
                    ],
                    "needs": [
                        "需要提前判断短租隔音和工位是否支持稳定开会",
                    ],
                    "hypotheses": [
                        "数字游民在找房前对可验证的实测安静度有明确需求",
                    ],
                    "recommendation": {
                        "decision": "继续",
                        "reason": "受访者近期为找房和找工位实际付出了时间与额外中介成本。",
                    },
                },
                ensure_ascii=False,
            )
        else:
            # First interview call returns an attitude question to test check_question retry hook
            interview_calls = sum(
                1
                for p in _MockHandler.recorded_payloads
                if p.get("response_format", {}).get("type") != "json_object"
                and not (p.get("thinking") and p is _MockHandler.recorded_payloads[0])
            )
            if interview_calls == 1:
                content = "你觉得在大理找短租和工位方不方便？"
            elif interview_calls == 2:
                content = "在大理远程工作时，你最近一次找安静工位是怎么发生的？"
            elif interview_calls == 3:
                content = "那次找短租前后花了多长时间和多少钱？"
            elif interview_calls == 4:
                content = "当时你是用什么渠道或工具去联系房东的？"
            else:
                content = "上次因为网络或隔音问题换地方工作是什么时候？"

        resp = {
            "id": "mock-chat-1",
            "object": "chat.completion",
            "model": "mock-deepseek-flash-v4.1",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": content}}],
        }
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(resp, ensure_ascii=False).encode("utf-8"))


class TestEndToEndMockInterview(unittest.TestCase):
    def test_full_4_round_interview_with_hooks_and_session_archive(self) -> None:
        _MockHandler.recorded_payloads = []
        _MockHandler.turn_counter = 0

        server = HTTPServer(("127.0.0.1", 0), _MockHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        try:
            config = LLMConfig(
                base_url=f"http://127.0.0.1:{port}",
                model="deepseek-flash",
                api_key="test-secret-not-logged",
                thinking="disabled",
                timeout=10,
            )
            client = OpenAICompatibleClient(config)

            inputs = iter(
                [
                    "做一个帮助大理数字游民找到靠谱短租和安静工位的助手。",
                    "1",
                    "上周四为了找能开会的安静咖啡馆，我跑了三家店花了一个半小时。",
                    "上个月短租到期前连着看了五套房，最后还是多花了五百块中介费。",
                    "主要是加了四个大理本地微信群翻聊天记录，再去小红书逐条私信。",
                    "就在前天下午开需求会时隔壁施工，我临时打车二十块钱换了共享办公。",
                    "结束",
                ]
            )
            outputs: List[str] = []

            with tempfile.TemporaryDirectory() as tmpdir:
                saved_path = run_interview(
                    client=client,
                    config=config,
                    input_fn=lambda prompt: next(inputs),
                    output_fn=outputs.append,
                    sessions_dir=Path(tmpdir),
                    now_fn=lambda: datetime(2026, 12, 14, 20, 0, 0, tzinfo=timezone(timedelta(hours=8))),
                )
                self.assertIsNotNone(saved_path)
                assert saved_path is not None
                self.assertTrue(saved_path.is_file())
                archived = saved_path.read_text(encoding="utf-8")

            # Verify privacy reminder & model tracking
            joined_out = "\n".join(outputs)
            self.assertIn("对话会经过 AI 服务整理", joined_out)
            self.assertIn("mock-deepseek-flash-v4.1", archived)
            self.assertNotIn("test-secret-not-logged", archived)

            # Verify question hook caught attitude question and retried
            self.assertIn("重问 1 次后通过", archived)

            # Verify quote hook kept verbatim quotes and removed fabricated sentence
            self.assertIn("「上周四为了找能开会的安静咖啡馆，我跑了三家店花了一个半小时。」", archived)
            self.assertIn("「上个月短租到期前连着看了五套房，最后还是多花了五百块中介费。」", archived)
            self.assertIn("### 未通过原话校验", archived)
            self.assertIn("这是模型编造的句子，受访者其实没说过。", archived)

            # Verify 4-round session has no sample-insufficient warning
            self.assertNotIn("样本不足", archived)

            # Ending after round 4 must not generate a wasted 5th question:
            # 1 rejected thinking call + 1 attitude + 1 retry + 3 questions + 1 notes = 7
            self.assertEqual(len(_MockHandler.recorded_payloads), 7)
            self.assertIn("完成 4 轮后由操作者输入「结束」结束", archived)
        finally:
            server.shutdown()
            server.server_close()

    def test_6_round_auto_finish_and_bad_json_fallback(self) -> None:
        class _FakeClient:
            def __init__(self) -> None:
                self.calls = 0

            def chat_completion(
                self,
                messages: List[Dict[str, str]],
                temperature: float = 0.4,
                response_format: Any = None,
            ) -> ChatResult:
                self.calls += 1
                if response_format is not None:
                    return ChatResult(content="非JSON原始文本总结", returned_model="fake-model-v1")
                return ChatResult(
                    content=f"最近一次遇到这个问题具体是怎么处理的（第{self.calls}轮）？",
                    returned_model="fake-model-v1",
                )

        config = LLMConfig(base_url="https://api.deepseek.com", model="deepseek-flash", api_key="k")
        inputs = iter(
            [
                "做一个大理小微商户排班工具{test}",
                "小微商户",
                "第一轮回答",
                "第二轮回答",
                "第三轮回答",
                "第四轮回答",
                "",
                "第五轮回答",
                "",
                "第六轮回答",
            ]
        )
        outputs: List[str] = []
        with tempfile.TemporaryDirectory() as tmpdir:
            saved_path = run_interview(
                client=_FakeClient(),  # type: ignore[arg-type]
                config=config,
                input_fn=lambda _: next(inputs),
                output_fn=outputs.append,
                sessions_dir=Path(tmpdir),
            )
            self.assertIsNotNone(saved_path)
            assert saved_path is not None
            archived = saved_path.read_text(encoding="utf-8")
            self.assertIn("完成轮次**：6 轮", archived)
            self.assertIn("格式校验未通过", archived)
            self.assertIn("非JSON原始文本总结", archived)

    def test_under_4_rounds_marks_sample_insufficient(self) -> None:
        class _FakeClient:
            def chat_completion(
                self,
                messages: List[Dict[str, str]],
                temperature: float = 0.4,
                response_format: Any = None,
            ) -> ChatResult:
                if response_format is not None:
                    return ChatResult(
                        content=json.dumps(
                            {
                                "quotes": ["前天在客栈做登记花了四十分钟"],
                                "needs": ["简化登记流程"],
                                "hypotheses": ["多数客栈有同样耗时问题"],
                                "recommendation": {"decision": "修改", "reason": "样本太少，需再多问几家客栈。"},
                            },
                            ensure_ascii=False,
                        ),
                        returned_model="fake-model-v1",
                    )
                return ChatResult(content="最近一次在客栈里是怎么处理的？", returned_model="fake-model-v1")

        config = LLMConfig(base_url="https://api.deepseek.com", model="deepseek-flash", api_key="k")
        inputs = iter(["客栈入住自动登记工具", "2", "前天在客栈做登记花了四十分钟", "结束"])
        outputs: List[str] = []
        with tempfile.TemporaryDirectory() as tmpdir:
            saved_path = run_interview(
                client=_FakeClient(),  # type: ignore[arg-type]
                config=config,
                input_fn=lambda _: next(inputs),
                output_fn=outputs.append,
                sessions_dir=Path(tmpdir),
            )
            self.assertIsNotNone(saved_path)
            assert saved_path is not None
            archived = saved_path.read_text(encoding="utf-8")
            self.assertIn("样本不足（1 轮）", archived)
            self.assertIn("「前天在客栈做登记花了四十分钟」", archived)


class TestRefineRegressions(unittest.TestCase):
    def test_empty_env_var_not_overridden_by_dotenv(self) -> None:
        old = {k: os.environ.get(k) for k in ("LLM_BASE_URL", "LLM_MODEL", "LLM_API_KEY", "LLM_THINKING")}
        try:
            os.environ["LLM_BASE_URL"] = "https://api.deepseek.com"
            os.environ["LLM_MODEL"] = "deepseek-flash"
            os.environ["LLM_API_KEY"] = "secret-key"
            os.environ["LLM_THINKING"] = ""
            with tempfile.TemporaryDirectory() as tmpdir:
                env_file = Path(tmpdir) / ".env"
                env_file.write_text("LLM_THINKING=disabled\n", encoding="utf-8")
                cfg = load_config(env_file)
                self.assertEqual(cfg.thinking, "")
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_build_completions_endpoint_avoids_duplicate_suffix(self) -> None:
        self.assertEqual(
            build_completions_endpoint("https://api.deepseek.com"),
            "https://api.deepseek.com/chat/completions",
        )
        self.assertEqual(
            build_completions_endpoint("https://example.com/v1/chat/completions/"),
            "https://example.com/v1/chat/completions",
        )

    def test_redact_masks_api_key_in_error_text(self) -> None:
        cfg = LLMConfig(base_url="https://api.deepseek.com", model="deepseek-flash", api_key="sk-secret-xyz")
        client = OpenAICompatibleClient(cfg)
        self.assertEqual(
            client._redact("upstream rejected Bearer sk-secret-xyz"),
            "upstream rejected Bearer [REDACTED]",
        )

    def test_parse_notes_rejects_empty_reason_and_dedups_nested_quotes(self) -> None:
        bad_json = json.dumps(
            {
                "quotes": [],
                "needs": [],
                "hypotheses": [],
                "recommendation": {"decision": "继续", "reason": "   "},
            },
            ensure_ascii=False,
        )
        parsed, err = parse_notes_json(bad_json)
        self.assertIsNone(parsed)
        self.assertIn("reason", err or "")

        verified, rejected = verify_quotes(
            ["「上个月在古城租房花了两千。」", "上个月在古城租房花了两千", "“假句子”", "假句子"],
            ["我上个月在古城租房花了两千。"],
        )
        self.assertEqual(verified, ["上个月在古城租房花了两千。"])
        self.assertEqual(rejected, ["假句子"])

    def test_emergency_archive_saved_on_mid_interview_llm_error(self) -> None:
        class _FailingClient:
            def __init__(self) -> None:
                self.calls = 0

            def chat_completion(
                self,
                messages: List[Dict[str, str]],
                temperature: float = 0.4,
                response_format: Any = None,
            ) -> ChatResult:
                self.calls += 1
                if self.calls <= 2:
                    return ChatResult(
                        content=f"最近一次是怎么处理的（第{self.calls}轮）？",
                        returned_model="fake-model-v1",
                    )
                raise LLMError("模拟网络中断")

        config = LLMConfig(base_url="https://api.deepseek.com", model="deepseek-flash", api_key="k")
        inputs = iter(["大理短租助手", "1", "第一轮真实回答", "第二轮真实回答"])
        outputs: List[str] = []
        with tempfile.TemporaryDirectory() as tmpdir:
            with self.assertRaises(LLMError):
                run_interview(
                    client=_FailingClient(),  # type: ignore[arg-type]
                    config=config,
                    input_fn=lambda _: next(inputs),
                    output_fn=outputs.append,
                    sessions_dir=Path(tmpdir),
                )
            saved_files = list(Path(tmpdir).glob("*.md"))
            self.assertEqual(len(saved_files), 1)
            archived = saved_files[0].read_text(encoding="utf-8")
            self.assertIn("第一轮真实回答", archived)
            self.assertIn("第二轮真实回答", archived)
            self.assertIn("抢救保存已录入的 2 轮原始问答", archived)

    def test_utf8_bom_dotenv_loads_cleanly(self) -> None:
        old = {k: os.environ.pop(k, None) for k in ("LLM_BASE_URL", "LLM_MODEL", "LLM_API_KEY")}
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                env_file = Path(tmpdir) / ".env"
                env_file.write_bytes(
                    "\ufeffLLM_BASE_URL=https://api.deepseek.com\nLLM_MODEL=deepseek-flash\nLLM_API_KEY=sk-bom-ok\n".encode(
                        "utf-8"
                    )
                )
                cfg = load_config(env_file)
                self.assertEqual(cfg.base_url, "https://api.deepseek.com")
                self.assertEqual(cfg.model, "deepseek-flash")
        finally:
            for k in ("LLM_BASE_URL", "LLM_MODEL", "LLM_API_KEY", "\ufeffLLM_BASE_URL"):
                os.environ.pop(k, None)
            for k, v in old.items():
                if v is not None:
                    os.environ[k] = v

    def test_json_lists_filter_null_and_reject_non_string_objects(self) -> None:
        # Null elements are filtered out rather than rendered as literal 'None'
        with_nulls = json.dumps(
            {
                "quotes": [None, "真话片段"],
                "needs": [None, "核心痛点"],
                "hypotheses": [None],
                "recommendation": {"decision": "继续", "reason": "有明确代价"},
            },
            ensure_ascii=False,
        )
        parsed, err = parse_notes_json(with_nulls)
        self.assertIsNone(err)
        assert parsed is not None
        md, verified, rejected = render_notes_markdown(parsed, ["这里包含真话片段和None字样"], 4)
        self.assertEqual(verified, ["真话片段"])
        self.assertEqual(rejected, [])
        self.assertNotIn("[归纳] None", md)

        # Dict elements inside quotes must be rejected by schema validation
        with_dict = json.dumps(
            {
                "quotes": [{"text": "真话"}],
                "needs": [],
                "hypotheses": [],
                "recommendation": {"decision": "继续", "reason": "有明确代价"},
            },
            ensure_ascii=False,
        )
        parsed2, err2 = parse_notes_json(with_dict)
        self.assertIsNone(parsed2)
        self.assertIn("字符串", err2 or "")

    def test_round4_prompt_handles_period_end_and_multiline_paste_rescue(self) -> None:
        calls: List[Any] = []

        class _Client:
            def chat_completion(
                self,
                messages: List[Dict[str, str]],
                temperature: float = 0.4,
                response_format: Any = None,
            ) -> ChatResult:
                calls.append((messages, response_format))
                if response_format is not None:
                    return ChatResult(
                        content=json.dumps(
                            {
                                "quotes": ["粘贴的第二行补充内容"],
                                "needs": ["保留多行录入"],
                                "hypotheses": ["待验证"],
                                "recommendation": {"decision": "继续", "reason": "验证多行追加成功"},
                            },
                            ensure_ascii=False,
                        ),
                        returned_model="fake-model-v1",
                    )
                return ChatResult(content="最近一次是怎么处理的？", returned_model="fake-model-v1")

        config = LLMConfig(base_url="https://api.deepseek.com", model="deepseek-flash", api_key="k")
        # After 4th answer, simulate accidental 2nd pasted line -> confirm '补充' -> then type '结束。' with period!
        inputs = iter(
            [
                "小微商户工具",
                "4",
                "第一轮回答",
                "第二轮回答",
                "第三轮回答",
                "第四轮第一行",
                "粘贴的第二行补充内容",
                "补充",
                "结束。",
            ]
        )
        outputs: List[str] = []
        with tempfile.TemporaryDirectory() as tmpdir:
            saved_path = run_interview(
                client=_Client(),  # type: ignore[arg-type]
                config=config,
                input_fn=lambda _: next(inputs),
                output_fn=outputs.append,
                sessions_dir=Path(tmpdir),
            )
            self.assertIsNotNone(saved_path)
            assert saved_path is not None
            archived = saved_path.read_text(encoding="utf-8")
            # No wasted 5th question call: 4 questions + 1 notes = 5 calls
            self.assertEqual(len(calls), 5)
            # Verify '小微商户' opening instructs single-question-mark sentence
            self.assertIn("单问号", calls[0][0][0]["content"])
            # Verify pasted 2nd line was rescued into round 4 answer and verified as verbatim quote!
            self.assertIn("粘贴的第二行补充内容", archived)
            self.assertIn("「粘贴的第二行补充内容」", archived)
            self.assertIn("完成 4 轮后由操作者输入「结束。」结束", archived)


if __name__ == "__main__":
    unittest.main()
