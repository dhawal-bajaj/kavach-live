/**
 * KavachLive Plain Vanilla JS Client
 * Handles:
 *  - Entry Channel 1 (In-App 16kHz PCM AudioWorklet WebSocket + 24kHz playback + instant barge-in flush)
 *  - Entry Channel 2 (Live Phone Call Monitor synced with Twilio Media Streams)
 *  - Live 6-task green checklist, 90s Golden Hour countdown, RAG citations, Bank Ledger & 1930 Operator Desk
 */

const state = {
  config: null,
  customers: [],
  activeSessionId: null,
  audioWs: null,
  monitorWs: null,
  operatorWs: null,
  audioCtx: null,
  micStream: null,
  workletNode: null,
  nextPlayTime: 0,
  activeSources: [],
  timerHandle: null,
  secondsLeft: 90,
  allTasksCompleted: false,
  unreadEscalations: 0,
};

// ---------------- DOM Helpers ----------------
const $ = (id) => document.getElementById(id);

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}

function setTab(tabId) {
  document.querySelectorAll(".tab-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.tab === tabId);
  });
  ["tab-responder", "tab-ledger", "tab-operator"].forEach((id) => {
    $(id).classList.toggle("hidden", id !== tabId);
  });
  if (tabId === "tab-ledger") loadLedger();
  if (tabId === "tab-operator") {
    state.unreadEscalations = 0;
    $("op-badge").classList.add("hidden");
    loadOperatorCases();
  }
}

document.querySelectorAll(".tab-btn").forEach((btn) => {
  btn.addEventListener("click", () => setTab(btn.dataset.tab));
});

// ---------------- Initialization ----------------
async function init() {
  const [cfgResp, custResp] = await Promise.all([
    fetch("/api/config"),
    fetch("/api/customers"),
  ]);
  state.config = await cfgResp.json();
  state.customers = await custResp.json();

  $("cfg-model").textContent = state.config.model;
  $("cfg-db").textContent = state.config.db.mode;
  $("cfg-rag").textContent = state.config.rag_engine;
  $("cfg-smtp").textContent = state.config.smtp_configured ? "Configured" : "PDF-only (SMTP optional)";
  $("twilio-number-display").textContent = state.config.twilio_phone_number;
  if (state.config.default_dispute_email) {
    $("dispute-email-input").value = state.config.default_dispute_email;
  }

  populateCustomerSelects();
  connectOperatorWs();
  attachGlobalMonitorListener();
}

function populateCustomerSelects() {
  const optionsHtml = state.customers
    .map(
      (c) =>
        `<option value="${c.id}">${escapeHtml(c.name)} — ${escapeHtml(c.bank_name)} (${escapeHtml(
          c.account_number_masked
        )}) | Mobile: ${escapeHtml(c.phone_number)} | DOB: ${escapeHtml(c.dob)} | PIN: ${escapeHtml(
          c.verification_pin
        )}</option>`
    )
    .join("");
  $("customer-select").innerHTML = optionsHtml;
  $("ledger-customer-select").innerHTML = optionsHtml;
}

// ---------------- Audio Playback (24kHz PCM) & Barge-In Flush ----------------
function ensureAudioContext() {
  if (!state.audioCtx) {
    state.audioCtx = new (window.AudioContext || window.webkitAudioContext)();
  }
  if (state.audioCtx.state === "suspended") {
    state.audioCtx.resume();
  }
  return state.audioCtx;
}

function flushPlaybackQueue() {
  for (const src of state.activeSources) {
    try {
      src.stop();
    } catch (_) {}
  }
  state.activeSources = [];
  if (state.audioCtx) {
    state.nextPlayTime = state.audioCtx.currentTime;
  }
}

function playPcm24Chunk(arrayBuffer) {
  const ctx = ensureAudioContext();
  const int16 = new Int16Array(arrayBuffer);
  if (int16.length === 0) return;

  const float32 = new Float32Array(int16.length);
  for (let i = 0; i < int16.length; i++) {
    float32[i] = int16[i] / 32768.0;
  }

  const audioBuf = ctx.createBuffer(1, float32.length, 24000);
  audioBuf.copyToChannel(float32, 0);

  const src = ctx.createBufferSource();
  src.buffer = audioBuf;
  src.connect(ctx.destination);

  const now = ctx.currentTime;
  if (state.nextPlayTime < now) {
    state.nextPlayTime = now + 0.02;
  }
  src.start(state.nextPlayTime);
  state.nextPlayTime += audioBuf.duration;

  state.activeSources.push(src);
  src.onended = () => {
    state.activeSources = state.activeSources.filter((s) => s !== src);
  };
}

// ---------------- Live UI Helpers ----------------
function showLiveScreen(sessionId, channelLabel) {
  state.activeSessionId = sessionId;
  state.allTasksCompleted = false;
  $("entry-screen").classList.add("hidden");
  $("live-screen").classList.remove("hidden");
  $("live-session-id").textContent = sessionId;
  $("live-channel-badge").textContent = channelLabel;
  $("live-channel-badge").className =
    "channel-tag " + (channelLabel === "IN_APP" ? "tag-blue" : "tag-red");
  $("transcript-box").innerHTML = "";
  $("live-evidence-body").textContent = "Waiting for caller verification...";
  $("packet-actions").classList.add("hidden");
  $("live-rag-body").textContent = "Citations from Vertex AI RAG Engine / Policy Corpus will appear here when queried.";
  $("live-cost-inr").textContent = "₹0.00";
  resetChecklistUI();
  startCountdownTimer();
}

function resetChecklistUI() {
  document.querySelectorAll(".check-item").forEach((el) => el.classList.remove("completed"));
}

function updateChecklistUI(tasks) {
  if (!tasks) return;
  let allDone = true;
  document.querySelectorAll(".check-item").forEach((el) => {
    const key = el.dataset.task;
    const done = Boolean(tasks[key]);
    el.classList.toggle("completed", done);
    if (!done) allDone = false;
  });
  if (allDone && !state.allTasksCompleted) {
    state.allTasksCompleted = true;
    const elapsed = 90 - state.secondsLeft;
    const pill = $("golden-timer");
    pill.classList.add("done");
    pill.textContent = `Resolved in ${elapsed}s ✓`;
    if (state.timerHandle) clearInterval(state.timerHandle);
  }
}

function startCountdownTimer() {
  if (state.timerHandle) clearInterval(state.timerHandle);
  state.secondsLeft = 90;
  const pill = $("golden-timer");
  pill.classList.remove("done");
  pill.textContent = "90s";
  state.timerHandle = setInterval(() => {
    if (state.allTasksCompleted) return;
    state.secondsLeft = Math.max(0, state.secondsLeft - 1);
    pill.textContent = `${state.secondsLeft}s`;
    if (state.secondsLeft === 0) {
      clearInterval(state.timerHandle);
    }
  }, 1000);
}

function appendTranscript(speaker, text, appendToLast = false) {
  const box = $("transcript-box");
  const last = box.lastElementChild;
  if (appendToLast && last && last.classList.contains(speaker) && !last.dataset.closed) {
    const body = last.querySelector(".msg-body");
    if (body) {
      body.textContent += text;
      box.scrollTop = box.scrollHeight;
      return;
    }
  }
  const div = document.createElement("div");
  div.className = `msg ${speaker}`;
  const label = speaker === "caller" ? "Caller" : speaker === "agent" ? "KavachLive (Gemini Live)" : "System Event";
  div.innerHTML = `<div class="msg-role">${escapeHtml(label)}</div><div class="msg-body">${escapeHtml(text)}</div>`;
  box.appendChild(div);
  box.scrollTop = box.scrollHeight;
}

function handleMonitorEvent(ev) {
  if (ev.type === "live_status") {
    $("conn-state").textContent = ev.status;
    $("vad-indicator").innerHTML = ev.noisy_mode
      ? "VAD: <strong>Manual Push-to-Talk (Noisy Mode)</strong>"
      : "VAD: <strong>Auto (Barge-In Ready)</strong>";
  } else if (ev.type === "transcript") {
    appendTranscript(ev.speaker, ev.text, ev.mode === "append");
    if (ev.finished) {
      const last = $("transcript-box").lastElementChild;
      if (last) last.dataset.closed = "1";
    }
  } else if (ev.type === "barge_in") {
    appendTranscript("system", "Caller interrupted (Barge-In detected — agent speech cleared).");
  } else if (ev.type === "tool_started") {
    appendTranscript("system", `Executing tool: ${ev.tool}(${JSON.stringify(ev.args || {})})`);
  } else if (ev.type === "customer_identified" || ev.type === "task_update") {
    updateChecklistUI(ev.tasks);
    if (ev.customer) {
      $("live-evidence-body").innerHTML = `
        <strong>${escapeHtml(ev.customer.name)}</strong> (${escapeHtml(ev.customer.bank_name)} ${escapeHtml(
        ev.customer.account_number_masked
      )})<br/>
        VPA: <span class="mono">${escapeHtml(ev.customer.upi_vpa)}</span> • Status: <strong>${escapeHtml(
        ev.customer.upi_status
      )}</strong>
      `;
    }
  } else if (ev.type === "transaction_confirmed") {
    updateChecklistUI(ev.tasks);
    const t = ev.transaction;
    $("live-evidence-body").innerHTML += `
      <div style="margin-top:8px;padding:8px;background:#fef2f2;border-radius:8px;border:1px solid #fecaca;">
        Disputed UTR: <strong class="mono">${escapeHtml(t.utr)}</strong><br/>
        Amount: <strong>₹${Number(t.amount_inr).toLocaleString("en-IN")}</strong> -> ${escapeHtml(t.payee_vpa)}
      </div>
    `;
  } else if (ev.type === "channel_frozen") {
    updateChecklistUI(ev.tasks);
    $("live-evidence-body").innerHTML += `
      <div style="margin-top:8px;padding:8px;background:#fee2e2;border-radius:8px;color:#991b1b;font-weight:700;">
        UPI Channel FROZEN 🔒 (Audit #${escapeHtml(ev.audit?.id)})
      </div>
    `;
  } else if (ev.type === "rag_citation") {
    const first = ev.citations?.[0];
    $("live-rag-body").innerHTML = `
      <div><strong>Engine:</strong> ${escapeHtml(ev.engine)}</div>
      <div style="margin-top:4px;"><strong>Source:</strong> ${escapeHtml(first?.source || "-")}</div>
      <div style="margin-top:4px;color:var(--text);">${escapeHtml((first?.excerpt || "").slice(0, 340))}...</div>
    `;
  } else if (ev.type === "packet_dispatched") {
    updateChecklistUI(ev.tasks);
    $("packet-actions").classList.remove("hidden");
    $("download-pdf-link").href = ev.pdf_url;
    $("live-evidence-body").innerHTML += `
      <div style="margin-top:8px;padding:8px;background:#dcfce7;border-radius:8px;color:#14532d;">
        1930 Ack: <strong class="mono">${escapeHtml(ev.ack_number)}</strong><br/>
        Chargeback PDF: <strong>${escapeHtml(ev.email_result?.status || "Generated")}</strong>
        ${ev.email_result?.recipient ? ` (${escapeHtml(ev.email_result.recipient)})` : ""}
      </div>
    `;
  } else if (ev.type === "usage_update") {
    $("live-cost-inr").textContent = `₹${Number(ev.estimated_cost_inr || 0).toFixed(2)} (${
      ev.tokens?.total_tokens || 0
    } tok)`;
  } else if (ev.type === "escalated_1930") {
    appendTranscript("system", `Escalated to 1930 Operator Desk: ${ev.case?.escalation_reason || ""}`);
  }
}

// ---------------- Entry Channel 1: In-App Emergency Voice ----------------
$("start-inapp-btn").addEventListener("click", async () => {
  const customerId = $("customer-select").value;
  const lang = $("language-select").value;
  const email = $("dispute-email-input").value.trim();
  const noisy = $("noisy-mode-toggle").checked;
  const sessionId = `app-${Math.random().toString(36).slice(2, 10)}`;

  showLiveScreen(sessionId, "IN_APP");
  connectMonitorWs(sessionId);

  const ctx = ensureAudioContext();
  await ctx.audioWorklet.addModule("/static/audio-processor.js");

  const proto = location.protocol === "https:" ? "wss" : "ws";
  const qs = new URLSearchParams({
    customer_id: customerId,
    lang,
    noisy: String(noisy),
    email,
  });
  const ws = new WebSocket(`${proto}://${location.host}/ws/inapp/${sessionId}?${qs.toString()}`);
  ws.binaryType = "arraybuffer";
  state.audioWs = ws;

  ws.onopen = async () => {
    $("conn-state").textContent = "MIC_STREAMING";
    try {
      state.micStream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      });
      const source = ctx.createMediaStreamSource(state.micStream);
      const worklet = new AudioWorkletNode(ctx, "pcm16-downsampler");
      worklet.port.onmessage = (e) => {
        if (ws.readyState === WebSocket.OPEN) {
          ws.send(e.data);
        }
      };
      source.connect(worklet);
      state.workletNode = worklet;
    } catch (err) {
      appendTranscript("system", `Mic access error (${err.message}). You can still use the text input below.`);
    }
  };

  ws.onmessage = (evt) => {
    if (evt.data instanceof ArrayBuffer) {
      playPcm24Chunk(evt.data);
    } else {
      const msg = JSON.parse(evt.data);
      if (msg.type === "interrupt") {
        flushPlaybackQueue();
      }
    }
  };

  ws.onclose = () => {
    $("conn-state").textContent = "DISCONNECTED";
  };
});

// Noisy Mode Push-to-Talk controls
$("noisy-mode-toggle").addEventListener("change", () => {
  const on = $("noisy-mode-toggle").checked;
  $("ptt-btn").classList.toggle("hidden", !on);
});

const pttBtn = $("ptt-btn");
pttBtn.addEventListener("mousedown", () => {
  if (state.audioWs?.readyState === WebSocket.OPEN) {
    pttBtn.classList.add("active");
    pttBtn.textContent = "Speaking... (Release to Send)";
    state.audioWs.send(JSON.stringify({ type: "activity_start" }));
  }
});
["mouseup", "mouseleave"].forEach((evName) => {
  pttBtn.addEventListener(evName, () => {
    if (pttBtn.classList.contains("active")) {
      pttBtn.classList.remove("active");
      pttBtn.textContent = "Hold to Speak";
      if (state.audioWs?.readyState === WebSocket.OPEN) {
        state.audioWs.send(JSON.stringify({ type: "activity_end" }));
      }
    }
  });
});

$("send-text-btn").addEventListener("click", () => {
  const txt = $("text-msg-input").value.trim();
  if (!txt || state.audioWs?.readyState !== WebSocket.OPEN) return;
  state.audioWs.send(JSON.stringify({ type: "text", text: txt }));
  appendTranscript("caller", txt);
  $("text-msg-input").value = "";
});

// ---------------- Entry Channel 2: Watch Live Telephony Monitor ----------------
function connectMonitorWs(sessionId) {
  if (state.monitorWs) {
    try { state.monitorWs.close(); } catch (_) {}
  }
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(`${proto}://${location.host}/ws/monitor/${sessionId}`);
  ws.onmessage = (evt) => {
    const data = JSON.parse(evt.data);
    handleMonitorEvent(data);
  };
  state.monitorWs = ws;
}

function attachGlobalMonitorListener() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(`${proto}://${location.host}/ws/monitor/latest`);
  ws.onmessage = (evt) => {
    const data = JSON.parse(evt.data);
    if (data.type === "telephony_call_started") {
      // Automatically display the live screen for incoming Twilio phone calls!
      showLiveScreen(data.session_id, "TELEPHONY_1930");
      $("conn-state").textContent = "TWILIO_CONNECTED";
      appendTranscript("system", `Live Phone Call received from ${data.from_number}`);
      if (data.customer) {
        handleMonitorEvent({ type: "customer_identified", customer: data.customer, tasks: data.case?.tasks });
      }
    } else if (state.activeSessionId && data.session_id === state.activeSessionId) {
      handleMonitorEvent(data);
    }
  };
}

$("watch-phone-btn").addEventListener("click", () => {
  const latest = state.config?.latest_telephony_session_id || "waiting-for-call";
  showLiveScreen(latest, "TELEPHONY_1930");
  $("conn-state").textContent = "LISTENING_FOR_TWILIO_CALL";
  appendTranscript("system", `Dial ${state.config?.twilio_phone_number} from your phone. Live transcript & checklist will stream here automatically.`);
});

$("end-call-btn").addEventListener("click", () => {
  if (state.audioWs) {
    try {
      state.audioWs.send(JSON.stringify({ type: "hangup" }));
      state.audioWs.close();
    } catch (_) {}
    state.audioWs = null;
  }
  if (state.monitorWs) {
    try { state.monitorWs.close(); } catch (_) {}
    state.monitorWs = null;
  }
  if (state.micStream) {
    state.micStream.getTracks().forEach((t) => t.stop());
    state.micStream = null;
  }
  flushPlaybackQueue();
  if (state.timerHandle) clearInterval(state.timerHandle);
  $("live-screen").classList.add("hidden");
  $("entry-screen").classList.remove("hidden");
});

// ---------------- Tab 2: Live Bank Ledger & Audit Log ----------------
async function loadLedger() {
  const cid = $("ledger-customer-select").value || 1;
  const resp = await fetch(`/api/ledger/${cid}`);
  const data = await resp.json();
  const c = data.customer;

  $("ledger-summary").innerHTML = `
    <div style="display:flex;gap:14px;flex-wrap:wrap;background:#f8fafc;padding:12px;border-radius:10px;border:1px solid var(--border);">
      <div><strong>${escapeHtml(c.name)}</strong> (${escapeHtml(c.bank_name)} ${escapeHtml(c.account_number_masked)})</div>
      <div>Balance: <strong>₹${Number(c.balance_inr).toLocaleString("en-IN")}</strong></div>
      <div>UPI VPA: <span class="mono">${escapeHtml(c.upi_vpa)}</span>
        <span class="status-pill ${c.upi_status === "FROZEN" ? "pill-frozen" : "pill-active"}">${escapeHtml(c.upi_status)}</span>
      </div>
      <div>Card **${escapeHtml(c.card_last4)}:
        <span class="status-pill ${c.card_status === "FROZEN" ? "pill-frozen" : "pill-active"}">${escapeHtml(c.card_status)}</span>
      </div>
    </div>
  `;

  $("ledger-txns-body").innerHTML = data.transactions
    .map(
      (t) => `
      <tr>
        <td class="mono">${escapeHtml(t.utr)}</td>
        <td><strong>${escapeHtml(t.payee_name)}</strong><br/><span class="mono" style="font-size:11.5px;color:var(--muted);">${escapeHtml(t.payee_vpa)}</span></td>
        <td><strong>₹${Number(t.amount_inr).toLocaleString("en-IN")}</strong></td>
        <td><span class="status-pill ${t.is_suspicious ? "pill-susp" : "pill-active"}">${escapeHtml(t.status)}</span></td>
        <td style="font-size:12px;">${escapeHtml(t.created_at || "")}</td>
      </tr>`
    )
    .join("");

  $("ledger-audit-body").innerHTML = data.audit_logs
    .map(
      (a) => `
      <tr>
        <td><strong>${escapeHtml(a.event_type)}</strong></td>
        <td>${escapeHtml(a.channel)}</td>
        <td class="mono">${escapeHtml(a.caller_from_number || "-")}</td>
        <td class="mono">${escapeHtml(a.registered_phone || "-")}</td>
        <td style="font-size:11.5px;">${escapeHtml(JSON.stringify(a.details))}</td>
        <td style="font-size:11.5px;">${escapeHtml(a.created_at || "")}</td>
      </tr>`
    )
    .join("");
}

$("ledger-customer-select").addEventListener("change", loadLedger);
$("refresh-ledger-btn").addEventListener("click", loadLedger);

$("inject-fraud-btn").addEventListener("click", async () => {
  const cid = $("ledger-customer-select").value || 1;
  await fetch(`/api/ledger/${cid}/inject-fraud`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ amount_inr: 49500 }),
  });
  await loadLedger();
});

$("reset-acct-btn").addEventListener("click", async () => {
  const cid = $("ledger-customer-select").value || 1;
  await fetch(`/api/ledger/${cid}/reset`, { method: "POST" });
  await loadLedger();
});

// ---------------- Tab 3: 1930 Helpline Operator Desk ----------------
function connectOperatorWs() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(`${proto}://${location.host}/ws/operator`);
  ws.onmessage = (evt) => {
    const msg = JSON.parse(evt.data);
    if (msg.type === "new_escalation") {
      state.unreadEscalations += 1;
      $("op-badge").textContent = String(state.unreadEscalations);
      $("op-badge").classList.remove("hidden");
    }
    if (!$("tab-operator").classList.contains("hidden")) {
      loadOperatorCases();
    }
  };
  state.operatorWs = ws;
}

async function loadOperatorCases() {
  const resp = await fetch("/api/cases");
  const cases = await resp.json();
  const container = $("operator-cases-list");
  if (!cases.length) {
    container.innerHTML = `<p style="color:var(--muted);">No fraud incidents logged yet. Start an In-App or Twilio call to see live cases here.</p>`;
    return;
  }

  container.innerHTML = cases
    .map(
      (c) => `
      <div class="card" style="border-left:5px solid ${
        c.status === "ESCALATED_1930" ? "#dc2626" : c.status === "RESOLVED" ? "#15803d" : "#1a73e8"
      };">
        <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;">
          <div>
            <strong>Session: <span class="mono">${escapeHtml(c.session_id)}</span></strong>
            • Channel: <strong>${escapeHtml(c.channel)}</strong>
            • Calling #: <span class="mono">${escapeHtml(c.caller_from_number || "-")}</span>
          </div>
          <span class="status-pill ${c.status === "RESOLVED" ? "pill-active" : "pill-frozen"}">${escapeHtml(c.status)}</span>
        </div>
        <div style="margin-top:8px;font-size:13px;">
          UTR: <strong class="mono">${escapeHtml(c.utr || "Pending")}</strong>
          | Amount: <strong>₹${Number(c.amount_inr || 0).toLocaleString("en-IN")}</strong>
          | 1930 Ack: <strong class="mono">${escapeHtml(c.ack_number || "Pending")}</strong>
          | Est. AI Cost: <strong>₹${Number(c.estimated_cost_inr || 0).toFixed(2)}</strong>
        </div>
        ${c.escalation_reason ? `<div style="margin-top:6px;color:#991b1b;font-size:12.5px;"><strong>Escalation:</strong> ${escapeHtml(c.escalation_reason)}</div>` : ""}
        <details style="margin-top:8px;font-size:12px;">
          <summary style="cursor:pointer;font-weight:600;color:var(--navy);">Inspect 1930 CFCFRMS JSON &amp; Transcript</summary>
          <pre style="background:#f8fafc;padding:10px;border-radius:8px;overflow:auto;">${escapeHtml(
            JSON.stringify(c.cfcfrms_payload, null, 2)
          )}</pre>
        </details>
        <div style="margin-top:10px;display:flex;gap:8px;flex-wrap:wrap;">
          ${
            c.chargeback_pdf_ready
              ? `<a href="/api/cases/${escapeHtml(c.session_id)}/packet.pdf" target="_blank" class="btn btn-secondary" style="text-decoration:none;padding:7px 12px;font-size:12.5px;">View Chargeback PDF</a>`
              : ""
          }
          ${
            c.status !== "RESOLVED"
              ? `<button class="btn btn-green resolve-op-btn" data-session="${escapeHtml(
                  c.session_id
                )}" style="padding:7px 12px;font-size:12.5px;">Accept &amp; Mark 1930 Lien Placed</button>`
              : `<span style="font-size:12px;color:var(--green);font-weight:700;">Resolved: ${escapeHtml(c.operator_notes || "")}</span>`
          }
        </div>
      </div>`
    )
    .join("");

  document.querySelectorAll(".resolve-op-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const sid = btn.dataset.session;
      await fetch(`/api/operator/cases/${sid}/resolve`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          operator_notes: "Layer-1 mule lien confirmed via CFCFRMS by 1930 Operator.",
        }),
      });
      await loadOperatorCases();
    });
  });
}

$("refresh-operator-btn").addEventListener("click", loadOperatorCases);

init();
