"""SDT Guided Emotional Reflection: participant-facing pilot web chat.

Run: python -m streamlit run app_luna.py
The prompt and API key are server-side only; participants never get a settings editor.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4
import streamlit as st
from dotenv import load_dotenv
from openai import APIConnectionError
from llm_connection import (
    DEFAULT_MODELS,
    KEY_SETTINGS,
    configured_model,
    configured_provider,
    create_llm_client,
    normalize_model,
)
from supabase import create_client
from session_flow import (
    CLOSING_MESSAGE,
    PAUSE_MESSAGE,
    PHASES,
    RELATED_EXPERIENCE_END_SECONDS,
    RELATED_EXPERIENCE_INVITE,
    SESSION_SECONDS,
    STOP_OUTCOMES,
    build_instructions,
    parse_reply,
    read_prompt,
    related_experience_focuses,
    reply_phases,
    response_format,
)

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")


def get_server_prompt() -> str:
    return read_prompt(ROOT)


LOG_DIR = ROOT / "logs"
PROMPT_VERSION = os.getenv("PROMPT_VERSION", "SDT_Timed_V3")
API_TIMEOUT_SECONDS = 60.0
CHAT_MAX_OUTPUT_TOKENS = 5000
SUMMARY_MAX_OUTPUT_TOKENS = 4000
TOKEN_LIMIT_RETRY_INCREMENT = 3000
API_MAX_ATTEMPTS = 2
CHAT_ERROR_MESSAGE = "응답을 생성하지 못했습니다. 한 번 더 말해주세요"


def make_greeting(participant: str) -> str:
    return (
        f"{participant}님, 안녕하세요! 오늘은 함께 {participant}님의 경험과 그때 느꼈던 감정을 살펴보려고 해요. "
        "자신의 감정을 조금 더 깊이 이해하고, 함께 마음의 부담을 덜어낼 수 있도록 "
        "솔직하고 편안하게 이야기를 나눠봐요.\n\n"
        "최근에 마음이 힘들거나 고민이 되었던 경험이나 상황이 있다면 편하게 이야기해 주시겠어요?"
    )

# No sidebar, prompt editor, API-key control, or researcher debug tools in participant UI.
st.set_page_config(
    page_title="감정 성찰",
    page_icon="💬",
    layout="centered",
    initial_sidebar_state="collapsed",
    menu_items={"Get Help": None, "Report a bug": None, "About": None},
)




def get_setting(name: str) -> str:
    """Read a server-side setting without exposing its value to participants."""
    try:
        value = st.secrets.get(name, "")
    except Exception:  # Local environments may not have a secrets file.
        value = ""
    return str(value or os.getenv(name, "")).strip()


try:
    PROVIDER = configured_provider(get_setting)
except ValueError:
    st.error("AI 연결 서비스 설정을 확인해 주세요. LLM_PROVIDER에는 openai 또는 openrouter를 사용합니다.")
    st.stop()
shared_model = get_setting("RESEARCH_MODEL")
MODEL = normalize_model(PROVIDER, shared_model) if shared_model else configured_model(PROVIDER, get_setting)
LLM_API_KEY = get_setting(KEY_SETTINGS[PROVIDER])


@st.cache_resource
def get_supabase():
    """Create a server-side client; fail clearly if deployment settings are absent."""
    url = get_setting("SUPABASE_URL").rstrip("/")
    secret_key = get_setting("SUPABASE_SECRET_KEY")
    if not url:
        raise RuntimeError("SUPABASE_URL is missing from Streamlit Secrets")
    if not secret_key:
        raise RuntimeError("SUPABASE_SECRET_KEY is missing from Streamlit Secrets")
    if not url.startswith("https://") or "/rest/v1" in url:
        raise ValueError("SUPABASE_URL must be the project's https://...supabase.co base URL")
    return create_client(url, secret_key)



def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")



def record(event_type: str, **fields: object) -> None:
    """Save each event immediately with a UTC timestamp and local fallback copy.

    Supabase is required for a successful session; the local copy is temporary
    and can disappear after Streamlit Community Cloud restarts or redeploys.
    """
    record_data = {
        "timestamp_utc": utc_now(),
        "event": event_type,
        "llm_provider": PROVIDER,
        "session_id": st.session_state.session_id,
        "participant_id": st.session_state.participant_id,
        **fields,
    }

    # Attempt a local copy *before* the cloud write so failed inserts are still
    # represented on the current server for short-term troubleshooting.
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        file_path = LOG_DIR / f"{st.session_state.session_id}.jsonl"
        with file_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record_data, ensure_ascii=False) + "\n")
    except OSError as exc:
        print(f"LOCAL LOG BACKUP ERROR: {type(exc).__name__}", flush=True)

    try:
        get_supabase().table("reflection_events").insert({
            "timestamp_utc": record_data["timestamp_utc"],
            "session_id": record_data["session_id"],
            "participant_id": record_data["participant_id"],
            "event": record_data["event"],
            "payload": record_data,
        }).execute()
    except Exception as exc:
        # Log the real error in Streamlit's server logs, but never print keys.
        error_message = str(exc)
        for setting_name in ("SUPABASE_SECRET_KEY", "OPENAI_API_KEY", "OPENROUTER_API_KEY"):
            secret = get_setting(setting_name)
            if secret:
                error_message = error_message.replace(secret, "[REDACTED]")
        print(
            "SUPABASE SAVE FAILED",
            f"event={event_type}",
            f"type={type(exc).__name__}",
            f"code={getattr(exc, 'code', None)}",
            f"message={error_message[:600]}",
            flush=True,
        )
        # Stop further participation if research records cannot be preserved.
        if st.session_state.status == "active":
            st.session_state.status = "storage_error"
        st.error("실험 기록 저장에 실패했습니다. 연구자에게 알려 주세요.")
        st.stop()

    if event_type == "session_start":
        print("SUPABASE SAVE OK: session_start", flush=True)


def elapsed_seconds() -> float:
    return max(0.0, time.time() - st.session_state.started_at)


def finish(reason: str) -> None:
    if st.session_state.status != "active":
        return
    if reason == "time_limit" and elapsed_seconds() < SESSION_SECONDS:
        return
    record("session_end", reason=reason, elapsed_seconds=round(elapsed_seconds(), 3), turns=len(st.session_state.messages))
    st.session_state.end_reason = reason
    st.session_state.status = "ended"


class ResponseGenerationError(ValueError):
    def __init__(self, reason: str, retryable: bool = True):
        super().__init__(reason)
        self.reason = reason
        self.retryable = retryable


def is_retryable(exc: Exception) -> bool:
    if isinstance(exc, ResponseGenerationError):
        return exc.retryable
    if isinstance(exc, APIConnectionError):
        return True
    status_code = getattr(exc, "status_code", None)
    return isinstance(status_code, int) and (status_code in (408, 409, 429) or status_code >= 500)


def generate_reply(phase: int):
    mode = "final_summary" if phase == 4 else "free_conversation"
    max_tokens = SUMMARY_MAX_OUTPUT_TOKENS if phase == 4 else CHAT_MAX_OUTPUT_TOKENS
    extra = {"provider": {"data_collection": "deny"}} if PROVIDER == "openrouter" else None
    # Replay what the model returned while keeping the visible transcript separate.
    history = [
        {"role": message["role"], "content": message.get("model_content", message["content"])}
        for message in st.session_state.messages
    ]
    explored_discrepancy = any(
        message.get("phase") == 2 and message.get("focus") in ("discrepancy_emotion", "external_context")
        for message in st.session_state.messages
    )
    allowed = reply_phases(phase, explored_discrepancy)
    previous_focuses = {message["focus"] for message in st.session_state.messages if "focus" in message}

    for attempt in range(1, API_MAX_ATTEMPTS + 1):
        result = None
        status = None
        incomplete_reason = None
        elapsed = elapsed_seconds()
        if phase != 4 and elapsed >= SESSION_SECONDS:
            raise ResponseGenerationError("summary_due", retryable=False)
        related_focuses = related_experience_focuses(elapsed, previous_focuses)
        instructions = build_instructions(
            st.session_state.prompt_content, phase, allowed, related_focuses=related_focuses,
        )
        structured_output = {}
        if MODEL == DEFAULT_MODELS[PROVIDER]:
            structured_output = {
                "text": {"format": response_format(phase, allowed, related_focuses=related_focuses)}
            }
        try:
            with create_llm_client(PROVIDER, LLM_API_KEY, timeout=API_TIMEOUT_SECONDS) as client:
                result = client.responses.create(
                    model=MODEL,
                    instructions=instructions,
                    input=history,
                    store=False,
                    max_output_tokens=max_tokens,
                    extra_body=extra,
                    **structured_output,
                )
            status = getattr(result, "status", None)
            incomplete_reason = getattr(getattr(result, "incomplete_details", None), "reason", None)
            if status == "incomplete":
                raise ResponseGenerationError("incomplete_response", retryable=incomplete_reason != "content_filter")
            if status not in (None, "completed"):
                raise ResponseGenerationError("non_completed_response", retryable=False)
            content = (result.output_text or "").strip()
            if not content:
                raise ResponseGenerationError("empty_output")
            try:
                reply = parse_reply(content, phase, allowed, related_focuses=related_focuses)
                if reply[3] == RELATED_EXPERIENCE_INVITE and elapsed_seconds() > RELATED_EXPERIENCE_END_SECONDS:
                    raise ValueError("Related-experience invitation arrived after the permitted window")
            except ValueError as exc:
                raise ResponseGenerationError("invalid_sdt_response") from exc
        except Exception as exc:
            will_retry = (
                attempt < API_MAX_ATTEMPTS
                and is_retryable(exc)
                and (phase == 4 or elapsed_seconds() < SESSION_SECONDS)
            )
            usage = getattr(result, "usage", None)
            output_details = getattr(usage, "output_tokens_details", None)
            response_error = getattr(result, "error", None)
            # Store diagnostic metadata without raw errors or conversation excerpts.
            record(
                "api_error", phase=phase, mode=mode, attempt=attempt, max_attempts=API_MAX_ATTEMPTS,
                will_retry=will_retry, elapsed_seconds=round(elapsed_seconds(), 3),
                error_type=type(exc).__name__, failure_reason=getattr(exc, "reason", None),
                status_code=getattr(exc, "status_code", None),
                error_code=getattr(exc, "code", None) or getattr(response_error, "code", None),
                request_id=getattr(exc, "request_id", None) or getattr(result, "_request_id", None),
                response_id=getattr(result, "id", None), response_status=status,
                incomplete_reason=incomplete_reason,
                input_tokens=getattr(usage, "input_tokens", None),
                output_tokens=getattr(usage, "output_tokens", None),
                reasoning_tokens=getattr(output_details, "reasoning_tokens", None),
                max_output_tokens=max_tokens, timeout_seconds=API_TIMEOUT_SECONDS,
            )
            if not will_retry:
                raise
            if status == "incomplete" and incomplete_reason == "max_output_tokens":
                max_tokens += TOKEN_LIMIT_RETRY_INCREMENT
        else:
            if attempt > 1:
                record(
                    "api_retry_success", phase=phase, mode=mode, attempt=attempt,
                    response_id=result.id, elapsed_seconds=round(elapsed_seconds(), 3),
                    max_output_tokens=max_tokens,
                )
            return result, reply


def save_assistant(answer: str, result, phase: int, focus: str, *, outcome: str) -> None:
    usage = getattr(result, "usage", None)
    record(
        "message", role="assistant", phase=phase, focus=focus, mode="final_summary" if phase == 4 else "free_conversation",
        elapsed_seconds=round(elapsed_seconds(), 3), text=answer, response_id=getattr(result, "id", None),
        input_tokens=getattr(usage, "input_tokens", None),
        output_tokens=getattr(usage, "output_tokens", None),
    )
    if outcome in ("pause", *STOP_OUTCOMES):
        model_content = json.dumps({"phase": phase, "reply": answer, "outcome": outcome, "focus": focus}, ensure_ascii=False)
    else:
        model_content = result.output_text.strip()
    st.session_state.messages.append({
        "role": "assistant", "content": answer, "phase": phase, "focus": focus,
        "model_content": model_content,
    })


def acknowledge_pause(phase: int, result) -> None:
    save_assistant(PAUSE_MESSAGE, result, phase, "none", outcome="pause")
    st.rerun()


def finalize_session() -> None:
    if st.session_state.status != "active" or elapsed_seconds() < SESSION_SECONDS:
        return
    if not st.session_state.get("summary_started", False):
        record("phase_change", phase=4, phase_name=PHASES[4], elapsed_seconds=round(elapsed_seconds(), 3))
        st.session_state.last_phase = 4
        st.session_state.summary_started = True

    with st.spinner("함께 나눈 이야기를 정리하고 있어요..."):
        try:
            result, (_, answer, outcome, focus) = generate_reply(4)
        except Exception:
            st.session_state.summary_error = True
            st.rerun()

    if answer:
        save_assistant(answer, result, 4, focus, outcome=outcome)
    st.session_state.summary_error = False
    finish("time_limit" if outcome == "summary_complete" else outcome)
    st.rerun()


@st.fragment(run_every="1s")
def show_clock() -> None:
    if st.session_state.status != "active":
        return
    remaining = max(0, math.ceil(SESSION_SECONDS - elapsed_seconds()))
    st.markdown(f"**남은 시간: {remaining // 60:02d}:{remaining % 60:02d}**")
    if remaining == 0 and not st.session_state.get("summary_error", False):
        st.rerun()


st.title("감정 성찰")

if "status" not in st.session_state:
    st.session_state.status = "not_started"
    st.session_state.messages = []

if st.session_state.status == "not_started":
    st.write("연구자로부터 안내를 받은 뒤, 참가자 ID를 입력하고 성찰을 시작해 주세요.")
    with st.form("entry_form"):
        participant = st.text_input("참가자 ID", placeholder="예: P001", max_chars=32)
        consent_confirmed = st.checkbox("연구 설명을 듣고 동의 절차를 완료했습니다.")
        submitted = st.form_submit_button("성찰 시작", type="primary")

    if submitted:
        participant = participant.strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{2,32}", participant):
            st.error("참가자 ID는 영문·숫자·밑줄·하이픈을 사용해 2~32자로 입력해 주세요.")
        elif not consent_confirmed:
            st.error("연구 안내 및 동의 절차를 먼저 완료해 주세요.")
        elif not LLM_API_KEY:
            st.error("챗봇 연결 설정이 완료되지 않았습니다. 연구자에게 알려 주세요.")
        elif not get_server_prompt():
            st.error("챗봇 설정이 완료되지 않았습니다. 연구자에게 알려 주세요.")
        else:
            prompt = get_server_prompt()
            st.session_state.session_id = str(uuid4())
            st.session_state.participant_id = participant
            st.session_state.started_at = time.time()
            st.session_state.prompt_content = prompt
            st.session_state.messages = []
            st.session_state.last_phase = 1
            st.session_state.summary_started = False
            st.session_state.summary_error = False
            # Start the experiment only after session_start was saved.
            record(
                "session_start",
                provider=PROVIDER,
                model=MODEL,
                prompt_version=PROMPT_VERSION,
                prompt_sha256=hashlib.sha256(
                    prompt.encode("utf-8")
                ).hexdigest(),
                planned_duration_seconds=SESSION_SECONDS,
            )

            st.session_state.status = "active"
            greeting = make_greeting(participant)
            record(
                "message", role="assistant", phase=1, mode="free_conversation",
                elapsed_seconds=round(elapsed_seconds(), 3), text=greeting,
            )
            st.session_state.messages.append({"role": "assistant", "content": greeting})
            st.rerun()

else:
    if st.session_state.status == "active":
        if elapsed_seconds() < SESSION_SECONDS:
            show_clock()
        else:
            st.markdown("**남은 시간: 00:00**")

    for message in st.session_state.messages:
        with st.chat_message(message["role"]):
            st.write(message["content"])

    if st.session_state.status == "ended":
        if st.session_state.get("end_reason") in STOP_OUTCOMES:
            st.info("성찰이 중단되었습니다. 연구자의 안내를 받아 주세요.")
        else:
            st.success(CLOSING_MESSAGE + "\n\n성찰이 종료되었습니다. 연구자의 다음 안내에 따라 주세요.")
    elif st.session_state.status == "storage_error":
        st.error("기록 저장 오류로 성찰이 중지되었습니다. 연구자에게 알려 주세요.")
    elif elapsed_seconds() >= SESSION_SECONDS:
        if st.session_state.get("summary_error", False):
            st.error("최종 요약을 생성하지 못했습니다. 연구자에게 알려 주세요.")
            if st.button("최종 요약 다시 시도", key="retry_summary"):
                finalize_session()
        else:
            finalize_session()
    else:
        phase = min(st.session_state.last_phase, 3)
        user_text = st.chat_input("메시지를 입력하세요", max_chars=4000)
        if user_text:
            if elapsed_seconds() >= SESSION_SECONDS:
                st.rerun()
            st.session_state.messages.append({"role": "user", "content": user_text})
            record(
                "message", role="user", phase=phase, mode="free_conversation",
                elapsed_seconds=round(elapsed_seconds(), 3), text=user_text,
            )
            with st.chat_message("user"):
                st.write(user_text)

            with st.spinner("답변 작성 중..."):
                try:
                    result, (next_phase, answer, outcome, focus) = generate_reply(phase)
                except Exception:
                    if elapsed_seconds() >= SESSION_SECONDS:
                        st.rerun()
                    st.error(CHAT_ERROR_MESSAGE)
                    st.stop()

            if elapsed_seconds() >= SESSION_SECONDS and outcome not in STOP_OUTCOMES:
                record(
                    "response_not_shown", response_id=result.id, reason="summary_due",
                    elapsed_seconds=round(elapsed_seconds(), 3),
                )
                st.rerun()

            if outcome == "pause":
                acknowledge_pause(phase, result)

            if next_phase != phase:
                record(
                    "phase_change", phase=next_phase, phase_name=PHASES[next_phase],
                    elapsed_seconds=round(elapsed_seconds(), 3),
                )
            st.session_state.last_phase = next_phase
            if answer:
                save_assistant(answer, result, next_phase, focus, outcome=outcome)
                with st.chat_message("assistant"):
                    st.write(answer)
            if outcome in STOP_OUTCOMES:
                finish(outcome)
                st.rerun()
