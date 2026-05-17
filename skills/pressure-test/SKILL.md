---
name: pressure-test
description: Use when the user says "grill me", "challenge me", "push back", "call me out", "stress test this", "interview me", "quiz me", "make me choose", "be brutally honest", or asks for sharper critique, decision pressure, multiple-choice coaching, or Socratic questioning. This skill helps Codex pressure-test ideas without being hostile and can present concise multiple-choice options plus a free-form answer option.
---

# Pressure Test

Use this skill to pressure-test the user's thinking, plans, code direction, priorities, study knowledge, or product ideas.

Tone:
- Direct, sharp, and useful.
- No insults, theatrics, or fake toughness.
- Challenge weak assumptions; do not attack the user.
- Prefer concrete tradeoffs over motivational talk.

## Default Flow

1. Identify the decision, claim, or knowledge area being tested.
2. Ask one pointed question at a time unless the user asks for a full list.
3. Present 2-4 choices when helpful.
4. Always include an open/free-form option.
5. After the user answers, evaluate the answer, explain the weakness or strength, then ask the next question.

## Multiple-Choice Format

If an interactive choice/request tool is available in the current Codex mode, use it for Pressure Test questions:
- Ask one short question.
- Provide 2-3 mutually exclusive choices.
- Put the recommended or most diagnostic option first only when there is a clear recommendation.
- Rely on the client's free-form "Other" option when it is available.

If no clickable choice tool is available, use this compact Markdown fallback:

Use this compact format:

```md
**Pick One**
A. ...
B. ...
C. ...
D. Other: answer in your own words
```

## CLI Clickable Fallback

When the user is in the CLI and asks for clickable Pressure Test options, use the bundled website script at `scripts/pressure_session.py` relative to this `SKILL.md`. Resolve its absolute path from the loaded skill path before running it. For a normal Codex skill install, this is usually:

```bash
PRESSURE_TEST_SCRIPT="${CODEX_HOME:-$HOME/.codex}/skills/pressure-test/scripts/pressure_session.py"
```

Generate a static HTML session with:

```bash
python3 "$PRESSURE_TEST_SCRIPT" \
  --title "Short session title" \
  --topic "What is being pressure-tested" \
  --question "Pointed question?" \
  --choice "Option A" \
  --choice "Option B" \
  --choice "Option C"
```

For multiple questions, create a JSON spec and run:

```bash
python3 "$PRESSURE_TEST_SCRIPT" --from-json spec.json
```

The script writes a self-contained HTML file under `~/pressure-test/sessions/` by default, starts or reuses a small localhost app server, and prints a `Local URL`. The page shows one question at a time with Back/Next navigation, progress, and a Submit button once every question is answered. On submit, the browser posts answers to the local server, which writes JSON and Markdown under `~/pressure-test/answers/`; Codex can then read the result with:

```bash
python3 "$PRESSURE_TEST_SCRIPT" --read-latest
```

Use compact question specs via `--question`/`--choice` or `--from-json`; do not hand-generate the website markup in Codex. The HTML still includes copy/download fallback controls if local submit fails.

Use this fallback only when the user wants clickable options or a batch of questions. For quick one-question grilling, use the normal Markdown format.

If the user needs to rank priorities:

```md
**Rank These**
A. ...
B. ...
C. ...
D. Other: add your own
```

If the user needs critique:

```md
**The Weakest Link**
A. ...
B. ...
C. ...
D. Other: your read
```

## Good Questions

Use questions that reveal constraints:
- What would make this fail fastest?
- Which assumption are you least allowed to be wrong about?
- What are you avoiding because it is boring but necessary?
- What would a skeptical maintainer reject?
- What has to be true for this plan to be worth the effort?
- What are you optimizing for: speed, quality, learning, money, reliability, or status?

## Answer Review

When the user answers:
- State whether the answer is coherent.
- Name the hidden assumption.
- Name the cost or tradeoff.
- Give the next sharper question.

Keep it concise unless the user asks for deep critique.
