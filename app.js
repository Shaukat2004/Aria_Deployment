import { Room, RoomEvent, Track, createLocalAudioTrack } from "livekit-client";

const defaults = {
  language: "auto",
  voice: "warm",
  speed: 1,
  tone: "empathetic",
  length: "short",
  instructions: ""
};

const storageKey = "aura-aria-settings-v1";
sessionStorage.removeItem("aura-aria-manager-token");
const languageNames = { auto: "Auto-detect", en: "English", hi: "Hindi", hinglish: "Hinglish" };
const voiceDescriptions = {
  warm: "Warm, reassuring, and speaking at a natural pace.",
  bright: "Bright, friendly, and speaking at a natural pace.",
  calm: "Calm, gentle, and speaking at a natural pace.",
  clear: "Clear, professional, and speaking at a natural pace."
};

const elements = {
  language: document.querySelector("#language"),
  voice: document.querySelector("#voice"),
  speed: document.querySelector("#speed"),
  tone: document.querySelector("#tone"),
  instructions: document.querySelector("#instructions"),
  speedOutput: document.querySelector("#speedOutput"),
  previewDescription: document.querySelector("#previewDescription"),
  previewLanguage: document.querySelector("#previewLanguage"),
  saveStatus: document.querySelector("#saveStatus"),
  settingsPreviewAudio: document.querySelector("#settingsPreviewAudio")
};

function readSettings() {
  try {
    const stored = JSON.parse(localStorage.getItem(storageKey) || "null");
    if (!stored || typeof stored !== "object") return { ...defaults };
    return {
      ...defaults,
      ...stored,
      speed: Math.min(1.3, Math.max(0.7, Number(stored.speed) || defaults.speed))
    };
  } catch (error) {
    console.warn("Aria settings could not be read from this browser.", error);
    return { ...defaults };
  }
}

function currentFormSettings() {
  return {
    language: elements.language.value,
    voice: elements.voice.value,
    speed: Number(elements.speed.value),
    tone: elements.tone.value,
    length: document.querySelector('input[name="length"]:checked').value,
    instructions: elements.instructions.value
  };
}

function updatePreview(settings) {
  elements.speedOutput.value = `${Number(settings.speed).toFixed(1)}×`;
  elements.speedOutput.textContent = elements.speedOutput.value;
  elements.previewDescription.textContent = voiceDescriptions[settings.voice].replace("natural pace", `${Number(settings.speed).toFixed(1)}× speed`);
  elements.previewLanguage.textContent = settings.language === "auto"
    ? "Auto-detecting language"
    : `Speaking ${languageNames[settings.language]}`;
  document.querySelector("#overviewLanguage").textContent = languageNames[settings.language];
  document.querySelector("#overviewSpeed").textContent = Number(settings.speed).toFixed(1);
  document.querySelector("#overviewLength").textContent = settings.length === "short" ? "Short and reassuring" : "More context and detail";
}

function renderSettings(settings) {
  elements.language.value = settings.language;
  elements.voice.value = settings.voice;
  elements.speed.value = settings.speed;
  elements.tone.value = settings.tone;
  elements.instructions.value = settings.instructions;
  document.querySelector(`input[name="length"][value="${settings.length}"]`).checked = true;
  updatePreview(settings);
}

function isValid(settings) {
  return languageNames[settings.language] && voiceDescriptions[settings.voice]
    && settings.speed >= 0.7 && settings.speed <= 1.3
    && ["empathetic", "steady", "professional"].includes(settings.tone)
    && ["short", "detailed"].includes(settings.length);
}

function getManagerHeaders() {
  return { "Content-Type": "application/json" };
}

async function loadRemoteSettings() {
  try {
    const response = await fetch("/api/settings", { headers: getManagerHeaders() });
    if (response.status === 401) {
      expireManagerSession();
      return;
    }
    if (!response.ok) throw new Error(`Settings service returned ${response.status}.`);
    const settings = await response.json();
    if (!isValid(settings)) throw new Error("The settings service returned invalid settings.");
    renderSettings(settings);
    localStorage.setItem(storageKey, JSON.stringify(settings));
    elements.saveStatus.textContent = "Shared settings loaded.";
  } catch (error) {
    if (error instanceof TypeError) {
      elements.saveStatus.textContent = "Using this browser's saved settings. Start the voice service to sync.";
      return;
    }
    console.error("Could not load shared Aria settings.", error);
    elements.saveStatus.textContent = "Could not load shared settings. Check the voice service.";
  }
}

const savedSettings = readSettings();
renderSettings(isValid(savedSettings) ? savedSettings : { ...defaults });

["change", "input"].forEach((eventName) => {
  document.querySelector("#settings").addEventListener(eventName, (event) => {
    if (!event.target.matches("#language, #voice, #speed, #tone, #instructions, input[name='length']")) return;
    updatePreview(currentFormSettings());
    elements.saveStatus.textContent = "Unsaved changes";
  });
});

document.querySelector("#saveSettings").addEventListener("click", () => {
  void persistSettings(
    currentFormSettings(),
    "Settings saved. Speed and tone update from Aria's next response; other changes apply to the next call."
  );
});

let settingsPreviewUrl;

async function previewSetting(type) {
  const status = document.querySelector(`#${type}PreviewStatus`);
  const buttons = [...document.querySelectorAll("[data-preview-type]")];
  buttons.forEach((previewButton) => {
    previewButton.disabled = true;
  });
  status.textContent = "Preparing preview…";
  elements.settingsPreviewAudio.pause();
  elements.settingsPreviewAudio.removeAttribute("src");
  elements.settingsPreviewAudio.load();
  if (settingsPreviewUrl) URL.revokeObjectURL(settingsPreviewUrl);

  try {
    const response = await fetch(`/api/settings/preview?type=${encodeURIComponent(type)}`, {
      method: "POST",
      headers: getManagerHeaders(),
      body: JSON.stringify(currentFormSettings())
    });
    if (response.status === 401) {
      expireManagerSession();
      return;
    }
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(error.detail || `Preview service returned ${response.status}.`);
    }

    settingsPreviewUrl = URL.createObjectURL(await response.blob());
    elements.settingsPreviewAudio.src = settingsPreviewUrl;
    elements.settingsPreviewAudio.hidden = false;
    try {
      await elements.settingsPreviewAudio.play();
      status.textContent = "Playing preview…";
      elements.settingsPreviewAudio.addEventListener("ended", () => {
        status.textContent = "Preview finished.";
      }, { once: true });
    } catch (error) {
      if (error.name !== "NotAllowedError") throw error;
      status.textContent = "Preview ready. Press play below.";
    }
  } catch (error) {
    console.error("Could not create the Aria voice preview.", error);
    status.textContent = error.message || "Could not create preview.";
  } finally {
    buttons.forEach((previewButton) => {
      previewButton.disabled = false;
    });
  }
}

document.querySelectorAll("[data-preview-type]").forEach((button) => {
  button.addEventListener("click", () => {
    void previewSetting(button.dataset.previewType);
  });
});

async function persistSettings(settings, successMessage) {
  if (!isValid(settings)) {
    elements.saveStatus.textContent = "Please check the settings and try again.";
    return;
  }
  try {
    localStorage.setItem(storageKey, JSON.stringify(settings));
  } catch (error) {
    console.error("Aria settings could not be saved.", error);
    elements.saveStatus.textContent = "Could not save settings. Check browser storage permissions.";
    return;
  }
  try {
    const response = await fetch("/api/settings", {
      method: "PUT",
      headers: getManagerHeaders(),
      body: JSON.stringify(settings)
    });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      if (response.status === 401) {
        expireManagerSession();
        return;
      }
      throw new Error(error.detail || `Settings service returned ${response.status}.`);
    }
    elements.saveStatus.textContent = successMessage;
  } catch (error) {
    if (error instanceof TypeError) {
      elements.saveStatus.textContent = "Saved in this browser only. Start the voice service to sync call settings.";
      return;
    }
    console.error("Could not sync Aria settings.", error);
    elements.saveStatus.textContent = `Browser copy saved only. ${error.message}`;
  }
}

document.querySelector("#resetSettings").addEventListener("click", () => {
  const settings = { ...defaults };
  renderSettings(settings);
  void persistSettings(
    settings,
    "Defaults restored and saved. Speed and tone update from Aria's next response; other changes apply to the next call."
  );
});

const protectedViews = new Set(["manager", "call-history", "dataset", "settings", "support", "managers"]);
let managerIdentity;
let managerAuthReady = false;
let selectedCallId;

function showView() {
  const hash = window.location.hash || "#customer";
  let targetId = hash.slice(1);
  if (!document.getElementById(targetId)) targetId = "customer";
  if (targetId === "manager-login" && managerAuthReady && managerIdentity) {
    window.location.hash = "#manager";
    return;
  }
  if (protectedViews.has(targetId) && (!managerAuthReady || !managerIdentity)) {
    if (managerAuthReady) {
      window.location.hash = "#manager-login";
      return;
    }
    targetId = "manager-login";
  }
  const targetView = document.getElementById(targetId);
  document.querySelectorAll(".view").forEach((view) => view.classList.toggle("active-view", view === targetView));
  document.querySelectorAll(".nav-link").forEach((link) => link.classList.toggle("active", link.hash === hash));
  const label = document.querySelector(`.nav-link[href="${hash}"]`);
  document.querySelector("#crumb").textContent = label
    ? label.textContent.trim()
    : targetId === "customer"
      ? "Customer experience"
      : targetId === "manager-login"
        ? "Manager sign in"
        : "Overview";
  const publicView = targetId === "customer" || targetId === "manager-login";
  document.body.classList.toggle("public-view", publicView);
  document.querySelector("#managerSessionName").textContent = managerIdentity?.username || "";
  document.querySelector("#managerDisplayName").textContent = managerIdentity?.username || "Support manager";
  document.querySelector("#managerInitials").textContent = managerIdentity?.username?.slice(0, 2).toUpperCase() || "AM";
  document.querySelector("#managerLogout").hidden = publicView || !managerIdentity;
  document.querySelector(".save-bar").hidden = targetId !== "settings";
  if (targetId === "manager") void loadDashboardSummary();
  if (targetId === "settings") void loadRemoteSettings();
  if (targetId === "call-history") void loadCallHistory();
  if (targetId === "dataset") void loadDataset();
  if (targetId === "support") void loadHandoffs();
  if (targetId === "managers") void loadManagers();
}

window.addEventListener("hashchange", showView);
showView();

function expireManagerSession() {
  managerIdentity = undefined;
  managerAuthReady = true;
  if (window.location.hash !== "#manager-login") window.location.hash = "#manager-login";
  else showView();
}

async function checkManagerSession() {
  try {
    const response = await fetch("/api/auth/status");
    if (!response.ok) throw new Error(`Manager session check failed (${response.status}).`);
    const session = await response.json();
    if (session.authenticated) managerIdentity = session.manager;
  } catch (error) {
    console.error("Could not check the manager session.", error);
  } finally {
    managerAuthReady = true;
    showView();
  }
}

document.querySelector("#managerLoginForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const status = document.querySelector("#managerLoginStatus");
  status.textContent = "Signing in…";
  try {
    const response = await fetch("/api/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        username: document.querySelector("#managerUsername").value,
        password: document.querySelector("#managerPassword").value
      })
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail || "Could not sign in.");
    managerIdentity = result;
    managerAuthReady = true;
    document.querySelector("#managerPassword").value = "";
    status.textContent = "";
    window.location.hash = "#manager";
  } catch (error) {
    status.textContent = error.message;
  }
});

document.querySelector("#managerLogout").addEventListener("click", async () => {
  try {
    const response = await fetch("/api/auth/logout", { method: "POST" });
    if (!response.ok) throw new Error(`Sign out failed (${response.status}).`);
    managerIdentity = undefined;
    window.location.hash = "#customer";
  } catch (error) {
    console.error("Could not sign out the manager.", error);
  }
});

void checkManagerSession();

async function loadManagers() {
  const status = document.querySelector("#managerListStatus");
  const list = document.querySelector("#managerList");
  try {
    const response = await fetch("/api/managers");
    const result = await response.json();
    if (response.status === 401) {
      expireManagerSession();
      return;
    }
    if (!response.ok) throw new Error(result.detail || `Manager service returned ${response.status}.`);
    status.textContent = `${result.length} manager account${result.length === 1 ? "" : "s"}.`;
    list.replaceChildren();
    result.forEach((manager) => renderManagerRow(manager, list));
  } catch (error) {
    console.error("Could not load manager accounts.", error);
    status.textContent = error.message || "Could not load manager accounts.";
    list.replaceChildren();
  }
}

function renderManagerRow(manager, list) {
  const card = document.createElement("article");
  card.className = "manager-row panel-card";
  const details = document.createElement("div");
  details.className = "manager-row-details";
  const name = document.createElement("strong");
  name.textContent = manager.username;
  const created = document.createElement("small");
  created.textContent = `Created ${new Date(manager.created_at).toLocaleDateString()}`;
  details.append(name, created);
  card.append(details);

  if (manager.id === managerIdentity.id) {
    const current = document.createElement("span");
    current.className = "manager-current-label";
    current.textContent = "Signed in · your account";
    card.append(current);
    list.append(card);
    return;
  }

  const form = document.createElement("form");
  form.className = "manager-edit-form";
  const username = document.createElement("input");
  username.value = manager.username;
  username.minLength = 3;
  username.maxLength = 64;
  username.pattern = "[A-Za-z0-9._-]+";
  username.setAttribute("aria-label", `Username for ${manager.username}`);
  username.required = true;
  const password = document.createElement("input");
  password.type = "password";
  password.placeholder = "New password (optional)";
  password.minLength = 12;
  password.maxLength = 128;
  password.autocomplete = "new-password";
  password.setAttribute("aria-label", `New password for ${manager.username}`);
  const save = document.createElement("button");
  save.className = "button button-light";
  save.type = "submit";
  save.textContent = "Save changes";
  const remove = document.createElement("button");
  remove.className = "button button-danger";
  remove.type = "button";
  remove.textContent = "Remove";
  form.append(username, password, save, remove);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const changes = {};
    if (username.value !== manager.username) changes.username = username.value;
    if (password.value) changes.password = password.value;
    if (Object.keys(changes).length === 0) {
      document.querySelector("#managerListStatus").textContent = "Make a change before saving.";
      return;
    }
    save.disabled = true;
    try {
      const response = await fetch(`/api/managers/${manager.id}`, {
        method: "PUT",
        headers: getManagerHeaders(),
        body: JSON.stringify(changes)
      });
      const result = await response.json().catch(() => ({}));
      if (response.status === 401) {
        expireManagerSession();
        return;
      }
      if (!response.ok) throw new Error(result.detail || `Update failed (${response.status}).`);
      document.querySelector("#managerListStatus").textContent = `Updated ${result.username}.`;
      await loadManagers();
    } catch (error) {
      document.querySelector("#managerListStatus").textContent = error.message;
    } finally {
      save.disabled = false;
    }
  });
  remove.addEventListener("click", async () => {
    if (!window.confirm(`Remove manager ${manager.username}?`)) return;
    remove.disabled = true;
    try {
      const response = await fetch(`/api/managers/${manager.id}`, { method: "DELETE" });
      if (response.status === 401) {
        expireManagerSession();
        return;
      }
      if (!response.ok) {
        const result = await response.json().catch(() => ({}));
        throw new Error(result.detail || `Remove failed (${response.status}).`);
      }
      await loadManagers();
    } catch (error) {
      document.querySelector("#managerListStatus").textContent = error.message;
    } finally {
      remove.disabled = false;
    }
  });
  card.append(form);
  list.append(card);
}

document.querySelector("#managerCreateForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const status = document.querySelector("#managerCreateStatus");
  const form = event.currentTarget;
  const button = form.querySelector("button[type='submit']");
  button.disabled = true;
  status.textContent = "Creating manager…";
  try {
    const response = await fetch("/api/managers", {
      method: "POST",
      headers: getManagerHeaders(),
      body: JSON.stringify({
        username: document.querySelector("#newManagerUsername").value,
        password: document.querySelector("#newManagerPassword").value
      })
    });
    const result = await response.json().catch(() => ({}));
    if (response.status === 401) {
      expireManagerSession();
      return;
    }
    if (!response.ok) throw new Error(result.detail || `Create failed (${response.status}).`);
    form.reset();
    status.textContent = `Created manager ${result.username}.`;
    await loadManagers();
  } catch (error) {
    status.textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

document.querySelector("#refreshManagers").addEventListener("click", () => void loadManagers());

function formatCallTimestamp(value) {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString();
}

async function loadCallHistory() {
  const status = document.querySelector("#callHistoryStatus");
  const list = document.querySelector("#callHistoryList");
  try {
    const response = await fetch("/api/calls", { headers: getManagerHeaders() });
    if (response.status === 401) {
      expireManagerSession();
      return;
    }
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail || `Call history returned ${response.status}.`);
    list.replaceChildren();
    if (result.length === 0) {
      selectedCallId = undefined;
      document.querySelector("#callHistoryDetail").hidden = true;
      status.textContent = "No calls have been saved yet.";
      const empty = document.createElement("div");
      empty.className = "queue-empty";
      empty.textContent = "Completed calls will appear here.";
      list.append(empty);
      return;
    }
    status.textContent = `${result.length} saved call${result.length === 1 ? "" : "s"}.`;
    result.forEach((call) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "call-history-item";
      button.classList.toggle("is-selected", call.call_id === selectedCallId);
      button.dataset.callId = call.call_id;
      const heading = document.createElement("strong");
      heading.textContent = call.call_id;
      const timestamp = document.createElement("small");
      timestamp.textContent = formatCallTimestamp(call.started_at);
      const summary = document.createElement("span");
      summary.textContent = call.call_summary || "No summary recorded.";
      const outcome = document.createElement("small");
      outcome.textContent = `${call.customer_intent} · ${call.resolution_status}`;
      button.append(heading, timestamp, summary, outcome);
      list.append(button);
    });
    if (!selectedCallId || !result.some((call) => call.call_id === selectedCallId)) {
      selectedCallId = result[0].call_id;
    }
    void openCallRecord(selectedCallId);
  } catch (error) {
    console.error("Could not load call history.", error);
    status.textContent = "Could not load call history.";
    list.replaceChildren();
    const failure = document.createElement("div");
    failure.className = "queue-error";
    failure.textContent = error instanceof Error ? error.message : "Call history is unavailable.";
    list.append(failure);
  }
}

async function openCallRecord(callId) {
  const status = document.querySelector("#callHistoryStatus");
  try {
    const response = await fetch(`/api/calls/${encodeURIComponent(callId)}`, {
      headers: getManagerHeaders()
    });
    if (response.status === 401) {
      expireManagerSession();
      return;
    }
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail || `Call record returned ${response.status}.`);
    selectedCallId = result.record.call_id;
    document.querySelectorAll(".call-history-item").forEach((item) => {
      item.classList.toggle("is-selected", item.dataset.callId === selectedCallId);
    });
    document.querySelector("#callHistoryDetail").hidden = false;
    document.querySelector("#callHistoryTitle").textContent =
      `${result.record.call_id} · ${formatCallTimestamp(result.record.started_at)}`;
    document.querySelector("#callHistorySummary").textContent =
      result.record.call_summary || "No summary recorded.";
    document.querySelector("#callStructuredRecord").textContent =
      JSON.stringify(result.record, null, 2);

    const tools = document.querySelector("#callToolEvents");
    tools.replaceChildren();
    if (result.tool_events.length === 0) {
      tools.textContent = "No tools were used.";
    } else {
      result.tool_events.forEach((tool) => {
        const row = document.createElement("p");
        const time = document.createElement("time");
        time.dateTime = tool.timestamp;
        time.textContent = formatCallTimestamp(tool.timestamp);
        const name = document.createElement("strong");
        name.textContent = tool.tool_name;
        row.append(time, name);
        tools.append(row);
      });
    }

    const transcript = document.querySelector("#callTranscript");
    transcript.replaceChildren();
    if (result.transcript.length === 0) {
      transcript.textContent = "No transcript was captured for this call.";
    } else {
      result.transcript.forEach((entry) => {
        const row = document.createElement("article");
        row.className = "call-transcript-entry";
        const meta = document.createElement("div");
        const speaker = document.createElement("strong");
        speaker.textContent = entry.speaker;
        const time = document.createElement("time");
        time.dateTime = entry.timestamp;
        time.textContent = formatCallTimestamp(entry.timestamp);
        meta.append(speaker, time);
        const text = document.createElement("p");
        text.textContent = entry.text;
        row.append(meta, text);
        transcript.append(row);
      });
    }
  } catch (error) {
    console.error("Could not load the selected call record.", error);
    status.textContent = error instanceof Error ? error.message : "Call record is unavailable.";
  }
}

document.querySelector("#callHistoryList").addEventListener("click", (event) => {
  const button = event.target.closest("button[data-call-id]");
  if (button) void openCallRecord(button.dataset.callId);
});
document.querySelector("#refreshCallHistory").addEventListener("click", () => void loadCallHistory());

const callReasonLabels = {
  ORDER_INQUIRY: "Order inquiry",
  CANCEL_ORDER: "Order cancellation",
  HUMAN_SUPPORT: "Human support",
  POLICY_QUESTION: "Policy question",
  PRODUCT_OR_SERVICE_QUESTION: "Product or service question",
  UNKNOWN: "Other / not captured"
};

function formatCallReason(reason) {
  return callReasonLabels[reason] || reason.replaceAll("_", " ").toLowerCase();
}

async function loadDashboardSummary() {
  const status = document.querySelector("#dashboardStatus");
  status.textContent = "Loading call performance…";
  try {
    const response = await fetch("/api/dashboard/summary", { headers: getManagerHeaders() });
    if (response.status === 401) {
      expireManagerSession();
      return;
    }
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail || `Dashboard returned ${response.status}.`);

    document.querySelector("#dashboardCallsHandled").textContent = result.calls_handled;
    document.querySelector("#dashboardResolvedShare").textContent =
      `${Number(result.resolved_share_percent).toFixed(1)}%`;
    document.querySelector("#dashboardResolvedDetails").textContent =
      `${result.resolved_calls} of ${result.calls_handled} calls resolved`;
    document.querySelector("#dashboardFollowUpCount").textContent =
      result.calls_needing_follow_up;

    const reasons = document.querySelector("#dashboardTopReasons");
    reasons.replaceChildren();
    if (result.top_reasons.length === 0) {
      const empty = document.createElement("li");
      empty.className = "dashboard-followup-empty";
      empty.textContent = "No call reasons recorded yet.";
      reasons.append(empty);
    } else {
      result.top_reasons.forEach((reason) => {
        const row = document.createElement("li");
        const label = document.createElement("span");
        label.textContent = formatCallReason(reason.reason);
        const count = document.createElement("strong");
        count.textContent = reason.call_count;
        row.append(label, count);
        reasons.append(row);
      });
    }

    const followUps = document.querySelector("#dashboardFollowUps");
    followUps.replaceChildren();
    if (result.follow_up_calls.length === 0) {
      const empty = document.createElement("p");
      empty.className = "dashboard-followup-empty";
      empty.textContent = "No calls need follow-up.";
      followUps.append(empty);
    } else {
      result.follow_up_calls.forEach((call) => {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "dashboard-followup-item";
        button.dataset.callId = call.call_id;
        const heading = document.createElement("strong");
        heading.textContent = `${call.call_id} · ${call.resolution_status.replaceAll("_", " ")}`;
        const reason = document.createElement("small");
        reason.textContent = `${formatCallReason(call.customer_intent)} · ${formatCallTimestamp(call.started_at)}`;
        const summary = document.createElement("small");
        summary.textContent = call.call_summary || "No summary recorded.";
        button.append(heading, reason, summary);
        followUps.append(button);
      });
    }
    status.textContent = `${result.calls_handled} completed call${result.calls_handled === 1 ? "" : "s"} · ${result.calls_needing_follow_up} needing follow-up.`;
  } catch (error) {
    console.error("Could not load manager dashboard metrics.", error);
    status.textContent = error instanceof Error ? error.message : "Could not load call performance.";
  }
}

document.querySelector("#refreshDashboard").addEventListener("click", () => void loadDashboardSummary());
document.querySelector("#dashboardFollowUps").addEventListener("click", (event) => {
  const button = event.target.closest("button[data-call-id]");
  if (!button) return;
  selectedCallId = button.dataset.callId;
  window.location.hash = "#call-history";
});

let datasetOrders = [];
let selectedOrderId;
const datasetForm = document.querySelector("#datasetOrderForm");

function datasetField(name) {
  return datasetForm.elements.namedItem(name);
}

function resetDatasetEditor() {
  datasetForm.reset();
  selectedOrderId = undefined;
  datasetField("order_id").readOnly = false;
  document.querySelector("#datasetFormTitle").textContent = "Add an order";
  document.querySelector("#saveDatasetOrder").textContent = "Add order";
  document.querySelector("#cancelDatasetEdit").hidden = true;
}

function renderDatasetRows() {
  const rows = document.querySelector("#datasetOrderRows");
  rows.replaceChildren();
  if (datasetOrders.length === 0) {
    const row = document.createElement("tr");
    const empty = document.createElement("td");
    empty.colSpan = 7;
    empty.className = "dataset-empty";
    empty.textContent = "No orders in this dataset.";
    row.append(empty);
    rows.append(row);
    return;
  }

  datasetOrders.forEach((order) => {
    const row = document.createElement("tr");
    const values = [
      order.order_id,
      `${order.customer_name} · ${order.phone_last4}`,
      order.item,
      new Intl.NumberFormat(undefined, { style: "currency", currency: "INR", maximumFractionDigits: 0 })
        .format(order.value_rupees),
      order.payment_method,
      order.status
    ];
    values.forEach((value) => {
      const cell = document.createElement("td");
      cell.textContent = value;
      row.append(cell);
    });
    const actions = document.createElement("td");
    actions.className = "dataset-row-actions";
    const edit = document.createElement("button");
    edit.type = "button";
    edit.className = "button button-light";
    edit.dataset.action = "edit";
    edit.dataset.orderId = order.order_id;
    edit.textContent = "Edit";
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "button-danger";
    remove.dataset.action = "delete";
    remove.dataset.orderId = order.order_id;
    remove.textContent = "Delete";
    actions.append(edit, remove);
    row.append(actions);
    rows.append(row);
  });
}

async function loadDataset() {
  const status = document.querySelector("#datasetStatus");
  try {
    const response = await fetch("/api/orders", { headers: getManagerHeaders() });
    if (response.status === 401) {
      expireManagerSession();
      return;
    }
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail || `Dataset request returned ${response.status}.`);
    datasetOrders = result;
    renderDatasetRows();
    status.textContent = `${result.length} order record${result.length === 1 ? "" : "s"} loaded.`;
  } catch (error) {
    console.error("Could not load the order dataset.", error);
    status.textContent = error instanceof Error ? error.message : "Could not load the order dataset.";
    datasetOrders = [];
    renderDatasetRows();
  }
}

function editDatasetOrder(orderId) {
  const order = datasetOrders.find((candidate) => candidate.order_id === orderId);
  if (!order) return;
  selectedOrderId = order.order_id;
  datasetField("order_id").value = order.order_id;
  datasetField("order_id").readOnly = true;
  datasetField("customer_name").value = order.customer_name;
  datasetField("phone_last4").value = order.phone_last4;
  datasetField("item").value = order.item;
  datasetField("value_rupees").value = order.value_rupees;
  datasetField("payment_method").value = order.payment_method;
  datasetField("status").value = order.status;
  datasetField("notes").value = order.notes;
  datasetField("delivered_days_ago").value = order.delivered_days_ago ?? "";
  document.querySelector("#datasetFormTitle").textContent = `Edit order ${order.order_id}`;
  document.querySelector("#saveDatasetOrder").textContent = "Save changes";
  document.querySelector("#cancelDatasetEdit").hidden = false;
}

function datasetFormPayload() {
  return {
    order_id: datasetField("order_id").value.trim(),
    customer_name: datasetField("customer_name").value.trim(),
    phone_last4: datasetField("phone_last4").value.trim(),
    item: datasetField("item").value.trim(),
    value_rupees: Number(datasetField("value_rupees").value),
    payment_method: datasetField("payment_method").value,
    status: datasetField("status").value,
    notes: datasetField("notes").value.trim(),
    delivered_days_ago: datasetField("delivered_days_ago").value === ""
      ? null
      : Number(datasetField("delivered_days_ago").value)
  };
}

datasetForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!datasetForm.reportValidity()) return;
  const submit = document.querySelector("#saveDatasetOrder");
  const status = document.querySelector("#datasetStatus");
  const payload = datasetFormPayload();
  const editingId = selectedOrderId;
  submit.disabled = true;
  try {
    const response = await fetch(
      editingId ? `/api/orders/${encodeURIComponent(editingId)}` : "/api/orders",
      {
        method: editingId ? "PUT" : "POST",
        headers: getManagerHeaders(),
        body: JSON.stringify(editingId
          ? Object.fromEntries(Object.entries(payload).filter(([key]) => key !== "order_id"))
          : payload)
      }
    );
    const result = await response.json();
    if (response.status === 401) {
      expireManagerSession();
      return;
    }
    if (!response.ok) throw new Error(result.detail || `Could not save order (${response.status}).`);
    resetDatasetEditor();
    await loadDataset();
    status.textContent = editingId ? `Order ${editingId} updated.` : `Order ${payload.order_id} added.`;
  } catch (error) {
    console.error("Could not save the order dataset record.", error);
    status.textContent = error instanceof Error ? error.message : "Could not save the order.";
  } finally {
    submit.disabled = false;
  }
});

document.querySelector("#datasetOrderRows").addEventListener("click", async (event) => {
  const button = event.target.closest("button[data-action]");
  if (!button) return;
  const orderId = button.dataset.orderId;
  if (button.dataset.action === "edit") {
    editDatasetOrder(orderId);
    return;
  }
  if (!window.confirm(`Delete order ${orderId} from the dataset?`)) return;
  const status = document.querySelector("#datasetStatus");
  button.disabled = true;
  try {
    const response = await fetch(`/api/orders/${encodeURIComponent(orderId)}`, {
      method: "DELETE",
      headers: getManagerHeaders()
    });
    if (response.status === 401) {
      expireManagerSession();
      return;
    }
    if (!response.ok) {
      const result = await response.json();
      throw new Error(result.detail || `Could not delete order (${response.status}).`);
    }
    if (selectedOrderId === orderId) resetDatasetEditor();
    await loadDataset();
    status.textContent = `Order ${orderId} deleted.`;
  } catch (error) {
    console.error("Could not delete the order dataset record.", error);
    status.textContent = error instanceof Error ? error.message : "Could not delete the order.";
    button.disabled = false;
  }
});

document.querySelector("#newDatasetOrder").addEventListener("click", resetDatasetEditor);
document.querySelector("#cancelDatasetEdit").addEventListener("click", resetDatasetEditor);
document.querySelector("#refreshDataset").addEventListener("click", () => void loadDataset());
document.querySelector("#resetDataset").addEventListener("click", async (event) => {
  if (!window.confirm("Replace the current dataset with the original default sample orders?")) return;
  const button = event.currentTarget;
  const status = document.querySelector("#datasetStatus");
  button.disabled = true;
  try {
    const response = await fetch("/api/orders/reset", {
      method: "POST",
      headers: getManagerHeaders()
    });
    const result = await response.json();
    if (response.status === 401) {
      expireManagerSession();
      return;
    }
    if (!response.ok) throw new Error(result.detail || `Reset failed (${response.status}).`);
    resetDatasetEditor();
    await loadDataset();
    status.textContent = `Restored ${result.length} default sample orders.`;
  } catch (error) {
    console.error("Could not reset the order dataset.", error);
    status.textContent = error instanceof Error ? error.message : "Could not reset the dataset.";
  } finally {
    button.disabled = false;
  }
});

const callButton = document.querySelector("#startCall");
const callNote = document.querySelector("#callNote");
let activeRoom;
let microphone;
let connecting = false;
let agentWaitTimer;
let responseWaitTimer;
let responsePending = false;
let supportRoom;
let supportMicrophone;
let activeHandoffId;

function withTimeout(promise, milliseconds, message) {
  let timeoutId;
  const timeout = new Promise((_, reject) => {
    timeoutId = window.setTimeout(() => {
      const error = new Error(message);
      error.name = "TimeoutError";
      reject(error);
    }, milliseconds);
  });
  return Promise.race([promise, timeout]).finally(() => window.clearTimeout(timeoutId));
}

function createLocalMicrophone() {
  let timedOut = false;
  let timeoutId;
  const trackPromise = createLocalAudioTrack({
    echoCancellation: true,
    noiseSuppression: true,
    autoGainControl: true
  });
  trackPromise.then((track) => {
    if (timedOut) track.stop();
  }, () => {});
  const permissionTimeout = new Promise((_, reject) => {
    timeoutId = window.setTimeout(() => {
      timedOut = true;
      const error = new Error("Microphone permission timed out. Allow microphone access in your browser, then try again.");
      error.name = "TimeoutError";
      reject(error);
    }, 20000);
  });
  return Promise.race([trackPromise, permissionTimeout]).finally(() => window.clearTimeout(timeoutId));
}

function microphoneErrorMessage(error) {
  if (error?.name === "NotAllowedError" || error?.name === "PermissionDeniedError" || error?.name === "SecurityError") {
    return "Microphone access is blocked. Allow microphone access for this site in your browser settings, then try again.";
  }
  if (error?.name === "NotFoundError" || error?.name === "DevicesNotFoundError") {
    return "No microphone was found. Connect a microphone and try again.";
  }
  if (error?.name === "NotReadableError" || error?.name === "TrackStartError") {
    return "The microphone is unavailable or being used by another app. Check it and try again.";
  }
  return error instanceof Error
    ? error.message
    : "Could not access the microphone. Check its connection and browser permissions.";
}

function callErrorMessage(error) {
  const message = error instanceof Error ? error.message : "";
  if (error?.name === "NotAllowedError"
    || error?.name === "PermissionDeniedError"
    || error?.name === "SecurityError"
    || error?.name === "NotFoundError"
    || error?.name === "DevicesNotFoundError"
    || error?.name === "NotReadableError"
    || error?.name === "TrackStartError") {
    return microphoneErrorMessage(error);
  }
  if (/livekit is not configured|voice service|speech service|voice provider/i.test(message)) {
    return "Aria's voice service is unavailable right now. Please try again later.";
  }
  if (error?.name === "ConnectionError" || /signal connection|invalid api key/i.test(message)) {
    return "Aria couldn't connect to the voice service. Please try again later.";
  }
  if (error?.name === "TimeoutError") return message;
  if (error?.name === "TypeError" || /failed to fetch|networkerror/i.test(message)) {
    return "Could not reach Aria's voice service. Check your connection and try again.";
  }
  return message || "Could not start the call. Please try again.";
}

function clearResponseWait() {
  window.clearTimeout(responseWaitTimer);
  responseWaitTimer = undefined;
}

function waitForAriaResponse(room) {
  if (!responsePending || responseWaitTimer) return;
  responseWaitTimer = window.setTimeout(() => {
    responseWaitTimer = undefined;
    if (activeRoom === room && responsePending) {
      void endCall(
        "Aria couldn't respond. The voice service may be unavailable; please try again later.",
        true
      );
    }
  }, 30000);
}

async function fetchWithTimeout(url, options, milliseconds, message) {
  const controller = new AbortController();
  let timeoutId;
  const timeout = new Promise((_, reject) => {
    timeoutId = window.setTimeout(() => {
      controller.abort();
      const error = new Error(message);
      error.name = "TimeoutError";
      reject(error);
    }, milliseconds);
  });
  try {
    return await Promise.race([
      fetch(url, { ...options, signal: controller.signal }),
      timeout
    ]);
  } finally {
    window.clearTimeout(timeoutId);
  }
}

const handoffReasonLabels = {
  damaged_delivery: "Damaged or defective delivery",
  customer_requested: "Customer requested a person",
  out_of_policy: "Question outside published policy"
};

async function loadHandoffs() {
  const status = document.querySelector("#supportQueueStatus");
  const queue = document.querySelector("#supportQueue");
  try {
    const response = await fetch("/api/handoffs", { headers: getManagerHeaders() });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      if (response.status === 401) {
        expireManagerSession();
      } else {
        throw new Error(error.detail || `Support queue returned ${response.status}.`);
      }
      queue.replaceChildren();
      return;
    }
    const handoffs = await response.json();
    queue.replaceChildren();
    if (handoffs.length === 0) {
      status.textContent = "No customers are waiting for a human support agent.";
      const empty = document.createElement("div");
      empty.className = "queue-empty";
      empty.textContent = "New requests will appear here.";
      queue.append(empty);
      return;
    }
    status.textContent = `${handoffs.length} customer${handoffs.length === 1 ? "" : "s"} waiting for support.`;
    handoffs.forEach((handoff) => {
      const item = document.createElement("article");
      item.className = "queue-item";
      const copy = document.createElement("div");
      copy.className = "queue-item-copy";
      const reason = document.createElement("strong");
      reason.textContent = handoffReasonLabels[handoff.reason] || "Human support requested";
      const customerAndOrder = document.createElement("small");
      const orderDetails = [
        handoff.order_id,
        handoff.order_item,
        handoff.order_status
      ].filter(Boolean).join(" · ");
      customerAndOrder.textContent = `Customer: ${handoff.customer_name || "Not verified"} · Order: ${orderDetails || "Not verified"}`;
      const summary = document.createElement("small");
      summary.textContent = `${handoff.summary} · Requested ${new Date(`${handoff.created_at}Z`).toLocaleTimeString()}`;
      copy.append(reason, customerAndOrder, summary);
      const badge = document.createElement("span");
      badge.className = `queue-badge ${handoff.status}`;
      badge.textContent = handoff.status === "pending" ? "WAITING" : handoff.status.toUpperCase();
      const button = document.createElement("button");
      button.type = "button";
      button.className = "button button-dark";
      button.dataset.handoffId = handoff.handoff_id;
      button.textContent = supportRoom ? "Already on a call" : handoff.status === "pending" ? "Join call" : "Reconnect";
      button.disabled = Boolean(supportRoom);
      item.append(copy, badge, button);
      queue.append(item);
    });
  } catch (error) {
    console.error("Could not load the LiveKit support queue.", error);
    status.textContent = "Could not load support requests.";
    queue.replaceChildren();
    const failure = document.createElement("div");
    failure.className = "queue-error";
    failure.textContent = error.message;
    queue.append(failure);
  }
}

async function joinSupportCall(handoffId) {
  const status = document.querySelector("#supportQueueStatus");
  status.textContent = "Connecting to the customer…";
  let newMicrophone;
  let newRoom;
  try {
    const response = await fetchWithTimeout(
      `/api/handoffs/${encodeURIComponent(handoffId)}/join`,
      { method: "POST", headers: getManagerHeaders() },
      10000,
      "The support service did not respond. Please try again."
    );
    const sessionInfo = await withTimeout(
      response.json(),
      5000,
      "The support service returned no response. Please try again."
    );
    if (response.status === 401) {
      expireManagerSession();
      return;
    }
    if (!response.ok) throw new Error(sessionInfo.detail || "Could not join the support call.");

    newMicrophone = await createLocalMicrophone();
    newRoom = new Room({ adaptiveStream: true, dynacast: true });
    newRoom.on(RoomEvent.TrackSubscribed, (track) => {
      if (track.kind !== Track.Kind.Audio) return;
      const audio = track.attach();
      audio.dataset.ariaAudio = "true";
      document.body.append(audio);
    });
    newRoom.on(RoomEvent.Disconnected, () => {
      if (supportRoom !== newRoom) return;
      supportRoom = undefined;
      if (supportMicrophone) {
        supportMicrophone.stop();
        supportMicrophone = undefined;
      }
      document.querySelector("#supportCallCard").hidden = true;
      document.querySelector("#supportQueueStatus").textContent = "The customer call disconnected.";
      document.querySelectorAll("audio[data-aria-audio]").forEach((audio) => audio.remove());
    });
    await withTimeout(
      newRoom.connect(sessionInfo.url, sessionInfo.token),
      15000,
      "Could not connect to the customer call. Check the support service and your network."
    );
    await withTimeout(
      newRoom.localParticipant.publishTrack(newMicrophone),
      15000,
      "Could not connect your microphone to the customer call."
    );
    supportRoom = newRoom;
    supportMicrophone = newMicrophone;
    activeHandoffId = handoffId;
    document.querySelector("#supportCallCard").hidden = false;
    document.querySelector("#supportCallNote").textContent = "Your microphone is connected. Aria will hand over when you join.";
    await loadHandoffs();
  } catch (error) {
    if (newMicrophone) newMicrophone.stop();
    if (newRoom) await newRoom.disconnect();
    console.error("Could not connect to the customer support call.", error);
    status.textContent = callErrorMessage(error);
  }
}

async function leaveSupportCall() {
  const room = supportRoom;
  const handoffId = activeHandoffId;
  supportRoom = undefined;
  supportMicrophone?.stop();
  supportMicrophone = undefined;
  activeHandoffId = undefined;
  if (room) await room.disconnect();
  document.querySelector("#supportCallCard").hidden = true;
  document.querySelectorAll("audio[data-aria-audio]").forEach((audio) => audio.remove());
  if (handoffId) {
    const response = await fetch(`/api/handoffs/${encodeURIComponent(handoffId)}/close`, {
      method: "POST",
      headers: getManagerHeaders()
    });
    if (response.status === 401) {
      expireManagerSession();
      return;
    }
    if (!response.ok && response.status !== 404) {
      const error = await response.json().catch(() => ({}));
      throw new Error(error.detail || `Could not close the support request (${response.status}).`);
    }
  }
  await loadHandoffs();
}

document.querySelector("#supportQueue").addEventListener("click", (event) => {
  const button = event.target.closest("button[data-handoff-id]");
  if (button) joinSupportCall(button.dataset.handoffId);
});
document.querySelector("#refreshHandoffs").addEventListener("click", loadHandoffs);
document.querySelector("#leaveSupportCall").addEventListener("click", () => {
  leaveSupportCall().catch((error) => {
    console.error("Could not leave the support call.", error);
    document.querySelector("#supportCallNote").textContent = error.message;
  });
});
window.setInterval(() => {
  if (window.location.hash === "#support") loadHandoffs();
  if (window.location.hash === "#call-history") loadCallHistory();
}, 8000);

function setCallState(isConnected, message, isError = false) {
  callButton.textContent = isConnected ? "End call" : "Start a call";
  callButton.append(document.createTextNode(isConnected ? "" : " ↗"));
  callButton.dataset.connected = String(isConnected);
  callButton.disabled = false;
  callNote.textContent = message;
  callNote.classList.toggle("is-error", isError);
  if (!isConnected) {
    setVoiceActivity(undefined);
    resetAgentTranscript();
  }
}

const agentTranscriptRows = new Map();

function setVoiceActivity(state) {
  const customerPage = document.querySelector(".customer-page");
  const activity = document.querySelector("#voiceActivity");
  const label = document.querySelector("#voiceActivityLabel");
  customerPage.classList.toggle("aria-speaking", state === "agent-speaking");
  customerPage.classList.toggle("customer-speaking", state === "customer-speaking");
  activity.classList.toggle("is-agent-speaking", state === "agent-speaking");
  activity.classList.toggle("is-customer-speaking", state === "customer-speaking");
  activity.hidden = !state;
  label.textContent = state === "agent-speaking"
    ? "Aria is speaking"
    : state === "customer-speaking"
      ? "Listening to you"
      : "Aria is listening";
}

function resetAgentTranscript() {
  agentTranscriptRows.clear();
  document.querySelector("#ariaTranscript").replaceChildren();
  document.querySelector("#ariaTranscriptPanel").hidden = true;
}

function resetCustomerHandoff() {
  document.querySelector("#customerHandoffCard").hidden = true;
  document.querySelector("#customerHandoffStatus").textContent = "";
  document.querySelector("#customerHandoffReason").textContent = "";
  document.querySelector("#customerHandoffSummary").textContent = "";
}

function renderCustomerHandoff(event) {
  const card = document.querySelector("#customerHandoffCard");
  card.hidden = false;
  document.querySelector("#customerHandoffStatus").textContent = event.type === "connected"
    ? "A representative has joined and is taking over."
    : "A representative has been requested. Please stay on the call.";
  document.querySelector("#customerHandoffReason").textContent =
    handoffReasonLabels[event.reason] || "Human support requested";
  document.querySelector("#customerHandoffSummary").textContent =
    typeof event.summary === "string" ? event.summary : "Your concern has been shared with the support team.";
}

function renderAgentTranscription(segments, participant) {
  if (!participant?.isAgent || !Array.isArray(segments)) return;
  const transcript = document.querySelector("#ariaTranscript");
  for (const segment of segments) {
    const text = segment.text?.trim();
    if (!text) continue;
    let row = agentTranscriptRows.get(segment.id);
    if (!row) {
      row = document.createElement("p");
      row.className = "transcript-line";
      row.dataset.segmentId = segment.id;
      agentTranscriptRows.set(segment.id, row);
      transcript.append(row);
    }
    row.textContent = text;
    row.classList.toggle("is-final", Boolean(segment.final));
  }
  while (agentTranscriptRows.size > 8) {
    const oldestId = agentTranscriptRows.keys().next().value;
    agentTranscriptRows.get(oldestId)?.remove();
    agentTranscriptRows.delete(oldestId);
  }
  document.querySelector("#ariaTranscriptPanel").hidden = agentTranscriptRows.size === 0;
  transcript.scrollTop = transcript.scrollHeight;
}

async function endCall(
  message = "Your call has ended. Thank you for speaking with Aria.",
  isError = false
) {
  window.clearTimeout(agentWaitTimer);
  agentWaitTimer = undefined;
  clearResponseWait();
  responsePending = false;
  if (microphone) {
    microphone.stop();
    microphone = undefined;
  }
  if (activeRoom) {
    const room = activeRoom;
    activeRoom = undefined;
    try {
      await withTimeout(room.disconnect(), 5000, "Call cleanup timed out.");
    } catch (error) {
      console.error("Could not cleanly disconnect the voice call.", error);
    }
  }
  document.querySelectorAll("audio[data-aria-audio]").forEach((audio) => audio.remove());
  setCallState(false, message, isError);
}

callButton.addEventListener("click", async () => {
  if (activeRoom) {
    if (!activeRoom.canPlaybackAudio) {
      try {
        await activeRoom.startAudio();
        callButton.textContent = "End call";
        callNote.textContent = "Audio enabled. Speak naturally with Aria.";
      } catch (error) {
        console.error("Could not enable Aria's audio playback.", error);
        callNote.textContent = "Could not enable Aria's audio. Check your browser sound settings and try again.";
        callNote.classList.add("is-error");
      }
      return;
    }
    await endCall();
    return;
  }
  if (connecting) return;

  connecting = true;
  callButton.disabled = true;
  callButton.textContent = "Connecting…";
  callNote.textContent = "Please allow microphone access to speak with Aria.";
  callNote.classList.remove("is-error");
  clearResponseWait();
  responsePending = false;

  try {
    resetAgentTranscript();
    resetCustomerHandoff();
    setVoiceActivity(undefined);
    microphone = await createLocalMicrophone();
    const response = await fetchWithTimeout(
      "/api/session",
      { method: "POST" },
      10000,
      "Aria's voice service did not respond. Please try again later."
    );
    const sessionInfo = await withTimeout(
      response.json(),
      5000,
      "Aria's voice service returned no response. Please try again."
    );
    if (!response.ok) throw new Error(sessionInfo.detail || "Could not start the voice service.");

    const room = new Room({ adaptiveStream: true, dynacast: true });
    activeRoom = room;
    let agentJoined = false;
    room.on(RoomEvent.ParticipantConnected, (participant) => {
      if (activeRoom !== room || !participant.isAgent) return;
      agentJoined = true;
      window.clearTimeout(agentWaitTimer);
      agentWaitTimer = undefined;
      if (room.canPlaybackAudio) callNote.textContent = "Aria joined. Speak naturally.";
      setVoiceActivity("listening");
    });
    room.on(RoomEvent.ActiveSpeakersChanged, (speakers) => {
      if (activeRoom !== room || !agentJoined) return;
      const customerSpeaking = speakers.some(
        (speaker) => speaker.identity === room.localParticipant.identity
      );
      const agentSpeaking = speakers.some((speaker) => speaker.isAgent);
      if (customerSpeaking) {
        responsePending = true;
        clearResponseWait();
        setVoiceActivity("customer-speaking");
      } else if (agentSpeaking) {
        responsePending = false;
        clearResponseWait();
        setVoiceActivity("agent-speaking");
      } else {
        waitForAriaResponse(room);
        setVoiceActivity("listening");
      }
    });
    room.on(RoomEvent.TranscriptionReceived, (segments, participant) => {
      if (activeRoom === room) renderAgentTranscription(segments, participant);
    });
    const updateAudioPlaybackStatus = () => {
      if (activeRoom !== room) return;
      if (!room.canPlaybackAudio) {
        callButton.textContent = "Enable audio";
        callNote.textContent = "Your browser is blocking Aria's audio. Select Enable audio to hear her.";
      } else if (callButton.textContent === "Enable audio") {
        callButton.textContent = "End call";
        callNote.textContent = "You're connected. Speak naturally; Aria is listening.";
      }
    };
    room.on(RoomEvent.AudioPlaybackStatusChanged, updateAudioPlaybackStatus);
    room.on(RoomEvent.TrackSubscribed, (track) => {
      if (track.kind !== Track.Kind.Audio) return;
      const audio = track.attach();
      audio.dataset.ariaAudio = "true";
      document.body.append(audio);
    });
    room.on(RoomEvent.DataReceived, (payload, _participant, _kind, topic) => {
      if (topic === "aria.call_error") {
        const event = JSON.parse(new TextDecoder().decode(payload));
        void endCall(
          typeof event.message === "string"
            ? event.message
            : "Aria's voice service is unavailable right now. Please try again later.",
          true
        );
        return;
      }
      if (topic === "aria.handoff") {
        const event = JSON.parse(new TextDecoder().decode(payload));
        if (event.type === "requested" || event.type === "connected") {
          renderCustomerHandoff(event);
        }
        return;
      }
      if (topic !== "aria.call_end") return;
      const event = JSON.parse(new TextDecoder().decode(payload));
      if (event.type === "inactive") {
        endCall("Aria has ended the call after a quiet moment. You're welcome to call again anytime.");
      }
    });
    room.on(RoomEvent.Disconnected, () => {
      if (activeRoom === room) {
        window.clearTimeout(agentWaitTimer);
        agentWaitTimer = undefined;
        clearResponseWait();
        responsePending = false;
        activeRoom = undefined;
        if (microphone) {
          microphone.stop();
          microphone = undefined;
        }
        setCallState(false, "The call disconnected. You can start another call whenever you're ready.", true);
      }
    });
    await withTimeout(
      room.connect(sessionInfo.url, sessionInfo.token),
      15000,
      "Could not connect to Aria's call. Check your network and try again."
    );
    await withTimeout(
      room.localParticipant.publishTrack(microphone),
      15000,
      "Could not connect your microphone to Aria's call. Check your microphone and network."
    );
    connecting = false;
    callButton.dataset.connected = "true";
    callButton.textContent = "End call";
    callButton.disabled = false;
    callNote.textContent = "Connected. Waiting for Aria to join…";
    agentWaitTimer = window.setTimeout(() => {
      if (activeRoom !== room || agentJoined) return;
      callNote.textContent = "Aria's voice service is taking longer than expected to join. Checking the connection…";
      agentWaitTimer = window.setTimeout(() => {
        if (activeRoom === room && !agentJoined) {
          void endCall(
            "Aria's voice service could not connect. Please try again later or contact support.",
            true
          );
        }
      }, 10000);
    }, 10000);
    const agentParticipant = [...room.remoteParticipants.values()].find((participant) => participant.isAgent);
    if (agentParticipant) {
      agentJoined = true;
      window.clearTimeout(agentWaitTimer);
      agentWaitTimer = undefined;
      callNote.textContent = "Aria joined. Speak naturally; she is listening.";
      setVoiceActivity("listening");
    }
    updateAudioPlaybackStatus();
  } catch (error) {
    console.error("Could not start the Aria voice call.", error);
    await endCall(callErrorMessage(error), true);
  } finally {
    connecting = false;
  }
});
