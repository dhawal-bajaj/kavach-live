"""Gemini Live API bidirectional orchestrator following Google Cloud Best Practices.

Implements:
- Both Channel 1 (Browser 16kHz PCM) and Channel 2 (Twilio 8kHz mu-law <-> 16kHz/24kHz PCM)
- Transparent Session Resumption (SessionResumptionConfig + 1-based replay buffer + go_away)
- ContextWindowCompressionConfig + usage_metadata live INR cost telemetry
- Automatic VAD + Noisy Mode (Manual ActivityStart / ActivityEnd)
- Language lock + custom_vocabulary ASR biasing
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
from collections import deque
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

try:
    import audioop
except ImportError:  # pragma: no cover - audioop-lts provides audioop on Python >=3.13
    import audioop_lts as audioop  # type: ignore

from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from websockets.exceptions import ConnectionClosed

from backend.config import (
    GEMINI_API_KEY,
    GEMINI_LIVE_MODEL,
    GOOGLE_CLOUD_LOCATION,
    GOOGLE_CLOUD_PROJECT,
    USE_VERTEXAI,
)
from backend.database import update_case_fields
from backend.prompts import BANKING_CUSTOM_VOCAB, LANGUAGE_PROFILES, build_system_instruction
from backend.session_hub import hub
from backend.tools import execute_tool

logger = logging.getLogger("kavachlive.live")

USD_TO_INR = 86.0
RATE_AUDIO_IN_PER_1M = 3.00
RATE_AUDIO_OUT_PER_1M = 12.00
RATE_TEXT_IN_PER_1M = 0.75
RATE_TEXT_OUT_PER_1M = 4.50


@dataclass
class BufferedOutbound:
    index: int
    kind: str  # "audio" | "text" | "activity_start" | "activity_end"
    payload: Any


def _estimate_cost_inr(usage: types.UsageMetadata) -> tuple[dict[str, int], float]:
    prompt_tokens = int(usage.prompt_token_count or 0)
    resp_tokens = int(usage.response_token_count or 0)
    total_tokens = int(usage.total_token_count or (prompt_tokens + resp_tokens))

    audio_in = 0
    text_in = 0
    for d in (usage.prompt_tokens_details or []):
        mod = str(getattr(d, "modality", "")).upper()
        cnt = int(getattr(d, "token_count", 0) or 0)
        if "AUDIO" in mod:
            audio_in += cnt
        else:
            text_in += cnt
    if audio_in == 0 and text_in == 0:
        audio_in = prompt_tokens

    audio_out = 0
    text_out = 0
    for d in (usage.response_tokens_details or []):
        mod = str(getattr(d, "modality", "")).upper()
        cnt = int(getattr(d, "token_count", 0) or 0)
        if "AUDIO" in mod:
            audio_out += cnt
        else:
            text_out += cnt
    if audio_out == 0 and text_out == 0:
        audio_out = resp_tokens

    usd = (
        (audio_in / 1_000_000) * RATE_AUDIO_IN_PER_1M
        + (audio_out / 1_000_000) * RATE_AUDIO_OUT_PER_1M
        + (text_in / 1_000_000) * RATE_TEXT_IN_PER_1M
        + (text_out / 1_000_000) * RATE_TEXT_OUT_PER_1M
    )
    breakdown = {
        "prompt_tokens": prompt_tokens,
        "response_tokens": resp_tokens,
        "total_tokens": total_tokens,
        "audio_in_tokens": audio_in,
        "audio_out_tokens": audio_out,
    }
    return breakdown, round(usd * USD_TO_INR, 3)


class KavachLiveBridge:
    """Manages a resilient Gemini Live API session with session resumption & tool execution."""

    def __init__(
        self,
        session_id: str,
        channel: str,
        language_key: str,
        customer_context: str,
        on_audio_out: Callable[[bytes], Awaitable[None]],
        on_interrupt: Callable[[], Awaitable[None]],
        caller_from_number: str | None = None,
        recipient_email: str | None = None,
        noisy_mode: bool = False,
    ) -> None:
        self.session_id = session_id
        self.channel = channel
        self.language_key = language_key if language_key in LANGUAGE_PROFILES else "hi-IN"
        self.customer_context = customer_context
        self.on_audio_out = on_audio_out
        self.on_interrupt = on_interrupt
        self.caller_from_number = caller_from_number
        self.recipient_email = recipient_email
        self.noisy_mode = noisy_mode

        self.client = self._create_client()
        self.session: Any = None
        self.session_handle: str | None = None
        self._msg_index = 1  # Best Practices: must start at 1 (0 means non-resumable)
        self._replay_buffer: deque[BufferedOutbound] = deque(maxlen=400)
        self._send_lock = asyncio.Lock()
        self._closed = False
        self._reconnect_requested = asyncio.Event()
        self._cumulative_inr = 0.0
        self._cumulative_tokens = 0
        self._twilio_rate_state_in = None
        self._twilio_rate_state_out = None
        self._input_turn_buf = ""
        self._output_turn_buf = ""

    def _create_client(self) -> genai.Client:
        if USE_VERTEXAI:
            return genai.Client(
                vertexai=True,
                project=GOOGLE_CLOUD_PROJECT,
                location=GOOGLE_CLOUD_LOCATION,
            )
        return genai.Client(api_key=GEMINI_API_KEY)

    def _build_config(self) -> types.LiveConnectConfig:
        profile = LANGUAGE_PROFILES[self.language_key]
        si_text = build_system_instruction(
            language_key=self.language_key,
            channel=self.channel,
            customer_context=self.customer_context,
        )
        realtime_cfg = (
            types.RealtimeInputConfig(
                automatic_activity_detection=types.AutomaticActivityDetection(disabled=True)
            )
            if self.noisy_mode
            else types.RealtimeInputConfig(
                automatic_activity_detection=types.AutomaticActivityDetection(disabled=False)
            )
        )
        return types.LiveConnectConfig(
            response_modalities=[types.Modality.AUDIO],
            system_instruction=types.Content(parts=[types.Part.from_text(text=si_text)]),
            tools=[types.Tool(function_declarations=list(
                __import__("backend.prompts", fromlist=["TOOL_DECLARATIONS"]).TOOL_DECLARATIONS
            ))],
            speech_config=types.SpeechConfig(
                language_code=profile["speech_code"],
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name="Aoede")
                ),
            ),
            input_audio_transcription=types.AudioTranscriptionConfig(
                language_codes=profile["transcription_codes"],
                custom_vocabulary=BANKING_CUSTOM_VOCAB,
            ),
            output_audio_transcription=types.AudioTranscriptionConfig(
                language_codes=profile["transcription_codes"],
            ),
            session_resumption=types.SessionResumptionConfig(
                handle=self.session_handle,
                transparent=True,
            ),
            context_window_compression=types.ContextWindowCompressionConfig(
                trigger_tokens=100_000,
                sliding_window=types.SlidingWindow(target_tokens=4_000),
            ),
            realtime_input_config=realtime_cfg,
            explicit_vad_signal=True,
        )

    async def run(self) -> None:
        """Main connection & automatic session-resumption loop."""
        first_connect = True
        while not self._closed:
            self._reconnect_requested.clear()
            config = self._build_config()
            try:
                async with self.client.aio.live.connect(
                    model=GEMINI_LIVE_MODEL,
                    config=config,
                ) as session:
                    self.session = session
                    self._msg_index = 1  # Reset to 1 on every new / resumed connection
                    await hub.broadcast_session(
                        self.session_id,
                        {
                            "type": "live_status",
                            "status": "CONNECTED" if first_connect else "RESUMED",
                            "model": GEMINI_LIVE_MODEL,
                            "noisy_mode": self.noisy_mode,
                            "language": self.language_key,
                        },
                    )

                    if first_connect:
                        first_connect = False
                        await self._send_initial_greeting()
                    else:
                        await self._replay_unacknowledged()

                    await self._receive_loop(session)

            except genai_errors.APIError as exc:
                logger.warning("Gemini Live APIError (%s): %s", getattr(exc, "code", "?"), exc)
                await hub.broadcast_session(
                    self.session_id,
                    {"type": "live_status", "status": "RECONNECTING", "detail": str(exc)[:140]},
                )
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.exception("Unexpected Live API loop error: %s", exc)
                await hub.broadcast_session(
                    self.session_id,
                    {"type": "live_status", "status": "ERROR", "detail": str(exc)[:180]},
                )
                break
            finally:
                self.session = None

            if not self._closed:
                await asyncio.sleep(0.35)

    async def close(self) -> None:
        self._closed = True
        self._reconnect_requested.set()

    async def _send_initial_greeting(self) -> None:
        """Best Practices: Gemini Live waits for user input first; send starting prompt to greet immediately."""
        if not self.session:
            return
        greeting_trigger = (
            "The emergency call has just connected. Greet the caller immediately in 1 short calming sentence, "
            "and begin STAGE 1 verification per your instructions."
        )
        await self.session.send_client_content(
            turns=types.Content(role="user", parts=[types.Part.from_text(text=greeting_trigger)]),
            turn_complete=True,
        )

    async def _replay_unacknowledged(self) -> None:
        if not self.session or not self._replay_buffer:
            return
        items = list(self._replay_buffer)
        self._replay_buffer.clear()
        for item in items:
            await self._dispatch_item(item.kind, item.payload, record_buffer=True)

    async def _dispatch_item(self, kind: str, payload: Any, record_buffer: bool = True) -> None:
        async with self._send_lock:
            if not self.session:
                if record_buffer:
                    self._replay_buffer.append(BufferedOutbound(self._msg_index, kind, payload))
                    self._msg_index += 1
                return

            if record_buffer:
                self._replay_buffer.append(BufferedOutbound(self._msg_index, kind, payload))
                self._msg_index += 1

            try:
                if kind == "audio":
                    await self.session.send_realtime_input(
                        audio=types.Blob(data=payload, mime_type="audio/pcm;rate=16000")
                    )
                elif kind == "text":
                    await self.session.send_realtime_input(text=str(payload))
                elif kind == "activity_start":
                    await self.session.send_realtime_input(activity_start=types.ActivityStart())
                elif kind == "activity_end":
                    await self.session.send_realtime_input(activity_end=types.ActivityEnd())
            except (ConnectionClosed, genai_errors.APIError) as exc:
                logger.warning("Send interrupted while Live WS reconnecting: %s", exc)
                self.session = None
                self._reconnect_requested.set()

    async def send_pcm16_audio(self, pcm_bytes: bytes) -> None:
        if pcm_bytes:
            await self._dispatch_item("audio", pcm_bytes)

    async def send_twilio_mulaw(self, mulaw_b64: str) -> None:
        """Decode 8kHz G.711 mu-law from Twilio and resample to 16kHz 16-bit PCM for Gemini Live."""
        raw_ulaw = base64.b64decode(mulaw_b64)
        pcm8 = audioop.ulaw2lin(raw_ulaw, 2)
        pcm16, self._twilio_rate_state_in = audioop.ratecv(
            pcm8, 2, 1, 8000, 16000, self._twilio_rate_state_in
        )
        await self.send_pcm16_audio(pcm16)

    def pcm24_to_twilio_mulaw_b64(self, pcm24: bytes) -> str:
        """Downsample Gemini 24kHz PCM output to 8kHz mu-law base64 for Twilio Media Streams."""
        pcm8, self._twilio_rate_state_out = audioop.ratecv(
            pcm24, 2, 1, 24000, 8000, self._twilio_rate_state_out
        )
        ulaw = audioop.lin2ulaw(pcm8, 2)
        return base64.b64encode(ulaw).decode("ascii")

    async def send_text(self, text: str) -> None:
        if text.strip():
            await self._dispatch_item("text", text.strip())

    async def send_activity_start(self) -> None:
        await self._dispatch_item("activity_start", None)

    async def send_activity_end(self) -> None:
        await self._dispatch_item("activity_end", None)

    def _flush_transcript_buffers(self) -> None:
        if self._input_turn_buf.strip():
            update_case_fields(
                self.session_id,
                append_transcript={"speaker": "caller", "text": self._input_turn_buf.strip(), "finished": True},
            )
            self._input_turn_buf = ""
        if self._output_turn_buf.strip():
            update_case_fields(
                self.session_id,
                append_transcript={"speaker": "agent", "text": self._output_turn_buf.strip(), "finished": True},
            )
            self._output_turn_buf = ""

    async def _receive_loop(self, session: Any) -> None:
        # AsyncSession.receive() yields one turn and exits on turn_complete,
        # so loop across turns while the WebSocket session remains active.
        while not self._closed and not self._reconnect_requested.is_set():
            async for response in session.receive():
                if self._closed or self._reconnect_requested.is_set():
                    break

                # 1. Session resumption handle & message acknowledgement pruning
                sru = getattr(response, "session_resumption_update", None)
                if sru is not None:
                    if getattr(sru, "resumable", False) and getattr(sru, "new_handle", None):
                        self.session_handle = sru.new_handle
                    ack_idx = getattr(sru, "last_consumed_client_message_index", None)
                    if ack_idx is not None:
                        while self._replay_buffer and self._replay_buffer[0].index <= ack_idx:
                            self._replay_buffer.popleft()

                # 2. GoAway warning -> proactively reconnect with saved handle
                if getattr(response, "go_away", None) is not None:
                    logger.info("Received GoAway from Gemini Live; triggering seamless reconnection.")
                    self._reconnect_requested.set()
                    break

                # 3. VAD signal telemetry
                vad = getattr(response, "voice_activity", None)
                if vad is not None:
                    await hub.broadcast_session(self.session_id, {"type": "vad_event", "vad": str(vad)})

                # 4. Usage metadata & INR cost calculation
                usage = getattr(response, "usage_metadata", None)
                if usage is not None:
                    breakdown, turn_inr = _estimate_cost_inr(usage)
                    self._cumulative_inr = max(self._cumulative_inr, turn_inr) if turn_inr > 0 else self._cumulative_inr
                    self._cumulative_tokens = max(self._cumulative_tokens, breakdown["total_tokens"])
                    update_case_fields(
                        self.session_id,
                        usage_tokens_json=json.dumps(breakdown),
                        estimated_cost_inr=self._cumulative_inr,
                    )
                    await hub.broadcast_session(
                        self.session_id,
                        {
                            "type": "usage_update",
                            "tokens": breakdown,
                            "estimated_cost_inr": self._cumulative_inr,
                        },
                    )

                # 5. Tool calls
                tool_call = getattr(response, "tool_call", None)
                if tool_call and getattr(tool_call, "function_calls", None):
                    fn_responses = []
                    for fc in tool_call.function_calls:
                        fn_name = fc.name
                        fn_args = dict(fc.args or {})
                        await hub.broadcast_session(
                            self.session_id,
                            {"type": "tool_started", "tool": fn_name, "args": fn_args},
                        )
                        result = await execute_tool(
                            session_id=self.session_id,
                            channel=self.channel,
                            caller_from_number=self.caller_from_number,
                            recipient_email_override=self.recipient_email,
                            fn_name=fn_name,
                            args=fn_args,
                        )
                        fn_responses.append(
                            types.FunctionResponse(
                                id=fc.id,
                                name=fn_name,
                                response={"result": result},
                            )
                        )
                    await session.send_tool_response(function_responses=fn_responses)

                # 6. Audio output, barge-in interruption, & live STT transcriptions
                sc = getattr(response, "server_content", None)
                if sc is not None:
                    if getattr(sc, "interrupted", False):
                        self._flush_transcript_buffers()
                        await self.on_interrupt()
                        await hub.broadcast_session(self.session_id, {"type": "barge_in"})

                    in_tr = getattr(sc, "input_transcription", None)
                    if in_tr and getattr(in_tr, "text", None):
                        raw_txt = in_tr.text
                        if raw_txt:
                            if self._output_turn_buf.strip():
                                self._flush_transcript_buffers()
                            self._input_turn_buf += raw_txt
                            await hub.broadcast_session(
                                self.session_id,
                                {
                                    "type": "transcript",
                                    "speaker": "caller",
                                    "text": raw_txt,
                                    "mode": "append",
                                    "finished": bool(getattr(in_tr, "finished", False)),
                                },
                            )

                    out_tr = getattr(sc, "output_transcription", None)
                    if out_tr and getattr(out_tr, "text", None):
                        raw_txt = out_tr.text
                        if raw_txt:
                            if self._input_turn_buf.strip():
                                self._flush_transcript_buffers()
                            self._output_turn_buf += raw_txt
                            await hub.broadcast_session(
                                self.session_id,
                                {
                                    "type": "transcript",
                                    "speaker": "agent",
                                    "text": raw_txt,
                                    "mode": "append",
                                    "finished": bool(getattr(out_tr, "finished", False)),
                                },
                            )

                    model_turn = getattr(sc, "model_turn", None)
                    if model_turn and getattr(model_turn, "parts", None):
                        for part in model_turn.parts:
                            inline = getattr(part, "inline_data", None)
                            if inline and getattr(inline, "data", None):
                                await self.on_audio_out(inline.data)

                    if getattr(sc, "turn_complete", False):
                        self._flush_transcript_buffers()
