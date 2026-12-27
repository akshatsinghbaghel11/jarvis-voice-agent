from __future__ import annotations

import datetime
import fnmatch
import io
import os
import shutil
import subprocess
import time
import webbrowser
from pathlib import Path
from typing import Any, Optional

from config import settings
from safety import ConfirmCallback, check_confirmation, is_risky_powershell, log_action

try:
    import pyautogui

    pyautogui.FAILSAFE = True  # Move mouse to top-left corner to abort immediately
    pyautogui.PAUSE = 0.08
except Exception:
    pyautogui = None

try:
    import pyperclip
except Exception:
    pyperclip = None

try:
    import psutil
except Exception:
    psutil = None

try:
    import mss
except Exception:
    mss = None

try:
    from PIL import Image
except Exception:
    Image = None

try:
    import pygetwindow as gw
except Exception:
    gw = None


# Stores last screenshot dimensions so Gemini coordinates map cleanly onto real screen pixels.
_last_screenshot_meta: dict[str, int] = {}
_confirm_hook: Optional[ConfirmCallback] = None


def set_confirm_hook(fn: Optional[ConfirmCallback]) -> None:
    global _confirm_hook
    _confirm_hook = fn


def _expand(path_str: str) -> Path:
    return Path(os.path.expandvars(os.path.expanduser(path_str))).resolve()


def _screen_size() -> tuple[int, int]:
    if pyautogui is not None:
        size = pyautogui.size()
        return int(size.width), int(size.height)
    import ctypes

    user32 = ctypes.windll.user32
    return int(user32.GetSystemMetrics(0)), int(user32.GetSystemMetrics(1))


def _map_coords(x: int, y: int) -> tuple[int, int]:
    """Map normalized 0..1000 coordinates (matching Gemini vision convention) to real screen pixels."""
    orig_w = _last_screenshot_meta.get("orig_w")
    orig_h = _last_screenshot_meta.get("orig_h")
    if not orig_w or not orig_h:
        orig_w, orig_h = _screen_size()
    sx = round(max(0, min(1000, x)) * orig_w / 1000.0)
    sy = round(max(0, min(1000, y)) * orig_h / 1000.0)
    sx = max(0, min(orig_w - 1, sx))
    sy = max(0, min(orig_h - 1, sy))
    return sx, sy


# ---------------------------------------------------------------------------
# Apps, Websites, Media & System
# ---------------------------------------------------------------------------

_APP_ALIASES: dict[str, str] = {
    "notepad": "notepad.exe",
    "calculator": "calc.exe",
    "calc": "calc.exe",
    "paint": "mspaint.exe",
    "cmd": "cmd.exe",
    "command prompt": "cmd.exe",
    "powershell": "powershell.exe",
    "terminal": "wt.exe",
    "windows terminal": "wt.exe",
    "explorer": "explorer.exe",
    "file explorer": "explorer.exe",
    "files": "explorer.exe",
    "task manager": "taskmgr.exe",
    "settings": "ms-settings:",
    "windows settings": "ms-settings:",
    "control panel": "control.exe",
    "snipping tool": "snippingtool.exe",
    "chrome": "chrome",
    "google chrome": "chrome",
    "edge": "msedge",
    "microsoft edge": "msedge",
    "firefox": "firefox",
    "brave": "brave",
    "vscode": "code",
    "vs code": "code",
    "visual studio code": "code",
    "spotify": "spotify:",
    "discord": "discord:",
    "word": "winword",
    "excel": "excel",
    "powerpoint": "powerpnt",
    "outlook": "outlook",
    "camera": "microsoft.windows.camera:",
    "clock": "ms-clock:",
    "store": "ms-windows-store:",
}


def open_app(app_name: str) -> dict[str, Any]:
    """Open a Windows application by friendly name, executable name, or path."""
    raw = app_name.strip()
    key = raw.lower()
    target = _APP_ALIASES.get(key, raw)
    log_action("open_app", f"{raw} -> {target}")

    try:
        if target.endswith(":") or (":" in target and not Path(target).drive):
            os.startfile(target)  # URI scheme like ms-settings:, spotify:
            return {"ok": True, "opened": target}

        expanded = Path(os.path.expandvars(os.path.expanduser(target)))
        if expanded.exists():
            os.startfile(str(expanded))
            return {"ok": True, "opened": str(expanded)}

        exe = shutil.which(target) or shutil.which(f"{target}.exe")
        if exe:
            subprocess.Popen([exe], shell=False)
            return {"ok": True, "opened": exe}

        # Fallback: Windows Start-Process handles App Paths registry entries (chrome, winword, etc.)
        safe_target = target.replace("'", "''")
        subprocess.run(
            ["powershell", "-NoProfile", "-Command", f"Start-Process -FilePath '{safe_target}'"],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
        return {"ok": True, "opened": target}
    except Exception as e:
        return {"ok": False, "error": f"Could not open '{app_name}': {e}"}


def open_url(url: str) -> dict[str, Any]:
    """Open a website URL in the default browser."""
    target = url.strip()
    if not target.startswith(("http://", "https://")):
        target = "https://" + target
    log_action("open_url", target)
    try:
        webbrowser.open(target)
        return {"ok": True, "url": target}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def set_volume(action: str, level: int = -1) -> dict[str, Any]:
    """Control system volume. action: 'mute', 'unmute', 'toggle_mute', 'up', 'down', or 'set' (level 0-100)."""
    act = action.strip().lower()
    log_action("set_volume", f"action={act} level={level}")

    if act == "set" and 0 <= level <= 100:
        try:
            from ctypes import POINTER, cast
            from comtypes import CLSCTX_ALL
            from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

            devices = AudioUtilities.GetSpeakers()
            interface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
            volume = cast(interface, POINTER(IAudioEndpointVolume))
            volume.SetMasterVolumeLevelScalar(level / 100.0, None)
            return {"ok": True, "volume": level}
        except Exception as e:
            return {
                "ok": False,
                "error": f"Exact volume set requires pycaw ({e}). Use action='up'/'down'/'mute' instead.",
            }

    if pyautogui is None:
        return {"ok": False, "error": "pyautogui is not installed."}

    if act in {"mute", "unmute", "toggle_mute"}:
        pyautogui.press("volumemute")
        return {"ok": True, "action": "toggle_mute"}
    if act == "up":
        steps = 5 if level <= 0 else max(1, min(20, level))
        for _ in range(steps):
            pyautogui.press("volumeup")
        return {"ok": True, "action": "up", "steps": steps}
    if act == "down":
        steps = 5 if level <= 0 else max(1, min(20, level))
        for _ in range(steps):
            pyautogui.press("volumedown")
        return {"ok": True, "action": "down", "steps": steps}

    return {"ok": False, "error": f"Unknown volume action '{action}'."}


def media_control(action: str) -> dict[str, Any]:
    """Control media playback: 'play_pause', 'next', 'previous', or 'stop'."""
    key_map = {
        "play_pause": "playpause",
        "play": "playpause",
        "pause": "playpause",
        "next": "nexttrack",
        "previous": "prevtrack",
        "prev": "prevtrack",
        "stop": "stop",
    }
    key = key_map.get(action.strip().lower())
    if not key:
        return {"ok": False, "error": f"Unknown media action '{action}'."}
    if pyautogui is None:
        return {"ok": False, "error": "pyautogui is not installed."}
    log_action("media_control", action)
    pyautogui.press(key)
    return {"ok": True, "action": action}


def get_system_info() -> dict[str, Any]:
    """Return current time, date, battery, CPU, RAM, and disk usage."""
    now = datetime.datetime.now()
    info: dict[str, Any] = {
        "ok": True,
        "local_time": now.strftime("%Y-%m-%d %H:%M:%S"),
        "day_of_week": now.strftime("%A"),
        "user_home": str(Path.home()),
    }
    if psutil is not None:
        info["cpu_percent"] = psutil.cpu_percent(interval=0.2)
        mem = psutil.virtual_memory()
        info["ram_percent"] = mem.percent
        info["ram_used_gb"] = round(mem.used / (1024**3), 1)
        info["ram_total_gb"] = round(mem.total / (1024**3), 1)
        disk = psutil.disk_usage("C:\\")
        info["disk_c_free_gb"] = round(disk.free / (1024**3), 1)
        info["disk_c_total_gb"] = round(disk.total / (1024**3), 1)
        batt = psutil.sensors_battery()
        if batt is not None:
            info["battery_percent"] = round(batt.percent, 0)
            info["power_plugged"] = bool(batt.power_plugged)
    return info


def clipboard_get() -> dict[str, Any]:
    """Read current text from the Windows clipboard."""
    if pyperclip is None:
        return {"ok": False, "error": "pyperclip is not installed."}
    try:
        text = pyperclip.paste()
        return {"ok": True, "text": text[:6000]}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def clipboard_set(text: str) -> dict[str, Any]:
    """Copy text to the Windows clipboard."""
    if pyperclip is None:
        return {"ok": False, "error": "pyperclip is not installed."}
    try:
        pyperclip.copy(text)
        log_action("clipboard_set", f"len={len(text)}")
        return {"ok": True, "length": len(text)}
    except Exception as e:
        return {"ok": False, "error": str(e)}


# ---------------------------------------------------------------------------
# Files & Folders
# ---------------------------------------------------------------------------

def list_dir(path: str = "~") -> dict[str, Any]:
    """List files and folders inside a directory."""
    target = _expand(path)
    if not target.exists():
        return {"ok": False, "error": f"Path does not exist: {target}"}
    if not target.is_dir():
        return {"ok": False, "error": f"Not a directory: {target}"}
    items = []
    try:
        for entry in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))[:200]:
            try:
                size = entry.stat().st_size if entry.is_file() else None
            except OSError:
                size = None
            items.append(
                {
                    "name": entry.name,
                    "type": "dir" if entry.is_dir() else "file",
                    "size_bytes": size,
                }
            )
        return {"ok": True, "path": str(target), "count": len(items), "items": items}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def search_files(directory: str, pattern: str, max_results: int = 30) -> dict[str, Any]:
    """Recursively search for files matching a glob pattern (e.g. '*.pdf') or substring."""
    base = _expand(directory)
    if not base.exists() or not base.is_dir():
        return {"ok": False, "error": f"Invalid directory: {base}"}
    max_results = max(1, min(100, int(max_results)))
    pat_lower = pattern.lower()
    use_glob = any(ch in pattern for ch in "*?[]")
    matches: list[str] = []
    try:
        for root, dirs, files in os.walk(base):
            # Skip huge noisy folders
            dirs[:] = [d for d in dirs if d not in {".git", "node_modules", "__pycache__", "AppData"}]
            for name in files:
                hit = fnmatch.fnmatch(name.lower(), pat_lower) if use_glob else (pat_lower in name.lower())
                if hit:
                    matches.append(str(Path(root) / name))
                    if len(matches) >= max_results:
                        return {"ok": True, "directory": str(base), "matches": matches, "truncated": True}
        return {"ok": True, "directory": str(base), "matches": matches, "truncated": False}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def read_text_file(path: str, max_chars: int = 8000) -> dict[str, Any]:
    """Read a UTF-8 text file."""
    target = _expand(path)
    if not target.exists() or not target.is_file():
        return {"ok": False, "error": f"File not found: {target}"}
    try:
        text = target.read_text(encoding="utf-8", errors="replace")
        truncated = len(text) > max_chars
        return {"ok": True, "path": str(target), "content": text[:max_chars], "truncated": truncated}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def write_text_file(path: str, content: str, append: bool = False) -> dict[str, Any]:
    """Write or append text to a file, creating parent directories if needed."""
    target = _expand(path)
    log_action("write_text_file", f"{target} append={append} len={len(content)}")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        mode = "a" if append else "w"
        with target.open(mode, encoding="utf-8") as f:
            f.write(content)
        return {"ok": True, "path": str(target), "bytes_written": len(content.encode("utf-8"))}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def move_or_copy_path(src: str, dst: str, operation: str = "copy") -> dict[str, Any]:
    """Copy or move a file or directory."""
    src_p = _expand(src)
    dst_p = _expand(dst)
    op = operation.strip().lower()
    if not src_p.exists():
        return {"ok": False, "error": f"Source not found: {src_p}"}
    log_action("move_or_copy_path", f"{op} {src_p} -> {dst_p}")
    try:
        dst_p.parent.mkdir(parents=True, exist_ok=True)
        if op == "move":
            out = shutil.move(str(src_p), str(dst_p))
            return {"ok": True, "operation": "move", "destination": str(out)}
        if src_p.is_dir():
            shutil.copytree(src_p, dst_p, dirs_exist_ok=True)
        else:
            shutil.copy2(src_p, dst_p)
        return {"ok": True, "operation": "copy", "destination": str(dst_p)}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def delete_path(path: str) -> dict[str, Any]:
    """Delete a file or directory (asks user confirmation first when safety confirmation is enabled)."""
    target = _expand(path)
    if not target.exists():
        return {"ok": False, "error": f"Path not found: {target}"}
    kind = "directory" if target.is_dir() else "file"
    if not check_confirmation(f"Delete {kind}", str(target), _confirm_hook):
        return {"ok": False, "cancelled": True, "error": "User cancelled deletion."}
    log_action("delete_path", str(target))
    try:
        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink()
        return {"ok": True, "deleted": str(target)}
    except Exception as e:
        return {"ok": False, "error": str(e)}


# ---------------------------------------------------------------------------
# PowerShell
# ---------------------------------------------------------------------------

def run_powershell(command: str, timeout_sec: int = 30) -> dict[str, Any]:
    """Execute a Windows PowerShell command. Risky commands require user confirmation."""
    cmd = command.strip()
    if not cmd:
        return {"ok": False, "error": "Empty command."}

    risky, reason = is_risky_powershell(cmd)
    if risky:
        if not check_confirmation(f"PowerShell ({reason})", cmd, _confirm_hook):
            return {"ok": False, "cancelled": True, "error": "User cancelled risky command."}

    log_action("run_powershell", cmd)
    timeout_sec = max(1, min(120, int(timeout_sec)))
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", cmd],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
        )
        stdout = (proc.stdout or "").strip()
        stderr = (proc.stderr or "").strip()
        return {
            "ok": proc.returncode == 0,
            "returncode": proc.returncode,
            "stdout": stdout[:6000],
            "stderr": stderr[:2000],
        }
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"Command timed out after {timeout_sec}s."}
    except Exception as e:
        return {"ok": False, "error": str(e)}


# ---------------------------------------------------------------------------
# GUI Vision, Mouse, Keyboard & Windows
# ---------------------------------------------------------------------------

def take_screenshot() -> tuple[dict[str, Any], Optional[bytes]]:
    """Capture the primary screen, resize for vision analysis, and return (metadata, png_bytes)."""
    if Image is None:
        return {"ok": False, "error": "Pillow is not installed."}, None

    try:
        if mss is not None:
            with mss.mss() as sct:
                monitor = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
                shot = sct.grab(monitor)
                img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
        elif pyautogui is not None:
            img = pyautogui.screenshot().convert("RGB")
        else:
            return {"ok": False, "error": "Neither mss nor pyautogui is installed."}, None

        orig_w, orig_h = img.size
        max_w = max(640, settings.screenshot_max_width)
        if orig_w > max_w:
            scale = max_w / orig_w
            new_w = max_w
            new_h = int(round(orig_h * scale))
            img = img.resize((new_w, new_h), Image.Resampling.LANCZOS)
        else:
            new_w, new_h = orig_w, orig_h

        buf = io.BytesIO()
        # JPEG encodes much faster and uploads ~4x smaller than PNG, keeping vision turns snappy.
        img.save(buf, format="JPEG", quality=82)
        img_bytes = buf.getvalue()

        _last_screenshot_meta.update(
            {"orig_w": orig_w, "orig_h": orig_h, "img_w": new_w, "img_h": new_h}
        )
        log_action("take_screenshot", f"orig={orig_w}x{orig_h} sent={new_w}x{new_h} bytes={len(img_bytes)}")
        meta = {
            "ok": True,
            "coordinate_system": "normalized_0_to_1000",
            "screen_width": orig_w,
            "screen_height": orig_h,
            "note": (
                "Specify x and y normalized to 0..1000 (x: 0=left, 1000=right; "
                "y: 0=top, 1000=bottom). Coordinates are auto-scaled to the real screen."
            ),
        }
        return meta, img_bytes
    except Exception as e:
        return {"ok": False, "error": f"Screenshot failed: {e}"}, None


def mouse_click(x: int, y: int, button: str = "left", double: bool = False) -> dict[str, Any]:
    """Click at (x, y) coordinates from the latest screenshot."""
    if pyautogui is None:
        return {"ok": False, "error": "pyautogui is not installed."}
    sx, sy = _map_coords(x, y)
    btn = button.strip().lower()
    if btn not in {"left", "right", "middle"}:
        btn = "left"
    log_action("mouse_click", f"img=({x},{y}) -> screen=({sx},{sy}) btn={btn} double={double}")
    try:
        if double:
            pyautogui.doubleClick(sx, sy, button=btn)
        else:
            pyautogui.click(sx, sy, button=btn)
        return {"ok": True, "clicked_screen_xy": [sx, sy], "button": btn, "double": double}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def mouse_move(x: int, y: int) -> dict[str, Any]:
    """Move mouse cursor to (x, y) coordinates from the latest screenshot."""
    if pyautogui is None:
        return {"ok": False, "error": "pyautogui is not installed."}
    sx, sy = _map_coords(x, y)
    try:
        pyautogui.moveTo(sx, sy, duration=0.2)
        return {"ok": True, "moved_screen_xy": [sx, sy]}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def mouse_scroll(amount: int, x: int = -1, y: int = -1) -> dict[str, Any]:
    """Scroll vertically (positive = up, negative = down), optionally moving to (x, y) first."""
    if pyautogui is None:
        return {"ok": False, "error": "pyautogui is not installed."}
    try:
        if x >= 0 and y >= 0:
            sx, sy = _map_coords(x, y)
            pyautogui.scroll(int(amount), x=sx, y=sy)
        else:
            pyautogui.scroll(int(amount))
        return {"ok": True, "scrolled": int(amount)}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def mouse_drag(x1: int, y1: int, x2: int, y2: int, duration: float = 0.4) -> dict[str, Any]:
    """Drag mouse from (x1, y1) to (x2, y2) in screenshot coordinates."""
    if pyautogui is None:
        return {"ok": False, "error": "pyautogui is not installed."}
    sx1, sy1 = _map_coords(x1, y1)
    sx2, sy2 = _map_coords(x2, y2)
    try:
        pyautogui.moveTo(sx1, sy1)
        pyautogui.dragTo(sx2, sy2, duration=max(0.1, min(2.0, float(duration))), button="left")
        return {"ok": True, "from": [sx1, sy1], "to": [sx2, sy2]}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def keyboard_type(text: str, press_enter: bool = False) -> dict[str, Any]:
    """Type text into the active window. Uses clipboard paste for Unicode/long text."""
    if pyautogui is None:
        return {"ok": False, "error": "pyautogui is not installed."}
    log_action("keyboard_type", f"len={len(text)} enter={press_enter}")
    try:
        is_ascii = all(ord(c) < 128 for c in text)
        if is_ascii and len(text) <= 80:
            pyautogui.write(text, interval=0.015)
        elif pyperclip is not None:
            previous = None
            try:
                previous = pyperclip.paste()
            except Exception:
                pass
            pyperclip.copy(text)
            pyautogui.hotkey("ctrl", "v")
            time.sleep(0.1)
            if previous is not None:
                try:
                    pyperclip.copy(previous)
                except Exception:
                    pass
        else:
            pyautogui.write(text, interval=0.01)

        if press_enter:
            pyautogui.press("enter")
        return {"ok": True, "typed_length": len(text), "pressed_enter": press_enter}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def keyboard_press(keys: list[str]) -> dict[str, Any]:
    """Press a single key (e.g. ['enter']) or hotkey combo (e.g. ['ctrl', 'c'], ['win', 'd'])."""
    if pyautogui is None:
        return {"ok": False, "error": "pyautogui is not installed."}
    cleaned = [k.strip().lower() for k in keys if k and k.strip()]
    if not cleaned:
        return {"ok": False, "error": "No keys provided."}
    log_action("keyboard_press", "+".join(cleaned))
    try:
        if len(cleaned) == 1:
            pyautogui.press(cleaned[0])
        else:
            pyautogui.hotkey(*cleaned)
        return {"ok": True, "keys": cleaned}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def list_open_windows() -> dict[str, Any]:
    """List titles of visible open windows."""
    if gw is None:
        return {"ok": False, "error": "pygetwindow is not installed."}
    try:
        titles = [t.strip() for t in gw.getAllTitles() if t and t.strip()]
        return {"ok": True, "windows": titles[:40]}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def focus_window(title_substring: str) -> dict[str, Any]:
    """Bring the first window whose title contains the given text to the foreground."""
    if gw is None:
        return {"ok": False, "error": "pygetwindow is not installed."}
    needle = title_substring.strip().lower()
    try:
        for win in gw.getAllWindows():
            title = (win.title or "").strip()
            if needle in title.lower():
                if win.isMinimized:
                    win.restore()
                win.activate()
                time.sleep(0.15)
                return {"ok": True, "focused": title}
        return {"ok": False, "error": f"No open window matching '{title_substring}'."}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def wait_seconds(seconds: float) -> dict[str, Any]:
    """Pause briefly so apps or pages finish loading (max 10 seconds)."""
    secs = max(0.1, min(10.0, float(seconds)))
    time.sleep(secs)
    return {"ok": True, "waited": secs}
