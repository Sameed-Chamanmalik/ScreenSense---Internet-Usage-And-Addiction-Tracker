/**
 * ScreenSense Collector - Popup Controller
 * Compliant with Chrome Extension Manifest V3 CSP (no inline scripts)
 */

const DEFAULT_SERVER = "http://127.0.0.1:5000";

let persistentUuid = "";

function normalizeServer(raw) {
  let s = (raw || DEFAULT_SERVER).trim().replace(/\/$/, "");
  if (!/^https?:\/\//i.test(s)) {
    s = "http://" + s;
  }
  return s;
}

function normalizeToken(raw) {
  return (raw || "").replace("🔑", "").trim().toUpperCase();
}

async function loadConfig() {
  let localData = {};
  let syncData = {};
  try {
    localData = await new Promise(r => chrome.storage.local.get(["server", "token", "lastDomain", "device_uuid"], r));
  } catch (e) {}
  try {
    if (chrome.storage.sync) {
      syncData = await new Promise(r => chrome.storage.sync.get(["server", "token", "device_uuid"], r));
    }
  } catch (e) {}

  const server = localData.server || syncData.server || DEFAULT_SERVER;
  const token = localData.token || syncData.token || "";
  let devUuid = localData.device_uuid || syncData.device_uuid || "";
  if (!devUuid) {
    devUuid = "LAPTOP-" + Math.random().toString(36).substring(2, 10).toUpperCase();
    chrome.storage.local.set({ device_uuid: devUuid });
    try { if (chrome.storage.sync) chrome.storage.sync.set({ device_uuid: devUuid }); } catch (e) {}
  }
  persistentUuid = devUuid;

  return { server, token, persistentUuid: devUuid, lastDomain: localData.lastDomain || "" };
}

async function saveConfig(server, token, deviceUuid) {
  const data = { server, token };
  if (deviceUuid) data.device_uuid = deviceUuid;
  try {
    await new Promise(r => chrome.storage.local.set(data, r));
  } catch (e) {}
  try {
    if (chrome.storage.sync) {
      await new Promise(r => chrome.storage.sync.set(data, r));
    }
  } catch (e) {}
  try {
    chrome.runtime.sendMessage({ action: "CONFIG_UPDATED", server, token });
  } catch (e) {}
}

async function verify(server, token, showFeedback = true) {
  const msgEl = document.getElementById("msg");
  const statusEl = document.getElementById("connStatus");

  server = normalizeServer(server);
  token = normalizeToken(token);

  if (!token) {
    if (showFeedback && msgEl) {
      msgEl.className = "msg err";
      msgEl.textContent = "Please enter a valid Device Token.";
    }
    if (statusEl) statusEl.innerHTML = '<span class="dot off"></span> Missing Token';
    return;
  }

  if (showFeedback && msgEl) {
    msgEl.className = "msg";
    msgEl.textContent = "Connecting to ScreenSense server...";
  }

  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 4000);

  try {
    const res = await fetch(server + "/api/device/ping", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Device-Token": token
      },
      body: JSON.stringify({ battery: 100, active_app: "Chrome Extension", screen_on: true }),
      signal: controller.signal
    });
    clearTimeout(timer);

    const data = await res.json().catch(() => ({}));
    if (res.ok) {
      await saveConfig(server, token, persistentUuid);
      chrome.storage.local.set({ server, token }, () => {
        if (statusEl) statusEl.innerHTML = '<span class="dot on"></span> Active & Streaming';
        if (showFeedback && msgEl) {
          msgEl.className = "msg ok";
          msgEl.textContent = "✓ Connected to " + (data.device || "device") + "!";
        }
      });
    } else {
      if (statusEl) statusEl.innerHTML = '<span class="dot off"></span> Invalid Token';
      if (showFeedback && msgEl) {
        msgEl.className = "msg err";
        msgEl.textContent = data.error || "Token not recognized by ScreenSense server.";
      }
    }
  } catch (e) {
    clearTimeout(timer);
    if (statusEl) statusEl.innerHTML = '<span class="dot warn"></span> Server Offline';
    if (showFeedback && msgEl) {
      msgEl.className = "msg warn";
      msgEl.textContent = "Saved! Cannot connect to " + server + ". Make sure Flask is running on port 5000.";
    }
  }
}

document.addEventListener("DOMContentLoaded", async () => {
  const serverInput = document.getElementById("server");
  const tokenInput = document.getElementById("token");
  const pairCodeInput = document.getElementById("pairCode");
  const btnConfirmPair = document.getElementById("btnConfirmPair");
  const saveBtn = document.getElementById("save");
  const testPingBtn = document.getElementById("testPing");
  const activeDomainEl = document.getElementById("activeDomain");
  const statusEl = document.getElementById("connStatus");
  const msgEl = document.getElementById("msg");

  // Query active tab host
  try {
    chrome.tabs.query({ active: true, currentWindow: true }, (tabs) => {
      if (tabs && tabs[0] && tabs[0].url) {
        try {
          const u = new URL(tabs[0].url);
          if (u.protocol.startsWith("http")) {
            const host = u.hostname.replace(/^www\./, "");
            if (activeDomainEl) activeDomainEl.textContent = host;
          }
        } catch (e) {}
      }
    });
  } catch (e) {}

  // Load saved configuration from storage
  const cfg = await loadConfig();
  const server = cfg.server;
  const token = cfg.token;
  persistentUuid = cfg.persistentUuid;

  chrome.storage.local.get(["server", "token", "lastDomain", "device_uuid"], async s => {
    if (s && s.device_uuid) {
      persistentUuid = s.device_uuid;
    } else {
      chrome.storage.local.set({ device_uuid: persistentUuid });
    }
  });

  if (serverInput) serverInput.value = server;
  if (tokenInput) tokenInput.value = token;

  if (cfg.lastDomain && activeDomainEl && activeDomainEl.textContent === "—") {
    activeDomainEl.textContent = cfg.lastDomain;
  }

  if (token) {
    if (statusEl) statusEl.innerHTML = '<span class="dot on"></span> Configured';
    verify(server, token, false);
  }

  // Auto-save changes immediately so inputs are never lost
  const persist = async () => {
    const s = normalizeServer(serverInput ? serverInput.value : "");
    const t = normalizeToken(tokenInput ? tokenInput.value : "");
    await saveConfig(s, t, persistentUuid);
    chrome.storage.local.set({ server: s, token: t });
  };

  if (serverInput) serverInput.addEventListener("input", persist);
  if (tokenInput) {
    tokenInput.addEventListener("input", persist);
    tokenInput.addEventListener("change", persist);
  }

  // 6-digit Pairing flow
  if (btnConfirmPair) {
    btnConfirmPair.addEventListener("click", async () => {
      const code = (pairCodeInput ? pairCodeInput.value : "").trim();
      const server = normalizeServer(serverInput ? serverInput.value : "");

      if (!code || code.length !== 6) {
        if (msgEl) {
          msgEl.className = "msg err";
          msgEl.textContent = "Please enter a valid 6-digit pairing code.";
        }
        return;
      }

      if (msgEl) {
        msgEl.className = "msg";
        msgEl.textContent = "Pairing with ScreenSense...";
      }

      if (!persistentUuid) {
        const stored = await chrome.storage.local.get(["device_uuid"]);
        persistentUuid = stored.device_uuid || ("LAPTOP-" + Math.random().toString(36).substring(2, 10).toUpperCase());
        chrome.storage.local.set({ device_uuid: persistentUuid });
      }

      try {
        const res = await fetch(server + "/api/pairing/confirm", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            code: code,
            device_name: "Laptop Browser",
            device_uuid: persistentUuid,
            os_version: navigator.platform || "Desktop"
          })
        });
        const data = await res.json().catch(() => ({}));
        if (res.ok && data.ok) {
          if (tokenInput) tokenInput.value = data.device_token;
          await saveConfig(server, data.device_token, persistentUuid);
          chrome.storage.local.set({ server, token: data.device_token, device_uuid: persistentUuid }, () => {
            if (msgEl) {
              msgEl.className = "msg ok";
              msgEl.textContent = "✓ Paired to " + data.child_name + "! Token: " + data.device_token;
            }
            verify(server, data.device_token, false);
          });
        } else {
          if (msgEl) {
            msgEl.className = "msg err";
            msgEl.textContent = data.error || "Failed to pair with code.";
          }
        }
      } catch (e) {
        if (msgEl) {
          msgEl.className = "msg warn";
          msgEl.textContent = "Cannot reach server at " + s + ". Ensure Flask is running.";
        }
      }
    });
  }

  // Save button
  if (saveBtn) {
    saveBtn.addEventListener("click", async () => {
      const s = normalizeServer(serverInput ? serverInput.value : "");
      const t = normalizeToken(tokenInput ? tokenInput.value : "");
      if (serverInput) serverInput.value = s;
      if (tokenInput) tokenInput.value = t;
      await saveConfig(s, t, persistentUuid);
      chrome.storage.local.set({ server: s, token: t }, () => {
        verify(s, t, true);
      });
    });
  }

  // Test Ping button
  if (testPingBtn) {
    testPingBtn.addEventListener("click", async () => {
      const s = normalizeServer(serverInput ? serverInput.value : "");
      const t = normalizeToken(tokenInput ? tokenInput.value : "");

      if (!t) {
        if (msgEl) {
          msgEl.className = "msg err";
          msgEl.textContent = "Please enter your device pairing token first.";
        }
        return;
      }

      const activeHost = (activeDomainEl && activeDomainEl.textContent !== "—")
        ? activeDomainEl.textContent
        : "youtube.com";

      if (msgEl) {
        msgEl.className = "msg";
        msgEl.textContent = "Sending test session (" + activeHost + ")...";
      }

      try {
        const res = await fetch(s + "/api/device/session", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-Device-Token": t
          },
          body: JSON.stringify({
            app_name: activeHost,
            category: "Video",
            duration: 5.0,
            source: "extension_test"
          })
        });
        const data = await res.json().catch(() => ({}));
        if (res.ok) {
          if (msgEl) {
            msgEl.className = "msg ok";
            msgEl.textContent = "✓ Telemetry recorded! 5m session sent for " + activeHost;
          }
          if (statusEl) statusEl.innerHTML = '<span class="dot on"></span> Active & Streaming';
        } else {
          if (msgEl) {
            msgEl.className = "msg err";
            msgEl.textContent = data.error || "Failed to record session.";
          }
        }
      } catch (e) {
        if (msgEl) {
          msgEl.className = "msg warn";
          msgEl.textContent = "Server offline. Ensure Flask app is running at " + s;
        }
      }
    });
  }
});
