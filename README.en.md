# Ask First, Then Build

[中文 README](./README.md)

This repository serves two deadlines at **2026-12-20 00:00 (UTC+8)**:

1. **码力全开 AI 加速营 · Dali final** (default `--mode dali`)
2. **HackFlows S1 · Qingdao Gallery** (`--mode general`, a software-only Design Thinking / Mom Test interviewer)

The Chinese project name is **先问再做**.

> Ideas are plentiful. Early research still matters. Ask real people before deciding whether to build.

Ask First, Then Build is a command-line AI interviewer, plus a static site that can be hosted on Qoder Site. The user writes the idea to validate and chooses who to interview. The interviewer asks about a recent concrete experience, the current workaround, and the cost in time or money. After the interview, it writes a four-part note: the person's own words, needs inferred from those words, assumptions still to verify, and whether to continue, revise, or drop the idea.

## Two modes

| Mode | Command | Interviewees |
| --- | --- | --- |
| Dali final (default) | `python3 app.py` or `python3 app.py --mode dali` | digital nomad / long-stay visitor / local resident / small business |
| HackFlows general | `python3 app.py --mode general` | hardware buyer / B2B owner / indie developer / consumer, or a custom persona |

```bash
python3 app.py --mode general --persona 硬件买单方
python3 app.py --mode general --persona "ops lead at a cross-border shop"
```

## Docs

- [HackFlows general edition](docs/hackflows-submission.md) (Chinese)
- [Submission notes](docs/submission.md) (Chinese)
- [AI technical notes](docs/ai-tech.md) (Chinese)
- [Work added during the event](docs/new-work.md) (Chinese)
- [Demo storyboard](docs/video-script.md) (Chinese)
- [Dali sample run](samples/dali-run.md) (Chinese)
- [HackFlows hardware-buyer sample](samples/general-run.md) (Chinese)
- [Web preview and Qoder Site deploy](web/README.md)
- [Poster](docs/poster.png)
- [English project notes](docs/project.en.md)

The answers in `samples/` are played samples, not real interviews.

## Default model

- Default: DeepSeek Flash (`LLM_MODEL=deepseek-flash`, endpoint `https://api.deepseek.com`).
- Interface: OpenAI-compatible Chat Completions, using only the Python standard library `urllib`. No third-party packages. Python 3.9+.
- Switching the primary model only requires changing `LLM_BASE_URL`, `LLM_MODEL`, and `LLM_API_KEY`.
- The red-team pass uses `REDTEAM_BASE_URL`, `REDTEAM_MODEL`, and `REDTEAM_API_KEY`. Any unset field falls back to the matching `LLM_*` value. Suggested second models: `gpt-6.3-astra` or `claude-opus-5-5` on `https://api.openai-next.com/v1`.

## Privacy

Interview text is sent to the configured model service. On startup, the program reminds the operator to tell the interviewee that the conversation will be organized by an AI service.

Do not commit an API key, `.env`, or an interviewee's real name or contact details. `.env`, `sessions/*.md`, and `sessions/*.json` are ignored.

## Quick start

```bash
cp .env.example .env
```

Edit `.env`, then start:

```bash
python3 app.py
python3 app.py --mode general
python3 app.py --mode general --redteam
```

After several interviews, build the cross-interview board:

```bash
python3 aggregate.py sessions/ --out sessions/
python3 app.py --aggregate sessions/ --out sessions/
```

Re-run the red-team pass on an existing archive:

```bash
python3 redteam.py sessions/example.json
```

Preview the static site:

```bash
python3 -m http.server 8080 --directory web
```

To use local Ollama or another compatible service, override the environment variables:

```bash
LLM_BASE_URL=http://localhost:11434/v1 LLM_MODEL=qwen2.5:7b LLM_API_KEY=ollama LLM_THINKING= python3 app.py
```

## Tests

Local mocks, no API quota used:

```bash
python3 -m unittest discover -s tests -v
```

## Layout

- `app.py`: command-line entry. Supports `--mode`, `--persona`, `--redteam`, and `--aggregate`.
- `modes.py`: Dali / HackFlows modes and interviewee personas.
- `llm_client.py`: OpenAI-compatible client with no third-party dependencies.
- `prompts/interviewer.md`: interviewer prompt.
- `prompts/notes.md`: four-part notes prompt.
- `prompts/redteam.md`: red-team review prompt.
- `hooks/check_question.py`: checks that a turn asks one question and asks about a concrete experience.
- `hooks/check_quotes.py`: checks that quoted lines actually appear in the interviewee's answers.
- `guardrails.py`: structured telemetry for deterministic hook catches.
- `redteam.py`: second-model review, with quote checks on the red-team output.
- `aggregate.py`: reads JSON/Markdown archives and writes `board.md` / `board.json`.
- `web/`: zero-build static frontend for Qoder Site.
- `sessions/`: archive folder. Markdown and JSON files here are not committed.
- `samples/`: played sample runs.
- `docs/`: submission notes, technical notes, poster, and storyboard.
