# AirMouse v1.2.0 — Stable Clicking, Scrolling & New Interface

![AirMouse desktop app](docs/airmouse-screenshot.png)

## Highlights

- **Clicks land where you aimed** — the pointer freezes while a pinch is being
  confirmed, and movement is damped while a pinch is held (so left-click pinch
  can still drag). The cursor output thread is now synchronized with button
  presses so a stale pointer move can never land after a click starts.
- **Release buffer for pinches/scroll** — pinches stay active through brief
  fingertip dropouts (configurable in **Gesture Tuning → Release buffer**,
  default 0.18 s). Scrolling no longer drops out and unfreezes the cursor on a
  momentary ring-finger separation.
- **Locked pinch identity** — an active pinch can't switch to a different finger
  mid-gesture, and the closest fingertip to the thumb wins when starting a new
  pinch.
- **Pose/fist cursor pause** — as soon as a pose like a closed fist is
  recognized, the pointer stops moving; the mapped action (e.g. `Win+H`
  dictation) still fires after the configured hold time. Releasing the pose
  re-anchors the wrist without a jump.
- **Simpler mouse actions** — removed the separate **Drag (hold left button)**
  action. Left click already holds the button while pinching, so pinch-and-move
  drags. Old configs with `drag` are migrated automatically to `left_click`.
- **Touchscreen-style scrolling** — scroll gestures now drag a smoothed scroll
  position (tremor deadzone, low-pass smoothing and a 144 Hz spring output)
  instead of stepping once per camera frame. Releasing a scroll pinch flings it
  with friction controlled by the new **Scroll momentum** slider; starting any
  mouse click catches the fling immediately, just like touching a scrolling
  screen.
- **New HTML/CSS/JS interface** — replaced the Tkinter window with a
  pyportui/pywebview host serving separate `ui/index.html`, `ui/styles.css` and
  `ui/app.js` files. The flat, restrained desktop layout uses neutral dark
  surfaces with a single muted blue accent: sidebar navigation, live camera
  preview, metrics strip, recent action log, sensitivity sliders, a binding
  editor with confirm dialogs/toasts, Gesture Settings for bindings and
  tuning, and a dedicated Preferences page. All gesture tracking, macros,
  hotkey parsing and config validation remain in Python; JavaScript only
  renders the GUI.

# AirMouse v1.1.0 — Smooth Low-FPS Cursor Tracking

## Highlights

- **Buttery-smooth pointer motion at low camera FPS** — the cursor is now driven by a dedicated high-rate output thread (~144 Hz target, ~120 Hz on Windows) using a critically damped spring with velocity feed-forward instead of moving the pointer once per camera frame.
- **Adaptive wrist filtering that keeps paths straight** — wrist landmarks pass through a time-aware 2D One Euro filter. It suppresses jitter when the hand is still and opens up quickly during real movement, without the curved paths or sluggishness of plain lerp/EMA smoothing.
- **FPS-independent cursor acceleration** — acceleration is based on elapsed time and smoothed velocity, so cursor behaviour stays consistent at 10, 20, or 30 FPS.
- **Improved deadzone handling** — replaced per-frame delta zeroing (which silently dropped slow movement) with sleep/wake hysteresis. Tiny jitter while resting leaves the cursor still, while deliberate slow movement is tracked accurately.
- **More robust against landmark imperfections** — short mis-detection bursts (1–2 frames) are ignored, and persistent jumps are limited to a physically reachable wrist speed.
- **Cleaner scroll freeze/resume** — the cursor stays frozen while scrolling and the wrist is re-anchored on resume so hand movement during scrolling doesn't cause a jump afterward.

## Behaviour Notes

- Existing settings remain compatible. The `smoothing` slider still spans 0–95%, with 0% nearest raw input and 95% strongest jitter suppression.
- The `deadzone` slider now acts as a stationary noise gate: the cursor wakes once wrist movement clearly exceeds the deadzone radius, then tracks smoothly until the hand settles again.
- `hand_mouse.py` remains unchanged as the original command-line hand mouse.

## Getting Started

Run from source:

```powershell
.\.venv\Scripts\python.exe airmouse_app.py
```

To rebuild the standalone executable:

```powershell
.\build.ps1
```
