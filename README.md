# Pressure Test

A Codex plugin that packages the `pressure-test` skill and its bundled local browser session script.

## What It Includes

- `skills/pressure-test/SKILL.md`: pressure-test ideas, plans, study topics, and decisions with direct questions.
- `skills/pressure-test/scripts/pressure_session.py`: generate a local clickable HTML session and write submitted answers to `~/pressure-test/answers/`.

## Install

Use this plugin folder directly from a Codex plugin marketplace, or install the skill from the `skills/pressure-test` directory if you only need the skill.

For a normal skill-only install, place the skill folder at:

```bash
${CODEX_HOME:-$HOME/.codex}/skills/pressure-test
```

Restart Codex after installing so it can discover the skill.

## Local Browser Session

The bundled script is self-contained and uses only Python's standard library. A typical run is:

```bash
python3 skills/pressure-test/scripts/pressure_session.py \
  --title "Planning Pressure Test" \
  --topic "Project direction" \
  --question "Which risk matters most?" \
  --choice "Time" \
  --choice "Quality" \
  --choice "Scope"
```
