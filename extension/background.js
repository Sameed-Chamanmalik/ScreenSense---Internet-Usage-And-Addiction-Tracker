const DEFAULT_SERVER = "http://127.0.0.1:5000";
let active = null;
let cachedBlocks = [];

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

async function cfg() {
  let s = {};
  try {
    s = await new Promise(r => chrome.storage.local.get(["server", "token", "cachedBlocks", "device_uuid", "offlineSessions"], r));
  } catch (e) {}

  let syncData = {};
  try {
    if (chrome.storage.sync) {
      syncData = await new Promise(r => chrome.storage.sync.get(["server", "token", "device_uuid"], r));
    }
  } catch (e) {}

  if (Array.isArray(s.cachedBlocks)) {
    cachedBlocks = s.cachedBlocks;
  }
  let deviceUuid = s.device_uuid || syncData.device_uuid;
  if (!deviceUuid) {
    deviceUuid = "LAPTOP-" + Math.random().toString(36).substring(2, 10).toUpperCase();
    chrome.storage.local.set({ device_uuid: deviceUuid });
    try { if (chrome.storage.sync) chrome.storage.sync.set({ device_uuid: deviceUuid }); } catch (e) {}
  }
  const server = normalizeServer(s.server || syncData.server);
  const token = normalizeToken(s.token || syncData.token);

  return {
    server: server,
    token: token,
    deviceUuid: deviceUuid,
    offlineSessions: Array.isArray(s.offlineSessions) ? s.offlineSessions : []
  };
}

function categorise(host) {
  const h = (host || "").toLowerCase();
  if (/instagram|facebook|twitter|x\.com|snapchat|whatsapp|tiktok|reddit|discord|linkedin|threads/.test(h)) return "Social Media";
  if (/youtube|netflix|primevideo|hotstar|twitch|hulu|disney|vimeo|crunchyroll|spotify/.test(h)) return "Video";
  if (/github|gitlab|docs\.google|drive\.google|notion|mail\.|stackoverflow|figma|slack|jira|chatgpt|claude|gemini/.test(h)) return "Productivity";
  if (/classroom|coursera|khanacademy|udemy|edx|quizlet|duolingo|wikipedia|canvas|blackboard/.test(h)) return "Education";
  if (/roblox|itch\.io|miniclip|steam|epicgames|chess\.com|lichess|poki|crazygames/.test(h)) return "Games";
  return "Other";
}

// ── Two-Way Enforcement & Site Blocking ──

async function fetchEnforcement() {
  const { server, token } = await cfg();
  if (!token) return;

  try {
    const res = await fetch(server + "/api/device/enforcement", {
      headers: { "X-Device-Token": token }
    });
    if (res.ok) {
      const data = await res.json();
      const rules = [];
      const blocks = data.blocks || {};
      for (const k of Object.keys(blocks)) {
        rules.push(blocks[k]);
      }
      cachedBlocks = rules;
      chrome.storage.local.set({ cachedBlocks: rules });
    }
  } catch (e) {
    // Keep using cached rules if server unreachable
  }
}

function isHostBlocked(host) {
  if (!host) return null;
  const h = host.toLowerCase();
  const now = Date.now();

  for (const b of cachedBlocks) {
    // Check if approved temporary pass or unblocked
    if (b.blocked === false) {
      continue;
    }

    // Offline expiration check
    if (b.unblock_timestamp_ms && b.unblock_timestamp_ms <= now) {
      continue;
    }

    const appName = (b.app_name || "").toLowerCase();
    const pkgName = (b.package_name || "").toLowerCase();

    // Check domain match
    if (appName && (h.includes(appName) || appName.includes(h))) {
      return b;
    }
    if (pkgName && (h.includes(pkgName) || pkgName.includes(h))) {
      return b;
    }
  }
  return null;
}

async function checkAndEnforce(tabId, url) {
  if (!url) return false;
  let host = "";
  try {
    const u = new URL(url);
    if (!u.protocol.startsWith("http")) return false;
    host = u.hostname.replace(/^www\./, "");
  } catch (e) {
    return false;
  }

  const blockRule = isHostBlocked(host);
  if (blockRule) {
    const blockedUrl = chrome.runtime.getURL("blocked.html") +
      "?domain=" + encodeURIComponent(host) +
      "&reason=" + encodeURIComponent(blockRule.reason || "Parental Supervision Policy");
    chrome.tabs.update(tabId, { url: blockedUrl });
    return true;
  }
  return false;
}

// ── Telemetry Ingestion ──

async function flush(keepActive = false) {
  if (!active || !active.host) return;
  const elapsedMs = Date.now() - active.start;
  const mins = elapsedMs / 60000.0;
  const targetHost = active.host;

  if (keepActive) {
    active.start = Date.now();
  } else {
    active = null;
  }

  // Discard micro-switches under 2 seconds (0.033 mins)
  if (mins < 0.033) return;

  const { server, token, offlineSessions } = await cfg();
  if (!token) return;

  const sessionData = {
    app_name: targetHost,
    category: categorise(targetHost),
    duration: Number(mins.toFixed(2)),
    start_time: new Date(Date.now() - elapsedMs).toISOString().replace("T", " ").substring(0, 19),
    end_time: new Date().toISOString().replace("T", " ").substring(0, 19),
    source: "extension"
  };

  try {
    const res = await fetch(server + "/api/device/session", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Device-Token": token
      },
      body: JSON.stringify(sessionData)
    });
    if (!res.ok) throw new Error("Server rejected: " + res.status);
  } catch (e) {
    // Offline caching: enqueue session for retry
    const queue = offlineSessions.concat([sessionData]);
    chrome.storage.local.set({ offlineSessions: queue });
  }
}

async function flushOfflineQueue() {
  const { server, token, offlineSessions } = await cfg();
  if (!token || !offlineSessions.length) return;

  try {
    const res = await fetch(server + "/api/device/bulk", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Device-Token": token
      },
      body: JSON.stringify({ sessions: offlineSessions })
    });
    if (res.ok) {
      chrome.storage.local.set({ offlineSessions: [] });
    }
  } catch (e) {
    // Still offline, retain queue
  }
}

async function switchTo(tabId, url) {
  if (!url) return;

  // Check enforcement first
  const wasBlocked = await checkAndEnforce(tabId, url);
  if (wasBlocked) return;

  let host = "";
  try {
    const u = new URL(url);
    if (!u.protocol.startsWith("http")) return;
    host = u.hostname.replace(/^www\./, "");
  } catch (e) {
    return;
  }

  if (!host) return;
  if (active && active.host === host) return;

  await flush(false);
  active = { host, start: Date.now() };
  chrome.storage.local.set({ lastDomain: host });
}

// Tab Listeners
chrome.tabs.onActivated.addListener(async (info) => {
  try {
    const tab = await chrome.tabs.get(info.tabId);
    if (tab && tab.url) switchTo(info.tabId, tab.url);
  } catch (e) {}
});

chrome.tabs.onUpdated.addListener((tabId, ch, tab) => {
  if (tab.active && tab.url && (ch.status === "complete" || ch.url)) {
    switchTo(tabId, tab.url);
  }
});

chrome.idle.onStateChanged.addListener((state) => {
  if (state !== "active") {
    flush(false);
  }
});

// Initialize on service worker startup
chrome.tabs.query({ active: true, currentWindow: true }, (tabs) => {
  if (tabs && tabs[0] && tabs[0].url) {
    switchTo(tabs[0].id, tabs[0].url);
  }
});
fetchEnforcement();
flushOfflineQueue();

// Periodic Telemetry Ping, Flush & Rule Enforcement Sync (Every 1 minute)
chrome.alarms.create("telemetry_sync", { periodInMinutes: 1 });

chrome.alarms.onAlarm.addListener(async () => {
  await flush(true);
  await flushOfflineQueue();

  const { server, token, deviceUuid } = await cfg();
  if (!token) return;

  try {
    await fetch(server + "/api/device/ping", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Device-Token": token
      },
      body: JSON.stringify({
        battery: 100,
        active_app: active ? active.host : "",
        screen_on: true,
        device_uuid: deviceUuid
      })
    });
  } catch (e) {}

  await fetchEnforcement();
});

// React immediately to token and server configuration changes from popup or sync
if (chrome.storage && chrome.storage.onChanged) {
  chrome.storage.onChanged.addListener((changes, areaName) => {
    if (changes.token || changes.server) {
      fetchEnforcement();
    }
  });
}

if (chrome.runtime && chrome.runtime.onMessage) {
  chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
    if (msg && msg.action === "CONFIG_UPDATED") {
      fetchEnforcement();
      flush(true);
      sendResponse({ ok: true });
    }
    return true;
  });
}

