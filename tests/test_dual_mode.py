"""Tests for general mode, guardrail telemetry, red-team, and the hypothesis board."""

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

from aggregate import (  # noqa: E402
    build_board,
    extract_session_json,
    has_negation,
    load_session_file,
    load_sessions,
    parse_legacy_markdown,
    render_board_markdown,
    run_aggregate,
    write_board,
)
from app import main as app_main  # noqa: E402
from app import run_interview  # noqa: E402
from guardrails import GuardrailStats, classify_reason  # noqa: E402
from llm_client import ChatResult, ConfigError, LLMConfig  # noqa: E402
from modes import (  # noqa: E402
    DALI_MODE,
    GENERAL_MODE,
    build_custom_persona,
    get_mode,
    resolve_persona,
)
from redteam import (  # noqa: E402
    load_redteam_settings,
    parse_redteam_json,
    run_redteam,
    verify_redteam_output,
)


def _notes_json(quotes: List[str], needs: List[str], hypotheses: List[str], decision: str, reason: str) -> str:
    return json.dumps(
        {
            "quotes": quotes,
            "needs": needs,
            "hypotheses": hypotheses,
            "recommendation": {"decision": decision, "reason": reason},
        },
        ensure_ascii=False,
    )


class TestModes(unittest.TestCase):
    def test_default_mode_is_dali_with_four_local_personas(self) -> None:
        mode = get_mode(None)
        self.assertEqual(mode.key, "dali")
        self.assertEqual(mode.persona_labels, ["数字游民", "旅居者", "当地居民", "小微商户"])
        self.assertFalse(mode.allow_custom_persona)
        self.assertIsNone(resolve_persona(DALI_MODE, "硬件买单方"))

    def test_general_mode_presets_and_custom_persona(self) -> None:
        mode = get_mode("general")
        self.assertEqual(mode.key, "general")
        self.assertEqual(
            mode.persona_labels,
            ["硬件买单方", "B2B 老板", "独立开发者", "普通消费者"],
        )
        self.assertTrue(mode.allow_custom_persona)
        preset = resolve_persona(GENERAL_MODE, "1")
        self.assertIsNotNone(preset)
        assert preset is not None
        self.assertEqual(preset.label, "硬件买单方")
        custom = resolve_persona(GENERAL_MODE, "做跨境电商的运营负责人")
        self.assertIsNotNone(custom)
        assert custom is not None
        self.assertTrue(custom.custom)
        self.assertIn("做跨境电商的运营负责人", custom.opening_instruction)
        with self.assertRaises(ValueError):
            build_custom_persona("  ")
        with self.assertRaises(ValueError):
            get_mode("unknown")
        braced = resolve_persona(GENERAL_MODE, "仓库主管{夜班}")
        self.assertIsNotNone(braced)
        assert braced is not None
        self.assertIn("仓库主管{夜班}", braced.opening_instruction)
        self.assertIsNone(resolve_persona(GENERAL_MODE, "5"))
        self.assertIsNone(resolve_persona(GENERAL_MODE, "0"))


class TestGuardrailTelemetry(unittest.TestCase):
    def test_classify_reason_and_roundtrip(self) -> None:
        self.assertEqual(classify_reason("一次只能问一个问题（检测到 2 个问号）"), "multi_question")
        self.assertEqual(classify_reason("未包含对最近一次经历、具体做法或时间/金钱代价的追问"), "not_specific")
        stats = GuardrailStats()
        stats.record_question_pass()
        stats.record_question_catch(
            1,
            "你觉得这个产品好用吗？",
            ["未包含对最近一次经历、具体做法或时间/金钱代价的追问"],
            after="最近一次遇到这个问题是怎么处理的？",
            recovered=True,
        )
        stats.record_quote_verification(["真话"], ["假句子"])
        payload = stats.to_dict()
        restored = GuardrailStats.from_dict(payload)
        self.assertEqual(restored.question_retries, 1)
        self.assertEqual(restored.quotes_rejected, 1)
        self.assertEqual(restored.total_catches, 2)
        self.assertIn("确定性护栏累计拦截", restored.render_markdown())


class TestGeneralModeInterview(unittest.TestCase):
    def test_general_mode_custom_persona_and_json_sidecar(self) -> None:
        class _Client:
            def __init__(self) -> None:
                self.system_prompt = ""

            def chat_completion(
                self,
                messages: List[Dict[str, str]],
                temperature: float = 0.4,
                response_format: Any = None,
            ) -> ChatResult:
                if not self.system_prompt:
                    self.system_prompt = messages[0]["content"]
                if response_format is not None:
                    return ChatResult(
                        content=_notes_json(
                            ["上个月月底盘点打印了八十多页纸质表"],
                            ["减少纸质盘点转录"],
                            ["财务是否放行仍未验证"],
                            "继续",
                            "受访者为纸质盘点付出了两天人力。",
                        ),
                        returned_model="fake-general",
                    )
                return ChatResult(
                    content="最近一次为仓库盘点掏钱是什么时候、当时具体怎么决定的？",
                    returned_model="fake-general",
                )

        client = _Client()
        config = LLMConfig(base_url="https://api.deepseek.com", model="deepseek-flash", api_key="k")
        inputs = iter(
            [
                "做一台仓储盘点终端",
                "仓库夜班主管",
                "上个月月底盘点打印了八十多页纸质表",
                "结束",
            ]
        )
        outputs: List[str] = []
        with tempfile.TemporaryDirectory() as tmpdir:
            saved = run_interview(
                client=client,  # type: ignore[arg-type]
                config=config,
                input_fn=lambda _: next(inputs),
                output_fn=outputs.append,
                sessions_dir=Path(tmpdir),
                now_fn=lambda: datetime(2026, 12, 18, 10, 0, 0, tzinfo=timezone(timedelta(hours=8))),
                mode=GENERAL_MODE,
            )
            self.assertIsNotNone(saved)
            assert saved is not None
            archived = saved.read_text(encoding="utf-8")
            sidecar = saved.with_suffix(".json")
            self.assertTrue(sidecar.is_file())
            record = json.loads(sidecar.read_text(encoding="utf-8"))

        joined = "\n".join(outputs)
        self.assertIn("HackFlows 通用版", joined)
        self.assertIn("已使用自定义画像：仓库夜班主管", joined)
        self.assertIn("没有地域限定", client.system_prompt)
        self.assertNotIn("AI × 大理", client.system_prompt)
        self.assertIn("访谈模式**：HackFlows 通用版", archived)
        self.assertIn("护栏统计", archived)
        self.assertEqual(record["mode"], "general")
        self.assertEqual(record["persona"], "仓库夜班主管")
        self.assertEqual(record["persona_source"], "custom")
        self.assertEqual(record["notes"]["quotes"], ["上个月月底盘点打印了八十多页纸质表"])
        self.assertGreaterEqual(record["guardrails"]["question_checks"], 1)
        embedded = extract_session_json(archived)
        self.assertIsNotNone(embedded)
        assert embedded is not None
        self.assertEqual(embedded["session_id"], record["session_id"])

    def test_dali_mode_still_rejects_unknown_persona_name_as_custom(self) -> None:
        self.assertIsNone(resolve_persona(DALI_MODE, "仓库夜班主管"))


class TestRedTeam(unittest.TestCase):
    def test_redteam_falls_back_to_llm_env_when_unset(self) -> None:
        keys = (
            "LLM_BASE_URL",
            "LLM_MODEL",
            "LLM_API_KEY",
            "REDTEAM_BASE_URL",
            "REDTEAM_MODEL",
            "REDTEAM_API_KEY",
        )
        old = {k: os.environ.get(k) for k in keys}
        try:
            for key in keys:
                os.environ.pop(key, None)
            os.environ["LLM_BASE_URL"] = "https://api.deepseek.com"
            os.environ["LLM_MODEL"] = "deepseek-flash"
            os.environ["LLM_API_KEY"] = "primary-secret"
            settings = load_redteam_settings(
                LLMConfig(
                    base_url="https://api.deepseek.com",
                    model="deepseek-flash",
                    api_key="primary-secret",
                )
            )
            self.assertEqual(settings.config.base_url, "https://api.deepseek.com")
            self.assertEqual(settings.config.model, "deepseek-flash")
            self.assertEqual(settings.config.api_key, "primary-secret")
            self.assertIn("回退", settings.sources["model"])
            self.assertFalse(settings.is_distinct_model)

            os.environ["REDTEAM_API_KEY"] = "your_redteam_api_key_here"
            placeholder = load_redteam_settings(
                LLMConfig(
                    base_url="https://api.deepseek.com",
                    model="deepseek-flash",
                    api_key="primary-secret",
                )
            )
            self.assertEqual(placeholder.config.api_key, "primary-secret")
            self.assertIn("回退", placeholder.sources["api_key"])
        finally:
            for key, value in old.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

    def test_redteam_prefers_redteam_env(self) -> None:
        keys = ("REDTEAM_BASE_URL", "REDTEAM_MODEL", "REDTEAM_API_KEY")
        old = {k: os.environ.get(k) for k in keys}
        try:
            os.environ["REDTEAM_BASE_URL"] = "https://api.openai-next.com/v1"
            os.environ["REDTEAM_MODEL"] = "gpt-6.3-astra"
            os.environ["REDTEAM_API_KEY"] = "redteam-secret"
            settings = load_redteam_settings(
                LLMConfig(
                    base_url="https://api.deepseek.com",
                    model="deepseek-flash",
                    api_key="primary-secret",
                )
            )
            self.assertEqual(settings.config.model, "gpt-6.3-astra")
            self.assertEqual(settings.config.base_url, "https://api.openai-next.com/v1")
            self.assertTrue(settings.is_distinct_model)
            self.assertNotIn("redteam-secret", settings.describe())
        finally:
            for key, value in old.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

    def test_parse_and_verify_redteam_output_strips_fabricated_quotes(self) -> None:
        raw = json.dumps(
            {
                "leading_questions": [
                    {
                        "round": 1,
                        "question": "如果有这个终端你们会不会马上买？",
                        "issue": "索取未来承诺",
                        "rewrite": "上次你们为盘点工具实际花过钱是什么时候？",
                    },
                    {
                        "round": 9,
                        "question": "这是红队编造的提问",
                        "issue": "不存在",
                        "rewrite": "最近一次是怎么处理的？",
                    },
                ],
                "survivorship_bias": [
                    {"risk": "只问到了还在用纸质表的仓库", "missing_voice": "已上 WMS 的仓库", "why": "会高估硬件必要性"}
                ],
                "fatal_assumptions": [
                    {
                        "rank": 1,
                        "assumption": "财务会批准采购",
                        "why_fatal": "签字的人可能不是受访者",
                        "evidence_quotes": [
                            "财务让我先别买新设备",
                            "客户明确表示下周就会下单",
                        ],
                        "falsification_test": {
                            "action": "同时约仓储主管和财务，只问上次谁签字",
                            "kill_criteria": "财务明确表示今年没有设备预算",
                            "cost": "0 元",
                            "time": "30 分钟",
                        },
                    }
                ],
                "verdict": {"decision": "修改", "reason": "应先验证买单人。"},
            },
            ensure_ascii=False,
        )
        parsed, err = parse_redteam_json(raw)
        self.assertIsNone(err)
        assert parsed is not None
        audit = verify_redteam_output(
            parsed,
            ["上个月月底盘点，财务让我先别买新设备。"],
            ["如果有这个终端你们会不会马上买？"],
        )
        self.assertEqual(audit["fatal_assumptions"][0]["evidence_quotes"], ["财务让我先别买新设备"])
        self.assertEqual(audit["fatal_assumptions"][0]["unverified_quotes"], ["客户明确表示下周就会下单"])
        self.assertTrue(audit["leading_questions"][0]["verified_in_transcript"])
        self.assertFalse(audit["leading_questions"][1]["verified_in_transcript"])

        invented = verify_redteam_output(
            {
                "leading_questions": [
                    {
                        "question": "补充一句：如果有这个终端你们会不会马上买？然后再问预算",
                        "issue": "编造",
                        "rewrite": "最近一次是怎么处理的？",
                    }
                ],
                "survivorship_bias": [],
                "fatal_assumptions": parsed["fatal_assumptions"],
                "verdict": parsed["verdict"],
            },
            ["上个月月底盘点，财务让我先别买新设备。"],
            ["如果有这个终端你们会不会马上买？"],
        )
        self.assertFalse(invented["leading_questions"][0]["verified_in_transcript"])

        parsed_bad, err_bad = parse_redteam_json(
            json.dumps(
                {
                    "leading_questions": 5,
                    "survivorship_bias": "not-a-list",
                    "fatal_assumptions": parsed["fatal_assumptions"],
                    "verdict": parsed["verdict"],
                },
                ensure_ascii=False,
            )
        )
        self.assertIsNone(err_bad)
        assert parsed_bad is not None
        self.assertEqual(parsed_bad["leading_questions"], [])
        self.assertEqual(parsed_bad["survivorship_bias"], [])

    def test_run_redteam_with_mock_client_records_stats(self) -> None:
        class _Client:
            def chat_completion(
                self,
                messages: List[Dict[str, str]],
                temperature: float = 0.4,
                response_format: Any = None,
            ) -> ChatResult:
                self.last_system = messages[0]["content"]
                return ChatResult(
                    content=json.dumps(
                        {
                            "leading_questions": [],
                            "survivorship_bias": [],
                            "fatal_assumptions": [
                                {
                                    "assumption": "财务会批准采购",
                                    "why_fatal": "签字人可能不是受访者",
                                    "evidence_quotes": ["财务让我先别买新设备"],
                                    "falsification_test": {
                                        "action": "约财务问上次谁签字",
                                        "kill_criteria": "没有设备预算",
                                        "cost": "0",
                                        "time": "30 分钟",
                                    },
                                }
                            ],
                            "verdict": {"decision": "修改", "reason": "先验证买单人。"},
                        },
                        ensure_ascii=False,
                    ),
                    returned_model="mock-redteam",
                )

        settings = load_redteam_settings(
            LLMConfig(base_url="https://api.deepseek.com", model="deepseek-flash", api_key="k")
        )
        stats = GuardrailStats()
        logs: List[str] = []
        client = _Client()
        audit = run_redteam(
            client=client,  # type: ignore[arg-type]
            settings=settings,
            idea="盘点终端",
            mode_label="HackFlows 通用版",
            persona="硬件买单方",
            transcript=[("最近一次盘点是怎么处理的？", "财务让我先别买新设备。")],
            notes_markdown="### 原话\n- 「财务让我先别买新设备。」",
            stats=stats,
            hook_logs=logs,
            prompt_text="红队提示词",
        )
        self.assertEqual(audit["status"], "ok")
        self.assertIn("Top 3 致命未验证假设", audit["markdown"])
        self.assertEqual(stats.redteam_quotes_verified, 1)
        self.assertTrue(any("红队原话校验完成" in item for item in logs))
        self.assertEqual(client.last_system, "红队提示词")

    def test_redteam_missing_config_raises_without_leaking(self) -> None:
        keys = (
            "LLM_BASE_URL",
            "LLM_MODEL",
            "LLM_API_KEY",
            "REDTEAM_BASE_URL",
            "REDTEAM_MODEL",
            "REDTEAM_API_KEY",
        )
        old = {k: os.environ.pop(k, None) for k in keys}
        try:
            with self.assertRaises(ConfigError) as ctx:
                load_redteam_settings(None)
            self.assertIn("REDTEAM_API_KEY", str(ctx.exception))
        finally:
            for key, value in old.items():
                if value is not None:
                    os.environ[key] = value


class TestAggregateBoard(unittest.TestCase):
    def _write_session(self, directory: Path, session_id: str, payload: Dict[str, Any]) -> Path:
        path = directory / f"{session_id}.json"
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    def test_board_counts_quotes_classifies_hypotheses_and_sums_guardrails(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            self._write_session(
                root,
                "s1",
                {
                    "session_id": "s1",
                    "mode": "general",
                    "idea": "盘点终端",
                    "persona": "硬件买单方",
                    "rounds_completed": 4,
                    "notes": {
                        "quotes": [
                            "晚上把纸质表敲进 Excel，三个人加班到十一点",
                            "财务让我先别买新设备",
                        ],
                        "needs": ["[归纳] 需要减少纸质盘点到 Excel 的人工转录和差错"],
                        "hypotheses": ["仓储主管愿意为离线盘点终端支付硬件费用"],
                        "recommendation": {"decision": "继续", "reason": "有加班代价"},
                    },
                    "guardrails": {
                        "question_checks": 4,
                        "question_retries": 1,
                        "quotes_verified": 2,
                        "quotes_rejected": 1,
                        "rejected_quotes": ["客户明确表示下周就会下单"],
                        "question_catches": [
                            {
                                "round": 1,
                                "before": "你们会不会马上采购？",
                                "reasons": ["未包含对最近一次经历、具体做法或时间/金钱代价的追问"],
                                "after": "最近一次掏钱是什么时候？",
                                "recovered": True,
                            }
                        ],
                    },
                },
            )
            self._write_session(
                root,
                "s2",
                {
                    "session_id": "s2",
                    "mode": "general",
                    "idea": "盘点终端",
                    "persona": "B2B 老板",
                    "rounds_completed": 4,
                    "notes": {
                        "quotes": [
                            "仓库现场还是先写纸，晚上再补录",
                            "财务说先把已经买的进销存用起来，别再添硬件",
                        ],
                        "needs": ["[归纳] 需要减少纸质盘点到 Excel 的人工转录和差错"],
                        "hypotheses": [
                            "仓储主管愿意为离线盘点终端支付硬件费用",
                            "真正卡住采购的是财务，而不是现场有没有扫码动作",
                        ],
                        "recommendation": {"decision": "修改", "reason": "财务不放行"},
                    },
                    "guardrails": {
                        "question_checks": 4,
                        "question_retries": 1,
                        "quotes_verified": 2,
                        "quotes_rejected": 0,
                    },
                    "redteam": {"verdict": {"decision": "修改", "reason": "先验证买单人"}},
                },
            )
            records, skipped = load_sessions([str(root)])
            self.assertEqual(skipped, [])
            self.assertEqual(len(records), 2)
            board = build_board(records, generated_at="2026-12-19T00:00:00+08:00")
            self.assertEqual(board["coverage"]["sessions"], 2)
            self.assertTrue(board["pain_points"])
            self.assertGreaterEqual(board["pain_points"][0]["sessions"], 2)
            self.assertGreaterEqual(board["guardrails"]["total_catches"], 3)
            self.assertEqual(board["evidence_summary"]["decision"], "修改")
            markdown = render_board_markdown(board)
            self.assertIn("跨访谈证据与假设看板", markdown)
            self.assertIn("Continue / Pivot / Drop", markdown)
            written = write_board(board, root)
            self.assertEqual({p.name for p in written}, {"board.md", "board.json"})

    def test_legacy_markdown_and_cli_aggregate(self) -> None:
        sample = (PROJECT_DIR / "samples" / "dali-run.md").read_text(encoding="utf-8")
        record = parse_legacy_markdown(sample, "dali-run")
        self.assertEqual(record["persona"], "数字游民")
        self.assertEqual(record["mode"], "dali")
        self.assertGreaterEqual(len(record["notes"]["quotes"]), 3)
        loaded = load_session_file(PROJECT_DIR / "samples" / "dali-run.md")
        self.assertIsNotNone(loaded)
        general = parse_legacy_markdown(
            (PROJECT_DIR / "samples" / "general-run.md").read_text(encoding="utf-8"),
            "general-run",
        )
        self.assertEqual(general["mode"], "general")
        self.assertEqual(general["persona"], "硬件买单方")
        self.assertEqual((general.get("redteam") or {}).get("verdict", {}).get("decision"), "修改")

        with tempfile.TemporaryDirectory() as tmpdir:
            out = Path(tmpdir)
            code = run_aggregate(
                [str(PROJECT_DIR / "samples"), "--out", str(out), "--quiet"],
                output_fn=lambda _: None,
            )
            self.assertEqual(code, 0)
            self.assertTrue((out / "board.md").is_file())
            self.assertTrue((out / "board.json").is_file())
            board = json.loads((out / "board.json").read_text(encoding="utf-8"))
            self.assertGreaterEqual(board["coverage"]["sessions"], 2)

        code = app_main(["--list-modes"])
        self.assertEqual(code, 0)

    def test_json_sidecar_preferred_over_markdown_pair(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "pair.md").write_text("# 访谈记录与纪要\n\n## 基本信息\n- **访谈对象类型**：数字游民\n", encoding="utf-8")
            (root / "pair.json").write_text(
                json.dumps(
                    {
                        "session_id": "pair",
                        "mode": "dali",
                        "persona": "数字游民",
                        "transcript": [{"round": 1, "question": "最近一次是怎么处理的？", "answer": "我找了三天"}],
                        "notes": {
                            "quotes": ["我找了三天"],
                            "needs": ["[归纳] 缩短找房时间"],
                            "hypotheses": ["找房耗时普遍"],
                            "recommendation": {"decision": "继续", "reason": "有时间代价"},
                        },
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            records, _ = load_sessions([str(root)])
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["notes"]["quotes"], ["我找了三天"])

    def test_negation_ignores_interrogative_youmeiyou(self) -> None:
        self.assertFalse(has_negation("现场有没有扫码动作"))
        self.assertTrue(has_negation("仓库没有扫码枪"))

    def test_missing_decisions_do_not_default_to_continue(self) -> None:
        board = build_board(
            [
                {
                    "session_id": "broken",
                    "mode": "general",
                    "persona": "硬件买单方",
                    "rounds_completed": 1,
                    "notes": {
                        "quotes": [],
                        "needs": [],
                        "hypotheses": [],
                        "recommendation": {"decision": "", "reason": ""},
                    },
                }
            ]
        )
        self.assertEqual(board["evidence_summary"]["decision"], "数据不足")

    def test_mixed_modes_are_not_combined_into_one_verdict(self) -> None:
        records = [
            {
                "session_id": "dali-1",
                "mode": "dali",
                "persona": "数字游民",
                "rounds_completed": 4,
                "notes": {
                    "quotes": ["押金被扣了四百块"],
                    "needs": ["[归纳] 需要提前识别短租是否安静"],
                    "hypotheses": ["数字游民愿意为安静度付费"],
                    "recommendation": {"decision": "继续", "reason": "有押金损失"},
                },
            },
            {
                "session_id": "general-1",
                "mode": "general",
                "persona": "硬件买单方",
                "rounds_completed": 4,
                "notes": {
                    "quotes": ["财务让我先别买新设备"],
                    "needs": ["[归纳] 需要先验证财务是否放行"],
                    "hypotheses": ["财务会批准采购"],
                    "recommendation": {"decision": "修改", "reason": "买单人未验证"},
                },
            },
        ]
        board = build_board(records)
        self.assertTrue(board["mixed_modes"])
        self.assertEqual(board["evidence_summary"]["decision"], "分模式查看")
        self.assertEqual(board["by_mode"]["dali"]["evidence_summary"]["decision"], "继续")
        self.assertEqual(board["by_mode"]["general"]["evidence_summary"]["decision"], "修改")
        markdown = render_board_markdown(board)
        self.assertIn("分模式痛点与假设", markdown)
        filtered = build_board(records, mode_filter="general")
        self.assertFalse(filtered["mixed_modes"])
        self.assertEqual(filtered["coverage"]["sessions"], 1)
        self.assertEqual(filtered["evidence_summary"]["decision"], "修改")


class TestInterviewRedteamFlag(unittest.TestCase):
    def test_enable_redteam_appends_audit_to_archive(self) -> None:
        class _Primary:
            def chat_completion(
                self,
                messages: List[Dict[str, str]],
                temperature: float = 0.4,
                response_format: Any = None,
            ) -> ChatResult:
                if response_format is not None:
                    return ChatResult(
                        content=_notes_json(
                            ["财务让我先别买新设备"],
                            ["先验证买单人"],
                            ["财务是否放行"],
                            "修改",
                            "签字人可能不是受访者。",
                        ),
                        returned_model="primary",
                    )
                return ChatResult(content="最近一次盘点是怎么处理的？", returned_model="primary")

        class _Redteam:
            def chat_completion(
                self,
                messages: List[Dict[str, str]],
                temperature: float = 0.4,
                response_format: Any = None,
            ) -> ChatResult:
                return ChatResult(
                    content=json.dumps(
                        {
                            "leading_questions": [],
                            "survivorship_bias": [],
                            "fatal_assumptions": [
                                {
                                    "assumption": "财务会批准采购",
                                    "why_fatal": "签字人可能不是受访者",
                                    "evidence_quotes": ["财务让我先别买新设备", "编造的支撑句"],
                                    "falsification_test": {
                                        "action": "约财务问上次谁签字",
                                        "kill_criteria": "没有设备预算",
                                        "cost": "0",
                                        "time": "30 分钟",
                                    },
                                }
                            ],
                            "verdict": {"decision": "修改", "reason": "先验证买单人。"},
                        },
                        ensure_ascii=False,
                    ),
                    returned_model="mock-redteam",
                )

        keys = ("REDTEAM_BASE_URL", "REDTEAM_MODEL", "REDTEAM_API_KEY")
        old = {k: os.environ.get(k) for k in keys}
        try:
            os.environ["REDTEAM_BASE_URL"] = "https://api.openai-next.com/v1"
            os.environ["REDTEAM_MODEL"] = "gpt-6.3-astra"
            os.environ["REDTEAM_API_KEY"] = "redteam-secret"
            config = LLMConfig(base_url="https://api.deepseek.com", model="deepseek-flash", api_key="k")
            inputs = iter(["盘点终端", "硬件买单方", "财务让我先别买新设备", "结束"])
            outputs: List[str] = []
            with tempfile.TemporaryDirectory() as tmpdir:
                saved = run_interview(
                    client=_Primary(),  # type: ignore[arg-type]
                    config=config,
                    input_fn=lambda _: next(inputs),
                    output_fn=outputs.append,
                    sessions_dir=Path(tmpdir),
                    mode=GENERAL_MODE,
                    enable_redteam=True,
                    redteam_client=_Redteam(),  # type: ignore[arg-type]
                )
                self.assertIsNotNone(saved)
                assert saved is not None
                archived = saved.read_text(encoding="utf-8")
                record = json.loads(saved.with_suffix(".json").read_text(encoding="utf-8"))
            self.assertIn("红队复核", archived)
            self.assertIn("财务会批准采购", archived)
            self.assertIn("编造的支撑句", archived)
            self.assertEqual(record["redteam"]["verdict"]["decision"], "修改")
            self.assertEqual(record["guardrails"]["redteam_quotes_rejected"], 1)
            self.assertNotIn("redteam-secret", archived)
        finally:
            for key, value in old.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

    def test_redteam_crash_still_archives_finished_interview(self) -> None:
        class _Primary:
            def chat_completion(
                self,
                messages: List[Dict[str, str]],
                temperature: float = 0.4,
                response_format: Any = None,
            ) -> ChatResult:
                if response_format is not None:
                    return ChatResult(
                        content=_notes_json(
                            ["财务让我先别买新设备"],
                            ["先验证买单人"],
                            ["财务是否放行"],
                            "修改",
                            "签字人可能不是受访者。",
                        ),
                        returned_model="primary",
                    )
                return ChatResult(content="最近一次盘点是怎么处理的？", returned_model="primary")

        class _Boom:
            def chat_completion(
                self,
                messages: List[Dict[str, str]],
                temperature: float = 0.4,
                response_format: Any = None,
            ) -> ChatResult:
                raise RuntimeError("红队客户端意外崩溃")

        keys = ("REDTEAM_BASE_URL", "REDTEAM_MODEL", "REDTEAM_API_KEY")
        old = {k: os.environ.get(k) for k in keys}
        try:
            os.environ["REDTEAM_BASE_URL"] = "https://api.openai-next.com/v1"
            os.environ["REDTEAM_MODEL"] = "gpt-6.3-astra"
            os.environ["REDTEAM_API_KEY"] = "redteam-secret"
            config = LLMConfig(base_url="https://api.deepseek.com", model="deepseek-flash", api_key="k")
            inputs = iter(["盘点终端", "硬件买单方", "财务让我先别买新设备", "结束"])
            outputs: List[str] = []
            with tempfile.TemporaryDirectory() as tmpdir:
                saved = run_interview(
                    client=_Primary(),  # type: ignore[arg-type]
                    config=config,
                    input_fn=lambda _: next(inputs),
                    output_fn=outputs.append,
                    sessions_dir=Path(tmpdir),
                    mode=GENERAL_MODE,
                    enable_redteam=True,
                    redteam_client=_Boom(),  # type: ignore[arg-type]
                )
                self.assertIsNotNone(saved)
                assert saved is not None
                archived = saved.read_text(encoding="utf-8")
            self.assertIn("财务让我先别买新设备", archived)
            self.assertIn("红队复核", archived)
            self.assertTrue(any("红队复核" in line for line in outputs))
        finally:
            for key, value in old.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


if __name__ == "__main__":
    unittest.main()
