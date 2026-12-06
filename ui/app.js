/* QQ AI 助手 · 设置面板前端 */
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

const state = {
  cfg: null,
  meta: null,
  status: null,
  page: "overview",
  logsSince: 0,
  logLevel: "all",
  personaSel: "warm",
  personaTab: "password",
  chatHistory: [],
  busy: false,
};

/* ------------------------------ 基础工具 ------------------------------ */
async function api(path, options = {}) {
  const opts = { headers: { "Content-Type": "application/json" }, ...options };
  if (opts.body && typeof opts.body !== "string") opts.body = JSON.stringify(opts.body);
  const res = await fetch(path, opts);
  const text = await res.text();
  let data = {};
  try { data = text ? JSON.parse(text) : {}; } catch (e) { data = { raw: text }; }
  if (!res.ok) throw new Error(data.detail || data.message || `请求失败（${res.status}）`);
  return data;
}

let toastTimer = null;
function toast(msg, isError = false) {
  const el = $("#toast");
  el.textContent = msg;
  el.className = "toast" + (isError ? " err" : "");
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.hidden = true; }, 3200);
}

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => (
  { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const fmtUptime = (sec) => {
  if (!sec) return "—";
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60);
  return h ? `${h}h ${m}m` : `${m}m ${sec % 60}s`;
};

/* ------------------------------ 路由 ------------------------------ */
const PAGE_META = {
  overview: ["概览", "今天也和 TA 好好说话"],
  config: ["QQ 助手配置", "账号、模型与连接方式"],
  persona: ["人物性格", "决定 TA 在 QQ 里怎么说话"],
  capability: ["消息能力", "语音、图片与表情包"],
  logs: ["运行日志", "实时输出，敏感信息已脱敏"],
  about: ["关于", "插件信息与使用说明"],
};

function goto(page) {
  state.page = page;
  $$(".nav-item").forEach((b) => b.classList.toggle("active", b.dataset.page === page));
  $$(".page").forEach((p) => p.classList.toggle("active", p.id === `page-${page}`));
  const [title, sub] = PAGE_META[page] || ["", ""];
  $("#page-title").textContent = title;
  $("#page-sub").textContent = sub;
  $(".sidebar").classList.remove("open");
  if (location.hash !== `#${page}`) history.replaceState(null, "", `#${page}`);
  if (page === "logs") renderLogs();
}

$("#nav").addEventListener("click", (e) => {
  const btn = e.target.closest(".nav-item");
  if (btn) goto(btn.dataset.page);
});
$$("[data-goto]").forEach((b) => b.addEventListener("click", () => goto(b.dataset.goto)));

/* ------------------------------ 配置读取与填充 ------------------------------ */
const FIELDS = {
  account: "#f-account", protocol: "#f-protocol", ws: "#f-ws", http: "#f-http",
  base: "#f-base", model: "#f-model", vmodel: "#f-vmodel", turns: "#f-turns",
  temp: "#f-temp", maxtok: "#f-maxtok", nickname: "#f-nickname", tone: "#f-tone",
  catch: "#f-catch", custom: "#f-custom", emoji: "#f-emoji",
  auto: "#f-auto", private: "#f-private", groups: "#f-groups", at: "#f-at",
  voice: "#f-voice", voiceName: "#f-voice-name", voiceRate: "#f-voice-rate",
  voiceProb: "#f-voice-prob", vision: "#f-vision", sticker: "#f-sticker",
  split: "#f-split", bubble: "#f-bubble", whitelist: "#f-whitelist",
  password: "#f-password", key: "#f-key", token: "#f-token",
};

function fillForm(cfg) {
  const qq = cfg.qq, ai = cfg.ai, p = cfg.persona, cap = cfg.capability;
  $(FIELDS.account).value = qq.account || "";
  $(FIELDS.protocol).value = qq.protocol || "napcat";
  $(FIELDS.ws).value = qq.ws_url || "";
  $(FIELDS.http).value = qq.http_url || "";
  $(FIELDS.password).value = "";
  $(FIELDS.password).placeholder = qq.has_password ? "已加密保存（••••），留空不改" : "填写密码，或改用扫码登录";
  $(FIELDS.token).value = "";
  $(FIELDS.token).placeholder = qq.access_token ? "已保存，留空不改" : "协议端没设置就留空";
  $(FIELDS.key).value = "";
  $(FIELDS.key).placeholder = ai.has_api_key ? "已加密保存（••••），留空不改" : "sk-...";
  $(FIELDS.base).value = ai.base_url || "";
  $(FIELDS.model).value = ai.model || "";
  $(FIELDS.vmodel).value = ai.vision_model || "";
  $(FIELDS.turns).value = ai.history_turns;
  $(FIELDS.temp).value = ai.temperature;
  $("#temp-val").textContent = Number(ai.temperature).toFixed(2);
  $(FIELDS.maxtok).value = ai.max_tokens;

  $(FIELDS.nickname).value = p.nickname || "";
  $(FIELDS.tone).value = p.tone;
  $("#tone-val").textContent = p.tone;
  $(FIELDS.catch).value = p.catchphrase || "";
  $(FIELDS.custom).value = p.custom_prompt || "";
  $(FIELDS.emoji).checked = !!p.use_emoji;
  state.personaSel = p.preset_id || "warm";

  $(FIELDS.auto).checked = !!qq.auto_connect;
  $(FIELDS.private).checked = !!qq.private_enabled;
  $(FIELDS.groups).checked = !!qq.groups_enabled;
  $(FIELDS.at).checked = !!qq.group_need_at;
  $(FIELDS.whitelist).value = (qq.whitelist || []).join("\n");

  $(FIELDS.voice).checked = !!cap.voice_reply;
  $(FIELDS.voiceName).value = cap.voice_name;
  $(FIELDS.voiceRate).value = cap.voice_rate;
  $(FIELDS.voiceProb).value = cap.voice_probability;
  $("#prob-val").textContent = `${cap.voice_probability}%`;
  $(FIELDS.vision).checked = !!cap.image_understand;
  $(FIELDS.sticker).checked = !!cap.sticker_reply;
  $(FIELDS.split).checked = !!cap.split_long;
  $(FIELDS.bubble).value = cap.max_bubble_chars;
  $("#bubble-val").textContent = cap.max_bubble_chars;

  setLoginTab(qq.login_mode || "password");
  markPersona();
  updateBadges();
  updateHero();
}

function updateBadges() {
  const cfg = state.cfg;
  if (!cfg) return;
  const acc = cfg.qq.account;
  $("#account-badge").textContent = acc ? `已配置 ${acc}` : "未配置";
  $("#account-badge").className = "badge" + (acc ? " ok" : "");
  const hasKey = cfg.ai.has_api_key && cfg.ai.model;
  $("#model-badge").textContent = hasKey ? cfg.ai.model : "离线演示";
  $("#model-badge").className = "badge" + (hasKey ? " ok" : " warn");

  const preset = (state.meta?.personas || []).find((x) => x.id === state.personaSel);
  $("#persona-badge").textContent = preset ? preset.name : "自定义";
  $("#pv-name").textContent = cfg.persona.nickname || "小助手";
}

function updateHero() {
  const preset = (state.meta?.personas || []).find((x) => x.id === state.personaSel);
  if (preset) {
    $("#hero-avatar").textContent = preset.emoji;
    $("#hero-persona").textContent = preset.name;
    $("#hero-nick").textContent = state.cfg?.persona?.nickname || "小助手";
  }
}

function collect() {
  const qq = {
    account: $(FIELDS.account).value.trim(),
    protocol: $(FIELDS.protocol).value,
    ws_url: $(FIELDS.ws).value.trim(),
    http_url: $(FIELDS.http).value.trim(),
    auto_connect: $(FIELDS.auto).checked,
    private_enabled: $(FIELDS.private).checked,
    groups_enabled: $(FIELDS.groups).checked,
    group_need_at: $(FIELDS.at).checked,
    login_mode: state.personaTab,
    whitelist: $(FIELDS.whitelist).value.split(/\n+/).map((s) => s.trim()).filter(Boolean),
  };
  const pwd = $(FIELDS.password).value;
  if (pwd) qq.password = pwd;
  const token = $(FIELDS.token).value;
  if (token) qq.access_token = token;

  const ai = {
    base_url: $(FIELDS.base).value.trim(),
    model: $(FIELDS.model).value.trim(),
    vision_model: $(FIELDS.vmodel).value.trim(),
    history_turns: Number($(FIELDS.turns).value || 8),
    temperature: Number($(FIELDS.temp).value),
    max_tokens: Number($(FIELDS.maxtok).value || 512),
  };
  const key = $(FIELDS.key).value;
  if (key) ai.api_key = key;

  const persona = {
    preset_id: state.personaSel,
    nickname: $(FIELDS.nickname).value.trim() || "小助手",
    tone: Number($(FIELDS.tone).value),
    use_emoji: $(FIELDS.emoji).checked,
    length: $(".segmented .active")?.dataset.v || "medium",
    catchphrase: $(FIELDS.catch).value.trim(),
    custom_prompt: $(FIELDS.custom).value.trim(),
  };

  const capability = {
    voice_reply: $(FIELDS.voice).checked,
    voice_name: $(FIELDS.voiceName).value,
    voice_rate: $(FIELDS.voiceRate).value,
    voice_probability: Number($(FIELDS.voiceProb).value),
    image_understand: $(FIELDS.vision).checked,
    sticker_reply: $(FIELDS.sticker).checked,
    split_long: $(FIELDS.split).checked,
    max_bubble_chars: Number($(FIELDS.bubble).value),
  };
  return { qq, ai, persona, capability };
}

/* ------------------------------ 登录方式 ------------------------------ */
function setLoginTab(mode) {
  state.personaTab = mode;
  $$("#login-tabs .tab").forEach((t) => t.classList.toggle("active", t.dataset.mode === mode));
  $("#field-password").style.display = mode === "password" ? "" : "none";
  $("#qr-note").hidden = mode !== "qrcode";
}
$("#login-tabs").addEventListener("click", (e) => {
  const tab = e.target.closest(".tab");
  if (tab) setLoginTab(tab.dataset.mode);
});
$("#menu-btn").addEventListener("click", () => $(".sidebar").classList.toggle("open"));
$("#toggle-pwd").addEventListener("click", () => {
  const input = $("#f-password");
  input.type = input.type === "password" ? "text" : "password";
});

/* ------------------------------ 保存 / 校验 ------------------------------ */
async function saveConfig(showToast = true) {
  const patch = collect();
  const data = await api("/api/config", { method: "POST", body: patch });
  state.cfg = data.config;
  fillForm(state.cfg);
  if (showToast) toast("配置已保存");
  return state.cfg;
}

$("#btn-save").addEventListener("click", async () => {
  try { await saveConfig(); } catch (e) { toast(e.message, true); }
});

const $verifyModal = $("#verify-modal");
const $verifySteps = $("#verify-steps");

function stepRow(item, status = "run") {
  const icon = status === "ok" ? "✓" : status === "bad" ? "!" : "…";
  const node = document.createElement("div");
  node.className = `step ${status}`;
  node.innerHTML = `<div class="ico">${icon}</div>
    <div class="txt"><b>${esc(item.name)}</b><span>${esc(item.detail || "检查中…")}</span></div>`;
  return node;
}

$("#btn-save-verify").addEventListener("click", async () => {
  if (state.busy) return;
  const patch = collect();
  if (!patch.qq.account) { toast("先填一下 QQ 号", true); return; }
  state.busy = true;
  const btn = $("#btn-save-verify");
  btn.disabled = true;
  btn.textContent = "连接中…";

  $verifyModal.hidden = false;
  $verifySteps.innerHTML = "";
  $("#verify-close").hidden = true;
  const pending = ["QQ 账号", "模型接口", "QQ 协议端"].map((name) => {
    const row = stepRow({ name, detail: "检查中…" }, "run");
    $verifySteps.appendChild(row);
    return row;
  });

  try {
    const data = await api("/api/config/verify", { method: "POST", body: patch });
    // 逐步点亮，避免结果"啪"一下全出来
    for (let i = 0; i < data.steps.length; i += 1) {
      const item = data.steps[i];
      const row = pending[i] || stepRow(item, "run");
      if (!pending[i]) $verifySteps.appendChild(row);
      await new Promise((r) => setTimeout(r, 380));
      const status = item.ok ? "ok" : (item.soft ? "bad" : "bad");
      const fresh = stepRow(item, status);
      row.replaceWith(fresh);
      pending[i] = fresh;
    }
    const okCount = data.steps.filter((s) => s.ok).length;
    toast(data.started ? "已连接，去 QQ 里说句话吧" : `检查完成：${okCount}/${data.steps.length} 项通过`,
      !data.started);
    state.cfg = await api("/api/config");
    fillForm(state.cfg);
    refreshStatus();
  } catch (e) {
    toast(e.message, true);
  } finally {
    state.busy = false;
    btn.disabled = false;
    btn.textContent = "保存并连接";
    $("#verify-close").hidden = false;
  }
});

$("#verify-close").addEventListener("click", () => { $verifyModal.hidden = true; });

/* ------------------------------ 测试按钮 ------------------------------ */
$("#btn-test-model").addEventListener("click", async () => {
  const el = $("#model-result");
  el.className = "inline-result";
  el.textContent = "测试中…";
  try {
    await saveConfig(false);
    const res = await api("/api/llm/test", { method: "POST" });
    if (res.ok) {
      el.className = "inline-result ok";
      el.textContent = `连通 · ${res.latency_ms}ms · “${res.message}”`;
    } else {
      el.className = "inline-result err";
      el.textContent = res.message || "连接失败";
    }
  } catch (e) {
    el.className = "inline-result err";
    el.textContent = e.message;
  }
});

$("#btn-probe").addEventListener("click", async () => {
  toast("正在探测协议端…");
  try {
    const res = await api("/api/qq/probe", { method: "POST" });
    toast(res.ok ? `协议端连通：${res.nickname || res.self_id || "OK"}` : res.message, !res.ok);
  } catch (e) { toast(e.message, true); }
});

$("#btn-test-llm").addEventListener("click", () => $("#btn-test-model").click());

$("#btn-reset-ctx").addEventListener("click", async () => {
  try {
    const res = await api("/api/bot/reset", { method: "POST", body: {} });
    toast(`已清空 ${res.cleared} 段对话记忆`);
  } catch (e) { toast(e.message, true); }
});

/* ------------------------------ 启停 ------------------------------ */
$("#btn-toggle-run").addEventListener("click", async () => {
  const running = state.status?.running;
  try {
    await saveConfig(false);
    const res = await api(running ? "/api/bot/stop" : "/api/bot/start", { method: "POST" });
    state.status = res;
    renderStatus(res);
    toast(running ? "已停止" : (res.status === "online" ? "已上线" : "正在连接协议端…"));
  } catch (e) { toast(e.message, true); }
});

/* ------------------------------ 性格 ------------------------------ */
function renderPersonaGrid() {
  const grid = $("#persona-grid");
  grid.innerHTML = (state.meta?.personas || []).map((p) => `
    <button class="persona ${p.id === state.personaSel ? "sel" : ""}" data-id="${p.id}">
      <span class="check">✓</span>
      <div class="emo">${p.emoji}</div>
      <b>${esc(p.name)}</b>
      <p>${esc(p.tagline)}</p>
    </button>`).join("");
}

function markPersona() {
  $$(".persona").forEach((n) => n.classList.toggle("sel", n.dataset.id === state.personaSel));
  $("#field-custom").hidden = state.personaSel !== "custom";
  const preset = (state.meta?.personas || []).find((x) => x.id === state.personaSel);
  if (preset) {
    $("#pv-reply").textContent = preset.sample;
    $("#persona-badge").textContent = preset.name;
    $("#hero-avatar").textContent = preset.emoji;
    $("#hero-persona").textContent = preset.name;
  }
}

$("#persona-grid").addEventListener("click", (e) => {
  const card = e.target.closest(".persona");
  if (!card) return;
  state.personaSel = card.dataset.id;
  markPersona();
});

$("#length-seg").addEventListener("click", (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  $$("#length-seg button").forEach((x) => x.classList.toggle("active", x === b));
});

$("#f-tone").addEventListener("input", (e) => { $("#tone-val").textContent = e.target.value; });
$("#f-temp").addEventListener("input", (e) => { $("#temp-val").textContent = Number(e.target.value).toFixed(2); });
$("#f-voice-prob").addEventListener("input", (e) => { $("#prob-val").textContent = `${e.target.value}%`; });
$("#f-bubble").addEventListener("input", (e) => { $("#bubble-val").textContent = e.target.value; });

$("#btn-save-persona").addEventListener("click", async () => {
  try {
    await saveConfig(false);
    const res = await api("/api/persona/preview", { method: "POST", body: {
      preset_id: state.personaSel,
      nickname: $(FIELDS.nickname).value.trim(),
      tone: Number($(FIELDS.tone).value),
      use_emoji: $(FIELDS.emoji).checked,
      length: $(".segmented .active")?.dataset.v || "medium",
      catchphrase: $(FIELDS.catch).value.trim(),
      custom_prompt: $(FIELDS.custom).value.trim(),
    }});
    $("#pv-reply").textContent = res.text;
    toast("性格设置已保存，立即生效");
  } catch (e) { toast(e.message, true); }
});

$("#btn-try").addEventListener("click", async () => {
  const input = $("#pv-input");
  const text = input.value.trim();
  if (!text) return;
  const bubbles = $("#bubbles");
  bubbles.insertAdjacentHTML("beforeend", `<div class="bub them">${esc(text)}</div>`);
  input.value = "";
  bubbles.scrollTop = bubbles.scrollHeight;
  const waiting = document.createElement("div");
  waiting.className = "bub me";
  waiting.textContent = "…";
  bubbles.appendChild(waiting);

  try {
    await saveConfig(false);
    const res = await api("/api/chat/test", { method: "POST", body: { text, history: state.chatHistory } });
    if (!res.ok) throw new Error(res.error || "模型没有响应");
    waiting.textContent = res.text;
    state.chatHistory.push({ role: "user", content: text }, { role: "assistant", content: res.text });
    state.chatHistory = state.chatHistory.slice(-8);
    $("#pv-note").textContent = `模型 ${res.model} · ${res.latency_ms}ms${res.offline ? " · 离线演示" : ""}`;
  } catch (e) {
    waiting.textContent = `（没接上：${e.message}）`;
  }
  bubbles.scrollTop = bubbles.scrollHeight;
});

$("#pv-input").addEventListener("keydown", (e) => { if (e.key === "Enter") $("#btn-try").click(); });

/* ------------------------------ 能力 ------------------------------ */
$("#f-voice").addEventListener("change", (e) => {
  $("#voice-opts").style.opacity = e.target.checked ? "1" : ".45";
});

$("#btn-save-cap").addEventListener("click", async () => {
  try { await saveConfig(); } catch (e) { toast(e.message, true); }
});

/* ------------------------------ 日志 ------------------------------ */
function appendLogs(items) {
  const term = $("#terminal");
  if (!term) return;
  if (!items.length) return;
  if (term.querySelector(".empty")) term.innerHTML = "";
  const nearBottom = term.scrollHeight - term.scrollTop - term.clientHeight < 60;
  items.forEach((it) => {
    const div = document.createElement("div");
    const lv = it.level === "ok" ? "ok" : it.level === "warn" ? "warn" : it.level === "error" ? "error" : "info";
    div.className = `line ${lv}`;
    div.dataset.level = lv;
    div.innerHTML = `<span class="t">${it.t}</span><span class="lv">${lv.toUpperCase()}</span><span class="m">${esc(it.msg)}</span>`;
    if (state.logLevel !== "all" && lv !== state.logLevel) div.style.display = "none";
    term.appendChild(div);
  });
  while (term.children.length > 600) term.removeChild(term.firstChild);
  if (nearBottom) term.scrollTop = term.scrollHeight;
}

function renderLogs() {
  const term = $("#terminal");
  if (!term.children.length) {
    term.innerHTML = '<div class="empty">等待日志…</div>';
  }
}

async function pollLogs() {
  try {
    const res = await api(`/api/logs?since=${state.logsSince}`);
    if (res.items.length) {
      state.logsSince = res.last;
      appendLogs(res.items);
    }
  } catch (e) { /* 忽略轮询错误 */ }
}

$(".log-tools").addEventListener("click", (e) => {
  const chip = e.target.closest(".chip");
  if (!chip) return;
  state.logLevel = chip.dataset.level;
  $$(".log-tools .chip").forEach((c) => c.classList.toggle("active", c === chip));
  $$("#terminal .line").forEach((line) => {
    line.style.display = state.logLevel === "all" || line.dataset.level === state.logLevel ? "" : "none";
  });
});

/* ------------------------------ 状态 ------------------------------ */
function renderStatus(st) {
  state.status = st;
  const pill = $("#status-pill");
  const text = $("#status-text");
  const map = {
    online: ["online", "在线"],
    connecting: ["connecting", "连接中"],
    error: ["error", "连接异常"],
    stopped: ["", "未连接"],
  };
  const [cls, label] = map[st.status] || ["", "未连接"];
  pill.className = "pill " + cls;
  text.textContent = label;
  $("#btn-toggle-run").textContent = st.running ? "停止" : "启动";

  $("#k-ws").textContent = st.ws_url || "—";
  $("#k-account").textContent = st.self_id || st.account || "—";
  $("#k-nick").textContent = st.nickname || "—";
  $("#k-reconnect").textContent = st.reconnects ?? 0;
  $("#k-actions").textContent = st.actions_sent ?? 0;
  $("#uptime").textContent = st.uptime_sec ? `已运行 ${fmtUptime(st.uptime_sec)}` : "—";

  const s = st.stats || {};
  $("#m-received").textContent = s.received ?? 0;
  $("#m-replied").textContent = s.replied ?? 0;
  $("#m-fail").textContent = `失败 ${s.failed ?? 0}`;
  $("#m-latency").innerHTML = `${s.avg_latency_ms ?? 0}<em>ms</em>`;
  $("#m-voice").textContent = s.voice_sent ?? 0;

  if (st.last_error) text.title = st.last_error;
}

function renderFeed(items) {
  const feed = $("#feed");
  if (!items || !items.length) return;
  feed.innerHTML = items.slice(-14).map((it) => {
    const time = new Date((it.at || 0) * 1000).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" });
    return `<div class="feed-item ${it.dir === "out" ? "out" : "in"}">
      <div class="who">${esc((it.who || "?").slice(0, 1))}</div>
      <div class="feed-body">
        <div class="meta">${esc(it.who || "")} · ${it.target === "group" ? "群聊" : "私聊"} · ${time}</div>
        <div class="text">${esc(it.text || "")}</div>
      </div>
    </div>`;
  }).join("");
}

async function refreshStatus() {
  try {
    const [st, act] = await Promise.all([api("/api/status"), api("/api/activity")]);
    renderStatus(st);
    renderFeed(act.items);
  } catch (e) { /* 忽略 */ }
}

/* ------------------------------ 启动流程 ------------------------------ */
async function boot() {
  try {
    const [meta, cfg] = await Promise.all([api("/api/meta"), api("/api/config")]);
    state.meta = meta;
    state.cfg = cfg;
    $("#side-version").textContent = `v${meta.version}`;
    $("#about-version").textContent = meta.version;
    $("#about-python").textContent = meta.python;
    $("#sticker-count").textContent = meta.stickers ?? 0;

    const tts = $("#tts-status");
    if (meta.tts?.available) {
      tts.className = "engine ok";
      tts.textContent = "语音引擎就绪：edge-tts + ffmpeg";
    } else {
      tts.className = "engine err";
      tts.textContent = `语音引擎未就绪：${meta.tts?.hint || "缺少依赖"}`;
      $("#f-voice").checked = false;
      $("#voice-opts").style.opacity = ".45";
    }

    renderPersonaGrid();
    fillForm(cfg);
    await refreshStatus();
    await pollLogs();
    const initial = (location.hash || "").replace("#", "");
    goto(PAGE_META[initial] ? initial : "overview");
  } catch (e) {
    toast(`初始化失败：${e.message}`, true);
  }

  setInterval(refreshStatus, 2500);
  setInterval(pollLogs, 1800);
}

boot();
