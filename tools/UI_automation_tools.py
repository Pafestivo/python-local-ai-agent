"""
ui_automation_tools.py
Low-level primitives for AI-driven desktop automation.
"""

import asyncio
import base64
import os
import subprocess
from io import BytesIO
from typing import Optional

import pyautogui
import pytesseract
from PIL import Image
from pydantic_ai import RunContext

# ---- CONFIG ----
pyautogui.FAILSAFE = True  # move mouse to top-left to abort
pyautogui.PAUSE = 0.5  # small delay between actions


# ---- APP CONTROL ----


async def open_app(ctx: RunContext, app_path: str) -> str:
    """Open or focus a desktop app."""
    try:
        subprocess.Popen([app_path])
        await asyncio.sleep(5)
        return f"Opened app: {app_path}"
    except Exception as e:
        return f"Error opening app {app_path}: {e}"


async def close_app(ctx: RunContext, process_name: str) -> str:
    """Close a desktop app by process name."""
    try:
        if os.name == "nt":
            os.system(f"taskkill /F /IM {process_name}")
        else:
            os.system(f"pkill {process_name}")
        return f"Closed app: {process_name}"
    except Exception as e:
        return f"Error closing {process_name}: {e}"


# ---- MOUSE INTERACTION ----


async def click_coords(ctx: RunContext, x: int, y: int) -> str:
    """Click a specific screen coordinate."""
    pyautogui.click(x, y)
    return f"Clicked at coordinates ({x}, {y})"


async def click_image(ctx: RunContext, image_path: str, confidence: float = 0.8) -> str:
    """
    Find an image on screen and click it.
    The image should be a small .png screenshot of a UI element.
    """
    try:
        loc = pyautogui.locateCenterOnScreen(image_path, confidence=confidence)
        if not loc:
            return f"Image not found: {image_path}"
        pyautogui.click(loc)
        return f"Clicked on {image_path} at {loc}"
    except Exception as e:
        return f"Error clicking image {image_path}: {e}"


# ---- KEYBOARD INPUT ----


async def type_text(ctx: RunContext, text: str) -> str:
    """Type text into the active window."""
    pyautogui.typewrite(text)
    return f"Typed text: {text}"


async def press_key(ctx: RunContext, key: str) -> str:
    """Press a single keyboard key (e.g. 'enter', 'tab', 'esc')."""
    pyautogui.press(key)
    return f"Pressed key: {key}"


# ---- VISUAL FEEDBACK ----


async def wait_for_image(
    ctx: RunContext, image_path: str, timeout: int = 15, confidence: float = 0.8
) -> str:
    """Wait until an image appears on screen or timeout."""
    start = asyncio.get_event_loop().time()
    while asyncio.get_event_loop().time() - start < timeout:
        loc = pyautogui.locateOnScreen(image_path, confidence=confidence)
        if loc:
            return f"Image found: {image_path}"
        await asyncio.sleep(1)
    return f"Timeout waiting for image: {image_path}"


async def screenshot(ctx: RunContext, path: Optional[str] = None) -> str:
    """Capture a screenshot and return the file path."""
    try:
        if not path:
            path = "screenshot.png"
        pyautogui.screenshot(path)
        return f"Screenshot saved to {path}"
    except Exception as e:
        return f"Error taking screenshot: {e}"


async def get_screen_text(
    ctx: RunContext, region: Optional[tuple[int, int, int, int]] = None
) -> str:
    """
    Capture the screen (or region) and extract visible text using OCR.
    region format: (left, top, width, height)
    """
    try:
        img = pyautogui.screenshot(region=region)
        text = pytesseract.image_to_string(img)
        return text.strip() or "No text detected."
    except Exception as e:
        return f"Error performing OCR: {e}"


async def describe_screen(
    ctx: RunContext, region: Optional[tuple[int, int, int, int]] = None
) -> str:
    """
    Capture the screen (or region), encode as base64, and let the LLM describe what it sees.
    Requires your LLM to support vision input (e.g., GPT-4o, Gemini, Claude 3.5 Sonnet).
    """
    try:
        img = pyautogui.screenshot(region=region)
        buf = BytesIO()
        img.save(buf, format="PNG")
        img_b64 = base64.b64encode(buf.getvalue()).decode("utf-8")

        # Vision-capable models interpret this base64 string
        return {
            "image_base64": img_b64,
            "note": "Use the image to determine what is currently visible on screen.",
        }
    except Exception as e:
        return f"Error describing screen: {e}"


async def wait_for_text(ctx: RunContext, text_snippet: str, timeout: int = 15) -> str:
    """
    Wait until a specific text appears on screen.
    Useful for waiting for 'Export Complete' popups, etc.
    """
    start = asyncio.get_event_loop().time()
    while asyncio.get_event_loop().time() - start < timeout:
        img = pyautogui.screenshot()
        text = pytesseract.image_to_string(img)
        if text_snippet.lower() in text.lower():
            return f"Detected text: '{text_snippet}'"
        await asyncio.sleep(1)
    return f"Timeout waiting for text: '{text_snippet}'"
