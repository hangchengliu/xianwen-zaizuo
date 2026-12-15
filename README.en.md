# Ask First, Then Build

[中文 README](./README.md)

Solo entry for 码力全开 AI 加速营, 造物码拉松·大理站. Track: **AI × 大理**, direction 3, **AI 重新生活于大理**.

The Chinese project name is **先问再做**.

> Ideas are plentiful. Early research still matters. Ask real people before deciding whether to build.

Ask First, Then Build is a command-line AI interviewer. The user writes the idea to validate and chooses who to interview: a digital nomad, a long-stay visitor, a local resident, or a small business. The interviewer opens for that scene and asks about a recent concrete experience, what the person already does, and the time or money it cost, rather than collecting opinions only. After the interview, it writes a four-part note: the person's own words, needs inferred from those words, assumptions still to verify, and whether to continue, revise, or drop the idea. It does not make the decision for the user. It makes early research faster and easier to review.

## Docs

- [Submission notes](docs/submission.md) (Chinese)
- [AI technical notes](docs/ai-tech.md) (Chinese)
- [Work added during the event](docs/new-work.md) (Chinese)
- [Demo storyboard](docs/video-script.md) (Chinese)
- [Dali digital-nomad sample run](samples/dali-run.md) (Chinese)
- [Poster](docs/poster.png)
- [English project notes](docs/project.en.md)

The answers in `samples/dali-run.md` are a played sample, not a real interview. As of 2026-12-15, real user interviews and a 2–3 minute demo video have not been completed.

## Default model

- Default: DeepSeek Flash (`LLM_MODEL=deepseek-flash`, endpoint `https://api.deepseek.com`). On 2026-12-14 the API returned `response.model` = `deepseek-flash`.
- Interface: OpenAI-compatible Chat Completions, using only the Python standard library `urllib`. No third-party packages. Python 3.9+.
- Switching models only requires changing `LLM_BASE_URL`, `LLM_MODEL`, and `LLM_API_KEY`.

## Privacy

Interview text is sent to the configured model service to generate follow-up questions and notes. On startup, the program reminds the operator to tell the interviewee that the conversation will be organized by an AI service.

Do not commit an API key, `.env`, or an interviewee's real name or contact details. `.env` and `sessions/*.md` are ignored.

## Quick start

```bash
cp .env.example .env
```

Edit `.env` and put in your own key:

```bash
export LLM_BASE_URL=https://api.deepseek.com
export LLM_MODEL=deepseek-flash
export LLM_API_KEY="your_DeepSeek_API_key"
export LLM_THINKING=disabled
```

Start an interview:

```bash
python3 app.py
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

- `app.py`: command-line entry. Enter an idea, choose an interviewee type, run 4–6 follow-up rounds, write the four-part note, and archive it.
- `llm_client.py`: OpenAI-compatible client with no third-party dependencies.
- `prompts/interviewer.md`: interviewer prompt. One question at a time, focused on the latest real experience.
- `prompts/notes.md`: notes prompt. JSON with four sections, keeping quotes separate from inferences.
- `hooks/check_question.py`: checks that a turn asks one question and asks about a concrete experience.
- `hooks/check_quotes.py`: checks that quoted lines actually appear in the interviewee's answers.
- `sessions/`: archive folder. Markdown files here are not committed.
- `samples/dali-run.md`: record of a 5-round sample run.
- `docs/`: submission notes, technical notes, poster, and storyboard.
