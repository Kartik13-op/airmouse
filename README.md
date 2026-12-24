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
dependencies from `requirements.txt` and `requirements-build.txt`, downloads
the hand model if needed, and builds a single windowed executable at
`dist\AirMouse.exe` with PyInstaller (bundling the hand model). It then runs
the exe with `--self-test` to verify Tk, Pillow, MediaPipe, OpenCV, PyAutoGUI
and UI Automation snapping. Pass `-NoTest` to skip the self-test.

## Use

1. Press **Start Tracking**. In preview-only mode no mouse or keyboard input
   is sent.
2. Show your **left hand** (changeable in **Preferences**) with the palm toward
   the camera. Move your wrist to steer the pointer.
3. Default gestures: index pinch = left click, middle pinch = right click,
   ring pinch = scroll, pinky pinch = middle click, fist hold = `Win+H`.
4. Open **Gesture Settings** to bind any gesture to a mouse action, keyboard
   shortcut or multi-step macro, and to tune confirmation frames, pinch
   thresholds and scroll/cursor response.

Settings are saved to `%APPDATA%\AirMouse\config.json`.

## Hand tracking

The app uses the MediaPipe Tasks `HandLandmarker` API on MediaPipe 1.x and
falls back to the legacy `mp.solutions.hands` API on MediaPipe 0.10.x. On
MediaPipe 1.x the model file is `models/hand_landmarker.task`; if it is
missing it is downloaded automatically on first launch.

## Files

- `airmouse_engine.py` – camera, MediaPipe backends, gesture tracker, actions
  and configuration.
- `airmouse_app.py` – Tkinter/ttk desktop interface.
- `hand_mouse.py` – original command-line hand mouse (left unchanged).
