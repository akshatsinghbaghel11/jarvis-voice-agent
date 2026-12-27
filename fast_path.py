from __future__ import annotations

import datetime
import re
from typing import Callable, Optional

import tools
from safety import log_action

_QUICK_APPS: dict[str, tuple[str, str]] = {
    "chrome": ("chrome", "Chrome"),
    "google chrome": ("chrome", "Chrome"),
    "edge": ("msedge", "Edge"),
    "microsoft edge": ("msedge", "Edge"),
    "firefox": ("firefox", "Firefox"),
    "brave": ("brave", "Brave"),
    "notepad": ("notepad", "Notepad"),
    "calculator": ("calculator", "Calculator"),
    "calc": ("calc", "Calculator"),
    "paint": ("paint", "Paint"),
    "vscode": ("vscode", "VS Code"),
    "vs code": ("vscode", "VS Code"),
    "visual studio code": ("vscode", "VS Code"),
    "spotify": ("spotify", "Spotify"),
    "discord": ("discord", "Discord"),
    "explorer": ("explorer", "File Explorer"),
    "file explorer": ("explorer", "File Explorer"),
    "settings": ("settings", "Settings"),
    "task manager": ("task manager", "Task Manager"),
    "terminal": ("terminal", "Terminal"),
    "powershell": ("powershell", "PowerShell"),
    "cmd": ("cmd", "Command Prompt"),
    "word": ("word", "Word"),
    "excel": ("excel", "Excel"),
    "powerpoint": ("powerpoint", "PowerPoint"),
    "camera": ("camera", "Camera"),
    "clock": ("clock", "Clock"),
}

_QUICK_SITES: dict[str, tuple[str, str]] = {
    "youtube": ("https://www.youtube.com", "YouTube"),
    "google": ("https://www.google.com", "Google"),
    "github": ("https://github.com", "GitHub"),
    "gmail": ("https://mail.google.com", "Gmail"),
    "codechef": ("https://www.codechef.com", "CodeChef"),
    "leetcode": ("https://leetcode.com", "LeetCode"),
    "chatgpt": ("https://chatgpt.com", "ChatGPT"),
    "reddit": ("https://www.reddit.com", "Reddit"),
    "whatsapp": ("https://web.whatsapp.com", "WhatsApp Web"),
}


def try_fast_path(
    user_text: str,
    on_status: Optional[Callable[[str], None]] = None,
) -> Optional[str]:
    """
    Handle simple, unambiguous voice commands locally in ~50ms without calling Gemini.
    Returns a spoken reply string if handled, or None to fall through to the LLM agent.
    """
    raw = user_text.strip()
    norm = re.sub(r"[^a-z0-9\s']", " ", raw.lower())
    norm = re.sub(r"\s+", " ", norm).strip()
    if not norm:
        return None

    # Never intercept multi-step requests containing conjunctions.
    if re.search(r"\b(and|then|search|find|type|write|create|delete|screenshot|click)\b", norm):
        return None

    def _emit(label: str, reply: str) -> str:
        if on_status:
            on_status(f"[Fast Path] {label}")
        log_action("FAST_PATH", f"{raw} -> {label}")
        return reply

    # Time & Date
    if re.fullmatch(r"(what(?:'?s| is)? (?:the )?time(?: is it)?(?: now| right now| please)?|time(?: please)?|tell me the time)", norm):
        now = datetime.datetime.now().strftime("%I:%M %p").lstrip("0")
        return _emit("local_time", f"It's {now}.")

    if re.fullmatch(r"(what(?:'?s| is)? (?:the |today'?s )?(?:date|day)(?: is it)?(?: today| now| please)?|what (?:date|day) is it(?: today)?|today'?s date|date(?: please)?)", norm):
        today = datetime.datetime.now().strftime("%A, %B %d, %Y").replace(" 0", " ")
        return _emit("local_date", f"Today is {today}.")

    # Volume controls
    if norm in {"mute", "mute volume", "mute sound", "mute audio", "be quiet", "quiet", "pipe down", "silence"}:
        tools.set_volume("toggle_mute")
        return _emit("volume_mute", "Muted.")

    if norm in {"unmute", "unmute volume", "unmute sound", "unmute audio"}:
        tools.set_volume("toggle_mute")
        return _emit("volume_unmute", "Toggled mute.")

    if norm in {"volume up", "turn up volume", "increase volume", "louder", "turn it up"}:
        tools.set_volume("up", 5)
        return _emit("volume_up", "Volume up.")

    if norm in {"volume down", "turn down volume", "decrease volume", "quieter", "lower volume", "turn it down"}:
        tools.set_volume("down", 5)
        return _emit("volume_down", "Volume down.")

    # Media controls
    if norm in {"pause", "pause music", "pause video", "play", "resume", "play pause"}:
        tools.media_control("play_pause")
        return _emit("media_play_pause", "Done.")

    if norm in {"next song", "next track", "skip", "skip song"}:
        tools.media_control("next")
        return _emit("media_next", "Skipped to next track.")

    if norm in {"previous song", "previous track", "last song", "go back song"}:
        tools.media_control("previous")
        return _emit("media_previous", "Went back to previous track.")

    # Simple single-app or single-site open
    m = re.fullmatch(r"(?:open|launch|start) (?:the )?([a-z0-9\s]+?)(?: please| now)?", norm)
    if m:
        target = m.group(1).strip()
        if target in _QUICK_APPS:
            alias, label = _QUICK_APPS[target]
            res = tools.open_app(alias)
            if res.get("ok"):
                return _emit(f"open_app({alias})", f"Opened {label}.")
            return _emit(f"open_app_failed({alias})", f"Couldn't open {label}.")
        if target in _QUICK_SITES:
            url, label = _QUICK_SITES[target]
            res = tools.open_url(url)
            if res.get("ok"):
                return _emit(f"open_url({url})", f"Opened {label}.")
            return _emit(f"open_url_failed({url})", f"Couldn't open {label}.")

    return None
