from __future__ import annotations

import asyncio
import os
import re
import tempfile
import threading
import time
from typing import Optional

from config import settings

try:
    import numpy as np
except Exception:
    np = None

try:
    import sounddevice as sd
except Exception:
    sd = None

try:
    import winsound
except Exception:
    winsound = None


def play_chime(kind: str = "wake") -> None:
    """Short non-blocking Windows feedback beep."""
    if winsound is None:
        return
    try:
        if kind == "wake":
            winsound.Beep(880, 90)
            winsound.Beep(1175, 110)
        elif kind == "done":
            winsound.Beep(660, 80)
        elif kind == "warn":
            winsound.Beep(440, 140)
            winsound.Beep(392, 160)
    except Exception:
        pass


class VoiceIO:
    """Handles local wake-word detection, speech-to-text (faster-whisper), and TTS (edge-tts / SAPI)."""

    def __init__(self, enable_tts: bool = True) -> None:
        self.enable_tts = enable_tts
        self._whisper_model = None
        self._sapi_engine = None
        self._stt_lock = threading.Lock()
        self._tts_lock = threading.Lock()
        self._pygame_ready = False

    def speak_async(self, text: str) -> None:
        """Speak in a daemon thread so listening can resume immediately."""
        if not self.enable_tts or not text or not text.strip():
            return
        threading.Thread(target=self.speak, args=(text,), daemon=True).start()

    # ------------------------------------------------------------------
    # Speech-to-Text (faster-whisper)
    # ------------------------------------------------------------------

    def _ensure_whisper(self):
        if self._whisper_model is None:
            from faster_whisper import WhisperModel
            import ctranslate2

            pref = settings.stt_device
            use_cuda = False
            if pref == "cuda":
                use_cuda = True
            elif pref == "auto":
                try:
                    use_cuda = ctranslate2.get_cuda_device_count() > 0
                except Exception:
                    use_cuda = False

            if use_cuda:
                try:
                    print(f"[Voice] Loading Whisper '{settings.stt_model}' on CUDA GPU...")
                    self._whisper_model = WhisperModel(
                        settings.stt_model,
                        device="cuda",
                        compute_type="int8_float16",
                    )
                    print("[Voice] Whisper CUDA ready.")
                    return self._whisper_model
                except Exception as e:
                    print(f"[Voice] CUDA load failed ({e}); falling back to CPU.")

            print(f"[Voice] Loading local Whisper model '{settings.stt_model}' on CPU...")
            self._whisper_model = WhisperModel(
                settings.stt_model,
                device="cpu",
                compute_type="int8",
            )
            print("[Voice] Whisper ready.")
        return self._whisper_model

    def transcribe(self, audio_float32) -> str:
        """Transcribe 16kHz mono float32 numpy array into text."""
        if audio_float32 is None or len(audio_float32) < int(settings.audio_sample_rate * 0.25):
            return ""
        # Gently normalize quiet microphones so Whisper recognizes words clearly.
        peak = float(np.max(np.abs(audio_float32))) if len(audio_float32) else 0.0
        if 0.001 < peak < 0.5:
            gain = min(6.0, 0.5 / peak)
            audio_float32 = np.clip(audio_float32 * gain, -1.0, 1.0).astype("float32")

        model = self._ensure_whisper()
        lang = settings.stt_language or None
        # For English-only models like tiny.en/base.en, force English.
        if settings.stt_model.endswith(".en"):
            lang = "en"
        wake_prompt = ", ".join(w.title() for w in settings.wake_words)
        initial_prompt = f"{wake_prompt}. {wake_prompt}, open Chrome, what time is it?"
        with self._stt_lock:
            segments, _ = model.transcribe(
                audio_float32,
                language=lang,
                beam_size=1,
                best_of=1,
                temperature=0.0,
                vad_filter=False,
                without_timestamps=True,
                initial_prompt=initial_prompt,
            )
            text = " ".join(seg.text.strip() for seg in segments).strip()
        return text

    def record_utterance(
        self,
        max_sec: Optional[float] = None,
        silence_sec: Optional[float] = None,
        wait_for_speech_timeout: Optional[float] = None,
        stop_event: Optional[threading.Event] = None,
        pause_event: Optional[threading.Event] = None,
    ):
        """Record a single spoken utterance using simple RMS energy VAD."""
        if sd is None or np is None:
            raise RuntimeError("sounddevice and numpy are required for microphone input.")

        sr = settings.audio_sample_rate
        block_dur = 0.1
        block_size = int(sr * block_dur)
        max_sec = max_sec or settings.max_command_sec
        silence_sec = silence_sec or settings.silence_duration_sec
        threshold = settings.vad_energy_threshold

        preroll_blocks = 3
        preroll: list = []
        recorded: list = []
        speaking = False
        silence_acc = 0.0
        speech_acc = 0.0
        waited = 0.0

        with sd.InputStream(samplerate=sr, channels=1, dtype="float32", blocksize=block_size) as stream:
            while True:
                if stop_event is not None and stop_event.is_set():
                    return None
                if pause_event is not None and pause_event.is_set():
                    return None

                data, _ = stream.read(block_size)
                chunk = data[:, 0].copy()
                rms = float(np.sqrt(np.mean(chunk * chunk) + 1e-12))

                if not speaking:
                    preroll.append(chunk)
                    if len(preroll) > preroll_blocks:
                        preroll.pop(0)
                    if rms >= threshold:
                        speaking = True
                        recorded.extend(preroll)
                        recorded.append(chunk)
                        speech_acc = block_dur
                        silence_acc = 0.0
                    else:
                        waited += block_dur
                        if wait_for_speech_timeout is not None and waited >= wait_for_speech_timeout:
                            return None
                else:
                    recorded.append(chunk)
                    speech_acc += block_dur
                    if rms < threshold:
                        silence_acc += block_dur
                    else:
                        silence_acc = 0.0

                    if silence_acc >= silence_sec or speech_acc >= max_sec:
                        break

        return np.concatenate(recorded) if recorded else None

    def listen_for_wake_and_command(
        self,
        stop_event: threading.Event,
        pause_event: threading.Event,
    ) -> Optional[str]:
        """
        Continuously listen for a wake word (e.g. 'Hey Jarvis').
        - If the user says 'Hey Jarvis, open Chrome', returns 'open Chrome' directly.
        - If the user says only 'Hey Jarvis', chimes and records the next utterance.
        """
        audio = self.record_utterance(
            max_sec=settings.max_wake_chunk_sec,
            silence_sec=0.55,
            wait_for_speech_timeout=1.5,
            stop_event=stop_event,
            pause_event=pause_event,
        )
        if audio is None:
            return None

        text = self.transcribe(audio)
        if not text:
            return None

        matched_word, remainder = _extract_after_wake_word(text, settings.wake_words)
        if not matched_word:
            # Show non-matching speech briefly so users can confirm the mic is working.
            if len(text.strip()) >= 3:
                print(f"[Heard (no wake word)] {text}")
            return None

        play_chime("wake")
        if remainder:
            print(f"\n[Heard wake + command] {remainder}")
            return remainder

        print("\n[Wake word detected — listening for your command...]")
        cmd_audio = self.record_utterance(
            max_sec=settings.max_command_sec,
            silence_sec=settings.silence_duration_sec,
            wait_for_speech_timeout=6.0,
            stop_event=stop_event,
            pause_event=None,
        )
        if cmd_audio is None:
            print("[Voice] Didn't catch a command.")
            return None
        cmd_text = self.transcribe(cmd_audio)
        if not cmd_text:
            print("[Voice] Didn't catch a command.")
            return None
        print(f"[Heard] {cmd_text}")
        return cmd_text

    def listen_confirmation(self, prompt: str) -> Optional[bool]:
        """Ask a yes/no confirmation via voice. Returns True, False, or None if unclear."""
        play_chime("warn")
        self.speak(prompt)
        try:
            audio = self.record_utterance(
                max_sec=4.0,
                silence_sec=0.9,
                wait_for_speech_timeout=6.0,
            )
        except Exception:
            return None
        if audio is None:
            return None
        text = self.transcribe(audio).lower()
        print(f"[Heard confirm] {text}")
        if any(w in text for w in ("yes", "yeah", "yep", "confirm", "proceed", "do it", "go ahead", "ok", "okay")):
            return True
        if any(w in text for w in ("no", "nope", "cancel", "stop", "don't", "abort", "never mind")):
            return False
        return None

    def calibrate_noise_floor(self, seconds: float = 2.0) -> float:
        """Measure ambient room noise and suggest a VAD threshold."""
        if sd is None or np is None:
            raise RuntimeError("sounddevice and numpy are required.")
        sr = settings.audio_sample_rate
        print(f"[Calibrate] Stay quiet for {seconds:.1f}s to measure background noise...")
        rec = sd.rec(int(sr * seconds), samplerate=sr, channels=1, dtype="float32")
        sd.wait()
        mono = rec[:, 0]
        chunks = [mono[i : i + int(sr * 0.1)] for i in range(0, len(mono), int(sr * 0.1))]
        rms_vals = [float(np.sqrt(np.mean(c * c) + 1e-12)) for c in chunks if len(c) > 0]
        ambient = float(np.percentile(rms_vals, 90)) if rms_vals else 0.005
        suggested = round(max(0.002, min(0.15, ambient * 2.5)), 4)
        print(f"[Calibrate] Ambient RMS ~ {ambient:.4f} -> Suggested VAD_ENERGY_THRESHOLD={suggested}")
        return suggested

    # ------------------------------------------------------------------
    # Text-to-Speech (edge-tts with pyttsx3/SAPI5 fallback)
    # ------------------------------------------------------------------

    def speak(self, text: str) -> None:
        if not self.enable_tts or not text or not text.strip():
            return
        spoken = _clean_for_speech(text)
        if not spoken:
            return
        with self._tts_lock:
            if settings.tts_engine == "edge":
                if self._speak_edge(spoken):
                    return
            self._speak_sapi(spoken)

    def _speak_edge(self, text: str) -> bool:
        tmp_path = None
        try:
            import edge_tts
            import pygame

            fd, tmp_path = tempfile.mkstemp(suffix=".mp3")
            os.close(fd)

            async def _gen() -> None:
                communicate = edge_tts.Communicate(text, settings.tts_voice)
                await communicate.save(tmp_path)

            asyncio.run(_gen())

            if not self._pygame_ready:
                pygame.mixer.init()
                self._pygame_ready = True

            pygame.mixer.music.load(tmp_path)
            pygame.mixer.music.play()
            while pygame.mixer.music.get_busy():
                time.sleep(0.05)
            pygame.mixer.music.unload()
            return True
        except Exception:
            return False
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

    def _speak_sapi(self, text: str) -> None:
        try:
            import pyttsx3

            if self._sapi_engine is None:
                self._sapi_engine = pyttsx3.init()
                self._sapi_engine.setProperty("rate", 195)
            self._sapi_engine.say(text)
            self._sapi_engine.runAndWait()
        except Exception:
            pass


def _extract_after_wake_word(text: str, wake_words: list[str]) -> tuple[Optional[str], str]:
    """Match any configured wake word (plus common Whisper sound-alikes for Jarvis)."""
    norm = text.strip()
    low = norm.lower()
    candidates = list(wake_words)
    if any("jarvis" in w for w in wake_words):
        for alias in ("hey jervis", "jervis", "hey jarves", "jarves", "hey garvis", "hey javis"):
            if alias not in candidates:
                candidates.append(alias)
    for word in candidates:
        # Match word boundary anywhere near the start of the phrase (first 30 chars)
        pattern = r"\b" + re.escape(word) + r"\b"
        m = re.search(pattern, low)
        if m and m.start() <= 30:
            after = norm[m.end() :].lstrip(" ,.!?:;-")
            return word, after
    return None, ""


def _clean_for_speech(text: str) -> str:
    """Strip markdown formatting so TTS reads cleanly."""
    s = re.sub(r"```.*?```", " ", text, flags=re.DOTALL)
    s = re.sub(r"`([^`]*)`", r"\1", s)
    s = re.sub(r"\*\*([^*]+)\*\*", r"\1", s)
    s = re.sub(r"\*([^*]+)\*", r"\1", s)
    s = re.sub(r"https?://\S+", "link", s)
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) > 450:
        s = s[:450].rsplit(" ", 1)[0] + "."
    return s
