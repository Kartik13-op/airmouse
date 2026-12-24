"""AirMouse - native Tkinter desktop app for hand-gesture mouse control.

The window is a fixed 960x720 (4:3, "720p") layout built with standard
Tkinter / ttk widgets using the active native Windows theme.  All camera,
tracking and action work happens in ``airmouse_engine`` on a worker thread.
"""

from __future__ import annotations

import copy
import sys
import time
import traceback
from collections import deque
from pathlib import Path
from tkinter import messagebox, ttk
import tkinter as tk

from PIL import Image, ImageTk

import airmouse_engine as engine


WINDOW_W = 960
WINDOW_H = 720
PREVIEW_W = 512
PREVIEW_H = 288
POLL_MS = 40
SENS_KEYS = ("cursor_speed", "smoothing", "deadzone", "scroll_speed")
TUNING_HELP_LABEL = "Small settings next to the gesture editor. They apply immediately while tracking."


class AirMouseApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.config_path = engine.config_path()
        self.cfg = engine.load_config(self.config_path)

        self._closing = False
        self._preview_seq = -1
        self._photo = None
        self._last_snapshot = None
        self._prev_state = None
        self._prev_action_time = None
        self._action_log = deque(maxlen=12)
        self._save_job = None
        self._tuning_job = None
        self._auto_start_job = None
        self._save_error_shown = False
        self._prefs_window = None
        self._loading_draft = True
        self._suspend_select = False
        self._sens_guard = False
        self._updating_tuning = False

        self.selected_gesture = "index_pinch"
        self.dirty = False
        self.draft = {}
        self.trigger_var = None

        self._configure_window()
        self._configure_styles()
        self._create_variables()
        self._build_header()
        self._build_notebook()
        self._refresh_gesture_tree()
        self._refresh_guide()
        self._sync_sensitivity_controls()
        self._sync_tuning_vars()
        self._update_help()
        self._load_draft(self.selected_gesture)

        self.engine = engine.AirMouseEngine(self.cfg)
        self.engine.start()

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(POLL_MS, self._poll)
        if self.cfg["tracking"].get("auto_start"):
            self._auto_start_job = self.root.after(700, self._auto_start_if_enabled)

    # ------------------------------------------------------------------
    # Window / style setup
    # ------------------------------------------------------------------

    def _configure_window(self) -> None:
        try:
            import ctypes

            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass
        self.root.title("AirMouse")
        self.root.resizable(False, False)
        self.root.minsize(WINDOW_W, WINDOW_H)
        # Keep the classic 96-DPI Tk metrics so the fixed 960x720 layout is stable.
        try:
            self.root.tk.call("tk", "scaling", 96.0 / 72.0)
        except tk.TclError:
            pass
        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()
        pos_x = max(0, (screen_w - WINDOW_W) // 2)
        pos_y = max(0, (screen_h - WINDOW_H) // 2)
        self.root.geometry(f"{WINDOW_W}x{WINDOW_H}+{pos_x}+{pos_y}")

    def _configure_styles(self) -> None:
        self.style = ttk.Style(self.root)
        themes = self.style.theme_names()
        for preferred in ("vista", "winnative", "xpnative", "clam", "default"):
            if preferred in themes:
                try:
                    self.style.theme_use(preferred)
                except tk.TclError:
                    continue
                break
        self.style.configure("Title.TLabel", font=("Segoe UI", 16, "bold"))
        self.style.configure("Heading.TLabel", font=("Segoe UI", 12, "bold"))
        self.style.configure("Section.TLabel", font=("Segoe UI", 10, "bold"))
        self.style.configure("Metric.TLabel", font=("Segoe UI", 13, "bold"))
        self.style.configure("Small.TLabel", font=("Segoe UI", 8), foreground="gray30")
        self.style.configure("Value.TLabel", font=("Segoe UI", 9, "bold"))
        self.style.configure("Error.TLabel", font=("Segoe UI", 8), foreground="#B00020")
        self.style.configure("Start.TButton", font=("Segoe UI", 10, "bold"), padding=(12, 9))
        self.style.configure("Treeview", rowheight=22)

    def _create_variables(self) -> None:
        self.status_var = tk.StringVar(master=self.root, value="Status: Starting…")
        self.preview_info_var = tk.StringVar(master=self.root, value="Opening camera…")
        self.start_hint_var = tk.StringVar(master=self.root, value="")

        self.current_gesture_var = tk.StringVar(master=self.root, value="—")
        self.current_gesture_sub_var = tk.StringVar(master=self.root, value="Tracking is off")
        self.last_action_var = tk.StringVar(master=self.root, value="—")
        self.last_action_sub_var = tk.StringVar(master=self.root, value="—")
        self.session_var = tk.StringVar(master=self.root, value="00:00")
        self.session_sub_var = tk.StringVar(master=self.root, value="Not tracking")

        self.sens_value_vars: dict[str, tk.StringVar] = {
            key: tk.StringVar(master=self.root) for key in SENS_KEYS
        }
        self.sens_scales: dict[str, ttk.Scale] = {}
        self.sens_specs = {
            "cursor_speed": {"from": 1.0, "to": 10.0, "step": 0.1, "decimals": 1, "fmt": lambda v: f"{v:.1f}×"},
            "smoothing": {"from": 0.0, "to": 95.0, "step": 1.0, "decimals": 0, "fmt": lambda v: f"{v:.0f}%"},
            "deadzone": {"from": 0.0, "to": 0.010, "step": 0.0005, "decimals": 4, "fmt": lambda v: f"{v:.4f}"},
            "scroll_speed": {"from": 0.25, "to": 2.50, "step": 0.05, "decimals": 2, "fmt": lambda v: f"{v:.2f}×"},
        }

        self.tuning_vars: dict[str, tk.StringVar] = {
            key: tk.StringVar(master=self.root)
            for key in (
                "confirm_frames", "pinch_start", "pinch_release",
                "scroll_deadzone", "scroll_smoothing", "cursor_acceleration",
            )
        }
        for var in self.tuning_vars.values():
            var.trace_add("write", self._on_tuning_var_changed)

        # Binding editor draft variables.
        self.action_type_var = tk.StringVar(master=self.root, value="none")
        self.shortcut_var = tk.StringVar(master=self.root, value="")
        self.hold_var = tk.StringVar(master=self.root, value="0.45")
        self.shortcut_var.trace_add("write", self._on_shortcut_changed)
        self.hold_var.trace_add("write", self._on_hold_changed)

        self.mouse_action_var = tk.StringVar(master=self.root, value=engine.MOUSE_ACTIONS[0][1])
        self.macro_text: tk.Text | None = None
        self.error_var = tk.StringVar(master=self.root, value="")
        self.save_status_var = tk.StringVar(master=self.root, value="")
        self.save_button: ttk.Button | None = None
        self.help_var = tk.StringVar(master=self.root, value="")

    # ------------------------------------------------------------------
    # Header / tabs
    # ------------------------------------------------------------------

    def _build_header(self) -> None:
        outer = ttk.Frame(self.root, padding=(12, 10, 12, 10))
        outer.pack(fill="both", expand=True)
        self.outer = outer

        header = ttk.Frame(outer)
        header.pack(fill="x", pady=(0, 8))
        titles = ttk.Frame(header)
        titles.pack(side="left")
        ttk.Label(titles, text="AirMouse", style="Title.TLabel").pack(anchor="w")
        ttk.Label(titles, text="Hand gesture mouse & macro studio", style="Small.TLabel").pack(anchor="w")
        self.status_label = ttk.Label(header, textvariable=self.status_var, style="Section.TLabel")
        self.status_label.pack(side="right", anchor="center")

    def _build_notebook(self) -> None:
        self.notebook = ttk.Notebook(self.outer)
        self.notebook.pack(fill="both", expand=True)

        self.control_tab = ttk.Frame(self.notebook, padding=(10, 8, 10, 10))
        self.settings_tab = ttk.Frame(self.notebook, padding=(10, 8, 10, 10))
        self.notebook.add(self.control_tab, text=" Control ")
        self.notebook.add(self.settings_tab, text=" Gesture Settings ")

        self._build_control_tab()
        self._build_settings_tab()

    # ------------------------------------------------------------------
    # Control tab
    # ------------------------------------------------------------------

    def _build_control_tab(self) -> None:
        tab = self.control_tab
        tab.columnconfigure(0, weight=3, uniform="control_cols")
        tab.columnconfigure(1, weight=2, uniform="control_cols")
        tab.rowconfigure(0, weight=1)

        left = ttk.Frame(tab)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        left.columnconfigure(0, weight=1)
        left.rowconfigure(3, weight=1, minsize=76)

        right = ttk.Frame(tab)
        right.grid(row=0, column=1, sticky="nsew")
        right.columnconfigure(0, weight=1)
        right.rowconfigure(1, weight=1)

        # --- Camera preview -------------------------------------------------
        preview_frame = ttk.LabelFrame(left, text="Camera Preview", padding=(8, 6))
        preview_frame.grid(row=0, column=0, sticky="ew")
        self.preview_canvas = tk.Canvas(
            preview_frame, width=PREVIEW_W, height=PREVIEW_H,
            bg="black", highlightthickness=0, bd=0,
        )
        self.preview_canvas.pack()
        self.preview_canvas.bind("<Button-1>", self._on_preview_click)
        self._preview_img_item = self.preview_canvas.create_image(0, 0, anchor="nw", tags="preview_img")
        self._preview_placeholder_item = self.preview_canvas.create_text(
            PREVIEW_W // 2, PREVIEW_H // 2, text="Starting camera…", fill="#D9D9D9",
            font=("Segoe UI", 10), justify="center", width=PREVIEW_W - 70, tags="placeholder",
        )
        ttk.Label(preview_frame, textvariable=self.preview_info_var, style="Small.TLabel").pack(anchor="w", pady=(4, 0))

        # --- Start / stop ---------------------------------------------------
        start_frame = ttk.Frame(left)
        start_frame.grid(row=1, column=0, sticky="ew", pady=(8, 4))
        self.start_button = ttk.Button(
            start_frame, text="Start Tracking", style="Start.TButton",
            command=self._on_start_clicked, width=21,
        )
        self.start_button.pack(side="left")
        ttk.Label(start_frame, textvariable=self.start_hint_var, wraplength=290, justify="left").pack(
            side="left", padx=(12, 0), fill="x", expand=True,
        )

        # --- Session summary ------------------------------------------------
        session_frame = ttk.LabelFrame(left, text="Session", padding=(8, 5))
        session_frame.grid(row=2, column=0, sticky="ew", pady=(4, 4))
        columns = (
            ("CURRENT GESTURE", self.current_gesture_var, self.current_gesture_sub_var),
            ("LAST ACTION", self.last_action_var, self.last_action_sub_var),
            ("SESSION", self.session_var, self.session_sub_var),
        )
        for index, (caption, value_var, sub_var) in enumerate(columns):
            if index > 0:
                ttk.Separator(session_frame, orient="vertical").grid(
                    row=0, column=index * 2 - 1, sticky="ns", padx=8, pady=2,
                )
            box = ttk.Frame(session_frame)
            box.grid(row=0, column=index * 2, sticky="ew")
            session_frame.columnconfigure(index * 2, weight=1, uniform="session_cols")
            ttk.Label(box, text=caption, style="Small.TLabel").pack(anchor="w")
            ttk.Label(box, textvariable=value_var, style="Metric.TLabel").pack(anchor="w")
            ttk.Label(box, textvariable=sub_var, style="Small.TLabel").pack(anchor="w")

        # --- Recent actions log ---------------------------------------------
        log_frame = ttk.LabelFrame(left, text="Recent Actions", padding=(8, 4))
        log_frame.grid(row=3, column=0, sticky="nsew", pady=(4, 0))
        log_frame.columnconfigure(0, weight=1)
        log_frame.rowconfigure(0, weight=1)
        self.log_tree = ttk.Treeview(
            log_frame, columns=("time", "action"), show="headings",
            height=3, selectmode="none",
        )
        self.log_tree.heading("time", text="Time", anchor="w")
        self.log_tree.heading("action", text="Action", anchor="w")
        self.log_tree.column("time", width=70, minwidth=64, stretch=False, anchor="w")
        self.log_tree.column("action", width=360, minwidth=160, stretch=True, anchor="w")
        log_scroll = ttk.Scrollbar(log_frame, orient="vertical", command=self.log_tree.yview)
        self.log_tree.configure(yscrollcommand=log_scroll.set)
        self.log_tree.grid(row=0, column=0, sticky="nsew")
        log_scroll.grid(row=0, column=1, sticky="ns")

        # --- Right column: sensitivity --------------------------------------
        sens_frame = ttk.LabelFrame(right, text="Sensitivity", padding=(8, 6))
        sens_frame.grid(row=0, column=0, sticky="ew")
        sens_frame.columnconfigure(1, weight=1)
        slider_rows = (
            ("cursor_speed", "Cursor speed"),
            ("smoothing", "Smoothing"),
            ("deadzone", "Cursor deadzone"),
            ("scroll_speed", "Scroll speed"),
        )
        for row, (key, label) in enumerate(slider_rows):
            ttk.Label(sens_frame, text=label).grid(row=row, column=0, sticky="w", pady=2, padx=(0, 6))
            spec = self.sens_specs[key]
            scale = ttk.Scale(
                sens_frame, from_=spec["from"], to=spec["to"], orient="horizontal",
                command=lambda raw, k=key: self._on_scale_changed(k, raw),
            )
            scale.grid(row=row, column=1, sticky="ew", pady=2, padx=(0, 6))
            self.sens_scales[key] = scale
            ttk.Label(sens_frame, textvariable=self.sens_value_vars[key], style="Value.TLabel", width=7, anchor="e").grid(
                row=row, column=2, sticky="e", pady=2,
            )
        ttk.Button(sens_frame, text="Reset Sensitivities", command=self._reset_sensitivities).grid(
            row=len(slider_rows), column=0, columnspan=3, sticky="e", pady=(6, 0),
        )

        # --- Right column: active bindings ----------------------------------
        guide_frame = ttk.LabelFrame(right, text="Active Bindings", padding=(8, 6))
        guide_frame.grid(row=1, column=0, sticky="nsew", pady=(8, 0))
        guide_frame.columnconfigure(0, weight=1)
        guide_frame.rowconfigure(0, weight=1)
        self.guide_tree = ttk.Treeview(
            guide_frame, columns=("gesture", "action"), show="headings",
            height=5, selectmode="none",
        )
        self.guide_tree.heading("gesture", text="Gesture", anchor="w")
        self.guide_tree.heading("action", text="Action", anchor="w")
        self.guide_tree.column("gesture", width=112, minwidth=92, stretch=True, anchor="w")
        self.guide_tree.column("action", width=158, minwidth=110, stretch=True, anchor="w")
        guide_scroll = ttk.Scrollbar(guide_frame, orient="vertical", command=self.guide_tree.yview)
        self.guide_tree.configure(yscrollcommand=guide_scroll.set)
        self.guide_tree.grid(row=0, column=0, sticky="nsew")
        guide_scroll.grid(row=0, column=1, sticky="ns")
        ttk.Button(guide_frame, text="Edit Bindings…", command=self._open_settings).grid(
            row=1, column=0, columnspan=2, sticky="e", pady=(6, 0),
        )

        # --- Right column: quick help ---------------------------------------
        help_frame = ttk.LabelFrame(right, text="Quick Help", padding=(8, 6))
        help_frame.grid(row=2, column=0, sticky="ew", pady=(8, 0))
        ttk.Label(
            help_frame, textvariable=self.help_var, justify="left", wraplength=320,
        ).pack(anchor="w")

    def _on_preview_click(self, _event=None) -> None:
        sn = self._last_snapshot
        if sn and sn.get("state") == "error":
            self.engine.request_retry_camera()

    # ------------------------------------------------------------------
    # Sensitivity controls
    # ------------------------------------------------------------------

    def _sync_sensitivity_controls(self) -> None:
        self._sens_guard = True
        try:
            for key in SENS_KEYS:
                value = float(self.cfg["sensitivity"][key])
                spec = self.sens_specs[key]
                self.sens_scales[key].set(value)
                self.sens_value_vars[key].set(spec["fmt"](value))
        finally:
            self._sens_guard = False

    def _on_scale_changed(self, key: str, raw_value: str) -> None:
        if self._sens_guard:
            return
        spec = self.sens_specs[key]
        try:
            raw = float(raw_value)
        except (TypeError, ValueError):
            return
        steps = round((raw - spec["from"]) / spec["step"])
        value = spec["from"] + steps * spec["step"]
        value = round(min(spec["to"], max(spec["from"], value)), spec["decimals"])
        self._sens_guard = True
        try:
            self.sens_scales[key].set(value)
            self.sens_value_vars[key].set(spec["fmt"](value))
        finally:
            self._sens_guard = False
        if abs(float(self.cfg["sensitivity"][key]) - value) < 1e-12:
            return
        self.cfg["sensitivity"][key] = value
        self._sync_engine(reset_tracking=False)
        self._schedule_save()

    def _reset_sensitivities(self) -> None:
        self.cfg["sensitivity"] = copy.deepcopy(engine.default_config()["sensitivity"])
        self._sync_sensitivity_controls()
        self._sync_engine(reset_tracking=False)
        self._schedule_save()

    # ------------------------------------------------------------------
    # Settings tab: gesture list
    # ------------------------------------------------------------------

    def _build_settings_tab(self) -> None:
        tab = self.settings_tab
        tab.columnconfigure(0, weight=0, minsize=282)
        tab.columnconfigure(1, weight=1, minsize=350)
        tab.columnconfigure(2, weight=0, minsize=246)
        tab.rowconfigure(1, weight=1)

        intro = ttk.Frame(tab)
        intro.grid(row=0, column=0, columnspan=3, sticky="ew", pady=(0, 8))
        intro_left = ttk.Frame(intro)
        intro_left.pack(side="left", fill="x", expand=True)
        ttk.Label(intro_left, text="Gesture Settings", style="Heading.TLabel").pack(anchor="w")
        ttk.Label(
            intro_left,
            text="Select a gesture, bind it to a mouse action, keyboard shortcut or macro, then save.",
            style="Small.TLabel",
        ).pack(anchor="w")
        intro_buttons = ttk.Frame(intro)
        intro_buttons.pack(side="right", anchor="e")
        ttk.Button(intro_buttons, text="Restore Defaults", command=self._restore_defaults).pack(side="right")
        ttk.Button(intro_buttons, text="Preferences…", command=self._open_preferences).pack(side="right", padx=(0, 6))

        # --- Left: gesture list ---------------------------------------------
        list_frame = ttk.LabelFrame(tab, text="Available Gestures", padding=(8, 6))
        list_frame.grid(row=1, column=0, sticky="nsew", padx=(0, 8))
        list_frame.columnconfigure(0, weight=1)
        list_frame.rowconfigure(0, weight=1)
        self.gesture_tree = ttk.Treeview(
            list_frame, columns=("gesture", "binding"), show="headings",
            selectmode="browse", height=10,
        )
        self.gesture_tree.heading("gesture", text="Gesture", anchor="w")
        self.gesture_tree.heading("binding", text="Binding", anchor="w")
        self.gesture_tree.column("gesture", width=104, minwidth=90, stretch=True, anchor="w")
        self.gesture_tree.column("binding", width=150, minwidth=110, stretch=True, anchor="w")
        self.gesture_tree.grid(row=0, column=0, sticky="nsew")
        self.gesture_tree.bind("<<TreeviewSelect>>", self._on_gesture_tree_select)
        ttk.Label(
            list_frame,
            text="The binding column shows saved bindings. Unsaved edits are marked in the editor.",
            style="Small.TLabel", wraplength=258, justify="left",
        ).grid(row=1, column=0, sticky="w", pady=(6, 0))

        # --- Middle: binding editor -----------------------------------------
        self.editor_frame = ttk.LabelFrame(tab, text="Binding", padding=(10, 8))
        self.editor_frame.grid(row=1, column=1, sticky="nsew", padx=(0, 8))
        self.editor_frame.columnconfigure(0, weight=1)
        self.editor_frame.rowconfigure(0, weight=1)
        self.editor_body = ttk.Frame(self.editor_frame)
        self.editor_body.grid(row=0, column=0, sticky="nsew")
        self.editor_body.columnconfigure(0, weight=1)

        # --- Right: tuning ---------------------------------------------------
        tuning_frame = ttk.LabelFrame(tab, text="Gesture Tuning", padding=(10, 8))
        tuning_frame.grid(row=1, column=2, sticky="nsew")
        self._build_tuning_panel(tuning_frame)

    def _refresh_gesture_tree(self) -> None:
        self._suspend_select = True
        try:
            for item in self.gesture_tree.get_children():
                self.gesture_tree.delete(item)
            for gid in engine.GESTURE_ORDER:
                if gid == "wrist":
                    summary = "Move cursor"
                else:
                    summary = engine.binding_summary(self.cfg["bindings"].get(gid))
                self.gesture_tree.insert(
                    "", "end", iid=gid,
                    values=(engine.GESTURE_INFO[gid]["name"], summary),
                )
            if self.gesture_tree.exists(self.selected_gesture):
                self.gesture_tree.selection_set(self.selected_gesture)
                self.gesture_tree.focus(self.selected_gesture)
                self.gesture_tree.see(self.selected_gesture)
        finally:
            self._suspend_select = False

    def _refresh_guide(self) -> None:
        for item in self.guide_tree.get_children():
            self.guide_tree.delete(item)
        for gid in engine.GESTURE_ORDER[:-1]:
            binding = self.cfg["bindings"].get(gid)
            if binding and binding.get("type") != "none":
                self.guide_tree.insert(
                    "", "end",
                    values=(engine.GESTURE_INFO[gid]["name"], engine.binding_summary(binding)),
                )

    def _on_gesture_tree_select(self, _event=None) -> None:
        if self._suspend_select:
            return
        selection = self.gesture_tree.selection()
        if not selection:
            return
        gid = selection[0]
        if gid == self.selected_gesture:
            return
        if self.dirty:
            current_name = engine.GESTURE_INFO[self.selected_gesture]["name"]
            discard = messagebox.askyesno(
                "Discard unsaved changes?",
                f"Discard your unsaved changes to “{current_name}”?",
                parent=self.root,
            )
            if not discard:
                self._select_gesture_row(self.selected_gesture)
                return
        self.selected_gesture = gid
        self._load_draft(gid)

    def _select_gesture_row(self, gid: str) -> None:
        self._suspend_select = True
        try:
            if self.gesture_tree.exists(gid):
                self.gesture_tree.selection_set(gid)
                self.gesture_tree.focus(gid)
                self.gesture_tree.see(gid)
        finally:
            self._suspend_select = False

    def _open_settings(self) -> None:
        self.notebook.select(self.settings_tab)

    def _update_trigger_info(self) -> None:
        if self.trigger_var is None:
            return
        gid = self.selected_gesture
        tracking = self.cfg["tracking"]
        if gid in engine.PINCH_GESTURES:
            frames = int(tracking["confirm_frames"])
            word = "frame" if frames == 1 else "frames"
            self.trigger_var.set(
                f"Pinch gesture · confirms after {frames} {word} · action ends when you release the pinch."
            )
        elif gid in engine.POSE_GESTURES:
            hold = float((self.cfg["bindings"].get(gid) or {}).get("hold", engine.DEFAULT_HOLD[gid]))
            self.trigger_var.set(
                f"Pose gesture · hold {hold:.2f} s to trigger · fires once per hold; open your hand to reset."
            )
        elif gid == "wrist":
            self.trigger_var.set("Core pointer control · always active while tracking.")
        else:
            self.trigger_var.set("")

    # ------------------------------------------------------------------
    # Settings tab: binding editor
    # ------------------------------------------------------------------

    def _load_draft(self, gid: str) -> None:
        self._loading_draft = True
        try:
            self.selected_gesture = gid
            if gid == "wrist":
                self.draft = {}
                self.dirty = False
                self._build_editor()
                return
            binding = self.cfg["bindings"].get(gid) or engine.default_binding(gid)
            kind = binding.get("type", "none")
            hold = float(binding.get("hold", engine.DEFAULT_HOLD.get(gid, 0.0)))
            self.draft = {
                "type": kind,
                "action": binding.get("action", "left_click"),
                "keys_text": engine.format_hotkey(binding.get("keys", [])) if kind == "hotkey" else "",
                "macro_text": engine.format_macro(binding.get("steps", [])) if kind == "macro" else "",
                "hold_text": f"{hold:.2f}",
            }
            self.action_type_var.set(kind)
            self.shortcut_var.set(self.draft["keys_text"])
            self.hold_var.set(self.draft["hold_text"])
            self.mouse_action_var.set(engine.MOUSE_ACTION_LABELS.get(self.draft["action"], engine.MOUSE_ACTIONS[0][1]))
            self.error_var.set("")
            self.dirty = False
        finally:
            self._loading_draft = False
        self._build_editor()

    def _build_editor(self) -> None:
        for child in self.editor_body.winfo_children():
            child.destroy()
        self.macro_text = None
        self.save_button = None
        self.trigger_var = None
        body = self.editor_body
        gid = self.selected_gesture
        info = engine.GESTURE_INFO[gid]

        if gid == "wrist":
            ttk.Label(body, text=info["name"], style="Heading.TLabel").pack(anchor="w")
            ttk.Label(body, text=info["description"], wraplength=330, justify="left").pack(anchor="w", pady=(4, 8))
            ttk.Separator(body).pack(fill="x", pady=(0, 10))
            message = (
                "Wrist movement is the pointer itself, so it stays fixed to “Move cursor”. "
                "It cannot run a keyboard macro because it is continuous.\n\n"
                "Tune its speed, smoothing and deadzone on the Control tab, or adjust cursor "
                "acceleration and other options in Preferences."
            )
            ttk.Label(body, text=message, wraplength=330, justify="left").pack(anchor="w")
            ttk.Button(body, text="Open Preferences…", command=self._open_preferences).pack(anchor="w", pady=(12, 0))
            return

        title_row = ttk.Frame(body)
        title_row.pack(fill="x")
        ttk.Label(title_row, text=info["name"], style="Heading.TLabel").pack(side="left")
        ttk.Label(title_row, text=info["type"], style="Small.TLabel").pack(side="right", pady=(6, 0))
        ttk.Label(body, text=info["description"], wraplength=335, justify="left").pack(anchor="w", pady=(4, 6))

        self.trigger_var = tk.StringVar(master=self.root, value="")
        ttk.Label(body, textvariable=self.trigger_var, style="Small.TLabel", wraplength=335, justify="left").pack(anchor="w")
        self._update_trigger_info()

        ttk.Separator(body).pack(fill="x", pady=(8, 8))
        ttk.Label(body, text="Action", style="Section.TLabel").pack(anchor="w")

        radio_frame = ttk.Frame(body)
        radio_frame.pack(fill="x", pady=(4, 2))
        radio_frame.columnconfigure(0, weight=1, uniform="radios")
        radio_frame.columnconfigure(1, weight=1, uniform="radios")
        for index, (key, label) in enumerate(engine.ACTION_TYPES):
            ttk.Radiobutton(
                radio_frame, text=label, value=key, variable=self.action_type_var,
                command=self._on_action_type_changed,
            ).grid(row=index // 2, column=index % 2, sticky="w", padx=(0, 4), pady=1)

        self.dynamic_frame = ttk.Frame(body)
        self.dynamic_frame.pack(fill="x", pady=(6, 0))
        self._build_dynamic_panel()

        hold_frame = ttk.Frame(body)
        hold_frame.pack(fill="x", pady=(10, 0))
        if gid in engine.POSE_GESTURES:
            hold_row = ttk.Frame(hold_frame)
            hold_row.pack(fill="x")
            ttk.Label(hold_row, text="Hold to trigger:").pack(side="left")
            self.hold_spin = ttk.Spinbox(
                hold_row, from_=0.20, to=1.50, increment=0.05,
                textvariable=self.hold_var, width=7, justify="right",
            )
            self.hold_spin.pack(side="left", padx=(6, 4))
            ttk.Label(hold_row, text="seconds").pack(side="left")
            ttk.Label(
                hold_frame,
                text="The pose must be held this long before its action fires. Open your hand to reset.",
                style="Small.TLabel", wraplength=335, justify="left",
            ).pack(anchor="w", pady=(2, 0))
        else:
            ttk.Label(
                hold_frame,
                text="Pinch actions start after the confirmation frames and finish when you release the pinch.",
                style="Small.TLabel", wraplength=335, justify="left",
            ).pack(anchor="w")

        bottom = ttk.Frame(body)
        bottom.pack(side="bottom", fill="x", pady=(10, 0))
        bottom.columnconfigure(0, weight=1)
        ttk.Label(bottom, textvariable=self.error_var, style="Error.TLabel", wraplength=330, justify="left").grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 2),
        )
        ttk.Label(bottom, textvariable=self.save_status_var, style="Small.TLabel").grid(
            row=1, column=0, sticky="w",
        )
        self.save_button = ttk.Button(bottom, text="Save Binding", command=self._save_binding, width=16)
        self.save_button.grid(row=1, column=1, sticky="e")
        self._update_save_controls()

    def _on_action_type_changed(self) -> None:
        if self._loading_draft:
            return
        self.draft["type"] = self.action_type_var.get()
        self._build_dynamic_panel()
        self._mark_dirty()

    def _build_dynamic_panel(self) -> None:
        for child in self.dynamic_frame.winfo_children():
            child.destroy()
        self.macro_text = None
        self.mouse_combo = None
        self.shortcut_entry = None
        kind = self.draft.get("type", "none")

        if kind == "none":
            ttk.Label(
                self.dynamic_frame,
                text="This gesture will still be detected in the preview, but it won't trigger anything.",
                wraplength=335, justify="left",
            ).pack(anchor="w", pady=(2, 0))

        elif kind == "mouse":
            row = ttk.Frame(self.dynamic_frame)
            row.pack(fill="x")
            ttk.Label(row, text="Mouse action:").pack(side="left", padx=(0, 6))
            self.mouse_combo = ttk.Combobox(
                row, state="readonly", width=24,
                values=[label for _key, label in engine.MOUSE_ACTIONS],
            )
            self.mouse_combo.set(engine.MOUSE_ACTION_LABELS.get(self.draft.get("action"), engine.MOUSE_ACTIONS[0][1]))
            self.mouse_combo.pack(side="left")
            self.mouse_combo.bind("<<ComboboxSelected>>", self._on_mouse_action_changed)
            ttk.Label(
                self.dynamic_frame,
                text="Clicks and drag hold the mouse button while the gesture is active. Double click fires once. Scroll follows vertical hand movement.",
                style="Small.TLabel", wraplength=335, justify="left",
            ).pack(anchor="w", pady=(4, 0))

        elif kind == "hotkey":
            ttk.Label(self.dynamic_frame, text="Keyboard shortcut:").pack(anchor="w")
            self.shortcut_entry = ttk.Entry(self.dynamic_frame, textvariable=self.shortcut_var)
            self.shortcut_entry.pack(fill="x", pady=(2, 3))
            ttk.Label(
                self.dynamic_frame,
                text="Join keys with +: ctrl+shift+s, win+h, alt+tab or a single key like enter. Press Save Binding to apply.",
                style="Small.TLabel", wraplength=335, justify="left",
            ).pack(anchor="w")

        elif kind == "macro":
            ttk.Label(self.dynamic_frame, text="Macro steps (one per line):").pack(anchor="w")
            text_frame = ttk.Frame(self.dynamic_frame)
            text_frame.pack(fill="x", pady=(2, 3))
            self.macro_text = tk.Text(
                text_frame, height=5, width=36, wrap="none", font=("Consolas", 9),
                relief="sunken", bd=1, undo=True,
            )
            self.macro_text.pack(side="left", fill="x", expand=True)
            self.macro_text.insert("1.0", self.draft.get("macro_text", ""))
            self.macro_text.edit_modified(False)
            self.macro_text.bind("<<Modified>>", self._on_macro_modified)
            ttk.Label(
                self.dynamic_frame,
                text="Each line is one step:  type: hello world  ·  wait: 0.5  ·  ctrl+c  ·  win+h  ·  enter\nBlank lines and lines starting with # are ignored.",
                style="Small.TLabel", wraplength=335, justify="left",
            ).pack(anchor="w")

    def _on_mouse_action_changed(self, _event=None) -> None:
        if self._loading_draft or self.mouse_combo is None:
            return
        label = self.mouse_combo.get()
        for key, text in engine.MOUSE_ACTIONS:
            if text == label:
                self.draft["action"] = key
                break
        self._mark_dirty()

    def _on_shortcut_changed(self, *_args) -> None:
        if self._loading_draft:
            return
        self.draft["keys_text"] = self.shortcut_var.get()
        self._mark_dirty()

    def _on_hold_changed(self, *_args) -> None:
        if self._loading_draft:
            return
        self.draft["hold_text"] = self.hold_var.get()
        self._mark_dirty()

    def _on_macro_modified(self, _event=None) -> None:
        if self._loading_draft or self.macro_text is None:
            return
        if self.macro_text.edit_modified():
            self.draft["macro_text"] = self.macro_text.get("1.0", "end-1c")
            self.macro_text.edit_modified(False)
            self._mark_dirty()

    def _mark_dirty(self) -> None:
        if self.selected_gesture == "wrist":
            return
        if not self.dirty:
            self.dirty = True
            self.error_var.set("")
            self._update_save_controls()
        elif self.save_button is not None and str(self.save_button["state"]) == "disabled":
            self._update_save_controls()

    def _update_save_controls(self) -> None:
        if self.save_button is None or self.selected_gesture == "wrist":
            return
        self.save_status_var.set("Unsaved changes" if self.dirty else "All changes saved")
        self.save_button.configure(state="normal" if self.dirty else "disabled")

    def _save_binding(self) -> None:
        gid = self.selected_gesture
        if gid == "wrist" or gid not in engine.BINDABLE_GESTURES:
            return
        kind = self.draft.get("type", "none")
        hold = 0.0
        try:
            if gid in engine.POSE_GESTURES:
                raw_hold = str(self.draft.get("hold_text", "")).strip().replace(",", ".")
                try:
                    hold = float(raw_hold)
                except ValueError as exc:
                    raise ValueError("Hold time must be a number from 0.20 to 1.50 seconds.") from exc
                if not (0.20 <= hold <= 1.50):
                    raise ValueError("Hold time must be between 0.20 and 1.50 seconds.")
                hold = round(hold, 2)

            if kind == "none":
                binding = {"type": "none", "hold": hold}
            elif kind == "mouse":
                action = self.draft.get("action")
                if action not in engine.MOUSE_ACTION_KEYS:
                    raise ValueError("Choose a mouse action from the list.")
                binding = {"type": "mouse", "action": action, "hold": hold}
            elif kind == "hotkey":
                keys = engine.parse_hotkey(self.draft.get("keys_text", ""))
                binding = {"type": "hotkey", "keys": keys, "hold": hold}
            elif kind == "macro":
                steps = engine.parse_macro(self.draft.get("macro_text", ""))
                binding = {"type": "macro", "steps": steps, "hold": hold}
            else:
                raise ValueError("Choose an action type.")
        except ValueError as exc:
            self.error_var.set(str(exc))
            return

        self.error_var.set("")
        self.cfg["bindings"][gid] = binding
        self._sync_engine(reset_tracking=True)
        self._flush_save(show_errors=True)
        self._refresh_gesture_tree()
        self._refresh_guide()
        self._update_help()
        self._load_draft(gid)

    # ------------------------------------------------------------------
    # Settings tab: tuning panel
    # ------------------------------------------------------------------

    def _build_tuning_panel(self, frame: ttk.LabelFrame) -> None:
        frame.columnconfigure(1, weight=1)
        ttk.Label(
            frame, text="Small recognition settings that apply immediately, even while tracking.",
            style="Small.TLabel", wraplength=214, justify="left",
        ).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 6))

        row = 1
        specs = (
            ("confirm_frames", "Confirmation frames", 1, 8, 1, "", 
             "How many frames a gesture must be seen before it fires. 1 = fastest, 3+ = steadier."),
            ("pinch_start", "Pinch threshold", 0.50, 0.95, 0.01, "",
             "Lower = fingertips must touch more closely before a pinch starts."),
            ("pinch_release", "Release threshold", 0.60, 1.40, 0.01, "",
             "Higher = a pinch stays active longer while the fingers separate."),
            ("scroll_deadzone", "Scroll deadzone", 0.000, 0.030, 0.001, "",
             "Ignore tiny hand movements while scrolling."),
            ("scroll_smoothing", "Scroll smoothing", 0, 90, 1, "%",
             "Higher = smoother, slower scrolling."),
            ("cursor_acceleration", "Cursor acceleration", 0, 100, 5, "",
             "How much faster cursor movement gets when your hand moves quickly."),
        )
        for key, label, low, high, increment, suffix, helper in specs:
            ttk.Label(frame, text=label).grid(row=row, column=0, sticky="w", pady=(3, 0))
            spin = ttk.Spinbox(
                frame, from_=low, to=high, increment=increment, width=6, justify="right",
                textvariable=self.tuning_vars[key], state="readonly",
                command=self._queue_tuning_change,
            )
            spin.bind("<MouseWheel>", lambda _e: self._queue_tuning_change())
            spin.grid(row=row, column=1, sticky="e", padx=(6, 2), pady=(3, 0))
            if suffix:
                ttk.Label(frame, text=suffix).grid(row=row, column=2, sticky="w", pady=(3, 0))
            else:
                ttk.Label(frame, text="").grid(row=row, column=2, sticky="w")
            row += 1
            if key in {"confirm_frames", "pinch_start", "pinch_release"}:
                ttk.Label(frame, text=helper, style="Small.TLabel", wraplength=214, justify="left").grid(
                    row=row, column=0, columnspan=3, sticky="w", pady=(0, 2),
                )
                row += 1

        ttk.Button(frame, text="Reset Tuning", command=self._reset_tuning).grid(
            row=row, column=0, columnspan=3, sticky="e", pady=(10, 0),
        )
        row += 1
        ttk.Label(
            frame,
            text="Tip: raise confirmation frames if gestures fire by accident; lower it for snappier clicks.",
            style="Small.TLabel", wraplength=214, justify="left",
        ).grid(row=row, column=0, columnspan=3, sticky="w", pady=(10, 0))

    def _sync_tuning_vars(self) -> None:
        self._updating_tuning = True
        try:
            tracking = self.cfg["tracking"]
            self.tuning_vars["confirm_frames"].set(str(int(tracking["confirm_frames"])))
            self.tuning_vars["pinch_start"].set(f"{float(tracking['pinch_start']):.2f}")
            self.tuning_vars["pinch_release"].set(f"{float(tracking['pinch_release']):.2f}")
            self.tuning_vars["scroll_deadzone"].set(f"{float(tracking['scroll_deadzone']):.3f}")
            self.tuning_vars["scroll_smoothing"].set(f"{float(tracking['scroll_smoothing']):.0f}")
            self.tuning_vars["cursor_acceleration"].set(f"{float(tracking['cursor_acceleration']):.0f}")
        finally:
            self._updating_tuning = False

    def _on_tuning_var_changed(self, *_args) -> None:
        if self._updating_tuning:
            return
        self._queue_tuning_change()

    def _queue_tuning_change(self) -> None:
        if self._updating_tuning:
            return
        if self._tuning_job is not None:
            try:
                self.root.after_cancel(self._tuning_job)
            except tk.TclError:
                pass
        self._tuning_job = self.root.after(30, self._apply_tuning_changes)

    def _apply_tuning_changes(self) -> None:
        self._tuning_job = None
        tracking = self.cfg["tracking"]
        old = {key: tracking[key] for key in self.tuning_vars}
        vars_ = self.tuning_vars

        def as_float(key: str, fallback: float) -> float:
            try:
                value = float(str(vars_[key].get()).strip())
            except (TypeError, ValueError):
                return fallback
            if value != value or value in (float("inf"), float("-inf")):
                return fallback
            return value

        new = dict(old)
        new["confirm_frames"] = int(engine.clamp(round(as_float("confirm_frames", old["confirm_frames"])), 1, 8))
        new["pinch_start"] = round(engine.clamp(as_float("pinch_start", old["pinch_start"]), 0.50, 0.95), 2)
        new["pinch_release"] = round(engine.clamp(as_float("pinch_release", old["pinch_release"]), 0.60, 1.40), 2)
        if new["pinch_release"] < new["pinch_start"] + 0.02:
            new["pinch_release"] = round(new["pinch_start"] + 0.02, 2)
            if new["pinch_release"] > 1.40:
                new["pinch_start"] = round(1.40 - 0.02, 2)
                new["pinch_release"] = 1.40
        new["scroll_deadzone"] = round(engine.clamp(as_float("scroll_deadzone", old["scroll_deadzone"]), 0.0, 0.030), 3)
        new["scroll_smoothing"] = round(engine.clamp(as_float("scroll_smoothing", old["scroll_smoothing"]), 0.0, 90.0), 1)
        new["cursor_acceleration"] = round(engine.clamp(as_float("cursor_acceleration", old["cursor_acceleration"]), 0.0, 100.0), 1)

        changed = new != old
        if changed:
            tracking.update(new)
        self._sync_tuning_vars()
        if changed:
            self._sync_engine(reset_tracking=True)
            self._schedule_save()
            self._update_trigger_info()

    def _reset_tuning(self) -> None:
        defaults = engine.default_config()["tracking"]
        for key in self.tuning_vars:
            self.cfg["tracking"][key] = defaults[key]
        self._sync_tuning_vars()
        self._sync_engine(reset_tracking=True)
        self._schedule_save()
        self._update_trigger_info()

    def _restore_defaults(self) -> None:
        if not messagebox.askyesno(
            "Restore defaults?",
            "Reset all gesture bindings, hold times and gesture tuning controls to their defaults?\n\n"
            "Sensitivity, camera and tracking preferences are kept.",
            parent=self.root,
        ):
            return
        defaults = engine.default_config()
        self.cfg["bindings"] = copy.deepcopy(defaults["bindings"])
        for key in self.tuning_vars:
            self.cfg["tracking"][key] = defaults["tracking"][key]
        self._sync_tuning_vars()
        self._sync_engine(reset_tracking=True)
        self._flush_save(show_errors=True)
        self._refresh_gesture_tree()
        self._refresh_guide()
        self._update_help()
        self._load_draft(self.selected_gesture)

    # ------------------------------------------------------------------
    # Quick help
    # ------------------------------------------------------------------

    def _update_help(self) -> None:
        tracking = self.cfg["tracking"]
        bindings = self.cfg["bindings"]
        hand = tracking["control_hand"].lower()
        fist = bindings.get("fist") or engine.default_binding("fist")
        fist_hold = float(fist.get("hold", 0.65)) if "hold" in fist else 0.0
        lines = [
            "1. Press Start Tracking.",
            f"2. Hold your {hand} hand in view, palm toward the camera.",
            "3. Move your wrist to steer the pointer.",
            f"   Index pinch: {engine.binding_summary(bindings.get('index_pinch'))}  ·  Middle pinch: {engine.binding_summary(bindings.get('middle_pinch'))}",
            f"   Ring pinch: {engine.binding_summary(bindings.get('ring_pinch'))}  ·  Pinky pinch: {engine.binding_summary(bindings.get('pinky_pinch'))}",
            f"4. Fist hold ({fist_hold:.2f} s): {engine.binding_summary(fist)}",
            "Rebind these or add shortcuts and macros in Gesture Settings.",
        ]
        self.help_var.set("\n".join(lines))

    # ------------------------------------------------------------------
    # Preferences dialog
    # ------------------------------------------------------------------

    def _open_preferences(self) -> None:
        if self._prefs_window is not None and self._prefs_window.winfo_exists():
            self._prefs_window.lift()
            self._prefs_window.focus_force()
            return
        tracking = self.cfg["tracking"]
        win = tk.Toplevel(self.root)
        win.title("Preferences")
        win.transient(self.root)
        win.resizable(False, False)
        self._prefs_window = win

        camera_var = tk.StringVar(master=win, value=str(tracking["camera_index"]))
        hand_var = tk.StringVar(master=win, value=tracking["control_hand"])
        confidence_var = tk.DoubleVar(master=win, value=float(tracking["detection_confidence"]))
        confidence_label_var = tk.StringVar(master=win, value=f"{float(tracking['detection_confidence']):.2f}")
        snap_var = tk.BooleanVar(master=win, value=bool(tracking["snap_to_buttons"]))
        skeleton_var = tk.BooleanVar(master=win, value=bool(tracking["show_skeleton"]))
        auto_var = tk.BooleanVar(master=win, value=bool(tracking["auto_start"]))

        frame = ttk.Frame(win, padding=14)
        frame.pack(fill="both", expand=True)

        camera_frame = ttk.LabelFrame(frame, text="Camera & hand", padding=(10, 8))
        camera_frame.pack(fill="x")
        camera_frame.columnconfigure(1, weight=1)
        ttk.Label(camera_frame, text="Camera index:").grid(row=0, column=0, sticky="w", pady=3)
        ttk.Combobox(
            camera_frame, textvariable=camera_var, state="readonly", width=7,
            values=[str(index) for index in range(5)],
        ).grid(row=0, column=1, sticky="w", padx=(8, 0), pady=3)
        ttk.Label(camera_frame, text="Control hand:").grid(row=1, column=0, sticky="w", pady=3)
        ttk.Combobox(
            camera_frame, textvariable=hand_var, state="readonly", width=7,
            values=["Left", "Right"],
        ).grid(row=1, column=1, sticky="w", padx=(8, 0), pady=3)
        ttk.Label(
            camera_frame,
            text="Use the hand you raise to control the pointer. The other hand is ignored.",
            style="Small.TLabel", wraplength=390, justify="left",
        ).grid(row=2, column=0, columnspan=2, sticky="w", pady=(4, 0))

        tracking_frame = ttk.LabelFrame(frame, text="Tracking & pointer", padding=(10, 8))
        tracking_frame.pack(fill="x", pady=(10, 0))
        tracking_frame.columnconfigure(1, weight=1)
        ttk.Label(tracking_frame, text="Detection confidence:").grid(row=0, column=0, sticky="w", pady=2)
        conf_scale = ttk.Scale(
            tracking_frame, from_=0.50, to=0.98, orient="horizontal", variable=confidence_var,
            command=lambda raw: confidence_label_var.set(f"{float(raw):.2f}"),
        )
        conf_scale.grid(row=0, column=1, sticky="ew", padx=(8, 6), pady=2)
        ttk.Label(tracking_frame, textvariable=confidence_label_var, style="Value.TLabel", width=4).grid(
            row=0, column=2, sticky="e", pady=2,
        )
        ttk.Label(
            tracking_frame,
            text="Higher values reject false detections but may miss a fast-moving hand.",
            style="Small.TLabel", wraplength=390, justify="left",
        ).grid(row=1, column=0, columnspan=3, sticky="w", pady=(0, 4))
        ttk.Checkbutton(
            tracking_frame, text="Snap pointer to accessible buttons and controls (Windows UI Automation)",
            variable=snap_var,
        ).grid(row=2, column=0, columnspan=3, sticky="w", pady=2)
        ttk.Checkbutton(
            tracking_frame, text="Show hand skeleton in the camera preview",
            variable=skeleton_var,
        ).grid(row=3, column=0, columnspan=3, sticky="w", pady=2)
        ttk.Checkbutton(
            tracking_frame, text="Start tracking automatically when AirMouse opens",
            variable=auto_var,
        ).grid(row=4, column=0, columnspan=3, sticky="w", pady=2)
        ttk.Label(
            tracking_frame,
            text="Snapping gently centers the pointer on compact buttons and controls. Auto-start takes effect next launch.",
            style="Small.TLabel", wraplength=390, justify="left",
        ).grid(row=5, column=0, columnspan=3, sticky="w", pady=(3, 0))

        about_frame = ttk.LabelFrame(frame, text="About", padding=(10, 8))
        about_frame.pack(fill="x", pady=(10, 0))
        ttk.Label(
            about_frame,
            text=f"Hand tracking engine: {engine.mediapipe_status_text()}.",
            style="Small.TLabel", wraplength=390, justify="left",
        ).pack(anchor="w")
        ttk.Label(
            about_frame,
            text="AirMouse uses the current MediaPipe Tasks API on MediaPipe 1.x and falls back automatically on MediaPipe 0.10.x.",
            style="Small.TLabel", wraplength=390, justify="left",
        ).pack(anchor="w", pady=(2, 0))

        buttons = ttk.Frame(frame)
        buttons.pack(fill="x", pady=(12, 0))
        ttk.Button(buttons, text="Cancel", command=win.destroy).pack(side="right")
        ttk.Button(buttons, text="OK", command=lambda: self._apply_preferences(
            win, camera_var, hand_var, confidence_var, snap_var, skeleton_var, auto_var,
        )).pack(side="right", padx=(0, 6))

        win.protocol("WM_DELETE_WINDOW", win.destroy)
        win.bind("<Escape>", lambda _e: win.destroy())
        win.update_idletasks()
        width = max(win.winfo_reqwidth(), 440)
        height = win.winfo_reqheight()
        x = self.root.winfo_rootx() + (WINDOW_W - width) // 2
        y = self.root.winfo_rooty() + (WINDOW_H - height) // 2
        win.geometry(f"+{max(0, x)}+{max(0, y)}")
        try:
            win.grab_set()
        except tk.TclError:
            pass

    def _apply_preferences(self, win, camera_var, hand_var, confidence_var, snap_var, skeleton_var, auto_var) -> None:
        tracking = self.cfg["tracking"]
        result = engine.sanitize_config({
            **self.cfg,
            "tracking": {
                **tracking,
                "camera_index": camera_var.get(),
                "control_hand": hand_var.get(),
                "detection_confidence": round(float(confidence_var.get()), 2),
                "snap_to_buttons": bool(snap_var.get()),
                "show_skeleton": bool(skeleton_var.get()),
                "auto_start": bool(auto_var.get()),
            },
        })
        self.cfg["tracking"] = result["tracking"]
        # Other sections are already valid, but keep them in sync with the sanitizer.
        self.cfg["sensitivity"] = result["sensitivity"]
        self.cfg["bindings"] = result["bindings"]
        self._sync_engine(reset_tracking=False)
        self._flush_save(show_errors=True)
        self._update_help()
        try:
            win.destroy()
        except tk.TclError:
            pass
        self.root.after(30, lambda: self._poll_once())

    # ------------------------------------------------------------------
    # Start / stop and live updates
    # ------------------------------------------------------------------

    def _on_start_clicked(self) -> None:
        sn = self.engine.snapshot()
        state = sn.get("state")
        if state == "running":
            self.engine.request_stop()
        elif state != "starting":
            self.engine.request_start()
        self.root.after(20, self._poll_once)

    def _auto_start_if_enabled(self) -> None:
        self._auto_start_job = None
        if self._closing:
            return
        sn = self.engine.snapshot()
        if sn.get("state") == "stopped":
            self.engine.request_start()

    def _sync_engine(self, reset_tracking: bool = False) -> None:
        self.engine.update_config(self.cfg, reset_tracking=reset_tracking)

    def _schedule_save(self) -> None:
        if self._save_job is not None:
            try:
                self.root.after_cancel(self._save_job)
            except tk.TclError:
                pass
        self._save_job = self.root.after(350, lambda: self._flush_save(show_errors=True))

    def _flush_save(self, show_errors: bool = False) -> None:
        if self._save_job is not None:
            try:
                self.root.after_cancel(self._save_job)
            except tk.TclError:
                pass
            self._save_job = None
        try:
            engine.save_config(self.cfg, self.config_path)
            self._save_error_shown = False
        except OSError as exc:
            if show_errors and not self._save_error_shown:
                self._save_error_shown = True
                messagebox.showerror(
                    "Could not save settings",
                    f"AirMouse could not write its settings file:\n{self.config_path}\n\n{exc}",
                    parent=self.root,
                )

    def _poll(self) -> None:
        if self._closing:
            return
        try:
            self._poll_once()
        finally:
            if not self._closing:
                self.root.after(POLL_MS, self._poll)

    def _poll_once(self) -> None:
        if self._closing:
            return
        sn = self.engine.snapshot()
        self._last_snapshot = sn
        now = time.time()
        state = sn.get("state", "starting")
        hand = self.cfg["tracking"]["control_hand"]

        # --- Header status + Start/Stop button + hint ----------------------
        if state == "running":
            status_text = f"Status: Tracking · {sn.get('fps', 0):.0f} fps"
            self._set_button("Stop Tracking", "normal")
            if sn.get("control_present"):
                hint = "Tracking is live. Move your wrist to steer; pinch or pose to act."
            else:
                hint = f"Tracking is live. Show your {hand.lower()} hand in the camera."
        elif state == "starting":
            status_text = "Status: Starting…"
            self._set_button("Starting…", "disabled")
            hint = "Opening the camera and hand tracking. This can take a few seconds."
        elif state == "error":
            status_text = "Status: Camera unavailable"
            self._set_button("Retry Camera", "normal")
            hint = sn.get("camera_error") or "Camera unavailable. Check camera permissions or choose another camera."
        else:
            status_text = "Status: Idle"
            self._set_button("Start Tracking", "normal")
            hint = "Preview only. No mouse or keyboard actions are sent while stopped."
        self._set_var(self.status_var, status_text)
        self._set_var(self.start_hint_var, hint)

        # --- Preview info ---------------------------------------------------
        fps = float(sn.get("fps") or 0.0)
        if state == "running":
            where = "control hand detected" if sn.get("control_present") else f"waiting for {hand.lower()} hand"
            preview_text = f"Tracking live · {fps:.0f} fps · {where}"
        elif state == "stopped":
            visible = "hand visible" if sn.get("hands") else "no hand detected"
            preview_text = f"Preview only · {fps:.0f} fps · {visible} · press Start Tracking to control"
        elif state == "starting":
            preview_text = "Opening camera…"
        else:
            preview_text = "Camera unavailable — click the preview or press Retry Camera."
        self._set_var(self.preview_info_var, preview_text)

        # --- Preview frame + skeleton --------------------------------------
        if sn.get("seq") != self._preview_seq:
            self._update_preview(sn)
            self._preview_seq = sn.get("seq", -1)

        # --- Session summary ------------------------------------------------
        if state == "running":
            if not sn.get("control_present"):
                g_value, g_sub = "No hand", f"Show your {hand.lower()} hand"
            elif sn.get("gesture"):
                info = engine.GESTURE_INFO.get(sn["gesture"], {})
                g_value = info.get("name", sn["gesture"])
                progress = max(0.0, min(1.0, float(sn.get("gesture_progress") or 0.0)))
                g_state = sn.get("gesture_state")
                if g_state == "confirming":
                    g_sub = f"Confirming… {progress * 100:.0f}%"
                elif g_state == "holding":
                    g_sub = f"Holding… {progress * 100:.0f}%"
                else:
                    g_sub = "Active"
            else:
                g_value, g_sub = "Ready", "No gesture detected"

            if sn.get("last_action"):
                l_value = sn["last_action"]
                age = max(0.0, now - float(sn.get("last_action_time") or now))
                l_sub = "just now" if age < 1.2 else f"{int(age)} s ago"
            else:
                l_value, l_sub = "—", "No actions yet"
            started = sn.get("started_at")
            elapsed = max(0.0, now - float(started)) if started else 0.0
            s_value = self._format_duration(elapsed)
            count = int(sn.get("actions_count") or 0)
            s_sub = f"{count} action" + ("" if count == 1 else "s")
        else:
            g_value = "—"
            g_sub = "Camera unavailable" if state == "error" else ("Starting…" if state == "starting" else "Tracking is off")
            l_value, l_sub = "—", "—"
            s_value, s_sub = "00:00", "Not tracking"
        self._set_var(self.current_gesture_var, g_value)
        self._set_var(self.current_gesture_sub_var, g_sub)
        self._set_var(self.last_action_var, l_value)
        self._set_var(self.last_action_sub_var, l_sub)
        self._set_var(self.session_var, s_value)
        self._set_var(self.session_sub_var, s_sub)

        self._update_action_log(sn)
        self._prev_state = state

    def _set_button(self, text: str, state: str) -> None:
        if str(self.start_button.cget("text")) != text:
            self.start_button.configure(text=text)
        if str(self.start_button.cget("state")) != state:
            self.start_button.configure(state=state)

    @staticmethod
    def _set_var(var: tk.StringVar, value: str) -> None:
        if var.get() != value:
            var.set(value)

    @staticmethod
    def _format_duration(seconds: float) -> str:
        total = int(max(0, seconds))
        hours, rem = divmod(total, 3600)
        minutes, secs = divmod(rem, 60)
        if hours:
            return f"{hours}:{minutes:02d}:{secs:02d}"
        return f"{minutes:02d}:{secs:02d}"

    def _update_preview(self, sn: dict) -> None:
        canvas = self.preview_canvas
        canvas.delete("skeleton")
        frame = sn.get("frame")
        if frame is None or not sn.get("camera_open"):
            self._photo = None
            canvas.itemconfigure(self._preview_img_item, image="")
            error = sn.get("camera_error")
            if error:
                text = f"{error}\n\nClick here to retry."
            elif sn.get("state") == "starting":
                text = "Starting camera…\n\nAllow camera access if Windows asks."
            else:
                text = "No camera frame."
            canvas.itemconfigure(self._preview_placeholder_item, text=text, state="normal")
            return

        try:
            image = Image.fromarray(frame, mode="RGB")
            photo = ImageTk.PhotoImage(image=image, master=self.root)
        except Exception:
            return
        self._photo = photo
        fw = int(sn.get("frame_w") or frame.shape[1])
        fh = int(sn.get("frame_h") or frame.shape[0])
        offset_x = (PREVIEW_W - fw) // 2
        offset_y = (PREVIEW_H - fh) // 2
        canvas.itemconfigure(self._preview_img_item, image=photo, state="normal")
        canvas.coords(self._preview_img_item, offset_x, offset_y)
        canvas.itemconfigure(self._preview_placeholder_item, state="hidden")

        hands = sn.get("hands") or []
        if not hands or not self.cfg["tracking"].get("show_skeleton"):
            return
        # Draw the non-control hand first so the active hand stays on top.
        ordered = sorted(hands, key=lambda hand: bool(hand.get("control")))
        for hand in ordered:
            is_control = bool(hand.get("control"))
            color = "#ADFF2F" if is_control else "#4DA6FF"
            points = [
                (offset_x + float(px) * fw, offset_y + float(py) * fh)
                for px, py in hand.get("points", [])
            ]
            if len(points) < 21:
                continue
            for start, end in engine.HAND_CONNECTIONS:
                x1, y1 = points[start]
                x2, y2 = points[end]
                canvas.create_line(x1, y1, x2, y2, fill=color, width=2, capstyle="round", tags="skeleton")
            radius = 3.0 if is_control else 2.5
            for x, y in points:
                canvas.create_oval(
                    x - radius, y - radius, x + radius, y + radius,
                    fill=color, outline="black", tags="skeleton",
                )

    def _update_action_log(self, sn: dict) -> None:
        state = sn.get("state")
        if state == "running" and self._prev_state != "running":
            self._action_log.clear()
            self._prev_action_time = None
            for item in self.log_tree.get_children():
                self.log_tree.delete(item)
        if state == "running" and sn.get("last_action_time") is not None:
            action_time = float(sn["last_action_time"])
            if self._prev_action_time != action_time:
                self._prev_action_time = action_time
                stamp = time.strftime("%H:%M:%S", time.localtime(action_time))
                action = sn.get("last_action") or ""
                if not self._action_log or self._action_log[0][1] != action or self._action_log[0][0] != stamp:
                    self._action_log.appendleft((stamp, action))
                    self.log_tree.insert("", 0, values=(stamp, action))
                    while len(self.log_tree.get_children()) > 20:
                        last = self.log_tree.get_children()[-1]
                        self.log_tree.delete(last)

    # ------------------------------------------------------------------
    # Closing
    # ------------------------------------------------------------------

    def _on_close(self) -> None:
        if self.dirty and self.selected_gesture != "wrist":
            name = engine.GESTURE_INFO[self.selected_gesture]["name"]
            if not messagebox.askyesno(
                "Unsaved changes",
                f"Discard your unsaved changes to “{name}” and quit AirMouse?",
                parent=self.root,
            ):
                return
        self._closing = True
        for job in (self._auto_start_job, self._save_job, self._tuning_job):
            if job is not None:
                try:
                    self.root.after_cancel(job)
                except tk.TclError:
                    pass
        self._save_job = None
        self._flush_save(show_errors=False)
        try:
            self.engine.shutdown()
        finally:
            try:
                self.root.destroy()
            except tk.TclError:
                pass


def _install_error_hook(root: tk.Tk) -> None:
    def report_exception(exc_type, exc_value, exc_tb):
        text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        try:
            log_path = Path(engine.config_path()).parent / "last_error.log"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log_path.write_text(text, encoding="utf-8")
        except Exception:
            pass
        try:
            messagebox.showerror("AirMouse error", f"Something went wrong:\n\n{exc_value}\n\nDetails were saved to last_error.log.")
        except Exception:
            pass

    root.report_callback_exception = report_exception


def run_self_test() -> int:
    """Non-interactive health check used by build.ps1 to verify the frozen exe."""
    import os
    import tempfile

    log_path = Path(
        os.environ.get("AIRMOUSE_SELFTEST_LOG")
        or (Path(tempfile.gettempdir()) / "AirMouse-selftest.log")
    )
    lines = [f"frozen: {bool(getattr(sys, 'frozen', False))}", f"executable: {sys.executable}"]
    ok = True
    root = None
    try:
        import numpy as np

        root = tk.Tk()
        root.withdraw()
        root.update_idletasks()
        lines.append(f"tk: {root.tk.call('info', 'patchlevel')}")
        from PIL import Image, ImageTk
        import PIL

        preview = Image.fromarray(np.zeros((36, 64, 3), dtype=np.uint8), mode="RGB")
        photo = ImageTk.PhotoImage(preview, master=root)
        lines.append(f"pillow: {PIL.__version__} (ImageTk {photo.width()}x{photo.height()})")
        root.destroy()
        root = None

        lines.append(f"mediapipe: {engine.mediapipe_status_text()}")
        model = engine.ensure_hand_model()
        lines.append(f"model: {model} ({model.stat().st_size} bytes)")
        backend = engine.create_hand_backend(0.5)
        try:
            detections = backend.process(np.zeros((240, 320, 3), dtype=np.uint8), 1000)
            lines.append(f"hand_backend: {engine.active_hand_api()} ok ({len(detections)} detections on blank frame)")
        finally:
            backend.close()

        import cv2

        lines.append(f"opencv: {cv2.__version__}")

        import pyautogui

        screen = pyautogui.size()
        position = pyautogui.position()
        lines.append(f"pyautogui: {screen.width}x{screen.height}, pointer {position.x},{position.y}")

        import threading

        snap_result = {}

        def _snap_check() -> None:
            # The app imports pywinauto inside its tracking worker thread;
            # verify the same path here so COM thread state matches.
            try:
                from pywinauto import Desktop

                element = Desktop(backend="uia").from_point(int(position.x), int(position.y))
                snap_result["info"] = f"pywinauto: ok ({element.element_info.control_type})"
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
        if root is not None:
            try:
                root.destroy()
            except Exception:
                pass
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        except Exception:
            pass
    return 0 if ok else 1


def main() -> int:
    if "--self-test" in sys.argv:
        return run_self_test()
    # Set DPI awareness before Tk creates any window so the fixed 960x720
    # layout, preview frames and PyAutoGUI coordinates use physical pixels.
    try:
        import ctypes

        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        print(f"AirMouse could not start its window: {exc}", file=sys.stderr)
        return 1
    _install_error_hook(root)
    app = None
    try:
        app = AirMouseApp(root)
        root.mainloop()
    except Exception as exc:
        traceback.print_exc()
        try:
            messagebox.showerror("AirMouse could not start", f"{exc}\n\nSee the console for details.")
        except Exception:
            pass
        if app is not None:
            try:
                app.engine.shutdown(timeout=1.0)
            except Exception:
                pass
        try:
            root.destroy()
        except Exception:
            pass
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
