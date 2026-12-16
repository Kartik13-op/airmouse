"""Webcam hand mouse. MediaPipe 0.10.x solutions API; no camera preview window."""

import math
import time

import cv2
import mediapipe as mp
import pyautogui


CAMERA_INDEX = 0
CAMERA_WIDTH = 640
CAMERA_HEIGHT = CAMERA_WIDTH * 9 // 16  # 16:9 aspect ratio

# Filter cursor and scroll motion to reduce camera/landmark jitter.
CURSOR_FILTER = 0.18
SCROLL_FILTER = 0.22
SCROLL_DEADZONE = 0.006
SCROLL_SCALE = 4200

# Pinch thresholds are normalized by palm size, so they work at different distances.
PINCH_START = 0.82
PINCH_RELEASE = 1.02
GESTURE_CONFIRM_FRAMES = 2
FIST_CONFIRM_SECONDS = 0.65
CURSOR_SENSITIVITY = 4.0
MAX_CURSOR_ACCELERATION = 6.0
WRIST_FILTER = 0.18
WRIST_DEADZONE = 0.0015
HOLD_SECONDS = 0.0
SNAP_RADIUS = 28
SNAP_REFRESH_SECONDS = 0.5
SNAP_OFFSET_X = 0  # Adjust if Windows UI Automation bounds are offset on this display.
SNAP_OFFSET_Y = 0


def distance(a, b):
    return math.hypot(a.x - b.x, a.y - b.y)


def crop_for_screen(frame, screen_ratio):
    """Center-crop the camera image to the monitor's aspect ratio."""
    height, width = frame.shape[:2]
    camera_ratio = width / height
    if camera_ratio > screen_ratio:
        crop_width = int(height * screen_ratio)
        left = (width - crop_width) // 2
        return frame[:, left:left + crop_width]
    crop_height = int(width / screen_ratio)
    top = (height - crop_height) // 2
    return frame[top:top + crop_height, :]


def is_fist(points):
    """Require every fingertip to curl back toward the wrist, not merely be relaxed."""
    wrist = points[0]
    return all(
        distance(points[tip], wrist) < distance(points[pip], wrist) * 0.88
        for tip, pip in ((8, 6), (12, 10), (16, 14), (20, 18))
    )


def snap_to_control_center(x, y, now, cache):
    """Snap only while the wrist-derived point is inside an accessible control."""
    if now - cache["updated"] >= SNAP_REFRESH_SECONDS:
        cache["updated"] = now
        cache["bounds"] = []
        try:
            from pywinauto import Desktop

            for window in Desktop(backend="uia").windows(visible_only=True):
                for control in window.descendants(control_type=[
                    "Button", "Hyperlink", "TabItem", "MenuItem", "CheckBox",
                    "RadioButton", "SplitButton", "ListItem", "DataItem", "TreeItem",
                ]):
                    try:
                        if not control.is_visible() or not control.is_enabled():
                            continue
                        rect = control.rectangle()
                        # Only snap on direct interior hits in compact controls.
                        if 4 < rect.width() <= 180 and 4 < rect.height() <= 70:
                            cache["bounds"].append((rect.left + SNAP_OFFSET_X, rect.top + SNAP_OFFSET_Y,
                                                    rect.right + SNAP_OFFSET_X, rect.bottom + SNAP_OFFSET_Y))
                    except Exception:
                        continue
        except Exception as exc:
            if not cache["warned"]:
                print("Button snapping unavailable:", exc)
                cache["warned"] = True
    candidates = []
    for left, top, right, bottom in cache["bounds"]:
        inset = min(8, max(2, (right - left) // 6), max(2, (bottom - top) // 6))
        if left + inset <= x <= right - inset and top + inset <= y <= bottom - inset:
            area = (right - left) * (bottom - top)
            center = ((left + right) // 2, (top + bottom) // 2)
            candidates.append((area, center))
    # Prefer the most specific nested clickable target when controls overlap.
    return min(candidates, key=lambda item: item[0])[1] if candidates else None


def main():
    # Keep UI Automation rectangles aligned with PyAutoGUI's physical screen pixels.
    try:
        import ctypes
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass
    pyautogui.FAILSAFE = True
    pyautogui.PAUSE = 0
    screen_width, screen_height = pyautogui.size()
    screen_ratio = screen_width / screen_height

    camera = cv2.VideoCapture(CAMERA_INDEX, cv2.CAP_DSHOW)
    camera.set(cv2.CAP_PROP_FRAME_WIDTH, CAMERA_WIDTH)
    camera.set(cv2.CAP_PROP_FRAME_HEIGHT, CAMERA_HEIGHT)
    camera.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    if not camera.isOpened():
        raise RuntimeError("Could not open webcam. Check camera permissions or CAMERA_INDEX.")

    hands_api = mp.solutions.hands
    cursor_x, cursor_y = pyautogui.position()
    cursor_ready = False
    filtered_wrist = None
    previous_wrist = None
    active_button = None  # Set only for a deliberate long hold.
    click_gesture = None
    click_started = 0.0
    gesture_candidate = None
    gesture_frames = 0
    scroll_y = None
    scroll_velocity = 0.0
    fist_since = None
    dictation_active = False
    button_cache = {"updated": 0.0, "bounds": [], "warned": False}
    scroll_cursor = None

    print("Hand mouse running (no preview). Ctrl+C to stop.")
    print("Wrist: move | thumb-index: left | thumb-middle: right | thumb-ring: scroll/pull | thumb-pinky: middle")
    print("Pinch and release for a click; hold a click pinch for 1 second to hold the button.")
    print("Hold a fist for 0.65s to toggle Windows voice typing (Win+H).")

    try:
        with hands_api.Hands(
            static_image_mode=False,
            # Detect both hands so a right hand cannot occupy the only slot
            # and block the left hand from being reported.
            max_num_hands=2,
            model_complexity=0,
            min_detection_confidence=0.7,
            min_tracking_confidence=0.65,
        ) as hands:
            while True:
                ok, frame = camera.read()
                if not ok:
                    time.sleep(0.01)
                    continue

                frame = cv2.flip(frame, 1)
                frame = crop_for_screen(frame, screen_ratio)
                rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                rgb.flags.writeable = False
                result = hands.process(rgb)
                now = time.monotonic()

                # Frames are mirrored before inference, so MediaPipe's handedness
                # label matches the user's anatomical left/right hand.
                left_index = None
                if result.multi_hand_landmarks and result.multi_handedness:
                    for hand_index, handedness in enumerate(result.multi_handedness):
                        if handedness.classification[0].label == "Left":
                            left_index = hand_index
                            break
                if left_index is None:
                    if active_button:
                        pyautogui.mouseUp(button=active_button)
                        active_button = None
                    elif click_gesture:
                        pyautogui.click(button={"left": "left", "right": "right", "middle": "middle"}[click_gesture])
                    click_gesture = None
                    cursor_ready = False
                    gesture_candidate = None
                    gesture_frames = 0
                    fist_since = None
                    scroll_y = None
                    time.sleep(0.005)
                    continue

                points = result.multi_hand_landmarks[left_index].landmark
                palm = max(distance(points[5], points[17]), 0.001)
                thumb = points[4]
                # Pinch distance ratios, with hysteresis, avoid rapid press/release chatter.
                pinches = {
                    "left": math.sqrt((thumb.x-points[8].x)**2 + (thumb.y-points[8].y)**2 + (thumb.z-points[8].z)**2) / palm,
                    "right": math.sqrt((thumb.x-points[12].x)**2 + (thumb.y-points[12].y)**2 + (thumb.z-points[12].z)**2) / palm,
                    "scroll": math.sqrt((thumb.x-points[16].x)**2 + (thumb.y-points[16].y)**2 + (thumb.z-points[16].z)**2) / palm,
                    "middle": math.sqrt((thumb.x-points[20].x)**2 + (thumb.y-points[20].y)**2 + (thumb.z-points[20].z)**2) / palm,
                }

                # Relative wrist movement, starting at the cursor's current spot,
                # avoids camera-frame jumps while still allowing fast screen travel.
                wrist = (points[0].x, points[0].y)
                if scroll_cursor is not None:
                    # Freeze the visible pointer during an active scroll pinch.
                    cursor_x, cursor_y = scroll_cursor
                elif not cursor_ready:
                    cursor_x, cursor_y = pyautogui.position()
                    cursor_ready = True
                    filtered_wrist = wrist
                    previous_wrist = wrist
                else:
                    # Low-pass the hand position before deriving relative motion.
                    filtered_wrist = (
                        filtered_wrist[0] + (wrist[0] - filtered_wrist[0]) * WRIST_FILTER,
                        filtered_wrist[1] + (wrist[1] - filtered_wrist[1]) * WRIST_FILTER,
                    )
                    dx, dy = filtered_wrist[0] - previous_wrist[0], filtered_wrist[1] - previous_wrist[1]
                    if abs(dx) < WRIST_DEADZONE:
                        dx = 0.0
                    if abs(dy) < WRIST_DEADZONE:
                        dy = 0.0
                    speed = math.hypot(dx, dy)
                    gain = min(MAX_CURSOR_ACCELERATION, 1.0 + speed * 45.0)
                    cursor_x = min(max(cursor_x + dx * screen_width * CURSOR_SENSITIVITY * gain, 1), screen_width - 2)
                    cursor_y = min(max(cursor_y + dy * screen_height * CURSOR_SENSITIVITY * gain, 1), screen_height - 2)
                    previous_wrist = filtered_wrist
                # `cursor_x/y` remain the expected wrist position. The displayed
                # pointer is a second layer that may snap to a control center.
                snap_center = snap_to_control_center(int(cursor_x), int(cursor_y), now, button_cache)
                if snap_center:
                    pyautogui.moveTo(*snap_center)
                else:
                    pyautogui.moveTo(int(cursor_x), int(cursor_y))

                # A held fist toggles Windows voice typing once; release before it can toggle again.
                fist = is_fist(points)
                if fist:
                    fist_since = now if fist_since is None else fist_since
                    if now - fist_since >= FIST_CONFIRM_SECONDS:
                        pyautogui.hotkey("win", "h")
                        dictation_active = not dictation_active
                        print("Voice typing " + ("started" if dictation_active else "stopped") + ".")
                        fist_since = now + 10_000  # Require hand opening before another toggle.
                else:
                    fist_since = None

                # Fist takes precedence over pinches; otherwise require a stable gesture over a few frames.
                requested = None
                if not fist:
                    for name, ratio in pinches.items():
                        threshold = PINCH_RELEASE if (active_button == name or click_gesture == name) else PINCH_START
                        if ratio < threshold:
                            requested = name
                            break
                if requested == gesture_candidate:
                    gesture_frames += 1
                else:
                    gesture_candidate = requested
                    gesture_frames = 1
                if gesture_frames >= GESTURE_CONFIRM_FRAMES:
                    button = {"left": "left", "right": "right", "middle": "middle"}.get(requested)
                    if button != click_gesture:
                        # Finish a previous long hold or turn a short pinch into one normal click.
                        if active_button:
                            pyautogui.mouseUp(button=active_button)
                            active_button = None
                        elif click_gesture:
                            pyautogui.click(button={"left": "left", "right": "right", "middle": "middle"}[click_gesture])
                        click_gesture = button
                        click_started = now if button else 0.0
                    if click_gesture and not active_button and now - click_started >= HOLD_SECONDS:
                        active_button = {"left": "left", "right": "right", "middle": "middle"}[click_gesture]
                        pyautogui.mouseDown(button=active_button)
                        print(active_button.capitalize() + " hold started")
                    if not button and click_gesture is None and active_button:
                        pyautogui.mouseUp(button=active_button)
                        print(active_button.capitalize() + " hold released")
                        active_button = None

                # Scroll gesture: thumb-ring pinch grabs; vertical hand motion scrolls like pulling a page.
                if requested == "scroll" and gesture_frames >= GESTURE_CONFIRM_FRAMES:
                    if scroll_cursor is None:
                        scroll_cursor = (cursor_x, cursor_y)
                    current_y = points[9].y
                    if scroll_y is not None:
                        delta = current_y - scroll_y
                        if abs(delta) > SCROLL_DEADZONE:
                            scroll_velocity += (delta - scroll_velocity) * SCROLL_FILTER
                            amount = int(scroll_velocity * SCROLL_SCALE)
                            if amount:
                                pyautogui.scroll(amount)
                    scroll_y = current_y
                else:
                    scroll_y = None
                    scroll_velocity = 0.0
                    scroll_cursor = None

    except KeyboardInterrupt:
        pass
    finally:
        if active_button:
            pyautogui.mouseUp(button=active_button)
        camera.release()
        if dictation_active:
            pyautogui.hotkey("win", "h")
        print("Hand mouse stopped.")


if __name__ == "__main__":
    main()
