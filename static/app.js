(() => {
  function formatLocalDate(d) {
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, "0");
    const day = String(d.getDate()).padStart(2, "0");
    return `${y}-${m}-${day}`;
  }

  const state = {
    activeCallId: null,
    settings: null,
    health: null,
    callsPage: 1,
    callsPageSize: 20,
    callsTotal: 0,
    selectedDate: formatLocalDate(new Date(Date.now() + 86400000)),
  };

  const $ = (id) => document.getElementById(id);

  function showToast(msg) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(showToast._timer);
    showToast._timer = setTimeout(() => el.classList.add("hidden"), 3000);
  }

  async function api(path, options = {}) {
    const res = await fetch(path, {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      const errMsg = data?.error?.message || `请求失败 (${res.status})`;
      throw new Error(errMsg);
    }
    return data;
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  // Navigation
  document.querySelectorAll(".nav-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = btn.dataset.view;
      document.querySelectorAll(".nav-btn").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".view").forEach((v) => v.classList.remove("active"));
      btn.classList.add("active");
      $(`view-${target}`).classList.add("active");

      if (target === "calendar") loadCalendar();
      if (target === "logs") {
        loadCalls();
        loadTickets();
      }
      if (target === "settings") loadSettings();
    });
  });

  // Health & Mode Badges
  async function loadHealth() {
    const h = await api("/api/health");
    state.health = h;
    const badge = $("modeBadge");
    const brainBadge = $("brainBadge");
    const outHint = $("outboundModeHint");
    if (h.mode === "twilio") {
      badge.textContent = "Twilio 已连接";
      badge.className = "badge badge-twilio";
      outHint.textContent = "Twilio 真实外呼通道";
    } else {
      badge.textContent = "本地模拟（零密钥）";
      badge.className = "badge badge-local";
      outHint.textContent = "本地模拟通道（不产生费用）";
    }
    brainBadge.textContent = h.brain === "llm" ? "LLM 对话大脑" : "规则 + 状态机";
  }

  // Call Desk
  function appendBubble(speaker, text, ts) {
    const box = $("chatMessages");
    const empty = box.querySelector(".empty-state");
    if (empty) empty.remove();

    const div = document.createElement("div");
    div.className = `bubble ${speaker}`;
    const label = speaker === "caller" ? "来电者" : speaker === "agent" ? "CallDesk 智能体" : "系统事件";
    div.innerHTML = `<div class="bubble-meta">${label}${ts ? " · " + escapeHtml(ts.slice(11, 19)) : ""}</div><div>${escapeHtml(text)}</div>`;
    box.appendChild(div);
    box.scrollTop = box.scrollHeight;
  }

  function renderAgentState(res) {
    $("activeCallId").textContent = res.call_id || state.activeCallId || "尚未开始";
    const intentLabels = {
      book: "预约 (book)",
      reschedule: "改期 (reschedule)",
      cancel: "取消 (cancel)",
      lookup_ticket: "工单查询 (lookup_ticket)",
      business_hours: "营业时间与服务 (business_hours)",
      escalate: "转人工 (escalate)",
      fallback: "兜底引导 (fallback)",
    };
    $("intentBadge").textContent = intentLabels[res.intent] || res.intent || "暂无";
    const awaiting = res.state?.awaiting_slot;
    $("awaitingSlotBadge").textContent = awaiting ? `· 等待补充: ${awaiting}` : "";

    const pill = $("callStatusPill");
    if (res.should_end) {
      pill.textContent = "已转人工/结束";
      pill.className = "pill pill-warn";
    } else if (res.state?.completed) {
      pill.textContent = "本轮已完成";
      pill.className = "pill pill-ok";
    } else {
      pill.textContent = "通话进行中";
      pill.className = "pill pill-ok";
    }

    const slots = res.state?.slots || {};
    const entries = Object.entries(slots).filter(([, v]) => v !== undefined && v !== null && v !== "");
    $("slotsContainer").innerHTML = entries.length
      ? entries.map(([k, v]) => `<span class="slot-tag"><b>${escapeHtml(k)}</b>: ${escapeHtml(v)}</span>`).join("")
      : '<span class="muted">等待提取槽位...</span>';

    const tools = res.tool_calls || [];
    if (tools.length) {
      const list = $("toolTraceList");
      if (list.querySelector(".muted")) list.innerHTML = "";
      tools.forEach((t) => {
        const item = document.createElement("div");
        item.className = "tool-item";
        const ok = t.status === "ok";
        item.innerHTML = `
          <div class="tool-item-head">
            <span>${escapeHtml(t.tool)}</span>
            <span class="pill ${ok ? "pill-ok" : "pill-err"}">${ok ? "成功" : "异常"}</span>
          </div>
          <pre>${escapeHtml(JSON.stringify(t.result || t.error || t.args, null, 2))}</pre>
        `;
        list.prepend(item);
      });
    }
  }

  async function sendUtterance(utterance) {
    const text = (utterance || "").trim();
    if (!text) return;
    const callerName = $("callerNameInput").value.trim() || "访客";
    const callerPhone = $("callerPhoneInput").value.trim();

    appendBubble("caller", text, new Date().toISOString());
    $("utteranceInput").value = "";

    try {
      const res = await api("/api/calls/simulate", {
        method: "POST",
        body: JSON.stringify({
          call_id: state.activeCallId,
          caller_name: callerName,
          caller_phone: callerPhone,
          utterance: text,
        }),
      });
      state.activeCallId = res.call_id;
      appendBubble("agent", res.reply, new Date().toISOString());
      renderAgentState(res);
    } catch (err) {
      showToast(err.message);
    }
  }

  $("utteranceForm").addEventListener("submit", (e) => {
    e.preventDefault();
    sendUtterance($("utteranceInput").value);
  });

  $("utteranceInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      sendUtterance($("utteranceInput").value);
    }
  });

  document.querySelectorAll(".chip[data-utterance]").forEach((chip) => {
    chip.addEventListener("click", () => sendUtterance(chip.dataset.utterance));
  });

  $("newCallBtn").addEventListener("click", () => {
    state.activeCallId = null;
    $("activeCallId").textContent = "尚未开始";
    $("callStatusPill").textContent = "待机";
    $("callStatusPill").className = "pill pill-idle";
    $("intentBadge").textContent = "暂无";
    $("awaitingSlotBadge").textContent = "";
    $("slotsContainer").innerHTML = '<span class="muted">等待提取槽位...</span>';
    $("toolTraceList").innerHTML = '<span class="muted">暂无工具调用</span>';
    $("chatMessages").innerHTML = '<div class="empty-state">已开启全新模拟会话，请输入或点击快捷话术。</div>';
  });

  $("interveneForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const msg = $("interveneInput").value.trim();
    if (!msg) return;
    if (!state.activeCallId) {
      showToast("请先发起一通通话再人工接管");
      return;
    }
    try {
      const res = await api(`/api/calls/${state.activeCallId}/intervene`, {
        method: "POST",
        body: JSON.stringify({ message: msg }),
      });
      appendBubble("agent", res.message, new Date().toISOString());
      $("callStatusPill").textContent = "已人工接管";
      $("callStatusPill").className = "pill pill-warn";
      $("intentBadge").textContent = "人工接管 (manual_takeover)";
      $("interveneInput").value = "";
      showToast("人工接管消息已记录");
    } catch (err) {
      showToast(err.message);
    }
  });

  $("outboundForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const to = $("outboundToInput").value.trim();
    const purpose = $("outboundPurposeInput").value;
    const appointmentId = $("outboundApptInput").value.trim() || null;
    try {
      const res = await api("/api/calls/outbound", {
        method: "POST",
        body: JSON.stringify({ to, purpose, appointment_id: appointmentId }),
      });
      const box = $("outboundResult");
      box.classList.remove("hidden");
      box.innerHTML = `
        <b>${res.status === "queued" ? "Twilio 外呼已排队" : "本地模拟外呼已记录"}</b>
        · 单号 <code>${escapeHtml(res.call_id)}</code> · 目标 ${escapeHtml(res.to_masked)}
        <div style="margin-top:4px;">话术：${escapeHtml(res.message)}</div>
      `;
    } catch (err) {
      showToast(err.message);
    }
  });

  // Optional Browser SpeechRecognition
  const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (SpeechRec) {
    const micBtn = $("voiceInputBtn");
    micBtn.classList.remove("hidden");
    micBtn.addEventListener("click", () => {
      const rec = new SpeechRec();
      rec.lang = "zh-CN";
      rec.onresult = (evt) => {
        const transcript = evt.results?.[0]?.[0]?.transcript || "";
        if (transcript) sendUtterance(transcript);
      };
      rec.start();
      showToast("请对着麦克风说话...");
    });
  }

  // Calendar View
  async function loadCalendar() {
    if (!state.settings) await loadSettings();
    const dateVal = $("calDateInput").value || state.selectedDate;
    $("calDateInput").value = dateVal;
    state.selectedDate = dateVal;
    const serviceVal = $("calServiceSelect").value;

    const avail = await api(`/api/availability?date=${encodeURIComponent(dateVal)}&service=${encodeURIComponent(serviceVal)}`);
    const board = $("slotsBoard");
    if (!avail.slots.length) {
      board.innerHTML = '<div class="muted">当日暂无可预约时段（非营业日）</div>';
    } else {
      board.innerHTML = avail.slots
        .map((s) => {
          const hhmm = s.start_at.split("T")[1];
          const cls = s.available ? "open" : "busy";
          const label = s.available ? `${hhmm} 空闲` : `${hhmm} 不可用`;
          return `<button type="button" class="slot-btn ${cls}" data-start="${escapeHtml(s.start_at)}" ${
            s.available ? "" : "disabled"
          }>${escapeHtml(label)}</button>`;
        })
        .join("");

      board.querySelectorAll(".slot-btn.open").forEach((btn) => {
        btn.addEventListener("click", () => {
          $("bookStartAtInput").value = btn.dataset.start;
          $("bookServiceSelect").value = serviceVal;
          showToast(`已选中时段 ${btn.dataset.start}`);
        });
      });
    }

    const showAll = $("calShowAllDates").checked;
    const appts = await api(showAll ? "/api/appointments" : `/api/appointments?date=${encodeURIComponent(dateVal)}`);
    $("apptCountLabel").textContent = `${appts.items.length} 条`;
    const list = $("appointmentsList");
    if (!appts.items.length) {
      list.innerHTML = '<div class="muted">暂无预约记录</div>';
      return;
    }
    list.innerHTML = appts.items
      .map(
        (a) => `
        <div class="appt-item">
          <div>
            <div><b>${escapeHtml(a.customer_name)}</b> · ${escapeHtml(a.service)} <span class="pill ${
          a.status === "cancelled" ? "pill-err" : "pill-ok"
        }">${escapeHtml(a.status)}</span></div>
            <div class="hint-text">${escapeHtml(a.start_at)} (${a.duration_min}分钟) · ${escapeHtml(a.phone_masked)} · <code>${escapeHtml(a.id)}</code></div>
          </div>
          <div class="appt-actions">
            ${
              a.status !== "cancelled"
                ? `<button class="btn btn-sm btn-outline" data-remind="${escapeHtml(a.id)}" data-phone="${escapeHtml(a.phone || "")}">提醒外呼</button>
                   <button class="btn btn-sm btn-outline" data-done="${escapeHtml(a.id)}">完成</button>
                   <button class="btn btn-sm btn-danger" data-cancel="${escapeHtml(a.id)}">取消</button>`
                : ""
            }
          </div>
        </div>
      `
      )
      .join("");

    list.querySelectorAll("[data-cancel]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await api(`/api/appointments/${btn.dataset.cancel}`, { method: "DELETE" });
          showToast("已取消预约并释放时段");
          loadCalendar();
        } catch (err) {
          showToast(err.message);
        }
      });
    });

    list.querySelectorAll("[data-remind]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const apptId = btn.dataset.remind;
        const phone = (btn.dataset.phone || "").trim();
        if (!phone) {
          $("outboundApptInput").value = apptId;
          document.querySelector('.nav-btn[data-view="call-desk"]').click();
          showToast(`请补充号码后发起 ${apptId} 提醒外呼`);
          return;
        }
        try {
          const res = await api("/api/calls/outbound", {
            method: "POST",
            body: JSON.stringify({
              to: phone,
              purpose: "appointment_reminder",
              appointment_id: apptId,
            }),
          });
          showToast(`已触发${res.status === "queued" ? "Twilio" : "模拟"}提醒外呼 · ${res.call_id}`);
        } catch (err) {
          showToast(err.message);
        }
      });
    });

    list.querySelectorAll("[data-done]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await api(`/api/appointments/${btn.dataset.done}`, {
            method: "PATCH",
            body: JSON.stringify({ status: "done" }),
          });
          showToast("已标记完成");
          loadCalendar();
        } catch (err) {
          showToast(err.message);
        }
      });
    });
  }

  $("calRefreshBtn").addEventListener("click", loadCalendar);
  $("calShowAllDates").addEventListener("change", loadCalendar);
  $("calServiceSelect").addEventListener("change", loadCalendar);
  $("calDateInput").addEventListener("change", loadCalendar);
  $("calTodayBtn").addEventListener("click", () => {
    $("calDateInput").value = formatLocalDate(new Date());
    loadCalendar();
  });
  $("calTomorrowBtn").addEventListener("click", () => {
    $("calDateInput").value = formatLocalDate(new Date(Date.now() + 86400000));
    loadCalendar();
  });

  $("manualBookForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const created = await api("/api/appointments", {
        method: "POST",
        body: JSON.stringify({
          customer_name: $("bookNameInput").value.trim(),
          phone: $("bookPhoneInput").value.trim(),
          service: $("bookServiceSelect").value,
          start_at: $("bookStartAtInput").value.trim(),
          notes: $("bookNotesInput").value.trim(),
        }),
      });
      showToast(`预约成功：${created.id}`);
      $("bookNameInput").value = "";
      $("bookNotesInput").value = "";
      loadCalendar();
    } catch (err) {
      showToast(err.message);
    }
  });

  // Logs & Tickets
  async function loadCalls(page = state.callsPage) {
    state.callsPage = Math.max(1, page);
    const params = new URLSearchParams();
    const d = $("logDateFilter").value;
    const o = $("logOutcomeFilter").value;
    if (d) params.set("date", d);
    if (o) params.set("outcome", o);
    params.set("page", String(state.callsPage));
    params.set("page_size", String(state.callsPageSize));

    const data = await api(`/api/calls?${params.toString()}`);
    state.callsTotal = Number(data.total || 0);
    const items = data.items || [];
    const bookedCnt = items.filter((c) => c.outcome === "booked" || c.outcome === "rescheduled").length;
    const escCnt = items.filter((c) => c.outcome === "escalated").length;
    const avgMs = items.length
      ? Math.round(items.reduce((acc, c) => acc + Number(c.duration_ms || 0), 0) / items.length)
      : 0;
    $("kpiTotalCalls").textContent = String(state.callsTotal);
    $("kpiBookedCalls").textContent = String(bookedCnt);
    $("kpiEscalatedCalls").textContent = String(escCnt);
    $("kpiAvgLatency").textContent = `${avgMs} ms`;

    const totalPages = Math.max(1, Math.ceil(state.callsTotal / state.callsPageSize));
    $("callsPageInfo").textContent = `第 ${state.callsPage} / ${totalPages} 页 · 共 ${state.callsTotal} 条`;
    $("callsPrevBtn").disabled = state.callsPage <= 1;
    $("callsNextBtn").disabled = state.callsPage >= totalPages;

    const tbody = $("callsTableBody");
    if (!data.items.length) {
      tbody.innerHTML = '<tr><td colspan="8" class="muted">暂无匹配的通话记录</td></tr>';
      return;
    }
    tbody.innerHTML = data.items
      .map(
        (c) => `
        <tr>
          <td><code>${escapeHtml(c.id)}</code></td>
          <td>${escapeHtml(c.started_at.replace("T", " ").replace("Z", ""))}</td>
          <td>${escapeHtml(c.caller_name)} <span class="hint-text">(${escapeHtml(c.phone_masked)})</span></td>
          <td>${escapeHtml(c.direction)} · ${escapeHtml(c.mode)}</td>
          <td>${escapeHtml((c.intent_sequence || []).join(" → ") || "-")}</td>
          <td><span class="pill ${c.outcome === "escalated" ? "pill-warn" : "pill-ok"}">${escapeHtml(c.outcome)}</span></td>
          <td>${c.duration_ms} ms</td>
          <td><button class="btn btn-sm btn-outline" data-call-detail="${escapeHtml(c.id)}">详情</button></td>
        </tr>
      `
      )
      .join("");

    tbody.querySelectorAll("[data-call-detail]").forEach((btn) => {
      btn.addEventListener("click", () => openCallDrawer(btn.dataset.callDetail));
    });
  }

  async function openCallDrawer(callId) {
    const detail = await api(`/api/calls/${encodeURIComponent(callId)}`);
    $("drawerTitle").textContent = `通话详情 · ${detail.id}`;
    $("drawerMeta").textContent = `${detail.caller_name} (${detail.phone_masked}) · 结果: ${detail.outcome} · 模式: ${detail.mode}`;
    const turnsHtml = (detail.turns || [])
      .map(
        (t) => `
        <div class="bubble ${escapeHtml(t.speaker)}" style="max-width:100%;">
          <div class="bubble-meta">${escapeHtml(t.speaker)} · ${escapeHtml(t.intent || "")} · ${escapeHtml(t.ts)}</div>
          <div>${escapeHtml(t.text)}</div>
        </div>
      `
      )
      .join("");
    const toolsHtml = (detail.tool_calls || [])
      .map(
        (tc) => `<div class="tool-item"><b>${escapeHtml(tc.tool)}</b><pre>${escapeHtml(JSON.stringify(tc, null, 2))}</pre></div>`
      )
      .join("");

    $("drawerBody").innerHTML = `
      <div class="stack-sm">
        <span class="section-label">逐轮转写</span>
        <div class="stack-sm">${turnsHtml || '<span class="muted">无对话记录</span>'}</div>
        <hr class="divider" />
        <span class="section-label">工具调用明细</span>
        <div class="stack-sm">${toolsHtml || '<span class="muted">无工具调用</span>'}</div>
      </div>
    `;
    $("callDrawer").classList.remove("hidden");
  }

  $("closeDrawerBtn").addEventListener("click", () => $("callDrawer").classList.add("hidden"));
  $("drawerBackdrop").addEventListener("click", () => $("callDrawer").classList.add("hidden"));
  $("logRefreshBtn").addEventListener("click", () => loadCalls(1));
  $("logClearFilterBtn").addEventListener("click", () => {
    $("logDateFilter").value = "";
    $("logOutcomeFilter").value = "";
    loadCalls(1);
  });
  $("callsPrevBtn").addEventListener("click", () => loadCalls(state.callsPage - 1));
  $("callsNextBtn").addEventListener("click", () => loadCalls(state.callsPage + 1));

  async function loadTickets() {
    const res = await api("/api/tickets");
    $("ticketsGrid").innerHTML = (res.items || [])
      .map(
        (t) => `
        <div class="ticket-card">
          <div class="card-header compact">
            <code>${escapeHtml(t.id)}</code>
            <span class="pill ${t.status === "escalated" ? "pill-warn" : "pill-ok"}">${escapeHtml(t.status)}</span>
          </div>
          <div><b>${escapeHtml(t.customer_name)}</b> (${escapeHtml(t.phone_masked)})</div>
          <div class="hint-text">问题：${escapeHtml(t.issue)} · ETA：${escapeHtml(t.eta)}</div>
          <div style="margin-top:4px;font-size:12px;">${escapeHtml(t.note)}</div>
        </div>
      `
      )
      .join("");
  }
  $("ticketsRefreshBtn").addEventListener("click", loadTickets);

  // Settings
  function populateServiceSelects(services) {
    const opts = (services || [])
      .map((s) => `<option value="${escapeHtml(s.name)}">${escapeHtml(s.name)} (${s.duration_min}分钟)</option>`)
      .join("");
    $("calServiceSelect").innerHTML = opts;
    $("bookServiceSelect").innerHTML = opts;
  }

  function addServiceRow(svc = { name: "", aliases: [], duration_min: 30, price: 0 }) {
    const row = document.createElement("div");
    row.className = "service-row";
    row.innerHTML = `
      <input type="text" class="svc-name" value="${escapeHtml(svc.name)}" placeholder="服务名" required />
      <input type="text" class="svc-aliases" value="${escapeHtml((svc.aliases || []).join(","))}" placeholder="别名逗号分隔" />
      <input type="number" class="svc-dur" value="${Number(svc.duration_min || 30)}" min="5" max="480" />
      <input type="number" class="svc-price" value="${Number(svc.price || 0)}" min="0" />
      <button type="button" class="btn btn-sm btn-danger svc-del">删</button>
    `;
    row.querySelector(".svc-del").addEventListener("click", () => row.remove());
    $("servicesEditor").appendChild(row);
  }

  async function loadSettings() {
    const s = await api("/api/settings");
    state.settings = s;
    $("businessNameLabel").textContent = `${s.business_name} · Twilio ConversationRelay`;
    $("setBusinessName").value = s.business_name || "";
    $("setOpenTime").value = s.open_time || "09:00";
    $("setCloseTime").value = s.close_time || "18:00";
    $("setSlotStep").value = s.slot_step_min || 30;
    $("setLeadTime").value = s.lead_time_min ?? 30;

    const days = new Set((s.work_days || []).map(Number));
    $("workDaysGroup").querySelectorAll("input[type=checkbox]").forEach((cb) => {
      cb.checked = days.has(Number(cb.value));
    });

    $("servicesEditor").innerHTML = "";
    (s.services || []).forEach(addServiceRow);
    populateServiceSelects(s.services);

    const t = s.templates || {};
    $("tplGreeting").value = t.greeting || "";
    $("tplBooking").value = t.booking_confirmed || "";
    $("tplReschedule").value = t.reschedule_confirmed || "";
    $("tplCancel").value = t.cancel_confirmed || "";
    $("tplEscalate").value = t.escalate || "";
    $("tplFallback").value = t.fallback || "";
  }

  $("addServiceBtn").addEventListener("click", () => addServiceRow());

  $("saveSettingsBtn").addEventListener("click", async () => {
    const services = Array.from($("servicesEditor").querySelectorAll(".service-row"))
      .map((row) => ({
        name: row.querySelector(".svc-name").value.trim(),
        aliases: row.querySelector(".svc-aliases").value
          .split(",")
          .map((x) => x.trim())
          .filter(Boolean),
        duration_min: Number(row.querySelector(".svc-dur").value) || 30,
        price: Number(row.querySelector(".svc-price").value) || 0,
      }))
      .filter((s) => s.name);

    const workDays = Array.from($("workDaysGroup").querySelectorAll("input:checked")).map((cb) => Number(cb.value));
    try {
      const updated = await api("/api/settings", {
        method: "PUT",
        body: JSON.stringify({
          business_name: $("setBusinessName").value.trim(),
          open_time: $("setOpenTime").value,
          close_time: $("setCloseTime").value,
          slot_step_min: Number($("setSlotStep").value),
          lead_time_min: Number($("setLeadTime").value),
          work_days: workDays,
          services,
          templates: {
            greeting: $("tplGreeting").value,
            booking_confirmed: $("tplBooking").value,
            reschedule_confirmed: $("tplReschedule").value,
            cancel_confirmed: $("tplCancel").value,
            escalate: $("tplEscalate").value,
            fallback: $("tplFallback").value,
          },
        }),
      });
      state.settings = updated;
      $("businessNameLabel").textContent = `${updated.business_name} · Twilio ConversationRelay`;
      populateServiceSelects(updated.services);
      showToast("营业规则与话术已保存并生效");
    } catch (err) {
      showToast(err.message);
    }
  });

  // Boot
  (async function init() {
    $("calDateInput").value = state.selectedDate;
    $("bookStartAtInput").value = `${state.selectedDate}T15:00`;
    await loadHealth();
    await loadSettings();
  })();
})();
