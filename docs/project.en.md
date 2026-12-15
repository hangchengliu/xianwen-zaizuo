# Project notes: Ask First, Then Build

[中文提交说明](./submission.md)

## What it is

Ask First, Then Build (先问再做) is a solo software entry. It is an AI interviewer that helps a creator check an idea with real people before building it. The setting is offline life in Dali. The interviewee types are digital nomads, long-stay visitors, local residents, and small businesses.

## User need

Creators and developers have many ideas, but early research is easy to skip. They may not know whom to ask or what to ask, and afterwards the notes stay scattered. In Dali, the needs of digital nomads, visitors, residents, and small businesses are not the same. Guessing is a weak way to decide whether an idea is worth building.

## Core flow

1. Write the idea to validate and choose the interviewee type.
2. The AI opens for that scene and asks about a concrete recent experience, the current workaround, and the cost in time or money.
3. After the interview, it produces a note with quotes, inferred needs, assumptions still to verify, and a recommendation to continue, revise, or drop the idea.

## What is different

The research is a repeatable interview, not a general chat. Follow-up questions stay on specific experiences. The note keeps quotes separate from inferences, and the code checks each quote against the interviewee's answers so the note can be reviewed.

## Limits, stated as they are

- `samples/dali-run.md` is a played sample run against DeepSeek Flash on 2026-12-14. It is not a real user interview.
- Real interviews in Dali have not been done yet.
- A 2–3 minute demo video has not been recorded. `docs/video-script.md` is only a storyboard.
- `docs/media/opening-dali.mp4` is a 6-second opening clip, not the demo video.
- The poster is `docs/poster.png`.

## Track

AI × 大理, direction 3: AI 重新生活于大理. The service is for discovering needs of people who actually live and work there.
