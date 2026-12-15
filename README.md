# 先问再做

[English README](./README.en.md)

面向「码力全开 AI 加速营——造物码拉松·大理站」的个人参赛作品。赛道：**AI × 大理 · 方向三「AI 重新生活于大理」**。

> 创作者点子很多，但前期调研仍然重要。先问真实的人，再决定做不做。

先问再做是一个命令行里的 AI 访谈员。使用者先写下要验证的想法，并选择访谈对象：数字游民、旅居者、当地居民或小微商户。AI 按场景开场，追问最近一次具体经历、现有做法，以及时间或金钱上的代价，而不是只收集态度。访谈结束后，服务把对话整理成四栏纪要：对方的原话、从原话归纳出的需求、仍待验证的假设，以及这个想法该继续、修改还是放下。它不替代人做判断，只把前期调研做得更快、更可复查。

## 文档

- [项目说明](docs/submission.md)
- [AI 技术说明](docs/ai-tech.md)
- [本次新增成果](docs/new-work.md)
- [Demo 分镜](docs/video-script.md)
- [大理数字游民样例](samples/dali-run.md)
- [海报](docs/poster.png)

`samples/dali-run.md` 里的受访者回答是样例扮演，不是真实访谈。截至 2026-12-15，真实用户访谈和 2–3 分钟 Demo 视频尚未完成。

## 当前默认模型

- 默认模型：DeepSeek Flash（`LLM_MODEL=deepseek-flash`，接口 `https://api.deepseek.com`）。2026-12-14 实测接口返回的 `response.model` 为 `deepseek-flash`。
- 接口：OpenAI 兼容的 Chat Completions，只用 Python 标准库 `urllib`，无第三方依赖，需要 Python 3.9+。
- 切换模型：改 `LLM_BASE_URL`、`LLM_MODEL`、`LLM_API_KEY` 即可，不用改代码。

## 隐私

访谈内容会发送到所配置的模型服务，用来生成追问和纪要。启动时会提示操作者：先告知受访者「对话会经过 AI 服务整理」。

不要把 API 密钥、`.env`、受访者真实姓名或联系方式放进仓库。`.env` 和 `sessions/*.md` 已被忽略。

## 快速开始

```bash
cp .env.example .env
```

编辑 `.env`，填入自己的密钥：

```bash
export LLM_BASE_URL=https://api.deepseek.com
export LLM_MODEL=deepseek-flash
export LLM_API_KEY="你的_DeepSeek_API_Key"
export LLM_THINKING=disabled
```

启动访谈：

```bash
python3 app.py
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

- `app.py`：命令行入口。输入想法，选择对象，进行 4–6 轮追问，生成四栏纪要并自动存档。
- `llm_client.py`：零依赖的 OpenAI 兼容客户端。
- `prompts/interviewer.md`：访谈员提示词。一次一问，追问最近一次经历。
- `prompts/notes.md`：纪要提示词。要求 JSON 四栏，原话和归纳分开。
- `hooks/check_question.py`：检查是否一次只问一个问题，以及是否追问具体经历。
- `hooks/check_quotes.py`：核对纪要里的原话是否真的出现在受访者回答中。
- `sessions/`：访谈存档目录。其中的 Markdown 不会提交。
- `samples/dali-run.md`：5 轮样例跑通记录。
- `docs/`：提交说明、技术说明、海报和分镜。
