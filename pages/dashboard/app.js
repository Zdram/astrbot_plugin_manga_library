const BRIDGE_API_PREFIX = "astrbot_plugin_manga_library";
const PAGE_ENDPOINT_PREFIX = "page";
const API = `/api/plug/${BRIDGE_API_PREFIX}/${PAGE_ENDPOINT_PREFIX}`;
const $ = (id) => document.getElementById(id);

function getBridge() {
  if (window.AstrBotPluginPage) return window.AstrBotPluginPage;
  try {
    if (window.parent && window.parent !== window && window.parent.AstrBotPluginPage) {
      return window.parent.AstrBotPluginPage;
    }
  } catch (_) {}
  return null;
}

function parseBody(body) {
  if (typeof body !== "string") return body || {};
  try {
    return JSON.parse(body);
  } catch (_) {
    return {};
  }
}

function delay(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function waitForBridge(timeout = 4000) {
  if (window.parent === window) return getBridge();
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    const bridge = getBridge();
    if (bridge && typeof bridge.apiGet === "function" && typeof bridge.apiPost === "function") {
      return bridge;
    }
    await delay(80);
  }
  return getBridge();
}

async function readyBridge(bridge, timeout = 3000) {
  if (!bridge || typeof bridge.ready !== "function") return;
  await Promise.race([
    bridge.ready(),
    new Promise((_, reject) =>
      setTimeout(() => reject(new Error("页面桥接初始化超时")), timeout)
    ),
  ]);
}

function bridgeEndpointCandidates(path) {
  const route = String(path || "").replace(/^\//, "").split("?")[0];
  if (!route) return [];
  return Array.from(
    new Set([
      `${PAGE_ENDPOINT_PREFIX}/${route}`,
      route,
      `${BRIDGE_API_PREFIX}/${PAGE_ENDPOINT_PREFIX}/${route}`,
      `${BRIDGE_API_PREFIX}/${route}`,
    ])
  );
}

function isMissingRouteError(err) {
  if (!err || !err.message) return false;
  return /未找到该路由|not found|404/i.test(err.message);
}

function normalizeBridgePayload(payload, method) {
  if (payload && typeof payload === "object" && "ok" in payload) return payload;
  if (method === "POST") {
    return {
      ok: true,
      message: (payload && payload.message) || "已保存",
      data: payload || {},
    };
  }
  return { ok: true, data: payload || {} };
}

const FIELDS = [
  { key: "suwayomi_url", label: "服务地址", type: "text", hint: "GraphQL 与页面文件都从这里拼接。" },
  { key: "default_source", label: "默认漫画源", type: "select", options: ["禁漫天堂", "哔咔漫画", "拷贝漫画", "ExHentai"], hint: "E站统一用 ExHentai 源；表站/里站在该源设置里切换（site=e/ex）。" },
  { key: "download_format", label: "默认下载格式", type: "select", options: ["pdf", "zip", "image"], hint: "未指定格式时的输出。" },
  { key: "search_limit", label: "搜索默认条数", type: "number", min: 1, max: 20, hint: "普通搜索与热榜默认返回条数。" },
  { key: "global_search_per_source", label: "全局搜索每源条数", type: "number", min: 1, max: 20, hint: "全局搜索时每个源的结果上限，所有源合计仍受总条数限制。" },
  { key: "seen_ids_max", label: "搜索查重记录上限", type: "number", min: 100, max: 10000, hint: "标签/画师搜索换一批时记住已展示漫画 ID 的最大条数，默认 3000，超出丢最旧。" },
  { key: "image_threshold", label: "图片模式询问阈值", type: "number", min: 1, hint: "图片模式下超过该页数先询问格式。" },
  { key: "images_per_message", label: "每条消息图片数", type: "number", min: 1, hint: "图片模式下每条消息最多附带的图片。" },
  { key: "read_batch_pages", label: "在线阅读默认每批发送页数", type: "number", min: 1, max: 20, hint: "默认 12 页。QQ 私聊和群聊都将整批图片合并为一条转发消息。" },
  { key: "suwayomi_auth_mode", label: "认证方式", type: "select", options: ["none", "basic", "jwt"], hint: "none 不认证；basic 用 Basic；jwt 用 Token 登录。" },
  { key: "suwayomi_auth_username", label: "认证用户名", type: "text", hint: "Basic 与 JWT 自动登录使用。" },
  { key: "suwayomi_auth_password", label: "认证密码", type: "password", secret: true, setFlag: "suwayomi_auth_password_set", hint: "已保存时留空保持不变。" },
  { key: "suwayomi_auth_token", label: "JWT Token", type: "password", secret: true, setFlag: "suwayomi_auth_token_set", hint: "已保存时留空保持不变。" },
  { key: "subscription_check_interval", label: "订阅检查间隔", type: "number", min: 1, suffix: " 分钟", hint: "后台检查新章节的间隔。" },
  { key: "subscription_push_enabled", label: "订阅更新自动推送", type: "switch", hint: "关闭后仍可手动 check 检查。" },
  { key: "result_cards_enabled", label: "使用漫画卡片", type: "switch", hint: "在本机绘制搜索结果、章节目录、书架和订阅卡片。" },
  { key: "batch_merge_default", label: "多章节默认合并下载", type: "switch", hint: "默认将多章节合并成一个 PDF。" },
  { key: "card_badge_color", label: "卡片底色", type: "color", hint: "用于全部漫画卡片的背景。" },
  { key: "card_badge_text_color", label: "卡片序号颜色", type: "color", hint: "用于全部漫画卡片的序号和强调色。" },
  { key: "request_timeout", label: "请求超时", type: "number", min: 10, suffix: " 秒", hint: "GraphQL 与页面下载的超时基准。" },
  { key: "download_concurrency", label: "下载并发数", type: "number", min: 1, max: 8, hint: "章节页面同时拉取数量，默认 4；大章节提速明显，过大可能加重源站负担。" },
];

function esc(value) {
  return String(value == null ? "" : value).replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  })[ch]);
}

async function call(path, options = {}) {
  const bridge = await waitForBridge();
  if (bridge && typeof bridge.apiGet === "function" && typeof bridge.apiPost === "function") {
    const method = String(options.method || "GET").toUpperCase();
    await readyBridge(bridge);
    let lastError = null;
    for (const endpoint of bridgeEndpointCandidates(path)) {
      try {
        const payload =
          method === "POST"
            ? await bridge.apiPost(endpoint, parseBody(options.body))
            : await bridge.apiGet(endpoint);
        const data =
          typeof payload === "string"
            ? JSON.parse(payload)
            : normalizeBridgePayload(payload, method);
        if (!data || data.ok === false) {
          throw new Error((data && data.message) || "请求失败");
        }
        return data;
      } catch (err) {
        if (!isMissingRouteError(err)) throw err;
        lastError = err;
      }
    }
    throw lastError || new Error("未匹配到可用页面接口");
  }

  const res = await fetch(API + path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok || data.ok === false) {
    throw new Error(data.message || `请求失败（${res.status}）`);
  }
  return data;
}

const CONFIG_GROUPS = [
  { id: "connection", label: "连接与认证", keys: [
    "suwayomi_url", "suwayomi_auth_mode", "request_timeout", "suwayomi_auth_username",
    "suwayomi_auth_password", "suwayomi_auth_token",
  ] },
  { id: "search", label: "漫画搜索", keys: [
    "default_source", "search_limit", "global_search_per_source", "seen_ids_max",
  ] },
  { id: "reading", label: "阅读与下载", keys: [
    "download_format", "download_concurrency", "read_batch_pages", "images_per_message",
    "image_threshold", "batch_merge_default",
  ] },
  { id: "subscriptions", label: "订阅推送", keys: [
    "subscription_check_interval", "subscription_push_enabled",
  ] },
  { id: "cards", label: "卡片展示", keys: [
    "result_cards_enabled", "card_badge_color",
    "card_badge_text_color",
  ] },
];
const fieldByKey = new Map(FIELDS.map((field) => [field.key, field]));
const SUBSCRIPTION_VIEWS = [
  { id: "worksPanel", count: "worksCount", key: "subscriptions", empty: "还没有订阅作品。", unit: "部", kind: "work" },
  { id: "artistsPanel", count: "artistsCount", key: "artist_subscriptions", empty: "还没有订阅画师。", unit: "个画师", kind: "artist" },
  { id: "tagsPanel", count: "tagsCount", key: "tag_subscriptions", empty: "还没有订阅标签。", unit: "个标签", kind: "tag" },
];

let activeGroup = CONFIG_GROUPS[0].id;
let baseline = null;
let overrideCount = 0;
let loading = false;
let writing = false;
let removing = false;
let subscriptionTarget = null;

function wireTabs(id) {
  const tabs = [...$(id).querySelectorAll('[role="tab"]')];
  function select(tab) {
    for (const candidate of tabs) {
      const active = candidate === tab;
      candidate.setAttribute("aria-selected", String(active));
      candidate.tabIndex = active ? 0 : -1;
      $(candidate.getAttribute("aria-controls")).hidden = !active;
    }
  }
  for (const tab of tabs) {
    tab.addEventListener("click", () => select(tab));
    tab.addEventListener("keydown", (event) => {
      const index = tabs.indexOf(tab);
      const positions = {
        ArrowLeft: (index - 1 + tabs.length) % tabs.length,
        ArrowRight: (index + 1) % tabs.length,
        Home: 0,
        End: tabs.length - 1,
      };
      const next = positions[event.key];
      if (!Number.isInteger(next)) return;
      event.preventDefault();
      select(tabs[next]);
      tabs[next].focus();
    });
  }
}

function renderConnection(data) {
  $("connection").className = data.connected ? "health ok" : "health bad";
  $("connTitle").textContent = data.connected ? "已连接 Suwayomi" : "无法连接 Suwayomi";
  $("connMeta").textContent = [data.suwayomi_url, data.error].filter(Boolean).join(" ｜ ") || "—";
  $("connLatency").textContent = data.latency_ms == null ? "—" : data.latency_ms + " ms";
  const values = {
    libraryCount: data.library_count,
    sourceCount: data.source_count,
    pendingJobs: (data.pending_jobs ?? 0) + " / " + (data.reading_sessions ?? 0),
  };
  for (const [id, value] of Object.entries(values)) $(id).textContent = value ?? "—";
}

function renderSubscriptionSummary(data) {
  $("subSessions").textContent = data.subscription_sessions ?? "—";
  $("subCount").textContent = data.subscription_count ?? "—";
  $("subChapters").textContent = data.subscription_chapter_count ?? "—";
  for (const view of SUBSCRIPTION_VIEWS) {
    renderSubscriptions(view, data[view.key] || [], data.subscription_removal_available === true);
  }
}

function renderSubscriptions(view, groups, canRemove) {
  const panel = $(view.id);
  const previous = new Map(
    [...panel.querySelectorAll("details")].map((group) => [group.dataset.session, group.open])
  );
  const count = groups.reduce((sum, group) => sum + (group.items || []).length, 0);
  $(view.count).textContent = String(count);
  if (!count) {
    panel.innerHTML = '<p class="empty">' + esc(view.empty) + '</p>';
    return;
  }
  panel.innerHTML = groups.filter((group) => group.items?.length).map((group, index) => {
    const session = group.session || "未知会话";
    const open = previous.get(session) ?? (index === 0);
    const isWork = view.kind === "work";
    const rows = group.items.map((item) => {
      const title = isWork ? item.title : item.tag;
      const source = isWork ? item.source_label : item.source;
      const meta = isWork
        ? (source || "未知来源") + " · ID " + (item.manga_id || "—")
        : (source || "默认源") + " · 已记录 " + (Number(item.seen) || 0) + " 条候选";
      const chapters = isWork ? '<span class="sub-count">' + (Number(item.chapter_count) || 0) + ' 章</span>' : "";
      const key = isWork ? item.manga_id : item.tag;
      const deleteButton = canRemove && group.session && key
        ? '<button type="button" class="sub-delete" aria-haspopup="dialog" aria-label="删除订阅：' +
          esc(title) + '" data-kind="' + view.kind + '" data-key="' + esc(key) +
          '" data-source="' + esc(source) + '">删除</button>'
        : "";
      return '<div class="sub-row"><div><div class="sub-title">' + esc(title) +
        '</div><div class="sub-meta">' + esc(meta) +
        '</div></div><div class="sub-actions">' + chapters + deleteButton + '</div></div>';
    }).join("");
    return '<details class="session-group" data-session="' + esc(session) + '"' + (open ? ' open' : '') +
      '><summary class="session-head"><span class="session-label">' + esc(session) +
      '</span><span class="session-count">' + group.items.length + ' ' + view.unit +
      '</span></summary>' + rows + '</details>';
  }).join("");
}

function fieldHtml(field, config) {
  const value = config[field.key];
  const id = "cfg_" + field.key;
  const common = 'id="' + id + '" name="' + field.key + '" aria-describedby="' + id + '_hint"';
  const label = '<label for="' + id + '">' + esc(field.label + (field.suffix ? '（' + field.suffix.trim() + '）' : '')) + '</label>';
  const hint = '<p class="hint" id="' + id + '_hint">' + esc(field.hint) + '</p>';
  if (field.type === "switch") {
    return '<div class="field switch-field"><div class="switch-row">' + label +
      '<span class="switch"><input type="checkbox" role="switch" ' + common + (value ? ' checked' : '') +
      '><span class="track" aria-hidden="true"></span></span></div>' + hint + '</div>';
  }

  let control;
  if (field.type === "select") {
    const options = value && !field.options.includes(value) ? [...field.options, value] : field.options;
    control = '<select class="control" ' + common + '>' +
      options.map((option) => '<option value="' + esc(option) + '"' +
        (option === value ? ' selected' : '') + '>' + esc(option) + '</option>').join("") + '</select>';
  } else {
    const min = field.min == null ? "" : ' min="' + field.min + '"';
    const max = field.max == null ? "" : ' max="' + field.max + '"';
    const placeholder = field.secret && config[field.setFlag] ? ' placeholder="已保存"' : "";
    const autocomplete = field.secret ? ' autocomplete="new-password"' : "";
    const required = field.type === "number" ? ' required' : "";
    control = '<input class="control" type="' + field.type + '" ' + common +
      ' value="' + (field.secret ? "" : esc(value)) + '"' +
      min + max + placeholder + autocomplete + required + '>';
  }
  return '<div class="field' + (field.key === "suwayomi_url" ? ' wide' : '') + '">' + label + control + hint + '</div>';
}

function selectConfigGroup(id) {
  activeGroup = id;
  for (const button of $("settingsNav").querySelectorAll("button")) {
    button.setAttribute("aria-current", String(button.dataset.group === id));
  }
  for (const pane of $("configFields").querySelectorAll("[data-group]")) {
    pane.hidden = pane.dataset.group !== id;
  }
}

function renderConfig(config, overrides) {
  $("settingsNav").innerHTML = CONFIG_GROUPS.map((group) =>
    '<button type="button" data-group="' + group.id + '" aria-controls="group_' +
    group.id + '">' + group.label + '</button>'
  ).join("");
  $("configFields").innerHTML = CONFIG_GROUPS.map((group) =>
    '<section id="group_' + group.id + '" data-group="' + group.id + '" aria-labelledby="heading_' +
    group.id + '"><h2 class="section-heading" id="heading_' + group.id + '">' +
    group.label + '</h2><div class="field-grid">' +
    group.keys.map((key) => fieldHtml(fieldByKey.get(key), config)).join("") + '</div></section>'
  ).join("");
  selectConfigGroup(activeGroup);
  baseline = collectSettings();
  overrideCount = Array.isArray(overrides) ? overrides.length : 0;
}

function collectSettings() {
  const settings = {};
  for (const field of FIELDS) {
    const node = $("cfg_" + field.key);
    if (!node || (field.secret && !node.value)) continue;
    if (field.type === "switch") {
      settings[field.key] = node.checked;
    } else if (field.type === "number") {
      settings[field.key] = Number.isFinite(node.valueAsNumber) ? node.valueAsNumber : null;
    } else {
      settings[field.key] = node.value;
    }
  }
  return settings;
}

function changedSettings() {
  return baseline === null ? {} : Object.fromEntries(
    Object.entries(collectSettings()).filter(([key, value]) => value !== baseline[key])
  );
}

function updateActions() {
  const changes = changedSettings();
  const count = Object.keys(changes).length;
  $("refreshBtn").disabled = loading || writing || removing;
  $("refreshLabel").textContent = loading ? "刷新中…" : "刷新状态";
  $("saveBtn").disabled = loading || writing || removing || !count;
  $("resetBtn").disabled = loading || writing || removing || baseline === null;
  $("configFields").inert = writing;
  $("settingsFooter").classList.toggle("has-edits", count > 0);
  $("configState").textContent = count ? count + " 项未保存" :
    (overrideCount ? overrideCount + " 项由面板同步" : "");
  for (const group of CONFIG_GROUPS) {
    const button = $("settingsNav").querySelector('[data-group="' + group.id + '"]');
    if (!button) continue;
    const dirty = group.keys.some((key) => Object.hasOwn(changes, key));
    button.classList.toggle("has-edits", dirty);
    button.setAttribute("aria-label", dirty ? group.label + "（有未保存更改）" : group.label);
  }
}

function showNotice(text, state = "") {
  const notice = $("saveNotice");
  notice.className = "notice" + (state ? " " + state : "");
  notice.textContent = text;
}

async function loadStatus({ reloadForm = false } = {}) {
  if (loading) return false;
  loading = true;
  updateActions();
  try {
    const { data = {} } = await call("/status");
    renderConnection(data);
    renderSubscriptionSummary(data);
    if (data.config && (reloadForm || baseline === null || !Object.keys(changedSettings()).length)) {
      renderConfig(data.config, data.dashboard_overrides);
    }
    return true;
  } catch (error) {
    $("connection").className = "health bad";
    $("connTitle").textContent = "状态读取失败";
    $("connMeta").textContent = error.message;
    $("connLatency").textContent = "—";
    showNotice(error.message, "error");
    return false;
  } finally {
    loading = false;
    updateActions();
  }
}

async function writeSettings(payload, fallbackMessage) {
  if (writing || loading || removing) return;
  writing = true;
  updateActions();
  showNotice("正在保存…");
  try {
    const response = await call("/settings", { method: "POST", body: JSON.stringify(payload) });
    const refreshed = await loadStatus({ reloadForm: true });
    if (!refreshed && payload.settings) {
      for (const field of FIELDS) {
        if (field.secret) $("cfg_" + field.key).value = "";
      }
      baseline = collectSettings();
    }
    const message = response.message || fallbackMessage;
    showNotice(refreshed ? message : message + "。状态暂未刷新。", "ok");
  } catch (error) {
    showNotice(error.message, "error");
  } finally {
    writing = false;
    updateActions();
  }
}

function openSubscriptionDelete(event) {
  const button = event.target.closest(".sub-delete");
  if (!button || loading || writing || removing) return;
  const row = button.closest(".sub-row");
  const session = row.closest(".session-group").dataset.session;
  const { kind, key, source } = button.dataset;
  subscriptionTarget = kind === "work"
    ? { kind, session, manga_id: key }
    : { kind, session, tag: key, source };
  $("subscriptionDeleteName").textContent = row.querySelector(".sub-title").textContent;
  $("subscriptionDeleteContext").textContent =
    [session, source || (kind === "work" ? "未知来源" : "默认源")].join(" · ");
  $("subscriptionDeleteError").textContent = "";
  $("subscriptionDeleteDialog").showModal();
}

async function deleteSubscription() {
  if (removing || !subscriptionTarget) return;
  removing = true;
  const confirm = $("subscriptionDeleteConfirm");
  const cancel = $("subscriptionDeleteCancel");
  confirm.disabled = cancel.disabled = true;
  confirm.textContent = "删除中…";
  $("subscriptionDeleteError").textContent = "";
  updateActions();
  try {
    const { data, message } = await call("/subscriptions/remove", {
      method: "POST",
      body: JSON.stringify(subscriptionTarget),
    });
    renderSubscriptionSummary(data);
    $("subscriptionDeleteDialog").close();
    const notice = $("subscriptionNotice");
    notice.className = "notice subscription-notice ok";
    notice.textContent = message || "已删除订阅。";
    $("subscriptionTabs").querySelector('[aria-selected="true"]').focus({ preventScroll: true });
  } catch (error) {
    $("subscriptionDeleteError").textContent = error.message || "删除订阅失败，请稍后重试。";
  } finally {
    removing = false;
    confirm.disabled = cancel.disabled = false;
    confirm.textContent = "删除订阅";
    updateActions();
  }
}

const theme = new URLSearchParams(location.search).get("theme");
if (!document.documentElement.dataset.theme && (theme === "light" || theme === "dark")) {
  document.documentElement.dataset.theme = theme;
}
wireTabs("workspaceTabs");
wireTabs("subscriptionTabs");
$("subscriptionsPanel").addEventListener("click", openSubscriptionDelete);
$("subscriptionDeleteConfirm").addEventListener("click", deleteSubscription);
$("subscriptionDeleteCancel").addEventListener("click", () => $("subscriptionDeleteDialog").close());
$("subscriptionDeleteDialog").addEventListener("cancel", (event) => {
  if (removing) event.preventDefault();
});
$("subscriptionDeleteDialog").addEventListener("close", () => {
  subscriptionTarget = null;
});
$("settingsNav").addEventListener("click", (event) => {
  const button = event.target.closest("button[data-group]");
  if (button) selectConfigGroup(button.dataset.group);
});
$("configForm").noValidate = true;
$("configForm").addEventListener("input", () => {
  showNotice("");
  updateActions();
});
$("configForm").addEventListener("submit", (event) => {
  event.preventDefault();
  const settings = changedSettings();
  const keys = Object.keys(settings);
  if (!keys.length) return;
  const invalid = keys.map((key) => $("cfg_" + key)).find((node) => !node.checkValidity());
  if (invalid) {
    selectConfigGroup(invalid.closest("[data-group]").dataset.group);
    invalid.reportValidity();
    return;
  }
  writeSettings({ settings }, "已保存配置");
});
$("refreshBtn").addEventListener("click", () => loadStatus());
$("resetBtn").addEventListener("click", () => writeSettings({ action: "reset_defaults" }, "已恢复默认设置"));
loadStatus();
