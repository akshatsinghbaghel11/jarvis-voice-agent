from __future__ import annotations

import json
from typing import Any, Callable, Optional

from google import genai
from google.genai import types

import fast_path
import tools
from config import settings
from safety import log_action

SYSTEM_INSTRUCTION = """You are Jarvis, a fast, helpful, voice-controlled Windows computer assistant.

Rules:
1. You have full tools to operate the user's Windows PC: launch apps/URLs, control volume/media, read/write/search/manage files, run PowerShell commands, take screenshots, and control mouse/keyboard/windows.
2. Prefer fast, direct tools (`open_app`, `open_url`, `run_powershell`, file tools, `set_volume`, `media_control`) BEFORE using GUI clicking/screenshots.
3. For GUI tasks where no direct command exists, call `take_screenshot` first to inspect the screen, then pass coordinates normalized to 0..1000 for BOTH x (0=left, 1000=right) and y (0=top, 1000=bottom). Clicks are auto-scaled to the real display. Call `take_screenshot` again to verify important changes.
4. Keep your FINAL spoken reply short, clear, and natural (1-2 concise sentences). Avoid markdown, bullet lists, or reading raw file paths/URLs aloud unless asked.
5. Never claim you performed an action if the tool returned an error or was cancelled. Explain clearly what happened instead.
6. The user has safety confirmation enabled for risky actions (deletions, system changes, software installs). If a tool reports `cancelled: true`, acknowledge and stop that action.
"""


def _schema_obj(properties: dict[str, Any], required: Optional[list[str]] = None) -> types.Schema:
    return types.Schema(
        type=types.Type.OBJECT,
        properties=properties,
        required=required or [],
    )


TOOL_DECLARATIONS: list[types.FunctionDeclaration] = [
    types.FunctionDeclaration(
        name="open_app",
        description="Open a Windows application by friendly name (e.g. 'chrome', 'notepad', 'vscode', 'spotify', 'settings', 'explorer', 'calculator') or executable path.",
        parameters=_schema_obj(
            {"app_name": types.Schema(type=types.Type.STRING, description="Application name or path")},
            ["app_name"],
        ),
    ),
    types.FunctionDeclaration(
        name="open_url",
        description="Open a website URL in the default browser.",
        parameters=_schema_obj(
            {"url": types.Schema(type=types.Type.STRING, description="Full or partial URL (e.g. youtube.com)")},
            ["url"],
        ),
    ),
    types.FunctionDeclaration(
        name="set_volume",
        description="Adjust Windows volume. action is 'mute', 'unmute', 'toggle_mute', 'up', 'down', or 'set' (with level 0-100).",
        parameters=_schema_obj(
            {
                "action": types.Schema(type=types.Type.STRING, description="Volume action"),
                "level": types.Schema(type=types.Type.INTEGER, description="0-100 for 'set', or step count for up/down"),
            },
            ["action"],
        ),
    ),
    types.FunctionDeclaration(
        name="media_control",
        description="Control media playback: 'play_pause', 'next', 'previous', or 'stop'.",
        parameters=_schema_obj(
            {"action": types.Schema(type=types.Type.STRING, description="Playback action")},
            ["action"],
        ),
    ),
    types.FunctionDeclaration(
        name="get_system_info",
        description="Get current date/time, battery, CPU, RAM, disk space, and user home directory.",
        parameters=_schema_obj({}),
    ),
    types.FunctionDeclaration(
        name="clipboard_get",
        description="Read text currently copied on the Windows clipboard.",
        parameters=_schema_obj({}),
    ),
    types.FunctionDeclaration(
        name="clipboard_set",
        description="Copy text onto the Windows clipboard.",
        parameters=_schema_obj(
            {"text": types.Schema(type=types.Type.STRING, description="Text to copy")},
            ["text"],
        ),
    ),
    types.FunctionDeclaration(
        name="list_dir",
        description="List files and folders inside a directory. Supports '~' and env vars like '%USERPROFILE%'.",
        parameters=_schema_obj(
            {"path": types.Schema(type=types.Type.STRING, description="Directory path")},
            ["path"],
        ),
    ),
    types.FunctionDeclaration(
        name="search_files",
        description="Recursively search for files by glob pattern (e.g. '*.pdf') or substring.",
        parameters=_schema_obj(
            {
                "directory": types.Schema(type=types.Type.STRING, description="Directory to search"),
                "pattern": types.Schema(type=types.Type.STRING, description="Glob pattern or substring"),
                "max_results": types.Schema(type=types.Type.INTEGER, description="Maximum results (default 30)"),
            },
            ["directory", "pattern"],
        ),
    ),
    types.FunctionDeclaration(
        name="read_text_file",
        description="Read contents of a UTF-8 text file.",
        parameters=_schema_obj(
            {
                "path": types.Schema(type=types.Type.STRING, description="File path"),
                "max_chars": types.Schema(type=types.Type.INTEGER, description="Max characters to return"),
            },
            ["path"],
        ),
    ),
    types.FunctionDeclaration(
        name="write_text_file",
        description="Write or append text to a file (creates parent directories automatically).",
        parameters=_schema_obj(
            {
                "path": types.Schema(type=types.Type.STRING, description="File path"),
                "content": types.Schema(type=types.Type.STRING, description="Text content"),
                "append": types.Schema(type=types.Type.BOOLEAN, description="True to append instead of overwrite"),
            },
            ["path", "content"],
        ),
    ),
    types.FunctionDeclaration(
        name="move_or_copy_path",
        description="Copy or move a file or folder.",
        parameters=_schema_obj(
            {
                "src": types.Schema(type=types.Type.STRING, description="Source path"),
                "dst": types.Schema(type=types.Type.STRING, description="Destination path"),
                "operation": types.Schema(type=types.Type.STRING, description="'copy' or 'move'"),
            },
            ["src", "dst"],
        ),
    ),
    types.FunctionDeclaration(
        name="delete_path",
        description="Delete a file or directory (requires user confirmation when safety mode is on).",
        parameters=_schema_obj(
            {"path": types.Schema(type=types.Type.STRING, description="Path to delete")},
            ["path"],
        ),
    ),
    types.FunctionDeclaration(
        name="run_powershell",
        description="Run a Windows PowerShell command. Risky commands prompt the user for confirmation.",
        parameters=_schema_obj(
            {
                "command": types.Schema(type=types.Type.STRING, description="PowerShell command"),
                "timeout_sec": types.Schema(type=types.Type.INTEGER, description="Timeout in seconds (default 30)"),
            },
            ["command"],
        ),
    ),
    types.FunctionDeclaration(
        name="take_screenshot",
        description="Capture the primary screen so you can see what is currently displayed and obtain coordinates for clicks.",
        parameters=_schema_obj({}),
    ),
    types.FunctionDeclaration(
        name="mouse_click",
        description="Click at normalized (x, y) coordinates from the latest screenshot (0..1000 for both x and y).",
        parameters=_schema_obj(
            {
                "x": types.Schema(type=types.Type.INTEGER, description="Normalized X coordinate (0=left, 1000=right)"),
                "y": types.Schema(type=types.Type.INTEGER, description="Normalized Y coordinate (0=top, 1000=bottom)"),
                "button": types.Schema(type=types.Type.STRING, description="'left', 'right', or 'middle'"),
                "double": types.Schema(type=types.Type.BOOLEAN, description="True for double-click"),
            },
            ["x", "y"],
        ),
    ),
    types.FunctionDeclaration(
        name="mouse_move",
        description="Move mouse cursor to normalized (x, y) coordinates (0..1000 for both x and y).",
        parameters=_schema_obj(
            {
                "x": types.Schema(type=types.Type.INTEGER, description="Normalized X (0..1000)"),
                "y": types.Schema(type=types.Type.INTEGER, description="Normalized Y (0..1000)"),
            },
            ["x", "y"],
        ),
    ),
    types.FunctionDeclaration(
        name="mouse_scroll",
        description="Scroll vertically (positive=up, negative=down). Optionally move to normalized (x, y) first.",
        parameters=_schema_obj(
            {
                "amount": types.Schema(type=types.Type.INTEGER, description="Scroll units (e.g. -500 down, 500 up)"),
                "x": types.Schema(type=types.Type.INTEGER, description="Optional normalized X (0..1000)"),
                "y": types.Schema(type=types.Type.INTEGER, description="Optional normalized Y (0..1000)"),
            },
            ["amount"],
        ),
    ),
    types.FunctionDeclaration(
        name="mouse_drag",
        description="Drag mouse from normalized (x1, y1) to (x2, y2) (0..1000).",
        parameters=_schema_obj(
            {
                "x1": types.Schema(type=types.Type.INTEGER),
                "y1": types.Schema(type=types.Type.INTEGER),
                "x2": types.Schema(type=types.Type.INTEGER),
                "y2": types.Schema(type=types.Type.INTEGER),
                "duration": types.Schema(type=types.Type.NUMBER),
            },
            ["x1", "y1", "x2", "y2"],
        ),
    ),
    types.FunctionDeclaration(
        name="keyboard_type",
        description="Type text into the currently focused window.",
        parameters=_schema_obj(
            {
                "text": types.Schema(type=types.Type.STRING, description="Text to type"),
                "press_enter": types.Schema(type=types.Type.BOOLEAN, description="Press Enter after typing"),
            },
            ["text"],
        ),
    ),
    types.FunctionDeclaration(
        name="keyboard_press",
        description="Press a single key (e.g. ['enter']) or hotkey combination (e.g. ['ctrl', 'c'], ['alt', 'tab'], ['win', 'd']).",
        parameters=_schema_obj(
            {
                "keys": types.Schema(
                    type=types.Type.ARRAY,
                    items=types.Schema(type=types.Type.STRING),
                    description="Key name(s) to press",
                )
            },
            ["keys"],
        ),
    ),
    types.FunctionDeclaration(
        name="list_open_windows",
        description="List titles of visible open windows.",
        parameters=_schema_obj({}),
    ),
    types.FunctionDeclaration(
        name="focus_window",
        description="Bring an open window matching a title substring to the foreground.",
        parameters=_schema_obj(
            {"title_substring": types.Schema(type=types.Type.STRING, description="Part of window title")},
            ["title_substring"],
        ),
    ),
    types.FunctionDeclaration(
        name="wait_seconds",
        description="Pause briefly (max 10s) to let an app or web page finish loading.",
        parameters=_schema_obj(
            {"seconds": types.Schema(type=types.Type.NUMBER, description="Seconds to wait")},
            ["seconds"],
        ),
    ),
]


def _dispatch_tool(name: str, args: dict[str, Any]) -> tuple[dict[str, Any], Optional[bytes]]:
    """Execute a named tool and return (json_result, optional_png_bytes)."""
    fn_map: dict[str, Callable[..., Any]] = {
        "open_app": tools.open_app,
        "open_url": tools.open_url,
        "set_volume": tools.set_volume,
        "media_control": tools.media_control,
        "get_system_info": tools.get_system_info,
        "clipboard_get": tools.clipboard_get,
        "clipboard_set": tools.clipboard_set,
        "list_dir": tools.list_dir,
        "search_files": tools.search_files,
        "read_text_file": tools.read_text_file,
        "write_text_file": tools.write_text_file,
        "move_or_copy_path": tools.move_or_copy_path,
        "delete_path": tools.delete_path,
        "run_powershell": tools.run_powershell,
        "mouse_click": tools.mouse_click,
        "mouse_move": tools.mouse_move,
        "mouse_scroll": tools.mouse_scroll,
        "mouse_drag": tools.mouse_drag,
        "keyboard_type": tools.keyboard_type,
        "keyboard_press": tools.keyboard_press,
        "list_open_windows": tools.list_open_windows,
        "focus_window": tools.focus_window,
        "wait_seconds": tools.wait_seconds,
    }
    if name == "take_screenshot":
        return tools.take_screenshot()
    fn = fn_map.get(name)
    if fn is None:
        return {"ok": False, "error": f"Unknown tool '{name}'."}, None
    try:
        return fn(**args), None
    except TypeError as e:
        return {"ok": False, "error": f"Invalid arguments for '{name}': {e}"}, None
    except Exception as e:
        return {"ok": False, "error": f"Tool '{name}' failed: {e}"}, None


class ComputerAgent:
    """Gemini-powered multimodal tool-calling agent for Windows control."""

    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None) -> None:
        key = api_key or settings.gemini_api_key
        if not key or key == "your_gemini_api_key_here":
            raise ValueError(
                "Missing GEMINI_API_KEY. Open .env and replace 'your_gemini_api_key_here' with your Gemini API key."
            )
        self.client = genai.Client(
            api_key=key,
            http_options=types.HttpOptions(
                timeout=15000,
                retry_options=types.HttpRetryOptions(attempts=1),
            ),
        )
        self.model = model or settings.gemini_model
        self.fallback_models = [m for m in settings.gemini_fallback_models if m != self.model]
        self.history: list[types.Content] = []
        self._tool_config = types.GenerateContentConfig(
            system_instruction=SYSTEM_INSTRUCTION,
            tools=[types.Tool(function_declarations=TOOL_DECLARATIONS)],
            temperature=0.2,
        )

    def reset(self) -> None:
        """Clear conversation history."""
        self.history.clear()

    def _trim_history(self, max_turns: int = 8) -> None:
        """Keep history compact on clean user-turn boundaries and drop old screenshot bytes."""
        if len(self.history) > max_turns:
            start_idx = len(self.history) - max_turns
            # Advance to the next plain user text turn so we never split a function_call/response pair.
            while start_idx < len(self.history):
                c = self.history[start_idx]
                first_part = c.parts[0] if c.parts else None
                is_plain_user = (
                    c.role == "user"
                    and first_part is not None
                    and getattr(first_part, "function_response", None) is None
                    and getattr(first_part, "inline_data", None) is None
                )
                if is_plain_user:
                    break
                start_idx += 1
            self.history = self.history[start_idx:]

        # Strip image bytes from older messages (keep only the last 2 messages intact)
        for content in self.history[:-2]:
            if not content.parts:
                continue
            new_parts = []
            for p in content.parts:
                if getattr(p, "inline_data", None) is not None:
                    new_parts.append(types.Part.from_text(text="[previous screenshot omitted]"))
                else:
                    new_parts.append(p)
            content.parts = new_parts

    def run(self, user_text: str, on_status: Optional[Callable[[str], None]] = None) -> str:
        """Process one user command across fast-path local commands or up to MAX_AGENT_STEPS turns."""
        log_action("USER", user_text)
        if settings.fast_path_enabled:
            quick_reply = fast_path.try_fast_path(user_text, on_status=on_status)
            if quick_reply is not None:
                log_action("ASSISTANT", quick_reply)
                return quick_reply

        self._trim_history()
        self.history.append(types.Content(role="user", parts=[types.Part.from_text(text=user_text)]))

        active_model = self.model
        for step in range(1, settings.max_agent_steps + 1):
            response = None
            last_error: Optional[Exception] = None
            models_to_try = [active_model, *(m for m in [self.model, *self.fallback_models] if m != active_model)]
            for idx, candidate_model in enumerate(models_to_try):
                try:
                    response = self.client.models.generate_content(
                        model=candidate_model,
                        contents=self.history,
                        config=self._tool_config,
                    )
                    if candidate_model != active_model and on_status:
                        on_status(f"[Fallback] Using {candidate_model}")
                    active_model = candidate_model
                    break
                except Exception as e:
                    last_error = e
                    err_text = str(e).upper()
                    is_transient = any(
                        token in err_text
                        for token in (
                            "503",
                            "UNAVAILABLE",
                            "429",
                            "RESOURCE_EXHAUSTED",
                            "OVERLOADED",
                            "TIMEOUT",
                            "TIMED OUT",
                            "DEADLINE",
                        )
                    )
                    if is_transient and idx < len(models_to_try) - 1:
                        if on_status:
                            on_status(f"[Retry] {candidate_model} busy — trying {models_to_try[idx + 1]}")
                        continue
                    break

            if response is None:
                msg = f"I ran into a Gemini API error: {last_error}"
                log_action("API_ERROR", str(last_error))
                return msg

            if not response.candidates or not response.candidates[0].content:
                return "I didn't receive a response from Gemini."

            model_content = response.candidates[0].content
            self.history.append(model_content)

            fn_calls = response.function_calls or []
            if not fn_calls:
                final_text = (response.text or "").strip()
                if not final_text:
                    final_text = "Done."
                log_action("ASSISTANT", final_text)
                return final_text

            response_parts: list[types.Part] = []
            pending_images: list[tuple[str, bytes]] = []

            for call in fn_calls:
                name = call.name
                args = dict(call.args) if call.args else {}
                short_args = json.dumps(args, ensure_ascii=False)
                if len(short_args) > 120:
                    short_args = short_args[:120] + "..."
                if on_status:
                    on_status(f"[Step {step}] {name}({short_args})")

                result, png_bytes = _dispatch_tool(name, args)
                response_parts.append(
                    types.Part.from_function_response(name=name, response=result)
                )
                if png_bytes is not None:
                    pending_images.append((name, png_bytes))

            self.history.append(types.Content(role="user", parts=response_parts))

            # Attach screenshots as a follow-up multimodal user part so the model can see the screen.
            if pending_images:
                img_parts: list[types.Part] = []
                for _, img_bytes in pending_images:
                    img_parts.append(types.Part.from_text(text="Here is the requested screenshot (coordinates normalized 0..1000):"))
                    img_parts.append(types.Part.from_bytes(data=img_bytes, mime_type="image/jpeg"))
                self.history.append(types.Content(role="user", parts=img_parts))

        return "I reached the maximum number of steps for this command. Please check the screen and tell me how to continue."
