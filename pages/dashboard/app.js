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
  { key: "default_source", label: "默认漫画源", type: "select", hint: "从 Suwayomi 读取。安装或移除漫画源后，点击「刷新状态」。" },
  { key: "download_format", label: "默认下载格式", type: "select", options: ["pdf", "zip", "image"], hint: "未指定格式时的输出。" },
  { key: "search_limit", label: "搜索默认条数", type: "number", min: 1, max: 20, hint: "普通搜索与热榜默认返回条数。" },
  { key: "global_search_per_source", label: "全局搜索每源条数", type: "number", min: 1, max: 20, hint: "全局搜索时每个源的结果上限，所有源合计仍受总条数限制。" },
  { key: "seen_ids_max", label: "搜索查重记录上限", type: "number", min: 100, max: 10000, hint: "标签/画师搜索换一批时记住已展示漫画 ID 的最大条数，默认 3000，超出丢最旧。" },
  { key: "image_threshold", label: "图片模式询问阈值", type: "number", min: 1, suffix: " 页", hint: "图片模式下超过该页数先询问格式。" },
  { key: "images_per_message", label: "每条消息图片数", type: "number", min: 1, suffix: " 张", hint: "图片模式下每条消息最多附带的图片。" },
  { key: "read_batch_pages", label: "在线阅读默认每批发送页数", type: "number", min: 1, max: 20, suffix: " 页", hint: "默认 12 页。QQ 私聊和群聊都将整批图片合并为一条转发消息。" },
  { key: "suwayomi_auth_mode", label: "认证方式", type: "select", options: ["none", "basic", "jwt"], hint: "none 不认证；basic 用 Basic；jwt 用 Token 登录。" },
  { key: "suwayomi_auth_username", label: "认证用户名", type: "text", hint: "Basic 与 JWT 自动登录使用。" },
  { key: "suwayomi_auth_password", label: "认证密码", type: "password", secret: true, setFlag: "suwayomi_auth_password_set", hint: "已保存时留空保持不变。" },
  { key: "suwayomi_auth_token", label: "JWT Token", type: "password", secret: true, setFlag: "suwayomi_auth_token_set", hint: "已保存时留空保持不变。" },
  { key: "subscription_check_interval", label: "订阅检查间隔", type: "number", min: 1, suffix: " 分钟", hint: "后台检查新章节的间隔。" },
  { key: "subscription_push_enabled", label: "订阅更新自动推送", type: "switch", hint: "关闭后仍可手动 check 检查。" },
  { key: "result_cards_enabled", label: "使用漫画卡片", type: "switch", hint: "在本机绘制搜索结果、章节目录、书架和订阅卡片。" },
  { key: "batch_merge_default", label: "多章节默认合并下载", type: "switch", hint: "默认将多章节合并成一个 PDF。" },
  { key: "card_style", label: "卡片样式", type: "select", options: ["古典", "橱窗"], hint: "古典：纸张风格；橱窗：深色底，封面放大做主角，适合封面颜色鲜艳的漫画。" },
  { key: "card_cover_mode", label: "封面处理", type: "select", options: ["原色", "柔和", "墨印", "隐去"], hint: "柔和：降低饱和度并叠一层纸色；墨印：转成墨色双色调；隐去：不显示封面，改为竖排书名扉页。" },
  { key: "card_hide_cover_in_group", label: "群聊隐去封面", type: "switch", hint: "默认关闭。开启后，群聊卡片隐藏封面，私聊仍按封面处理设置显示。" },
  { key: "card_badge_color", label: "卡片底色", type: "color", hint: "用于古典样式。橱窗样式使用固定深色底。" },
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
  { id: "connection", spine: "馆务", vol: "卷一", label: "连接与认证", desc: "Suwayomi 服务地址、认证方式与请求超时。", keys: [
    "suwayomi_url", "suwayomi_auth_mode", "request_timeout", "suwayomi_auth_username",
    "suwayomi_auth_password", "suwayomi_auth_token",
  ] },
  { id: "search", spine: "检索", vol: "卷二", label: "漫画搜索", desc: "默认从哪个源找书，一次列出多少本。", keys: [
    "default_source", "search_limit", "global_search_per_source", "seen_ids_max",
  ] },
  { id: "reading", spine: "借阅", vol: "卷三", aside: true, label: "阅读与下载", desc: "控制下载输出，以及在线阅读时每批发送多少页。", keys: [
    "download_format", "download_concurrency", "read_batch_pages", "images_per_message",
    "image_threshold", "batch_merge_default",
  ] },
  { id: "subscriptions", spine: "通告", vol: "卷四", aside: true, label: "订阅推送", desc: "多久查一次新章节，查到后是否自动推送。", keys: [
    "subscription_check_interval", "subscription_push_enabled",
  ] },
  { id: "cards", spine: "书卡", vol: "卷五", aside: true, label: "卡片展示", desc: "聊天里发送的漫画卡片。", keys: [
    "result_cards_enabled", "card_style", "card_cover_mode", "card_hide_cover_in_group",
    "card_badge_color", "card_badge_text_color",
  ] },
];
const fieldByKey = new Map(FIELDS.map((field) => [field.key, field]));
const SUBSCRIPTION_VIEWS = [
  { id: "worksPanel", tab: "worksTab", count: "worksCount", key: "subscriptions", spine: "书目", label: "订阅作品", desc: "各会话登记在册的作品，按会话分架。", empty: "还没有订阅作品。", unit: "部", kind: "work" },
  { id: "artistsPanel", tab: "artistsTab", count: "artistsCount", key: "artist_subscriptions", spine: "画师", label: "订阅画师", desc: "按画师追踪新作。", empty: "还没有订阅画师。", unit: "个画师", kind: "artist" },
  { id: "tagsPanel", tab: "tagsTab", count: "tagsCount", key: "tag_subscriptions", spine: "标签", label: "订阅标签", desc: "按标签追踪新作。", empty: "还没有订阅标签。", unit: "个标签", kind: "tag" },
];
const NUMERALS = ["一", "二", "三", "四", "五", "六", "七", "八", "九", "十"];
const SECTIONS = [
  ...CONFIG_GROUPS.map((group) => ({
    tab: "tab_" + group.id, panel: "group_" + group.id, type: "settings", group: group.id,
    spine: group.spine, kicker: group.vol + " · " + group.spine, title: group.label,
  })),
  ...SUBSCRIPTION_VIEWS.map((view) => ({
    tab: view.tab, panel: view.id, type: "subs", view,
    spine: view.spine, kicker: "订阅 · " + view.spine, title: view.label,
  })),
];
const reduceMotion = window.matchMedia ? window.matchMedia("(prefers-reduced-motion: reduce)") : { matches: false };

let activeIndex = 0;
let activeGroup = CONFIG_GROUPS[0].id;
let baseline = null;
let lastConfig = null;
let lastOverrides = [];
let overrideCount = 0;
let staleConfigKeys = [];
let loading = false;
let writing = false;
let removing = false;
let subscriptionTarget = null;
let flipCleanup = null;

/* ---------- 书脊导航 ---------- */

function renderSpine() {
  $("spineTabs").innerHTML = SECTIONS.map((section, index) => {
    const gap = index === CONFIG_GROUPS.length ? '<span class="spine-gap" aria-hidden="true"></span>' : "";
    const count = section.type === "subs"
      ? '<span class="spine-count" id="' + section.view.count + '"></span>' : "";
    return gap + '<button type="button" class="spine-tab" role="tab" id="' + section.tab +
      '" aria-controls="' + section.panel + '" aria-selected="false" tabindex="-1" title="' +
      esc(section.title) + '" aria-label="' + esc(section.title) + '"><span class="spine-label">' + esc(section.spine) + '</span>' + count + '</button>';
  }).join("");
}

function cnNumber(n) {
  if (n <= 10) return NUMERALS[n - 1];
  if (n < 20) return "十" + NUMERALS[n - 11];
  return String(n);
}

function applySection(index) {
  const section = SECTIONS[index];
  activeIndex = index;
  SECTIONS.forEach((candidate, i) => {
    const tab = $(candidate.tab);
    const on = i === index;
    tab.setAttribute("aria-selected", String(on));
    tab.tabIndex = on ? 0 : -1;
  });
  $("pageKicker").textContent = "— " + section.kicker;
  $("pageTitle").textContent = section.title;
  for (const node of document.querySelectorAll("[data-folio]")) {
    node.querySelector(".folio-one").textContent = "— " + cnNumber(index + 1) + " —";
    node.querySelector(".folio-l").textContent = cnNumber(index * 2 + 1);
    node.querySelector(".folio-r").textContent = cnNumber(index * 2 + 2);
  }
  const isSettings = section.type === "settings";
  $("configForm").hidden = !isSettings;
  $("subscriptionsPanel").hidden = isSettings;
  if (isSettings) {
    selectConfigGroup(section.group);
    if (section.group === "cards") schedulePreview(reduceMotion.matches ? 0 : 750);
  } else {
    for (const view of SUBSCRIPTION_VIEWS) $(view.id).hidden = view !== section.view;
    $("subscriptionLede").textContent = section.view.desc;
  }
}

function snapshotSheet() {
  const sheet = $("sheet");
  const clone = sheet.cloneNode(true);
  const sources = sheet.querySelectorAll("input, select");
  const copies = clone.querySelectorAll("input, select");
  sources.forEach((node, i) => {
    const copy = copies[i];
    if (!copy) return;
    if (node.type === "checkbox") {
      copy.toggleAttribute("checked", node.checked);
    } else if (node.tagName === "SELECT") {
      for (const option of copy.options) option.toggleAttribute("selected", option.value === node.value);
    } else {
      copy.setAttribute("value", node.value);
    }
  });
  for (const node of clone.querySelectorAll("[id]")) node.removeAttribute("id");
  for (const node of clone.querySelectorAll("[role], [aria-live]")) {
    node.removeAttribute("role");
    node.removeAttribute("aria-live");
  }
  clone.removeAttribute("id");
  clone.classList.remove("sheet");
  clone.classList.add("sheet-clone");
  const height = sheet.offsetHeight;
  // 与真实书页保持同样的盒子尺寸（含 1px 边框），落地时才能逐像素重合。
  clone.style.cssText = "width:" + sheet.offsetWidth + "px;height:" + height + "px";
  return { clone, width: sheet.offsetWidth, height };
}

function sliceOf(snapshot, offset, className) {
  const box = document.createElement("div");
  box.className = className;
  const slice = snapshot.clone.cloneNode(true);
  slice.classList.add("leaf-slice");
  slice.style.left = -offset + "px";
  box.appendChild(slice);
  return box;
}

function flipTo(index) {
  if (index === activeIndex) return;
  if (flipCleanup) flipCleanup();
  if (reduceMotion.matches) {
    applySection(index);
    return;
  }
  const dir = index > activeIndex ? "fwd" : "back";
  const book = $("book");
  const spread = getComputedStyle(book).getPropertyValue("--spread").trim() === "1";
  const before = snapshotSheet();
  applySection(index);
  const pieces = [];
  const shade = document.createElement("div");
  shade.className = "leaf-shade " + dir;
  shade.style.bottom = "auto";
  pieces.push(shade);
  const leaf = document.createElement("div");
  leaf.className = "leaf " + (spread ? "spread " : "single ") + dir;
  if (spread) {
    // 对开：旧的一页从中缝翻到另一侧，背面是新页的另一半；被翻到的那一侧先保留旧内容。
    const after = snapshotSheet();
    const half = before.width / 2;
    const fwd = dir === "fwd";
    const under = sliceOf(before, fwd ? 0 : half, "leaf-under");
    under.style.width = half + "px";
    under.style.left = (fwd ? 0 : half) + "px";
    const tall = Math.max(before.height, after.height);
    under.style.height = tall + "px";
    shade.style.left = (fwd ? half : 0) + "px";
    shade.style.width = half + "px";
    pieces.push(under);
    leaf.style.width = half + "px";
    leaf.style.height = tall + "px";
    leaf.append(sliceOf(before, fwd ? half : 0, "leaf-face"), sliceOf(after, fwd ? 0 : half, "leaf-back"));
  } else {
    // 单页：书页向装订线一侧折起后消失，不越过书脊。
    leaf.style.height = before.height + "px";
    leaf.append(sliceOf(before, 0, "leaf-face"));
  }
  shade.style.height = leaf.style.height;
  pieces.push(leaf);
  for (const piece of pieces) {
    piece.setAttribute("aria-hidden", "true");
    piece.inert = true;
  }
  for (const piece of pieces) piece.classList.add("go");
  book.append(...pieces);
  let fadeTimer;
  const cleanup = () => {
    clearTimeout(timer);
    clearTimeout(fadeTimer);
    for (const piece of pieces) piece.remove();
    if (flipCleanup === cleanup) flipCleanup = null;
  };
  const timer = setTimeout(cleanup, 1400);
  flipCleanup = cleanup;
  // 落地后用极短的淡出交给真实页面，抹掉 3D 图层与平面文字之间的亚像素差异。
  // 只淡出书页背面这一层：给 3D 书页整体加透明度会把它压平，背面朝外的上一页就会闪出来。
  leaf.addEventListener("animationend", () => {
    for (const piece of pieces) if (piece !== leaf) piece.remove();
    leaf.classList.add("landed");
    fadeTimer = setTimeout(cleanup, 140);
  }, { once: true });
}

function wireSpine() {
  const list = $("spineTabs");
  list.addEventListener("click", (event) => {
    const tab = event.target.closest('[role="tab"]');
    if (!tab) return;
    flipTo(SECTIONS.findIndex((section) => section.tab === tab.id));
  });
  list.addEventListener("keydown", (event) => {
    const tab = event.target.closest('[role="tab"]');
    if (!tab) return;
    const index = SECTIONS.findIndex((section) => section.tab === tab.id);
    const last = SECTIONS.length - 1;
    const positions = {
      ArrowUp: index === 0 ? last : index - 1,
      ArrowLeft: index === 0 ? last : index - 1,
      ArrowDown: index === last ? 0 : index + 1,
      ArrowRight: index === last ? 0 : index + 1,
      Home: 0,
      End: last,
    };
    const next = positions[event.key];
    if (!Number.isInteger(next)) return;
    event.preventDefault();
    flipTo(next);
    $(SECTIONS[next].tab).focus();
  });
}

/* ---------- 状态 ---------- */

function setConnection(state, word, title, meta, latency) {
  $("connection").className = "health" + (state ? " " + state : "");
  $("connWord").textContent = word;
  $("connTitle").textContent = title;
  const metaNode = $("connMeta");
  metaNode.textContent = meta || "";
  metaNode.title = meta || "";
  metaNode.classList.toggle("error", state === "bad");
  $("connLatency").textContent = latency;
}

function renderConnection(data) {
  setConnection(
    data.connected ? "ok" : "bad",
    data.connected ? "开馆" : "闭馆",
    data.connected ? "已连接 Suwayomi" : "无法连接 Suwayomi",
    [data.suwayomi_url, data.error].filter(Boolean).join(" ｜ ") || "—",
    data.latency_ms == null ? "—" : data.latency_ms + " ms"
  );
  $("libraryCount").textContent = data.library_count ?? "—";
  $("sourceCount").textContent = data.source_count ?? "—";
  const jobs = $("pendingJobs");
  jobs.textContent = "";
  for (const [label, value] of [["下载 ", data.pending_jobs ?? 0], [" · 阅读 ", data.reading_sessions ?? 0]]) {
    const bold = document.createElement("b");
    bold.textContent = value;
    jobs.append(label, bold);
  }
}

function renderSubscriptionSummary(data) {
  $("subSessions").textContent = data.subscription_sessions ?? "—";
  $("subCount").textContent = data.subscription_count ?? "—";
  $("subChapters").textContent = data.subscription_chapter_count ?? "—";
  for (const view of SUBSCRIPTION_VIEWS) {
    renderSubscriptions(view, data[view.key] || [], data.subscription_removal_available === true);
  }
}

function describeSession(raw) {
  const text = String(raw || "");
  const parts = text.split(":");
  if (parts.length >= 3) {
    const kind = parts[1];
    const id = parts.slice(2).join(":");
    const group = /group|guild|channel/i.test(kind);
    const priv = /friend|private|direct/i.test(kind);
    return {
      type: group ? "群聊" : priv ? "私聊" : kind,
      priv: !group,
      name: id || text,
      platform: parts[0],
      label: (group ? "群聊 " : priv ? "私聊 " : kind + " ") + (id || text),
    };
  }
  return { type: "会话", priv: false, name: text || "未知会话", platform: "", label: text || "未知会话" };
}

function shortSource(source) {
  const text = String(source || "").trim();
  if (!text) return "—";
  if (/^[\x00-\x7f]+$/.test(text)) return text.slice(0, 4);
  return [...text].slice(0, 2).join("");
}

const TRASH_ICON = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3"/></svg>';

function renderSubscriptions(view, groups, canRemove) {
  const panel = $(view.id);
  const previous = new Map(
    [...panel.querySelectorAll("details")].map((group) => [group.dataset.session, group.open])
  );
  const count = groups.reduce((sum, group) => sum + (group.items || []).length, 0);
  $(view.count).textContent = String(count);
  if (!count) {
    panel.innerHTML = '<div class="shelf-empty"><strong>此架尚空</strong><span>' + esc(view.empty) +
      '在聊天里用订阅指令添加后，会登记在这里。</span></div>';
    return;
  }
  const isWork = view.kind === "work";
  panel.innerHTML = groups.filter((group) => group.items?.length).map((group, index) => {
    const session = group.session || "未知会话";
    const info = describeSession(group.session);
    const open = previous.get(session) ?? true;
    let chapters = 0;
    const rows = group.items.map((item) => {
      const title = isWork ? item.title : item.tag;
      const source = isWork ? item.source_label : item.source;
      const number = isWork ? (Number(item.chapter_count) || 0) : (Number(item.seen) || 0);
      chapters += isWork ? number : 0;
      const key = isWork ? item.manga_id : item.tag;
      const meta = isWork
        ? (source || "未知来源") + " · ID " + (item.manga_id ?? "—")
        : (source || "默认源");
      const callNo = isWork ? (item.manga_id ?? "—") : (view.kind === "artist" ? "画师" : "标签");
      const deleteButton = canRemove && group.session && key
        ? '<button type="button" class="sub-delete" aria-haspopup="dialog" aria-label="删除订阅：' +
          esc(title) + '" data-kind="' + view.kind + '" data-key="' + esc(key) +
          '" data-source="' + esc(source) + '">' + TRASH_ICON + '</button>'
        : '<span aria-hidden="true"></span>';
      return '<div class="sub-row"><div class="callno" aria-hidden="true"><span>' + esc(shortSource(source)) +
        '</span><b>' + esc(callNo) + '</b></div><div class="sub-main"><div class="sub-title">' + esc(title) +
        '</div><div class="sub-meta">' + esc(meta) + '</div></div><div class="sub-count"><b>' + number + '</b> ' +
        (isWork ? "章" : "条候选") + '</div>' + deleteButton + '</div>';
    }).join("");
    const summary = group.items.length + " " + view.unit + (isWork ? " · " + chapters + " 章" : "");
    return '<details class="session-group" data-session="' + esc(session) + '" data-label="' + esc(info.label) + '"' +
      (open ? ' open' : '') + '><summary class="session-head"><span class="tag session-type' +
      (info.priv ? ' private' : '') + '">' + esc(info.type) + '</span><span class="session-name">' + esc(info.name) +
      '</span><span class="session-platform">' + esc(info.platform) + '</span><span class="session-count">' +
      esc(summary) + '</span></summary><div class="sub-rows">' + rows + '</div></details>';
  }).join("");
}

/* ---------- 配置表单 ---------- */

function unitText(field) {
  const parts = [];
  if (field.suffix) parts.push(field.suffix.trim());
  if (field.type === "number" && field.min != null && field.max != null) parts.push(field.min + "–" + field.max);
  return parts.join(" · ");
}

function sourceOptions(value) {
  const sources = lastStatus.sources ?? [];
  const counts = new Map();
  for (const { label } of sources) counts.set(label, (counts.get(label) || 0) + 1);
  const options = sources.map(({ id, label }) => ({
    id,
    label: counts.get(label) > 1 ? label + "（" + id + "）" : label,
  }));
  if (!options.some((option) => option.id === value)) {
    const suffix = !Array.isArray(lastStatus.sources)
      ? "源列表暂不可用"
      : options.length ? "当前搜索使用 " + lastStatus.default_source : "没有可用源";
    options.unshift({ id: value, label: (value || "未设置") + "（" + suffix + "）" });
  }
  return options.map(({ id, label }) =>
    '<option value="' + esc(id) + '"' + (id === value ? ' selected' : '') + '>' +
    esc(label) + '</option>'
  ).join("");
}

function fieldHtml(field, config) {
  const value = config[field.key];
  const id = "cfg_" + field.key;
  const common = 'id="' + id + '" name="' + field.key + '" aria-describedby="' + id + '_hint"';
  let badge = "";
  if (field.secret) {
    badge = config[field.setFlag]
      ? '<span class="tag saved">已保存</span>'
      : '<span class="tag unset">未设置</span>';
  }
  const label = '<label class="field-label" for="' + id + '">' + esc(field.label) +
    '<span class="tag dirty">已改</span>' + badge + '</label>';
  const hint = '<p class="hint" id="' + id + '_hint">' + esc(field.hint) + '</p>';
  let control;
  if (field.type === "switch") {
    control = '<span class="switch"><input type="checkbox" role="switch" ' + common + (value ? ' checked' : '') +
      '><span class="track" aria-hidden="true"></span></span><span class="switch-state" aria-hidden="true">' +
      (value ? "开启" : "关闭") + '</span>';
  } else if (field.key === "default_source") {
    control = '<select class="control" ' + common + '>' + sourceOptions(value) + '</select>';
  } else if (field.type === "select") {
    const options = value && !field.options.includes(value) ? [...field.options, value] : field.options;
    control = '<select class="control" ' + common + '>' +
      options.map((option) => '<option value="' + esc(option) + '"' +
        (option === value ? ' selected' : '') + '>' + esc(option) + '</option>').join("") + '</select>';
  } else {
    const min = field.min == null ? "" : ' min="' + field.min + '"';
    const max = field.max == null ? "" : ' max="' + field.max + '"';
    const placeholder = field.secret ? ' placeholder="' + (config[field.setFlag] ? "输入新值以替换" : "未设置") + '"' : "";
    const autocomplete = field.secret ? ' autocomplete="new-password"' : "";
    const required = field.type === "number" ? ' required' : "";
    control = '<input class="control" type="' + field.type + '" ' + common +
      ' value="' + (field.secret ? "" : esc(value)) + '"' +
      min + max + placeholder + autocomplete + required + '>';
    const unit = unitText(field);
    if (unit) control += '<span class="unit">' + esc(unit) + '</span>';
    if (field.type === "color") control += '<span class="unit" data-color-value>' + esc(value) + '</span>';
  }
  return '<div class="field" data-key="' + field.key + '"><div class="field-text">' + label + hint +
    '</div><div class="field-control">' + control + '</div></div>';
}

/* 统一页高：按最长的一卷设置撑开每一页 */
function measurePages() {
  if ($("configForm").hidden) return;
  const body = $("configFields");
  const sections = [...body.querySelectorAll("[data-group]")];
  if (!sections.length) return;
  const states = sections.map((section) => section.hidden);
  let tallest = 0;
  for (const section of sections) {
    for (const other of sections) other.hidden = other !== section;
    tallest = Math.max(tallest, section.offsetHeight);
  }
  sections.forEach((section, i) => { section.hidden = states[i]; });
  const style = getComputedStyle(body);
  const min = tallest + parseFloat(style.paddingTop) + parseFloat(style.paddingBottom);
  $("book").style.setProperty("--page-min", Math.ceil(min) + "px");
  $("book").style.setProperty("--foot-h", $("settingsFooter").offsetHeight + "px");
}

let measureFrame = 0;
window.addEventListener("resize", () => {
  cancelAnimationFrame(measureFrame);
  measureFrame = requestAnimationFrame(measurePages);
});

function selectConfigGroup(id) {
  activeGroup = id;
  for (const pane of $("configFields").querySelectorAll("[data-group]")) {
    pane.hidden = pane.dataset.group !== id;
  }
}

function renderConfig(config, overrides) {
  lastConfig = config;
  lastOverrides = overrides;
  $("configFields").innerHTML = CONFIG_GROUPS.map((group) => {
    const fields = group.keys.map((key) => fieldHtml(fieldByKey.get(key), config)).join("");
    const body = group.aside
      ? '<div class="group-split"><div class="group-fields">' + fields +
        '</div><aside class="group-aside" id="aside_' + group.id + '" aria-label="' + esc(group.label) + '附页"></aside></div>'
      : fields;
    return '<section id="group_' + group.id + '" data-group="' + group.id + '"' + (group.aside ? ' class="has-aside"' : '') +
      ' role="tabpanel" aria-labelledby="tab_' + group.id + '"><p class="sheet-lede">' + esc(group.desc) + '</p>' +
      body + '</section>';
  }).join("");
  selectConfigGroup(activeGroup);
  baseline = collectSettings();
  overrideCount = Array.isArray(overrides) ? overrides.length : 0;
  // 后端没返回的配置项说明 AstrBot 还在运行旧版插件，这些项暂时保存不了。
  staleConfigKeys = FIELDS.filter((field) => !(field.key in config) && !(field.setFlag && field.setFlag in config))
    .map((field) => field.key);
  renderAsides();
  if (activeGroup === "cards") schedulePreview(0);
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
  const busy = loading || writing || removing;
  $("refreshBtn").disabled = busy;
  $("refreshBtn").classList.toggle("spinning", loading);
  $("refreshLabel").textContent = loading ? "刷新中…" : "刷新状态";
  const staleChanged = Object.keys(changes).some((key) => staleConfigKeys.includes(key));
  $("saveBtn").disabled = busy || !count || staleChanged;
  $("undoBtn").disabled = busy || !count;
  $("resetBtn").disabled = busy || baseline === null;
  $("configFields").inert = writing;
  $("settingsFooter").classList.toggle("has-edits", count > 0);
  const dirtyGroups = CONFIG_GROUPS.filter((group) => group.keys.some((key) => Object.hasOwn(changes, key)));
  const state = $("configState");
  state.textContent = staleChanged || (!count && staleConfigKeys.length)
    ? STALE_BACKEND
    : count
      ? count + " 项未保存 · " + dirtyGroups.map((group) => group.vol + " " + group.spine).join("、")
      : (overrideCount ? overrideCount + " 项由面板同步" : "");
  state.classList.toggle("dirty", count > 0 || staleConfigKeys.length > 0);
  for (const group of CONFIG_GROUPS) {
    const tab = $("tab_" + group.id);
    if (!tab) continue;
    const dirty = dirtyGroups.includes(group);
    tab.classList.toggle("has-edits", dirty);
    tab.setAttribute("aria-label", dirty ? group.label + "（有未保存更改）" : group.label);
  }
  for (const row of $("configFields").querySelectorAll(".field[data-key]")) {
    row.classList.toggle("is-dirty", Object.hasOwn(changes, row.dataset.key));
  }
}

function syncControlText(target) {
  const row = target.closest(".field");
  if (!row) return;
  if (target.type === "checkbox") {
    const state = row.querySelector(".switch-state");
    if (state) state.textContent = target.checked ? "开启" : "关闭";
  } else if (target.type === "color") {
    const text = row.querySelector("[data-color-value]");
    if (text) text.textContent = target.value;
  }
}

function showNotice(text, state = "") {
  const notice = $("saveNotice");
  notice.className = "notice" + (state ? " " + state : "");
  notice.textContent = text;
}

async function loadStatus({ reloadForm = false, refreshPreview = false } = {}) {
  if (loading) return false;
  loading = true;
  updateActions();
  try {
    const { data = {} } = await call("/status");
    lastStatus = data;
    if (refreshPreview) previewKey = "";
    renderConnection(data);
    renderSubscriptionSummary(data);
    if (data.config && (reloadForm || baseline === null || !Object.keys(changedSettings()).length)) {
      renderConfig(data.config, data.dashboard_overrides);
    } else {
      const source = $("cfg_default_source");
      if (source) source.innerHTML = sourceOptions(source.value);
      renderAsides();
      if (refreshPreview && activeGroup === "cards") schedulePreview(0);
    }
    return true;
  } catch (error) {
    setConnection("bad", "闭馆", "状态读取失败", error.message, "—");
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
    showNotice(staleConfigKeys.length ? STALE_BACKEND : error.message, "error");
  } finally {
    writing = false;
    updateActions();
  }
}

/* ---------- 删除订阅 ---------- */

function openSubscriptionDelete(event) {
  const button = event.target.closest(".sub-delete");
  if (!button || loading || writing || removing) return;
  const row = button.closest(".sub-row");
  const group = row.closest(".session-group");
  const session = group.dataset.session;
  const { kind, key, source } = button.dataset;
  subscriptionTarget = kind === "work"
    ? { kind, session, manga_id: key }
    : { kind, session, tag: key, source };
  $("subscriptionDeleteName").textContent = row.querySelector(".sub-title").textContent;
  $("subscriptionDeleteContext").textContent =
    [group.dataset.label || session, source || (kind === "work" ? "未知来源" : "默认源")].join(" · ");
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
    $(SECTIONS[activeIndex].tab).focus({ preventScroll: true });
  } catch (error) {
    $("subscriptionDeleteError").textContent = error.message || "删除订阅失败，请稍后重试。";
  } finally {
    removing = false;
    confirm.disabled = cancel.disabled = false;
    confirm.textContent = "删除订阅";
    updateActions();
  }
}

/* ---------- 右页：样张、借阅登记、订阅巡查 ---------- */

const CARD_PRESETS = [
  { name: "宣纸朱红", bg: "#f4efe6", fg: "#b93928" },
  { name: "藏书阁墨绿", bg: "#f4efe6", fg: "#1f5c46" },
  { name: "夜读金", bg: "#1a211d", fg: "#c9a45c" },
  { name: "月白靛青", bg: "#f3f5f7", fg: "#2f4a7a" },
];
const CARD_KINDS = [
  { id: "search", label: "搜索结果" },
  { id: "chapter", label: "章节目录" },
  { id: "notice", label: "订阅更新" },
];
let lastStatus = {};
let previewKind = "search";
let previewScene = "private";
let previewKey = "";
let previewImage = "";
let previewCaption = "";
let previewTimer = 0;
let previewSeq = 0;
let checkPoll = 0;
const STALE_BACKEND = "AstrBot 还在运行旧版插件后端：请在「插件」管理里重载「漫画图书馆」，或重启 AstrBot。";

function friendlyError(error) {
  return isMissingRouteError(error) ? STALE_BACKEND : error.message;
}

function backendIsStale(data, key) {
  return !!(data && data.config && !(key in data));
}

function pad2(n) {
  return String(n).padStart(2, "0");
}

function clockText(ts) {
  if (!ts) return "—";
  const date = new Date(ts * 1000);
  const now = new Date();
  const time = pad2(date.getHours()) + ":" + pad2(date.getMinutes());
  return date.toDateString() === now.toDateString()
    ? time
    : pad2(date.getMonth() + 1) + "-" + pad2(date.getDate()) + " " + time;
}

function relativeText(ts) {
  if (!ts) return "";
  const diff = Math.round(ts - Date.now() / 1000);
  const abs = Math.abs(diff);
  let text;
  if (abs < 45) return diff >= 0 ? "即将" : "刚刚";
  if (abs < 3600) text = Math.round(abs / 60) + " 分钟";
  else if (abs < 86400) text = Math.round(abs / 3600) + " 小时";
  else text = Math.round(abs / 86400) + " 天";
  return diff >= 0 ? "约 " + text + "后" : text + "前";
}

function sessionTag(raw) {
  const info = describeSession(raw);
  return '<span class="tag session-type' + (info.priv ? " private" : "") + '">' + esc(info.type) +
    '</span><span class="aside-who">' + esc(info.name) + "</span>";
}

function asideHead(kicker, title, extra = "") {
  return '<p class="kicker aside-kicker">— ' + esc(kicker) + '</p><h3 class="aside-title">' + esc(title) + extra + "</h3>";
}

/* 书卡：样张 */
function cardColors() {
  const bg = $("cfg_card_badge_color");
  const fg = $("cfg_card_badge_text_color");
  return { background: bg ? bg.value : "", number_color: fg ? fg.value : "" };
}

function cardOptions() {
  const style = $("cfg_card_style");
  const mode = $("cfg_card_cover_mode");
  const hideInGroup = $("cfg_card_hide_cover_in_group");
  const hidden = previewScene === "group" && hideInGroup && hideInGroup.checked;
  return {
    ...cardColors(),
    style: style ? style.value : "古典",
    cover_mode: hidden ? "隐去" : (mode ? mode.value : "原色"),
  };
}

function renderCardsAside() {
  const aside = $("aside_cards");
  if (!aside) return;
  const colors = cardColors();
  aside.innerHTML = asideHead("样张", "卡片预览") +
    '<div class="seg" role="group" aria-label="样张类型">' + CARD_KINDS.map((kind) =>
      '<button type="button" data-preview-kind="' + kind.id + '" aria-pressed="' + (kind.id === previewKind) + '">' +
      esc(kind.label) + "</button>").join("") + "</div>" +
    '<div class="seg seg-scene" role="group" aria-label="预览场景">' + [["private", "私聊"], ["group", "群聊"]].map(([id, label]) =>
      '<button type="button" data-preview-scene="' + id + '" aria-pressed="' + (id === previewScene) + '">' + label + "</button>").join("") + "</div>" +
    '<div class="presets"><span class="presets-label">配色</span>' + CARD_PRESETS.map((preset) => {
      const on = preset.bg.toLowerCase() === String(colors.background).toLowerCase() &&
        preset.fg.toLowerCase() === String(colors.number_color).toLowerCase();
      return '<button type="button" class="preset" data-bg="' + preset.bg + '" data-fg="' + preset.fg +
        '" aria-pressed="' + on + '"><span class="preset-swatch" style="background:' + preset.bg +
        ';color:' + preset.fg + '" aria-hidden="true">壹</span>' + esc(preset.name) + "</button>";
    }).join("") + "</div>" +
    '<figure class="card-preview"><button type="button" class="card-preview-open" id="cardPreviewOpen" aria-label="查看原尺寸样张"' +
    (previewImage ? "" : " disabled") + '><img id="cardPreviewImg" alt="按当前配色绘制的卡片样张"' +
    (previewImage ? ' src="' + esc(previewImage) + '"' : " hidden") + '><span class="card-preview-empty"' +
    (previewImage ? " hidden" : "") + '>' + (previewCaption ? "暂无样张" : "样张会画在这里") +
    '</span></button><figcaption id="cardPreviewState" class="notice">' +
    esc(previewCaption || "打开本卷时绘制样张。") + "</figcaption></figure>";
}

function schedulePreview(delay = 280) {
  clearTimeout(previewTimer);
  const aside = $("aside_cards");
  if (!aside || aside.closest("[hidden]")) return;
  const colors = cardOptions();
  const key = [previewKind, colors.background, colors.number_color, colors.style, colors.cover_mode].join("|");
  if (key === previewKey && previewImage) return;
  const seq = ++previewSeq;
  const payload = { ...colors, kind: previewKind };
  previewImage = "";
  previewCaption = "";
  const image = $("cardPreviewImg");
  image.removeAttribute("src");
  image.hidden = true;
  $("cardPreviewOpen").disabled = true;
  aside.querySelector(".card-preview-empty").hidden = false;
  aside.classList.add("is-loading");
  const state = $("cardPreviewState");
  state.className = "notice";
  state.textContent = "正在按当前设置绘制…";
  previewTimer = setTimeout(() => requestPreview(aside, payload, key, seq), delay);
}

async function requestPreview(aside, payload, key, seq) {
  if (!aside.isConnected || aside.closest("[hidden]")) {
    aside.classList.remove("is-loading");
    return;
  }
  const state = $("cardPreviewState");
  try {
    const { data } = await call("/cards/preview", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    if (seq !== previewSeq || !aside.isConnected) return;
    previewKey = key;
    previewImage = data.image || "";
    previewCaption = data.caption || (previewImage ? "已生成样张。" : "没有可用的预览记录。");
    const img = $("cardPreviewImg");
    if (img) {
      if (previewImage) img.src = previewImage;
      else img.removeAttribute("src");
      img.hidden = !previewImage;
    }
    const empty = aside.querySelector(".card-preview-empty");
    if (empty) {
      empty.hidden = Boolean(previewImage);
      empty.textContent = "暂无样张";
    }
    $("cardPreviewOpen").disabled = !previewImage;
    state.textContent = previewCaption;
    measurePages();
  } catch (error) {
    if (seq !== previewSeq || !aside.isConnected) return;
    state.className = "notice error";
    state.textContent = isMissingRouteError(error) ? STALE_BACKEND : "样张绘制失败：" + error.message;
  } finally {
    if (seq === previewSeq) aside.classList.remove("is-loading");
  }
}

function applyPreset(button) {
  const bg = $("cfg_card_badge_color");
  const fg = $("cfg_card_badge_text_color");
  if (!bg || !fg) return;
  bg.value = button.dataset.bg;
  fg.value = button.dataset.fg;
  bg.dispatchEvent(new Event("input", { bubbles: true }));
  fg.dispatchEvent(new Event("input", { bubbles: true }));
}

function syncPresetState() {
  const colors = cardColors();
  for (const button of document.querySelectorAll("#aside_cards .preset")) {
    const on = button.dataset.bg.toLowerCase() === colors.background.toLowerCase() &&
      button.dataset.fg.toLowerCase() === colors.number_color.toLowerCase();
    button.setAttribute("aria-pressed", String(on));
  }
}

/* 借阅：在借登记 */
function renderReadingAside(data = lastStatus) {
  const aside = $("aside_reading");
  if (!aside) return;
  const reading = data.reading_list || [];
  const pending = data.pending_list || [];
  const count = reading.length + pending.length;
  let html = asideHead("借阅登记", "在借", ' <span class="aside-count">' + count + "</span>");
  if (backendIsStale(data, "reading_list")) {
    html += '<p class="aside-empty">' + esc(STALE_BACKEND) + "</p>";
  } else if (!count) {
    html += '<p class="aside-empty">此刻无人在借。在聊天里打开漫画阅读后，会登记在这里。</p>';
  } else {
    html += '<ul class="loan-list">' + reading.map((row) => {
      const pct = row.total ? Math.round((row.page_end / row.total) * 100) : 0;
      return '<li class="loan"><div class="loan-head">' + sessionTag(row.session) +
        '<span class="loan-time">' + esc(relativeText(row.updated_at)) + '</span></div><div class="loan-title">' +
        esc(row.title) + '</div><div class="loan-meta">' + esc(row.chapter) + " · 第 " + row.page_start + "–" +
        row.page_end + " 页 / 共 " + row.total + ' 页</div><div class="loan-bar" role="progressbar" aria-label="阅读进度" aria-valuemin="0" aria-valuemax="100" aria-valuenow="' +
        pct + '"><span style="width:' + pct + '%"></span></div><button type="button" class="btn quiet loan-end" data-end-session="' +
        esc(row.session) + '" data-end-kind="reading">结束会话</button></li>';
    }).join("") + pending.map((row) =>
      '<li class="loan pending"><div class="loan-head">' + sessionTag(row.session) +
      '<span class="tag loan-wait">待选格式</span></div><div class="loan-title">' + esc(row.title) +
      '</div><div class="loan-meta">' + esc(row.chapter) + ' · 等用户回复发图片、PDF 还是 ZIP</div><button type="button" class="btn quiet loan-end" data-end-session="' +
      esc(row.session) + '" data-end-kind="pending">撤下</button></li>'
    ).join("") + "</ul>";
  }
  html += '<p class="notice" id="loanNotice" role="status"></p>';
  aside.innerHTML = html;
}

async function endLoan(button) {
  const { endSession, endKind } = button.dataset;
  button.disabled = true;
  try {
    const result = await call("/reading/end", {
      method: "POST",
      body: JSON.stringify({ session: endSession, kind: endKind }),
    });
    Object.assign(lastStatus, result.data || {});
    updateLoanLedger();
    renderReadingAside();
    const notice = $("loanNotice");
    notice.className = "notice ok";
    notice.textContent = result.message || "已处理。";
    measurePages();
  } catch (error) {
    button.disabled = false;
    const notice = $("loanNotice");
    notice.className = "notice error";
    notice.textContent = friendlyError(error);
  }
}

function updateLoanLedger() {
  const jobs = $("pendingJobs");
  jobs.textContent = "";
  const values = [["下载 ", (lastStatus.pending_list || []).length], [" · 阅读 ", (lastStatus.reading_list || []).length]];
  for (const [label, value] of values) {
    const bold = document.createElement("b");
    bold.textContent = value;
    jobs.append(label, bold);
  }
}

/* 通告：订阅巡查 */
const KIND_NAMES = { work: "作品", tag: "标签", artist: "画师" };

function renderPushAside(data = lastStatus) {
  const aside = $("aside_subscriptions");
  if (!aside) return;
  const check = data.subscription_check || {};
  const busy = !!(check.running || check.queued);
  const log = data.push_log || [];
  let html = asideHead("巡查", "订阅检查");
  html += '<dl class="check-grid"><div><dt>上次检查</dt><dd>' + esc(clockText(check.last_finished)) +
    '<small>' + esc(relativeText(check.last_finished)) + "</small></dd></div><div><dt>结果</dt><dd>" +
    (check.last_finished ? "检查 " + (check.checked ?? 0) + " 项 · 推送 " + (check.pushed ?? 0) + " 项" : "—") +
    "</dd></div><div><dt>下次检查</dt><dd>" + (busy ? "检查中…" : esc(clockText(check.next_at)) +
    '<small>' + esc(relativeText(check.next_at)) + "</small>") + "</dd></div></dl>";
  if (backendIsStale(data, "subscription_check")) html += '<p class="check-note">' + esc(STALE_BACKEND) + "</p>";
  if (check.error) html += '<p class="notice error">上次检查出错：' + esc(check.error) + "</p>";
  if (check.push_enabled === false) {
    html += '<p class="check-note">自动推送已关闭。待推送的更新会保留，也可以在聊天里说「马上检查更新」。</p>';
  }
  html += '<div class="check-actions"><button type="button" class="btn primary" id="checkNowBtn"' +
    (busy || check.loop_alive === false ? " disabled" : "") + ">" + (busy ? "检查中…" : "立即检查") +
    '</button><span class="notice" id="checkNotice" role="status"></span></div>';
  html += '<p class="kicker aside-kicker aside-sub">— 最近通告</p>';
  if (!log.length) {
    html += '<p class="aside-empty">还没有推送记录。检查到新章节或新作品并推送后，会记在这里。</p>';
  } else {
    html += '<ol class="push-log">' + log.slice(0, 8).map((entry) => {
      const kind = KIND_NAMES[entry.kind] || "作品";
      const title = entry.kind === "work" ? "《" + entry.title + "》" : kind + "「" + entry.title + "」";
      const unit = entry.kind === "work" ? " 章" : " 部";
      const items = (entry.items || []).join("、") + (entry.count > (entry.items || []).length ? " 等" : "");
      return '<li><div class="loan-head">' + sessionTag(entry.session) + '<time class="loan-time">' +
        esc(clockText(entry.at)) + '</time></div><div class="push-title">' + esc(title) + " 新增 " + (entry.count ?? 0) +
        unit + '</div><div class="loan-meta">' + esc(items) + "</div></li>";
    }).join("") + "</ol>";
  }
  aside.innerHTML = html;
}

async function checkNow() {
  const button = $("checkNowBtn");
  button.disabled = true;
  button.textContent = "检查中…";
  try {
    const result = await call("/subscriptions/check", { method: "POST", body: "{}" });
    Object.assign(lastStatus, result.data || {});
    renderPushAside();
    $("checkNotice").className = "notice ok";
    $("checkNotice").textContent = result.message || "已开始检查。";
    pollCheck(0);
  } catch (error) {
    renderPushAside();
    $("checkNotice").className = "notice error";
    $("checkNotice").textContent = friendlyError(error);
  }
}

function pollCheck(round) {
  clearTimeout(checkPoll);
  checkPoll = setTimeout(async () => {
    await loadStatus();
    const check = lastStatus.subscription_check || {};
    if ((check.running || check.queued) && round < 40) pollCheck(round + 1);
  }, round ? 3000 : 1500);
}

function renderAsides(data) {
  if (data) lastStatus = data;
  renderReadingAside();
  renderPushAside();
  if (!$("aside_cards")?.childElementCount) renderCardsAside();
  measurePages();
}

function openPreviewLightbox() {
  if (!previewImage) return;
  $("previewLightboxImg").src = previewImage;
  $("previewLightbox").showModal();
}

function wireAsides() {
  $("configFields").addEventListener("click", (event) => {
    const target = event.target.closest("button");
    if (!target) return;
    if (target.dataset.previewKind) {
      previewKind = target.dataset.previewKind;
      for (const button of document.querySelectorAll("[data-preview-kind]")) {
        button.setAttribute("aria-pressed", String(button === target));
      }
      schedulePreview(0);
    } else if (target.dataset.previewScene) {
      previewScene = target.dataset.previewScene;
      for (const button of document.querySelectorAll("[data-preview-scene]")) {
        button.setAttribute("aria-pressed", String(button === target));
      }
      schedulePreview(0);
    } else if (target.classList.contains("preset")) {
      applyPreset(target);
    } else if (target.dataset.endSession) {
      endLoan(target);
    } else if (target.id === "checkNowBtn") {
      checkNow();
    } else if (target.id === "cardPreviewOpen") {
      openPreviewLightbox();
    }
  });
  $("previewLightbox").addEventListener("click", () => $("previewLightbox").close());
}

/* ---------- 启动 ---------- */

const theme = new URLSearchParams(location.search).get("theme");
if (!document.documentElement.dataset.theme && (theme === "light" || theme === "dark")) {
  document.documentElement.dataset.theme = theme;
}
renderSpine();
wireSpine();
wireAsides();
applySection(0);
$("subscriptionsPanel").addEventListener("click", openSubscriptionDelete);
$("subscriptionDeleteConfirm").addEventListener("click", deleteSubscription);
$("subscriptionDeleteCancel").addEventListener("click", () => $("subscriptionDeleteDialog").close());
$("subscriptionDeleteDialog").addEventListener("cancel", (event) => {
  if (removing) event.preventDefault();
});
$("subscriptionDeleteDialog").addEventListener("close", () => {
  subscriptionTarget = null;
});
$("configForm").noValidate = true;
$("configForm").addEventListener("input", (event) => {
  syncControlText(event.target);
  if (event.target.id === "cfg_card_badge_color" || event.target.id === "cfg_card_badge_text_color") {
    syncPresetState();
    schedulePreview();
  }
  if (["cfg_card_style", "cfg_card_cover_mode", "cfg_card_hide_cover_in_group"].includes(event.target.id)) {
    schedulePreview(0);
  }
  showNotice("");
  updateActions();
});
$("configForm").addEventListener("change", (event) => {
  syncControlText(event.target);
  updateActions();
});
$("configForm").addEventListener("submit", (event) => {
  event.preventDefault();
  const settings = changedSettings();
  const keys = Object.keys(settings);
  if (!keys.length) return;
  if (keys.some((key) => staleConfigKeys.includes(key))) {
    showNotice(STALE_BACKEND, "error");
    return;
  }
  const invalid = keys.map((key) => $("cfg_" + key)).find((node) => !node.checkValidity());
  if (invalid) {
    const group = invalid.closest("[data-group]").dataset.group;
    flipTo(SECTIONS.findIndex((section) => section.group === group));
    invalid.reportValidity();
    return;
  }
  writeSettings({ settings }, "已保存配置");
});
$("undoBtn").addEventListener("click", () => {
  if (!lastConfig) return;
  renderConfig(lastConfig, lastOverrides);
  showNotice("已撤销未保存的更改。");
  updateActions();
});
$("refreshBtn").addEventListener("click", () => loadStatus({ refreshPreview: true }));
$("resetBtn").addEventListener("click", () => $("resetDialog").showModal());
$("resetCancel").addEventListener("click", () => $("resetDialog").close());
$("resetConfirm").addEventListener("click", () => {
  $("resetDialog").close();
  writeSettings({ action: "reset_defaults" }, "已恢复默认设置");
});
loadStatus();
