"""
ui_automation_tools.py
Low-level primitives for AI-driven desktop automation.
"""

import asyncio
import ctypes
import os
import platform
import subprocess
from ctypes import wintypes
from pathlib import Path
from typing import List

import psutil
import pyautogui
import pytesseract
from pydantic_ai import RunContext

from utilities.utilities import (
    _has_all_tokens,
    _walk_limited,
    env_path_dirs,
    filter_token_matches,
    rank_and_dedupe,
    registry_app_paths,
    registry_uninstall,
    tokenize,
)

if platform.system() == "Windows":
    pytesseract.pytesseract.tesseract_cmd = (
        r"C:\Program Files\Tesseract-OCR\tesseract.exe"
    )

# ---- CONFIG ----
pyautogui.FAILSAFE = True  # move mouse to top-left to abort
pyautogui.PAUSE = 0.5  # small delay between actions


# ---- APP CONTROL ----


async def find_app_candidates(ctx: "RunContext", app_query: str) -> List[str]:
    """
    Return plausible .lnk/.exe paths for an app name.
    Searches Start Menu, Desktop, Steam/Epic/GOG, Program Files trees (bounded),
    PATH dirs, and Registry (Uninstall + App Paths). Sorted by relevance.
    """
    print("-- TOOL USED -- Finding app candidates for:", app_query)
    if platform.system() != "Windows":
        return []

    tokens = tokenize(app_query)
    if not tokens:
        return []

    home = Path.home()
    roots_shortcuts = [
        # Start Menu shortcuts
        home / r"AppData/Roaming/Microsoft/Windows/Start Menu/Programs",
        Path(r"C:\ProgramData\Microsoft\Windows\Start Menu\Programs"),
        # Desktops
        home / "Desktop",
        Path(r"C:\Users\Public\Desktop"),
        home / "OneDrive/Desktop",
    ]

    roots_games = [
        # Steam
        Path(r"C:\Program Files (x86)\Steam\steamapps\common"),
        Path(r"C:\Program Files\Steam\steamapps\common"),
        # Epic and GOG common defaults
        Path(r"C:\Program Files\Epic Games"),
        Path(r"C:\Program Files (x86)\GOG Galaxy\Games"),
    ]

    roots_program_files = [
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")),
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")),
    ]

    candidates: List[Path] = []

    # 1) Start Menu and Desktop shortcuts (.lnk) — fastest and best for non-Steam apps/MS Store
    for root in roots_shortcuts:
        if root.exists():
            for p in _walk_limited(root, max_depth=5):
                if p.suffix.lower() == ".lnk":
                    candidates.append(p)
        await asyncio.sleep(0)

    # 2) Registry: App Paths maps app.exe -> full path
    for disp, exe_path in registry_app_paths():
        p = Path(exe_path)
        if p.suffix.lower() == ".exe":
            if _has_all_tokens(f"{disp} {p.stem} {p.parent.name}", tokens):
                candidates.append(p)
    await asyncio.sleep(0)

    # 3) Registry: Uninstall DisplayIcon / InstallLocation
    for disp, exe_path in registry_uninstall():
        p = Path(exe_path)
        if p.suffix.lower() == ".exe" and _has_all_tokens(
            f"{disp} {p.stem} {p.parent.name}", tokens
        ):
            candidates.append(p)
    await asyncio.sleep(0)

    # 4) Games folders (Steam/Epic/GOG) — keep depth modest
    for root in roots_games:
        if root.exists():
            for p in _walk_limited(root, max_depth=3):
                if p.suffix.lower() == ".exe":
                    candidates.append(p)
        await asyncio.sleep(0)

    # 5) Program Files bounded scan for .exe
    for root in roots_program_files:
        if root.exists():
            for p in _walk_limited(root, max_depth=2):
                if p.suffix.lower() == ".exe":
                    candidates.append(p)
        await asyncio.sleep(0)

    # 6) PATH directories for portable tools
    for d in env_path_dirs():
        if d.exists():
            for p in d.glob("*.exe"):
                candidates.append(p)
    await asyncio.sleep(0)

    # Filter to token matches over filename + immediate parent, then rank and dedupe
    filtered = filter_token_matches(candidates, tokens)
    ranked = rank_and_dedupe(filtered, tokens)
    return ranked[:200]  # cap to keep responses manageable


async def open_app(ctx: RunContext, app_path: str) -> str:
    """Open or focus a desktop app on Windows. Accepts .exe, .lnk, folder, or human app name."""
    print("-- TOOL USED -- Opening app:", app_path)
    try:
        if platform.system() != "Windows":
            return "ERROR_UNSUPPORTED_OS: Windows only"

        # reject obvious invalid Windows paths (colon beyond drive letter) ---
        if len(app_path) >= 3 and ":" in app_path[2:]:
            return f"ERROR_INVALID_PATH_CHARS: {app_path}"

        p = Path(app_path)

        # Absolute/explicit path given?
        if p.drive:
            if not p.exists():
                return f"ERROR_PATH_NOT_FOUND: {app_path}"
            os.startfile(str(p))
            await asyncio.sleep(3)
            return f"OPENED:{p}"

        # no match: tell agent to use the finder tool ---
        return f"ERROR_NOT_FOUND: no match for '{app_path}'. Use find_app_candidates first."

    except Exception as e:
        return f"ERROR_OPEN_APP: {e}"


async def close_app(
    ctx: "RunContext", target, *, force: bool = False, timeout: float = 3.0
) -> str:
    """Close Windows apps by name/exe/path/title. target: str | list[str]."""
    print("-- TOOL USED -- Closing app:", target)
    if platform.system() != "Windows":
        return "ERROR_UNSUPPORTED_OS: Windows only"

    # normalize targets
    if isinstance(target, (list, tuple, set)):
        targets = [str(t).strip().lower() for t in target if str(t).strip()]
    elif isinstance(target, str):
        targets = [target.strip().lower()] if target.strip() else []
    else:
        return "ERROR_INVALID_INPUT: target must be str or list[str]"
    if not targets:
        return "ERROR_INVALID_INPUT: empty target"

    # optional exact exe path hint
    path_hints = set()
    for t in targets:
        try:
            p = Path(t)
            if p.drive:
                path_hints.add(str(p.resolve()).lower())
        except Exception:
            pass

    # Win32
    user32 = ctypes.windll.user32
    WM_CLOSE = 0x0010
    EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    def safe_cmd(info):
        cl = info.get("cmdline")
        if isinstance(cl, list):
            return " ".join(map(str, cl)).lower()
        if isinstance(cl, str):
            return cl.lower()
        return ""

    pids = set()

    # collect by processes
    for proc in psutil.process_iter(["pid", "name", "exe", "cmdline"]):
        try:
            name = (proc.info["name"] or "").lower()
            exe = (proc.info["exe"] or "").lower()
            cmd = safe_cmd(proc.info)

            match = False
            if path_hints and exe in path_hints:
                match = True
            else:
                for q in targets:
                    if q in name or q in exe or q in cmd:
                        match = True
                        break
            if match:
                pids.add(proc.info["pid"])
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    # collect by window title
    @EnumWindowsProc
    def _enum_titles(hwnd, lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        ttl = buf.value.lower()
        for q in targets:
            if q and q in ttl:
                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value:
                    pids.add(pid.value)
                break
        return True

    user32.EnumWindows(_enum_titles, 0)

    if not pids:
        return f"ERROR_NOT_FOUND: no match for {targets}"

    # try WM_CLOSE first
    @EnumWindowsProc
    def _post_close(hwnd, lparam):
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == lparam:
            user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
        return True

    for pid in list(pids):
        user32.EnumWindows(_post_close, pid)
    await asyncio.sleep(timeout)

    # terminate survivors
    survivors = []
    for pid in list(pids):
        if psutil.pid_exists(pid):
            try:
                p = psutil.Process(pid)
                p.terminate()
                survivors.append(p)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass

    gone, alive = psutil.wait_procs(survivors, timeout=0.7)
    alive = [p for p in alive if psutil.pid_exists(p.pid)]

    # force kill tree if needed
    if alive and (force or True):
        for p in alive:
            try:
                subprocess.run(
                    ["taskkill", "/PID", str(p.pid), "/T", "/F"],
                    capture_output=True,
                    text=True,
                    check=False,
                )
            except Exception:
                pass

    closed, still = [], []
    for pid in pids:
        (still if psutil.pid_exists(pid) else closed).append(pid)

    return f"CLOSE_RESULT: closed={closed} alive={still}"
