#!/usr/bin/env python3
"""Validate, inspect, and safely append scheduled TOEIC rounds to index.html."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
README_COUNT_RE = re.compile(r"^題庫共 (\d+) 回、(\d+) 題。", re.MULTILINE)
INLINE_SCRIPT_RE = re.compile(r"<script(?P<attrs>[^>]*)>(?P<body>.*?)</script>", re.IGNORECASE | re.DOTALL)
SCHEDULED_MARKER = "const SCHEDULED_BANK = ["
ARRAY_CLOSE_MARKER = "\n  ];\n"
MIN_MP3_BYTES = 1000
TAIPEI_TZ = ZoneInfo("Asia/Taipei")


def is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def is_nonempty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def is_valid_date(value: Any) -> bool:
    if not isinstance(value, str) or not DATE_RE.match(value):
        return False
    try:
        dt.date.fromisoformat(value)
    except ValueError:
        return False
    return True


def atomic_write_text(path: Path, content: str) -> None:
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def extract_inline_scripts(html: str) -> list[str]:
    scripts: list[str] = []
    for match in INLINE_SCRIPT_RE.finditer(html):
        attrs = match.group("attrs")
        if re.search(r"\bsrc\s*=", attrs, re.IGNORECASE):
            continue
        type_match = re.search(r"""\btype\s*=\s*["']?([^"'\s>]+)""", attrs, re.IGNORECASE)
        if type_match and type_match.group(1).lower() not in {"text/javascript", "application/javascript", "module"}:
            continue
        scripts.append(match.group("body"))
    if not scripts:
        raise ValueError("No inline <script> block found in index.html")
    return scripts


def run_node_check(scripts: list[str]) -> None:
    for idx, script in enumerate(scripts, 1):
        proc = subprocess.run(
            ["node", "--check"],
            input=script,
            text=True,
            capture_output=True,
            check=False,
        )
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout).strip()
            raise ValueError(f"JavaScript syntax error in inline script #{idx}: {detail}")


def extract_js_array_literal(script: str, const_name: str) -> str:
    match = re.search(rf"\bconst\s+{re.escape(const_name)}\s*=\s*\[", script)
    if not match:
        raise ValueError(f"Could not find 'const {const_name} = [' in index.html")
    start = match.end() - 1
    depth = 0
    i = start
    n = len(script)
    while i < n:
        ch = script[i]
        if ch in ('"', "'", "`"):
            quote = ch
            i += 1
            while i < n:
                c = script[i]
                if c == "\\":
                    i += 2
                    continue
                if c == quote:
                    break
                i += 1
            else:
                raise ValueError(f"Unterminated string literal while parsing {const_name}")
        elif ch == "/" and i + 1 < n and script[i + 1] == "/":
            newline = script.find("\n", i + 2)
            i = n if newline == -1 else newline
        elif ch == "/" and i + 1 < n and script[i + 1] == "*":
            end_comment = script.find("*/", i + 2)
            if end_comment == -1:
                raise ValueError(f"Unterminated block comment while parsing {const_name}")
            i = end_comment + 1
        elif ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                return script[start : i + 1]
        i += 1
    raise ValueError(f"Unterminated array literal for {const_name}")


def parse_banks(html: str) -> dict[str, Any]:
    scripts = extract_inline_scripts(html)
    run_node_check(scripts)
    bank_scripts = [s for s in scripts if SCHEDULED_MARKER in s]
    if len(bank_scripts) != 1:
        raise ValueError(f"Expected exactly 1 script containing {SCHEDULED_MARKER!r}, found {len(bank_scripts)}")
    script = bank_scripts[0]

    bank_src = extract_js_array_literal(script, "BANK")
    additional_src = extract_js_array_literal(script, "ADDITIONAL_BANK")
    scheduled_src = extract_js_array_literal(script, "SCHEDULED_BANK")

    node_program = (
        "const fs = require('fs');\n"
        "const data = fs.readFileSync(0, 'utf8');\n"
        "const parts = data.split('\\0');\n"
        "const BANK = (0, eval)('(' + parts[0] + ')');\n"
        "const ADDITIONAL_BANK = (0, eval)('(' + parts[1] + ')');\n"
        "const SCHEDULED_BANK = (0, eval)('(' + parts[2] + ')');\n"
        "process.stdout.write(JSON.stringify({ BANK, ADDITIONAL_BANK, SCHEDULED_BANK }));\n"
    )
    payload = "\0".join((bank_src, additional_src, scheduled_src))
    proc = subprocess.run(
        ["node", "-e", node_program],
        input=payload,
        text=True,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise ValueError(f"Failed to evaluate question banks with Node: {detail}")
    return json.loads(proc.stdout)


def compute_counts(banks: dict[str, Any]) -> tuple[int, int, int]:
    bank = banks["BANK"]
    additional = banks["ADDITIONAL_BANK"]
    scheduled = banks["SCHEDULED_BANK"]
    all_rounds = [*bank, *additional, *scheduled]
    total_rounds = len(all_rounds)
    total_questions = sum(len(r.get("questions", [])) for r in all_rounds)
    sched_rounds = [r["round"] for r in scheduled if is_strict_int(r.get("round"))]
    max_round = max(sched_rounds) if sched_rounds else (len(bank) + len(additional))
    return total_rounds, total_questions, max_round


def validate_vocab(vocab: Any, label: str, errors: list[str]) -> None:
    if not isinstance(vocab, list) or not vocab:
        errors.append(f"{label}.vocab must be a non-empty list")
        return
    for j, pair in enumerate(vocab):
        if (
            not isinstance(pair, list)
            or len(pair) != 2
            or not is_nonempty_str(pair[0])
            or not is_nonempty_str(pair[1])
        ):
            errors.append(f"{label}.vocab[{j}] must be a 2-element list of non-empty strings")


def validate_round_schema(quiz: Any, context: str) -> list[str]:
    errors: list[str] = []
    if not isinstance(quiz, dict):
        return [f"{context}: round must be a JSON object"]

    published_on = quiz.get("publishedOn")
    date_str = quiz.get("date")
    round_num = quiz.get("round")
    topic = quiz.get("topic")

    if not is_valid_date(published_on):
        errors.append(f"{context}: publishedOn must be a valid YYYY-MM-DD date, got {published_on!r}")
    if not is_valid_date(date_str):
        errors.append(f"{context}: date must be a valid YYYY-MM-DD date, got {date_str!r}")
    if is_valid_date(published_on) and is_valid_date(date_str) and date_str < published_on:
        errors.append(f"{context}: date ({date_str}) must be >= publishedOn ({published_on})")
    if not is_strict_int(round_num) or round_num < 1:
        errors.append(f"{context}: round must be a positive integer, got {round_num!r}")
    if not is_nonempty_str(topic) or not topic.startswith("主題："):
        errors.append(f"{context}: topic must be a non-empty string starting with '主題：', got {topic!r}")

    passages = quiz.get("passages")
    if not isinstance(passages, dict):
        errors.append(f"{context}: passages must be an object with 'g6' and 'g7'")
    else:
        for key in ("g6", "g7"):
            passage = passages.get(key)
            if not isinstance(passage, dict):
                errors.append(f"{context}: passages.{key} must be an object")
                continue
            for field in ("kind", "title", "text"):
                if not is_nonempty_str(passage.get(field)):
                    errors.append(f"{context}: passages.{key}.{field} must be a non-empty string")
            if key == "g6" and isinstance(passage.get("text"), str):
                if "[7]" not in passage["text"]:
                    errors.append(f"{context}: passages.g6.text must contain '[7]'")
                if "[8]" not in passage["text"]:
                    errors.append(f"{context}: passages.g6.text must contain '[8]'")

    questions = quiz.get("questions")
    if not isinstance(questions, list) or len(questions) != 10:
        errors.append(f"{context}: questions must be a list of exactly 10 objects")
        return errors

    for idx, q in enumerate(questions):
        label = f"{context}.questions[{idx}]"
        if not isinstance(q, dict):
            errors.append(f"{label} must be an object")
            continue

        if idx in (0, 1):
            expected_part, opt_count, expected_group = "P2", 3, None
        elif idx in (2, 3, 4, 5):
            expected_part, opt_count, expected_group = "P5", 4, None
        elif idx in (6, 7):
            expected_part, opt_count, expected_group = "P6", 4, "g6"
        else:
            expected_part, opt_count, expected_group = "P7", 4, "g7"

        if q.get("part") != expected_part:
            errors.append(f"{label}.part must be {expected_part!r}, got {q.get('part')!r}")

        if expected_part == "P2":
            if not is_nonempty_str(q.get("prompt")):
                errors.append(f"{label}.prompt must be a non-empty string")
        else:
            stem = q.get("stem")
            if not is_nonempty_str(stem):
                errors.append(f"{label}.stem must be a non-empty string")
            elif expected_part == "P5" and "______" not in stem:
                errors.append(f"{label}.stem must contain '______'")

        if expected_group is not None and q.get("group") != expected_group:
            errors.append(f"{label}.group must be {expected_group!r}, got {q.get('group')!r}")

        options = q.get("options")
        if (
            not isinstance(options, list)
            or len(options) != opt_count
            or any(not is_nonempty_str(opt) for opt in options)
        ):
            errors.append(f"{label}.options must be a list of {opt_count} non-empty strings")

        answer = q.get("answer")
        if not is_strict_int(answer) or not (0 <= answer < opt_count):
            errors.append(f"{label}.answer must be an integer in 0..{opt_count - 1}, got {answer!r}")

        if not is_nonempty_str(q.get("explanation")):
            errors.append(f"{label}.explanation must be a non-empty string")

        validate_vocab(q.get("vocab"), label, errors)

    return errors


def validate_mp3_files(repo_root: Path, round_num: int) -> list[str]:
    errors: list[str] = []
    audio_dir = repo_root / "audio"
    for q_idx in (1, 2):
        path = audio_dir / f"r{round_num}-q{q_idx}.mp3"
        if not path.is_file():
            errors.append(f"Missing audio file: {path.relative_to(repo_root)}")
            continue
        size = path.stat().st_size
        if size <= MIN_MP3_BYTES:
            errors.append(f"Audio file too small ({size} bytes <= {MIN_MP3_BYTES}): {path.relative_to(repo_root)}")
            continue
        with path.open("rb") as handle:
            header = handle.read(3)
        valid_id3 = header == b"ID3"
        valid_sync = len(header) >= 2 and header[0] == 0xFF and (header[1] & 0xE0) == 0xE0
        if not (valid_id3 or valid_sync):
            errors.append(f"Invalid MP3 header ({header.hex()}): {path.relative_to(repo_root)}")
    return errors


def validate_candidate(quiz: Any, banks: dict[str, Any]) -> list[str]:
    errors = validate_round_schema(quiz, "candidate")
    if not isinstance(quiz, dict):
        return errors

    _, _, max_round = compute_counts(banks)
    scheduled = banks["SCHEDULED_BANK"]
    existing_dates = {r.get("date") for r in scheduled}

    round_num = quiz.get("round")
    if is_strict_int(round_num) and round_num <= max_round:
        errors.append(f"candidate: round ({round_num}) must be > current max round ({max_round})")

    date_str = quiz.get("date")
    if isinstance(date_str, str) and date_str in existing_dates:
        errors.append(f"candidate: date ({date_str}) already exists in SCHEDULED_BANK")

    return errors


def cmd_status(repo_root: Path) -> int:
    html = (repo_root / "index.html").read_text(encoding="utf-8")
    banks = parse_banks(html)
    total_rounds, total_questions, max_round = compute_counts(banks)
    scheduled = banks["SCHEDULED_BANK"]
    latest = scheduled[-1] if scheduled else None
    all_dates = [r.get("date") for r in scheduled if isinstance(r.get("date"), str)]
    recent_topics = [r.get("topic") for r in scheduled[-15:] if isinstance(r.get("topic"), str)]

    taipei_today_date = dt.datetime.now(TAIPEI_TZ).date()
    taipei_today = taipei_today_date.isoformat()
    taipei_tomorrow = (taipei_today_date + dt.timedelta(days=1)).isoformat()

    status = {
        "total_rounds": total_rounds,
        "total_questions": total_questions,
        "max_round": max_round,
        "next_round": max_round + 1,
        "latest_scheduled": (
            {
                "publishedOn": latest.get("publishedOn"),
                "date": latest.get("date"),
                "round": latest.get("round"),
                "topic": latest.get("topic"),
            }
            if latest
            else None
        ),
        "recent_topics": recent_topics,
        "all_scheduled_dates": all_dates,
        "taipei_today": taipei_today,
        "taipei_tomorrow": taipei_tomorrow,
        "already_scheduled_for_tomorrow": taipei_tomorrow in all_dates,
    }
    print(json.dumps(status, ensure_ascii=False, indent=2))
    return 0


def cmd_validate_only(repo_root: Path) -> int:
    html = (repo_root / "index.html").read_text(encoding="utf-8")
    readme = (repo_root / "README.md").read_text(encoding="utf-8")
    banks = parse_banks(html)
    total_rounds, total_questions, max_round = compute_counts(banks)
    scheduled = banks["SCHEDULED_BANK"]

    errors: list[str] = []
    seen_rounds: set[int] = set()
    seen_dates: set[str] = set()

    for entry in scheduled:
        round_id = entry.get("round") if isinstance(entry, dict) else "?"
        context = f"SCHEDULED_BANK[round={round_id}]"
        entry_errors = validate_round_schema(entry, context)
        errors.extend(entry_errors)
        if is_strict_int(round_id):
            if round_id in seen_rounds:
                errors.append(f"{context}: duplicate round number {round_id}")
            seen_rounds.add(round_id)
            errors.extend(validate_mp3_files(repo_root, round_id))
        date_str = entry.get("date") if isinstance(entry, dict) else None
        if isinstance(date_str, str):
            if date_str in seen_dates:
                errors.append(f"{context}: duplicate date {date_str}")
            seen_dates.add(date_str)

    readme_match = README_COUNT_RE.search(readme)
    if not readme_match:
        errors.append("README.md is missing a line matching '題庫共 <N> 回、<M> 題。'")
    else:
        readme_rounds = int(readme_match.group(1))
        readme_questions = int(readme_match.group(2))
        if readme_rounds != total_rounds or readme_questions != total_questions:
            errors.append(
                f"README.md reports {readme_rounds} rounds / {readme_questions} questions, "
                f"but index.html has {total_rounds} rounds / {total_questions} questions"
            )

    if errors:
        for err in errors:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1

    print(
        f"OK: {total_rounds} rounds ({total_questions} questions), "
        f"{len(scheduled)} scheduled rounds (max round {max_round}), "
        f"{len(scheduled) * 2} MP3 files valid, node --check passed, "
        f"README.md matches {total_rounds} 回、{total_questions} 題。"
    )
    return 0


def cmd_validate_json(repo_root: Path, json_path: Path) -> int:
    html = (repo_root / "index.html").read_text(encoding="utf-8")
    banks = parse_banks(html)
    quiz = json.loads(json_path.read_text(encoding="utf-8"))
    errors = validate_candidate(quiz, banks)
    if errors:
        for err in errors:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1
    print(f"OK: {json_path} is valid for round {quiz['round']} ({quiz['date']})")
    return 0


def cmd_append(repo_root: Path, json_path: Path) -> int:
    index_path = repo_root / "index.html"
    readme_path = repo_root / "README.md"
    original_html = index_path.read_text(encoding="utf-8")
    original_readme = readme_path.read_text(encoding="utf-8")

    banks = parse_banks(original_html)
    old_total_rounds, old_total_questions, _ = compute_counts(banks)

    quiz = json.loads(json_path.read_text(encoding="utf-8"))
    errors = validate_candidate(quiz, banks)
    if is_strict_int(quiz.get("round")) if isinstance(quiz, dict) else False:
        errors.extend(validate_mp3_files(repo_root, quiz["round"]))
    if errors:
        for err in errors:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1

    line = "    " + json.dumps(quiz, ensure_ascii=False, separators=(",", ":")) + ",\n"
    if "</script" in line.lower():
        print("ERROR: Serialized round JSON contains forbidden '</script' sequence", file=sys.stderr)
        return 1

    marker_idx = original_html.find(SCHEDULED_MARKER)
    if marker_idx == -1:
        print(f"ERROR: Could not find {SCHEDULED_MARKER!r} in index.html", file=sys.stderr)
        return 1
    close_idx = original_html.find(ARRAY_CLOSE_MARKER, marker_idx)
    if close_idx == -1:
        print("ERROR: Could not find closing '\\n  ];\\n' for SCHEDULED_BANK in index.html", file=sys.stderr)
        return 1

    insert_at = close_idx + 1  # Keep the newline before the new entry, insert before "  ];\n".
    updated_html = original_html[:insert_at] + line + original_html[insert_at:]

    expected_rounds = old_total_rounds + 1
    expected_questions = old_total_questions + len(quiz["questions"])
    updated_readme, count = README_COUNT_RE.subn(
        f"題庫共 {expected_rounds} 回、{expected_questions} 題。",
        original_readme,
        count=1,
    )
    if count != 1:
        print("ERROR: README.md is missing a line matching '題庫共 <N> 回、<M> 題。'", file=sys.stderr)
        return 1

    atomic_write_text(index_path, updated_html)
    try:
        verified_html = index_path.read_text(encoding="utf-8")
        new_banks = parse_banks(verified_html)
        new_total_rounds, new_total_questions, _ = compute_counts(new_banks)
        last = new_banks["SCHEDULED_BANK"][-1]
        if (
            new_total_rounds != expected_rounds
            or new_total_questions != expected_questions
            or last.get("round") != quiz["round"]
            or last.get("date") != quiz["date"]
        ):
            raise ValueError(
                f"Post-write verification mismatch: rounds={new_total_rounds} (expected {expected_rounds}), "
                f"questions={new_total_questions} (expected {expected_questions}), "
                f"last_round={last.get('round')}, last_date={last.get('date')}"
            )
    except BaseException:
        atomic_write_text(index_path, original_html)
        raise

    atomic_write_text(readme_path, updated_readme)
    summary = {
        "status": "added",
        "round": quiz["round"],
        "publishedOn": quiz["publishedOn"],
        "date": quiz["date"],
        "topic": quiz["topic"],
        "total_rounds": new_total_rounds,
        "total_questions": new_total_questions,
        "audio": [f"audio/r{quiz['round']}-q1.mp3", f"audio/r{quiz['round']}-q2.mp3"],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--status", action="store_true", help="Print bank status and Taipei dates as JSON")
    mode.add_argument("--validate-only", action="store_true", help="Validate index.html, MP3s, and README.md")
    mode.add_argument("--validate-json", type=Path, metavar="PATH", help="Validate a candidate round JSON file")
    mode.add_argument("round_json", nargs="?", type=Path, help="Validated round JSON to append to index.html")
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parent.parent
    try:
        if args.status:
            return cmd_status(repo_root)
        if args.validate_only:
            return cmd_validate_only(repo_root)
        if args.validate_json is not None:
            return cmd_validate_json(repo_root, args.validate_json)
        if args.round_json is not None:
            return cmd_append(repo_root, args.round_json)
        parser.error("Provide a mode flag or round JSON path")
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
