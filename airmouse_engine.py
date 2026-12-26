"""Hand-tracking engine used by the AirMouse desktop app.

The engine owns the webcam, MediaPipe hand tracking and all mouse/keyboard
output in a background thread.  The HTML/CSS/JS interface only reads
snapshots and sends configuration edits through a thin controller, so the
window always stays responsive and no tracking logic lives in JavaScript.
"""

from __future__ import annotations

import copy
import ctypes
import json
import math
import os
import sys
import threading
import time
import urllib.request
from pathlib import Path

import cv2
import mediapipe as mp
import numpy as np
import pyautogui


# ---------------------------------------------------------------------------
# Gestures
# ---------------------------------------------------------------------------

GESTURE_ORDER = [
    "index_pinch",
    "middle_pinch",
    "ring_pinch",
    "pinky_pinch",
    "fist",
    "open_palm",
    "peace",
    "thumbs_up",
    "point",
    "wrist",
]

BINDABLE_GESTURES = GESTURE_ORDER[:-1]
PINCH_GESTURES = ["index_pinch", "middle_pinch", "ring_pinch", "pinky_pinch"]
POSE_GESTURES = ["fist", "open_palm", "peace", "thumbs_up", "point"]

GESTURE_INFO = {
    "index_pinch": {
        "name": "Index pinch",
        "type": "Pinch",
        "description": "Touch your thumb and index fingertip together. Release to finish the action.",
    },
    "middle_pinch": {
        "name": "Middle pinch",
        "type": "Pinch",
        "description": "Touch your thumb and middle fingertip together. Release to finish the action.",
    },
    "ring_pinch": {
        "name": "Ring pinch",
        "type": "Pinch",
        "description": "Touch your thumb and ring fingertip together. Release to finish the action.",
    },
    "pinky_pinch": {
        "name": "Pinky pinch",
        "type": "Pinch",
        "description": "Touch your thumb and little fingertip together. Release to finish the action.",
    },
    "fist": {
        "name": "Fist hold",
        "type": "Pose",
        "description": "Curl all four fingers into a fist and hold briefly. The pointer pauses immediately while the action fires after the hold time. Open your hand to reset.",
    },
    "open_palm": {
        "name": "Open palm",
        "type": "Pose",
        "description": "Spread and extend all four fingers, like a stop gesture, and hold briefly.",
    },
    "peace": {
        "name": "Peace sign",
        "type": "Pose",
        "description": "Raise your index and middle fingers in a V while the other two stay curled.",
    },
    "thumbs_up": {
        "name": "Thumbs up",
        "type": "Pose",
        "description": "Curl your fingers and extend your thumb. Hold for the trigger time.",
    },
    "point": {
        "name": "Point",
        "type": "Pose",
        "description": "Extend only your index finger with the others curled, then hold briefly.",
    },
    "wrist": {
        "name": "Wrist move",
        "type": "Core",
        "description": "Moving your wrist moves the on-screen pointer. This is the core mouse control and is always active while tracking.",
    },
}

MOUSE_ACTIONS = [
    ("left_click", "Left click"),
    ("right_click", "Right click"),
    ("middle_click", "Middle click"),
    ("double_click", "Double click"),
    ("scroll", "Scroll (vertical hand movement)"),
]
MOUSE_ACTION_LABELS = dict(MOUSE_ACTIONS)
MOUSE_ACTION_KEYS = [key for key, _ in MOUSE_ACTIONS]

ACTION_TYPES = [
    ("none", "No action"),
    ("mouse", "Mouse action"),
    ("hotkey", "Keyboard shortcut"),
    ("macro", "Macro"),
]

MODIFIER_KEYS = {"ctrl", "alt", "shift", "win"}
DEFAULT_HOLD = {"fist": 0.65, "open_palm": 0.45, "peace": 0.45, "thumbs_up": 0.45, "point": 0.45}

HOTKEY_ALIASES = {
    "control": "ctrl",
    "ctl": "ctrl",
    "ctrl": "ctrl",
    "option": "alt",
    "opt": "alt",
    "alt": "alt",
    "shift": "shift",
    "windows": "win",
    "window": "win",
    "super": "win",
    "cmd": "win",
    "command": "win",
    "meta": "win",
    "win": "win",
    "return": "enter",
    "enter": "enter",
    "escape": "esc",
    "esc": "esc",
    "spacebar": "space",
    "space": "space",
    "tab": "tab",
    "bksp": "backspace",
    "back": "backspace",
    "backspace": "backspace",
    "del": "delete",
    "delete": "delete",
    "ins": "insert",
    "insert": "insert",
    "home": "home",
    "end": "end",
    "pgup": "pageup",
    "page_up": "pageup",
    "pageup": "pageup",
    "pgdn": "pagedown",
    "page_down": "pagedown",
    "pagedown": "pagedown",
    "up": "up",
    "down": "down",
    "left": "left",
    "right": "right",
    "prtsc": "printscreen",
    "prtscr": "printscreen",
    "prntscrn": "printscreen",
    "printscreen": "printscreen",
    "pause": "pause",
    "capslock": "capslock",
    "numlock": "numlock",
    "scrolllock": "scrolllock",
    "apps": "apps",
    "menu": "apps",
    "plus": "+",
    "minus": "-",
    "comma": ",",
    "period": ".",
    "dot": ".",
    "slash": "/",
    "backslash": "\\",
    "semicolon": ";",
    "quote": "'",
    "backtick": "`",
    "grave": "`",
    "leftbracket": "[",
    "rightbracket": "]",
    "equal": "=",
    "playpause": "playpause",
    "nexttrack": "nexttrack",
    "prevtrack": "prevtrack",
    "volumemute": "volumemute",
    "volumedown": "volumedown",
    "volumeup": "volumeup",
    "sleep": "sleep",
}

NAMED_KEYS = {
    "enter", "esc", "space", "tab", "backspace", "delete", "insert", "home",
    "end", "pageup", "pagedown", "up", "down", "left", "right", "printscreen",
    "pause", "capslock", "numlock", "scrolllock", "apps", "add", "subtract",
    "multiply", "divide", "decimal", "playpause", "nexttrack", "prevtrack",
    "volumemute", "volumedown", "volumeup", "sleep", "browserback",
    "browserforward", "browserrefresh", "browserhome", "browsersearch",
    "browserfavorites", "browserstop", "launchmail", "launchmediaselect",
    "launchapp1", "launchapp2",
}
NAMED_KEYS.update({f"f{i}" for i in range(1, 25)})
NAMED_KEYS.update({f"num{i}" for i in range(10)})
VALID_KEYS = MODIFIER_KEYS | NAMED_KEYS

DISPLAY_KEYS = {
    "ctrl": "Ctrl", "alt": "Alt", "shift": "Shift", "win": "Win",
    "enter": "Enter", "esc": "Esc", "space": "Space", "tab": "Tab",
    "backspace": "Backspace", "delete": "Delete", "insert": "Insert",
    "home": "Home", "end": "End", "pageup": "PgUp", "pagedown": "PgDn",
    "up": "Up", "down": "Down", "left": "Left", "right": "Right",
    "printscreen": "PrtSc", "pause": "Pause", "capslock": "CapsLock",
    "numlock": "NumLock", "scrolllock": "ScrollLock", "apps": "Menu",
    "playpause": "Play/Pause", "nexttrack": "Next Track", "prevtrack": "Prev Track",
    "volumemute": "Mute", "volumedown": "Volume Down", "volumeup": "Volume Up",
}


# ---------------------------------------------------------------------------
# Actions
# ---------------------------------------------------------------------------


def parse_hotkey(text: str) -> list[str]:
    """Parse 'ctrl+shift+s' into canonical pyautogui key names.

    Raises ValueError with a user-readable message when the shortcut is invalid.
    """
    if not isinstance(text, str):
        raise ValueError("Shortcut must be text.")
    cleaned = text.strip()
    if not cleaned:
        raise ValueError("Enter a shortcut, for example ctrl+c or win+h.")
    tokens = [token.strip() for token in cleaned.split("+")]
    tokens = [token for token in tokens if token]
    if not tokens:
        raise ValueError("Enter at least one key.")

    modifiers: list[str] = []
    regular: list[str] = []
    for token in tokens:
        lowered = token.lower()
        canonical = HOTKEY_ALIASES.get(lowered)
        if canonical is None:
            if len(token) == 1 and not token.isspace():
                canonical = lowered
            elif lowered in VALID_KEYS:
                canonical = lowered
            else:
                raise ValueError(f"Unknown key: '{token}'.")
        if canonical in MODIFIER_KEYS:
            if canonical not in modifiers:
                modifiers.append(canonical)
        else:
            regular.append(canonical)

    if len(regular) != 1:
        raise ValueError("Use modifiers plus one key, for example ctrl+shift+s.")
    order = ["ctrl", "alt", "shift", "win"]
    modifiers.sort(key=order.index)
    return modifiers + regular


def format_key(key: str) -> str:
    if key in DISPLAY_KEYS:
        return DISPLAY_KEYS[key]
    if len(key) == 1:
        return key.upper() if key.isalpha() else key
    if key.startswith("f") and key[1:].isdigit():
        return key.upper()
    if key.startswith("num") and key[3:].isdigit():
        return "Num" + key[3:]
    return key.capitalize()


def format_hotkey(keys: list[str]) -> str:
    return " + ".join(format_key(key) for key in keys)


def parse_macro(text: str) -> list[dict]:
    """Parse the simple one-step-per-line macro format.

    Supported lines:
        type: hello world
        wait: 0.5
        ctrl+c
        win+h
        enter
    Blank lines and lines starting with # are ignored.
    """
    if not isinstance(text, str):
        raise ValueError("Macro must be text.")
    steps: list[dict] = []
    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        lowered = line.lower()
        if lowered.startswith("type:"):
            content = line[5:]
            if content.startswith(" "):
                content = content[1:]
            if not content:
                raise ValueError(f"Line {line_no}: type: needs some text after it.")
            steps.append({"kind": "type", "text": content})
        elif lowered.startswith("wait:"):
            value = line[5:].strip()
            try:
                seconds = float(value)
            except ValueError as exc:
                raise ValueError(f"Line {line_no}: wait: needs a number of seconds.") from exc
            if not (0.0 <= seconds <= 30.0):
                raise ValueError(f"Line {line_no}: wait must be between 0 and 30 seconds.")
            steps.append({"kind": "wait", "seconds": seconds})
        else:
            try:
                keys = parse_hotkey(line)
            except ValueError as exc:
                raise ValueError(f"Line {line_no}: {exc}") from exc
            steps.append({"kind": "hotkey", "keys": keys})
    if not steps:
        raise ValueError("Add at least one macro step.")
    if len(steps) > 40:
        raise ValueError("Keep macros to 40 steps or fewer.")
    return steps


def format_macro(steps: list[dict]) -> str:
    lines = []
    for step in steps:
        kind = step.get("kind")
        if kind == "type":
            lines.append(f"type: {step.get('text', '')}")
        elif kind == "wait":
            lines.append(f"wait: {float(step.get('seconds', 0.0)):g}")
        else:
            lines.append(format_hotkey(step.get("keys", [])))
    return "\n".join(lines)


def macro_summary(keys: list[str] | None = None, steps: list[dict] | None = None) -> str:
    if steps is None:
        steps = []
    count = len(steps)
    return f"Macro ({count} step{'s' if count != 1 else ''})"


def binding_summary(binding: dict | None) -> str:
    """Short human-readable action label used in lists and summaries."""
    if not binding:
        return "Not bound"
    kind = binding.get("type", "none")
    if kind == "none":
        return "Not bound"
    if kind == "mouse":
        action = binding.get("action")
        if action == "scroll":
            return "Scroll (vertical)"
        return MOUSE_ACTION_LABELS.get(action, "Mouse action")
    if kind == "hotkey":
        return format_hotkey(binding.get("keys", []))
    if kind == "macro":
        return macro_summary(steps=binding.get("steps", []))
    return "Not bound"


def binding_uses_scroll(binding: dict | None) -> bool:
    return bool(binding and binding.get("type") == "mouse" and binding.get("action") == "scroll")


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


def default_binding(gesture: str) -> dict:
    hold = DEFAULT_HOLD.get(gesture, 0.0)
    defaults = {
        "index_pinch": {"type": "mouse", "action": "left_click"},
        "middle_pinch": {"type": "mouse", "action": "right_click"},
        "ring_pinch": {"type": "mouse", "action": "scroll"},
        "pinky_pinch": {"type": "mouse", "action": "middle_click"},
        "fist": {"type": "hotkey", "keys": ["win", "h"]},
    }
    binding = copy.deepcopy(defaults.get(gesture, {"type": "none"}))
    binding["hold"] = hold
    return binding


def default_config() -> dict:
    return {
        "version": 1,
        "sensitivity": {
            "cursor_speed": 4.0,
            "smoothing": 82.0,
            "deadzone": 0.0015,
            "scroll_speed": 1.0,
        },
        "tracking": {
            "confirm_frames": 2,
            "pinch_start": 0.82,
            "pinch_release": 1.02,
            "release_delay": 0.18,
            "scroll_deadzone": 0.006,
            "scroll_smoothing": 78.0,
            "scroll_momentum": 55.0,
            "cursor_acceleration": 45.0,
            "camera_index": 0,
            "control_hand": "Left",
            "detection_confidence": 0.90,
            "snap_to_buttons": True,
            "show_skeleton": True,
            "auto_start": False,
        },
        "bindings": {gesture: default_binding(gesture) for gesture in BINDABLE_GESTURES},
    }


def _to_float(value, fallback: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return fallback
    if not math.isfinite(number):
        return fallback
    return number


def _to_int(value, fallback: int) -> int:
    try:
        return int(round(float(value)))
    except (TypeError, ValueError):
        return fallback


def _to_bool(value, fallback: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"1", "true", "yes", "on"}:
            return True
        if lowered in {"0", "false", "no", "off"}:
            return False
    return fallback


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def sanitize_hotkey(raw) -> list[str] | None:
    if isinstance(raw, list):
        raw = "+".join(str(item) for item in raw)
    if not isinstance(raw, str):
        return None
    try:
        return parse_hotkey(raw)
    except ValueError:
        return None


def sanitize_macro(raw) -> list[dict] | None:
    if isinstance(raw, str):
        try:
            return parse_macro(raw)
        except ValueError:
            return None
    if not isinstance(raw, list):
        return None
    steps: list[dict] = []
    for step in raw:
        if not isinstance(step, dict):
            return None
        kind = step.get("kind")
        if kind == "hotkey":
            keys = sanitize_hotkey(step.get("keys"))
            if not keys:
                return None
            steps.append({"kind": "hotkey", "keys": keys})
        elif kind == "type":
            text = step.get("text")
            if not isinstance(text, str) or not text:
                return None
            steps.append({"kind": "type", "text": text})
        elif kind == "wait":
            seconds = _to_float(step.get("seconds"), -1.0)
            if not (0.0 <= seconds <= 30.0):
                return None
            steps.append({"kind": "wait", "seconds": seconds})
        else:
            return None
    return steps or None


def sanitize_binding(gesture: str, raw) -> dict:
    fallback = default_binding(gesture)
    if not isinstance(raw, dict):
        return fallback
    kind = raw.get("type")
    hold = clamp(_to_float(raw.get("hold"), fallback.get("hold", 0.0)), 0.15, 2.0)
    hold = round(hold, 2) if gesture in POSE_GESTURES else 0.0

    if kind == "none":
        return {"type": "none", "hold": hold}
    if kind == "mouse":
        action = raw.get("action")
        if action == "drag":
            # Older configs had a separate hold-left-button action.  Left click
            # already holds the button while the pinch is active, so pinch can
            # drag just as well; migrate transparently.
            action = "left_click"
        if action not in MOUSE_ACTION_LABELS:
            return fallback
        return {"type": "mouse", "action": action, "hold": hold}
    if kind == "hotkey":
        keys = sanitize_hotkey(raw.get("keys"))
        if not keys:
            return fallback
        return {"type": "hotkey", "keys": keys, "hold": hold}
    if kind == "macro":
        steps = sanitize_macro(raw.get("steps"))
        if not steps:
            return fallback
        return {"type": "macro", "steps": steps, "hold": hold}
    return fallback


def sanitize_config(raw) -> dict:
    cfg = default_config()
    if not isinstance(raw, dict):
        return cfg

    sens_raw = raw.get("sensitivity") if isinstance(raw.get("sensitivity"), dict) else {}
    sens = cfg["sensitivity"]
    sens["cursor_speed"] = round(clamp(_to_float(sens_raw.get("cursor_speed"), sens["cursor_speed"]), 1.0, 10.0), 1)
    sens["smoothing"] = round(clamp(_to_float(sens_raw.get("smoothing"), sens["smoothing"]), 0.0, 95.0), 1)
    sens["deadzone"] = round(clamp(_to_float(sens_raw.get("deadzone"), sens["deadzone"]), 0.0, 0.010), 4)
    sens["scroll_speed"] = round(clamp(_to_float(sens_raw.get("scroll_speed"), sens["scroll_speed"]), 0.25, 2.5), 2)

    track_raw = raw.get("tracking") if isinstance(raw.get("tracking"), dict) else {}
    track = cfg["tracking"]
    track["confirm_frames"] = _to_int(clamp(_to_int(track_raw.get("confirm_frames"), track["confirm_frames"]), 1, 8), track["confirm_frames"])
    pinch_start = round(clamp(_to_float(track_raw.get("pinch_start"), track["pinch_start"]), 0.50, 0.95), 2)
    pinch_release = round(clamp(_to_float(track_raw.get("pinch_release"), track["pinch_release"]), 0.60, 1.40), 2)
    track["pinch_release"] = max(pinch_release, round(pinch_start + 0.02, 2))
    if track["pinch_release"] > 1.40:
        track["pinch_start"] = 0.95
        track["pinch_release"] = 1.40
    else:
        track["pinch_start"] = pinch_start
    track["release_delay"] = round(clamp(_to_float(track_raw.get("release_delay"), track["release_delay"]), 0.0, 0.60), 2)
    track["scroll_deadzone"] = round(clamp(_to_float(track_raw.get("scroll_deadzone"), track["scroll_deadzone"]), 0.0, 0.03), 3)
    track["scroll_smoothing"] = round(clamp(_to_float(track_raw.get("scroll_smoothing"), track["scroll_smoothing"]), 0.0, 90.0), 1)
    track["scroll_momentum"] = round(clamp(_to_float(track_raw.get("scroll_momentum"), track["scroll_momentum"]), 0.0, 100.0), 0)
    track["cursor_acceleration"] = round(clamp(_to_float(track_raw.get("cursor_acceleration"), track["cursor_acceleration"]), 0.0, 100.0), 1)
    track["camera_index"] = _to_int(clamp(_to_int(track_raw.get("camera_index"), track["camera_index"]), 0, 4), track["camera_index"])
    hand = str(track_raw.get("control_hand", track["control_hand"])).strip().capitalize()
    track["control_hand"] = hand if hand in {"Left", "Right"} else "Left"
    track["detection_confidence"] = round(clamp(_to_float(track_raw.get("detection_confidence"), track["detection_confidence"]), 0.50, 0.98), 2)
    track["snap_to_buttons"] = _to_bool(track_raw.get("snap_to_buttons"), track["snap_to_buttons"])
    track["show_skeleton"] = _to_bool(track_raw.get("show_skeleton"), track["show_skeleton"])
    track["auto_start"] = _to_bool(track_raw.get("auto_start"), track["auto_start"])

    bind_raw = raw.get("bindings") if isinstance(raw.get("bindings"), dict) else {}
    for gesture in BINDABLE_GESTURES:
        cfg["bindings"][gesture] = sanitize_binding(gesture, bind_raw.get(gesture))
    return cfg


def config_path() -> Path:
    override = os.environ.get("AIRMOUSE_CONFIG")
    if override:
        return Path(override).expanduser()
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA", str(Path.home())))
        return base / "AirMouse" / "config.json"
    return Path.home() / ".config" / "airmouse" / "config.json"


def load_config(path: Path | str | None = None) -> dict:
    target = Path(path) if path is not None else config_path()
    try:
        with open(target, "r", encoding="utf-8") as handle:
            raw = json.load(handle)
    except (OSError, ValueError):
        return default_config()
    return sanitize_config(raw)


def save_config(cfg: dict, path: Path | str | None = None) -> Path:
    target = Path(path) if path is not None else config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    clean = sanitize_config(cfg)
    temp = target.with_suffix(target.suffix + ".tmp")
    with open(temp, "w", encoding="utf-8") as handle:
        json.dump(clean, handle, indent=2)
    os.replace(temp, target)
    return target


# ---------------------------------------------------------------------------
# Geometry / gesture detection helpers
# ---------------------------------------------------------------------------

HAND_CONNECTIONS = (
    (0, 1), (1, 2), (2, 3), (3, 4),
    (0, 5), (5, 6), (6, 7), (7, 8),
    (5, 9), (9, 10), (10, 11), (11, 12),
    (9, 13), (13, 14), (14, 15), (15, 16),
    (13, 17), (17, 18), (18, 19), (19, 20),
    (0, 17),
)

_FINGER_TIPS = {"index": 8, "middle": 12, "ring": 16, "pinky": 20}
_FINGER_PIPS = {"index": 6, "middle": 10, "ring": 14, "pinky": 18}
_PINCH_TARGETS = {
    "index_pinch": 8,
    "middle_pinch": 12,
    "ring_pinch": 16,
    "pinky_pinch": 20,
}
_THUMB_EXTENDED_RATIO = 0.78
_FINGER_EXTENDED_RATIO = 1.08
_FINGER_CURLED_RATIO = 0.88


def _dist(a, b) -> float:
    return math.hypot(a.x - b.x, a.y - b.y)


def _dist3(a, b) -> float:
    return math.sqrt((a.x - b.x) ** 2 + (a.y - b.y) ** 2 + (a.z - b.z) ** 2)


def _finger_ratios(points) -> dict[str, float]:
    wrist = points[0]
    ratios = {}
    for name, tip_idx in _FINGER_TIPS.items():
        pip_idx = _FINGER_PIPS[name]
        pip_dist = max(_dist(points[pip_idx], wrist), 1e-6)
        ratios[name] = _dist(points[tip_idx], wrist) / pip_dist
    return ratios


def classify_pose(points) -> tuple[str | None, float, dict[str, float]]:
    """Classify static hand poses. Returns (pose, palm_size, ratios)."""
    palm = max(_dist3(points[5], points[17]), 0.001)
    ratios = _finger_ratios(points)
    curled = {name: ratio < _FINGER_CURLED_RATIO for name, ratio in ratios.items()}
    extended = {name: ratio > _FINGER_EXTENDED_RATIO for name, ratio in ratios.items()}

    pose = None
    if all(curled.values()):
        thumb_out = _dist(points[4], points[5]) / palm
        pose = "thumbs_up" if thumb_out > _THUMB_EXTENDED_RATIO else "fist"
    elif all(extended.values()):
        pose = "open_palm"
    elif extended["index"] and extended["middle"] and curled["ring"] and curled["pinky"]:
        pose = "peace"
    elif extended["index"] and curled["middle"] and curled["ring"] and curled["pinky"]:
        pose = "point"
    return pose, palm, ratios


def pinch_ratios(points, palm: float) -> dict[str, float]:
    thumb = points[4]
    return {gesture: _dist3(thumb, points[target]) / palm for gesture, target in _PINCH_TARGETS.items()}


class GestureTracker:
    """Turns per-frame landmarks into start/end gesture events.

    Pinches start after a configurable number of confirmation frames and end
    when the finger separates (with hysteresis). Poses start after a per-pose
    hold time and end when the pose is released.
    """

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.active_pinch: str | None = None
        self.pinch_candidate: str | None = None
        self.pinch_frames = 0
        self.pinch_release_since: float | None = None
        self.pose_candidate: str | None = None
        self.pose_since = 0.0
        self.pose_started = False

    def cancel(self) -> list[tuple[str, str]]:
        """Release any active gesture without confirmation (e.g. hand lost)."""
        events: list[tuple[str, str]] = []
        if self.active_pinch:
            events.append(("end", self.active_pinch))
        if self.pose_candidate and self.pose_started:
            events.append(("end", self.pose_candidate))
        self.reset()
        return events

    def update(self, points, now: float, cfg: dict) -> tuple[list[tuple[str, str]], dict]:
        tracking = cfg["tracking"]
        bindings = cfg["bindings"]
        events: list[tuple[str, str]] = []

        pose, palm, _ratios = classify_pose(points)
        ratios = pinch_ratios(points, palm)
        release_delay = clamp(_to_float(tracking.get("release_delay"), 0.18), 0.0, 0.60)
        confirm_frames = max(1, int(tracking["confirm_frames"]))

        # --- Active pinch: locked to the same finger, with a release buffer --
        # The active pinch is never swapped to another finger mid-gesture.  A
        # brief loss of contact (or a one-frame pose misread) is tolerated so
        # scroll/click don't flicker and the cursor doesn't unfreeze early.
        if self.active_pinch is not None:
            still_touching = (
                pose is None
                and ratios[self.active_pinch] < tracking["pinch_release"]
            )
            if still_touching:
                self.pinch_release_since = None
            else:
                if self.pinch_release_since is None:
                    self.pinch_release_since = now
                if now - self.pinch_release_since >= release_delay:
                    events.append(("end", self.active_pinch))
                    self.active_pinch = None
                    self.pinch_release_since = None
                    self.pinch_candidate = None
                    self.pinch_frames = 0

        # --- Start / confirm a new pinch -------------------------------------
        if self.active_pinch is None:
            requested_pinch = None
            if pose is None:
                # Pick the fingertip that is actually closest to the thumb
                # instead of a fixed finger order, so an accidental near-touch
                # from another finger can't hijack the gesture.
                closest = min(PINCH_GESTURES, key=lambda name: ratios[name])
                if ratios[closest] < tracking["pinch_start"]:
                    requested_pinch = closest

            if requested_pinch == self.pinch_candidate:
                self.pinch_frames += 1
            else:
                self.pinch_candidate = requested_pinch
                self.pinch_frames = 1 if requested_pinch is not None else 0
            if (
                self.pinch_candidate is not None
                and self.pinch_frames >= confirm_frames
            ):
                self.active_pinch = self.pinch_candidate
                self.pinch_release_since = None
                self.pinch_frames = 0
                events.append(("start", self.active_pinch))

        # --- Pose candidate (can be tracked while a pinch is still releasing) -
        if pose is not None:
            if pose != self.pose_candidate:
                if self.pose_candidate and self.pose_started:
                    events.append(("end", self.pose_candidate))
                self.pose_candidate = pose
                self.pose_since = now
                self.pose_started = False
            binding = bindings.get(pose) or {}
            hold = clamp(_to_float(binding.get("hold"), DEFAULT_HOLD.get(pose, 0.45)), 0.1, 3.0)
            elapsed = now - self.pose_since
            if (
                not self.pose_started
                and self.active_pinch is None
                and elapsed >= hold
            ):
                self.pose_started = True
                events.append(("start", pose))
        else:
            if self.pose_candidate and self.pose_started:
                events.append(("end", self.pose_candidate))
            self.pose_candidate = None
            self.pose_started = False

        info = self._display_info(bindings, confirm_frames, now)
        info["pose_candidate"] = self.pose_candidate
        info["pose_started"] = self.pose_started
        info["pinch_releasing"] = self.pinch_release_since is not None
        return events, info

    def _display_info(self, bindings: dict, confirm_frames: int, now: float) -> dict:
        if self.active_pinch:
            return {"gesture": self.active_pinch, "state": "active", "progress": 1.0}
        if self.pose_candidate:
            hold = clamp(_to_float((bindings.get(self.pose_candidate) or {}).get("hold"), DEFAULT_HOLD.get(self.pose_candidate, 0.45)), 0.1, 3.0)
            progress = 1.0 if self.pose_started else min(1.0, max(0.0, (now - self.pose_since) / max(hold, 0.001)))
            return {
                "gesture": self.pose_candidate,
                "state": "active" if self.pose_started else "holding",
                "progress": progress,
            }
        if self.pinch_candidate:
            return {
                "gesture": self.pinch_candidate,
                "state": "confirming",
                "progress": min(1.0, self.pinch_frames / max(1, confirm_frames)),
            }
        return {"gesture": None, "state": None, "progress": 0.0}


# ---------------------------------------------------------------------------
# Optional Windows button snapping (UI Automation)
# ---------------------------------------------------------------------------

SNAP_REFRESH_SECONDS = 0.025
_SNAP_CONTROL_TYPES = {
    "Button", "Hyperlink", "TabItem", "MenuItem", "CheckBox", "RadioButton",
    "SplitButton", "ListItem", "DataItem", "TreeItem",
}


def _new_snap_cache() -> dict:
    return {"updated": 0.0, "center": None, "warned": False, "desktop": None}


def snap_to_control_center(x: int, y: int, now: float, cache: dict):
    """Snap only while the wrist-derived point is inside an accessible control.

    Uses UI Automation's element-at-point lookup and walks up to the nearest
    compact clickable ancestor.  This is far cheaper than enumerating every
    control on the desktop and avoids periodic tracking stalls.
    """
    if now - cache["updated"] < SNAP_REFRESH_SECONDS:
        return cache.get("center")
    cache["updated"] = now
    cache["center"] = None
    try:
        desktop = cache.get("desktop")
        if desktop is None:
            from pywinauto import Desktop

            desktop = Desktop(backend="uia")
            cache["desktop"] = desktop
        element = desktop.from_point(int(x), int(y))
    except Exception as exc:
        cache["desktop"] = None
        if not cache["warned"]:
            print("Button snapping unavailable:", exc)
            cache["warned"] = True
        return None

    for _ in range(16):
        if element is None:
            break
        try:
            info = element.element_info
            control_type = info.control_type
            rect = info.rectangle
        except Exception:
            break
        if control_type in _SNAP_CONTROL_TYPES:
            width = rect.right - rect.left
            height = rect.bottom - rect.top
            if 4 < width <= 180 and 4 < height <= 70:
                try:
                    if element.is_visible() and element.is_enabled():
                        center = ((rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2)
                        cache["center"] = center
                        return center
                except Exception:
                    pass
        try:
            parent = element.parent()
            if parent is None or parent.element_info == info:
                break
        except Exception:
            break
        element = parent
    return None


# ---------------------------------------------------------------------------
# Cursor filtering + high-rate output
# ---------------------------------------------------------------------------
#
# Camera/MediaPipe runs at a low, irregular rate (often 15-25 fps), so moving
# the OS pointer once per detected frame looks steppy.  The pipeline is split:
#
#   1. Wrist landmarks are cleaned with a time-aware One Euro filter.  It
#      smooths heavily while the hand is still (removing landmark jitter) but
#      lowers its time constant as soon as the hand moves fast, so it does not
#      add the constant lag or curved paths of a plain EMA/lerp.
#   2. A dedicated output thread runs at ~144 Hz and moves the real pointer
#      toward the latest cursor target with a critically damped spring plus
#      target-velocity feed-forward.  The pointer therefore moves smoothly
#      between camera updates without overshooting, and steady hand motion is
#      tracked without the usual one-frame interpolation delay.

CURSOR_OUTPUT_HZ = 144.0
CURSOR_SPRING_OMEGA = 52.0  # rad/s, ~19 ms response time
CURSOR_MAX_WRIST_SPEED = 2.5  # normalized wrist units / s, outlier clamp
PINCH_CURSOR_DAMPING = 0.35  # cursor speed scale while a pinch is held (drag)

SCROLL_OUTPUT_HZ = 144.0
SCROLL_SPRING_OMEGA = 42.0  # rad/s, touch-like follow response
SCROLL_UNITS_PER_NORMALIZED = 4200.0  # wheel units for a full-frame hand sweep
SCROLL_MAX_VELOCITY = 6500.0  # wheel units / s
SCROLL_MIN_FLING_VELOCITY = 70.0  # below this, release without inertia
SCROLL_STOP_VELOCITY = 15.0  # inertia stops below this speed


def cursor_filter_params(smoothing: float) -> tuple[float, float]:
    """Map the 0-95% smoothing slider to One Euro (min_cutoff, beta)."""
    s = clamp(smoothing / 100.0, 0.0, 0.95)
    # High cutoff at 0% (nearly raw).  At the default 82% the resting cutoff
    # is ~0.5 Hz (strong jitter removal); above the small noise floor beta
    # opens the filter up quickly so moving the hand adds almost no lag.
    min_cutoff = 12.0 * (0.02 ** s)
    beta = 2.0 + 180.0 * s
    return min_cutoff, beta


def cursor_filter_floor(smoothing: float) -> float:
    """Velocity (normalized units/s) treated as residual landmark noise."""
    s = clamp(smoothing / 100.0, 0.0, 0.95)
    return 0.006 + 0.017 * s


class _OneEuroFilter2D:
    """Adaptive low-pass filter for a normalized 2D point.

    The cutoff is driven by a noise-resistant velocity estimate over a short
    window instead of a raw frame-to-frame derivative.  That keeps landmark
    noise from falsely opening the filter while still reacting quickly to
    real hand motion, and a single shared cutoff preserves straight paths.
    """

    max_cutoff = 24.0
    velocity_window = 0.32

    def __init__(self) -> None:
        self.min_cutoff = 1.0
        self.beta = 100.0
        self.speed_floor = 0.02
        self.reset()

    def reset(self) -> None:
        self._initialized = False
        self._filtered = (0.0, 0.0)
        self._samples: list[tuple[float, float, float]] = []
        self._last_time = None

    def anchor(self, x: float, y: float, now: float) -> None:
        self._initialized = True
        self._filtered = (x, y)
        self._samples = [(now, x, y)]
        self._last_time = now

    def _velocity(self, now: float) -> tuple[float, float]:
        samples = self._samples
        while len(samples) > 2 and now - samples[0][0] > self.velocity_window:
            samples.pop(0)
        n = len(samples)
        if n < 3:
            return 0.0, 0.0
        # Compare the mean of the older half with the mean of the newer half:
        # averaging cancels most landmark noise while staying responsive.
        half = n // 2
        older = samples[:half]
        newer = samples[-half:]
        t_old = sum(s[0] for s in older) / half
        t_new = sum(s[0] for s in newer) / half
        dt = t_new - t_old
        if dt <= 1e-6:
            return 0.0, 0.0
        x_old = sum(s[1] for s in older) / half
        y_old = sum(s[2] for s in older) / half
        x_new = sum(s[1] for s in newer) / half
        y_new = sum(s[2] for s in newer) / half
        return (x_new - x_old) / dt, (y_new - y_old) / dt

    def update(self, x: float, y: float, now: float) -> tuple[float, float]:
        if not self._initialized or self._last_time is None:
            self.anchor(x, y, now)
            return self._filtered
        dt = clamp(now - self._last_time, 0.001, 0.25)
        self._last_time = now
        self._samples.append((now, x, y))
        vx, vy = self._velocity(now)
        activity = max(0.0, math.hypot(vx, vy) - self.speed_floor)
        cutoff = min(self.max_cutoff, self.min_cutoff + self.beta * activity)
        tau = 1.0 / (2.0 * math.pi * max(cutoff, 1e-3))
        alpha = 1.0 / (1.0 + tau / dt)
        fx = self._filtered[0] + (x - self._filtered[0]) * alpha
        fy = self._filtered[1] + (y - self._filtered[1]) * alpha
        self._filtered = (fx, fy)
        return self._filtered


def _make_cursor_mover():
    """Return a fast function that places the OS pointer at integer pixels."""
    if os.name == "nt":
        try:
            set_cursor_pos = ctypes.windll.user32.SetCursorPos

            def move_windows(x: int, y: int) -> None:
                try:
                    set_cursor_pos(int(x), int(y))
                except Exception:
                    pass

            return move_windows
        except Exception:
            pass

    def move_fallback(x: int, y: int) -> None:
        try:
            pyautogui.moveTo(int(x), int(y))
        except Exception:
            pass

    return move_fallback


class _CursorMotion:
    """High-rate, critically damped cursor output with velocity feed-forward."""

    def __init__(self, move_fn) -> None:
        self._move = move_fn
        self._cond = threading.Condition()
        self._pos = [0.0, 0.0]
        self._vel = [0.0, 0.0]
        self._target = [0.0, 0.0]
        self._target_vel = [0.0, 0.0]
        self._active = False
        self._generation = 0
        self._stop = False
        self._last_sent: tuple[int, int] | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        with self._cond:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop = False
            self._thread = threading.Thread(
                target=self._loop, name="AirMouseCursor", daemon=True
            )
            self._thread.start()

    def shutdown(self, timeout: float = 1.0) -> None:
        with self._cond:
            self._stop = True
            self._cond.notify_all()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)

    def reset(self, x: float, y: float) -> None:
        """Jump internal state to (x, y) without sending a pointer move."""
        with self._cond:
            self._pos = [float(x), float(y)]
            self._target = [float(x), float(y)]
            self._vel = [0.0, 0.0]
            self._target_vel = [0.0, 0.0]
            self._active = False
            self._generation += 1
            self._last_sent = None
            self._cond.notify_all()

    def set_target(self, x: float, y: float, vx: float = 0.0, vy: float = 0.0) -> None:
        with self._cond:
            self._target = [float(x), float(y)]
            self._target_vel = [float(vx), float(vy)]
            self._active = True
            self._generation += 1
            self._cond.notify_all()

    def freeze(self) -> tuple[float, float]:
        """Stop moving immediately at the currently displayed position."""
        with self._cond:
            x, y = self._pos
            self._target = [x, y]
            self._vel = [0.0, 0.0]
            self._target_vel = [0.0, 0.0]
            self._active = False
            self._generation += 1
            self._cond.notify_all()
            return x, y

    def _loop(self) -> None:
        period = 1.0 / CURSOR_OUTPUT_HZ
        omega = CURSOR_SPRING_OMEGA
        last = None
        while True:
            with self._cond:
                while not self._stop and not self._active:
                    self._cond.wait()
                if self._stop:
                    return
                if last is None:
                    last = time.perf_counter()
                tx, ty = self._target
                tvx, tvy = self._target_vel
                generation = self._generation
                px, py = self._pos
                vx, vy = self._vel
            now = time.perf_counter()
            dt = now - last
            if dt <= 0.0:
                dt = period
            dt = min(dt, 0.03)
            last = now
            # Sub-step the spring so it stays stable and accurate even if the
            # thread is briefly delayed by the OS scheduler.
            steps = max(1, int(math.ceil(dt / 0.004)))
            h = dt / steps
            w2 = omega * omega
            w2d = 2.0 * omega
            for _ in range(steps):
                ax = w2 * (tx - px) + w2d * (tvx - vx)
                ay = w2 * (ty - py) + w2d * (tvy - vy)
                vx += ax * h
                vy += ay * h
                px += vx * h
                py += vy * h
            rest = (
                abs(tx - px) < 0.35
                and abs(ty - py) < 0.35
                and abs(tvx) < 0.5
                and abs(tvy) < 0.5
                and abs(vx) < 4.0
                and abs(vy) < 4.0
            )
            if rest:
                px, py = tx, ty
                vx = vy = 0.0
            ix, iy = int(round(px)), int(round(py))
            with self._cond:
                if self._generation != generation:
                    # New target/freeze arrived mid-integration: discard this
                    # step without touching the pointer, then chase the new
                    # target right away.
                    self._pos = [px, py]
                    self._vel = [vx, vy]
                    continue
                if (ix, iy) != self._last_sent:
                    # Move while holding the lock so freeze() can never return
                    # a position that is about to be overwritten by a stale
                    # move (important right before a click).
                    self._last_sent = (ix, iy)
                    self._move(ix, iy)
                self._pos = [px, py]
                self._vel = [vx, vy]
                if rest:
                    self._active = False
                    last = None
                    continue
            # Use sleep() rather than Condition.wait(timeout): on Windows the
            # latter is limited by the coarse default timer resolution.
            remaining = period - (time.perf_counter() - now)
            if remaining > 0.0:
                time.sleep(remaining)


def _make_wheel_sender():
    """Return a fast function that emits a signed vertical wheel delta."""
    if os.name == "nt":
        try:
            user32 = ctypes.windll.user32
            MOUSEEVENTF_WHEEL = 0x0800

            def scroll_windows(delta: int) -> None:
                try:
                    user32.mouse_event(
                        MOUSEEVENTF_WHEEL, 0, 0, ctypes.c_uint(delta & 0xFFFFFFFF), 0
                    )
                except Exception:
                    pass

            return scroll_windows
        except Exception:
            pass

    def scroll_fallback(delta: int) -> None:
        try:
            pyautogui.scroll(int(delta))
        except Exception:
            pass

    return scroll_fallback


def scroll_friction_for_momentum(momentum: float) -> float | None:
    """Map the 0-100 momentum setting to an exponential decay rate (1/s)."""
    value = clamp(momentum, 0.0, 100.0)
    if value <= 0.0:
        return None
    # 100% momentum lingers ~0.6 s; 20% stops almost immediately.
    return 8.0 * (0.20 ** (value / 100.0))


class _ScrollMotion:
    """High-rate, touchscreen-like wheel output.

    While the ring pinch is held, hand movement becomes a continuously
    interpolated scroll target (so low camera FPS still feels smooth).  When
    the fingers separate, the current hand velocity is carried into a decaying
    fling, like lifting a finger from a touchscreen.
    """

    def __init__(self, send_fn) -> None:
        self._send = send_fn
        self._cond = threading.Condition()
        self._mode = "idle"  # idle | drag | inertia
        self._pos = 0.0
        self._vel = 0.0
        self._target_pos = 0.0
        self._target_vel = 0.0
        self._friction = 3.5
        self._emitted = 0.0  # integer wheel units already sent
        self._generation = 0
        self._stop = False
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        with self._cond:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop = False
            self._thread = threading.Thread(
                target=self._loop, name="AirMouseScroll", daemon=True
            )
            self._thread.start()

    def shutdown(self, timeout: float = 1.0) -> None:
        with self._cond:
            self._stop = True
            self._cond.notify_all()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)

    def reset(self) -> None:
        with self._cond:
            self._mode = "idle"
            self._pos = 0.0
            self._vel = 0.0
            self._target_pos = 0.0
            self._target_vel = 0.0
            self._emitted = 0.0
            self._generation += 1
            self._cond.notify_all()

    def begin_scroll(self) -> None:
        """Start a fresh scroll gesture (touch down)."""
        with self._cond:
            self._mode = "drag"
            self._pos = 0.0
            self._vel = 0.0
            self._target_pos = 0.0
            self._target_vel = 0.0
            self._emitted = 0.0
            self._generation += 1
            self._cond.notify_all()

    def set_target(self, pos: float, vel: float) -> None:
        with self._cond:
            self._mode = "drag"
            self._target_pos = float(pos)
            self._target_vel = clamp(float(vel), -SCROLL_MAX_VELOCITY, SCROLL_MAX_VELOCITY)
            self._generation += 1
            self._cond.notify_all()

    def finish(self, vel: float, friction: float | None) -> None:
        """End the drag: either fling with inertia or just settle in place."""
        with self._cond:
            velocity = clamp(float(vel), -SCROLL_MAX_VELOCITY, SCROLL_MAX_VELOCITY)
            if friction is not None and abs(velocity) >= SCROLL_MIN_FLING_VELOCITY:
                self._mode = "inertia"
                self._vel = velocity
                self._target_pos = self._pos
                self._target_vel = 0.0
                self._friction = max(0.15, float(friction))
            else:
                self._mode = "drag"
                self._target_vel = 0.0
                self._vel = 0.0
            self._generation += 1
            self._cond.notify_all()

    def catch_fling(self) -> float:
        """Stop inertia immediately and return the current wheel position."""
        with self._cond:
            self._mode = "drag"
            self._vel = 0.0
            self._target_pos = self._pos
            self._target_vel = 0.0
            self._generation += 1
            self._cond.notify_all()
            return self._pos

    def _loop(self) -> None:
        period = 1.0 / SCROLL_OUTPUT_HZ
        omega = SCROLL_SPRING_OMEGA
        last = None
        while True:
            with self._cond:
                while not self._stop and self._mode == "idle":
                    self._cond.wait()
                if self._stop:
                    return
                if last is None:
                    last = time.perf_counter()
                mode = self._mode
                generation = self._generation
                pos = self._pos
                vel = self._vel
                target_pos = self._target_pos
                target_vel = self._target_vel
                friction = self._friction
                emitted = self._emitted
            now = time.perf_counter()
            dt = now - last
            if dt <= 0.0:
                dt = period
            dt = min(dt, 0.03)
            last = now
            resting = False
            if mode == "drag":
                steps = max(1, int(math.ceil(dt / 0.004)))
                h = dt / steps
                w2 = omega * omega
                w2d = 2.0 * omega
                for _ in range(steps):
                    ax = w2 * (target_pos - pos) + w2d * (target_vel - vel)
                    vel += ax * h
                    pos += vel * h
                if (
                    abs(target_pos - pos) < 0.25
                    and abs(target_vel) < 0.5
                    and abs(vel) < 2.0
                ):
                    pos = target_pos
                    vel = 0.0
                    resting = True
            else:  # inertia
                if friction > 1e-4:
                    decay = math.exp(-friction * dt)
                    new_vel = vel * decay
                    pos += (vel - new_vel) / friction
                    vel = new_vel
                else:
                    pos += vel * dt
                if abs(vel) < SCROLL_STOP_VELOCITY:
                    vel = 0.0
                    resting = True
            diff = pos - emitted
            send = int(diff)
            if send:
                emitted += send
            with self._cond:
                if self._generation != generation:
                    # New target/finish arrived mid-integration; drop this step
                    # and chase the fresh state immediately.
                    continue
                self._pos = pos
                self._vel = vel
                self._emitted = emitted
                if send:
                    self._send(send)
                if resting:
                    self._mode = "idle"
                    self._vel = 0.0
                    last = None
            if resting:
                continue
            remaining = period - (time.perf_counter() - now)
            if remaining > 0.0:
                time.sleep(remaining)


# ---------------------------------------------------------------------------
# MediaPipe hand tracking backend
# ---------------------------------------------------------------------------
#
# MediaPipe 0.10.x ships the legacy ``mp.solutions.hands`` API, while
# MediaPipe 1.x removed it and only provides the Tasks API
# (``mp.tasks.vision.HandLandmarker``) backed by a downloadable .task model.
# AirMouse supports both and picks whichever one is installed.

HAND_MODEL_FILENAME = "hand_landmarker.task"
HAND_MODEL_URL = (
    "https://storage.googleapis.com/mediapipe-models/hand_landmarker/"
    "hand_landmarker/float16/latest/hand_landmarker.task"
)


def active_hand_api() -> str:
    """Return ``solutions`` (legacy) or ``tasks`` (MediaPipe 1.x)."""
    forced = os.environ.get("AIRMOUSE_MEDIAPIPE_API", "").strip().lower()
    has_legacy = hasattr(mp, "solutions") and hasattr(getattr(mp, "solutions", None), "hands")
    has_tasks = hasattr(mp, "tasks") and hasattr(getattr(mp.tasks, "vision", None), "HandLandmarker")
    if forced in {"solutions", "legacy"} and has_legacy:
        return "solutions"
    if forced == "tasks" and has_tasks:
        return "tasks"
    return "solutions" if has_legacy else "tasks"


def mediapipe_status_text() -> str:
    api = active_hand_api()
    label = "legacy solutions API" if api == "solutions" else "Tasks API"
    version = getattr(mp, "__version__", "unknown")
    return f"MediaPipe {version} ({label})"


def ensure_hand_model() -> Path:
    """Locate the HandLandmarker model, downloading it once if necessary."""
    override = os.environ.get("AIRMOUSE_HAND_MODEL")
    if override:
        candidate = Path(override).expanduser()
        if candidate.is_file():
            return candidate
    # Look next to the source, in the PyInstaller bundle and beside a frozen exe.
    search_dirs = [Path(__file__).resolve().parent / "models"]
    if getattr(sys, "frozen", False):
        bundle_dir = getattr(sys, "_MEIPASS", None)
        if bundle_dir:
            search_dirs.append(Path(bundle_dir) / "models")
        exe_dir = Path(sys.executable).resolve().parent
        search_dirs.extend([exe_dir / "models", exe_dir])
    project_model = search_dirs[0] / HAND_MODEL_FILENAME
    for directory in search_dirs:
        candidate = directory / HAND_MODEL_FILENAME
        if candidate.is_file() and candidate.stat().st_size > 100_000:
            return candidate

    if os.name == "nt":
        base = Path(os.environ.get("APPDATA", str(Path.home())))
        cache = base / "AirMouse" / "models" / HAND_MODEL_FILENAME
    else:
        cache = Path.home() / ".cache" / "airmouse" / "models" / HAND_MODEL_FILENAME
    if cache.is_file() and cache.stat().st_size > 100_000:
        return cache

    cache.parent.mkdir(parents=True, exist_ok=True)
    temp = cache.with_suffix(".download")
    try:
        request = urllib.request.Request(HAND_MODEL_URL, headers={"User-Agent": "AirMouse/1.0"})
        with urllib.request.urlopen(request, timeout=30) as response, open(temp, "wb") as handle:
            while True:
                chunk = response.read(1024 * 256)
                if not chunk:
                    break
                handle.write(chunk)
        if temp.stat().st_size < 100_000:
            raise RuntimeError("downloaded model file is unexpectedly small")
        os.replace(temp, cache)
    except Exception as exc:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        raise RuntimeError(
            "The MediaPipe hand model is missing and could not be downloaded. "
            f"Place '{HAND_MODEL_FILENAME}' in '{project_model.parent}' or check your internet connection. ({exc})"
        ) from exc
    return cache


class _LegacyHandBackend:
    """MediaPipe 0.10.x ``mp.solutions.hands`` wrapper."""

    api = "solutions"

    def __init__(self, confidence: float) -> None:
        self._hands = mp.solutions.hands.Hands(
            static_image_mode=False,
            max_num_hands=2,
            model_complexity=0,
            min_detection_confidence=float(confidence),
            min_tracking_confidence=0.65,
        )

    def process(self, rgb, timestamp_ms: int):
        result = self._hands.process(rgb)
        detections = []
        if result.multi_hand_landmarks:
            for index, hand_landmarks in enumerate(result.multi_hand_landmarks):
                label = ""
                try:
                    label = result.multi_handedness[index].classification[0].label
                except Exception:
                    pass
                detections.append((label, hand_landmarks.landmark))
        return detections

    def close(self) -> None:
        self._hands.close()


class _TasksHandBackend:
    """MediaPipe 1.x ``HandLandmarker`` (Tasks API) wrapper."""

    api = "tasks"

    def __init__(self, confidence: float) -> None:
        model_path = ensure_hand_model()
        vision = mp.tasks.vision
        options = vision.HandLandmarkerOptions(
            base_options=mp.tasks.BaseOptions(model_asset_path=str(model_path)),
            running_mode=vision.RunningMode.VIDEO,
            num_hands=2,
            min_hand_detection_confidence=float(confidence),
            min_hand_presence_confidence=float(confidence),
            min_tracking_confidence=0.65,
        )
        self._landmarker = vision.HandLandmarker.create_from_options(options)
        self._last_timestamp = -1

    def process(self, rgb, timestamp_ms: int):
        # VIDEO mode requires strictly increasing timestamps.
        timestamp_ms = max(int(timestamp_ms), self._last_timestamp + 1)
        self._last_timestamp = timestamp_ms
        image = mp.Image(image_format=mp.ImageFormat.SRGB, data=np.ascontiguousarray(rgb))
        result = self._landmarker.detect_for_video(image, timestamp_ms)
        detections = []
        for index, landmarks in enumerate(result.hand_landmarks or []):
            label = ""
            try:
                handed = result.handedness[index][0].category_name or ""
                # The Tasks API reports anatomical handedness for the input image.
                # AirMouse feeds a mirrored selfie frame, which makes Tasks return
                # the opposite label compared with the legacy API. Swap it back so
                # the "Left"/"Right" control-hand setting stays consistent.
                label = {"Left": "Right", "Right": "Left"}.get(handed, handed)
            except Exception:
                pass
            detections.append((label, landmarks))
        return detections

    def close(self) -> None:
        self._landmarker.close()


def create_hand_backend(confidence: float):
    api = active_hand_api()
    if api == "solutions":
        return _LegacyHandBackend(confidence)
    return _TasksHandBackend(confidence)


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------


class AirMouseEngine:
    """Background camera + hand tracking worker."""

    def __init__(self, cfg: dict | None = None) -> None:
        self._lock = threading.RLock()
        self._config = sanitize_config(cfg if cfg is not None else default_config())
        self._thread = threading.Thread(target=self._run, name="AirMouseEngine", daemon=True)
        self._started = False
        self._stop_event = threading.Event()
        self._wake = threading.Event()

        self._want_running = False
        self._reopen_camera = False
        self._reopen_hands = False
        self._tracker_reset = False

        self._snapshot = {
            "state": "starting",
            "camera_open": False,
            "camera_error": None,
            "seq": 0,
            "frame": None,
            "frame_w": 0,
            "frame_h": 0,
            "fps": 0.0,
            "hands": [],
            "control_present": False,
            "gesture": None,
            "gesture_state": None,
            "gesture_progress": 0.0,
            "last_action": None,
            "last_action_time": None,
            "actions_count": 0,
            "started_at": None,
            "dictation_active": False,
            "camera_index": self._config["tracking"]["camera_index"],
            "hand_api": active_hand_api(),
        }

        # Worker-thread-only state (reset on every activation).
        self._tracker = GestureTracker()
        self._cursor_ready = False
        self._wrist_filter = _OneEuroFilter2D()
        self._raw_wrist = None
        self._outlier_count = 0
        self._filtered_wrist = None
        self._last_cursor_time = None
        self._cursor_awake = False
        self._asleep_ref = None
        self._motion_window: list[tuple[float, float, float]] = []
        self._cursor_paused = False
        self._cursor_gain = 1.0
        self._cursor_vx = 0.0
        self._cursor_vy = 0.0
        self._cursor_x = 0.0
        self._cursor_y = 0.0
        self._screen_w = 1920
        self._screen_h = 1080
        self._held_buttons: dict[str, str] = {}
        self._scrolling: set[str] = set()
        self._scroll_raw_y: float | None = None
        self._scroll_last_time: float | None = None
        self._scroll_residual = 0.0
        self._scroll_smooth = 0.0
        self._scroll_target_pos = 0.0
        self._scroll_velocity_units = 0.0
        self._scroll_release_vel = 0.0
        self._actions_count = 0
        self._started_at = None
        self._dictation_active = False
        self._button_cache = _new_snap_cache()
        self._motion = _CursorMotion(_make_cursor_mover())
        self._scroll = _ScrollMotion(_make_wheel_sender())

    # -- public API ---------------------------------------------------------

    def start(self) -> None:
        if not self._started:
            self._started = True
            self._motion.start()
            self._scroll.start()
            self._thread.start()

    def shutdown(self, timeout: float = 2.5) -> None:
        self._stop_event.set()
        self._wake.set()
        if self._started and self._thread.is_alive():
            self._thread.join(timeout=timeout)
        self._motion.shutdown()
        self._scroll.shutdown()

    def request_start(self) -> None:
        with self._lock:
            self._want_running = True
            if not self._snapshot["camera_open"]:
                self._reopen_camera = True
            if self._snapshot["state"] != "running":
                self._snapshot["state"] = "starting"
                self._snapshot["camera_error"] = None
        self._wake.set()

    def request_stop(self) -> None:
        with self._lock:
            self._want_running = False
        self._wake.set()

    def request_retry_camera(self) -> None:
        with self._lock:
            self._reopen_camera = True
            self._want_running = False
            self._snapshot["state"] = "starting"
            self._snapshot["camera_error"] = None
        self._wake.set()

    def update_config(self, cfg: dict, reset_tracking: bool = False) -> None:
        new_cfg = sanitize_config(cfg)
        with self._lock:
            old_cfg = self._config
            old_tracking = old_cfg["tracking"]
            new_tracking = new_cfg["tracking"]
            camera_changed = old_tracking["camera_index"] != new_tracking["camera_index"]
            hands_changed = old_tracking["detection_confidence"] != new_tracking["detection_confidence"]
            tuning_keys = (
                "confirm_frames", "pinch_start", "pinch_release", "release_delay",
                "scroll_deadzone", "scroll_smoothing", "scroll_momentum",
            )
            tracker_changed = (
                old_cfg["bindings"] != new_cfg["bindings"]
                or any(old_tracking[key] != new_tracking[key] for key in tuning_keys)
            )
            if old_tracking["show_skeleton"] and not new_tracking["show_skeleton"]:
                # Clear any old skeleton lines from the preview promptly.
                self._snapshot["hands"] = []
                self._snapshot["seq"] += 1
            self._config = new_cfg
            self._snapshot["camera_index"] = new_tracking["camera_index"]
            if camera_changed:
                self._reopen_camera = True
            if hands_changed:
                self._reopen_hands = True
            if reset_tracking or tracker_changed:
                self._tracker_reset = True
            if new_tracking["snap_to_buttons"] != old_tracking["snap_to_buttons"] and new_tracking["snap_to_buttons"]:
                self._button_cache = _new_snap_cache()
        self._wake.set()

    def snapshot(self) -> dict:
        with self._lock:
            return dict(self._snapshot)

    # -- worker helpers -----------------------------------------------------

    def _get_config(self) -> dict:
        with self._lock:
            return copy.deepcopy(self._config)

    def _consume_flags(self) -> tuple[bool, bool, bool]:
        with self._lock:
            camera = self._reopen_camera
            hands = self._reopen_hands
            tracker = self._tracker_reset
            self._reopen_camera = False
            self._reopen_hands = False
            self._tracker_reset = False
            return camera, hands, tracker

    def _publish(self, **changes) -> None:
        with self._lock:
            self._snapshot.update(changes)

    def _still_running(self) -> bool:
        with self._lock:
            return self._want_running and not self._stop_event.is_set()

    def _open_camera(self, index: int):
        try:
            if sys.platform.startswith("win"):
                camera = cv2.VideoCapture(int(index), cv2.CAP_DSHOW)
            else:
                camera = cv2.VideoCapture(int(index))
            camera.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
            camera.set(cv2.CAP_PROP_FRAME_HEIGHT, 360)
            camera.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            if not camera.isOpened():
                camera.release()
                return None
            return camera
        except Exception:
            return None

    def _reset_scroll_tracking(self) -> None:
        self._scroll_raw_y = None
        self._scroll_last_time = None
        self._scroll_residual = 0.0
        self._scroll_smooth = 0.0
        self._scroll_target_pos = 0.0
        self._scroll_velocity_units = 0.0
        self._scroll_release_vel = 0.0

    def _release_holds(self) -> None:
        if self._held_buttons:
            for button in set(self._held_buttons.values()):
                try:
                    pyautogui.mouseUp(button=button)
                except Exception:
                    pass
        self._held_buttons.clear()
        self._scrolling.clear()
        self._reset_scroll_tracking()
        self._scroll.reset()

    def _reset_cursor_state(self) -> None:
        self._cursor_ready = False
        self._wrist_filter.reset()
        self._raw_wrist = None
        self._outlier_count = 0
        self._filtered_wrist = None
        self._last_cursor_time = None
        self._cursor_awake = False
        self._asleep_ref = None
        self._motion_window = []
        self._cursor_paused = False
        self._cursor_gain = 1.0
        self._cursor_vx = 0.0
        self._cursor_vy = 0.0
        self._motion.freeze()

    def _activate_tracking(self) -> None:
        self._tracker.reset()
        self._release_holds()
        self._reset_cursor_state()
        self._actions_count = 0
        self._started_at = time.time()
        self._dictation_active = False
        self._button_cache = _new_snap_cache()
        self._publish(
            gesture=None,
            gesture_state=None,
            gesture_progress=0.0,
            last_action=None,
            last_action_time=None,
            actions_count=0,
            started_at=self._started_at,
        )

    def _deactivate_tracking(self) -> None:
        self._tracker.reset()
        self._release_holds()
        self._reset_cursor_state()
        if self._dictation_active:
            try:
                pyautogui.hotkey("win", "h")
            except Exception:
                pass
            self._dictation_active = False
        self._publish(
            gesture=None,
            gesture_state=None,
            gesture_progress=0.0,
            last_action=None,
            last_action_time=None,
            actions_count=0,
            started_at=None,
            dictation_active=False,
        )

    def _record_action(self, label: str, count: bool = True) -> None:
        if count:
            self._actions_count += 1
        self._publish(
            last_action=label,
            last_action_time=time.time(),
            actions_count=self._actions_count,
        )

    def _press_keys(self, keys: list[str]) -> None:
        if not keys:
            return
        try:
            if len(keys) == 1:
                pyautogui.press(keys[0])
            else:
                pyautogui.hotkey(*keys)
        except Exception as exc:
            self._record_action(f"Shortcut failed ({exc})", count=False)

    def _run_macro(self, steps: list[dict]) -> None:
        for step in steps:
            if not self._still_running():
                return
            kind = step.get("kind")
            try:
                if kind == "hotkey":
                    self._press_keys(step.get("keys", []))
                elif kind == "type":
                    pyautogui.write(step.get("text", ""), interval=0.01)
                elif kind == "wait":
                    deadline = time.monotonic() + float(step.get("seconds", 0.0))
                    while time.monotonic() < deadline:
                        if not self._still_running():
                            return
                        time.sleep(min(0.02, max(0.0, deadline - time.monotonic())))
            except Exception as exc:
                self._record_action(f"Macro failed ({exc})", count=False)
                return
        _ = steps

    def _freeze_cursor_now(self) -> None:
        """Stop the output thread at its current displayed position and hold it."""
        if self._cursor_ready:
            fx, fy = self._motion.freeze()
            self._cursor_x, self._cursor_y = fx, fy
        self._cursor_paused = True

    def _handle_event(self, kind: str, gesture: str, cfg: dict) -> None:
        binding = cfg["bindings"].get(gesture)
        if not binding or binding.get("type") == "none":
            return
        action_type = binding["type"]

        if action_type == "mouse":
            action = binding.get("action")
            if kind == "start":
                # Never let the high-rate cursor thread drift between choosing
                # the click location and pressing the button.
                self._freeze_cursor_now()
                if action in ("left_click", "right_click", "middle_click", "double_click"):
                    # Touching down on a control stops any ongoing fling, just
                    # like putting a finger back on a touchscreen.
                    self._scroll.catch_fling()
                if action == "left_click":
                    self._held_buttons[gesture] = "left"
                    pyautogui.mouseDown(button="left")
                    self._record_action("Left click")
                elif action == "right_click":
                    self._held_buttons[gesture] = "right"
                    pyautogui.mouseDown(button="right")
                    self._record_action("Right click")
                elif action == "middle_click":
                    self._held_buttons[gesture] = "middle"
                    pyautogui.mouseDown(button="middle")
                    self._record_action("Middle click")
                elif action == "double_click":
                    pyautogui.doubleClick(button="left", interval=0.08)
                    self._record_action("Double click")
                elif action == "scroll":
                    if not self._scrolling:
                        self._reset_scroll_tracking()
                        self._scroll.begin_scroll()
                    self._scrolling.add(gesture)
                    self._record_action("Scroll")
            elif kind == "end":
                button = self._held_buttons.pop(gesture, None)
                if button and button not in self._held_buttons.values():
                    try:
                        pyautogui.mouseUp(button=button)
                    except Exception:
                        pass
                if gesture in self._scrolling:
                    self._scrolling.discard(gesture)
                    if not self._scrolling:
                        # Release with a touch-like fling: the current hand
                        # speed carries into a friction-decayed wheel glide.
                        friction = scroll_friction_for_momentum(
                            cfg["tracking"].get("scroll_momentum", 55.0)
                        )
                        self._scroll.finish(self._scroll_release_vel, friction)

        elif action_type == "hotkey" and kind == "start":
            keys = binding.get("keys", [])
            self._press_keys(keys)
            self._record_action(format_hotkey(keys))
            if keys == ["win", "h"]:
                self._dictation_active = not self._dictation_active
                self._publish(dictation_active=self._dictation_active)

        elif action_type == "macro" and kind == "start":
            steps = binding.get("steps", [])
            self._record_action(macro_summary(steps=steps))
            self._run_macro(steps)

    def _on_hand_lost(self, cfg: dict) -> None:
        for kind, gesture in self._tracker.cancel():
            self._handle_event(kind, gesture, cfg)
        self._release_holds()
        self._reset_cursor_state()
        self._publish(gesture=None, gesture_state=None, gesture_progress=0.0)

    def _anchor_wrist(self, wrist, now: float) -> None:
        """Reset wrist filtering at the current hand position without moving."""
        self._raw_wrist = wrist
        self._outlier_count = 0
        self._wrist_filter.anchor(wrist[0], wrist[1], now)
        self._filtered_wrist = wrist
        self._last_cursor_time = now
        self._cursor_awake = False
        self._asleep_ref = wrist
        self._motion_window = []
        self._cursor_gain = 1.0
        self._cursor_vx = 0.0
        self._cursor_vy = 0.0

    def _cursor_control_for(self, info: dict, cfg: dict) -> tuple[bool, float]:
        """Return (freeze_cursor, move_scale) for the current gesture state.

        - Scrolling, fist holds, bound poses, and pinch confirmation freeze the
          pointer so the target cannot drift before an action fires.
        - A confirmed pinch keeps the button held; movement is damped so drag
          works without the pointer leaping away from the target.
        - Unbound relaxation poses such as an open palm never block the pointer.
        """
        pose = info.get("pose_candidate")
        pose_bound = bool(pose) and (cfg["bindings"].get(pose) or {}).get("type", "none") != "none"
        pose_holds_cursor = bool(pose) and (pose == "fist" or pose_bound)
        if self._scrolling or pose_holds_cursor or info.get("pinch_releasing"):
            return True, 1.0
        gesture = info.get("gesture")
        state = info.get("state")
        if gesture in PINCH_GESTURES:
            if state == "confirming":
                return True, 1.0
            if state == "active":
                return False, PINCH_CURSOR_DAMPING
        return False, 1.0

    def _update_cursor(self, points, now: float, cfg: dict, freeze: bool = False, move_scale: float = 1.0):
        sens = cfg["sensitivity"]
        tracking = cfg["tracking"]
        wrist = (points[0].x, points[0].y)

        if freeze:
            # Hold the pointer exactly where it was when the gesture began.
            if not self._cursor_ready:
                self._cursor_paused = True
                return None
            self._freeze_cursor_now()
            return (int(round(self._cursor_x)), int(round(self._cursor_y)))

        if not self._cursor_ready:
            try:
                self._cursor_x, self._cursor_y = pyautogui.position()
            except Exception:
                self._cursor_x, self._cursor_y = self._screen_w / 2, self._screen_h / 2
            self._cursor_x = float(self._cursor_x)
            self._cursor_y = float(self._cursor_y)
            self._cursor_ready = True
            self._cursor_paused = False
            self._anchor_wrist(wrist, now)
            self._motion.reset(self._cursor_x, self._cursor_y)
            return (int(self._cursor_x), int(self._cursor_y))

        if self._cursor_paused or self._raw_wrist is None or self._filtered_wrist is None:
            # Re-anchor after a scroll freeze without injecting the hand
            # movement that happened while the pointer was held still.
            self._cursor_paused = False
            self._anchor_wrist(wrist, now)
            self._motion.reset(self._cursor_x, self._cursor_y)
            return (int(round(self._cursor_x)), int(round(self._cursor_y)))

        last_time = self._last_cursor_time if self._last_cursor_time is not None else now - (1.0 / 30.0)
        dt = clamp(now - last_time, 0.001, 0.25)
        self._last_cursor_time = now

        min_cutoff, beta = cursor_filter_params(sens["smoothing"])
        self._wrist_filter.min_cutoff = min_cutoff
        self._wrist_filter.beta = beta
        self._wrist_filter.speed_floor = cursor_filter_floor(sens["smoothing"])

        # Clamp implausible single-frame landmark jumps (mis-detections) to a
        # physically reachable speed instead of teleporting the pointer.
        raw_x, raw_y = wrist
        step_x = raw_x - self._raw_wrist[0]
        step_y = raw_y - self._raw_wrist[1]
        step_dist = math.hypot(step_x, step_y)
        max_step = CURSOR_MAX_WRIST_SPEED * dt
        if step_dist > max_step and step_dist > 0.0:
            if self._outlier_count < 2:
                # Ignore a short mis-detection burst (1-2 frames) completely,
                # so the next normal frame sees no step at all.  Only a jump
                # that persists beyond that is treated as real movement and
                # then limited to a physically reachable speed.
                self._outlier_count += 1
                self._last_cursor_time = last_time
                return (int(round(self._cursor_x)), int(round(self._cursor_y)))
            ratio = max_step / step_dist
            raw_x = self._raw_wrist[0] + step_x * ratio
            raw_y = self._raw_wrist[1] + step_y * ratio
        else:
            self._outlier_count = 0
        self._raw_wrist = (raw_x, raw_y)
        fx, fy = self._wrist_filter.update(raw_x, raw_y, now)

        deadzone = sens["deadzone"]
        self._motion_window.append((now, fx, fy))
        while len(self._motion_window) > 2 and now - self._motion_window[0][0] > 0.22:
            self._motion_window.pop(0)
        oldest = self._motion_window[0]
        span = now - oldest[0]
        net = math.hypot(fx - oldest[1], fy - oldest[2])
        path_len = 0.0
        for i in range(1, len(self._motion_window)):
            _, ax, ay = self._motion_window[i - 1]
            _, bx, by = self._motion_window[i]
            path_len += math.hypot(bx - ax, by - ay)

        dx = 0.0
        dy = 0.0
        if not self._cursor_awake:
            # Stationary noise gate: ignore drift inside the deadzone, and
            # wake only after a clear excursion so resting jitter stays frozen.
            ref_x, ref_y = self._asleep_ref
            off_x = fx - ref_x
            off_y = fy - ref_y
            dist = math.hypot(off_x, off_y)
            wake_dist = max(deadzone * 2.0, 1e-5) if deadzone > 0.0 else 0.0
            if dist > wake_dist:
                dx, dy = off_x, off_y
                self._cursor_awake = True
        else:
            dx = fx - self._filtered_wrist[0]
            dy = fy - self._filtered_wrist[1]
            if span >= 0.18 and (
                net < deadzone * 0.45
                or (net < deadzone * 0.80 and path_len > net * 2.5)
            ):
                # Hand has settled: go back to sleep at the current point.
                self._cursor_awake = False
                self._asleep_ref = (fx, fy)
                self._motion_window = [(now, fx, fy)]
                dx = 0.0
                dy = 0.0
        self._filtered_wrist = (fx, fy)

        speed = math.hypot(dx, dy) / dt
        accel = tracking["cursor_acceleration"]
        target_gain = min(6.0, 1.0 + (speed / 30.0) * accel)
        gain_alpha = 1.0 - math.exp(-dt / 0.07)
        self._cursor_gain += (target_gain - self._cursor_gain) * gain_alpha
        gain = self._cursor_gain
        dx *= move_scale
        dy *= move_scale

        old_x, old_y = self._cursor_x, self._cursor_y
        self._cursor_x = clamp(
            old_x + dx * self._screen_w * sens["cursor_speed"] * gain,
            1.0,
            self._screen_w - 2.0,
        )
        self._cursor_y = clamp(
            old_y + dy * self._screen_h * sens["cursor_speed"] * gain,
            1.0,
            self._screen_h - 2.0,
        )
        actual_dx = self._cursor_x - old_x
        actual_dy = self._cursor_y - old_y
        vel_alpha = 1.0 - math.exp(-dt / 0.045)
        self._cursor_vx += (actual_dx / dt - self._cursor_vx) * vel_alpha
        self._cursor_vy += (actual_dy / dt - self._cursor_vy) * vel_alpha

        if tracking["snap_to_buttons"]:
            try:
                center = snap_to_control_center(int(self._cursor_x), int(self._cursor_y), now, self._button_cache)
            except Exception:
                center = None
            if center:
                self._cursor_x = float(center[0])
                self._cursor_y = float(center[1])
                self._motion.set_target(self._cursor_x, self._cursor_y, 0.0, 0.0)
                return center
        self._motion.set_target(self._cursor_x, self._cursor_y, self._cursor_vx, self._cursor_vy)
        return (int(round(self._cursor_x)), int(round(self._cursor_y)))

    def _update_scroll(self, points, now: float, cfg: dict, paused: bool = False) -> None:
        if not self._scrolling:
            return
        tracking = cfg["tracking"]
        raw_y = float(points[9].y)
        scale = SCROLL_UNITS_PER_NORMALIZED * cfg["sensitivity"]["scroll_speed"]

        if paused:
            # Finger is lifting (or a release-buffer gap is in progress):
            # hold the scroll position and drop touch velocity, but keep the
            # last release velocity around so lifting still flings naturally.
            if self._scroll_raw_y is not None or self._scroll_last_time is not None:
                self._scroll_raw_y = None
                self._scroll_last_time = None
                self._scroll_residual = 0.0
                self._scroll_smooth = 0.0
                self._scroll_velocity_units = 0.0
                self._scroll.set_target(self._scroll_target_pos, 0.0)
            return

        if self._scroll_raw_y is None or self._scroll_last_time is None:
            self._scroll_raw_y = raw_y
            self._scroll_last_time = now
            self._scroll_residual = 0.0
            self._scroll_smooth = 0.0
            self._scroll_velocity_units = 0.0
            self._scroll.set_target(self._scroll_target_pos, 0.0)
            return
        dt = clamp(now - self._scroll_last_time, 0.001, 0.25)
        self._scroll_last_time = now
        frame_delta = raw_y - self._scroll_raw_y
        self._scroll_raw_y = raw_y

        # Ignore hand tremor with a deadzone, but accumulate sub-threshold
        # motion so deliberately slow, precise scrolling still works.
        deadzone = tracking["scroll_deadzone"]
        self._scroll_residual += frame_delta
        step = 0.0
        if abs(self._scroll_residual) >= max(deadzone, 1e-6):
            step = self._scroll_residual
            self._scroll_residual = 0.0

        # Low-pass the per-frame displacement: this is the touch "drag"
        # response, while _ScrollMotion's spring makes output continuous.
        alpha = clamp(1.0 - tracking["scroll_smoothing"] / 100.0, 0.08, 1.0)
        self._scroll_smooth += (step - self._scroll_smooth) * alpha
        self._scroll_target_pos += self._scroll_smooth * scale

        instant_vel = (self._scroll_smooth / dt) * scale
        vel_alpha = 1.0 - math.exp(-dt / 0.05)
        self._scroll_velocity_units += (
            instant_vel - self._scroll_velocity_units
        ) * vel_alpha
        vel = clamp(
            self._scroll_velocity_units,
            -SCROLL_MAX_VELOCITY,
            SCROLL_MAX_VELOCITY,
        )
        self._scroll_release_vel = vel
        self._scroll.set_target(self._scroll_target_pos, vel)

    # -- main worker loop ---------------------------------------------------

    def _run(self) -> None:
        try:
            import ctypes

            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass

        pyautogui.FAILSAFE = False
        pyautogui.PAUSE = 0
        try:
            self._screen_w, self._screen_h = pyautogui.size()
        except Exception:
            pass

        camera = None
        hand_backend = None
        hand_backend_conf = None
        need_open = True
        state = "starting"
        fps = 0.0
        last_frame_time = None
        seq = 0
        preview_w, preview_h = 512, 288

        try:
            while not self._stop_event.is_set():
                cfg = self._get_config()
                tracking = cfg["tracking"]
                reopen_camera, reopen_hands, tracker_reset = self._consume_flags()

                # ---- camera lifecycle ----
                if camera is None:
                    with self._lock:
                        should_open = need_open or reopen_camera or self._want_running
                        self._reopen_camera = False
                    if not should_open:
                        self._wake.wait(0.25)
                        self._wake.clear()
                        continue
                    need_open = False
                    with self._lock:
                        self._snapshot["state"] = "starting"
                        self._snapshot["camera_error"] = None
                        self._snapshot["seq"] += 1
                        self._snapshot["frame"] = None
                        self._snapshot["hands"] = []
                    camera = self._open_camera(tracking["camera_index"])
                    if camera is None:
                        error = (
                            f"Could not open camera {tracking['camera_index']}. "
                            "Check camera permissions or choose another camera in Preferences."
                        )
                        with self._lock:
                            self._want_running = False
                            state = "error"
                            self._snapshot.update(
                                state="error",
                                camera_open=False,
                                camera_error=error,
                                seq=self._snapshot["seq"] + 1,
                                frame=None,
                                hands=[],
                                control_present=False,
                                gesture=None,
                                gesture_state=None,
                                gesture_progress=0.0,
                                fps=0.0,
                            )
                        continue
                    state = "starting"
                    with self._lock:
                        self._snapshot["camera_open"] = True
                        self._snapshot["camera_error"] = None

                if reopen_camera:
                    camera.release()
                    camera = None
                    with self._lock:
                        self._snapshot["camera_open"] = False
                        self._snapshot["state"] = "starting"
                    need_open = True
                    continue

                # ---- MediaPipe lifecycle ----
                need_hands = tracking["show_skeleton"] or self._want_running
                conf_changed = hand_backend is not None and hand_backend_conf != tracking["detection_confidence"]
                if reopen_hands or conf_changed:
                    if hand_backend is not None:
                        try:
                            hand_backend.close()
                        except Exception:
                            pass
                        hand_backend = None
                        hand_backend_conf = None
                if need_hands and hand_backend is None:
                    try:
                        hand_backend = create_hand_backend(tracking["detection_confidence"])
                        hand_backend_conf = tracking["detection_confidence"]
                    except Exception as exc:
                        with self._lock:
                            self._want_running = False
                            state = "error"
                            self._snapshot.update(
                                state="error",
                                camera_open=False,
                                camera_error=str(exc) if str(exc) else "Hand tracking could not start.",
                                seq=self._snapshot["seq"] + 1,
                                frame=None,
                                hands=[],
                            )
                        try:
                            camera.release()
                        except Exception:
                            pass
                        camera = None
                        need_open = False
                        continue
                elif not need_hands and hand_backend is not None:
                    try:
                        hand_backend.close()
                    except Exception:
                        pass
                    hand_backend = None
                    hand_backend_conf = None
                    with self._lock:
                        self._snapshot["hands"] = []

                # ---- state transitions ----
                with self._lock:
                    want_running = self._want_running
                if tracker_reset:
                    self._on_hand_lost(cfg)
                if want_running and state != "running":
                    self._activate_tracking()
                    state = "running"
                elif not want_running and state == "running":
                    self._deactivate_tracking()
                    state = "stopped"
                elif not want_running and state == "starting":
                    state = "stopped"

                # ---- read + process frame ----
                ok, raw_frame = False, None
                try:
                    ok, raw_frame = camera.read()
                except Exception:
                    ok, raw_frame = False, None
                if not ok or raw_frame is None:
                    error = (
                        f"Camera {tracking['camera_index']} stopped sending frames. "
                        "Press Retry camera or choose another camera in Preferences."
                    )
                    self._on_hand_lost(cfg)
                    if state == "running":
                        self._deactivate_tracking()
                    try:
                        camera.release()
                    except Exception:
                        pass
                    camera = None
                    need_open = False
                    state = "error"
                    with self._lock:
                        self._want_running = False
                        self._snapshot.update(
                            state="error",
                            camera_open=False,
                            camera_error=error,
                            seq=self._snapshot["seq"] + 1,
                            frame=None,
                            hands=[],
                            control_present=False,
                            gesture=None,
                            gesture_state=None,
                            gesture_progress=0.0,
                        )
                    self._wake.wait(0.1)
                    self._wake.clear()
                    continue

                now = time.monotonic()
                frame = cv2.flip(raw_frame, 1)
                frame_h, frame_w = frame.shape[:2]
                rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)

                detections = []
                if hand_backend is not None and (want_running or tracking["show_skeleton"]):
                    try:
                        detections = hand_backend.process(rgb, int(now * 1000))
                    except Exception:
                        detections = []

                control_points = None
                display_hands = []
                for label, points in detections:
                    is_control = control_points is None and label == tracking["control_hand"]
                    if is_control:
                        control_points = points
                    if tracking["show_skeleton"]:
                        display_hands.append(
                            {
                                "label": label,
                                "control": is_control,
                                "points": [(point.x, point.y) for point in points],
                            }
                        )

                gesture = None
                gesture_state = None
                gesture_progress = 0.0

                if state == "running":
                    if control_points is None:
                        self._on_hand_lost(cfg)
                    else:
                        events, info = self._tracker.update(control_points, now, cfg)
                        gesture = info["gesture"]
                        gesture_state = info["state"]
                        gesture_progress = info["progress"]
                        for kind, gesture_id in events:
                            self._handle_event(kind, gesture_id, cfg)

                        freeze_cursor, move_scale = self._cursor_control_for(info, cfg)
                        self._update_cursor(
                            control_points, now, cfg,
                            freeze=freeze_cursor, move_scale=move_scale,
                        )
                        self._update_scroll(
                            control_points, now, cfg,
                            paused=bool(info.get("pinch_releasing")),
                        )
                else:
                    self._tracker.reset()
                    self._reset_cursor_state()

                # ---- build preview frame (fit inside the 16:9 preview box) ----
                scale = min(preview_w / frame_w, preview_h / frame_h)
                disp_w = max(1, int(round(frame_w * scale)))
                disp_h = max(1, int(round(frame_h * scale)))
                preview = cv2.resize(rgb, (disp_w, disp_h), interpolation=cv2.INTER_AREA)
                preview = preview.copy()

                if last_frame_time is None:
                    inst_fps = 1.0 / 0.033
                    fps = inst_fps
                else:
                    delta_t = max(now - last_frame_time, 0.001)
                    inst_fps = 1.0 / delta_t
                    fps = fps * 0.9 + inst_fps * 0.1 if fps > 0 else inst_fps
                last_frame_time = now
                seq += 1

                with self._lock:
                    self._snapshot.update(
                        state=state,
                        camera_open=True,
                        camera_error=None,
                        seq=seq,
                        frame=preview,
                        frame_w=disp_w,
                        frame_h=disp_h,
                        fps=round(fps, 1),
                        hands=display_hands,
                        control_present=control_points is not None,
                        gesture=gesture,
                        gesture_state=gesture_state,
                        gesture_progress=gesture_progress,
                        dictation_active=self._dictation_active,
                    )
        except Exception as exc:  # Keep a worker crash visible in the UI.
            with self._lock:
                self._want_running = False
                self._snapshot.update(
                    state="error",
                    camera_open=False,
                    camera_error=f"AirMouse stopped unexpectedly: {exc}",
                    seq=self._snapshot["seq"] + 1,
                    frame=None,
                    hands=[],
                    control_present=False,
                    gesture=None,
                    gesture_state=None,
                    gesture_progress=0.0,
                )
        finally:
            self._release_holds()
            if self._dictation_active:
                try:
                    pyautogui.hotkey("win", "h")
                except Exception:
                    pass
                self._dictation_active = False
            if hand_backend is not None:
                try:
                    hand_backend.close()
                except Exception:
                    pass
            if camera is not None:
                try:
                    camera.release()
                except Exception:
                    pass


if __name__ == "__main__":
    # Minimal smoke test: run the engine with the default bindings from a terminal.
    engine = AirMouseEngine(load_config())
    engine.start()
    engine.request_start()
    print("AirMouse engine running. Press Ctrl+C to stop.")
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        engine.shutdown()
