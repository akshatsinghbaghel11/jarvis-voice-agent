from __future__ import annotations

import datetime
import re
from pathlib import Path
from typing import Callable, Optional

from config import settings

# Patterns that indicate potentially destructive, privileged, or irreversible PowerShell actions.
_RISKY_PATTERNS: list[tuple[str, str]] = [
    (r"\b(Remove-Item|ri|rm|del|erase|rmdir|rd)\b", "deletes files or folders"),
    (r"\b(Clear-Content|clc|Clear-Disk|Format-Volume|Format-Disk|diskpart)\b", "erases or formats data"),
    (r"\bformat(\.com)?\s+[a-z]:", "formats a drive"),
    (r"\b(Stop-Computer|Restart-Computer|shutdown(\.exe)?|logoff)\b", "shuts down, restarts, or logs off Windows"),
    (r"\b(reg\s+(delete|add)|Remove-ItemProperty|Set-ItemProperty\s+HK)", "modifies the Windows registry"),
    (r"\b(Set-ExecutionPolicy|Unblock-File)\b", "changes script security policy"),
    (r"\b(Stop-Service|Remove-Service|sc(\.exe)?\s+(delete|stop|config))\b", "stops or modifies a Windows service"),
    (r"\b(Stop-Process|spps|taskkill(\.exe)?|kill)\b", "terminates running processes"),
    (r"\b(netsh|New-NetFirewallRule|Remove-NetFirewallRule|Disable-NetFirewallProfile)\b", "changes network or firewall settings"),
    (r"\b(net\s+user|net\s+localgroup|takeown|icacls)\b", "modifies users or file permissions"),
    (r"-Verb\s+RunAs", "requests administrator elevation"),
    (r"\b(Invoke-Expression|iex)\b", "dynamically executes code"),
    (r"\b(Invoke-WebRequest|iwr|Invoke-RestMethod|irm|curl)\b.*\|", "downloads and pipes remote content"),
    (r"\b(winget\s+(install|uninstall)|choco\s+(install|uninstall)|pip\s+uninstall)\b", "installs or uninstalls software"),
]


def is_risky_powershell(command: str) -> tuple[bool, str]:
    """Return (True, reason) if a PowerShell command looks destructive or sensitive."""
    for pattern, reason in _RISKY_PATTERNS:
        if re.search(pattern, command, flags=re.IGNORECASE):
            return True, reason
    return False, ""


def log_action(event: str, detail: str = "") -> None:
    """Append a timestamped line to the agent audit log."""
    try:
        log_path: Path = settings.log_file
        log_path.parent.mkdir(parents=True, exist_ok=True)
        ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        clean_detail = detail.replace("\r", " ").replace("\n", "\\n")
        if len(clean_detail) > 600:
            clean_detail = clean_detail[:600] + "..."
        with log_path.open("a", encoding="utf-8") as f:
            f.write(f"[{ts}] {event}: {clean_detail}\n")
    except Exception:
        pass


ConfirmCallback = Callable[[str, str], bool]


def default_console_confirm(action_label: str, detail: str) -> bool:
    """Prompt the user in the terminal before a risky action."""
    print("\n" + "=" * 60)
    print(f"[CONFIRMATION REQUIRED] {action_label}")
    print(f"Detail: {detail}")
    print("=" * 60)
    try:
        answer = input("Proceed? [y/N]: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        return False
    return answer in {"y", "yes", "ok", "proceed", "confirm"}


def check_confirmation(
    action_label: str,
    detail: str,
    confirm_fn: Optional[ConfirmCallback] = None,
) -> bool:
    """Check whether a risky action is allowed."""
    if not settings.confirm_risky_actions:
        log_action("AUTO_ALLOWED_RISKY", f"{action_label} | {detail}")
        return True
    fn = confirm_fn or default_console_confirm
    allowed = fn(action_label, detail)
    log_action("CONFIRM_ALLOWED" if allowed else "CONFIRM_DENIED", f"{action_label} | {detail}")
    return allowed
