(() => {
  function formatLocalDate(d) {
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, "0");
    const day = String(d.getDate()).padStart(2, "0");
    return `${y}-${m}-${day}`;
  }

  const state = {
    activeCallId: null,
    activeTakenOver: false,
    settings: null,
    health: null,
    callsPage: 1,
    callsPageSize: 20,
    callsTotal: 0,
    selectedDate: formatLocalDate(new Date(Date.now() + 86400000)),
    activeSessions: [],
    sseSource: null,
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

  function switchView(target) {
    if (!$(`view-${target}`)) target = "overview";
    document.querySelectorAll(".nav-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.view === target);
    });
    document.querySelectorAll(".view").forEach((v) => {
      v.classList.toggle("active", v.id === `view-${target}`);
    });
    if (window.location.hash !== `#${target}`) {
      history.replaceState(null, "", target === "overview" ? window.location.pathname : `#${target}`);
    }
    if (target === "overview") loadOverviewCounts();
    if (target === "call-desk") {
      refreshActiveSessions();
      connectEventStream();
    }
    if (target === "calendar") loadCalendar();
    if (target === "logs") {
      loadCalls();
      loadTickets();
    }
    if (target === "settings") loadSettings();
  }

  // Primary Navigation & CTA links
  document.querySelectorAll(".nav-btn[data-view]").forEach((btn) => {
    btn.addEventListener("click", () => switchView(btn.dataset.view));
  });
  document.querySelectorAll("[data-nav-target]").forEach((el) => {
    el.addEventListener("click", () => switchView(el.dataset.navTarget));
  });

  // Sub-tabs in Call Desk left panel
  document.querySelectorAll(".sub-tab[data-desk-tab]").forEach((tab) => {
    tab.addEventListener("click", () => {
      const target = tab.dataset.deskTab;
      document.querySelectorAll(".sub-tab").forEach((t) => {
        const active = t === tab;
        t.classList.toggle("active", active);
        t.setAttribute("aria-selected", String(active));
      });
      $("deskTabSim").classList.toggle("active", target === "sim");
      $("deskTabOutbound").classList.toggle("active", target === "outbound");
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

  // Overview Live DB Snapshot
  async function loadOverviewCounts() {
    try {
      const [appts, waitlist, calls, active] = await Promise.all([
        api("/api/appointments"),
        api("/api/waitlist"),
        api("/api/calls?page=1&page_size=1"),
        api("/api/calls/active"),
      ]);
      const activeAppts = (appts.items || []).filter((a) => a.status !== "cancelled").length;
      const openWl = (waitlist.items || []).filter((w) => w.status === "waiting" || w.status === "notified").length;
      $("ovApptCount").textContent = String(activeAppts);
      $("ovWaitlistCount").textContent = String(openWl);
      $("ovCallCount").textContent = String(calls.total ?? 0);
      $("ovActiveCount").textContent = String(active.total ?? 0);
    } catch {
      // Keep placeholder dashes if offline during load
    }
  }

  // SSE Live Sessions Hub
  function renderLiveSessions() {
    const items = state.activeSessions || [];
    $("liveSessionsCount").textContent = `${items.length} 路在线`;
    $("liveSessionsCount").className = items.length ? "pill pill-ok" : "pill pill-idle";
    $("ovActiveCount").textContent = String(items.length);

    const box = $("liveSessionsList");
    if (!items.length) {
      box.innerHTML = '<span class="hint-text">当前无实时 WebSocket 来电，可在下方发起本地模拟通话或外呼。</span>';
      return;
    }
    box.innerHTML = items
      .map(
        (s) => `
        <button type="button" class="live-session-chip" data-live-call="${escapeHtml(s.call_id)}">
          <span>${escapeHtml(s.caller_name)} (${escapeHtml(s.phone_masked)})</span>
          <span class="pill ${s.taken_over ? "pill-warn" : "pill-ok"}">${s.taken_over ? "已接管" : "AI 托管"}</span>
        </button>
      `
      )
      .join("");
    box.querySelectorAll("[data-live-call]").forEach((btn) => {
      btn.addEventListener("click", () => loadCallIntoDesk(btn.dataset.liveCall));
    });
  }

  async function refreshActiveSessions() {
    try {
      const res = await api("/api/calls/active");
      state.activeSessions = res.items || [];
      renderLiveSessions();
    } catch {
      // ignore transient error
    }
  }

  function connectEventStream() {
    if (typeof EventSource === "undefined" || state.sseSource) return;
    try {
      const es = new EventSource("/api/calls/events");
      state.sseSource = es;
      es.onopen = () => {
        $("sseStatusDot").classList.add("connected");
      };
      es.onmessage = (evt) => {
        try {
          const data = JSON.parse(evt.data);
          if (data.type === "hello") {
            state.activeSessions = data.active_calls || [];
            renderLiveSessions();
          } else if (data.type === "call_started" || data.type === "call_ended" || data.type === "intervene" || data.type === "resumed") {
            refreshActiveSessions();
          } else if (data.type === "waitlist_notified") {
            const cnt = (data.matches || []).length;
            if (cnt > 0) showToast(`已释放空档，系统已将 ${cnt} 条同档候补标为待通知`);
            if ($("view-calendar").classList.contains("active")) loadWaitlist();
          } else if (data.type === "waitlist_joined" || data.type === "waitlist_promoted") {
            if ($("view-calendar").classList.contains("active")) loadWaitlist();
          } else if (data.type === "blackout_created" || data.type === "blackout_deleted" || data.type === "appointment_confirmed" || data.type === "appointment_reminded") {
            if ($("view-calendar").classList.contains("active")) loadCalendar();
          } else if (data.type === "turn" && data.call_id === state.activeCallId && data.taken_over) {
            renderCallerContext(data.caller_context);
          }
        } catch {
          // ignore malformed keep-alive payload
        }
      };
      es.onerror = () => {
        $("sseStatusDot").classList.remove("connected");
      };
    } catch {
      $("sseStatusDot").classList.remove("connected");
    }
  }

  async function loadCallIntoDesk(callId) {
    try {
      const detail = await api(`/api/calls/${encodeURIComponent(callId)}`);
      state.activeCallId = detail.id;
      state.activeTakenOver = Boolean(detail.state?.taken_over);
      $("activeCallId").textContent = detail.id;
      $("chatMessages").innerHTML = "";
      if (!(detail.turns || []).length) {
        $("chatMessages").innerHTML = '<div class="empty-state"><p>已接入实时会话，等待来电者说话。</p></div>';
      } else {
        detail.turns.forEach((t) => appendBubble(t.speaker, t.text, t.ts));
      }
      renderAgentState({
        call_id: detail.id,
        intent: (detail.intent_sequence || []).slice(-1)[0] || "",
        state: detail.state || {},
        tool_calls: detail.tool_calls || [],
        caller_context: detail.caller_context || {},
        taken_over: state.activeTakenOver,
      });
      showToast(`已载入会话 ${detail.id}`);
    } catch (err) {
      showToast(err.message);
    }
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

  function renderCallerContext(ctx) {
    const box = $("callerContextBox");
    if (!ctx || (!ctx.appointments?.length && !ctx.tickets?.length)) {
      box.innerHTML = '<span class="muted">首次来电或暂无关联预约与未结工单</span>';
      return;
    }
    const rows = [];
    if (ctx.is_repeat_caller) {
      rows.push('<div class="ctx-row"><strong>老客户识别</strong><span class="pill pill-ok">回头客</span></div>');
    }
    (ctx.appointments || []).slice(0, 2).forEach((a) => {
      rows.push(`<div class="ctx-row"><span>${escapeHtml(a.service)} · <code>${escapeHtml(a.id)}</code></span><span class="hint-text">${escapeHtml(a.start_at.slice(5, 16))}</span></div>`);
    });
    (ctx.tickets || []).slice(0, 2).forEach((t) => {
      rows.push(`<div class="ctx-row"><span>工单 <code>${escapeHtml(t.id)}</code></span><span class="pill pill-warn">${escapeHtml(t.status)}</span></div>`);
    });
    box.innerHTML = rows.join("");
  }

  function syncTakeoverUi(takenOver) {
    state.activeTakenOver = Boolean(takenOver);
    $("resumeAiBtn").classList.toggle("hidden", !state.activeTakenOver);
  }

  function renderAgentState(res) {
    $("activeCallId").textContent = res.call_id || state.activeCallId || "尚未开始";
    const intentLabels = {
      book: "预约 (book)",
      reschedule: "改期 (reschedule)",
      cancel: "取消 (cancel)",
      confirm: "到店确认 (confirm)",
      waitlist: "候补登记 (waitlist)",
      lookup_appointment: "预约查询 (lookup_appointment)",
      lookup_ticket: "工单查询 (lookup_ticket)",
      business_hours: "营业时间与服务 (business_hours)",
      escalate: "转人工 (escalate)",
      manual_takeover: "人工接管 (manual_takeover)",
      fallback: "兜底引导 (fallback)",
    };
    $("intentBadge").textContent = intentLabels[res.intent] || res.intent || "暂无";
    const awaiting = res.state?.awaiting_slot;
    $("awaitingSlotBadge").textContent = awaiting ? `· 等待补充: ${awaiting}` : "";

    const takenOver = Boolean(res.taken_over || res.state?.taken_over);
    syncTakeoverUi(takenOver);

    const pill = $("callStatusPill");
    if (takenOver) {
      pill.textContent = "已人工接管";
      pill.className = "pill pill-warn";
    } else if (res.should_end) {
      pill.textContent = "已转人工/结束";
      pill.className = "pill pill-warn";
    } else if (res.state?.completed) {
      pill.textContent = "本轮已完成";
      pill.className = "pill pill-ok";
    } else {
      pill.textContent = "通话进行中";
      pill.className = "pill pill-ok";
    }

    renderCallerContext(res.caller_context);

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
      if (res.taken_over) {
        appendBubble("system", "当前处于人工接管状态，AI 已暂停自动回复。", new Date().toISOString());
      } else if (res.reply) {
        appendBubble("agent", res.reply, new Date().toISOString());
      }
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
    syncTakeoverUi(false);
    $("activeCallId").textContent = "尚未开始";
    $("callStatusPill").textContent = "待机";
    $("callStatusPill").className = "pill pill-idle";
    $("intentBadge").textContent = "暂无";
    $("awaitingSlotBadge").textContent = "";
    $("callerContextBox").innerHTML = '<span class="muted">通话开始后自动匹配历史预约与工单...</span>';
    $("slotsContainer").innerHTML = '<span class="muted">等待提取槽位...</span>';
    $("toolTraceList").innerHTML = '<span class="muted">暂无工具调用</span>';
    $("chatMessages").innerHTML = '<div class="empty-state"><p>已开启全新模拟会话，请输入或点击左侧常用话术。</p></div>';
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
        body: JSON.stringify({ message: msg, hold_ai: true }),
      });
      appendBubble("agent", res.message, new Date().toISOString());
      syncTakeoverUi(res.taken_over);
      $("callStatusPill").textContent = "已人工接管";
      $("callStatusPill").className = "pill pill-warn";
      $("intentBadge").textContent = "人工接管 (manual_takeover)";
      $("interveneInput").value = "";
      showToast(res.delivered_live ? "已实时推送至通话流并暂停 AI" : "人工接管消息已记录，AI 已暂停");
    } catch (err) {
      showToast(err.message);
    }
  });

  $("resumeAiBtn").addEventListener("click", async () => {
    if (!state.activeCallId) return;
    try {
      await api(`/api/calls/${state.activeCallId}/resume`, { method: "POST" });
      syncTakeoverUi(false);
      appendBubble("system", "已恢复 AI 自动托管。", new Date().toISOString());
      $("callStatusPill").textContent = "通话进行中";
      $("callStatusPill").className = "pill pill-ok";
      showToast("已恢复 AI 自动托管");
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

    const showAll = $("calShowAllDates").checked;
    const confirmFilter = $("calConfirmFilter").value;
    const apptParams = new URLSearchParams();
    if (!showAll) apptParams.set("date", dateVal);
    if (confirmFilter) apptParams.set("confirmation_status", confirmFilter);
    const apptQs = apptParams.toString();

    const [avail, appts, cfmSum] = await Promise.all([
      api(`/api/availability?date=${encodeURIComponent(dateVal)}&service=${encodeURIComponent(serviceVal)}`),
      api(`/api/appointments${apptQs ? "?" + apptQs : ""}`),
      api(`/api/appointments/confirmation-summary?date=${encodeURIComponent(dateVal)}`),
      loadWaitlist(),
      loadBlackouts(),
    ]);

    $("cfmUnconfirmedCount").textContent = String(cfmSum.unconfirmed ?? 0);
    $("cfmRemindedCount").textContent = String(cfmSum.reminded ?? 0);
    $("cfmConfirmedCount").textContent = String(cfmSum.confirmed ?? 0);
    $("cfmReschedCount").textContent = String(cfmSum.reschedule_requested ?? 0);
    $("cfmBlackoutCount").textContent = String(cfmSum.blackout_impacted ?? 0);
    $("cfmHintText").textContent = `${cfmSum.date} 共 ${cfmSum.total_active ?? 0} 个有效预约 · 自动跳过已确认、无号码与停接冲突`;
    const board = $("slotsBoard");
    const openCnt = avail.slots.filter((s) => s.available).length;
    const bookedCnt = avail.slots.filter((s) => !s.available && s.reason === "booked").length;
    const blkCnt = avail.slots.filter((s) => !s.available && s.reason === "blackout").length;
    $("slotCountOpen").textContent = String(openCnt);
    $("slotCountBooked").textContent = String(bookedCnt);
    $("slotCountBlackout").textContent = String(blkCnt);

    const dayBlks = avail.blackouts || [];
    const noteEl = $("dayBlackoutSummary");
    if (dayBlks.length) {
      noteEl.innerHTML =
        "<strong>当日停接窗口：</strong>" +
        dayBlks
          .map((b) => {
            const sc = b.service_scope ? `（${escapeHtml(b.service_scope)}）` : "（全部服务）";
            return `${escapeHtml(b.start_time)}–${escapeHtml(b.end_time)} ${escapeHtml(b.reason)}${sc}`;
          })
          .join("；");
      noteEl.classList.remove("hidden");
    } else {
      noteEl.classList.add("hidden");
    }

    if (!avail.slots.length) {
      board.innerHTML = '<div class="muted">当日暂无可预约时段（非营业日）</div>';
    } else {
      board.innerHTML = avail.slots
        .map((s) => {
          const hhmm = s.start_at.split("T")[1];
          let cls = "open";
          let label = `${hhmm} 空闲`;
          let title = "";
          if (!s.available) {
            if (s.reason === "blackout") {
              cls = "blackout";
              label = `${hhmm} 停接`;
              title = ` title="${escapeHtml("停接原因：" + (s.blackout_reason || "临时停接"))}"`;
            } else if (s.reason === "booked") {
              cls = "busy";
              label = `${hhmm} 已占`;
            } else {
              cls = "busy";
              label = `${hhmm} 不可用`;
            }
          }
          return `<button type="button" class="slot-btn ${cls}" data-start="${escapeHtml(s.start_at)}"${title} ${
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

    $("apptCountLabel").textContent = `${appts.items.length} 条`;
    const list = $("appointmentsList");
    if (!appts.items.length) {
      list.innerHTML = '<div class="muted">暂无匹配的预约记录</div>';
      return;
    }
    const cfmMeta = {
      unconfirmed: ["pill-idle", "待提醒"],
      reminded: ["pill-info", "已提醒"],
      confirmed: ["pill-ok", "已确认"],
      reschedule_requested: ["pill-warn", "待改期"],
    };
    list.innerHTML = appts.items
      .map((a) => {
        const [cfmCls, cfmLabel] = cfmMeta[a.confirmation_status] || ["pill-idle", "待提醒"];
        const isActive = a.status !== "cancelled" && a.status !== "done";
        const canConfirm = isActive && a.confirmation_status !== "confirmed";
        return `
        <div class="appt-item">
          <div>
            <div>
              <b>${escapeHtml(a.customer_name)}</b> · ${escapeHtml(a.service)}
              <span class="appt-badges">
                <span class="pill ${a.status === "cancelled" ? "pill-err" : "pill-ok"}">${escapeHtml(a.status)}</span>
                ${a.status !== "cancelled" ? `<span class="pill ${cfmCls}">${escapeHtml(cfmLabel)}</span>` : ""}
              </span>
            </div>
            <div class="hint-text">${escapeHtml(a.start_at.replace("T", " "))} (${a.duration_min}分钟) · ${escapeHtml(a.phone_masked)} · <code>${escapeHtml(a.id)}</code></div>
          </div>
          <div class="appt-actions">
            ${
              a.status !== "cancelled"
                ? `${canConfirm ? `<button type="button" class="btn btn-sm btn-primary" data-confirm="${escapeHtml(a.id)}">确认到店</button>` : ""}
                   <button type="button" class="btn btn-sm btn-outline" data-remind="${escapeHtml(a.id)}">提醒外呼</button>
                   <button type="button" class="btn btn-sm btn-outline" data-done="${escapeHtml(a.id)}">完成</button>
                   <button type="button" class="btn btn-sm btn-danger" data-cancel="${escapeHtml(a.id)}">取消</button>`
                : ""
            }
          </div>
        </div>
      `;
      })
      .join("");

    list.querySelectorAll("[data-confirm]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await api(`/api/appointments/${encodeURIComponent(btn.dataset.confirm)}/confirm`, { method: "POST" });
          showToast(`已确认预约 ${btn.dataset.confirm} 准时到店`);
          loadCalendar();
        } catch (err) {
          showToast(err.message);
        }
      });
    });

    list.querySelectorAll("[data-cancel]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          const res = await api(`/api/appointments/${btn.dataset.cancel}`, { method: "DELETE" });
          const wlCount = (res.waitlist_matches || []).length;
          showToast(wlCount ? `已取消预约并标记 ${wlCount} 条候补待通知` : "已取消预约并释放时段");
          loadCalendar();
        } catch (err) {
          showToast(err.message);
        }
      });
    });

    list.querySelectorAll("[data-remind]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const apptId = btn.dataset.remind;
        try {
          const res = await api(`/api/appointments/${encodeURIComponent(apptId)}/remind`, { method: "POST" });
          showToast(`已触发${res.status === "queued" ? "Twilio" : "模拟"}提醒外呼 · ${res.call_id}（${res.to_masked}）`);
          loadCalendar();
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

  async function loadWaitlist() {
    const statusVal = $("wlStatusFilter").value;
    const qs = statusVal ? `?status=${encodeURIComponent(statusVal)}` : "";
    const res = await api(`/api/waitlist${qs}`);
    const items = res.items || [];
    const box = $("waitlistList");
    if (!items.length) {
      box.innerHTML = '<div class="muted">当前无匹配的候补记录</div>';
      return;
    }
    const statusPill = {
      waiting: ["pill-idle", "等待中"],
      notified: ["pill-warn", "待通知"],
      booked: ["pill-ok", "已转正"],
      cancelled: ["pill-err", "已取消"],
    };
    box.innerHTML = items
      .map((w) => {
        const [cls, label] = statusPill[w.status] || ["pill-idle", w.status];
        const canAct = w.status === "waiting" || w.status === "notified";
        const timePart = w.preferred_time ? ` ${w.preferred_time}` : " 任意时段";
        return `
          <div class="waitlist-item ${w.status === "notified" ? "is-notified" : ""}">
            <div class="waitlist-item-head">
              <div><strong>${escapeHtml(w.customer_name)}</strong> · ${escapeHtml(w.service)}</div>
              <span class="pill ${cls}">${escapeHtml(label)}</span>
            </div>
            <div class="hint-text">
              <code>${escapeHtml(w.id)}</code> · ${escapeHtml(w.desired_date)}${escapeHtml(timePart)} (${w.duration_min}分钟) · ${escapeHtml(w.phone_masked)}
            </div>
            ${w.notified_by_appt_id ? `<div class="hint-text">已由预约 <code>${escapeHtml(w.notified_by_appt_id)}</code> 释放空档</div>` : ""}
            ${
              canAct
                ? `<div class="waitlist-item-actions">
                     <button type="button" class="btn btn-sm btn-primary" data-wl-promote="${escapeHtml(w.id)}">转正预约</button>
                     <button type="button" class="btn btn-sm btn-outline" data-wl-notify="${escapeHtml(w.id)}">提醒外呼</button>
                     <button type="button" class="btn btn-sm btn-danger" data-wl-cancel="${escapeHtml(w.id)}">取消</button>
                   </div>`
                : ""
            }
          </div>
        `;
      })
      .join("");

    box.querySelectorAll("[data-wl-promote]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          const res = await api(`/api/waitlist/${btn.dataset.wlPromote}/promote`, {
            method: "POST",
            body: JSON.stringify({}),
          });
          showToast(`已转为正式预约 ${res.appointment.id}`);
          loadCalendar();
        } catch (err) {
          showToast(err.message);
        }
      });
    });

    box.querySelectorAll("[data-wl-notify]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          const res = await api(`/api/waitlist/${btn.dataset.wlNotify}/notify`, { method: "POST" });
          showToast(`已触发${res.status === "queued" ? "Twilio" : "模拟"}空位提醒 · ${res.call_id}`);
        } catch (err) {
          showToast(err.message);
        }
      });
    });

    box.querySelectorAll("[data-wl-cancel]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await api(`/api/waitlist/${btn.dataset.wlCancel}`, { method: "DELETE" });
          showToast("已取消候补记录");
          loadWaitlist();
        } catch (err) {
          showToast(err.message);
        }
      });
    });
  }

  $("wlStatusFilter").addEventListener("change", loadWaitlist);
  $("wlRefreshBtn").addEventListener("click", loadWaitlist);

  // Blackout Windows Management
  async function notifyBlackoutImpacted(blackoutId) {
    try {
      const res = await api(`/api/blackouts/${encodeURIComponent(blackoutId)}/notify-impacted`, {
        method: "POST",
      });
      const skipNote = res.skipped_no_phone ? `，${res.skipped_no_phone} 条未留号码` : "";
      showToast(`已发起 ${res.notified_count} 路改期提醒外呼（脱敏）${skipNote}`);
    } catch (err) {
      showToast(err.message);
    }
  }

  async function loadBlackouts() {
    const onlySelected = $("blkFilterSelectedDate").checked;
    const dateVal = $("calDateInput").value || state.selectedDate;
    const qs = onlySelected ? `?date=${encodeURIComponent(dateVal)}` : `?from_date=${encodeURIComponent(formatLocalDate(new Date()))}`;
    const res = await api(`/api/blackouts${qs}`);
    const items = res.items || [];
    $("blkCountBadge").textContent = `${items.length} 条生效`;
    $("blkCountBadge").className = items.length ? "pill pill-warn" : "pill pill-idle";

    const box = $("blackoutList");
    if (!items.length) {
      box.innerHTML = '<div class="muted">当前无生效中的临时停接或午休封锁时段</div>';
      return;
    }
    box.innerHTML = items
      .map((b) => {
        const scopeLabel = b.service_scope ? escapeHtml(b.service_scope) : "全部服务";
        const impacted = Number(b.impacted_count || 0);
        return `
          <div class="waitlist-item ${impacted > 0 ? "is-impacted" : ""}">
            <div class="waitlist-item-head">
              <div><strong>${escapeHtml(b.block_date)}</strong> · ${escapeHtml(b.start_time)}–${escapeHtml(b.end_time)}</div>
              <span class="pill ${impacted > 0 ? "pill-warn" : "pill-idle"}">${impacted > 0 ? `影响 ${impacted} 个预约` : scopeLabel}</span>
            </div>
            <div class="hint-text">
              原因：${escapeHtml(b.reason)} · 范围：${scopeLabel} · <code>${escapeHtml(b.id)}</code>
            </div>
            <div class="waitlist-item-actions">
              ${
                impacted > 0
                  ? `<button type="button" class="btn btn-sm btn-primary" data-blk-notify="${escapeHtml(b.id)}">通知受影响客户</button>`
                  : ""
              }
              <button type="button" class="btn btn-sm btn-danger" data-blk-del="${escapeHtml(b.id)}">移除停接</button>
            </div>
          </div>
        `;
      })
      .join("");

    box.querySelectorAll("[data-blk-notify]").forEach((btn) => {
      btn.addEventListener("click", () => notifyBlackoutImpacted(btn.dataset.blkNotify));
    });
    box.querySelectorAll("[data-blk-del]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await api(`/api/blackouts/${encodeURIComponent(btn.dataset.blkDel)}`, { method: "DELETE" });
          $("blackoutImpactBanner").classList.add("hidden");
          showToast("已移除停接时段并恢复可约");
          loadCalendar();
        } catch (err) {
          showToast(err.message);
        }
      });
    });
  }

  $("blkFilterSelectedDate").addEventListener("change", loadBlackouts);
  $("blkRefreshBtn").addEventListener("click", loadBlackouts);
  $("blackoutForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const created = await api("/api/blackouts", {
        method: "POST",
        body: JSON.stringify({
          block_date: $("blkDateInput").value,
          start_time: $("blkStartInput").value,
          end_time: $("blkEndInput").value,
          reason: $("blkReasonInput").value.trim(),
          service_scope: $("blkServiceSelect").value,
        }),
      });
      const impacted = created.impacted_appointments || [];
      const banner = $("blackoutImpactBanner");
      if (impacted.length) {
        const listText = impacted
          .map((a) => `${a.customer_name} (${a.phone_masked}) · ${a.start_at} ${a.service} [${a.id}]`)
          .join("；");
        banner.innerHTML = `
          <div class="impact-banner-copy">
            <strong>检测到 ${impacted.length} 个已预约时段与「${escapeHtml(created.reason)}」重叠</strong>
            <span>${escapeHtml(listText)}</span>
          </div>
          <button type="button" class="btn btn-sm btn-primary" id="bannerNotifyBtn">立即提醒受影响客户</button>
        `;
        banner.classList.remove("hidden");
        $("bannerNotifyBtn").addEventListener("click", () => notifyBlackoutImpacted(created.id));
        showToast(`已新增停接 ${created.id}，注意 ${impacted.length} 个预约受影响`);
      } else {
        banner.classList.add("hidden");
        showToast(`已新增停接时段：${created.id}`);
      }
      $("blkReasonInput").value = "";
      loadCalendar();
    } catch (err) {
      showToast(err.message);
    }
  });
  $("waitlistForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const created = await api("/api/waitlist", {
        method: "POST",
        body: JSON.stringify({
          customer_name: $("wlNameInput").value.trim(),
          phone: $("wlPhoneInput").value.trim(),
          service: $("wlServiceSelect").value,
          desired_date: $("wlDateInput").value,
          preferred_time: $("wlTimeInput").value || "",
        }),
      });
      showToast(`已加入候补队列：${created.id}`);
      $("wlNameInput").value = "";
      $("wlPhoneInput").value = "";
      loadWaitlist();
    } catch (err) {
      showToast(err.message);
    }
  });

  $("calRefreshBtn").addEventListener("click", loadCalendar);
  $("calShowAllDates").addEventListener("change", loadCalendar);
  $("calConfirmFilter").addEventListener("change", loadCalendar);
  $("batchRemindBtn").addEventListener("click", async () => {
    const dateVal = $("calDateInput").value || state.selectedDate;
    try {
      const res = await api("/api/appointments/remind-unconfirmed", {
        method: "POST",
        body: JSON.stringify({ date: dateVal, include_reminded: false }),
      });
      const notes = [];
      if (res.skipped_confirmed) notes.push(`跳过已确认 ${res.skipped_confirmed}`);
      if (res.skipped_already_reminded) notes.push(`跳过已提醒 ${res.skipped_already_reminded}`);
      if (res.skipped_blackout) notes.push(`停接拦截 ${res.skipped_blackout}`);
      if (res.skipped_no_phone) notes.push(`无号跳过 ${res.skipped_no_phone}`);
      const tail = notes.length ? `（${notes.join(" · ")}）` : "";
      showToast(`已发送 ${res.sent_count} 路提醒外呼${tail}`);
      loadCalendar();
    } catch (err) {
      showToast(err.message);
    }
  });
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
          <td>${escapeHtml((c.intent_sequence || []).join(" -> ") || "-")}</td>
          <td><span class="pill ${c.outcome === "escalated" ? "pill-warn" : "pill-ok"}">${escapeHtml(c.outcome)}</span></td>
          <td>${c.duration_ms} ms</td>
          <td><button type="button" class="btn btn-sm btn-outline" data-call-detail="${escapeHtml(c.id)}">详情</button></td>
        </tr>
      `
      )
      .join("");

    tbody.querySelectorAll("[data-call-detail]").forEach((btn) => {
      btn.addEventListener("click", () => openCallDrawer(btn.dataset.callDetail));
    });
  }

  function closeDrawer() {
    $("callDrawer").classList.add("hidden");
    $("callDrawer").setAttribute("aria-hidden", "true");
  }

  async function openCallDrawer(callId) {
    const detail = await api(`/api/calls/${encodeURIComponent(callId)}`);
    $("drawerTitle").textContent = `通话详情 · ${detail.id}`;
    const ctxTag = detail.caller_context?.is_repeat_caller ? " · 回头客" : "";
    $("drawerMeta").textContent = `${detail.caller_name} (${detail.phone_masked}) · 结果: ${detail.outcome} · 模式: ${detail.mode}${ctxTag}`;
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
    $("callDrawer").setAttribute("aria-hidden", "false");
    $("closeDrawerBtn").focus();
  }

  $("closeDrawerBtn").addEventListener("click", closeDrawer);
  $("drawerBackdrop").addEventListener("click", closeDrawer);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !$("callDrawer").classList.contains("hidden")) {
      closeDrawer();
    }
  });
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
    $("wlServiceSelect").innerHTML = opts;
    const scopeOpts = (services || [])
      .map((s) => `<option value="${escapeHtml(s.name)}">${escapeHtml(s.name)}</option>`)
      .join("");
    $("blkServiceSelect").innerHTML = `<option value="">全部服务</option>${scopeOpts}`;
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
    $("tplConfirm").value = t.confirm_confirmed || "";
    $("tplWaitlist").value = t.waitlist_confirmed || "";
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
            confirm_confirmed: $("tplConfirm").value,
            waitlist_confirmed: $("tplWaitlist").value,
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
    const initialView = (window.location.hash || "").replace("#", "").trim() || "overview";
    const target = $(`view-${initialView}`) ? initialView : "overview";
    document.querySelectorAll(".nav-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.view === target);
    });
    document.querySelectorAll(".view").forEach((v) => {
      v.classList.toggle("active", v.id === `view-${target}`);
    });
    $("calDateInput").value = state.selectedDate;
    $("wlDateInput").value = state.selectedDate;
    $("blkDateInput").value = state.selectedDate;
    $("bookStartAtInput").value = `${state.selectedDate}T15:00`;
    await loadHealth();
    await loadSettings();
    switchView(target);
    await refreshActiveSessions();
  })();
})();
