from __future__ import annotations

import argparse
import queue
import sys
import threading

import tools
from config import settings
from voice_io import VoiceIO, play_chime


def run_checks() -> int:
    print("=== Voice Computer Agent — Diagnostics ===")
    print(f"Voice mode:     {settings.voice_mode} (live model: {settings.live_model}, voice: {settings.live_voice})")
    print(f"Classic model:  {settings.gemini_model}")
    key_ok = bool(settings.gemini_api_key) and settings.gemini_api_key != "your_gemini_api_key_here"
    print(f"API Key set:    {'YES' if key_ok else 'NO (paste your real key in .env)'}")
    print(f"Wake words:     {settings.wake_words}")
    print(f"STT model:      {settings.stt_model} (device: {settings.stt_device})")
    print(f"TTS engine:     {settings.tts_engine} ({settings.tts_voice})")
    print(f"Fast path:      {settings.fast_path_enabled}")
    print(f"Confirm risky:  {settings.confirm_risky_actions}")
    try:
        import ctranslate2

        cuda_n = ctranslate2.get_cuda_device_count()
        print(f"CUDA GPU:       {'YES (' + str(cuda_n) + ' device)' if cuda_n > 0 else 'NO (CPU fallback)'}")
    except Exception:
        print("CUDA GPU:       unknown")

    deps = [
        ("google.genai", "google-genai"),
        ("dotenv", "python-dotenv"),
        ("pyautogui", "pyautogui"),
        ("mss", "mss"),
        ("PIL", "pillow"),
        ("psutil", "psutil"),
        ("pyperclip", "pyperclip"),
        ("pygetwindow", "pygetwindow"),
        ("numpy", "numpy"),
        ("sounddevice", "sounddevice"),
        ("faster_whisper", "faster-whisper"),
        ("edge_tts", "edge-tts"),
        ("pygame", "pygame"),
        ("pyttsx3", "pyttsx3"),
    ]
    print("\nPackages:")
    missing = []
    for mod, pkg in deps:
        try:
            __import__(mod)
            print(f"  [OK]   {pkg}")
        except Exception as e:
            print(f"  [MISS] {pkg} ({e.__class__.__name__})")
            missing.append(pkg)

    try:
        import sounddevice as sd

        default_in = sd.query_devices(kind="input")
        print(f"\nDefault mic:    {default_in['name']}")
    except Exception as e:
        print(f"\nDefault mic:    unavailable ({e})")

    return 1 if missing else 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Voice-controlled Windows computer agent powered by Gemini")
    parser.add_argument("--live", action="store_true", help="Force real-time Gemini Live 1 voice mode")
    parser.add_argument("--classic", action="store_true", help="Force GPU Whisper + Gemini + TTS wake-word mode")
    parser.add_argument("--text", action="store_true", help="Text-only mode (no microphone / wake word)")
    parser.add_argument("--no-tts", action="store_true", help="Disable spoken replies")
    parser.add_argument("--no-stdin", action="store_true", help="Voice-only mode (do not exit on EOF)")
    parser.add_argument("--calibrate", action="store_true", help="Measure mic noise floor and exit")
    parser.add_argument("--check", action="store_true", help="Check API key, dependencies, GPU, and mic")
    args = parser.parse_args()

    if args.check:
        return run_checks()

    voice = VoiceIO(enable_tts=not args.no_tts)

    if args.calibrate:
        voice.calibrate_noise_floor()
        return 0

    use_live = False
    if not args.text and not args.classic:
        use_live = args.live or settings.voice_mode == "live"

    command_queue: queue.Queue[tuple[str, str]] = queue.Queue()
    confirm_queue: queue.Queue[str] = queue.Queue()
    waiting_confirm = threading.Event()
    stop_event = threading.Event()
    pause_mic_event = threading.Event()
    last_source = {"mode": "text"}
    mute_tts_ref = {"muted": bool(args.no_tts)}

    def confirm_hook(action_label: str, detail: str) -> bool:
        print("\n" + "=" * 60)
        print(f"[CONFIRMATION REQUIRED] {action_label}")
        print(f"Detail: {detail}")
        print("=" * 60)
        if not use_live and last_source["mode"] == "voice" and not args.text and voice.enable_tts:
            ans = voice.listen_confirmation(f"Warning: {action_label}. Should I proceed? Say yes or no.")
            if ans is not None:
                return ans
            if args.no_stdin:
                print("[Voice confirmation unclear — cancelling action]")
                return False
            print("[Voice confirmation unclear — please confirm in terminal]")
        elif args.no_stdin:
            print("[No terminal stdin for confirmation — cancelling action]")
            return False

        # Clear any stale typed confirmation responses, then prompt cleanly via stdin_worker.
        while not confirm_queue.empty():
            try:
                confirm_queue.get_nowait()
            except queue.Empty:
                break

        waiting_confirm.set()
        try:
            print("Proceed? [y/N]: ", end="", flush=True)
            try:
                answer = confirm_queue.get(timeout=60).strip().lower()
            except queue.Empty:
                print("\n[Confirmation timed out — cancelled]")
                return False
            return answer in {"y", "yes", "ok", "proceed", "confirm"}
        finally:
            waiting_confirm.clear()

    tools.set_confirm_hook(confirm_hook)

    def stdin_worker() -> None:
        while not stop_event.is_set():
            try:
                line = input()
            except (EOFError, KeyboardInterrupt):
                if waiting_confirm.is_set():
                    confirm_queue.put("n")
                command_queue.put(("system", "quit"))
                break
            if waiting_confirm.is_set():
                confirm_queue.put(line)
                continue
            cmd = line.strip()
            if cmd:
                command_queue.put(("text", cmd))

    if not args.no_stdin:
        t_in = threading.Thread(target=stdin_worker, daemon=True)
        t_in.start()
    else:
        print("[Input] Running in voice-only mode (no terminal stdin).")

    # ------------------------------------------------------------------
    # Turbo Mode: Real-time Gemini Live 1 bidirectional voice streaming
    # ------------------------------------------------------------------
    if use_live:
        print("\n" + "=" * 60)
        print(f"  Jarvis TURBO LIVE  (model: {settings.live_model}, voice: {settings.live_voice})")
        print("  Mode: Real-time voice-to-voice + instant fast-path typed fallback")
        print("  Just speak naturally — no wake word delay, instant barge-in!")
        print("  Commands: type 'mute', 'unmute', 'help', or 'quit'")
        print("  Emergency mouse abort: slam cursor to top-left corner")
        print("=" * 60 + "\n")
        try:
            from live_agent import LiveJarvisRunner

            play_chime("done")
            runner = LiveJarvisRunner(command_queue, stop_event, mute_tts_ref)
            runner.run()
            return 0
        except KeyboardInterrupt:
            print("\nStopping...")
            stop_event.set()
            return 0
        except Exception as e:
            if stop_event.is_set():
                return 0
            print(f"\n[Live Fallback] Switching to GPU-accelerated Classic mode ({e})\n")
            use_live = False

    # ------------------------------------------------------------------
    # Classic Mode: GPU-accelerated Whisper + Gemini + non-blocking TTS
    # ------------------------------------------------------------------
    from agent import ComputerAgent

    try:
        agent = ComputerAgent()
    except ValueError as e:
        print(f"[Setup Error] {e}")
        return 1

    def voice_worker() -> None:
        try:
            voice._ensure_whisper()
        except Exception as e:
            print(f"[Voice Disabled] Could not initialize local speech recognition: {e}")
            print("You can still type commands below.")
            return

        print(f"[Voice] Listening for wake word: {', '.join(repr(w) for w in settings.wake_words)}")
        print(f"[Voice] Mic threshold: {settings.vad_energy_threshold}")
        play_chime("done")
        while not stop_event.is_set():
            if pause_mic_event.is_set():
                stop_event.wait(0.15)
                continue
            try:
                heard = voice.listen_for_wake_and_command(stop_event, pause_mic_event)
                if heard:
                    command_queue.put(("voice", heard))
            except Exception as e:
                print(f"[Voice Error] {e}")
                stop_event.wait(1.0)

    print("\n" + "=" * 60)
    print(f"  Jarvis Voice Computer Agent  (classic model: {settings.gemini_model})")
    if args.text:
        print("  Mode: Typed commands only (--text)")
    else:
        print(f"  Mode: Wake word ({', '.join(settings.wake_words)}) + typed fallback")
    print("  Commands: type 'help', 'reset', 'mute', 'unmute', or 'quit'")
    print("  Emergency mouse abort: slam cursor to top-left corner")
    print("=" * 60 + "\n")

    if not args.text:
        t_voice = threading.Thread(target=voice_worker, daemon=True)
        t_voice.start()

    try:
        while not stop_event.is_set():
            try:
                source, text = command_queue.get(timeout=0.25)
            except queue.Empty:
                continue

            low = text.strip().lower()
            if source in {"text", "system"} and low in {"quit", "exit"}:
                print("Goodbye!")
                break
            if source == "text" and low == "reset":
                agent.reset()
                print("[Agent] Conversation memory cleared.")
                continue
            if source == "text" and low == "mute":
                voice.enable_tts = False
                print("[TTS] Muted.")
                continue
            if source == "text" and low == "unmute":
                voice.enable_tts = True
                print("[TTS] Unmuted.")
                continue
            if source == "text" and low == "help":
                print("Just speak after the wake word or type any computer task.")
                print("Special commands: reset | mute | unmute | quit")
                continue

            last_source["mode"] = source
            # Pause wake-word listening while executing and speaking so it doesn't hear itself.
            pause_mic_event.set()
            try:
                print(f"\nYou ({source}) > {text}")
                reply = agent.run(text, on_status=lambda msg: print(f"  {msg}"))
                print(f"\nJarvis > {reply}\n")
                if not args.no_tts and voice.enable_tts:
                    voice.speak(reply)
                if source == "voice":
                    play_chime("done")
            finally:
                pause_mic_event.clear()

    except KeyboardInterrupt:
        print("\nStopping...")
    finally:
        stop_event.set()
        pause_mic_event.set()

    return 0


if __name__ == "__main__":
    sys.exit(main())
