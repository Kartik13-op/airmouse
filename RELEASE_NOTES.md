# AirMouse v1.1.0 — Smooth Low-FPS Cursor Tracking

## Highlights

- **Buttery-smooth pointer motion at low camera FPS** — the cursor is now driven by a dedicated high-rate output thread (~144 Hz target, ~120 Hz on Windows) using a critically damped spring with velocity feed-forward instead of moving the pointer once per camera frame.
- **Adaptive wrist filtering that keeps paths straight** — wrist landmarks pass through a time-aware 2D One Euro filter. It suppresses jitter when the hand is still and opens up quickly during real movement, without the curved paths or sluggishness of plain lerp/EMA smoothing.
- **FPS-independent cursor acceleration** — acceleration is based on elapsed time and smoothed velocity, so cursor behaviour stays consistent at 10, 20, or 30 FPS.
- **Improved deadzone handling** — replaced per-frame delta zeroing (which silently dropped slow movement) with sleep/wake hysteresis. Tiny jitter while resting leaves the cursor still, while deliberate slow movement is tracked accurately.
- **More robust against landmark imperfections** — short mis-detection bursts (1–2 frames) are ignored, and persistent jumps are limited to a physically reachable wrist speed.
- **Cleaner scroll freeze/resume** — the cursor stays frozen while scrolling and the wrist is re-anchored on resume so hand movement during scrolling doesn't cause a jump afterward.

![AirMouse desktop app](docs/airmouse-screenshot.png)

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
