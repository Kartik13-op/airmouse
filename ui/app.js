"use strict";

// The interface only renders state and edits settings. All camera, tracking,
// gesture, scrolling and action logic stays in the Python engine; this file
// talks to it through the pyportui / pywebview bridge.

const state = {
  boot: null,
  ui: null,
  snapshot: null,
  lastSeq: -1,
  selectedGesture: "index_pinch",
  editor: null,
  draft: null,
  dirty: false,
  activeView: "control",
  prevState: null,
  prevActionTime: null,
  actionLog: [],
  draggingSens: null,
  draggingTuning: null,
  sensTimers: new Map(),
  tuningTimers: new Map(),
  prefConfidenceTimer: null,
  prefStatusTimer: null,
  lastSaveError: null,
  modalResolver: null,
  polling: false,
  pollErrorAt: 0,
};

const VIEW_META = {
  control: ["Control", "Live camera, pointer tuning and gesture feedback."],
  gestures: ["Gesture settings", "Bind your gestures and fine-tune recognition."],
  preferences: ["Preferences", "Camera, hand tracking and application options."],
};

function $(id, root = document) {
  return root.getElementById(id);
}

function create(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

function setText(id, text) {
  const element = document.getElementById(id);
  if (element && element.textContent !== text) element.textContent = text;
}

function decimal(value, digits) {
  const number = Number(value);
  if (!Number.isFinite(number)) return "—";
  return number.toFixed(digits);
}

function clamp(value, low, high) {
  return Math.max(low, Math.min(high, value));
}

function formatValue(spec, value) {
  return `${decimal(value, spec.decimals)}${spec.suffix || ""}`;
}

function updateRangeFill(input, value) {
  const min = Number(input.min);
  const max = Number(input.max);
  const current = value === undefined ? Number(input.value) : Number(value);
  const percent = max === min ? 0 : ((current - min) / (max - min)) * 100;
  input.style.setProperty("--fill", `${clamp(percent, 0, 100)}%`);
}

function formatDuration(seconds) {
  const total = Math.max(0, Math.floor(seconds));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const secs = total % 60;
  if (hours > 0) {
    return `${hours}:${String(minutes).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
  }
  return `${String(minutes).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
}

function formatClock(epochSeconds) {
  const date = new Date(Number(epochSeconds) * 1000);
  return [date.getHours(), date.getMinutes(), date.getSeconds()]
    .map((part) => String(part).padStart(2, "0"))
    .join(":");
}

// ---------------------------------------------------------------------------
// Bridge
// ---------------------------------------------------------------------------

function bridgeReady() {
  return Boolean(
    window.pywebview &&
      window.pywebview.api &&
      typeof window.pywebview.api.invoke === "function"
  );
}

function waitForBridge() {
  return new Promise((resolve, reject) => {
    if (bridgeReady()) {
      resolve();
      return;
    }
    let done = false;
    let timer = null;
    const finish = () => {
      if (done) return;
      done = true;
      if (timer) window.clearInterval(timer);
      window.removeEventListener("pywebviewready", onReady);
      resolve();
    };
    const fail = () => {
      if (done) return;
      done = true;
      if (timer) window.clearInterval(timer);
      window.removeEventListener("pywebviewready", onReady);
      reject(new Error("Timed out waiting for the Python bridge."));
    };
    const onReady = () => {
      // pywebview sets window.pywebview.api before its helper finishes
      // attaching methods; only resolve once invoke() is callable.
      if (bridgeReady()) finish();
    };
    window.addEventListener("pywebviewready", onReady);
    timer = window.setInterval(() => {
      if (bridgeReady()) finish();
    }, 50);
    window.setTimeout(() => {
      if (bridgeReady()) finish();
      else fail();
    }, 15000);
  });
}

async function call(name, ...args) {
  if (!window.pywebview || !window.pywebview.api) {
    throw new Error("The Python bridge is not ready yet.");
  }
  const response = await window.pywebview.api.invoke(name, args);
  if (!response || response.ok !== true) {
    throw new Error(response && response.error ? response.error : "Python call failed.");
  }
  return response.result;
}

// ---------------------------------------------------------------------------
// Toasts and confirmation modal
// ---------------------------------------------------------------------------

function toast(message, kind = "info", duration = 4200) {
  const stack = $("toastStack");
  if (!stack) return;
  const element = create("div", `toast is-${kind}`, message);
  stack.append(element);
  while (stack.children.length > 4) {
    stack.firstElementChild.remove();
  }
  window.setTimeout(() => {
    element.classList.add("is-leaving");
    window.setTimeout(() => element.remove(), 220);
  }, duration);
}

function resolveConfirm(result) {
  const modal = $("confirmModal");
  if (modal) modal.hidden = true;
  if (state.modalResolver) {
    const resolver = state.modalResolver;
    state.modalResolver = null;
    resolver(result);
  }
}

function confirmDialog(title, message, okLabel = "Discard") {
  return new Promise((resolve) => {
    state.modalResolver = resolve;
    setText("confirmTitle", title);
    setText("confirmMessage", message);
    const ok = $("confirmOk");
    if (ok) ok.textContent = okLabel;
    const modal = $("confirmModal");
    if (modal) modal.hidden = false;
    const cancel = $("confirmCancel");
    if (cancel) cancel.focus();
  });
}

function setupModal() {
  const modal = $("confirmModal");
  const ok = $("confirmOk");
  const cancel = $("confirmCancel");
  if (!modal || !ok || !cancel) return;
  ok.addEventListener("click", () => resolveConfirm(true));
  cancel.addEventListener("click", () => resolveConfirm(false));
  modal.addEventListener("click", (event) => {
    if (event.target === modal) resolveConfirm(false);
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !modal.hidden) resolveConfirm(false);
  });
}

// ---------------------------------------------------------------------------
// Navigation and static controls
// ---------------------------------------------------------------------------

function showView(view) {
  const meta = VIEW_META[view] || VIEW_META.control;
  state.activeView = view;
  for (const button of document.querySelectorAll(".nav-item")) {
    button.classList.toggle("is-active", button.dataset.view === view);
  }
  for (const panel of document.querySelectorAll("[data-view-panel]")) {
    panel.classList.toggle("is-active", panel.dataset.viewPanel === view);
  }
  setText("viewTitle", meta[0]);
  setText("viewSubtitle", meta[1]);
}

function populateStaticUi() {
  const boot = state.boot;
  const cameraSelect = $("prefCamera");
  cameraSelect.innerHTML = "";
  for (const index of boot.camera_options) {
    const option = document.createElement("option");
    option.value = String(index);
    option.textContent = `Camera ${index}`;
    cameraSelect.append(option);
  }
  const handSelect = $("prefHand");
  handSelect.innerHTML = "";
  for (const hand of boot.hands) {
    const option = document.createElement("option");
    option.value = hand;
    option.textContent = hand;
    handSelect.append(option);
  }
  setText("aboutEngine", boot.mediapipe_status || "—");
  setText("aboutApi", boot.hand_api || "—");
  setText("configPath", boot.config_path || "—");
}

function setupStaticEvents() {
  for (const button of document.querySelectorAll(".nav-item")) {
    button.addEventListener("click", () => showView(button.dataset.view));
  }
  $("startButton").addEventListener("click", onStartClick);
  $("previewStage").addEventListener("click", onPreviewClick);
  $("editBindingsButton").addEventListener("click", () => showView("gestures"));
  $("resetSensitivityButton").addEventListener("click", resetSensitivities);
  $("resetTuningButton").addEventListener("click", resetTuning);
  $("restoreDefaultsButton").addEventListener("click", onRestoreDefaults);

  const camera = $("prefCamera");
  camera.addEventListener("change", () => {
    savePreferences({ camera_index: Number(camera.value) });
  });
  const hand = $("prefHand");
  hand.addEventListener("change", () => {
    savePreferences({ control_hand: hand.value });
  });
  const confidence = $("prefConfidence");
  confidence.addEventListener("input", () => {
    setText("prefConfidenceValue", decimal(confidence.value, 2));
    updateRangeFill(confidence, confidence.value);
    if (state.prefConfidenceTimer) {
      window.clearTimeout(state.prefConfidenceTimer);
    }
    state.prefConfidenceTimer = window.setTimeout(() => {
      state.prefConfidenceTimer = null;
      savePreferences({ detection_confidence: Number(confidence.value) });
    }, 90);
  });
  for (const [id, key] of [
    ["prefSnap", "snap_to_buttons"],
    ["prefSkeleton", "show_skeleton"],
    ["prefAutoStart", "auto_start"],
  ]) {
    const checkbox = $(id);
    checkbox.addEventListener("change", () => {
      savePreferences({ [key]: checkbox.checked });
    });
  }
}

async function onStartClick() {
  try {
    await call("start_stop");
  } catch (error) {
    toast(error.message, "error");
  }
  await pollOnce();
}

async function onPreviewClick() {
  if (!state.snapshot || state.snapshot.state !== "error") return;
  try {
    await call("retry_camera");
  } catch (error) {
    toast(error.message, "error");
  }
  await pollOnce();
}

async function savePreferences(patch) {
  try {
    const result = await call("update_preferences", patch);
    applyUiData(result.ui);
    const status = $("prefSaveStatus");
    if (status) {
      status.textContent = "Saved just now";
      if (state.prefStatusTimer) window.clearTimeout(state.prefStatusTimer);
      state.prefStatusTimer = window.setTimeout(() => {
        status.textContent = "Changes apply immediately.";
        state.prefStatusTimer = null;
      }, 1800);
    }
  } catch (error) {
    toast(error.message, "error");
  }
}

// ---------------------------------------------------------------------------
// Shared UI data
// ---------------------------------------------------------------------------

function applyUiData(ui) {
  state.ui = ui;
  if (!state.boot) return;
  if (ui.save_error && ui.save_error !== state.lastSaveError) {
    state.lastSaveError = ui.save_error;
    toast(`Could not save settings: ${ui.save_error}`, "error", 7000);
  } else if (!ui.save_error) {
    state.lastSaveError = null;
  }
  syncSensitivityControls();
  syncTuningControls();
  renderGestureList();
  renderGuide();
  renderQuickHelp();
  syncPreferencesControls();
  updateEditorTrigger();
}

// ---------------------------------------------------------------------------
// Sensitivity sliders
// ---------------------------------------------------------------------------

function buildSensitivityControls() {
  const container = $("sensitivityList");
  container.innerHTML = "";
  for (const spec of state.boot.sens_specs) {
    const row = create("div", "slider-row");
    const head = create("div", "slider-head");
    const label = create("label", "", spec.label);
    label.htmlFor = `sens-${spec.key}`;
    const output = create("output", "");
    output.id = `sens-output-${spec.key}`;
    head.append(label, output);

    const input = document.createElement("input");
    input.type = "range";
    input.id = `sens-${spec.key}`;
    input.min = String(spec.min);
    input.max = String(spec.max);
    input.step = String(spec.step);
    input.addEventListener("input", () => {
      const value = Number(input.value);
      output.textContent = formatValue(spec, value);
      updateRangeFill(input, value);
      if (state.sensTimers.has(spec.key)) {
        window.clearTimeout(state.sensTimers.get(spec.key));
      }
      state.sensTimers.set(
        spec.key,
        window.setTimeout(() => {
          state.sensTimers.delete(spec.key);
          sendSensitivity(spec.key, value);
        }, 45)
      );
    });
    const endDrag = () => {
      if (state.draggingSens !== spec.key) return;
      state.draggingSens = null;
      if (state.sensTimers.has(spec.key)) {
        window.clearTimeout(state.sensTimers.get(spec.key));
        state.sensTimers.delete(spec.key);
        sendSensitivity(spec.key, Number(input.value));
      }
    };
    input.addEventListener("pointerdown", () => {
      state.draggingSens = spec.key;
    });
    input.addEventListener("pointerup", endDrag);
    input.addEventListener("pointercancel", endDrag);
    input.addEventListener("change", endDrag);

    row.append(head, input);
    if (spec.helper) row.append(create("p", "helper", spec.helper));
    container.append(row);
  }
}

async function sendSensitivity(key, value) {
  try {
    const result = await call("update_sensitivity", key, value);
    applyUiData(result.ui);
  } catch (error) {
    toast(error.message, "error");
  }
}

function syncSensitivityControls() {
  if (!state.boot || !state.ui) return;
  const sensitivity = state.ui.sensitivity;
  for (const spec of state.boot.sens_specs) {
    if (state.draggingSens === spec.key) continue;
    const value = Number(sensitivity[spec.key]);
    const input = document.getElementById(`sens-${spec.key}`);
    const output = document.getElementById(`sens-output-${spec.key}`);
    if (!input || !output) continue;
    if (Math.abs(Number(input.value) - value) > 1e-12) input.value = String(value);
    output.textContent = formatValue(spec, value);
    updateRangeFill(input, value);
  }
}

async function resetSensitivities() {
  state.draggingSens = null;
  try {
    const result = await call("reset_sensitivities");
    applyUiData(result.ui);
    toast("Sensitivities reset", "success", 2200);
  } catch (error) {
    toast(error.message, "error");
  }
}

// ---------------------------------------------------------------------------
// Gesture tuning sliders
// ---------------------------------------------------------------------------

function buildTuningControls() {
  const container = $("tuningList");
  container.innerHTML = "";
  for (const spec of state.boot.tuning_specs) {
    const row = create("div", "tuning-row");
    const head = create("div", "tuning-head");
    const label = create("label", "", spec.label);
    label.htmlFor = `tuning-${spec.key}`;
    const output = create("output", "");
    output.id = `tuning-output-${spec.key}`;
    head.append(label, output);

    const input = document.createElement("input");
    input.type = "range";
    input.id = `tuning-${spec.key}`;
    input.min = String(spec.min);
    input.max = String(spec.max);
    input.step = String(spec.step);
    input.addEventListener("input", () => {
      const value = Number(input.value);
      output.textContent = formatValue(spec, value);
      updateRangeFill(input, value);
      if (state.tuningTimers.has(spec.key)) {
        window.clearTimeout(state.tuningTimers.get(spec.key));
      }
      state.tuningTimers.set(
        spec.key,
        window.setTimeout(() => {
          state.tuningTimers.delete(spec.key);
          sendTuning(spec.key, value);
        }, 60)
      );
    });
    const endDrag = () => {
      if (state.draggingTuning !== spec.key) return;
      state.draggingTuning = null;
      if (state.tuningTimers.has(spec.key)) {
        window.clearTimeout(state.tuningTimers.get(spec.key));
        state.tuningTimers.delete(spec.key);
        sendTuning(spec.key, Number(input.value));
      }
    };
    input.addEventListener("pointerdown", () => {
      state.draggingTuning = spec.key;
    });
    input.addEventListener("pointerup", endDrag);
    input.addEventListener("pointercancel", endDrag);
    input.addEventListener("change", endDrag);

    row.append(head, input);
    if (spec.helper) row.append(create("p", "helper", spec.helper));
    container.append(row);
  }
}

async function sendTuning(key, value) {
  try {
    const result = await call("update_tuning", key, value);
    applyUiData(result.ui);
  } catch (error) {
    toast(error.message, "error");
  }
}

function syncTuningControls() {
  if (!state.boot || !state.ui) return;
  const tracking = state.ui.tracking;
  for (const spec of state.boot.tuning_specs) {
    if (state.draggingTuning === spec.key) continue;
    const value = Number(tracking[spec.key]);
    const input = document.getElementById(`tuning-${spec.key}`);
    const output = document.getElementById(`tuning-output-${spec.key}`);
    if (!input || !output) continue;
    if (Math.abs(Number(input.value) - value) > 1e-12) input.value = String(value);
    output.textContent = formatValue(spec, value);
    updateRangeFill(input, value);
  }
}

async function resetTuning() {
  try {
    const result = await call("reset_tuning");
    applyUiData(result.ui);
    toast("Gesture tuning reset", "success", 2200);
  } catch (error) {
    toast(error.message, "error");
  }
}

async function onRestoreDefaults() {
  const confirmed = await confirmDialog(
    "Restore defaults?",
    "Reset all gesture bindings, hold times and gesture tuning controls to their defaults?\n\nSensitivity, camera and tracking preferences are kept.",
    "Restore defaults"
  );
  if (!confirmed) return;
  try {
    const result = await call("restore_defaults");
    applyUiData(result.ui);
    await loadEditor(state.selectedGesture);
    toast("Defaults restored", "success", 2600);
  } catch (error) {
    toast(error.message, "error");
  }
}

// ---------------------------------------------------------------------------
// Quick help, active bindings, gesture list
// ---------------------------------------------------------------------------

function renderGuide() {
  const container = $("guideList");
  if (!container || !state.ui) return;
  container.innerHTML = "";
  if (!state.ui.guide.length) {
    container.append(create("p", "empty-note", "No gestures have actions bound yet."));
    return;
  }
  for (const item of state.ui.guide) {
    const row = create("div", "binding-row");
    row.append(
      create("span", "binding-name", item.name),
      create("span", "binding-summary", item.summary)
    );
    container.append(row);
  }
}

function renderQuickHelp() {
  const container = $("quickHelp");
  if (!container || !state.ui) return;
  container.innerHTML = "";
  for (const line of state.ui.help) {
    container.append(create("p", "", line));
  }
}

function renderGestureList() {
  const list = $("gestureList");
  if (!list || !state.ui) return;
  const scrollTop = list.scrollTop;
  list.innerHTML = "";
  for (const item of state.ui.gesture_list) {
    const selected = item.id === state.selectedGesture;
    const button = document.createElement("button");
    button.type = "button";
    button.className = "gesture-item";
    button.dataset.gesture = item.id;
    button.setAttribute("role", "option");
    button.setAttribute("aria-selected", selected ? "true" : "false");
    if (selected) button.classList.add("is-selected");
    if (selected && state.dirty) button.classList.add("is-dirty");
    const top = create("span", "gesture-item-top");
    top.append(
      create("span", "gesture-item-name", item.name),
      create("span", "gesture-item-type", item.type)
    );
    let summaryText = item.summary;
    if (selected && state.dirty) summaryText = `${summaryText} · unsaved`;
    button.append(top, create("span", "gesture-item-summary", summaryText));
    button.addEventListener("click", () => selectGesture(item.id));
    list.append(button);
  }
  list.scrollTop = scrollTop;
}

async function selectGesture(gid) {
  if (gid === state.selectedGesture) return;
  if (state.dirty) {
    const currentName = state.editor ? state.editor.name : "this gesture";
    const confirmed = await confirmDialog(
      "Discard unsaved changes?",
      `Discard your unsaved changes to "${currentName}"?`,
      "Discard"
    );
    if (!confirmed) return;
  }
  await loadEditor(gid);
}

async function loadEditor(gid) {
  try {
    const editor = await call("get_editor", gid);
    state.selectedGesture = gid;
    state.editor = editor;
    state.draft = editor.draft ? { ...editor.draft } : null;
    state.dirty = false;
    renderEditor();
    renderGestureList();
  } catch (error) {
    toast(error.message, "error");
  }
}

// ---------------------------------------------------------------------------
// Binding editor
// ---------------------------------------------------------------------------

function renderEditor() {
  const container = $("editorContent");
  if (!container) return;
  container.innerHTML = "";
  const editor = state.editor;
  if (!editor) {
    container.append(create("div", "loading-block", "Loading gesture…"));
    return;
  }

  if (editor.is_wrist) {
    const titleRow = create("div", "editor-title-row");
    titleRow.append(create("h2", "editor-title", editor.name));
    titleRow.append(create("span", "badge", editor.type));
    const description = create("p", "editor-desc", editor.description);
    const note = create(
      "p",
      "wrist-note",
      "Wrist movement is the pointer itself, so it stays fixed to \"Move cursor\". It cannot run a keyboard macro because it is continuous.\n\nTune its speed, smoothing and deadzone in Control, or adjust cursor acceleration and other options in Gesture Tuning and Preferences."
    );
    const openPreferences = create("button", "btn btn-ghost", "Open Preferences");
    openPreferences.type = "button";
    openPreferences.addEventListener("click", () => showView("preferences"));
    container.append(titleRow, description, note, openPreferences);
    return;
  }

  const draft = state.draft;
  const titleRow = create("div", "editor-title-row");
  titleRow.append(create("h2", "editor-title", editor.name));
  titleRow.append(create("span", "badge", editor.type));
  const description = create("p", "editor-desc", editor.description);
  const triggerNote = create("p", "trigger-note", editor.trigger || "");
  triggerNote.id = "editorTrigger";
  container.append(titleRow, description, triggerNote, create("hr", "editor-divider"));
  container.append(create("p", "editor-section-label", "Action"));

  const typeOptions = create("div", "type-options");
  for (const option of state.boot.action_types) {
    const optionLabel = document.createElement("label");
    optionLabel.className = "type-option";
    const radio = document.createElement("input");
    radio.type = "radio";
    radio.name = "actionType";
    radio.value = option.key;
    radio.checked = option.key === draft.type;
    radio.addEventListener("change", () => {
      if (!radio.checked) return;
      state.draft.type = option.key;
      renderDynamicPanel();
      markDirty();
    });
    optionLabel.append(radio, create("span", "type-option-card", option.label));
    typeOptions.append(optionLabel);
  }
  container.append(typeOptions);

  const dynamicPanel = create("div", "dynamic-panel");
  dynamicPanel.id = "dynamicPanel";
  container.append(dynamicPanel);

  const holdBlock = create("div", "hold-block");
  if (editor.is_pose) {
    holdBlock.append(create("p", "editor-section-label", "Hold to trigger"));
    const holdRow = create("div", "hold-row");
    const holdInput = document.createElement("input");
    holdInput.type = "number";
    holdInput.id = "holdInput";
    holdInput.className = "text-input";
    holdInput.min = "0.20";
    holdInput.max = "1.50";
    holdInput.step = "0.05";
    holdInput.value = draft.hold_text || "0.45";
    holdInput.addEventListener("input", () => {
      if (!state.draft) return;
      state.draft.hold_text = holdInput.value;
      markDirty();
    });
    holdRow.append(holdInput, create("span", "hold-unit", "seconds"));
    holdBlock.append(
      holdRow,
      create(
        "p",
        "hold-help",
        "The pose must be held this long before its action fires. Open your hand to reset."
      )
    );
  } else {
    holdBlock.append(
      create(
        "p",
        "hold-help",
        "Pinch actions start after the confirmation frames and finish when you release the pinch."
      )
    );
  }
  container.append(holdBlock);

  const errorLine = create("div", "editor-error");
  errorLine.id = "editorError";
  container.append(errorLine);

  const footer = create("div", "editor-footer");
  const status = create("span", "save-status");
  status.id = "saveStatus";
  const saveButton = create("button", "btn btn-primary", "Save binding");
  saveButton.type = "button";
  saveButton.id = "saveBindingButton";
  saveButton.addEventListener("click", saveBinding);
  footer.append(status, saveButton);
  container.append(footer);

  renderDynamicPanel();
  updateEditorDirtyUi();
}

function renderDynamicPanel() {
  const panel = $("dynamicPanel");
  if (!panel || !state.draft) return;
  panel.innerHTML = "";
  const kind = state.draft.type;

  if (kind === "none") {
    panel.append(
      create(
        "p",
        "dynamic-note",
        "This gesture will still be detected in the preview, but it won't trigger anything."
      )
    );
    return;
  }

  if (kind === "mouse") {
    const field = create("label", "field");
    field.append(create("span", "", "Mouse action"));
    const select = document.createElement("select");
    select.id = "mouseActionSelect";
    for (const item of state.boot.mouse_actions) {
      const option = document.createElement("option");
      option.value = item.key;
      option.textContent = item.label;
      select.append(option);
    }
    select.value = state.draft.action || "left_click";
    if (!select.value && state.boot.mouse_actions.length) {
      select.value = state.boot.mouse_actions[0].key;
    }
    select.addEventListener("change", () => {
      if (!state.draft) return;
      state.draft.action = select.value;
      markDirty();
    });
    field.append(select);
    panel.append(field);
    panel.append(
      create(
        "p",
        "dynamic-helper",
        "Clicks hold the mouse button while the gesture is active, so a left-click pinch can also drag. Double click fires once. Scroll follows vertical hand movement with touch-like fling."
      )
    );
    return;
  }

  if (kind === "hotkey") {
    const label = document.createElement("label");
    label.className = "field";
    label.append(create("span", "", "Keyboard shortcut"));
    const input = document.createElement("input");
    input.type = "text";
    input.id = "hotkeyInput";
    input.className = "text-input";
    input.placeholder = "ctrl+shift+s";
    input.value = state.draft.keys_text || "";
    input.addEventListener("input", () => {
      if (!state.draft) return;
      state.draft.keys_text = input.value;
      markDirty();
    });
    label.append(input);
    panel.append(label);
    panel.append(
      create(
        "p",
        "dynamic-helper",
        "Join keys with +: ctrl+shift+s, win+h, alt+tab or a single key like enter. Press Save binding to apply."
      )
    );
    return;
  }

  if (kind === "macro") {
    const label = document.createElement("label");
    label.className = "field";
    label.append(create("span", "", "Macro steps (one per line)"));
    const textarea = document.createElement("textarea");
    textarea.id = "macroTextarea";
    textarea.spellcheck = false;
    textarea.value = state.draft.macro_text || "";
    textarea.addEventListener("input", () => {
      if (!state.draft) return;
      state.draft.macro_text = textarea.value;
      markDirty();
    });
    label.append(textarea);
    panel.append(label);
    panel.append(
      create(
        "p",
        "dynamic-helper",
        "Each line is one step:  type: hello world  ·  wait: 0.5  ·  ctrl+c  ·  win+h  ·  enter\nBlank lines and lines starting with # are ignored."
      )
    );
  }
}

function markDirty() {
  if (!state.editor || !state.editor.bindable) return;
  state.dirty = true;
  const errorLine = $("editorError");
  if (errorLine) errorLine.textContent = "";
  updateEditorDirtyUi();
  renderGestureList();
}

function updateEditorDirtyUi() {
  const status = $("saveStatus");
  const button = $("saveBindingButton");
  if (status) {
    status.textContent = state.dirty ? "Unsaved changes" : "All changes saved";
    status.classList.toggle("is-dirty", state.dirty);
  }
  if (button) button.disabled = !state.dirty;
}

function updateEditorTrigger() {
  if (!state.ui || !state.editor || !state.editor.bindable) return;
  const trigger = state.ui.triggers ? state.ui.triggers[state.selectedGesture] : undefined;
  const element = $("editorTrigger");
  if (element && trigger !== undefined) element.textContent = trigger;
}

async function saveBinding() {
  if (!state.editor || !state.editor.bindable || !state.draft) return;
  const button = $("saveBindingButton");
  const errorLine = $("editorError");
  if (button) button.disabled = true;
  if (errorLine) errorLine.textContent = "";
  try {
    const result = await call("save_binding", state.selectedGesture, { ...state.draft });
    applyUiData(result.ui);
    state.editor = result.editor;
    state.draft = result.editor.draft ? { ...result.editor.draft } : null;
    state.dirty = false;
    renderEditor();
    renderGestureList();
    toast("Binding saved", "success", 2200);
  } catch (error) {
    if (errorLine) errorLine.textContent = error.message;
    if (state.dirty && button) button.disabled = false;
  }
}

// ---------------------------------------------------------------------------
// Preferences
// ---------------------------------------------------------------------------

function syncPreferencesControls() {
  if (!state.ui || !state.boot) return;
  const tracking = state.ui.tracking;
  const camera = $("prefCamera");
  if (camera) camera.value = String(tracking.camera_index);
  const hand = $("prefHand");
  if (hand) hand.value = tracking.control_hand === "Right" ? "Right" : "Left";
  const snap = $("prefSnap");
  if (snap) snap.checked = Boolean(tracking.snap_to_buttons);
  const skeleton = $("prefSkeleton");
  if (skeleton) skeleton.checked = Boolean(tracking.show_skeleton);
  const autoStart = $("prefAutoStart");
  if (autoStart) autoStart.checked = Boolean(tracking.auto_start);
  const confidence = $("prefConfidence");
  const value = Number(tracking.detection_confidence);
  if (confidence) {
    if (Math.abs(Number(confidence.value) - value) > 1e-12) {
      confidence.value = String(value);
    }
    updateRangeFill(confidence, value);
  }
  setText("prefConfidenceValue", decimal(value, 2));
}

// ---------------------------------------------------------------------------
// Live snapshot polling
// ---------------------------------------------------------------------------

function startPolling() {
  const tick = async () => {
    await pollOnce();
    const delay = state.boot ? state.boot.app.poll_ms : 50;
    window.setTimeout(tick, delay);
  };
  tick();
}

async function pollOnce() {
  if (state.polling || !state.boot) return;
  state.polling = true;
  try {
    const snapshot = await call("poll_state", state.lastSeq);
    applySnapshot(snapshot);
  } catch (error) {
    const now = Date.now();
    if (now - state.pollErrorAt > 4000) {
      state.pollErrorAt = now;
      toast(`Engine bridge error: ${error.message}`, "error");
    }
  } finally {
    state.polling = false;
  }
}

function applySnapshot(snapshot) {
  state.snapshot = snapshot;
  state.lastSeq = Number(snapshot.seq || 0);

  if (snapshot.save_error && snapshot.save_error !== state.lastSaveError) {
    state.lastSaveError = snapshot.save_error;
    toast(`Could not save settings: ${snapshot.save_error}`, "error", 7000);
  } else if (!snapshot.save_error) {
    state.lastSaveError = null;
  }

  const stage = $("previewStage");
  const image = $("previewImage");
  const spinner = $("previewSpinner");
  if (snapshot.frame) {
    image.src = snapshot.frame;
    stage.classList.add("has-frame");
  }
  if (!snapshot.camera_open) {
    stage.classList.remove("has-frame");
    if (image.hasAttribute("src")) image.removeAttribute("src");
  }
  const hasFrame = stage.classList.contains("has-frame");
  if (!hasFrame) {
    let text = "Waiting for camera…";
    let hint = "";
    let showSpinner = true;
    if (snapshot.state === "error") {
      text = snapshot.camera_error || "Camera unavailable.";
      hint = "Click here or press Retry Camera.";
      showSpinner = false;
    } else if (snapshot.state === "starting") {
      text = "Starting camera…";
      hint = "Allow camera access if Windows asks.";
    } else if (snapshot.state === "stopped") {
      text = "No camera frame.";
      hint = "Press Start Tracking to control.";
      showSpinner = false;
    }
    setText("previewPlaceholderText", text);
    setText("previewPlaceholderHint", hint);
    if (spinner) spinner.hidden = !showSpinner;
  }
  const isError = snapshot.state === "error";
  stage.classList.toggle("is-error", isError);
  stage.title = isError ? "Click to retry the camera" : "";

  const skeletonEnabled = Boolean(
    state.ui && state.ui.tracking && state.ui.tracking.show_skeleton
  );
  drawSkeleton(snapshot, hasFrame && skeletonEnabled);

  const stateName = snapshot.state || "starting";
  const fps = Number(snapshot.fps || 0);
  const handName = (
    (state.ui && state.ui.tracking && state.ui.tracking.control_hand) ||
    "Left"
  ).toLowerCase();

  let statusText = "Idle";
  let sidebarTitle = "Idle";
  let sidebarSub = "Preview only";
  let startLabel = "Start Tracking";
  let startDisabled = false;
  let hint = "";
  let previewBadgeText = "Idle";

  if (stateName === "running") {
    statusText = `Tracking · ${fps.toFixed(0)} fps`;
    sidebarTitle = "Tracking live";
    sidebarSub = `${fps.toFixed(0)} fps · ${
      snapshot.control_present ? "hand detected" : "waiting for hand"
    }`;
    startLabel = "Stop Tracking";
    hint = snapshot.control_present
      ? "Tracking is live. Move your wrist to steer; pinch or pose to act."
      : `Tracking is live. Show your ${handName} hand in the camera.`;
    previewBadgeText = "Live";
  } else if (stateName === "starting") {
    statusText = "Starting…";
    sidebarTitle = "Starting…";
    sidebarSub = "Opening camera";
    startLabel = "Starting…";
    startDisabled = true;
    hint = "Opening the camera and hand tracking. This can take a few seconds.";
    previewBadgeText = "Starting";
  } else if (stateName === "error") {
    statusText = "Camera unavailable";
    sidebarTitle = "Camera unavailable";
    sidebarSub = "Check camera permissions";
    startLabel = "Retry Camera";
    hint =
      snapshot.camera_error ||
      "Camera unavailable. Check camera permissions or choose another camera.";
    previewBadgeText = "Error";
  } else {
    hint = "Preview only. No mouse or keyboard actions are sent while stopped.";
    previewBadgeText = "Preview";
  }

  const pill = $("statusPill");
  if (pill) pill.dataset.state = stateName;
  const sidebarDot = $("sidebarDot");
  if (sidebarDot) sidebarDot.dataset.state = stateName;
  const previewBadge = $("previewBadge");
  if (previewBadge) {
    previewBadge.dataset.state = stateName;
    previewBadge.textContent = previewBadgeText;
  }
  setText("statusText", statusText);
  setText("sidebarState", sidebarTitle);
  setText("sidebarSub", sidebarSub);
  setText("startHint", hint);

  const startButton = $("startButton");
  if (startButton) {
    if (startButton.textContent !== startLabel) startButton.textContent = startLabel;
    startButton.disabled = startDisabled;
  }

  let previewInfo = "Opening camera…";
  if (stateName === "running") {
    const where = snapshot.control_present
      ? "control hand detected"
      : `waiting for ${handName} hand`;
    previewInfo = `Tracking live · ${fps.toFixed(0)} fps · ${where}`;
  } else if (stateName === "stopped") {
    const visible = snapshot.hands && snapshot.hands.length ? "hand visible" : "no hand detected";
    previewInfo = `Preview only · ${fps.toFixed(0)} fps · ${visible} · press Start Tracking to control`;
  } else if (stateName === "starting") {
    previewInfo = "Opening camera…";
  } else {
    previewInfo = "Camera unavailable — click the preview or press Retry Camera.";
  }
  setText("previewInfo", previewInfo);

  // --- Session summary ----------------------------------------------------
  const now = Number(snapshot.now || Date.now() / 1000);
  let gValue = "—";
  let gSub = "Tracking is off";
  let gProgress = 0;
  let lValue = "—";
  let lSub = "—";
  let sValue = "00:00";
  let sSub = "Not tracking";

  if (stateName === "running") {
    if (!snapshot.control_present) {
      gValue = "No hand";
      gSub = `Show your ${handName} hand`;
    } else if (snapshot.gesture) {
      const gestureInfo = state.boot.gestures[snapshot.gesture];
      gValue = gestureInfo ? gestureInfo.name : snapshot.gesture;
      const progress = clamp(Number(snapshot.gesture_progress || 0), 0, 1);
      gProgress = progress * 100;
      const gestureState = snapshot.gesture_state;
      if (gestureState === "confirming") {
        gSub = `Confirming… ${Math.round(progress * 100)}%`;
      } else if (gestureState === "holding") {
        gSub = `Holding… ${Math.round(progress * 100)}%`;
      } else {
        gSub = "Active";
      }
    } else {
      gValue = "Ready";
      gSub = "No gesture detected";
    }

    if (snapshot.last_action) {
      lValue = snapshot.last_action;
      const age = Math.max(0, now - Number(snapshot.last_action_time || now));
      lSub = age < 1.2 ? "just now" : `${Math.floor(age)} s ago`;
    } else {
      lValue = "—";
      lSub = "No actions yet";
    }

    const started = snapshot.started_at;
    const elapsed = started ? Math.max(0, now - Number(started)) : 0;
    sValue = formatDuration(elapsed);
    const count = Number(snapshot.actions_count || 0);
    sSub = `${count} action${count === 1 ? "" : "s"}`;
  } else {
    gSub =
      stateName === "error"
        ? "Camera unavailable"
        : stateName === "starting"
        ? "Starting…"
        : "Tracking is off";
  }

  setText("currentGesture", gValue);
  setText("currentGestureSub", gSub);
  const progressBar = $("gestureProgress");
  if (progressBar) progressBar.style.width = `${gProgress}%`;
  setText("lastAction", lValue);
  setText("lastActionSub", lSub);
  setText("sessionTime", sValue);
  setText("sessionSub", sSub);

  const countChip = Number(snapshot.actions_count || 0);
  setText(
    "actionCountChip",
    `${countChip} action${countChip === 1 ? "" : "s"}`
  );

  // --- Recent action log --------------------------------------------------
  if (stateName === "running" && state.prevState !== "running") {
    state.actionLog = [];
    state.prevActionTime = null;
    renderActionLog();
  }
  if (stateName === "running" && snapshot.last_action_time !== null && snapshot.last_action_time !== undefined) {
    const actionTime = Number(snapshot.last_action_time);
    if (state.prevActionTime !== actionTime) {
      state.prevActionTime = actionTime;
      const stamp = formatClock(actionTime);
      const action = snapshot.last_action || "";
      const head = state.actionLog[0];
      if (!head || head.action !== action || head.stamp !== stamp) {
        state.actionLog.unshift({ stamp, action });
        if (state.actionLog.length > 20) state.actionLog.pop();
        renderActionLog();
      }
    }
  }
  state.prevState = stateName;
}

function renderActionLog() {
  const list = $("actionLog");
  if (!list) return;
  list.innerHTML = "";
  if (!state.actionLog.length) {
    list.append(create("li", "empty-row", "Actions will appear here while tracking."));
    return;
  }
  for (const entry of state.actionLog) {
    const item = document.createElement("li");
    item.append(
      create("span", "log-time", entry.stamp),
      create("span", "log-action", entry.action)
    );
    list.append(item);
  }
}

function drawSkeleton(snapshot, enabled) {
  const canvas = $("previewCanvas");
  if (!canvas) return;
  const context = canvas.getContext("2d");
  context.clearRect(0, 0, canvas.width, canvas.height);
  if (!enabled || !snapshot.hands || !snapshot.hands.length) return;
  const frameW = Number(snapshot.frame_w) || 0;
  const frameH = Number(snapshot.frame_h) || 0;
  if (!frameW || !frameH) return;
  const previewW = state.boot.app.preview_width;
  const previewH = state.boot.app.preview_height;
  const offsetX = (previewW - frameW) / 2;
  const offsetY = (previewH - frameH) / 2;
  const ordered = [...snapshot.hands].sort(
    (a, b) => Number(Boolean(a.control)) - Number(Boolean(b.control))
  );
  for (const hand of ordered) {
    const points = hand.points || [];
    if (points.length < 21) continue;
    const isControl = Boolean(hand.control);
    const color = isControl ? "#ADFF2F" : "#4DA6FF";
    const mapped = points.map((point) => [
      offsetX + Number(point[0]) * frameW,
      offsetY + Number(point[1]) * frameH,
    ]);
    context.strokeStyle = color;
    context.lineWidth = isControl ? 2 : 1.6;
    context.lineCap = "round";
    for (const [start, end] of state.boot.hand_connections) {
      if (!mapped[start] || !mapped[end]) continue;
      context.beginPath();
      context.moveTo(mapped[start][0], mapped[start][1]);
      context.lineTo(mapped[end][0], mapped[end][1]);
      context.stroke();
    }
    for (const [x, y] of mapped) {
      context.beginPath();
      context.arc(x, y, isControl ? 3.2 : 2.6, 0, Math.PI * 2);
      context.fillStyle = color;
      context.fill();
      context.lineWidth = 1;
      context.strokeStyle = "rgba(0, 0, 0, 0.6)";
      context.stroke();
    }
  }
}

// ---------------------------------------------------------------------------
// Startup
// ---------------------------------------------------------------------------

async function init() {
  setupModal();
  try {
    await waitForBridge();
    const boot = await call("bootstrap");
    state.boot = boot;
    state.ui = boot.ui;
    const canvas = $("previewCanvas");
    if (canvas) {
      canvas.width = boot.app.preview_width;
      canvas.height = boot.app.preview_height;
    }
    populateStaticUi();
    buildSensitivityControls();
    buildTuningControls();
    setupStaticEvents();
    applyUiData(state.ui);
    await loadEditor(state.selectedGesture);
    const app = $("app");
    if (app) app.dataset.ready = "true";
    startPolling();
  } catch (error) {
    const app = $("app");
    if (app) app.dataset.ready = "true";
    toast(`Could not initialize AirMouse UI: ${error.message}`, "error", 8000);
    setText("statusText", "UI error");
    setText("sidebarState", "UI error");
    setText("sidebarSub", "See last_error.log");
  }
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", init);
} else {
  init();
}
