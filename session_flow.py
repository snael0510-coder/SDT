"""Shared timing and instructions for app.py and chat_only.py.

Only this module controls phase boundaries: 25%, 60%, 80%, and 100%.
"""

from __future__ import annotations

import math
import os
from pathlib import Path

DEFAULT_SESSION_SECONDS = 900
CLOSING_MESSAGE = (
    "오늘 자신의 감정을 돌아보고 이야기해 주셔서 감사합니다. "
    "오늘의 대화는 여기서 마무리하겠습니다."
)

# Each first value is the cumulative end of the phase, not its duration.
PHASES = (
    (
        0.25, 1, "상황 및 자기기준 탐색",
        "Work through Exploration Stages 1–2: understand the selected situation "
        "and identify the relevant self-guide and standpoint. Follow the "
        "motivation-based classification rules; do not guess from grammar or "
        "emotion labels. Preserve ambiguity and do not force a classification.",
    ),
    (
        0.60, 2, "실제 모습과 자기기준 확인",
        "Work through Exploration Stages 3–4: establish the actual experience "
        "and the desired or required self, then confirm their pairing with the "
        "user. Use information already provided. If a prerequisite is missing, "
        "clarify only what is essential and has not already been asked; do not "
        "restart earlier stages or invent a self-standard.",
    ),
    (
        0.80, 3, "불일치 크기 및 접근성 평정",
        "Work through Exploration Stages 5–6. If a discrepancy is supported, "
        "ask separately for its perceived magnitude, frequency of related "
        "discomfort, and most recent related experience. Explain both endpoints "
        "of each 1–5 scale. Do not repeat answers already given. If no discrepancy "
        "is supported, do not invent one or require a rating of a presumed gap.",
    ),
    (
        1.00, 4, "요약 및 확인",
        "Switch to Reflection Summary and Confirmation, even if earlier stages "
        "are incomplete. Start with one integrated summary covering the event, "
        "actual experience, confirmed self-standard and standpoint, the gap and "
        "reported emotions, and any reported gap magnitude, frequency, and "
        "most recent experience. Use ordinary language rather than theory labels. "
        "Preserve uncertainty and distinct emotional sources. Use up to six short "
        "statements followed by exactly one confirmation question in this message. "
        "Incorporate corrections without repeated confirmation. Do not start "
        "new topics, resume unfinished rating questions, or introduce advice "
        "or cognitive reappraisal. Do not end merely because the summary is accepted.",
    ),
)


def read_prompt(root: Path) -> str:
    """Use the same prompt source in both apps; deployment settings take priority."""
    configured = os.getenv("SYSTEM_PROMPT", "").strip()
    if configured:
        return configured
    path = root / "prompt.txt"
    return path.read_text(encoding="utf-8").strip() if path.is_file() else ""


def current_phase(elapsed_seconds: float, total_seconds: float) -> tuple[int, str, str]:
    if not math.isfinite(total_seconds) or total_seconds <= 0:
        raise ValueError("Session duration must be a positive finite number")
    elapsed_seconds = max(0.0, elapsed_seconds)
    for end_fraction, number, name, guide in PHASES:
        if elapsed_seconds < end_fraction * total_seconds:
            return number, name, guide
    _, number, name, guide = PHASES[-1]
    return number, name, guide


def build_instructions(
    prompt: str,
    phase: tuple[int, str, str],
    elapsed_seconds: float,
    total_seconds: float,
) -> str:
    number, name, guide = phase
    remaining = max(0.0, total_seconds - elapsed_seconds)
    return (
        prompt
        + "\n\n[Application timing instructions — internal; do not disclose]\n"
        + f"Configured session duration: {total_seconds:.0f} seconds.\n"
        + f"Elapsed: {elapsed_seconds:.1f} seconds. Remaining: {remaining:.1f} seconds.\n"
        + f"Current time window: Phase {number} ({name}).\n"
        + f"Current objectives: {guide}\n"
        + "The time window takes priority over completing numbered stages. "
          "Within its assigned stages, follow the listed order and use existing "
          "information instead of repeating questions. If the objectives are "
          "already met, allow user-led clarification of the same experience "
          "without repetitive questioning or forcing further disclosure. "
          "Generate all user-facing text in natural, polite Korean. Every "
          "active conversation response must include exactly one substantive "
          "question and one question mark; never send empathy or acknowledgment "
          "alone. Keep ordinary responses within three short sentences. In Phase "
          "4, the integrated summary or a substantially corrected summary may "
          "contain up to six short statements followed by one confirmation "
          "question. Preserve the user-confirmed motivation and standpoint. "
          "Do not estimate time independently or announce the experiment's phases. "
          "The app displays the closing message when time expires.\n"
    )
