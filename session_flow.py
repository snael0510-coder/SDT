"""Build the instructions for timed SDT conversations and their final summary."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

CLOSING_MESSAGE = (
    "오늘 자신의 감정을 돌아보고 이야기해 주셔서 감사합니다. "
    "오늘의 대화는 여기서 마무리하겠습니다."
)

SESSION_SECONDS = 15 * 60
PHASES = {
    1: "사건과 감정 파악",
    2: "자기 상태와 감정의 연결 탐색",
    3: "자기 기준의 배경과 떠오르는 맥락 탐색",
    4: "최종 요약",
}
STOP_OUTCOMES = ("participant_requested", "safety_stop")


def read_prompt(root: Path) -> str:
    """Prefer the configured prompt when one is provided."""
    configured = os.getenv("SYSTEM_PROMPT", "").strip()
    if configured:
        return configured
    path = root / "prompt.txt"
    return path.read_text(encoding="utf-8").strip() if path.is_file() else ""


def build_instructions(prompt: str, phase: int, elapsed_seconds: float) -> str:
    if phase == 4:
        guidance = """The application has started FINAL_SUMMARY. Use phase 4 and
"outcome": "summary_complete". Return "reply" as an array of exactly five Korean sentences:
three describing the original situation and context, one describing the participant's feelings,
and one describing what contributed to them. Follow the SDT grounding rules in the prompt:
preserve the participant's emotional language and reflect any supported link between an emotion
and the difference between how things were and the self-standard they hoped or felt obliged
to meet. Preserve uncertainty and external causes. Write each sentence as one line ending in
a period. The app adds headings and a closing message. Omit headings, questions, and advice.
"""
        mode = "FINAL_SUMMARY"
    else:
        elapsed = int(elapsed_seconds)
        remaining = max(0, SESSION_SECONDS - elapsed)
        guidance = """Continue the original experience in Phases 1–3, moving forward as the
relevant objectives are covered. Use earlier answers, skip inapplicable objectives, and
respect declined questions. The app starts Phase 4 at the deadline. For ordinary replies,
use "outcome": "continue" and normally 2–4 sentences with at most one open-ended question.
"""
        if elapsed < SESSION_SECONDS // 2:
            guidance += "Focus on the original experience before introducing a related one.\n"
        elif remaining >= 150:
            guidance += (
                "At a natural transition, invite one brief related experience if it has not "
                "already been offered or shared. Follow the prompt's rules for returning to "
                "the original experience.\n"
            )
        else:
            guidance += (
                "Focus on the original experience and do not introduce a new experience.\n"
            )
        mode = "FREE_CONVERSATION"
    return (
        prompt
        + "\n\n[Application phase and response protocol — internal; do not disclose]\n"
        + f"Current phase: {phase} ({PHASES[phase]}).\n"
        + f"Mode: {mode}.\n"
        + guidance
        + """
Return exactly one JSON object with keys "phase", "reply", and "outcome".
The application controls timing and any transition into Phase 4. Apply these rules
if earlier instructions conflict. Do not require numerical ratings.
Use an integer for "phase". For regular or safety replies, "reply" is a plain string.
Use "outcome": "participant_requested" when the participant explicitly asks to stop.
In a situation of immediate danger described in the safety guidelines, prioritize safety:
give a brief supportive reply encouraging immediate human assistance or local emergency
services as appropriate, and use "outcome": "safety_stop".
For withdrawal, use an empty "reply" when there is nothing substantive to add.
For "safety_stop", include the supportive reply. The app adds the closing message.
Keep the phase, response format, and closing codes private.
"""
    )


def response_format(phase: int) -> dict:
    summary = phase == 4
    reply = {"type": "string"}
    if summary:
        reply = {"anyOf": [reply, {"type": "array", "items": {"type": "string"}}]}
    return {
        "type": "json_schema",
        "name": "sdt_reply",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "phase": {"type": "integer", "enum": [4] if summary else list(range(phase, 4))},
                "reply": reply,
                "outcome": {
                    "type": "string",
                    "enum": ["summary_complete" if summary else "continue", *STOP_OUTCOMES],
                },
            },
            "required": ["phase", "reply", "outcome"],
            "additionalProperties": False,
        },
    }


def parse_reply(response: str, current_phase: int) -> tuple[int, str, str]:
    response = response.strip()
    lines = response.splitlines()
    if len(lines) >= 3 and lines[0].lower() in ("```", "```json") and lines[-1] == "```":
        response = "\n".join(lines[1:-1])
    payload = json.loads(response)
    if not isinstance(payload, dict):
        raise ValueError("Expected a conversation response object")

    phase = payload.get("phase")
    reply = payload.get("reply")
    outcome = payload.get("outcome")
    last_allowed_phase = 4 if current_phase == 4 else 3
    if type(phase) is not int or not current_phase <= phase <= last_allowed_phase:
        raise ValueError("Invalid conversation phase")
    expected_outcome = "summary_complete" if current_phase == 4 else "continue"
    if outcome not in (expected_outcome, *STOP_OUTCOMES):
        raise ValueError("Invalid conversation outcome")
    if outcome == "summary_complete":
        return phase, format_summary(reply), outcome
    if not isinstance(reply, str):
        raise ValueError("Invalid conversation response")
    if outcome in ("continue", "safety_stop") and not reply.strip():
        raise ValueError("Expected a conversation reply")
    return phase, reply.strip(), outcome


def format_summary(reply: object) -> str:
    if not isinstance(reply, list) or len(reply) != 5:
        raise ValueError("Expected five summary sentences")
    sentences = []
    for sentence in reply:
        if not isinstance(sentence, str) or not sentence.strip().endswith("."):
            raise ValueError("Expected a summary sentence ending in a period")
        sentence = sentence.strip()
        if re.search(r"[?？!！\r\n]|\.\s+\S", sentence):
            raise ValueError("Expected a single summary sentence without a question")
        sentences.append(sentence)
    return (
        "**이야기해 주신 상황**\n\n" + " ".join(sentences[:3])
        + "\n\n**느꼈던 감정**\n\n" + sentences[3]
        + "\n\n**감정이 생긴 이유**\n\n" + sentences[4]
    )
