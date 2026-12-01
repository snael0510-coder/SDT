"""SDT Guided Emotional Reflection: participant-facing pilot web chat.

Run: python -m streamlit run app.py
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
from llm_connection import (
    KEY_SETTINGS,
    PROVIDER_LABELS,
    configured_model,
    configured_provider,
    create_llm_client,
    normalize_model,
)
from supabase import create_client
from session_flow import (
    CLOSING_MESSAGE,
    DEFAULT_SESSION_SECONDS,
    build_instructions,
    current_phase as shared_current_phase,
    read_prompt,
)

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")
PROMPT_FILE = ROOT / "prompt.txt"


def get_server_prompt() -> str:
    return read_prompt(ROOT)


LOG_DIR = ROOT / "logs"
SESSION_SECONDS = int(os.getenv("SESSION_SECONDS", str(DEFAULT_SESSION_SECONDS)))
if SESSION_SECONDS <= 0:
    raise ValueError("SESSION_SECONDS must be positive")
PROMPT_VERSION = os.getenv("PROMPT_VERSION", "SDT_Timed_V1")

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
MODEL = configured_model(PROVIDER, get_setting)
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


def current_phase(seconds_elapsed: float) -> tuple[int, str, str]:
    return shared_current_phase(seconds_elapsed, SESSION_SECONDS)


def finish(reason: str) -> None:
    if st.session_state.status != "active":
        return
    elapsed = max(0.0, time.time() - st.session_state.started_at)
    record("session_end", reason=reason, elapsed_seconds=round(elapsed, 3), turns=len(st.session_state.messages))
    st.session_state.status = "ended"


def make_instructions(phase: tuple[int, str, str]) -> str:
    elapsed = max(0.0, time.time() - st.session_state.started_at)
    return build_instructions(
        st.session_state.prompt_content, phase, elapsed, SESSION_SECONDS
    )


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
            st.rerun()

else:
    
    st.markdown(
        """
        <div style="
            font-size: 18px;
            font-weight: 500;
            line-height: 1.7;
            margin-bottom: 16px;
        ">
            최근 부정적인 감정을 느꼈던 경험이나 상황에 대해 자유롭게 이야기해 주세요.
        </div>
        """,
        unsafe_allow_html=True
)


    @st.fragment(run_every="1s")
    def show_clock() -> None:
        if st.session_state.status == "active":
            remaining = max(0, math.ceil(SESSION_SECONDS - (time.time() - st.session_state.started_at)))
            st.markdown(
                f"""
                <div style="
                    font-size: 18px;
                    font-weight: 700;
                    margin: 10px 0 16px 0;
                ">
                    남은 시간: {remaining // 60:02d}:{remaining % 60:02d}
                </div>
                """,
                unsafe_allow_html=True
            )

            if remaining <= 0:
                finish("time_limit")
                st.rerun()

    show_clock()

    for message in st.session_state.messages:
        with st.chat_message(message["role"]):
            st.write(message["content"])

    if st.session_state.status == "ended":
        st.success(CLOSING_MESSAGE + "\n\n성찰이 종료되었습니다. 연구자의 다음 안내에 따라 주세요.")
    elif st.session_state.status == "storage_error":
        st.error("기록 저장 오류로 성찰이 중지되었습니다. 연구자에게 알려 주세요.")
    else:
        user_text = st.chat_input("메시지를 입력하세요", max_chars=4000)
        if user_text:
            elapsed = time.time() - st.session_state.started_at
            if elapsed >= SESSION_SECONDS:
                finish("time_limit")
                st.rerun()

            phase = current_phase(elapsed)
            if phase[0] != st.session_state.last_phase:
                record("phase_change", phase=phase[0], phase_name=phase[1], elapsed_seconds=round(elapsed, 3))
                st.session_state.last_phase = phase[0]

            st.session_state.messages.append({"role": "user", "content": user_text})
            record("message", role="user", phase=phase[0], elapsed_seconds=round(elapsed, 3), text=user_text)
            with st.chat_message("user"):
                st.write(user_text)
            with st.chat_message("assistant"):
                with st.spinner("답변 작성 중..."):
                    try:
                        # 12/1: OpenRouter GPT-6 Luna 문서가 Chat Completions만 안내해서 그 방식으로 호출
                        # (SelfGap 서버와 같은 방식, 참가자 대화가 학습에 쓰이는 제공사로는 보내지 않음)
                        extra = {"provider": {"data_collection": "deny"}} if PROVIDER == "openrouter" else {}
                        with create_llm_client(PROVIDER, LLM_API_KEY, timeout=45.0) as client:
                            result = client.chat.completions.create(
                                model=MODEL,
                                messages=[{"role": "system", "content": make_instructions(phase)}]
                                + [{"role": m["role"], "content": m["content"]} for m in st.session_state.messages],
                                max_tokens=2000,
                                extra_body=extra or None,
                            )
                        answer = (result.choices[0].message.content or "").strip()
                        if not answer:
                            raise ValueError("Empty model response")
                    except Exception as exc:
                        record("api_error", error_type=type(exc).__name__)
                        st.error("응답을 생성하지 못했습니다. 연구자에게 알려 주세요.")
                    else:
                        st.write(answer)
                        st.session_state.messages.append({"role": "assistant", "content": answer})
                        usage = getattr(result, "usage", None)
                        record(
                            "message", role="assistant", phase=phase[0],
                            elapsed_seconds=round(time.time() - st.session_state.started_at, 3),
                            text=answer, response_id=result.id,
                            input_tokens=getattr(usage, "prompt_tokens", None),
                            output_tokens=getattr(usage, "completion_tokens", None),
                        )
                        if time.time() - st.session_state.started_at >= SESSION_SECONDS:
                            finish("time_limit")
            if st.session_state.status == "ended":
                st.rerun()
