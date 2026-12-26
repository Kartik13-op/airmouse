"""AirMouse - desktop app host.

The camera, gesture recognition and all mouse/keyboard output live in
``airmouse_engine`` on a background thread.  This module is a thin controller
that exposes JSON-friendly bridge calls to the HTML/CSS/JS user interface in
``ui/`` and runs the window through ``pyportui`` (pywebview).

No HTML is embedded in Python: the interface is always loaded from separate
files so it can be edited independently of the engine.
"""

from __future__ import annotations

import base64
import copy
import ctypes
import math
import sys
import threading
import time
import traceback
from pathlib import Path

import cv2

import airmouse_engine as engine


APP_NAME = "AirMouse"
WINDOW_SIZE = (1220, 820)
PREVIEW_W = 512
PREVIEW_H = 288
POLL_MS = 50
SAVE_DEBOUNCE_SECONDS = 0.35
JPEG_QUALITY = 74

SENS_KEYS = ("cursor_speed", "smoothing", "deadzone", "scroll_speed")
SENS_SPECS = [
    {
        "key": "cursor_speed",
        "label": "Cursor speed",
        "min": 1.0,
        "max": 10.0,
        "step": 0.1,
        "decimals": 1,
        "suffix": "×",
        "helper": "Overall pointer speed for wrist movement.",
    },
    {
        "key": "smoothing",
        "label": "Smoothing",
        "min": 0.0,
        "max": 95.0,
        "step": 1.0,
        "decimals": 0,
        "suffix": "%",
        "helper": "Higher removes more hand jitter but adds a little lag.",
    },
    {
        "key": "deadzone",
        "label": "Cursor deadzone",
        "min": 0.0,
        "max": 0.010,
        "step": 0.0005,
        "decimals": 4,
        "suffix": "",
        "helper": "Ignores tiny resting tremors so the pointer stays still.",
    },
    {
        "key": "scroll_speed",
        "label": "Scroll speed",
        "min": 0.25,
        "max": 2.50,
        "step": 0.05,
        "decimals": 2,
        "suffix": "×",
        "helper": "How far a hand sweep travels while scrolling.",
    },
]
SENS_SPEC_MAP = {spec["key"]: spec for spec in SENS_SPECS}

TUNING_SPECS = [
    {
        "key": "confirm_frames",
        "label": "Confirmation frames",
        "min": 1,
        "max": 8,
        "step": 1,
        "decimals": 0,
        "suffix": "",
        "helper": "How many frames a gesture must be seen before it fires. 1 = fastest, 3+ = steadier.",
    },
    {
        "key": "pinch_start",
        "label": "Pinch threshold",
        "min": 0.50,
        "max": 0.95,
        "step": 0.01,
        "decimals": 2,
        "suffix": "",
        "helper": "Lower means fingertips must touch more closely before a pinch starts.",
    },
    {
        "key": "pinch_release",
        "label": "Release threshold",
        "min": 0.60,
        "max": 1.40,
        "step": 0.01,
        "decimals": 2,
        "suffix": "",
        "helper": "Higher keeps a pinch active longer while the fingers separate.",
    },
    {
        "key": "release_delay",
        "label": "Release buffer",
        "min": 0.0,
        "max": 0.60,
        "step": 0.01,
        "decimals": 2,
        "suffix": "s",
        "helper": "Grace time before a released pinch ends. Keeps scrolling and clicks stable and delays returning to cursor control.",
    },
    {
        "key": "scroll_deadzone",
        "label": "Scroll deadzone",
        "min": 0.0,
        "max": 0.030,
        "step": 0.001,
        "decimals": 3,
        "suffix": "",
        "helper": "Ignores tiny hand tremors while scrolling; slow movement still accumulates.",
    },
    {
        "key": "scroll_smoothing",
        "label": "Scroll smoothing",
        "min": 0.0,
        "max": 90.0,
        "step": 1,
        "decimals": 0,
        "suffix": "%",
        "helper": "Higher makes scrolling smoother and slightly slower to react.",
    },
    {
        "key": "scroll_momentum",
        "label": "Scroll momentum",
        "min": 0.0,
        "max": 100.0,
        "step": 1,
        "decimals": 0,
        "suffix": "%",
        "helper": "Touch-like fling inertia after you release a scroll pinch. 0 stops immediately.",
    },
    {
        "key": "cursor_acceleration",
        "label": "Cursor acceleration",
        "min": 0.0,
        "max": 100.0,
        "step": 1,
        "decimals": 0,
        "suffix": "",
        "helper": "How much faster the pointer moves when your hand moves quickly.",
    },
]
TUNING_SPEC_MAP = {spec["key"]: spec for spec in TUNING_SPECS}
TUNING_KEYS = tuple(spec["key"] for spec in TUNING_SPECS)

PREFERENCE_KEYS = (
    "camera_index",
    "control_hand",
    "detection_confidence",
    "snap_to_buttons",
    "show_skeleton",
    "auto_start",
)


def resource_root() -> Path:
    """Directory containing bundled resources (handles PyInstaller onefile)."""
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:
        return Path(bundle)
    return Path(__file__).resolve().parent


def ui_entry_path() -> Path:
    return resource_root() / "ui" / "index.html"


def _safe_float(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _encode_preview(frame) -> str | None:
    """Encode an RGB preview frame as a small JPEG data URL."""
    try:
        bgr = cv2.cvtColor(frame, cv2.COLOR_RGB2BGR)
        ok, buffer = cv2.imencode(
            ".jpg",
            bgr,
            [int(cv2.IMWRITE_JPEG_QUALITY), JPEG_QUALITY],
        )
        if not ok:
            return None
        payload = base64.b64encode(buffer.tobytes()).decode("ascii")
        return f"data:image/jpeg;base64,{payload}"
    except Exception:
        return None


def _write_error_log(text: str) -> None:
    try:
        log_path = Path(engine.config_path()).parent / "last_error.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(text, encoding="utf-8")
    except Exception:
        pass


def _install_exception_logging() -> None:
    def report_exception(exc_type, exc_value, exc_tb) -> None:
        text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        _write_error_log(text)
        try:
            sys.__excepthook__(exc_type, exc_value, exc_tb)
        except Exception:
            pass

    sys.excepthook = report_exception

    def report_thread_exception(args) -> None:
        if args.exc_type is SystemExit:
            return
        text = "".join(
            traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)
        )
        _write_error_log(text)

    threading.excepthook = report_thread_exception


def _show_native_error(title: str, message: str) -> None:
    print(f"{title}: {message}", file=sys.stderr)
    if sys.platform.startswith("win"):
        try:
            ctypes.windll.user32.MessageBoxW(None, message, title, 0x10)
        except Exception:
            pass


class AirMouseController:
    """Owns the engine, configuration and the bridge exposed to the UI."""

    def __init__(self, html_path: Path) -> None:
        self.html_path = Path(html_path)
        self.config_path = engine.config_path()
        self._lock = threading.RLock()
        self.cfg = engine.load_config(self.config_path)
        self.engine = engine.AirMouseEngine(self.cfg)
        self._app = None
        self._closing = False
        self._save_timer: threading.Timer | None = None
        self._auto_start_timer: threading.Timer | None = None
        self._save_error: str | None = None

    # -- lifecycle ----------------------------------------------------------

    def create_app(self):
        from pyportui import App

        app = App(self.html_path, title=APP_NAME, size=WINDOW_SIZE)
        for name in (
            "bootstrap",
            "poll_state",
            "start_stop",
            "retry_camera",
            "get_editor",
            "save_binding",
            "update_sensitivity",
            "reset_sensitivities",
            "update_tuning",
            "reset_tuning",
            "restore_defaults",
            "update_preferences",
        ):
            app.register(name, getattr(self, name))
        self._app = app
        return app

    def start(self) -> None:
        self.engine.start()
        with self._lock:
            if self.cfg["tracking"].get("auto_start"):
                self._schedule_auto_start_locked(0.9, 0)

    def shutdown(self) -> None:
        with self._lock:
            self._closing = True
            if self._auto_start_timer is not None:
                self._auto_start_timer.cancel()
                self._auto_start_timer = None
            if self._save_timer is not None:
                self._save_timer.cancel()
                self._save_timer = None
            self._flush_save_locked()
        try:
            self.engine.shutdown()
        except Exception:
            pass

    def _schedule_auto_start_locked(self, delay: float, attempt: int) -> None:
        if self._closing:
            return
        if self._auto_start_timer is not None:
            self._auto_start_timer.cancel()
        timer = threading.Timer(delay, self._auto_start_attempt, args=(attempt,))
        timer.daemon = True
        self._auto_start_timer = timer
        timer.start()

    def _auto_start_attempt(self, attempt: int) -> None:
        with self._lock:
            self._auto_start_timer = None
            if self._closing:
                return
        state = self.engine.snapshot().get("state")
        if state == "stopped":
            self.engine.request_start()
            return
        if state == "starting" and attempt < 12:
            with self._lock:
                self._schedule_auto_start_locked(0.35, attempt + 1)

    # -- persistence --------------------------------------------------------

    def _schedule_save_locked(self) -> None:
        if self._closing:
            return
        if self._save_timer is not None:
            self._save_timer.cancel()
        timer = threading.Timer(SAVE_DEBOUNCE_SECONDS, self._flush_save_from_timer)
        timer.daemon = True
        self._save_timer = timer
        timer.start()

    def _flush_save_from_timer(self) -> None:
        with self._lock:
            self._save_timer = None
            if self._closing:
                return
            self._flush_save_locked()

    def _flush_save_locked(self) -> None:
        try:
            engine.save_config(self.cfg, self.config_path)
            self._save_error = None
        except OSError as exc:
            self._save_error = str(exc)

    def _sync_engine_locked(self, reset_tracking: bool = False) -> None:
        self.engine.update_config(self.cfg, reset_tracking=reset_tracking)

    # -- UI data helpers ----------------------------------------------------

    def _trigger_text_locked(self, gid: str) -> str:
        tracking = self.cfg["tracking"]
        if gid in engine.PINCH_GESTURES:
            frames = int(tracking["confirm_frames"])
            word = "frame" if frames == 1 else "frames"
            return (
                f"Pinch gesture | confirms after {frames} {word} | cursor steadies during pinch | "
                f"action ends {float(tracking.get('release_delay', 0.18)):.2f} s after release."
            )
        if gid in engine.POSE_GESTURES:
            hold = float(
                (self.cfg["bindings"].get(gid) or {}).get(
                    "hold", engine.DEFAULT_HOLD.get(gid, 0.45)
                )
            )
            return (
                f"Pose gesture | hold {hold:.2f} s to trigger | fires once per hold; "
                "open your hand to reset."
            )
        if gid == "wrist":
            return "Core pointer control | always active while tracking."
        return ""

    def _help_lines_locked(self) -> list[str]:
        tracking = self.cfg["tracking"]
        bindings = self.cfg["bindings"]
        hand = tracking["control_hand"].lower()
        fist = bindings.get("fist") or engine.default_binding("fist")
        fist_hold = float(fist.get("hold", 0.65)) if "hold" in fist else 0.0
        return [
            "1. Press Start Tracking.",
            f"2. Hold your {hand} hand in view, palm toward the camera.",
            "3. Move your wrist to steer the pointer.",
            f"4. Index pinch: {engine.binding_summary(bindings.get('index_pinch'))}  |  "
            f"Middle pinch: {engine.binding_summary(bindings.get('middle_pinch'))}",
            f"   Ring pinch: {engine.binding_summary(bindings.get('ring_pinch'))}  |  "
            f"Pinky pinch: {engine.binding_summary(bindings.get('pinky_pinch'))}",
            f"5. Fist hold ({fist_hold:.2f} s): {engine.binding_summary(fist)} - "
            "the pointer pauses while the pose is held.",
            "Rebind gestures or add shortcuts and macros in Gesture Settings.",
        ]

    def _ui_data_locked(self) -> dict:
        bindings = self.cfg["bindings"]
        gesture_list = []
        for gid in engine.GESTURE_ORDER:
            info = engine.GESTURE_INFO[gid]
            if gid == "wrist":
                summary = "Move cursor"
            else:
                summary = engine.binding_summary(bindings.get(gid))
            gesture_list.append(
                {
                    "id": gid,
                    "name": info["name"],
                    "type": info["type"],
                    "summary": summary,
                    "bindable": gid in engine.BINDABLE_GESTURES,
                }
            )
        guide = []
        for gid in engine.GESTURE_ORDER[:-1]:
            binding = bindings.get(gid)
            if binding and binding.get("type") != "none":
                guide.append(
                    {
                        "id": gid,
                        "name": engine.GESTURE_INFO[gid]["name"],
                        "summary": engine.binding_summary(binding),
                    }
                )
        return {
            "sensitivity": copy.deepcopy(self.cfg["sensitivity"]),
            "tracking": copy.deepcopy(self.cfg["tracking"]),
            "gesture_list": gesture_list,
            "guide": guide,
            "help": self._help_lines_locked(),
            "triggers": {
                gid: self._trigger_text_locked(gid) for gid in engine.BINDABLE_GESTURES
            },
            "save_error": self._save_error,
        }

    def _editor_payload_locked(self, gid: str) -> dict:
        info = engine.GESTURE_INFO.get(gid)
        if info is None:
            raise ValueError(f"Unknown gesture: {gid}")
        bindable = gid in engine.BINDABLE_GESTURES
        is_wrist = gid == "wrist"
        is_pose = gid in engine.POSE_GESTURES
        draft = None
        if bindable:
            binding = self.cfg["bindings"].get(gid) or engine.default_binding(gid)
            kind = binding.get("type", "none")
            hold = float(binding.get("hold", engine.DEFAULT_HOLD.get(gid, 0.0)))
            draft = {
                "type": kind,
                "action": binding.get("action", "left_click"),
                "keys_text": engine.format_hotkey(binding.get("keys", []))
                if kind == "hotkey"
                else "",
                "macro_text": engine.format_macro(binding.get("steps", []))
                if kind == "macro"
                else "",
                "hold_text": f"{hold:.2f}",
            }
        return {
            "id": gid,
            "name": info["name"],
            "type": info["type"],
            "description": info["description"],
            "bindable": bindable,
            "is_wrist": is_wrist,
            "is_pose": is_pose,
            "draft": draft,
            "trigger": self._trigger_text_locked(gid),
        }

    # -- bridge methods -----------------------------------------------------

    def bootstrap(self) -> dict:
        with self._lock:
            gestures = {}
            for gid in engine.GESTURE_ORDER:
                info = engine.GESTURE_INFO[gid]
                gestures[gid] = {
                    **info,
                    "id": gid,
                    "bindable": gid in engine.BINDABLE_GESTURES,
                    "is_pinch": gid in engine.PINCH_GESTURES,
                    "is_pose": gid in engine.POSE_GESTURES,
                }
            return {
                "app": {
                    "title": APP_NAME,
                    "window": list(WINDOW_SIZE),
                    "preview_width": PREVIEW_W,
                    "preview_height": PREVIEW_H,
                    "poll_ms": POLL_MS,
                },
                "config_path": str(self.config_path),
                "gestures": gestures,
                "gesture_order": list(engine.GESTURE_ORDER),
                "bindable_gestures": list(engine.BINDABLE_GESTURES),
                "action_types": [
                    {"key": key, "label": label} for key, label in engine.ACTION_TYPES
                ],
                "mouse_actions": [
                    {"key": key, "label": label} for key, label in engine.MOUSE_ACTIONS
                ],
                "hand_connections": [list(pair) for pair in engine.HAND_CONNECTIONS],
                "sens_specs": copy.deepcopy(SENS_SPECS),
                "tuning_specs": copy.deepcopy(TUNING_SPECS),
                "mediapipe_status": engine.mediapipe_status_text(),
                "hand_api": engine.active_hand_api(),
                "camera_options": list(range(5)),
                "hands": ["Left", "Right"],
                "ui": self._ui_data_locked(),
            }

    def poll_state(self, since_seq=-1) -> dict:
        sn = self.engine.snapshot()
        with self._lock:
            save_error = self._save_error
        try:
            since = int(since_seq)
        except (TypeError, ValueError):
            since = -1
        seq = int(sn.get("seq") or 0)
        frame_url = None
        if seq != since:
            frame = sn.get("frame")
            if frame is not None and sn.get("camera_open"):
                frame_url = _encode_preview(frame)
        return {
            "state": sn.get("state", "starting"),
            "camera_open": bool(sn.get("camera_open")),
            "camera_error": sn.get("camera_error"),
            "seq": seq,
            "frame": frame_url,
            "save_error": save_error,
            "frame_w": int(sn.get("frame_w") or 0),
            "frame_h": int(sn.get("frame_h") or 0),
            "fps": float(sn.get("fps") or 0.0),
            "hands": sn.get("hands") or [],
            "control_present": bool(sn.get("control_present")),
            "gesture": sn.get("gesture"),
            "gesture_state": sn.get("gesture_state"),
            "gesture_progress": float(sn.get("gesture_progress") or 0.0),
            "last_action": sn.get("last_action"),
            "last_action_time": sn.get("last_action_time"),
            "actions_count": int(sn.get("actions_count") or 0),
            "started_at": sn.get("started_at"),
            "dictation_active": bool(sn.get("dictation_active")),
            "now": time.time(),
        }

    def start_stop(self) -> dict:
        sn = self.engine.snapshot()
        state = sn.get("state")
        if state == "running":
            self.engine.request_stop()
        elif state != "starting":
            self.engine.request_start()
        return {"state": state}

    def retry_camera(self) -> dict:
        self.engine.request_retry_camera()
        return {"ok": True}

    def get_editor(self, gid: str) -> dict:
        with self._lock:
            return self._editor_payload_locked(str(gid))

    def save_binding(self, gid: str, draft: dict) -> dict:
        if gid not in engine.BINDABLE_GESTURES:
            raise ValueError("This gesture cannot be bound to an action.")
        if not isinstance(draft, dict):
            raise ValueError("The binding editor sent invalid data.")
        kind = draft.get("type", "none")
        hold = 0.0
        if gid in engine.POSE_GESTURES:
            raw_hold = str(draft.get("hold_text", "")).strip().replace(",", ".")
            try:
                hold = float(raw_hold)
            except ValueError as exc:
                raise ValueError(
                    "Hold time must be a number from 0.20 to 1.50 seconds."
                ) from exc
            if not math.isfinite(hold) or not (0.20 <= hold <= 1.50):
                raise ValueError("Hold time must be between 0.20 and 1.50 seconds.")
            hold = round(hold, 2)

        if kind == "none":
            binding = {"type": "none", "hold": hold}
        elif kind == "mouse":
            action = draft.get("action")
            if action not in engine.MOUSE_ACTION_KEYS:
                raise ValueError("Choose a mouse action from the list.")
            binding = {"type": "mouse", "action": action, "hold": hold}
        elif kind == "hotkey":
            keys = engine.parse_hotkey(str(draft.get("keys_text", "")))
            binding = {"type": "hotkey", "keys": keys, "hold": hold}
        elif kind == "macro":
            steps = engine.parse_macro(str(draft.get("macro_text", "")))
            binding = {"type": "macro", "steps": steps, "hold": hold}
        else:
            raise ValueError("Choose an action type.")

        with self._lock:
            self.cfg["bindings"][gid] = binding
            self._sync_engine_locked(reset_tracking=True)
            if self._save_timer is not None:
                self._save_timer.cancel()
                self._save_timer = None
            self._flush_save_locked()
            return {
                "ui": self._ui_data_locked(),
                "editor": self._editor_payload_locked(gid),
            }

    def update_sensitivity(self, key: str, value) -> dict:
        key = str(key)
        spec = SENS_SPEC_MAP.get(key)
        if spec is None:
            raise ValueError(f"Unknown sensitivity setting: {key}")
        raw = _safe_float(value)
        if raw is None:
            with self._lock:
                return {
                    "ui": self._ui_data_locked(),
                    "value": self.cfg["sensitivity"][key],
                }
        steps = round((raw - spec["min"]) / spec["step"])
        clamped = engine.clamp(
            spec["min"] + steps * spec["step"], spec["min"], spec["max"]
        )
        clamped = round(clamped, spec["decimals"])
        with self._lock:
            if abs(float(self.cfg["sensitivity"][key]) - clamped) >= 1e-12:
                self.cfg["sensitivity"][key] = clamped
                self._sync_engine_locked(reset_tracking=False)
                self._schedule_save_locked()
            return {
                "ui": self._ui_data_locked(),
                "value": self.cfg["sensitivity"][key],
            }

    def reset_sensitivities(self) -> dict:
        with self._lock:
            self.cfg["sensitivity"] = copy.deepcopy(
                engine.default_config()["sensitivity"]
            )
            self._sync_engine_locked(reset_tracking=False)
            self._schedule_save_locked()
            return {"ui": self._ui_data_locked()}

    def update_tuning(self, key: str, value) -> dict:
        key = str(key)
        spec = TUNING_SPEC_MAP.get(key)
        if spec is None:
            raise ValueError(f"Unknown tuning setting: {key}")
        with self._lock:
            tracking = self.cfg["tracking"]
            old = {name: tracking[name] for name in TUNING_KEYS}
            raw = _safe_float(value)
            if raw is None:
                return {"ui": self._ui_data_locked(), "changed": False}
            new = dict(old)
            new[key] = round(
                engine.clamp(raw, float(spec["min"]), float(spec["max"])),
                spec["decimals"],
            )
            if key == "confirm_frames":
                new[key] = int(engine.clamp(round(raw), 1, 8))
            # Keep release threshold safely above start threshold.
            if new["pinch_release"] < new["pinch_start"] + 0.02:
                if key == "pinch_start":
                    new["pinch_start"] = min(float(new["pinch_start"]), 0.95)
                    new["pinch_release"] = round(new["pinch_start"] + 0.02, 2)
                else:
                    new["pinch_start"] = round(new["pinch_release"] - 0.02, 2)
                    if new["pinch_start"] < 0.50:
                        new["pinch_start"] = 0.50
                        new["pinch_release"] = 0.52
            # Let Python validation be the single source of truth for the
            # stored values and how they are rounded.
            candidate = engine.sanitize_config(
                {**self.cfg, "tracking": {**tracking, **new}}
            )
            sanitized = candidate["tracking"]
            changed = any(sanitized[name] != old[name] for name in TUNING_KEYS)
            if changed:
                self.cfg["tracking"] = sanitized
                self._sync_engine_locked(reset_tracking=True)
                self._schedule_save_locked()
            return {
                "ui": self._ui_data_locked(),
                "changed": changed,
            }

    def reset_tuning(self) -> dict:
        with self._lock:
            defaults = engine.default_config()["tracking"]
            for key in TUNING_KEYS:
                self.cfg["tracking"][key] = defaults[key]
            self._sync_engine_locked(reset_tracking=True)
            self._schedule_save_locked()
            return {"ui": self._ui_data_locked()}

    def restore_defaults(self) -> dict:
        with self._lock:
            defaults = engine.default_config()
            self.cfg["bindings"] = copy.deepcopy(defaults["bindings"])
            for key in TUNING_KEYS:
                self.cfg["tracking"][key] = defaults["tracking"][key]
            self._sync_engine_locked(reset_tracking=True)
            if self._save_timer is not None:
                self._save_timer.cancel()
                self._save_timer = None
            self._flush_save_locked()
            return {"ui": self._ui_data_locked()}

    def update_preferences(self, patch: dict) -> dict:
        if not isinstance(patch, dict):
            raise ValueError("Preferences payload must be an object.")
        allowed = {k: v for k, v in patch.items() if k in PREFERENCE_KEYS}
        with self._lock:
            tracking = dict(self.cfg["tracking"])
            tracking.update(allowed)
            result = engine.sanitize_config({**self.cfg, "tracking": tracking})
            self.cfg["tracking"] = result["tracking"]
            self.cfg["sensitivity"] = result["sensitivity"]
            self.cfg["bindings"] = result["bindings"]
            self._sync_engine_locked(reset_tracking=False)
            self._schedule_save_locked()
            return {"ui": self._ui_data_locked()}


def run_self_test() -> int:
    """Non-interactive health check used by build.ps1 for the frozen exe."""
    import os
    import tempfile

    log_path = Path(
        os.environ.get("AIRMOUSE_SELFTEST_LOG")
        or (Path(tempfile.gettempdir()) / "AirMouse-selftest.log")
    )
    lines = [
        f"frozen: {bool(getattr(sys, 'frozen', False))}",
        f"executable: {sys.executable}",
    ]
    ok = True
    try:
        import importlib.metadata

        import webview
        import pyportui

        lines.append(
            "pyportui: "
            f"{importlib.metadata.version('pyportui')} / "
            f"pywebview {importlib.metadata.version('pywebview')} "
            f"({getattr(pyportui, '__file__', '')})"
        )

        html_path = ui_entry_path()
        ui_dir = html_path.parent
        for asset_name in ("index.html", "styles.css", "app.js"):
            asset = ui_dir / asset_name
            if not asset.is_file() or asset.stat().st_size == 0:
                raise RuntimeError(f"Missing UI asset: {asset}")
        html_text = html_path.read_text(encoding="utf-8")
        for expected in ("styles.css", "app.js", 'id="previewImage"'):
            if expected not in html_text:
                raise RuntimeError(f"UI entry point is missing {expected!r}")
        # Interface files must stay separate; don't allow embedded style/script blocks.
        compact = html_text.lower()
        if "<style" in compact or "</style" in compact:
            raise RuntimeError("Inline <style> blocks are not allowed in index.html.")
        lines.append(f"ui: {html_path}")

        import numpy as np
        import PIL
        from PIL import Image

        preview = Image.fromarray(np.zeros((36, 64, 3), dtype=np.uint8), mode="RGB")
        lines.append(f"pillow: {PIL.__version__} ({preview.width}x{preview.height})")
        encoded = _encode_preview(np.zeros((36, 64, 3), dtype=np.uint8))
        if not encoded or not encoded.startswith("data:image/jpeg;base64,"):
            raise RuntimeError("Preview JPEG encoding failed.")

        lines.append(f"mediapipe: {engine.mediapipe_status_text()}")
        model = engine.ensure_hand_model()
        lines.append(f"model: {model} ({model.stat().st_size} bytes)")
        backend = engine.create_hand_backend(0.5)
        try:
            detections = backend.process(
                np.zeros((240, 320, 3), dtype=np.uint8), 1000
            )
            lines.append(
                f"hand_backend: {engine.active_hand_api()} ok "
                f"({len(detections)} detections on blank frame)"
            )
        finally:
            backend.close()

        import cv2

        lines.append(f"opencv: {cv2.__version__}")

        import pyautogui

        screen = pyautogui.size()
        position = pyautogui.position()
        lines.append(
            f"pyautogui: {screen.width}x{screen.height}, "
            f"pointer {position.x},{position.y}"
        )

        sender = engine._make_wheel_sender()
        if not callable(sender):
            raise RuntimeError("Scroll sender is unavailable.")
        lines.append("scroll: wheel sender ready")

        snap_result = {}

        def _snap_check() -> None:
            # The app imports pywinauto inside its tracking worker thread;
            # verify the same path here so COM thread state matches.
            try:
                from pywinauto import Desktop

                element = Desktop(backend="uia").from_point(
                    int(position.x), int(position.y)
                )
                snap_result["info"] = (
                    f"pywinauto: ok ({element.element_info.control_type})"
                )
            except Exception as exc:
                snap_result["error"] = exc

        worker = threading.Thread(target=_snap_check, name="AirMouseSelfTest")
        worker.start()
        worker.join(15)
        if "error" in snap_result:
            raise snap_result["error"]
        lines.append(snap_result.get("info", "pywinauto: thread timed out"))
        lines.insert(0, "SELFTEST: OK")
    except Exception as exc:
        ok = False
        lines.insert(0, "SELFTEST: FAILED")
        lines.append(f"error: {exc!r}")
        lines.append(traceback.format_exc())
    finally:
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        except Exception:
            pass
    return 0 if ok else 1


def main() -> int:
    if "--self-test" in sys.argv:
        return run_self_test()
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass
    _install_exception_logging()

    controller: AirMouseController | None = None
    try:
        html_path = ui_entry_path()
        if not html_path.is_file():
            raise RuntimeError(f"AirMouse UI entry point was not found: {html_path}")
        try:
            import pyportui  # noqa: F401
        except Exception as exc:
            raise RuntimeError(
                "pyportui is not installed. Run start_hand_mouse.bat or install "
                "the dependencies from requirements.txt."
            ) from exc
        controller = AirMouseController(html_path)
        app = controller.create_app()
        controller.start()
        app.run()
    except Exception as exc:
        traceback.print_exc()
        _write_error_log(traceback.format_exc())
        _show_native_error("AirMouse could not start", str(exc))
        return 1
    finally:
        if controller is not None:
            controller.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
