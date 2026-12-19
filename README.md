# 先问再做

[English README](./README.en.md)

面向两场截止于 **2026-12-20 00:00（UTC+8）** 的作品：

1. **码力全开 AI 加速营 · 大理站决赛**（默认 `--mode dali`）
2. **HackFlows S1 · 青岛 Gallery**（`--mode general`，纯软件 Design Thinking / Mom Test 访谈员）

> 创作者点子很多，但前期调研仍然重要。先问真实的人，再决定做不做。

先问再做是一个命令行里的 AI 访谈员，并附带可部署到 Qoder Site 的静态网页。使用者先写下要验证的想法，再选择访谈对象。AI 按场景开场，追问最近一次具体经历、现有做法，以及时间或金钱上的代价。访谈结束后，服务把对话整理成四栏纪要：对方的原话、从原话归纳出的需求、仍待验证的假设，以及这个想法该继续、修改还是放下。

## 双模式

| 模式 | 命令 | 对象 |
| --- | --- | --- |
| 大理站决赛版（默认） | `python3 app.py` 或 `python3 app.py --mode dali` | 数字游民 / 旅居者 / 当地居民 / 小微商户 |
| HackFlows 通用版 | `python3 app.py --mode general` | 硬件买单方 / B2B 老板 / 独立开发者 / 普通消费者，或自定义画像 |

通用版示例：

```bash
python3 app.py --mode general --persona 硬件买单方
python3 app.py --mode general --persona "做跨境电商的运营负责人"
```

## 文档

- [HackFlows 通用版说明](docs/hackflows-submission.md)
- [项目说明](docs/submission.md)
- [AI 技术说明](docs/ai-tech.md)
- [本次新增成果](docs/new-work.md)
- [Demo 分镜](docs/video-script.md)
- [大理数字游民样例](samples/dali-run.md)
- [HackFlows 硬件买单方样例](samples/general-run.md)
- [网页预览与 Qoder Site 部署](web/README.md)
- [海报](docs/poster.png)

`samples/` 里的受访者回答是样例扮演，不是真实访谈。

## 当前默认模型

- 默认模型：DeepSeek Flash（`LLM_MODEL=deepseek-flash`，接口 `https://api.deepseek.com`）。
- 接口：OpenAI 兼容的 Chat Completions，只用 Python 标准库 `urllib`，无第三方依赖，需要 Python 3.9+。
- 切换模型：改 `LLM_BASE_URL`、`LLM_MODEL`、`LLM_API_KEY` 即可。
- 红队第二模型：`REDTEAM_BASE_URL`、`REDTEAM_MODEL`、`REDTEAM_API_KEY`。未配置时按字段回退到 `LLM_*`。建议使用 `https://api.openai-next.com/v1` 上的 `gpt-6.3-astra` 或 `claude-opus-5-5`。

## 隐私

访谈内容会发送到所配置的模型服务。启动时会提示操作者：先告知受访者「对话会经过 AI 服务整理」。

不要把 API 密钥、`.env`、受访者真实姓名或联系方式放进仓库。`.env`、`sessions/*.md` 和 `sessions/*.json` 已被忽略。

## 快速开始

```bash
cp .env.example .env
```

编辑 `.env`，填入自己的密钥后启动：

```bash
python3 app.py
python3 app.py --mode general
python3 app.py --mode general --redteam
```

多场访谈之后生成跨访谈看板：

```bash
python3 aggregate.py sessions/ --out sessions/
python3 app.py --aggregate sessions/ --out sessions/
```

对已有存档单独做红队复核：

```bash
python3 redteam.py sessions/某场存档.json
```

网页预览：

```bash
python3 -m http.server 8080 --directory web
```

切换到本机 Ollama 或其他兼容服务时，只改环境变量：

```bash
LLM_BASE_URL=http://localhost:11434/v1 LLM_MODEL=qwen2.5:7b LLM_API_KEY=ollama LLM_THINKING= python3 app.py
```

## 测试

本地 Mock，不消耗 API 额度：

```bash
python3 -m unittest discover -s tests -v
```

## 目录

- `app.py`：命令行入口。支持 `--mode`、`--persona`、`--redteam`、`--aggregate`。
- `modes.py`：大理 / HackFlows 双模式与受访者画像。
- `llm_client.py`：零依赖的 OpenAI 兼容客户端。
- `prompts/interviewer.md`：访谈员提示词。
- `prompts/notes.md`：四栏纪要提示词。
- `prompts/redteam.md`：红队复核提示词。
- `hooks/check_question.py`：检查是否一次只问一个问题，以及是否追问具体经历。
- `hooks/check_quotes.py`：核对纪要里的原话是否真的出现在受访者回答中。
- `guardrails.py`：把护栏拦截写成可汇总的结构化统计。
- `redteam.py`：第二模型对抗复核，并对红队引用再做原话校验。
- `aggregate.py`：读取多份 JSON/Markdown 存档，生成 `board.md` / `board.json`。
- `web/`：Qoder Site 可用的零构建静态前端。
- `sessions/`：访谈存档目录。其中的 Markdown / JSON 不会提交。
- `samples/`：样例跑通记录（样例扮演）。
- `docs/`：提交说明、技术说明、海报和分镜。
