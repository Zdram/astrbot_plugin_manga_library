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
  { key: "default_source", label: "默认漫画源", type: "select", hint: "「自动」使用 Suwayomi 列表里第一个已安装的源。安装或移除漫画源后，点击「刷新状态」。" },
  { key: "download_format", label: "默认下载格式", type: "select", options: ["pdf", "zip", "image"], hint: "未指定格式时的输出。" },
  { key: "search_limit", label: "搜索默认条数", type: "number", min: 1, max: 20, hint: "普通搜索与热榜默认返回条数。" },
  { key: "global_search_per_source", label: "全局搜索每源条数", type: "number", min: 1, max: 20, hint: "全局搜索时每个源的结果上限，所有源合计仍受总条数限制。" },
  { key: "seen_ids_max", label: "搜索查重记录上限", type: "number", min: 100, max: 10000, hint: "标签/画师搜索换一批时记住已展示漫画 ID 的最大条数，默认 3000，超出丢最旧。" },
  { key: "blocked_tags", label: "屏蔽标签", type: "textarea", companion: "blocked_tags_exact", placeholder: "例如：恐怖、血腥/グロ/gore",
    hint: "带这些标签的作品不出现在搜索、热榜、随机抽取和订阅推送里。逗号或换行分隔，同一标签的几种叫法用 / 连起来，不分繁简和大小写。关掉「匹配标签完全相同」后，标签包含屏蔽词也会屏蔽。" },
  { key: "blocked_tags_exact", label: "匹配标签完全相同", type: "switch", inline: true, hint: "" },
  { key: "image_threshold", label: "图片模式询问阈值", type: "number", min: 1, suffix: " 页", hint: "图片模式下超过该页数先询问格式。" },
  { key: "images_per_message", label: "每条消息图片数", type: "number", min: 1, suffix: " 张", hint: "图片模式下每条消息最多附带的图片。" },
  { key: "read_batch_pages", label: "在线阅读默认每批发送页数", type: "number", min: 1, max: 20, suffix: " 页", hint: "默认 12 页。QQ 私聊和群聊都将整批图片合并为一条转发消息。" },
  { key: "suwayomi_auth_mode", label: "认证方式", type: "select", options: ["none", "basic", "jwt"], hint: "none 不认证；basic 用 Basic；jwt 用 Token 登录。" },
  { key: "suwayomi_auth_username", label: "认证用户名", type: "text", hint: "Basic 与 JWT 自动登录使用。" },
  { key: "suwayomi_auth_password", label: "认证密码", type: "password", secret: true, setFlag: "suwayomi_auth_password_set", hint: "连接信息相同时，留空可继续使用已保存的密码。" },
  { key: "suwayomi_auth_token", label: "JWT Token", type: "password", secret: true, setFlag: "suwayomi_auth_token_set", hint: "连接信息相同时，留空可继续使用已保存的 Token。" },
  { key: "subscription_check_interval", label: "订阅检查间隔", type: "number", min: 1, suffix: " 分钟", hint: "后台检查新章节的间隔。" },
  { key: "subscription_push_enabled", label: "订阅更新自动推送", type: "switch", hint: "关闭后仍可点击「立即检查」手动推送更新。" },
  { key: "subscription_quiet_hours", label: "免打扰时段", type: "text", placeholder: "例如 23:00-08:00",
    pattern: "\\s*|\\s*(?:(?:[01]?\\d|2[0-3]):[0-5]\\d|24:00)\\s*(-|~|～|至|到)\\s*(?:(?:[01]?\\d|2[0-3]):[0-5]\\d|24:00)\\s*",
    title: "格式如 23:00-08:00，留空表示不启用",
    hint: "免打扰期间继续检查，并暂存标签和画师订阅发现的新作，结束后自动补发。手动检查不受影响。按 AstrBot 所在机器的时间，留空不启用。" },
  { key: "subscription_merge_push", label: "合并推送", type: "switch", hint: "同一会话一轮里有多部作品更新时，合成一条消息发送。标签和画师订阅仍单独推送。" },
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
        // AstrBot 的页面桥只把后端的 data 交给页面，外层的 ok 和 message 会丢；
        // 后端因此把 message、failed 也放进 data 里。
        if (!data || data.ok === false || data.data?.failed === true) {
          throw new Error((data && (data.data?.message || data.message)) || "请求失败");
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
  { id: "connection", spine: "馆务", vol: "卷一", aside: true, label: "连接与认证", desc: "Suwayomi 服务地址、认证方式与请求超时。", keys: [
    "suwayomi_url", "suwayomi_auth_mode", "request_timeout", "suwayomi_auth_username",
    "suwayomi_auth_password", "suwayomi_auth_token",
  ] },
  { id: "search", spine: "检索", vol: "卷二", aside: true, label: "漫画搜索", desc: "默认从哪个源找书，一次列出多少本，哪些标签不想看。", keys: [
    "default_source", "search_limit", "global_search_per_source", "seen_ids_max", "blocked_tags", "blocked_tags_exact",
  ] },
  { id: "reading", spine: "借阅", vol: "卷三", aside: true, label: "阅读与下载", desc: "控制下载输出，以及在线阅读时每批发送多少页。", keys: [
    "download_format", "download_concurrency", "read_batch_pages", "images_per_message",
    "image_threshold", "batch_merge_default",
  ] },
  { id: "subscriptions", spine: "通告", vol: "卷四", aside: true, label: "订阅推送", desc: "多久查一次新章节，查到后是否自动推送。", keys: [
    "subscription_check_interval", "subscription_push_enabled", "subscription_quiet_hours", "subscription_merge_push",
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
  // 滚动框克隆后会回到顶部；用位移把快照停在原来的滚动位置，翻页时不跳动。
  const scrollers = sheet.querySelectorAll(".search-panel, .subs-body");
  const scrollCopies = clone.querySelectorAll(".search-panel, .subs-body");
  scrollers.forEach((node, i) => {
    const copy = scrollCopies[i];
    if (!copy || !node.scrollTop) return;
    copy.classList.add("frozen-scroll");
    copy.style.setProperty("--scroll-y", node.scrollTop + "px");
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

function autoSourceLabel() {
  const auto = (lastStatus.sources ?? []).find((source) => source.id === lastStatus.auto_source_id);
  return auto ? auto.label : "";
}

function sourceOptions(value) {
  const sources = lastStatus.sources ?? [];
  const counts = new Map();
  for (const { label } of sources) counts.set(label, (counts.get(label) || 0) + 1);
  const options = sources.map(({ id, label }) => ({
    id,
    label: counts.get(label) > 1 ? label + "（" + id + "）" : label,
  }));
  if (value && !options.some((option) => option.id === value)) {
    const suffix = !Array.isArray(lastStatus.sources)
      ? "源列表暂不可用"
      : options.length ? "当前搜索使用 " + lastStatus.default_source : "没有可用源";
    options.unshift({ id: value, label: value + "（" + suffix + "）" });
  }
  const auto = autoSourceLabel();
  options.unshift({ id: "", label: "自动" + (auto ? "（" + auto + "）" : "") });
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
  } else if (field.type === "textarea") {
    const placeholder = field.placeholder ? ' placeholder="' + esc(field.placeholder) + '"' : "";
    control = '<textarea class="control" rows="2" spellcheck="false"' + placeholder + ' ' + common + '>' + esc(value) + '</textarea>';
    const extra = field.companion && fieldByKey.get(field.companion);
    if (extra) {
      control = '<div class="textarea-stack">' + control + '<label class="inline-switch"><span class="switch"><input type="checkbox" role="switch" id="cfg_' +
        extra.key + '" name="' + extra.key + '"' + (config[extra.key] ? " checked" : "") +
        '><span class="track" aria-hidden="true"></span></span>' + esc(extra.label) + '<span class="tag dirty">已改</span></label></div>';
    }
  } else if (field.type === "select") {
    const options = value && !field.options.includes(value) ? [...field.options, value] : field.options;
    control = '<select class="control" ' + common + '>' +
      options.map((option) => '<option value="' + esc(option) + '"' +
        (option === value ? ' selected' : '') + '>' + esc(option) + '</option>').join("") + '</select>';
  } else {
    const min = field.min == null ? "" : ' min="' + field.min + '"';
    const max = field.max == null ? "" : ' max="' + field.max + '"';
    const placeholder = field.secret ? ' placeholder="' + (config[field.setFlag] ? "输入新值以替换" : "未设置") + '"'
      : field.placeholder ? ' placeholder="' + esc(field.placeholder) + '"' : "";
    const pattern = field.pattern ? ' pattern="' + esc(field.pattern) + '" title="' + esc(field.title || "") + '"' : "";
    const autocomplete = field.secret ? ' autocomplete="new-password"' : "";
    const required = field.type === "number" ? ' required' : "";
    control = '<input class="control" type="' + field.type + '" ' + common +
      ' value="' + (field.secret ? "" : esc(value)) + '"' +
      min + max + placeholder + pattern + autocomplete + required + '>';
    const unit = unitText(field);
    if (unit) control += '<span class="unit">' + esc(unit) + '</span>';
    if (field.type === "color") control += '<span class="unit" data-color-value>' + esc(value) + '</span>';
  }
  return '<div class="field" data-key="' + field.key + '"' + (field.companion ? ' data-also="' + field.companion + '"' : "") + '><div class="field-text">' + label + hint +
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
  body.classList.add("is-measuring");
  for (const section of sections) {
    for (const other of sections) other.hidden = other !== section;
    tallest = Math.max(tallest, section.offsetHeight);
  }
  body.classList.remove("is-measuring");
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
    const fields = group.keys.map((key) => fieldByKey.get(key)).filter((field) => !field.inline)
      .map((field) => fieldHtml(field, config)).join("");
    const extra = group.id === "search" ? '<div class="group-extra" id="seenMemory"></div>'
      : group.id === "subscriptions" ? '<div class="group-extra test-push-box" id="testPushBox"></div>' : "";
    const body = group.aside
      ? '<div class="group-split"><div class="group-fields">' + fields + extra +
        '</div><aside class="group-aside' + (["connection", "search", "subscriptions", "reading"].includes(group.id) ? " tabbed-aside" : "") + '" id="aside_' + group.id + '" aria-label="' + esc(group.label) + '附页"></aside></div>'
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
    const also = row.querySelector(".inline-switch");
    if (also) {
      const changed = Object.hasOwn(changes, row.dataset.also);
      also.classList.toggle("is-dirty", changed);
    }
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
    const connectionChanged = lastStatus.suwayomi_url &&
      (lastStatus.suwayomi_url !== data.suwayomi_url || lastStatus.connection_revision !== data.connection_revision);
    if (connectionChanged) {
      serverInfo.sequence++;
      Object.assign(serverInfo, { data: null, error: "", busy: false });
    }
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
    if (connectionChanged && connTab === "server" && !$("group_connection")?.closest("[hidden]")) {
      loadServerInfo(false);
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
      if (previewImage) {
        img.src = previewImage;
        // data URL 要解码后才有尺寸，量页高要等图片真正显示出来。
        img.decode().then(measurePages, measurePages);
      } else {
        img.removeAttribute("src");
      }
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

/* 馆务：右页分栏（体检 / 服务器 / 连接记录 / 缓存） */
const CONN_TABS = [["check", "连接体检"], ["server", "服务器"], ["log", "连接记录"], ["cache", "缓存"]];
let connTab = "check";
const connCheck = { busy: false, result: null, error: "", tested: null };
const serverInfo = { busy: false, data: null, error: "", sequence: 0 };
const cacheInfo = { busy: false, rows: null, error: "", message: "", ok: true };
let cacheTarget = null;

function tabsHtml(tabs, current, prefix, attr, label) {
  return '<div class="seg panel-tabs" role="tablist" aria-label="' + label + '">' + tabs.map(([id, text, extra = ""]) =>
    '<button type="button" role="tab" id="' + prefix + id + '" ' + attr + '="' + id + '" aria-controls="' + prefix + 'panel" aria-selected="' +
    (id === current) + '" tabindex="' + (id === current ? "0" : "-1") + '">' + text + extra + "</button>").join("") + "</div>";
}

function renderConnAside(data = lastStatus) {
  const aside = $("aside_connection");
  if (!aside) return;
  const fails = data.connection_log?.failed || 0;
  const tabs = CONN_TABS.map(([id, text]) => [id, text, id === "log" && fails ? ' <span class="tab-count is-bad">' + fails + "</span>" : ""]);
  const body = connTab === "server" ? serverHtml(data) : connTab === "log" ? connLogHtml(data) : connTab === "cache" ? cacheHtml(data) : connCheckHtml(data);
  aside.innerHTML = tabsHtml(tabs, connTab, "connTab_", "data-conn-tab", "馆务附页") +
    '<div class="search-panel" id="connTab_panel" role="tabpanel" aria-labelledby="connTab_' + connTab + '">' + body + "</div>";
}

function selectConnTab(id, focus = false) {
  if (!CONN_TABS.some(([tab]) => tab === id)) return;
  connTab = id;
  renderConnAside();
  if (focus) $("connTab_" + id)?.focus();
  if (id === "server" && !serverInfo.data && !serverInfo.busy && !serverInfo.error) loadServerInfo(false);
  if (id === "cache" && !cacheInfo.rows && !cacheInfo.busy && !cacheInfo.error) loadCacheStats();
}

function formConnection() {
  const value = (key) => $("cfg_" + key)?.value ?? "";
  return {
    suwayomi_url: value("suwayomi_url").trim(),
    suwayomi_auth_mode: value("suwayomi_auth_mode"),
    suwayomi_auth_username: value("suwayomi_auth_username").trim(),
    suwayomi_auth_password: value("suwayomi_auth_password"),
    suwayomi_auth_token: value("suwayomi_auth_token").trim(),
    request_timeout: Number(value("request_timeout")) || undefined,
  };
}

function connectionEdited() {
  const changes = changedSettings();
  return ["suwayomi_url", "suwayomi_auth_mode", "suwayomi_auth_username", "suwayomi_auth_password", "suwayomi_auth_token", "request_timeout"]
    .some((key) => Object.hasOwn(changes, key));
}

function connCheckHtml(data) {
  if (backendIsStale(data, "connection_log")) return '<p class="aside-empty">' + esc(STALE_BACKEND) + "</p>";
  const edited = connectionEdited();
  let html = '<div class="check-actions"><button type="button" class="btn primary" id="connTestBtn"' + (connCheck.busy ? " disabled" : "") + ">" +
    (connCheck.busy ? "测试中…" : "测试连接") + '</button><span class="check-scope">' +
    (edited ? "将用左边<b>未保存</b>的设置测试。修改地址、认证方式或账号时，请重新填写凭据。" : "将用当前保存的设置测试") + "</span></div>";
  if (connCheck.error) return html + '<p class="notice error">' + esc(connCheck.error) + "</p>";
  const result = connCheck.result;
  if (!result) {
    return html + '<p class="aside-empty">依次检查：地址能否访问、认证能否通过、GraphQL 接口能否使用、能读到几个漫画源。改地址或密码时，可以先测通再保存。</p>';
  }
  const failed = result.steps.find((step) => step.ok === false);
  const passed = result.passed ?? result.ok;
  html += '<p class="check-summary ' + (passed ? "is-ok" : "is-bad") + '">' + (passed
    ? (connCheck.tested ? "全部通过，这组未保存的设置可以放心保存。" : "全部通过，连接正常。")
    : "「" + esc(failed?.label || "") + "」没有通过。") + "</p>";
  html += '<ol class="check-steps">' + result.steps.map((step) => {
    const state = step.ok === true ? "ok" : step.ok === false ? "bad" : "skip";
    const mark = { ok: "✓", bad: "✕", skip: "—" }[state];
    return '<li class="is-' + state + '"><span class="step-mark" aria-hidden="true">' + mark + '</span><span class="source-main"><span class="step-head"><b>' +
      esc(step.label) + '</b><span class="sr-only">' + { ok: "通过", bad: "未通过", skip: "未执行" }[state] + "</span>" +
      (step.ms != null ? '<span class="step-ms">' + step.ms + " ms</span>" : "") + '</span><span class="source-meta">' + esc(step.detail) + "</span>" +
      (step.hint ? '<span class="step-hint">' + esc(step.hint) + "</span>" : "") + "</span></li>";
  }).join("") + "</ol>";
  return html;
}

async function runConnTest() {
  connCheck.busy = true;
  connCheck.error = "";
  connCheck.tested = connectionEdited();
  renderConnAside();
  try {
    const result = await call("/connection/test", { method: "POST", body: JSON.stringify(formConnection()) });
    const data = result.data?.steps ? result.data : result.steps ? result : null;
    if (!data) throw new Error("没有收到体检结果，请确认已在 AstrBot 里重载插件。");
    connCheck.result = data;
  } catch (error) {
    connCheck.result = null;
    connCheck.error = friendlyError(error);
  } finally {
    connCheck.busy = false;
    if (connTab === "check") {
      renderConnAside();
      $("connTestBtn")?.focus();
    }
  }
}

function dateText(ts) {
  if (!ts) return "";
  const d = new Date(ts * 1000);
  return d.getFullYear() + "-" + pad2(d.getMonth() + 1) + "-" + pad2(d.getDate());
}

function serverHtml(data) {
  if (backendIsStale(data, "connection_log")) return '<p class="aside-empty">' + esc(STALE_BACKEND) + "</p>";
  const head = '<div class="log-head"><span>' + (serverInfo.data?.checked_at ? "检查于 " + esc(clockText(serverInfo.data.checked_at)) : "Suwayomi 服务器") +
    '</span><button type="button" class="btn quiet" id="serverRefresh"' + (serverInfo.busy ? " disabled" : "") + ">" +
    (serverInfo.busy ? "检查中…" : "重新检查") + "</button></div>";
  if (serverInfo.error) return head + '<p class="notice error">' + esc(serverInfo.error) + "</p>";
  const info = serverInfo.data;
  if (!info) return head + '<p class="aside-empty">正在读取服务器信息…</p>';
  const errors = info.errors || {};
  let html = head;
  if (info.about) {
    const a = info.about;
    html += '<div class="server-card"><span class="server-name">' + esc(a.name) + '</span><span class="server-version">' + esc(a.version || "版本未知") +
      "</span>" + (a.build_type ? '<span class="tag source-adapted">' + esc(a.build_type) + "</span>" : "") +
      (a.build_time ? '<span class="source-meta">构建于 ' + esc(dateText(a.build_time)) + "</span>" : "") + "</div>";
  } else {
    html += '<p class="notice error">读不到版本信息：' + esc(errors.about || "未知原因") + "</p>";
  }
  html += '<p class="kicker aside-kicker aside-sub">— 服务器更新</p>';
  if (errors.updates) {
    html += '<p class="source-note">检查更新失败：' + esc(errors.updates) + "。Suwayomi 需要能访问 GitHub 才能检查。</p>";
  } else if (!(info.updates || []).length) {
    html += '<p class="source-note">没有读到更新信息。</p>';
  } else {
    html += '<ul class="plain-list">' + info.updates.map((u) => '<li><span>' + esc(u.channel) + ' 最新 <b>' + esc(u.tag) + "</b></span>" +
      (u.newer ? '<span class="tag is-new">可更新</span>' : '<span class="source-meta">已是最新或不同通道</span>') +
      (u.url && /^https:\/\//.test(u.url) ? '<a class="text-link" href="' + esc(u.url) + '" target="_blank" rel="noopener noreferrer">发布页</a>' : "") + "</li>").join("") + "</ul>";
  }
  html += '<p class="kicker aside-kicker aside-sub">— 漫画源扩展</p>';
  if (errors.extensions) {
    html += '<p class="source-note">读取扩展失败：' + esc(errors.extensions) + "</p>";
  } else if (info.extensions) {
    const ext = info.extensions;
    html += '<p class="ext-summary">已安装 <b>' + ext.installed + "</b> 个扩展 · " + (ext.updates.length
      ? '<b class="is-new-text">' + ext.updates.length + "</b> 个可更新" : "都是最新") +
      (ext.obsolete.length ? ' · <b class="is-bad-text">' + ext.obsolete.length + "</b> 个已停更" : "") + "</p>";
    if (ext.updates.length) html += '<p class="source-meta">可更新：' + esc(ext.updates.map((e) => e.name + (e.version ? "（现 " + e.version + "）" : "")).join("、")) + "</p>";
    if (ext.obsolete.length) html += '<p class="source-meta">已停更：' + esc(ext.obsolete.join("、")) + "，源站可能已失效。</p>";
    html += '<p class="source-note">「可更新」以 Suwayomi 上次刷新扩展仓库的结果为准，需要到 Suwayomi 里更新。</p>';
  }
  return html;
}

async function loadServerInfo(refresh) {
  const sequence = ++serverInfo.sequence;
  serverInfo.busy = true;
  serverInfo.error = "";
  if (connTab === "server") renderConnAside();
  try {
    const result = await call("/server/info", { method: "POST", body: JSON.stringify({ refresh }) });
    if (sequence === serverInfo.sequence) serverInfo.data = result.data || null;
  } catch (error) {
    if (sequence === serverInfo.sequence) serverInfo.error = friendlyError(error);
  } finally {
    if (sequence === serverInfo.sequence) {
      serverInfo.busy = false;
      if (connTab === "server") renderConnAside();
    }
  }
}

const SPARK = { w: 300, h: 64, pad: 4 };
let sparkState = { samples: [], top: 50, index: -1 };

function sparkX(i, count) {
  const { w, pad } = SPARK;
  return count === 1 ? w / 2 : pad + (i * (w - pad * 2)) / (count - 1);
}

function sparkline(samples) {
  if (!samples.length) return "";
  const { w, h, pad } = SPARK;
  const okMs = samples.filter((s) => s.ok).map((s) => s.ms);
  const top = Math.max(50, ...okMs);
  const x = (i) => sparkX(i, samples.length);
  const y = (ms) => h - pad - (Math.min(ms, top) / top) * (h - pad * 2);
  sparkState = { samples, top, index: -1 };
  const points = samples.map((s, i) => s.ok ? [x(i).toFixed(1), y(s.ms).toFixed(1)] : null).filter(Boolean);
  const good = points.length === 1
    ? '<circle class="spark-single" cx="' + points[0][0] + '" cy="' + points[0][1] + '" r="2.5"/>'
    : points.length ? '<polyline points="' + points.map((point) => point.join(",")).join(" ") + '" class="spark-line" vector-effect="non-scaling-stroke"/>' : "";
  const bad = samples.map((s, i) => s.ok ? "" : '<line x1="' + x(i).toFixed(1) + '" x2="' + x(i).toFixed(1) + '" y1="' + pad + '" y2="' + (h - pad) +
    '" class="spark-bad" vector-effect="non-scaling-stroke"/>').join("");
  return '<svg class="sparkline" viewBox="0 0 ' + w + " " + h + '" preserveAspectRatio="none" role="img" aria-label="最近 ' + samples.length +
    ' 次请求的延迟走势，最高 ' + top + ' 毫秒"><line x1="0" x2="' + w + '" y1="' + (h - pad) + '" y2="' + (h - pad) + '" class="spark-base"/>' +
    good + bad + "</svg>";
}

function sparkWrap(samples) {
  if (!samples.length) return "";
  return '<div class="spark-wrap" tabindex="0" aria-label="请求延迟走势。鼠标移到图上，或按左右方向键，查看每次请求的耗时和时间">' +
    sparkline(samples) + '<span class="spark-guide" hidden></span><span class="spark-dot" hidden></span>' +
    '<div class="spark-tip" role="status" hidden></div></div>';
}

function secondsText(ts) {
  const date = new Date(ts * 1000);
  return clockText(ts) + ":" + pad2(date.getSeconds());
}

/* 悬停或方向键选中折线图上的一次请求，显示耗时、时间和请求内容 */
function showSparkPoint(wrap, index) {
  const { samples, top } = sparkState;
  const sample = samples[index];
  if (!sample) return hideSparkPoint(wrap);
  if (sparkState.index === index) return;
  sparkState.index = index;
  const { w, h, pad } = SPARK;
  const left = (sparkX(index, samples.length) / w) * 100;
  const guide = wrap.querySelector(".spark-guide");
  const dot = wrap.querySelector(".spark-dot");
  const tip = wrap.querySelector(".spark-tip");
  guide.hidden = false;
  guide.style.left = left + "%";
  dot.hidden = !sample.ok;
  if (sample.ok) {
    dot.style.left = left + "%";
    dot.style.top = ((h - pad - (Math.min(sample.ms, top) / top) * (h - pad * 2)) / h) * 100 + "%";
  }
  tip.innerHTML = '<span class="spark-tip-head"><b' + (sample.ok ? "" : ' class="is-bad-text"') + ">" +
    (sample.ok ? sample.ms + " 毫秒" : "失败") + "</b> · " + esc(secondsText(sample.at)) +
    (sample.ok ? "" : " · 用时 " + sample.ms + " 毫秒") + '<span class="spark-tip-no">第 ' + (index + 1) + " / " + samples.length + " 次</span></span>" +
    (sample.op ? '<span class="spark-tip-op">' + esc(sample.op) + "</span>" : "") +
    (!sample.ok && sample.error ? '<span class="spark-tip-err">' + esc(sample.error) + "</span>" : "");
  tip.hidden = false;
  const width = wrap.clientWidth;
  const tipWidth = tip.offsetWidth;
  const center = (left / 100) * width;
  tip.style.left = Math.max(0, Math.min(width - tipWidth, center - tipWidth / 2)) + "px";
}

function hideSparkPoint(wrap) {
  sparkState.index = -1;
  for (const node of wrap.querySelectorAll(".spark-guide, .spark-dot, .spark-tip")) node.hidden = true;
}

function sparkIndexAt(wrap, clientX) {
  const count = sparkState.samples.length;
  if (!count) return -1;
  const rect = wrap.getBoundingClientRect();
  const fraction = ((clientX - rect.left) / rect.width) * SPARK.w;
  if (count === 1) return 0;
  const step = (SPARK.w - SPARK.pad * 2) / (count - 1);
  return Math.max(0, Math.min(count - 1, Math.round((fraction - SPARK.pad) / step)));
}

function connLogHtml(data) {
  if (backendIsStale(data, "connection_log")) return '<p class="aside-empty">' + esc(STALE_BACKEND) + "</p>";
  const log = data.connection_log || { samples: [], failures: [], total: 0, failed: 0 };
  if (!log.total) return '<p class="aside-empty">插件这次启动后还没有向 Suwayomi 发过请求。</p>';
  let html = '<dl class="check-grid"><div><dt>中位延迟</dt><dd>' + (log.median_ms ?? "—") + '<small>毫秒</small></dd></div><div><dt>最慢</dt><dd>' +
    (log.max_ms ?? "—") + '<small>毫秒</small></dd></div><div><dt>失败</dt><dd' + (log.failed ? ' class="is-bad-text"' : "") + ">" + log.failed +
    "<small>共 " + log.total + " 次</small></dd></div></dl>" + sparkWrap(log.samples) +
    '<p class="source-note">最近 ' + log.total + " 次请求，从左到右由旧到新，越高越慢，红色竖线是失败；鼠标移到图上可看每次的耗时和时间。只保存在内存里，重载插件后清空。</p>";
  html += '<p class="kicker aside-kicker aside-sub">— 最近失败</p>';
  if (!log.failures.length) return html + '<p class="source-note">这段时间没有失败的请求。</p>';
  return html + '<ol class="push-log">' + log.failures.map((f) => '<li><div class="loan-head"><span class="tag search-kind">' + esc(f.op || "请求") +
    '</span><time class="loan-time">' + esc(clockText(f.at)) + '</time></div><div class="loan-meta search-error">' + esc(f.error) +
    "</div></li>").join("") + "</ol>";
}

function sizeText(bytes) {
  const units = ["B", "KB", "MB", "GB"];
  let value = bytes || 0, i = 0;
  while (value >= 1024 && i < units.length - 1) { value /= 1024; i++; }
  return (i ? value.toFixed(value >= 100 ? 0 : 1) : value) + " " + units[i];
}

function cacheHtml(data) {
  if (backendIsStale(data, "connection_log")) return '<p class="aside-empty">' + esc(STALE_BACKEND) + "</p>";
  const head = '<div class="log-head"><span>插件数据目录里的临时文件</span><button type="button" class="btn quiet" id="cacheRefresh"' +
    (cacheInfo.busy ? " disabled" : "") + ">" + (cacheInfo.busy ? "统计中…" : "重新统计") + "</button></div>" +
    (cacheInfo.message ? '<p class="notice ' + (cacheInfo.ok ? "ok" : "error") + '">' + esc(cacheInfo.message) + "</p>" : "");
  if (cacheInfo.error) return head + '<p class="notice error">' + esc(cacheInfo.error) + "</p>";
  if (!cacheInfo.rows) return head + '<p class="aside-empty">正在统计…</p>';
  const total = cacheInfo.rows.reduce((n, row) => n + row.bytes, 0);
  return head + '<ul class="cache-list">' + cacheInfo.rows.map((row) =>
    '<li><span class="source-main"><span class="source-name">' + esc(row.label) + '</span><span class="source-meta">' + esc(row.note) +
    (row.in_use ? " · 阅读或下载进行中，暂不可清理" :
      row.kind !== "covers" && row.files > row.clearable_files ? " · " + (row.files - row.clearable_files) + " 个较新的文件会保留" : "") +
    '</span></span><span class="source-count"><b>' + sizeText(row.bytes) + "</b>" + row.files + ' 个文件</span><button type="button" class="btn quiet cache-clear" data-cache-kind="' +
    esc(row.kind) + '"' + (row.clearable_files ? "" : " disabled") + ">清理</button></li>").join("") + "</ul>" +
    '<p class="source-note">合计 ' + sizeText(total) + "。临时文件只清理 30 分钟前的残留，样张封面可以单独清空。</p>";
}

async function loadCacheStats() {
  cacheInfo.busy = true;
  cacheInfo.error = "";
  if (connTab === "cache") renderConnAside();
  try {
    const result = await call("/cache/stats", { method: "POST", body: "{}" });
    cacheInfo.rows = result.data?.cache || [];
  } catch (error) {
    cacheInfo.error = friendlyError(error);
  } finally {
    cacheInfo.busy = false;
    if (connTab === "cache") renderConnAside();
  }
}

function openCacheClear(kind) {
  const row = (cacheInfo.rows || []).find((item) => item.kind === kind);
  if (!row) return;
  cacheTarget = kind;
  $("cacheClearTitle").textContent = "清理" + row.label + "？";
  $("cacheClearHelp").textContent = kind === "covers"
    ? "会删除面板卡片预览用的 " + row.files + " 个封面（" + sizeText(row.bytes) + "），包括你手动放进去的封面。之后预览会重新向 Suwayomi 取封面，取不到时显示占位封面。"
    : "会删除 30 分钟前留下的 " + row.clearable_files + " 个文件（" + sizeText(row.clearable_bytes) + "）。较新的文件和正在使用的文件不受影响。";
  $("cacheClearError").textContent = "";
  $("cacheClearDialog").showModal();
}

async function clearCache() {
  const confirm = $("cacheClearConfirm");
  confirm.disabled = true;
  try {
    const result = await call("/cache/clear", { method: "POST", body: JSON.stringify({ kind: cacheTarget }) });
    $("cacheClearDialog").close();
    cacheInfo.rows = result.data?.cache || cacheInfo.rows;
    cacheInfo.message = result.message || "已清理。";
    cacheInfo.ok = true;
    renderConnAside();
  } catch (error) {
    $("cacheClearError").textContent = friendlyError(error);
  } finally {
    confirm.disabled = false;
  }
}

/* 检索：右页分栏（源目录 / 试搜 / 近期检索 / 插件） */
const SEARCH_TABS = [["sources", "源目录"], ["try", "试搜"], ["log", "近期检索"], ["plugins", "插件"]];
const SEARCH_KIND_NAMES = { title: "书名", tag: "标签", artist: "画师", author: "作者", code: "编号", jm: "编号", trending: "热榜", auto: "自动" };
const pluginUi = { busy: false, message: "", ok: true, urlOpen: false, url: "" };
let searchTab = "sources";
const trial = { keyword: "", source: "", card: false, busy: false, message: "", ok: true, results: null, card_image: "", elapsed: null };
let logClearArmed = 0;

function renderSearchAside(data = lastStatus) {
  const aside = $("aside_search");
  if (!aside) return;
  const logCount = Array.isArray(data.search_log) ? data.search_log.length : 0;
  let html = '<div class="seg panel-tabs" role="tablist" aria-label="检索附页">' + SEARCH_TABS.map(([id, label]) =>
    '<button type="button" role="tab" id="searchTab_' + id + '" data-search-tab="' + id + '" aria-controls="searchPanel" aria-selected="' +
    (id === searchTab) + '" tabindex="' + (id === searchTab ? "0" : "-1") + '">' + label +
    (id === "log" && logCount ? ' <span class="tab-count">' + logCount + "</span>" : "") +
    (id === "plugins" && pluginCount(data) ? ' <span class="tab-count">' + pluginCount(data) + "</span>" : "") + "</button>").join("") + "</div>";
  const body = searchTab === "try" ? trialHtml(data) : searchTab === "log" ? searchLogHtml(data)
    : searchTab === "plugins" ? pluginsHtml(data) : sourcesHtml(data);
  html += '<div class="search-panel" id="searchPanel" role="tabpanel" aria-labelledby="searchTab_' + searchTab + '">' + body + "</div>";
  aside.innerHTML = html;
  syncSourceRows();
  refreshSeenMemory(data);
}

function selectSearchTab(id, focus = false) {
  if (!SEARCH_TABS.some(([tab]) => tab === id)) return;
  searchTab = id;
  logClearArmed = 0;
  renderSearchAside();
  if (focus) $("searchTab_" + id)?.focus();
  if (id === "try" && !focus) $("tryKeyword")?.focus();
}

/* 插件：放在插件数据目录 plugins 文件夹里的 .toml 规则文件 */
function pluginCount(data) {
  const list = data.source_plugins?.plugins;
  return Array.isArray(list) ? list.filter((p) => p.enabled && !p.error).length : 0;
}

function pluginsHtml(data) {
  if (backendIsStale(data, "source_plugins")) return '<p class="aside-empty">' + esc(STALE_BACKEND) + "</p>";
  const info = data.source_plugins || { plugins: [], dir: "" };
  const list = Array.isArray(info.plugins) ? info.plugins : [];
  const active = pluginCount(data);
  let html = '<div class="log-head"><span>' + (list.length ? "已装 " + list.length + " 个插件 · " + active + " 个生效" : "还没有装插件") +
    '</span><span class="plugin-actions"><button type="button" class="btn quiet" id="pluginImport"' + (pluginUi.busy ? " disabled" : "") +
    '>导入文件</button><button type="button" class="btn quiet" id="pluginUrlToggle" aria-expanded="' + pluginUi.urlOpen + '"' +
    (pluginUi.busy ? " disabled" : "") + '>从网址导入</button><button type="button" class="btn quiet" id="pluginReload"' + (pluginUi.busy ? " disabled" : "") +
    '>重新读取</button><input type="file" id="pluginFile" accept=".toml" hidden></span></div>' +
    (pluginUi.urlOpen ? '<div class="try-form plugin-url-form"><input class="control" id="pluginUrl" type="url" autocomplete="off" spellcheck="false" ' +
      'placeholder="插件文件链接，GitHub 文件页面的链接也可以" aria-label="插件文件链接" value="' + esc(pluginUi.url) + '"><button type="button" class="btn primary" id="pluginUrlImport"' +
      (pluginUi.busy ? " disabled" : "") + ">" + (pluginUi.busy ? "下载中…" : "导入") + "</button></div>" : "") +
    '<p class="notice' + (pluginUi.message ? (pluginUi.ok ? " ok" : " error") : "") + '" id="pluginNotice" role="status">' + esc(pluginUi.message) + "</p>";
  if (!list.length) {
    html += '<p class="aside-empty">插件为漫画源提供专门优化，例如别名、日 / 周 / 月榜、汉化判断和外部榜单。把插件文件（.toml）放进下面的文件夹，或点「导入文件」「从网址导入」。</p>';
  } else {
    html += '<ol class="push-log plugin-list">' + list.map((p) => {
      const state = p.error ? ["is-bad", "出错"] : p.enabled ? ["is-ok", "生效"] : ["", "停用"];
      const parts = [p.file, p.sources?.length ? "适配：" + p.sources.join("、") : "", p.toplists?.length ? "榜单：" + p.toplists.join("、") : ""];
      return '<li><div class="loan-head"><span class="plugin-name">' + esc(p.name) + "</span>" +
        (p.version ? '<span class="loan-time">v' + esc(p.version) + "</span>" : "") +
        '<span class="tag plugin-state ' + state[0] + '">' + state[1] + "</span>" +
        '<button type="button" class="btn quiet plugin-toggle" data-plugin-toggle="' + esc(p.file) + '" data-enabled="' + (p.enabled ? "0" : "1") + '"' +
        (pluginUi.busy ? " disabled" : "") + ">" + (p.enabled ? "停用" : "启用") + "</button></div>" +
        (p.description ? '<div class="loan-meta">' + esc(p.description) + "</div>" : "") +
        '<div class="loan-meta">' + esc(parts.filter(Boolean).join(" · ")) + "</div>" +
        (p.error ? '<div class="loan-meta search-error">' + esc(p.error) + "</div>" : "") + "</li>";
    }).join("") + "</ol>";
  }
  return html + '<p class="source-note">插件文件夹：<span class="plugin-dir">' + esc(info.dir || "插件数据目录/plugins") +
    "</span>。插件只包含规则，不包含程序代码；文件放进去或改动后，约 10 秒内自动生效。</p>";
}

async function pluginAction(path, body, busyText) {
  pluginUi.busy = true;
  pluginUi.message = busyText;
  pluginUi.ok = true;
  renderSearchAside();
  try {
    const result = await call(path, { method: "POST", body: JSON.stringify(body) });
    const data = result.data || {};
    if (data.source_plugins) lastStatus.source_plugins = data.source_plugins;
    pluginUi.message = data.message || result.message || "已完成。";
    pluginUi.ok = true;
    loadStatus();
  } catch (error) {
    pluginUi.message = friendlyError(error);
    pluginUi.ok = false;
  } finally {
    pluginUi.busy = false;
    if (searchTab === "plugins") renderSearchAside();
  }
}

function importPluginUrl() {
  const url = ($("pluginUrl")?.value || "").trim();
  pluginUi.url = url;
  if (!/^https?:\/\/\S+$/i.test(url)) {
    pluginUi.message = "请填写以 http:// 或 https:// 开头的插件文件链接。";
    pluginUi.ok = false;
    renderSearchAside();
    $("pluginUrl")?.focus();
    return;
  }
  pluginAction("/plugins/import-url", { url }, "正在下载并检查插件…").then(() => {
    if (pluginUi.ok) {
      pluginUi.url = "";
      pluginUi.urlOpen = false;
      if (searchTab === "plugins") renderSearchAside();
    } else {
      $("pluginUrl")?.focus();
    }
  });
}

function importPluginFile(input) {
  const file = input.files && input.files[0];
  input.value = "";
  if (!file) return;
  if (!/\.toml$/i.test(file.name)) {
    pluginUi.message = "插件文件要以 .toml 结尾。";
    pluginUi.ok = false;
    renderSearchAside();
    return;
  }
  if (file.size > 256 * 1024) {
    pluginUi.message = "插件文件超过 256 KB。";
    pluginUi.ok = false;
    renderSearchAside();
    return;
  }
  const reader = new FileReader();
  reader.onload = () => pluginAction("/plugins/import", { file: file.name, content: String(reader.result || "") }, "正在导入…");
  reader.onerror = () => {
    pluginUi.message = "读不了这个文件。";
    pluginUi.ok = false;
    renderSearchAside();
  };
  reader.readAsText(file, "utf-8");
}

function sourcesHtml(data) {
  const sources = Array.isArray(data.sources) ? data.sources : null;
  if (!sources) {
    return '<p class="aside-empty">' + (data.connected === false
      ? "连不上 Suwayomi，暂时列不出漫画源。"
      : "源列表暂不可用，点右上角刷新再试。") + "</p>";
  }
  if (!sources.length) return '<p class="aside-empty">Suwayomi 里还没有安装漫画源。装好扩展后点右上角刷新。</p>';
  let html = '<ol class="source-list">' + sources.map((source, index) => {
    const known = "adapted" in source;
    const meta = [known ? source.features || "通用搜索 · 热门列表" : "", source.lang && source.lang !== "all" ? source.lang : ""];
    return '<li><button type="button" class="source-row" data-source-id="' + esc(source.id) + '" title="源 ID ' + esc(source.id) +
      '" aria-pressed="false"><span class="source-no" aria-hidden="true">' + pad2(index + 1) +
      '</span><span class="source-main"><span class="source-name">' + esc(source.label) + '<span class="tag source-default">默认</span>' +
      (source.adapted ? '<span class="tag source-adapted">专门适配</span>' : "") + '</span><span class="source-meta">' +
      esc(meta.filter(Boolean).join(" · ")) + "</span>" +
      (source.ranking === false ? '<span class="source-meta source-warn" title="' + esc("这个源现在的筛选项：" + (source.ranking_note || "未知")) +
        '">没认出日 / 周 / 月榜的筛选项，热榜改用热门列表</span>' : "") + "</span>" +
      (source.library == null ? "" : '<span class="source-count"><b>' + source.library + "</b> 册</span>") + "</button></li>";
  }).join("") + "</ol>";
  if (data.library_other) html += '<p class="source-note">另有 ' + data.library_other + " 册来自已经移除的漫画源。</p>";
  return html + '<p class="source-note">点选一个源即可设为默认；在左边下拉框选「自动」，则使用 Suwayomi 列表里第一个已安装的源。保存配置后生效。</p>';
}

function trialHtml(data) {
  if (backendIsStale(data, "search_log")) return '<p class="aside-empty">' + esc(STALE_BACKEND) + "</p>";
  const sources = Array.isArray(data.sources) ? data.sources : [];
  const current = sources.length ? data.default_source : "";
  const options = [["", "默认源" + (current ? "（" + current + "）" : "")], ["全局", "全部漫画源"],
    ...sources.map((source) => [source.id, source.label])];
  let html = '<div class="try-form"><input class="control" id="tryKeyword" type="search" maxlength="60" autocomplete="off" placeholder="书名或关键词" aria-label="试搜关键词" value="' +
    esc(trial.keyword) + '"><select class="control" id="trySource" aria-label="试搜的漫画源">' + options.map(([id, label]) =>
    '<option value="' + esc(id) + '"' + (id === trial.source ? " selected" : "") + ">" + esc(label) + "</option>").join("") +
    '</select><button type="button" class="btn primary" id="tryBtn"' + (trial.busy ? " disabled" : "") + ">" +
    (trial.busy ? "搜索中…" : "试搜") + '</button></div><label class="try-card"><input type="checkbox" id="tryCard"' +
    (trial.card ? " checked" : "") + "> 同时画成卡片样张（按当前保存的卡片设置）</label>";
  html += '<div class="try-result" aria-live="polite">';
  if (trial.message) html += '<p class="notice ' + (trial.ok ? "ok" : "error") + '">' + esc(trial.message) + "</p>";
  if (trial.card_image) {
    html += '<button type="button" class="try-card-open" id="tryCardOpen" aria-label="查看试搜样张原尺寸"><img src="' +
      esc(trial.card_image) + '" alt="试搜结果卡片样张"></button>';
  } else if (trial.results && trial.results.length) {
    html += '<ol class="try-list">' + trial.results.map((row, index) =>
      '<li><span class="source-no" aria-hidden="true">' + pad2(index + 1) + '</span><span class="source-main"><span class="try-title">' +
      esc(row.title) + '</span><span class="source-meta">' + esc([row.source_label + (row.untranslated ? "（未汉化）" : ""),
        row.author, row.count_label, row.code || ""].filter(Boolean).join(" · ")) + "</span></span></li>").join("") + "</ol>";
  }
  if (trial.ok && trial.hidden_note) html += '<p class="source-note try-hidden">' + esc(trial.hidden_note) + "</p>";
  if (!trial.card_image && !(trial.results && trial.results.length) && !trial.message) {
    html += '<p class="aside-empty">输入书名试一下，看看默认源能不能搜到、要多久。也可以选「全部漫画源」检查哪些源能用。</p>';
  }
  return html + '</div><p class="source-note">只做按书名的普通搜索，不影响「换一批」，也不记进近期检索。</p>';
}

async function runTrial() {
  const keyword = ($("tryKeyword")?.value || "").trim();
  trial.keyword = keyword;
  trial.source = $("trySource")?.value || "";
  trial.card = !!$("tryCard")?.checked;
  if (!keyword) {
    Object.assign(trial, { message: "请输入要试搜的关键词。", ok: false, results: null, card_image: "" });
    renderSearchAside();
    $("tryKeyword")?.focus();
    return;
  }
  Object.assign(trial, { busy: true, message: "正在搜索…", ok: true, results: null, card_image: "" });
  renderSearchAside();
  try {
    const result = await call("/search/try", {
      method: "POST",
      body: JSON.stringify({ keyword, source: trial.source, card: trial.card }),
    });
    const data = result.data || {};
    Object.assign(trial, { ok: true, message: result.message || "", results: data.results || [], card_image: data.card?.image || "", hidden_note: data.hidden_note || "" });
  } catch (error) {
    Object.assign(trial, { ok: false, message: friendlyError(error), results: null, card_image: "", hidden_note: "" });
  } finally {
    trial.busy = false;
    if (searchTab === "try") {
      renderSearchAside();
      $("tryBtn")?.focus();
    }
  }
}

function searchLogHtml(data) {
  if (backendIsStale(data, "search_log")) return '<p class="aside-empty">' + esc(STALE_BACKEND) + "</p>";
  const log = Array.isArray(data.search_log) ? data.search_log : [];
  let html = '<div class="log-head"><span>聊天里最近的 ' + log.length + " 次检索（最多保留 20 次）</span>" +
    '<button type="button" class="btn quiet" id="searchLogClear"' + (log.length ? "" : " disabled") + ">" +
    (logClearArmed ? "再点一次确认清除" : "清除记录") + '</button></div><p class="notice" id="searchLogNotice" role="status"></p>';
  if (!log.length) return html + '<p class="aside-empty">还没有检索记录。在聊天里搜漫画或看热榜后，会记在这里。</p>';
  return html + '<ol class="push-log search-log">' + log.map((entry) => {
    const kind = SEARCH_KIND_NAMES[entry.kind] || "搜索";
    const title = entry.kind === "trending" ? "热榜" + (entry.range ? " · " + entry.range : "") : "「" + entry.query + "」";
    const meta = entry.error
      ? [entry.source]
      : [entry.source === "全局" ? "全部源" + (entry.sources?.length ? "（" + entry.sources.join("、") + "）" : "") : entry.source,
        entry.count + " 条", entry.hidden ? "隐去 " + entry.hidden + " 条" + (entry.hidden_tags ? "（" + entry.hidden_tags + "）" : "") : "", entry.batch];
    return '<li><div class="loan-head">' + sessionTag(entry.session) + '<time class="loan-time">' + esc(clockText(entry.at)) +
      '</time></div><div class="push-title"><span class="tag search-kind">' + esc(kind) + "</span> " + esc(title) +
      '</div><div class="loan-meta">' + esc(meta.filter(Boolean).join(" · ")) + "</div>" +
      (entry.error ? '<div class="loan-meta search-error">失败：' + esc(entry.error) + "</div>" : "") + "</li>";
  }).join("") + "</ol>";
}

async function clearSearchLog(button) {
  if (!logClearArmed) {
    logClearArmed = setTimeout(() => {
      logClearArmed = 0;
      if (searchTab === "log") renderSearchAside();
    }, 4000);
    button.textContent = "再点一次确认清除";
    button.classList.add("is-armed");
    return;
  }
  clearTimeout(logClearArmed);
  logClearArmed = 0;
  button.disabled = true;
  try {
    const result = await call("/search/log/clear", { method: "POST", body: "{}" });
    lastStatus.search_log = [];
    renderSearchAside();
    $("searchLogNotice").className = "notice ok";
    $("searchLogNotice").textContent = result.message || "已清除近期检索记录。";
  } catch (error) {
    renderSearchAside();
    $("searchLogNotice").className = "notice error";
    $("searchLogNotice").textContent = friendlyError(error);
  }
}

function syncSourceRows() {
  const value = $("cfg_default_source")?.value;
  const fixed = (lastStatus.sources ?? []).some((source) => source.id === value);
  const target = fixed ? value : lastStatus.auto_source_id;
  for (const row of document.querySelectorAll("#aside_search .source-row")) {
    row.setAttribute("aria-pressed", String(!!target && row.dataset.sourceId === target));
    const tag = row.querySelector(".source-default");
    if (tag) tag.textContent = fixed ? "默认" : "默认 · 自动";
  }
}

function pickSource(button) {
  const select = $("cfg_default_source");
  if (!select || select.value === button.dataset.sourceId) return;
  select.value = button.dataset.sourceId;
  if (select.value !== button.dataset.sourceId) return;
  select.dispatchEvent(new Event("input", { bubbles: true }));
  select.dispatchEvent(new Event("change", { bubbles: true }));
}

function seenMeter(label, used, cap, note) {
  const pct = cap ? Math.min(100, Math.round((used / cap) * 100)) : 0;
  return '<div class="meter"><div class="meter-head"><span>' + esc(label) + '</span><span class="meter-num"><b>' +
    used.toLocaleString("zh-CN") + "</b> / " + cap.toLocaleString("zh-CN") + '</span></div><div class="loan-bar meter-bar' +
    (pct >= 90 ? " is-full" : "") + '" role="meter" aria-label="' + esc(label) + '查重记录用量" aria-valuemin="0" aria-valuemax="' +
    cap + '" aria-valuenow="' + Math.min(used, cap) + '"><span style="width:' + pct + '%"></span></div><p class="meter-note">' +
    esc(note) + "</p></div>";
}

function seenMemoryHtml(data = lastStatus) {
  if (backendIsStale(data, "search_memory")) return '<p class="aside-empty">' + esc(STALE_BACKEND) + "</p>";
  const memory = data.search_memory;
  if (!memory) return '<p class="aside-empty">暂时读不到查重记录。</p>';
  const input = $("cfg_seen_ids_max");
  const typed = Number(input?.value);
  const cap = input && input.checkValidity() && typed >= 100 ? typed : memory.cap;
  const empty = !(memory.tag_seen || memory.tag_pools || memory.artist_pools || memory.artist_seen);
  return '<div class="meter-pair">' +
    seenMeter("标签搜索", memory.tag_seen, cap, memory.tag_pools ? memory.tag_pools + " 个标签共用" : "还没有记录") +
    seenMeter("画师搜索", memory.artist_seen_max, cap, memory.artist_pools
      ? memory.artist_pools + " 位画师各一份，此为最多的一位" : "还没有记录") +
    '</div><p class="source-note">记满后丢掉最旧的，「换一批」可能再遇到看过的作品；清空不影响订阅推送。</p>' +
    '<div class="seen-actions"><button type="button" class="btn quiet" id="seenClearBtn" aria-haspopup="dialog"' + (empty ? " disabled" : "") +
    '>清空查重记录</button><span class="notice" id="seenNotice" role="status"></span></div>';
}

function refreshSeenMemory(data = lastStatus) {
  const box = $("seenMemory");
  if (!box) return;
  box.innerHTML = '<div class="seen-head"><p class="kicker aside-kicker">— 查重记录用量</p></div>' + seenMemoryHtml(data);
  const actions = box.querySelector(".seen-actions");
  if (actions) box.querySelector(".seen-head").append(actions);
}

async function clearSeenMemory() {
  const confirm = $("seenClearConfirm");
  confirm.disabled = true;
  try {
    const result = await call("/search/seen/clear", { method: "POST", body: "{}" });
    $("seenClearDialog").close();
    Object.assign(lastStatus, result.data || {});
    refreshSeenMemory();
    $("seenNotice").className = "notice ok";
    $("seenNotice").textContent = result.message || "已清空查重记录。";
  } catch (error) {
    $("seenClearError").textContent = friendlyError(error);
  } finally {
    confirm.disabled = false;
  }
}

/* 借阅：在借登记 */
function renderReadingAside(data = lastStatus) {
  const aside = $("aside_reading");
  if (!aside) return;
  const reading = data.reading_list || [];
  const pending = data.pending_list || [];
  const count = reading.length + pending.length;
  let html = asideHead("借阅登记", "在借", ' <span class="aside-count">' + count + "</span>") +
    '<p class="notice" id="loanNotice" role="status"></p><div class="search-panel loan-panel">';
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
  html += "</div>";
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

const PUSH_TABS = [["check", "巡查"], ["log", "最近通告"], ["fail", "异常订阅"]];
let pushTab = "check";
let polling = false;
const testPush = { session: "", busy: false, message: "", ok: true };

function renderPushAside(data = lastStatus, { progressOnly = false } = {}) {
  const aside = $("aside_subscriptions");
  if (!aside) return;
  const focused = aside.contains(document.activeElement) ? document.activeElement.id : "";
  const scroll = $("pushTab_panel")?.scrollTop || 0;
  const check = data.subscription_check || {};
  const busy = !!(check.running || check.queued);
  const fails = Array.isArray(data.subscription_failures) ? data.subscription_failures : [];
  const tabs = PUSH_TABS.map(([id, text]) => [id, text, id === "fail" && fails.length ? ' <span class="tab-count is-bad">' + fails.length + "</span>" : ""]);
  const body = pushTab === "log" ? pushLogHtml(data) : pushTab === "fail" ? pushFailHtml(data, fails) : pushCheckHtml(data, check, busy);
  aside.innerHTML = tabsHtml(tabs, pushTab, "pushTab_", "data-push-tab", "通告附页") +
    '<div class="search-panel" id="pushTab_panel" role="tabpanel" aria-labelledby="pushTab_' + pushTab + '">' + body + "</div>";
  if (progressOnly) {
    if (focused) $(focused)?.focus({ preventScroll: true });
    $("pushTab_panel").scrollTop = scroll;
  } else {
    refreshTestPush(data);
  }
  if (busy && !polling) pollCheck(1);
}

function selectPushTab(id, focus = false) {
  if (!PUSH_TABS.some(([tab]) => tab === id)) return;
  pushTab = id;
  renderPushAside();
  if (focus) $("pushTab_" + id)?.focus();
}

function pushCheckHtml(data, check, busy) {
  const progress = check.progress;
  let html = '<dl class="check-grid"><div><dt>上次检查</dt><dd>' + esc(clockText(check.last_finished)) +
    '<small>' + esc(relativeText(check.last_finished)) + "</small></dd></div><div><dt>结果</dt><dd>" +
    (check.last_finished ? "检查 " + (check.checked ?? 0) + " 项 · 推送 " + (check.pushed ?? 0) + " 项" : "—") +
    (check.last_finished && check.pending ? '<small class="is-new-text">' + check.pending + " 项待推送</small>" : "") +
    "</dd></div><div><dt>下次检查</dt><dd>" + (busy ? "检查中…" : esc(clockText(check.next_at)) +
    '<small>' + esc(relativeText(check.next_at)) + "</small>") + "</dd></div></dl>";
  if (busy && progress && progress.total) {
    const pct = Math.round((Math.min(progress.done, progress.total) / progress.total) * 100);
    html += '<div class="round-progress"><div class="meter-head"><span>正在检查 <b>' + progress.done + " / " + progress.total +
      '</b></span><span class="meter-num">' + pct + '%</span></div><div class="loan-bar" role="progressbar" aria-label="本轮检查进度" aria-valuemin="0" aria-valuemax="' +
      progress.total + '" aria-valuenow="' + progress.done + '"><span style="width:' + pct + '%"></span></div><p class="meter-note">' +
      esc(progress.title || "准备中…") + "</p></div>";
  } else if (busy && check.queued) {
    html += '<p class="check-note">已排队，马上开始。</p>';
  }
  if (backendIsStale(data, "subscription_failures")) html += '<p class="check-note">' + esc(STALE_BACKEND) + "</p>";
  if (check.error) html += '<p class="notice error">上次检查出错：' + esc(check.error) + "</p>";
  if (check.push_enabled === false) {
    html += '<p class="check-note">自动推送已关闭。点「立即检查」会把查到的更新发送到对应的聊天会话。</p>';
  } else if (check.quiet_now) {
    html += '<p class="check-note">现在是免打扰时段（' + esc(check.quiet_hours) + "），查到的更新到 " + esc(clockText(check.quiet_end)) +
      " 后补发。点「立即检查」会马上推送，不受免打扰限制。</p>";
  }
  if (check.merge_push) html += '<p class="check-note quiet">合并推送已开启：同一会话的多部作品更新会合成一条消息。</p>';
  html += '<div class="check-actions"><button type="button" class="btn primary" id="checkNowBtn"' +
    (busy || check.loop_alive === false ? " disabled" : "") + ">" + (busy ? "检查中…" : "立即检查") +
    '</button><span class="notice" id="checkNotice" role="status"></span></div>';
  return html;
}

function pushLogHtml(data) {
  const log = data.push_log || [];
  if (!log.length) return '<p class="aside-empty">还没有推送记录。检查到新章节或新作品并推送后，会记在这里。</p>';
  return '<ol class="push-log">' + log.map((entry) => {
    const kind = KIND_NAMES[entry.kind] || "作品";
    const title = entry.kind === "work" ? "《" + entry.title + "》" : kind + "「" + entry.title + "」";
    const unit = entry.kind === "work" ? " 章" : " 部";
    const items = (entry.items || []).join("、") + (entry.count > (entry.items || []).length ? " 等" : "");
    return '<li><div class="loan-head">' + sessionTag(entry.session) + '<time class="loan-time">' +
      esc(clockText(entry.at)) + '</time></div><div class="push-title">' + esc(title) + " 新增 " + (entry.count ?? 0) +
      unit + '</div><div class="loan-meta">' + esc(items) + "</div></li>";
  }).join("") + "</ol>";
}

function pushFailHtml(data, fails) {
  if (backendIsStale(data, "subscription_failures")) return '<p class="aside-empty">' + esc(STALE_BACKEND) + "</p>";
  if (!fails.length) return '<p class="aside-empty">最近没有检查、推送或保存订阅状态的异常。</p>';
  return '<p class="source-note fail-lede">异常处理成功后会自动移出这里。</p><ol class="push-log">' + fails.map((f) => {
    const kind = KIND_NAMES[f.kind] || "作品";
    const title = f.kind === "work" ? "《" + f.title + "》" : kind + "「" + f.title + "」";
    const stage = { push: "推送失败", checkpoint: "已发送 · 待保存" }[f.stage] || "检查失败";
    const since = f.count > 1 ? "从 " + clockText(f.since) + " 起 · 连续 " + f.count + " 次" : clockText(f.last_at);
    return '<li><div class="loan-head">' + sessionTag(f.session) + '<time class="loan-time">' + esc(since) + '</time></div><div class="push-title"><span class="tag is-new">' +
      stage + "</span> " + esc(title) + '</div><div class="loan-meta">' + esc(f.source || "") + '</div><div class="loan-meta search-error">' + esc(f.error) +
      (f.stage === "push" ? "。可以到左边用「测试推送」确认机器人能否在这个会话发消息。" : "") + "</div></li>";
  }).join("") + "</ol>";
}

function subscribedSessions(data = lastStatus) {
  const seen = new Map();
  for (const key of ["subscriptions", "artist_subscriptions", "tag_subscriptions"]) {
    for (const group of data[key] || []) {
      if (group.session && !seen.has(group.session)) seen.set(group.session, 0);
      if (group.session) seen.set(group.session, seen.get(group.session) + (group.items || []).length);
    }
  }
  return [...seen.entries()];
}

function refreshTestPush(data = lastStatus) {
  const box = $("testPushBox");
  if (!box) return;
  const sessions = subscribedSessions(data);
  if (!sessions.some(([session]) => session === testPush.session)) testPush.session = sessions[0]?.[0] || "";
  let html = '<div class="seen-head"><p class="kicker aside-kicker">— 测试推送</p></div>';
  if (backendIsStale(data, "subscription_failures")) {
    box.innerHTML = html + '<p class="source-note">' + esc(STALE_BACKEND) + "</p>";
    return;
  }
  if (!sessions.length) {
    box.innerHTML = html + '<p class="source-note">还没有订阅。有会话订阅后，可以在这里给它发一条测试通告。</p>';
    return;
  }
  html += '<div class="try-form test-push-form"><select class="control" id="testPushSession" aria-label="测试推送的会话">' + sessions.map(([session, count]) => {
    const info = describeSession(session);
    return '<option value="' + esc(session) + '"' + (session === testPush.session ? " selected" : "") + ">" + esc(info.label + " · " + count + " 项订阅") + "</option>";
  }).join("") + '</select><button type="button" class="btn" id="testPushBtn"' + (testPush.busy ? " disabled" : "") + ">" +
    (testPush.busy ? "发送中…" : "发送测试通告") + "</button></div>" +
    (testPush.message ? '<p class="notice ' + (testPush.ok ? "ok" : "error") + '">' + esc(testPush.message) + "</p>"
      : '<p class="source-note">给选中的会话发一条文字消息，确认机器人能在那里推送。不影响订阅记录。</p>');
  box.innerHTML = html;
}

async function sendTestPush() {
  testPush.session = $("testPushSession")?.value || testPush.session;
  Object.assign(testPush, { busy: true, message: "" });
  refreshTestPush();
  try {
    const result = await call("/subscriptions/test-push", { method: "POST", body: JSON.stringify({ session: testPush.session }) });
    Object.assign(testPush, { ok: true, message: result.message || "已发送。" });
  } catch (error) {
    Object.assign(testPush, { ok: false, message: friendlyError(error) });
  } finally {
    testPush.busy = false;
    refreshTestPush();
    $("testPushBtn")?.focus();
  }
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
  polling = true;
  checkPoll = setTimeout(async () => {
    try {
      let response;
      try {
        response = await call("/subscriptions/status");
      } catch (error) {
        if (!isMissingRouteError(error)) throw error;
        response = await call("/status");
      }
      const { subscription_check, subscription_failures, push_log } = response.data || {};
      Object.assign(lastStatus, { subscription_check, subscription_failures, push_log });
      if (!$("aside_subscriptions")?.closest("[hidden]")) {
        renderPushAside(lastStatus, { progressOnly: true });
      }
    } catch (error) {
      const notice = $("checkNotice");
      if (notice) {
        notice.className = "notice error";
        notice.textContent = friendlyError(error);
      }
    }
    const check = lastStatus.subscription_check || {};
    // 后台一轮可能要好几分钟（例如源站超时），最多跟 15 分钟。
    if ((check.running || check.queued) && round < 300) pollCheck(round + 1);
    else polling = false;
  }, round ? 3000 : 1500);
}

function renderAsides(data) {
  if (data) lastStatus = data;
  renderConnAside();
  renderSearchAside();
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
    } else if (target.dataset.sourceId) {
      pickSource(target);
    } else if (target.dataset.pushTab) {
      selectPushTab(target.dataset.pushTab);
    } else if (target.id === "testPushBtn") {
      sendTestPush();
    } else if (target.dataset.connTab) {
      selectConnTab(target.dataset.connTab);
    } else if (target.id === "connTestBtn") {
      runConnTest();
    } else if (target.id === "serverRefresh") {
      loadServerInfo(true);
    } else if (target.id === "cacheRefresh") {
      cacheInfo.message = "";
      loadCacheStats();
    } else if (target.dataset.cacheKind) {
      openCacheClear(target.dataset.cacheKind);
    } else if (target.dataset.searchTab) {
      selectSearchTab(target.dataset.searchTab);
    } else if (target.id === "pluginImport") {
      $("pluginFile")?.click();
    } else if (target.id === "pluginUrlToggle") {
      pluginUi.urlOpen = !pluginUi.urlOpen;
      renderSearchAside();
      if (pluginUi.urlOpen) $("pluginUrl")?.focus();
    } else if (target.id === "pluginUrlImport") {
      importPluginUrl();
    } else if (target.id === "pluginReload") {
      pluginAction("/plugins/reload", {}, "正在重新读取…");
    } else if (target.dataset.pluginToggle) {
      pluginAction("/plugins/toggle", { file: target.dataset.pluginToggle, enabled: target.dataset.enabled === "1" }, "正在切换…");
    } else if (target.id === "tryBtn") {
      runTrial();
    } else if (target.id === "tryCardOpen") {
      $("previewLightboxImg").src = trial.card_image;
      $("previewLightbox").showModal();
    } else if (target.id === "searchLogClear") {
      clearSearchLog(target);
    } else if (target.id === "seenClearBtn") {
      $("seenClearError").textContent = "";
      $("seenClearDialog").showModal();
    } else if (target.id === "cardPreviewOpen") {
      openPreviewLightbox();
    }
  });
  $("configFields").addEventListener("pointermove", (event) => {
    const wrap = event.target.closest?.(".spark-wrap");
    if (wrap) showSparkPoint(wrap, sparkIndexAt(wrap, event.clientX));
  });
  $("configFields").addEventListener("pointerout", (event) => {
    const wrap = event.target.closest?.(".spark-wrap");
    if (wrap && !wrap.contains(event.relatedTarget) && document.activeElement !== wrap) hideSparkPoint(wrap);
  });
  $("configFields").addEventListener("keydown", (event) => {
    const wrap = event.target.closest?.(".spark-wrap");
    if (!wrap || !["ArrowLeft", "ArrowRight", "Home", "End", "Escape"].includes(event.key)) return;
    event.preventDefault();
    const last = sparkState.samples.length - 1;
    if (event.key === "Escape") return hideSparkPoint(wrap);
    const current = sparkState.index < 0 ? last : sparkState.index;
    const next = event.key === "Home" ? 0 : event.key === "End" ? last
      : current + (sparkState.index < 0 ? 0 : event.key === "ArrowLeft" ? -1 : 1);
    showSparkPoint(wrap, Math.max(0, Math.min(last, next)));
  });
  $("configFields").addEventListener("focusout", (event) => {
    const wrap = event.target.closest?.(".spark-wrap");
    if (wrap && !wrap.matches(":hover")) hideSparkPoint(wrap);
  });
  $("previewLightbox").addEventListener("click", () => $("previewLightbox").close());
  $("seenClearCancel").addEventListener("click", () => $("seenClearDialog").close());
  $("cacheClearCancel").addEventListener("click", () => $("cacheClearDialog").close());
  $("cacheClearConfirm").addEventListener("click", clearCache);
  $("configFields").addEventListener("keydown", (event) => {
    if (event.target.id === "tryKeyword" && event.key === "Enter") {
      event.preventDefault();
      runTrial();
    } else if (event.target.id === "pluginUrl" && event.key === "Enter") {
      event.preventDefault();
      importPluginUrl();
    } else if (event.target.id === "pluginUrl" && event.key === "Escape") {
      pluginUi.urlOpen = false;
      renderSearchAside();
      $("pluginUrlToggle")?.focus();
    } else if (event.target.dataset?.pushTab && ["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) {
      event.preventDefault();
      const ids = PUSH_TABS.map(([id]) => id);
      const at = ids.indexOf(event.target.dataset.pushTab);
      const next = event.key === "Home" ? 0 : event.key === "End" ? ids.length - 1
        : (at + (event.key === "ArrowRight" ? 1 : -1) + ids.length) % ids.length;
      selectPushTab(ids[next], true);
    } else if (event.target.dataset?.connTab && ["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) {
      event.preventDefault();
      const ids = CONN_TABS.map(([id]) => id);
      const at = ids.indexOf(event.target.dataset.connTab);
      const next = event.key === "Home" ? 0 : event.key === "End" ? ids.length - 1
        : (at + (event.key === "ArrowRight" ? 1 : -1) + ids.length) % ids.length;
      selectConnTab(ids[next], true);
    } else if (event.target.dataset?.searchTab && ["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) {
      event.preventDefault();
      const ids = SEARCH_TABS.map(([id]) => id);
      const at = ids.indexOf(event.target.dataset.searchTab);
      const next = event.key === "Home" ? 0 : event.key === "End" ? ids.length - 1
        : (at + (event.key === "ArrowRight" ? 1 : -1) + ids.length) % ids.length;
      selectSearchTab(ids[next], true);
    }
  });
  $("seenClearConfirm").addEventListener("click", clearSeenMemory);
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
  if (event.target.id === "cfg_default_source") syncSourceRows();
  if (/^cfg_(suwayomi_|request_timeout)/.test(event.target.id) && connTab === "check") {
    const scope = document.querySelector("#aside_connection .check-scope");
    if (scope) scope.innerHTML = connectionEdited() ? "将用左边<b>未保存</b>的设置测试，测试不会保存" : "将用当前保存的设置测试";
  }
  if (event.target.id === "testPushSession") {
    testPush.session = event.target.value;
    testPush.message = "";
    return;
  }
  if (["tryKeyword", "trySource", "tryCard"].includes(event.target.id)) {
    trial.keyword = $("tryKeyword")?.value ?? trial.keyword;
    trial.source = $("trySource")?.value ?? trial.source;
    trial.card = !!$("tryCard")?.checked;
    return;
  }
  if (event.target.id === "cfg_seen_ids_max") refreshSeenMemory();
  showNotice("");
  updateActions();
});
$("configForm").addEventListener("change", (event) => {
  if (event.target.id === "pluginFile") {
    importPluginFile(event.target);
    return;
  }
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
