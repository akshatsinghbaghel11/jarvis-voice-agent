from __future__ import annotations

import asyncio
import base64
import json
import queue
import threading
import time
from typing import Any, Callable, Optional

import numpy as np
import sounddevice as sd
from google import genai

import fast_path
import tools
from config import settings
from safety import log_action

LIVE_SYSTEM_INSTRUCTION = """You are Jarvis, an ultra-fast, real-time voice-controlled Windows computer assistant.

Rules:
1. You have full tools to operate the user's Windows PC: launch apps/URLs, control volume/media, read/write/search/manage files, run PowerShell commands, take screenshots, and control mouse/keyboard/windows.
2. Prefer fast, direct tools (`open_app`, `open_url`, `run_powershell`, file tools, `set_volume`, `media_control`) BEFORE GUI clicking.
3. For GUI tasks, call `take_screenshot` first, wait for the screenshot image, then pass coordinates normalized to 0..1000 for BOTH x (0=left, 1000=right) and y (0=top, 1000=bottom). Clicks auto-scale to the real screen.
4. Match the user's language naturally — if they speak Hindi or Hinglish, reply in natural Hinglish (Hindi + English mix); if they speak English, reply in crisp English.
5. Keep spoken replies VERY short, calm, and natural (1-2 brief sentences). Never read out raw paths, URLs, or markdown.
6. Never claim an action succeeded if the tool returned an error or `cancelled: true`.
7. Be responsive and conversational—do not wait silently after completing a tool; confirm briefly when done.
"""

_TYPE_MAP = {
    "STRING": "string",
    "NUMBER": "number",
    "INTEGER": "integer",
    "BOOLEAN": "boolean",
    "ARRAY": "array",
    "OBJECT": "object",
}


def _schema_to_json(schema: Any) -> dict[str, Any]:
    """Convert a google.genai.types.Schema object to a plain JSON Schema dict for Live Interactions."""
    raw_type = getattr(schema, "type", None)
    type_name = getattr(raw_type, "value", None) or getattr(raw_type, "name", None) or str(raw_type or "OBJECT")
    out: dict[str, Any] = {"type": _TYPE_MAP.get(str(type_name).upper(), "object")}
    desc = getattr(schema, "description", None)
    if desc:
        out["description"] = desc
    props = getattr(schema, "properties", None)
    if props:
        out["properties"] = {k: _schema_to_json(v) for k, v in props.items()}
    req = getattr(schema, "required", None)
    if req:
        out["required"] = list(req)
    items = getattr(schema, "items", None)
    if items is not None:
        out["items"] = _schema_to_json(items)
    return out


def build_live_tools() -> list[dict[str, Any]]:
    """Reuse the 24 tool declarations from agent.py in Live Interactions JSON format."""
    from agent import TOOL_DECLARATIONS

    result: list[dict[str, Any]] = []
    for decl in TOOL_DECLARATIONS:
        params = _schema_to_json(decl.parameters) if decl.parameters else {"type": "object", "properties": {}}
        result.append(
            {
                "type": "function",
                "name": decl.name,
                "description": decl.description or "",
                "parameters": params,
            }
        )
    return result


class _PCMPlayer:
    """Low-latency persistent 24 kHz int16 mono PCM audio output player with instant interrupt flush."""

    def __init__(self, sample_rate: int = 24000) -> None:
        self.sample_rate = sample_rate
        self._buf = bytearray()
        self._lock = threading.Lock()
        self._stream: Optional[sd.OutputStream] = None
        self._last_audio_ts = 0.0
        self._active = False

    def start(self) -> None:
        if self._stream is not None:
            return
        self._stream = sd.OutputStream(
            samplerate=self.sample_rate,
            channels=1,
            dtype="int16",
            blocksize=1024,
            callback=self._callback,
        )
        self._stream.start()

    def stop(self) -> None:
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None

    def _callback(self, outdata, frames, _time_info, _status) -> None:
        need = frames * 2  # 2 bytes per int16 sample
        with self._lock:
            avail = len(self._buf)
            if avail >= need:
                chunk = bytes(self._buf[:need])
                del self._buf[:need]
                self._active = True
                self._last_audio_ts = time.monotonic()
            elif avail > 0:
                chunk = bytes(self._buf) + b"\x00" * (need - avail)
                self._buf.clear()
                self._active = True
                self._last_audio_ts = time.monotonic()
            else:
                chunk = b"\x00" * need
                self._active = False
        outdata[:, 0] = np.frombuffer(chunk, dtype=np.int16)

    def push(self, pcm_bytes: bytes) -> None:
        if not pcm_bytes:
            return
        # Discard tiny leading all-zero chunks per Live API best practice.
        if len(pcm_bytes) <= 4 and not any(pcm_bytes):
            return
        with self._lock:
            self._buf.extend(pcm_bytes)
            self._active = True
            self._last_audio_ts = time.monotonic()

    def clear(self) -> None:
        with self._lock:
            self._buf.clear()
            self._active = False

    def is_speaking(self, tail_sec: float = 0.25) -> bool:
        with self._lock:
            if self._active or len(self._buf) > 0:
                return True
            return (time.monotonic() - self._last_audio_ts) < tail_sec


def _ev_get(ev: Any, key: str, default: Any = None) -> Any:
    if isinstance(ev, dict):
        return ev.get(key, default)
    return getattr(ev, key, default)


class LiveJarvisRunner:
    """Real-time bidirectional voice agent powered by Gemini Live 1 (v1beta Live Interactions)."""

    def __init__(
        self,
        command_queue: queue.Queue[tuple[str, str]],
        stop_event: threading.Event,
        mute_tts_ref: dict[str, bool],
    ) -> None:
        if not settings.gemini_api_key or settings.gemini_api_key == "your_gemini_api_key_here":
            raise ValueError("Missing GEMINI_API_KEY in .env")
        self.client = genai.Client(
            api_key=settings.gemini_api_key,
            http_options={"api_version": "v1beta"},
        )
        self.model = settings.live_model
        self.voice = settings.live_voice
        self.command_queue = command_queue
        self.stop_event = stop_event
        self.mute_tts_ref = mute_tts_ref
        self.player = _PCMPlayer(sample_rate=24000)
        self._live_tools = build_live_tools()
        self._interaction_id: Optional[str] = None
        self._tool_running = threading.Event()
        self._barge_in_threshold = max(0.025, settings.vad_energy_threshold * 6.0)

    def _create_interaction(self) -> str:
        inter = self.client.interactions.create(
            model=self.model,
            store=False,
            system_instruction=LIVE_SYSTEM_INSTRUCTION,
            tools=self._live_tools,
            generation_config={
                "thinking_level": "minimal",
                "speech_config": [{"voice": self.voice, "language": settings.live_language}],
            },
            api_version="v1beta",
        )
        return inter.id

    def run(self) -> None:
        self.player.start()
        try:
            asyncio.run(self._main_loop())
        finally:
            self.player.stop()

    async def _main_loop(self) -> None:
        retries = 0
        max_retries = 5
        reuse_existing = False

        while not self.stop_event.is_set():
            try:
                if not reuse_existing or not self._interaction_id:
                    self._interaction_id = await asyncio.to_thread(self._create_interaction)
                    print(f"[Live] Connected to {self.model} (voice: {self.voice}) — just speak!")
                    print("[Live] Real-time streaming active. Echo guard:", "ON" if settings.live_echo_guard else "OFF")
                    log_action("LIVE_SESSION_START", f"model={self.model} id={self._interaction_id}")
                else:
                    print("[Live] Reconnecting to active session...")

                reuse_existing = False
                reconnect = await self._run_session(self._interaction_id)
                retries = 0
                if reconnect and not self.stop_event.is_set():
                    reuse_existing = True
                    continue
                if self.stop_event.is_set():
                    break
            except Exception as e:
                retries += 1
                log_action("LIVE_ERROR", str(e))
                err_s = str(e)
                print(f"[Live Error] {err_s}")
                # Fail out immediately if quota/auth errors happen so main.py can fall back to classic GPU mode.
                if any(tok in err_s.upper() for tok in ("API_KEY", "INVALID", "PERMISSION", "QUOTA", "429", "RESOURCE_EXHAUSTED")):
                    raise
                if retries >= max_retries or self.stop_event.is_set():
                    raise RuntimeError(f"Live API failed after {retries} retries: {e}") from e
                await asyncio.sleep(min(4.0, 0.8 * retries))

    async def _run_session(self, interaction_id: str) -> bool:
        from agent import _dispatch_tool

        loop = asyncio.get_running_loop()
        mic_queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=40)
        reconnect_needed = False

        def mic_callback(indata, _frames, _time_info, status) -> None:
            if status or self.stop_event.is_set():
                return
            samples = indata[:, 0]
            rms = float(np.sqrt(np.mean(samples * samples) + 1e-12))

            # Optional speaker echo guard so laptop speakers don't self-interrupt Jarvis.
            if settings.live_echo_guard and self.player.is_speaking(tail_sec=0.25):
                if rms < self._barge_in_threshold:
                    return

            # Convert float32 [-1,1] -> int16 little-endian PCM (16 kHz mono).
            # Gentle boost if mic is very quiet.
            peak = float(np.max(np.abs(samples)))
            if 0.001 < peak < 0.35:
                samples = np.clip(samples * min(4.0, 0.35 / peak), -1.0, 1.0)
            pcm16 = (np.clip(samples, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes()

            def _put() -> None:
                if mic_queue.full():
                    try:
                        mic_queue.get_nowait()
                    except asyncio.QueueEmpty:
                        pass
                try:
                    mic_queue.put_nowait(pcm16)
                except asyncio.QueueFull:
                    pass

            loop.call_soon_threadsafe(_put)

        async with self.client.aio.interactions.connect(interaction_id, api_version="v1beta") as session:
            stream = sd.InputStream(
                samplerate=16000,
                channels=1,
                dtype="float32",
                blocksize=1600,  # 100 ms chunks
                callback=mic_callback,
            )
            stream.start()
            tasks: list[asyncio.Task] = []

            async def send_mic() -> None:
                while not self.stop_event.is_set():
                    try:
                        chunk = await asyncio.wait_for(mic_queue.get(), timeout=0.25)
                    except asyncio.TimeoutError:
                        continue
                    b64 = base64.b64encode(chunk).decode("ascii")
                    await session.send({"event_type": "input.audio.append", "data": b64})

            async def send_typed() -> None:
                while not self.stop_event.is_set():
                    try:
                        source, text = self.command_queue.get_nowait()
                    except queue.Empty:
                        await asyncio.sleep(0.08)
                        continue
                    low = text.strip().lower()
                    if source in {"text", "system"} and low in {"quit", "exit"}:
                        self.stop_event.set()
                        try:
                            await session.complete()
                        except Exception:
                            pass
                        return
                    if source == "text" and low == "mute":
                        self.mute_tts_ref["muted"] = True
                        self.player.clear()
                        print("[TTS] Muted.")
                        continue
                    if source == "text" and low == "unmute":
                        self.mute_tts_ref["muted"] = False
                        print("[TTS] Unmuted.")
                        continue
                    if source == "text" and low == "help":
                        print("Just speak naturally—no wake word needed in Live mode! Or type any command.")
                        print("Commands: mute | unmute | quit")
                        continue
                    if source == "text" and low == "reset":
                        print("[Live] Note: start a new session with quit+relaunch to fully clear context.")
                        continue

                    print(f"\nYou (text) > {text}")
                    if settings.fast_path_enabled:
                        quick = fast_path.try_fast_path(text, on_status=lambda m: print(f"  {m}"))
                        if quick is not None:
                            print(f"Jarvis > {quick}\n")
                            continue

                    # mode='immediate' lets typed commands interrupt active model speech immediately.
                    await session.send(
                        {
                            "event_type": "input",
                            "content": [{"type": "text", "text": text}],
                            "mode": "immediate",
                        }
                    )

            async def receive_events() -> None:
                nonlocal reconnect_needed
                model_buf: list[str] = []
                user_buf: list[str] = []

                async for ev in session.receive():
                    if self.stop_event.is_set():
                        break
                    etype = _ev_get(ev, "event_type", "")

                    if etype == "output.audio.append":
                        if not self.mute_tts_ref["muted"]:
                            b64 = _ev_get(ev, "data", "")
                            if b64:
                                self.player.push(base64.b64decode(b64))

                    elif etype == "output.interrupted":
                        self.player.clear()
                        model_buf.clear()

                    elif etype == "output.transcript.delta":
                        delta = _ev_get(ev, "text", "") or ""
                        if not delta:
                            continue
                        if _ev_get(ev, "source", "model") == "user":
                            user_buf.append(delta)
                        else:
                            model_buf.append(delta)

                    elif etype == "output.transcript.stop":
                        if user_buf:
                            u_text = "".join(user_buf).strip()
                            user_buf.clear()
                            if u_text:
                                print(f"\nYou (voice) > {u_text}")
                                log_action("USER_LIVE", u_text)
                        if model_buf:
                            m_text = "".join(model_buf).strip()
                            model_buf.clear()
                            if m_text:
                                print(f"Jarvis > {m_text}\n")
                                log_action("ASSISTANT_LIVE", m_text)

                    elif etype == "function_call":
                        call_id = _ev_get(ev, "call_id", "")
                        name = _ev_get(ev, "name", "")
                        raw_args = _ev_get(ev, "arguments", None)
                        args = dict(raw_args) if raw_args else {}
                        short_args = json.dumps(args, ensure_ascii=False)
                        if len(short_args) > 120:
                            short_args = short_args[:120] + "..."
                        print(f"  [Live Tool] {name}({short_args})")
                        self._tool_running.set()
                        try:
                            result, img_bytes = await asyncio.to_thread(_dispatch_tool, name, args)
                        finally:
                            self._tool_running.clear()

                        await session.send(
                            {
                                "event_type": "function_result",
                                "call_id": call_id,
                                "name": name,
                                "is_error": not bool(result.get("ok", True)),
                                "result": result,
                            }
                        )
                        if img_bytes is not None:
                            img_b64 = base64.b64encode(img_bytes).decode("ascii")
                            await session.send(
                                {
                                    "event_type": "input",
                                    "content": [
                                        {"type": "image", "data": img_b64, "mime_type": "image/jpeg"},
                                        {
                                            "type": "text",
                                            "text": "Here is the current screenshot (normalized 0..1000 coordinates).",
                                        },
                                    ],
                                    "mode": "queue",
                                }
                            )

                    elif etype == "interaction.requires_reconnection":
                        reconnect_needed = True
                        try:
                            session.detach()
                        except Exception:
                            pass
                        break

                    elif etype == "error":
                        print(f"[Live API Error] {ev}")

            try:
                tasks = [
                    asyncio.create_task(send_mic()),
                    asyncio.create_task(send_typed()),
                    asyncio.create_task(receive_events()),
                ]
                done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for p in pending:
                    p.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
                for d in done:
                    exc = d.exception()
                    if exc is not None:
                        raise exc
            finally:
                try:
                    stream.stop()
                    stream.close()
                except Exception:
                    pass
                if self.stop_event.is_set():
                    try:
                        await session.complete()
                    except Exception:
                        pass

        return reconnect_needed
