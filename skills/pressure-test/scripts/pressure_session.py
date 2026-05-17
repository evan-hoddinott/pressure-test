#!/usr/bin/env python3
"""Generate a clickable Pressure Test browser session.

The generated page owns the UI. Codex only supplies a compact question spec.
When served through the companion local server, the page submits answers back
to disk so Codex can read them without a copy/paste step.
"""

from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse


APP_NAME = "pressure-test"
DEFAULT_WEB_ROOT = Path.home()
DEFAULT_DIR = DEFAULT_WEB_ROOT / "pressure-test" / "sessions"
DEFAULT_ANSWERS_DIR = DEFAULT_WEB_ROOT / "pressure-test" / "answers"
DEFAULT_PORT = 8765
MAX_PORT_SCAN = 20
MAX_SUBMIT_BYTES = 1_000_000


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Create a clickable Pressure Test HTML session.")
    parser.add_argument("--title", default="Pressure Test Session")
    parser.add_argument("--topic", default="")
    parser.add_argument(
        "--question",
        action="append",
        help="Question prompt. May be repeated. For repeated questions with CLI choices, all choices apply to each.",
    )
    parser.add_argument(
        "--choice",
        action="append",
        default=[],
        help="Choice text for CLI-created questions. Labels are assigned automatically.",
    )
    parser.add_argument(
        "--mode",
        choices=["pick-one", "rank", "checklist"],
        default="pick-one",
        help="Interaction mode for CLI-created questions.",
    )
    parser.add_argument(
        "--from-json",
        help="Path to a compact JSON question spec, or '-' for stdin. Overrides --question/--choice.",
    )
    parser.add_argument("--out", help="Output HTML path. Defaults to ~/pressure-test/sessions/<timestamp>.html")
    parser.add_argument(
        "--no-serve",
        action="store_true",
        help="Do not start/reuse the local app server or print a localhost URL.",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help=f"Local HTTP server port. Defaults to {DEFAULT_PORT}; nearby ports are tried if occupied.",
    )
    parser.add_argument(
        "--web-root",
        default=str(DEFAULT_WEB_ROOT),
        help="Directory to serve for localhost URLs. Defaults to the home directory.",
    )
    parser.add_argument(
        "--answers-dir",
        default=str(DEFAULT_ANSWERS_DIR),
        help="Directory where submitted answer JSON/Markdown files are saved.",
    )
    parser.add_argument(
        "--read-latest",
        action="store_true",
        help="Print the latest submitted answer payload from --answers-dir and exit.",
    )
    parser.add_argument(
        "--format",
        choices=["markdown", "json"],
        default="markdown",
        help="Output format for --read-latest.",
    )
    parser.add_argument("--serve", action="store_true", help=argparse.SUPPRESS)
    return parser.parse_args()


def slugify(value: str) -> str:
    value = value.lower()
    value = re.sub(r"[^a-z0-9]+", "-", value).strip("-")
    return value[:80] or "pressure-test-session"


def normalize_choices(raw_choices: Any) -> list[str]:
    if not isinstance(raw_choices, list):
        return []
    return [str(choice.get("label") if isinstance(choice, dict) else choice) for choice in raw_choices]


def normalize_spec(raw: dict[str, Any]) -> dict[str, Any]:
    title = str(raw.get("title") or "Pressure Test Session")
    topic = str(raw.get("topic") or "")
    session_id = str(raw.get("sessionId") or raw.get("session_id") or "")
    questions = raw.get("questions") or []
    normalized: list[dict[str, Any]] = []

    for index, item in enumerate(questions, 1):
        if isinstance(item, str):
            prompt = item
            choices: list[str] = []
            mode = "pick-one"
        elif isinstance(item, dict):
            prompt = str(item.get("prompt") or item.get("question") or f"Question {index}")
            choices = normalize_choices(item.get("choices", []))
            mode = str(item.get("mode") or "pick-one")
        else:
            continue
        if mode not in {"pick-one", "rank", "checklist"}:
            mode = "pick-one"
        normalized.append({"prompt": prompt, "choices": choices, "mode": mode})

    spec: dict[str, Any] = {"title": title, "topic": topic, "questions": normalized}
    if session_id:
        spec["sessionId"] = slugify(session_id)
    return spec


def spec_from_args(args: argparse.Namespace) -> dict[str, Any]:
    if args.from_json:
        if args.from_json == "-":
            raw = json.load(sys.stdin)
        else:
            with Path(args.from_json).expanduser().open("r", encoding="utf-8") as handle:
                raw = json.load(handle)
        return normalize_spec(raw)

    questions = args.question or []
    if not questions:
        raise SystemExit("Provide --question, --from-json, --read-latest, or --serve.")
    return normalize_spec(
        {
            "title": args.title,
            "topic": args.topic,
            "questions": [
                {"prompt": question, "choices": args.choice, "mode": args.mode}
                for question in questions
            ],
        }
    )


def default_output_path(title: str) -> Path:
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    return DEFAULT_DIR / f"{stamp}-{slugify(title)}.html"


def utc_now() -> str:
    return dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def render_answer_markdown(payload: dict[str, Any]) -> str:
    title = str(payload.get("title") or "Pressure Test Session")
    topic = str(payload.get("topic") or "")
    submitted_at = str(payload.get("submittedAt") or payload.get("generatedAt") or "")
    answers = payload.get("answers") if isinstance(payload.get("answers"), list) else []

    lines = [f"# {title} Answers", ""]
    if topic:
        lines.extend([f"Topic: {topic}", ""])
    if submitted_at:
        lines.extend([f"Submitted: {submitted_at}", ""])

    for index, row in enumerate(answers, 1):
        if not isinstance(row, dict):
            continue
        question = str(row.get("question") or f"Question {index}")
        selected = row.get("selected") if isinstance(row.get("selected"), list) else []
        other = str(row.get("other") or "").strip()
        selected_text = "; ".join(str(item) for item in selected) if selected else "(none)"
        lines.extend([f"## Q{index}. {question}", "", f"Selected: {selected_text}"])
        if other:
            lines.append(f"Other: {other}")
        lines.append("")

    return "\n".join(lines).strip() + "\n"


def read_latest(args: argparse.Namespace) -> int:
    answers_dir = Path(args.answers_dir).expanduser()
    suffix = "json" if args.format == "json" else "md"
    path = answers_dir / f"latest.{suffix}"
    if not path.exists():
        raise SystemExit(f"No submitted answers found at {path}")
    print(path.read_text(encoding="utf-8"), end="")
    return 0


def send_json(handler: SimpleHTTPRequestHandler, status: int, payload: dict[str, Any]) -> None:
    body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Access-Control-Allow-Origin", "*")
    handler.send_header("Access-Control-Allow-Headers", "Content-Type")
    handler.end_headers()
    handler.wfile.write(body)


def make_handler(root: Path, answers_dir: Path) -> type[SimpleHTTPRequestHandler]:
    class PressureTestHandler(SimpleHTTPRequestHandler):
        def __init__(self, *handler_args: Any, **handler_kwargs: Any) -> None:
            super().__init__(*handler_args, directory=str(root), **handler_kwargs)

        def do_OPTIONS(self) -> None:
            path = urlparse(self.path).path
            if path == "/__pressure_test_submit":
                self.send_response(204)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")
                self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")
                self.end_headers()
                return
            super().do_OPTIONS()

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path == "/__pressure_test_health":
                send_json(
                    self,
                    200,
                    {
                        "ok": True,
                        "app": APP_NAME,
                        "webRoot": str(root),
                        "answersDir": str(answers_dir),
                    },
                )
                return
            if path == "/__pressure_test_latest":
                latest = answers_dir / "latest.json"
                if latest.exists():
                    send_json(self, 200, json.loads(latest.read_text(encoding="utf-8")))
                else:
                    send_json(self, 404, {"ok": False, "error": "No submitted answers yet."})
                return
            super().do_GET()

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            if path != "/__pressure_test_submit":
                send_json(self, 404, {"ok": False, "error": "Unknown endpoint."})
                return
            self.handle_submit()

        def handle_submit(self) -> None:
            try:
                length = int(self.headers.get("Content-Length", "0") or "0")
            except ValueError:
                send_json(self, 400, {"ok": False, "error": "Invalid Content-Length."})
                return
            if length <= 0:
                send_json(self, 400, {"ok": False, "error": "Empty submit payload."})
                return
            if length > MAX_SUBMIT_BYTES:
                send_json(self, 413, {"ok": False, "error": "Submit payload is too large."})
                return

            try:
                raw_body = self.rfile.read(length).decode("utf-8")
                payload = json.loads(raw_body)
                if not isinstance(payload, dict):
                    raise ValueError("Payload must be a JSON object.")
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
                send_json(self, 400, {"ok": False, "error": str(exc)})
                return

            session_id = slugify(str(payload.get("sessionId") or payload.get("title") or "pressure-test-session"))
            payload["sessionId"] = session_id
            payload["submittedAt"] = utc_now()
            answers_dir.mkdir(parents=True, exist_ok=True)

            json_path = answers_dir / f"{session_id}.json"
            markdown_path = answers_dir / f"{session_id}.md"
            latest_json_path = answers_dir / "latest.json"
            latest_markdown_path = answers_dir / "latest.md"

            json_text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
            markdown_text = str(payload.get("markdown") or render_answer_markdown(payload))
            json_path.write_text(json_text, encoding="utf-8")
            markdown_path.write_text(markdown_text, encoding="utf-8")
            latest_json_path.write_text(json_text, encoding="utf-8")
            latest_markdown_path.write_text(markdown_text, encoding="utf-8")

            send_json(
                self,
                200,
                {
                    "ok": True,
                    "sessionId": session_id,
                    "jsonPath": str(json_path),
                    "markdownPath": str(markdown_path),
                    "latestJsonPath": str(latest_json_path),
                    "latestMarkdownPath": str(latest_markdown_path),
                },
            )

        def log_message(self, fmt: str, *args: Any) -> None:
            sys.stderr.write("%s - - [%s] %s\n" % (self.address_string(), self.log_date_time_string(), fmt % args))

    return PressureTestHandler


def run_server(args: argparse.Namespace) -> int:
    root = Path(args.web_root).expanduser()
    answers_dir = Path(args.answers_dir).expanduser()
    root.mkdir(parents=True, exist_ok=True)
    answers_dir.mkdir(parents=True, exist_ok=True)
    handler = make_handler(root, answers_dir)
    server = ThreadingHTTPServer(("127.0.0.1", args.port), handler)
    print(f"{APP_NAME} server listening on http://127.0.0.1:{args.port}/", flush=True)
    server.serve_forever()
    return 0


def port_is_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.2):
            return True
    except OSError:
        return False


def app_server_is_open(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/__pressure_test_health", timeout=0.4) as response:
            if response.status != 200:
                return False
            payload = json.loads(response.read().decode("utf-8"))
            return payload.get("app") == APP_NAME and payload.get("ok") is True
    except (OSError, urllib.error.URLError, json.JSONDecodeError, TimeoutError):
        return False


def ensure_local_server(root: Path, start_port: int, answers_dir: Path) -> int | None:
    for port in range(start_port, start_port + MAX_PORT_SCAN):
        if app_server_is_open(port):
            return port
        if port_is_open(port):
            continue

        root.mkdir(parents=True, exist_ok=True)
        answers_dir.mkdir(parents=True, exist_ok=True)
        log_path = DEFAULT_DIR.parent / "server.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        command = [
            sys.executable,
            str(Path(__file__).resolve()),
            "--serve",
            "--port",
            str(port),
            "--web-root",
            str(root),
            "--answers-dir",
            str(answers_dir),
        ]
        try:
            with log_path.open("ab") as log:
                subprocess.Popen(
                    command,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL,
                    start_new_session=True,
                    close_fds=True,
                )
        except OSError:
            continue

        for _ in range(30):
            if app_server_is_open(port):
                return port
            time.sleep(0.1)
    return None


def localhost_url(path: Path, root: Path, port: int) -> str | None:
    resolved_path = path.resolve()
    resolved_root = root.resolve()
    try:
        relative = resolved_path.relative_to(resolved_root)
    except ValueError:
        return None
    return f"http://127.0.0.1:{port}/{quote(relative.as_posix())}"


def render_html(spec: dict[str, Any]) -> str:
    data = json.dumps(spec, ensure_ascii=False)
    escaped_title = html.escape(spec["title"])
    escaped_topic = html.escape(spec.get("topic") or "")
    template = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>__TITLE__</title>
  <style>
    :root {
      color-scheme: light dark;
      --bg: #f7f7f4;
      --fg: #171717;
      --muted: #666;
      --line: #cfcfc8;
      --panel: #ffffff;
      --accent: #1d4ed8;
      --accent-fg: #ffffff;
      --selected: #dbeafe;
      --danger: #b91c1c;
      --ok: #166534;
    }
    @media (prefers-color-scheme: dark) {
      :root {
        --bg: #121212;
        --fg: #eeeeee;
        --muted: #aaa;
        --line: #333;
        --panel: #1b1b1b;
        --accent: #60a5fa;
        --accent-fg: #08111f;
        --selected: #1e3a5f;
        --danger: #fca5a5;
        --ok: #86efac;
      }
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font: 16px/1.45 system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      background: var(--bg);
      color: var(--fg);
    }
    main {
      width: min(860px, calc(100% - 32px));
      margin: 28px auto 48px;
    }
    header {
      border-bottom: 1px solid var(--line);
      padding-bottom: 16px;
      margin-bottom: 18px;
    }
    h1 { margin: 0 0 6px; font-size: clamp(1.6rem, 4vw, 2.35rem); }
    h2 { font-size: 1.12rem; margin: 0 0 14px; }
    .topic, .hint, .meta { color: var(--muted); }
    .topic { margin: 0 0 12px; }
    .meta {
      display: flex;
      flex-wrap: wrap;
      gap: 12px;
      align-items: center;
      margin-top: 10px;
      font-size: 0.95rem;
    }
    .progress {
      height: 8px;
      background: transparent;
      border: 1px solid var(--line);
      border-radius: 999px;
      overflow: hidden;
      margin-top: 12px;
    }
    .progress span {
      display: block;
      height: 100%;
      width: 0;
      background: var(--accent);
      transition: width 160ms ease;
    }
    .question {
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 18px;
      margin: 16px 0;
    }
    .choices {
      display: grid;
      gap: 8px;
      margin-bottom: 12px;
    }
    button {
      border: 1px solid var(--line);
      background: transparent;
      color: var(--fg);
      border-radius: 6px;
      padding: 9px 12px;
      cursor: pointer;
      font: inherit;
    }
    button:disabled {
      cursor: not-allowed;
      opacity: 0.45;
    }
    button.choice {
      width: 100%;
      text-align: left;
      min-height: 42px;
    }
    button.choice:hover:not(:disabled), button.secondary:hover:not(:disabled) { border-color: var(--accent); }
    button.choice.selected {
      background: var(--selected);
      border-color: var(--accent);
    }
    button.primary {
      border-color: var(--accent);
      background: var(--accent);
      color: var(--accent-fg);
    }
    textarea {
      width: 100%;
      min-height: 86px;
      resize: vertical;
      border: 1px solid var(--line);
      border-radius: 6px;
      padding: 10px;
      font: inherit;
      background: transparent;
      color: var(--fg);
    }
    .nav, .toolbar {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      align-items: center;
      margin-top: 14px;
    }
    .status { min-height: 1.4em; color: var(--muted); }
    .status.ok { color: var(--ok); }
    .status.error { color: var(--danger); }
    details { margin-top: 20px; }
    pre {
      white-space: pre-wrap;
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 12px;
      min-height: 100px;
    }
  </style>
</head>
<body>
  <main>
    <header>
      <h1>__TITLE__</h1>
      <p class="topic">__TOPIC__</p>
      <div class="meta">
        <span id="question-count"></span>
        <span id="answered-count"></span>
      </div>
      <div class="progress" aria-hidden="true"><span id="progress-bar"></span></div>
    </header>

    <section id="question-card" class="question"></section>

    <nav class="nav" aria-label="Question navigation">
      <button id="back" type="button" class="secondary">Back</button>
      <button id="next" type="button" class="secondary">Next</button>
      <button id="submit" type="button" class="primary" hidden>Submit</button>
      <span id="submit-status" class="status"></span>
    </nav>

    <details>
      <summary>Fallback export</summary>
      <p class="hint">Use this only if local submit fails.</p>
      <div class="toolbar">
        <button id="copy-md" type="button" class="primary">Copy Markdown</button>
        <button id="copy-json" type="button" class="secondary">Copy JSON</button>
        <button id="download-json" type="button" class="secondary">Download JSON</button>
        <button id="clear" type="button" class="secondary">Clear Answers</button>
      </div>
      <pre id="payload"></pre>
    </details>
  </main>

  <script>
    const session = __SESSION_JSON__;
    const storageKey = "pressure-test:" + session.sessionId;
    const currentKey = storageKey + ":current";
    const letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ".split("");
    let answers = JSON.parse(localStorage.getItem(storageKey) || "{}");
    let currentIndex = Number(localStorage.getItem(currentKey) || "0");
    let submitting = false;

    if (!Number.isFinite(currentIndex) || currentIndex < 0) currentIndex = 0;
    if (currentIndex >= session.questions.length) currentIndex = Math.max(0, session.questions.length - 1);

    function blankAnswer() {
      return { choices: [], other: "" };
    }

    function questionState(index) {
      return answers[String(index)] || blankAnswer();
    }

    function save() {
      localStorage.setItem(storageKey, JSON.stringify(answers));
      localStorage.setItem(currentKey, String(currentIndex));
      renderStatus();
      renderPayload();
    }

    function isAnswered(index) {
      const answer = questionState(index);
      return Boolean((answer.choices || []).length || (answer.other || "").trim());
    }

    function answeredCount() {
      return session.questions.reduce((count, _question, index) => count + (isAnswered(index) ? 1 : 0), 0);
    }

    function allAnswered() {
      return session.questions.length > 0 && answeredCount() === session.questions.length;
    }

    function setChoice(qIndex, cIndex, mode) {
      const key = String(qIndex);
      answers[key] ||= blankAnswer();
      const label = letters[cIndex];

      if (mode === "pick-one") {
        answers[key].choices = [label];
      } else if (mode === "rank") {
        const current = answers[key].choices || [];
        const existing = current.indexOf(label);
        answers[key].choices = existing >= 0 ? current.filter(item => item !== label) : [...current, label];
      } else {
        const current = new Set(answers[key].choices || []);
        current.has(label) ? current.delete(label) : current.add(label);
        answers[key].choices = Array.from(current).sort();
      }

      save();
      renderQuestion();
    }

    function setOther(qIndex, value) {
      const key = String(qIndex);
      answers[key] ||= blankAnswer();
      answers[key].other = value;
      save();
    }

    function selectedText(question, label, index) {
      const choiceIndex = letters.indexOf(label);
      const text = question.choices[choiceIndex] || "";
      if (!text) return label;
      if (question.mode === "rank") return `${index + 1}. ${text}`;
      return `${label}. ${text}`;
    }

    function answerRows() {
      return session.questions.map((question, index) => {
        const answer = questionState(index);
        const selected = (answer.choices || []).map((label, selectedIndex) => selectedText(question, label, selectedIndex));
        return {
          question: question.prompt,
          mode: question.mode,
          selected,
          other: answer.other || ""
        };
      });
    }

    function payloadObject() {
      return {
        sessionId: session.sessionId,
        title: session.title,
        topic: session.topic,
        generatedAt: new Date().toISOString(),
        answers: answerRows()
      };
    }

    function markdownPayload() {
      const lines = [`# ${session.title} Answers`, ""];
      if (session.topic) lines.push(`Topic: ${session.topic}`, "");
      answerRows().forEach((row, index) => {
        lines.push(`## Q${index + 1}. ${row.question}`, "");
        lines.push(`Selected: ${row.selected.length ? row.selected.join("; ") : "(none)"}`);
        if (row.other.trim()) lines.push(`Other: ${row.other.trim()}`);
        lines.push("");
      });
      return lines.join("\\n").trim() + "\\n";
    }

    function jsonPayload() {
      return JSON.stringify({ ...payloadObject(), markdown: markdownPayload() }, null, 2);
    }

    function renderStatus(message, tone) {
      const total = session.questions.length;
      document.getElementById("question-count").textContent = total
        ? `Question ${currentIndex + 1} of ${total}`
        : "No questions";
      document.getElementById("answered-count").textContent = `${answeredCount()} of ${total} answered`;
      document.getElementById("progress-bar").style.width = total ? `${(answeredCount() / total) * 100}%` : "0";
      document.getElementById("back").disabled = currentIndex <= 0;
      document.getElementById("next").disabled = currentIndex >= total - 1;
      const submit = document.getElementById("submit");
      submit.hidden = !allAnswered();
      submit.disabled = submitting || !allAnswered();
      const status = document.getElementById("submit-status");
      if (message !== undefined) {
        status.textContent = message;
        status.className = `status ${tone || ""}`.trim();
      }
    }

    function renderPayload() {
      document.getElementById("payload").textContent = markdownPayload();
    }

    function renderQuestion() {
      const root = document.getElementById("question-card");
      root.innerHTML = "";
      const question = session.questions[currentIndex];
      if (!question) {
        const empty = document.createElement("p");
        empty.textContent = "No questions were provided.";
        root.appendChild(empty);
        renderStatus();
        return;
      }

      const state = questionState(currentIndex);
      const title = document.createElement("h2");
      title.textContent = question.prompt;
      root.appendChild(title);

      if (question.mode === "rank") {
        const hint = document.createElement("p");
        hint.className = "hint";
        hint.textContent = "Click choices in priority order. Click again to remove one.";
        root.appendChild(hint);
      }

      const choices = document.createElement("div");
      choices.className = "choices";
      question.choices.forEach((choice, cIndex) => {
        const button = document.createElement("button");
        const label = letters[cIndex];
        const rankIndex = (state.choices || []).indexOf(label);
        button.className = "choice" + (rankIndex >= 0 ? " selected" : "");
        button.type = "button";
        button.textContent = question.mode === "rank" && rankIndex >= 0
          ? `${rankIndex + 1}. ${choice}`
          : `${label}. ${choice}`;
        button.addEventListener("click", () => setChoice(currentIndex, cIndex, question.mode));
        choices.appendChild(button);
      });
      root.appendChild(choices);

      const other = document.createElement("textarea");
      other.placeholder = "Other / explain your answer...";
      other.value = state.other || "";
      other.addEventListener("input", event => setOther(currentIndex, event.target.value));
      root.appendChild(other);
      renderStatus();
      renderPayload();
    }

    function move(delta) {
      currentIndex = Math.min(Math.max(currentIndex + delta, 0), session.questions.length - 1);
      save();
      renderQuestion();
    }

    async function copyText(text) {
      try {
        await navigator.clipboard.writeText(text);
        renderStatus("Copied.", "ok");
      } catch (error) {
        renderStatus("Clipboard failed. Select the fallback text manually.", "error");
      }
    }

    async function submitAnswers() {
      if (!allAnswered() || submitting) return;
      submitting = true;
      renderStatus("Submitting...");
      try {
        const response = await fetch("/__pressure_test_submit", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: jsonPayload()
        });
        const result = await response.json();
        if (!response.ok || !result.ok) throw new Error(result.error || `HTTP ${response.status}`);
        localStorage.setItem(storageKey + ":submitted", JSON.stringify(result));
        renderStatus(`Submitted. Codex can read ${result.markdownPath}`, "ok");
      } catch (error) {
        renderStatus(`Submit failed: ${error.message}. Use fallback export.`, "error");
      } finally {
        submitting = false;
        renderStatus(document.getElementById("submit-status").textContent, document.getElementById("submit-status").className.replace("status", "").trim());
      }
    }

    document.getElementById("back").addEventListener("click", () => move(-1));
    document.getElementById("next").addEventListener("click", () => move(1));
    document.getElementById("submit").addEventListener("click", submitAnswers);
    document.getElementById("copy-md").addEventListener("click", () => copyText(markdownPayload()));
    document.getElementById("copy-json").addEventListener("click", () => copyText(jsonPayload()));
    document.getElementById("download-json").addEventListener("click", () => {
      const blob = new Blob([jsonPayload()], { type: "application/json" });
      const link = document.createElement("a");
      link.href = URL.createObjectURL(blob);
      link.download = `${session.sessionId}-answers.json`;
      link.click();
      URL.revokeObjectURL(link.href);
    });
    document.getElementById("clear").addEventListener("click", () => {
      answers = {};
      localStorage.removeItem(storageKey);
      localStorage.removeItem(currentKey);
      renderQuestion();
      renderStatus("Answers cleared.");
    });

    renderQuestion();
  </script>
</body>
</html>
"""
    return template.replace("__SESSION_JSON__", data).replace("__TITLE__", escaped_title).replace("__TOPIC__", escaped_topic)


def main() -> int:
    args = parse_args()

    if args.serve:
        return run_server(args)
    if args.read_latest:
        return read_latest(args)

    spec = spec_from_args(args)
    out = Path(args.out).expanduser() if args.out else default_output_path(spec["title"])
    spec["sessionId"] = spec.get("sessionId") or slugify(out.stem)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_html(spec), encoding="utf-8")
    print(f"File: {out}")
    print(f"File URL: {out.resolve().as_uri()}")
    print(f"Answers Dir: {Path(args.answers_dir).expanduser()}")

    if not args.no_serve:
        web_root = Path(args.web_root).expanduser()
        answers_dir = Path(args.answers_dir).expanduser()
        port = ensure_local_server(web_root, args.port, answers_dir)
        if port is not None:
            url = localhost_url(out, web_root, port)
            if url:
                print(f"Local URL: {url}")
                print(f"Read Latest: {Path(__file__).resolve()} --read-latest")
            else:
                print(f"Local URL unavailable: output is outside web root {web_root}", file=sys.stderr)
        else:
            print(
                f"Local URL unavailable: could not start {APP_NAME} server on ports "
                f"{args.port}-{args.port + MAX_PORT_SCAN - 1}",
                file=sys.stderr,
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
