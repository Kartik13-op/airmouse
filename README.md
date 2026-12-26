# AirMouse

A native Windows desktop app that controls the mouse, keyboard shortcuts and
macros with hand gestures seen through your webcam.

![AirMouse desktop app](docs/airmouse-screenshot.png)

## Run

- Double-click `start_hand_mouse.bat` (creates/uses the project `.venv` and
  launches the AirMouse window), **or**
- In VS Code, open `airmouse_app.py` and press **F5** (`AirMouse` launch
  configuration), **or**
- From a terminal:

  ```powershell
  .\.venv\Scripts\python.exe airmouse_app.py
  ```

The project `.venv` uses Python 3.11. VS Code is configured to use
`.venv\Scripts\python.exe` via `.vscode/settings.json`, so imports resolve
without running the batch file.

## Build the standalone exe

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\build.ps1
```

`build.ps1` creates/checks the `.venv`, installs the app and PyInstaller
dependencies from `requirements.txt` and `requirements-build.txt` (including
`pyportui` from GitHub), downloads the hand model if needed, and builds a
single windowed executable at `dist\AirMouse.exe` with PyInstaller (bundling
the hand model and the `ui/` interface files). It then runs the exe with
`--self-test` to verify pyportui/pywebview and the UI assets, Pillow,
MediaPipe, OpenCV, PyAutoGUI and UI Automation snapping. Pass `-NoTest` to
skip the self-test.

## Use

1. Press **Start Tracking**. In preview-only mode no mouse or keyboard input
   is sent.
2. Show your **left hand** (changeable in **Preferences**) with the palm toward
   the camera. Move your wrist to steer the pointer.
3. Default gestures: index pinch = left click, middle pinch = right click,
   ring pinch = scroll, pinky pinch = middle click, fist hold = `Win+H`.
   Pinching holds the button, so holding a left-click pinch and moving lets
   you drag; there is no separate drag action.
4. Scrolling behaves like dragging a touchscreen: while you hold the ring
   pinch, vertical hand movement drives a smoothed scroll position with a
   tremor deadzone. Releasing the pinch flings the scroll with adjustable
   **Scroll momentum** (set it to 0 to stop without inertia), and starting any
   mouse click catches the fling immediately.
5. The pointer steadies while a pinch is forming (and pauses during scroll,
   pose holds and brief pinch-release gaps) so clicks land where you aimed
   and scrolling doesn't drop back to cursor movement. A configurable release
   buffer keeps pinches and scrolling alive through short fingertip dropouts.
   Poses like the fist freeze the pointer as soon as they are recognized, then
   fire their action after the configured hold time.
6. Open **Gesture Settings** to bind any gesture to a mouse action (including
   scroll), keyboard shortcut or multi-step macro, and to tune confirmation
   frames, pinch thresholds, release buffer and scroll/cursor response. The
   **Preferences** page holds camera, hand and preview options.

Settings are saved to `%APPDATA%\AirMouse\config.json`.

## Hand tracking

The app uses the MediaPipe Tasks `HandLandmarker` API on MediaPipe 1.x and
falls back to the legacy `mp.solutions.hands` API on MediaPipe 0.10.x. On
MediaPipe 1.x the model file is `models/hand_landmarker.task`; if it is
missing it is downloaded automatically on first launch.

## Files

- `airmouse_engine.py` – camera, MediaPipe backends, gesture tracker, scrolling,
  actions and configuration validation.
- `airmouse_app.py` – pyportui/pywebview controller and bridge; the Python
  engine stays the single source of truth for gesture logic and config
  validation.
- `ui/index.html`, `ui/styles.css`, `ui/app.js` – the separate HTML/CSS/JS
  interface. JavaScript only renders state, previews and editor forms; it
  never performs tracking or gesture logic.
- `hand_mouse.py` – original command-line hand mouse (left unchanged).
