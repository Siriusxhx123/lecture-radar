"use strict";

let lectureDetailOpening = 0;

const $ = (id) => document.getElementById(id);
const state = { events: [], sources: [], topics: {}, services: null, activeEvent: null, discoveryPreview: true,
  library: { scope: "all", dragging: [], moving: false, lastRemoved: [] } };

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function link(text, url) {
  let target;
  try { target = new URL(url); }
  catch { return document.createTextNode(text); }
  if (target.protocol !== "https:") return document.createTextNode(text);
  const node = element("a", text);
  node.href = target.href;
  node.target = "_blank";
  node.rel = "noopener noreferrer";
  return node;
}

async function call(path, options = {}) {
  const reply = await fetch(path, options);
  const body = await reply.json().catch(() => ({}));
  if (!reply.ok) throw new Error(body.error || `请求失败（${reply.status}）`);
  return body;
}

function showNotice(message, isError = false) {
  const box = $("notification");
  box.textContent = message;
  box.classList.toggle("error", isError);
  box.hidden = !message;
}

async function action(button, pending, work) {
  const original = button.textContent;
  button.disabled = true;
  button.textContent = pending;
  try {
    await work();
  } catch (error) {
    showNotice(error.message, true);
  } finally {
    button.disabled = false;
    button.textContent = original;
  }
}

function setSource(data) {
  state.events = data.events;
  const publicSources = data.sources.filter((source) => source.url);
  const checked = publicSources.filter((source) => source.connected).length;
  $("source-status").textContent = `已连接 ${checked}/${publicSources.length} 个官网`;
  const sourceList = $("source-list");
  sourceList.replaceChildren();
  for (const source of publicSources) {
    const entry = element("li");
    const date = source.fetched_at?.replace("T", " ").slice(0, 16);
    const details = source.connected ? `${source.count} 条 · ${date || "已有本地快照"}` : "待接入";
    entry.append(link(sourceName(source), source.url), element("small", details, "muted"));
    if (source.warnings?.length) entry.append(element("small", `${source.warnings.length} 项待重试`, "muted"));
    sourceList.append(entry);
  }
  renderSources(data.sources);
  renderLectures();
  renderComparison();
  if (state.discoveryPreview) {
    renderDiscoveryPreview();
    return;
  }
  const active = new Map(state.events.map((event) => [event.id, event]));
  for (const card of $("discovery-results").querySelectorAll("[data-event-id]")) {
    const event = active.get(card.dataset.eventId);
    if (event) {
      renderLectureOverview(card.querySelector(".lecture-overview"), event);
      card.querySelector("button")?.setAttribute("aria-label", `打开讲座 ${displayedTitle(event)}`);
    }
  }
}

function sourceName(source) {
  return `${source.school} · ${source.department}`;
}

function renderSources(sources) {
  const filter = $("lecture-source");
  const previouslyFiltered = filter.value;
  const formSources = $("discovery-sources");
  const checked = new Set(Array.from(formSources.querySelectorAll("input:checked"), (input) => input.value));
  const known = new Set(state.sources.map((source) => source.id));
  state.sources = sources;
  filter.replaceChildren(new Option("全部收录来源", ""));
  formSources.replaceChildren();
  for (const source of sources) {
    const status = source.connected ? `${source.count} 条` : "待接入";
    filter.add(new Option(`${sourceName(source)}（${status}）`, source.id));
    const entry = element("label", null, "source-choice");
    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.name = "sources";
    checkbox.value = source.id;
    checkbox.checked = known.has(source.id) ? checked.has(source.id) : source.connected;
    const label = element("span", sourceName(source));
    label.append(element("small", status, "muted"));
    entry.append(checkbox, label);
    formSources.append(entry);
  }
  filter.value = known.has(previouslyFiltered) && sources.some((source) => source.id === previouslyFiltered)
    ? previouslyFiltered : "";
  updateFilterCaptions();
}

function updateFilterCaptions() {
  const choices = $("discovery-sources").querySelectorAll("input");
  const count = [...choices].filter(input => input.checked).length;
  $("sources-caption").textContent = count && count === choices.length ? "全部来源" : `来源（${count}）`;
}

function renderTopics() {
  const disciplines = $("discovery-discipline");
  disciplines.replaceChildren(new Option("不限学科", ""));
  for (const name of Object.keys(state.topics)) disciplines.add(new Option(name, name));
  renderDirections();
}

function renderDirections() {
  const directions = $("discovery-topic");
  const allowed = state.topics[$("discovery-discipline").value] || [];
  directions.replaceChildren(new Option("不限方向", ""));
  for (const name of allowed) directions.add(new Option(name, name));
  directions.disabled = !allowed.length;
  updateFilterCaptions();
}

function renderProfile(profile, updateFields = true) {
  state.profile = profile;
  if (updateFields) $("direction").value = profile.direction;
  if (updateFields) $("terms").value = profile.terms;
  $("profile-description").textContent = profile.direction || "填写研究方向";
  const terms = profile.terms.split(/[,，、;；\n]/).map(term => term.trim()).filter(Boolean);
  comparison.terms = terms.slice(0, 15);
  $("profile-keywords").replaceChildren(...terms.slice(0, 3).map(term => element("span", term)));
  renderResearchPreferences(profile.preferences || []);
}

function renderServices(services) {
  state.services = services;
  document.body.classList.toggle("hosted", services.hosted === true);
  const campus = services.sustech_sync;
  const campusStatus = !services.sustech_configured
    ? "在本机 .env 配置南科大邮箱地址和客户端专用密码后，程序运行期间会每 15 分钟查收。"
    : campus.error || (campus.last_sync
      ? `南科大邮箱上次同步 ${campus.last_sync.slice(0, 16).replace("T", " ")} · 新增 ${campus.added} 封`
      : "南科大邮箱已配置，等待首次同步。");
  $("campus-mail-status").textContent = campusStatus;
  $("discover-ai").disabled = !services.model_configured;
  $("discover-model").textContent = services.model_configured
    ? `AI 推荐由 ${services.model} 完成` : "配置 API Key 后可用 AI 推荐";
}

function displayedTitle(event) {
  return event.topic_title || event.display_title || event.title;
}

function renderLectureTitle(node, title) {
  node.replaceChildren(...(title || "").split(/(\d+)/).map((part, index) =>
    index % 2 ? element("span", part, "title-number") : document.createTextNode(part)));
  return node;
}

function renderKeywords(container, keywords) {
  container.replaceChildren();
  if (!keywords?.length) return;
  const list = element("ul", null, "keyword-list");
  list.setAttribute("aria-label", "讲座关键词");
  list.append(...keywords.map((keyword) => element("li", keyword)));
  container.append(list);
}

function lectureSearchText(event) {
  return [event.title, event.topic_title, event.display_title, event.speaker, event.location, ...(event.keywords || [])]
    .filter(Boolean).join(" ").toLowerCase();
}

function renderLectureOverview(overview, event) {
  renderLectureTitle(overview.querySelector(".lecture-title"), displayedTitle(event));
  const metadata = overview.querySelector(".lecture-meta");
  metadata.replaceChildren();
  const iso = event.starts_at;
  for (const value of [event.speaker, iso?.length > 10 ? iso.slice(11, 16) : null, event.location, event.host_school || event.school]) {
    if (value) metadata.append(element("span", value));
  }
  renderKeywords(overview.querySelector(".lecture-keywords"), event.keywords);
}

function lectureDate(event) {
  const iso = event.starts_at?.slice(0, 10);
  const day = iso ? new Date(`${iso}T00:00:00Z`) : null;
  if (!day || Number.isNaN(day.getTime())) {
    return element("div", isWeChatNotice(event) ? "公众号来源" : "日期未收录", "lecture-date lecture-date-pending");
  }
  const date = element("time", null, "lecture-date");
  date.dateTime = iso;
  const weekday = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"][day.getUTCDay()];
  date.setAttribute("aria-label", `${iso} ${weekday}`);
  date.append(element("span", `${day.getUTCMonth() + 1}月`, "date-month"),
    element("strong", String(day.getUTCDate()).padStart(2, "0")),
    element("span", `${day.getUTCFullYear()} · ${weekday}`, "lecture-date-caption"));
  return date;
}

function bindLectureOpen(card, button, open) {
  let dragged = false;
  card.classList.add("lecture-clickable");
  card.addEventListener("pointerdown", () => { dragged = false; });
  card.addEventListener("dragstart", () => { dragged = true; });
  card.addEventListener("click", (event) => {
    if (dragged || event.defaultPrevented || event.target.closest("button, input, label, a, summary, details")) return;
    const selection = window.getSelection();
    if (selection?.type === "Range" && card.contains(selection.anchorNode)) return;
    open();
  });
  button.addEventListener("click", open);
}

function lectureCard(event, reason = "", selectionName = "") {
  const row = element("article", null, "lecture-card");
  row.dataset.eventId = event.id;
  const actions = element("div", null, "lecture-actions");
  if (selectionName) {
    const selection = element("label", null, "lecture-selection");
    const checkbox = element("input");
    checkbox.type = "checkbox";
    checkbox.name = selectionName;
    checkbox.value = event.id;
    checkbox.setAttribute("aria-label", `选择 ${displayedTitle(event)}`);
    selection.append(checkbox);
    actions.append(selection);
  }
  const body = element("div", null, "lecture-overview");
  body.append(element("h2", null, "lecture-title"), element("div", null, "lecture-meta"),
    element("div", null, "lecture-keywords"));
  renderLectureOverview(body, event);
  if (reason) body.append(element("p", reason, "recommendation-reason"));
  const button = element("button", "打开讲座", "button secondary");
  button.type = "button";
  button.setAttribute("aria-label", `打开讲座 ${displayedTitle(event)}`);
  bindLectureOpen(row, button, () => openLecture(state.events.find((current) => current.id === event.id) || event));
  actions.append(button);
  if (!selectionName) {
    row.draggable = true;
    actions.append(compareToggle(event));
  }
  row.append(lectureDate(event), body, actions);
  return row;
}

function libraryScope(event, now, today) {
  const start = event.starts_at;
  if (!start || !/^\d{4}-\d{2}-\d{2}/.test(start)) return isWeChatNotice(event) ? "wechat" : "undated";
  const timestamp = start.length > 10 ? Date.parse(start) : NaN;
  const isUpcoming = Number.isFinite(timestamp) ? timestamp >= now.getTime() : start.slice(0, 10) >= today;
  return isUpcoming ? "upcoming" : "past";
}

function renderDiscoveryPreview() {
  const now = new Date();
  const today = new Date(now.getTime() + 8 * 3600000).toISOString().slice(0, 10);
  const dated = state.events.filter(event => event.starts_at)
    .sort((a, b) => a.starts_at.localeCompare(b.starts_at));
  const upcoming = dated.filter(event => libraryScope(event, now, today) === "upcoming");
  const preview = upcoming.length ? upcoming : dated.reverse();
  $("discovery-heading").textContent = upcoming.length ? "即将举办" : dated.length ? "近期往期讲座" : "讲座列表";
  const list = $("discovery-results");
  list.replaceChildren(...preview.slice(0, 6).map(event => lectureCard(event)));
  if (!preview.length) list.append(element("p", "暂无已收录日期的讲座，可浏览讲座库查看全部通知。", "muted"));
}

function libraryRow(event, checked, source, wechat) {
  const row = element("article", null, "library-row");
  row.dataset.eventId = event.id;
  row.draggable = true;
  row.setAttribute("role", "listitem");
  row.classList.toggle("is-selected", checked);
  const grip = element("span", "⠿", "library-grip");
  grip.setAttribute("aria-hidden", "true");
  const checkbox = element("input");
  checkbox.type = "checkbox";
  checkbox.value = event.id;
  checkbox.checked = checked;
  checkbox.setAttribute("aria-label", `选择 ${displayedTitle(event)}`);
  const overview = element("div", null, "library-item-overview");
  overview.append(renderLectureTitle(element(wechat ? "h3" : "h2", null, "library-row-title"), displayedTitle(event)));
  const meta = element("div", null, "lecture-meta");
  for (const value of [event.speaker, event.location]) if (value) meta.append(element("span", value));
  const tags = element("div");
  renderKeywords(tags, event.keywords);
  overview.append(meta, tags);

  const start = event.starts_at;
  const date = element("div", null, "library-event-date");
  const value = wechat ? event.published_on : start;
  if (value) {
    const time = element("time", value.slice(0, 10).replaceAll("-", "."));
    time.dateTime = value;
    if (wechat) date.append(element("small", "公告发布", "library-publication-label"));
    date.append(time);
    if (!wechat && value.length > 10) date.append(element("small", value.slice(11, 16)));
  } else {
    date.append(element("small", wechat ? "请见原公告" : "日期未收录"));
  }
  const origin = element("div", source?.school || event.school, "library-source-label");
  if (source?.department) origin.append(element("small", source.department));
  if (wechat) {
    const original = link("公众号原文", event.source_url);
    original.classList.add("library-wechat-link");
    original.setAttribute("aria-label", `打开公众号原文 ${displayedTitle(event)}`);
    origin.append(original);
  }
  const button = element("button", "查看", "button secondary library-open");
  button.type = "button";
  button.setAttribute("aria-label", `打开讲座 ${displayedTitle(event)}`);
  bindLectureOpen(row, button, () => openLecture(event));
  const actions = element("div", null, "library-row-actions");
  actions.append(button, compareToggle(event));
  row.append(grip, checkbox, overview, date, origin, actions);
  return row;
}

function selectedLibraryIds() {
  return Array.from($("lecture-list").querySelectorAll("input:checked"), (box) => box.value);
}

function renderLectures() {
  const search = $("filter").value.trim().toLowerCase();
  const source = $("lecture-source").value;
  const now = new Date();
  const today = new Date(now.getTime() + 8 * 3600000).toISOString().slice(0, 10);
  const entries = state.events.map((event) => ({ event, scope: libraryScope(event, now, today) }));
  for (const button of document.querySelectorAll("[data-library-scope]")) {
    const scope = button.dataset.libraryScope;
    button.setAttribute("aria-pressed", String(scope === state.library.scope));
    button.querySelector("strong").textContent = String(scope === "all" ? entries.length : entries.filter((row) => row.scope === scope).length);
  }
  const checked = new Set(selectedLibraryIds());
  const rows = entries.filter(({ event, scope }) => (state.library.scope === "all" || state.library.scope === scope)
    && (!source || event.source_id === source) && lectureSearchText(event).includes(search));
  const ascending = $("sort").value === "older";
  rows.sort((left, right) => {
    if ($("sort").value === "relevance" && state.library.ranks) {
      const rank = id => state.library.ranks.get(id) ?? Number.MAX_SAFE_INTEGER;
      const diff = rank(left.event.id) - rank(right.event.id);
      if (diff) return diff;
    }
    const a = left.scope === "wechat" ? left.event.published_on : left.event.starts_at;
    const b = right.scope === "wechat" ? right.event.published_on : right.event.starts_at;
    if (a && b) return ascending ? a.localeCompare(b) : b.localeCompare(a);
    return Number(Boolean(b)) - Number(Boolean(a));
  });
  const scope = state.library.scope;
  $("library-date-column").textContent = { all: "日期", wechat: "公告日期" }[scope] || "举办时间";
  $("lecture-count").textContent = `显示 ${rows.length} 场 · 全库 ${entries.length} 场`;
  const list = $("lecture-list");
  const sources = new Map(state.sources.map((item) => [item.id, item]));
  const lectureRows = [];
  const wechatRows = [];
  for (const { event, scope } of rows) {
    const wechat = scope === "wechat";
    const row = libraryRow(event, checked.has(event.id), sources.get(event.source_id), wechat);
    (wechat ? wechatRows : lectureRows).push(row);
  }
  list.replaceChildren(...lectureRows);
  if (wechatRows.length) {
    const section = element("section", null, "library-wechat-section");
    section.setAttribute("role", "group");
    section.setAttribute("aria-labelledby", "library-wechat-title");
    const heading = element("div", null, "library-wechat-heading");
    const title = element("h2", "公众号来源");
    title.id = "library-wechat-title";
    heading.append(title, element("p", "本站暂未读取到举办时间，请打开公众号原文查看讲座安排。", "muted"));
    section.append(heading, ...wechatRows);
    list.append(section);
  }
  updateLibrarySelection();
  if (!rows.length) {
    const selected = state.sources.find((entry) => entry.id === source);
    const message = selected && !selected.connected
      ? "该公开来源待接入。可先打开官网查阅。" : "没有找到讲座。可清除搜索或刷新官网数据。";
    const notice = element("p", message, "muted library-empty");
    if (selected && !selected.connected && selected.url) notice.append(" ", link("查看官网", selected.url));
    list.append(notice);
  }
}

function updateSelection(listId, selectAllId, actionId) {
  const items = [...$(listId).querySelectorAll('input[type="checkbox"]')];
  const count = items.filter((item) => item.checked).length;
  const selectAll = $(selectAllId);
  selectAll.disabled = !items.length;
  selectAll.checked = items.length > 0 && count === items.length;
  selectAll.indeterminate = count > 0 && count < items.length;
  if (actionId) $(actionId).disabled = count === 0;
  return count;
}

function updateLibrarySelection() {
  const count = updateSelection("lecture-list", "select-lectures");
  for (const row of $("lecture-list").querySelectorAll(".library-row")) {
    row.classList.toggle("is-selected", row.querySelector("input").checked);
  }
  const moving = state.library.moving;
  $("trash-selected").disabled = moving;
  $("library-trash-label").textContent = moving ? "正在处理" : (count ? `移到回收站 · ${count}` : "回收站");
  $("trash-selected").setAttribute("aria-label", count ? `将 ${count} 场选中讲座移到回收站` : "打开回收站");
  $("library-undo").disabled = moving;
}

function clearLibraryDrag() {
  state.library.dragging = [];
  clearCompareDrag();
  $("trash-selected").classList.remove("is-drop-target", "is-over");
  for (const row of $("lecture-list").querySelectorAll(".is-dragging")) row.classList.remove("is-dragging");
}

async function changeLibraryTrash(operation, ids) {
  if (!ids.length || state.library.moving) return;
  state.library.moving = true;
  $("library-trash-message").hidden = true;
  updateLibrarySelection();
  try {
    const result = await moveLectures(operation, ids);
    state.library.lastRemoved = operation === "trash" && result.changed === ids.length ? [...ids] : [];
    $("library-trash-status").textContent = operation === "trash"
      ? `已移入 ${result.changed} 场讲座` : `已恢复 ${result.changed} 场讲座`;
  } catch (error) {
    $("library-trash-status").textContent = error.message;
  } finally {
    state.library.moving = false;
    $("library-trash-message").hidden = false;
    $("library-undo").hidden = !state.library.lastRemoved.length;
    updateLibrarySelection();
  }
}

function bindLibrary() {
  const list = $("lecture-list");
  const bin = $("trash-selected");
  list.addEventListener("change", updateLibrarySelection);
  $("select-lectures").addEventListener("change", (event) => {
    for (const input of list.querySelectorAll('input[type="checkbox"]')) input.checked = event.target.checked;
    updateLibrarySelection();
  });
  for (const button of document.querySelectorAll("[data-library-scope]")) {
    button.addEventListener("click", () => {
      state.library.scope = button.dataset.libraryScope;
      renderLectures();
    });
  }
  list.addEventListener("dragstart", (event) => {
    const row = event.target.closest(".library-row");
    if (!row || !event.dataTransfer || state.library.moving || event.target.closest("button, input, a")) {
      event.preventDefault();
      return;
    }
    const id = row.dataset.eventId;
    const selected = selectedLibraryIds();
    state.library.dragging = selected.includes(id) ? selected : [id];
    event.dataTransfer.effectAllowed = "copyMove";
    event.dataTransfer.setData("text/plain", id);
    row.classList.add("is-dragging");
    bin.classList.add("is-drop-target");
    startCompareDrag(id);
  });
  list.addEventListener("dragend", clearLibraryDrag);
  bin.addEventListener("dragover", (event) => {
    if (!state.library.dragging.length || state.library.moving) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "move";
    bin.classList.add("is-over");
  });
  bin.addEventListener("dragleave", (event) => {
    if (!bin.contains(event.relatedTarget)) bin.classList.remove("is-over");
  });
  bin.addEventListener("drop", (event) => {
    if (!state.library.dragging.length) return;
    event.preventDefault();
    const ids = state.library.dragging;
    clearLibraryDrag();
    changeLibraryTrash("trash", ids);
  });
  bin.addEventListener("click", () => {
    const ids = selectedLibraryIds();
    if (ids.length) changeLibraryTrash("trash", ids);
    else document.querySelector('[data-view="trash"]').click();
  });
  $("library-undo").addEventListener("click", () => changeLibraryTrash("restore", state.library.lastRemoved));
}

async function renderTrash() {
  const { events } = await call("/api/lecture-trash");
  const list = $("trash-list");
  list.replaceChildren(...events.map((event) => lectureCard(event, "", "trashed-lecture")));
  if (!events.length) list.append(element("p", "回收站为空。", "muted"));
  updateSelection("trash-list", "select-trashed", "restore-selected");
}

async function moveLectures(operation, ids) {
  const result = await call("/api/lecture-trash", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ operation, ids }),
  });
  setSource(await call("/api/lectures"));
  if (operation === "trash") {
    const removed = new Set(ids);
    for (const card of $("discovery-results").querySelectorAll("[data-event-id]")) {
      if (removed.has(card.dataset.eventId)) card.remove();
    }
    if ($("discovery-status").textContent) $("discovery-status").textContent = "讲座库已更新，可重新搜索。";
  } else {
    await renderTrash();
  }
  showNotice(operation === "trash" ? `已移动 ${result.changed} 条讲座到回收站。` : `已恢复 ${result.changed} 条讲座。`);
  return result;
}

function bindSelection(listId, selectAllId, actionId, operation) {
  const list = $(listId);
  const update = () => updateSelection(listId, selectAllId, actionId);
  list.addEventListener("change", update);
  $(selectAllId).addEventListener("change", (event) => {
    for (const input of list.querySelectorAll('input[type="checkbox"]')) input.checked = event.target.checked;
    update();
  });
  $(actionId).addEventListener("click", async (event) => {
    const ids = Array.from(list.querySelectorAll("input:checked"), (input) => input.value);
    if (!ids.length) return;
    await action(event.currentTarget, "正在处理", () => moveLectures(operation, ids));
    update();
  });
}

function renderRecommendations(result) {
  const status = $("discovery-status");
  const list = $("discovery-results");
  if (result.mode === "model") {
    const localCount = result.matches.length - result.model_match_count;
    status.textContent = `AI 推荐 ${result.model_match_count} 场 · 评估 ${result.evaluated_count} 场官网讲座`;
    if (localCount) status.append(` · 邮件匹配 ${localCount} 场`);
  } else if (result.keyword_filter) {
    status.textContent = `匹配 ${result.matches.length} 场 · 所选来源和日期范围共 ${result.eligible_count} 场`;
  } else {
    status.textContent = `所选来源和日期范围内共 ${result.matches.length} 场`;
  }
  if (result.unavailable.length) {
    const pending = state.sources.filter((source) => result.unavailable.includes(source.id));
    status.append("。待接入的来源：");
    pending.forEach((source, i) => status.append(i ? "、" : "", source.url ? link(source.school, source.url) : source.school));
  }
  list.replaceChildren(...result.matches.map(({ event, reason }) => lectureCard(event, reason)));
  if (!result.matches.length) {
    if (result.alternatives?.length) {
      const headings = {
        selected: "你可能感兴趣的讲座",
        "other-dates": "所选日期范围外的备选",
        "other-sources": "其他来源的备选",
        "other-sources-and-dates": "所选来源和日期范围外的备选",
      };
      const heading = headings[result.alternative_scope];
      list.append(element("h2", heading, "alternative-heading"));
      list.append(...result.alternatives.map(({ event, reason }) => lectureCard(event, reason)));
    } else {
      list.append(element("p", result.eligible_count ? "没有找到符合提问或方向的讲座。可调整关键词。"
        : "所选学校和日期暂无已收录讲座。可扩大时间范围，或选择「全部日期」查看往期。", "muted"));
    }
  }
}

function renderMailOverview(card, notice) {
  const title = notice.display_title || notice.subject;
  renderLectureTitle(card.querySelector(".mail-title"), title);
  card.querySelector(".mail-open").setAttribute("aria-label", `查看讲座详情 ${title}`);
  const overview = card.querySelector(".lecture-meta");
  overview.replaceChildren();
  const start = notice.schedule?.starts_at;
  if (start) {
    const date = element("time", start.slice(0, 16).replace("T", " "));
    date.dateTime = start;
    date.title = "讲座时间";
    const time = element("span");
    time.append(date);
    overview.append(time);
  }
  for (const value of [notice.lecture_info?.speaker, notice.lecture_info?.location]) {
    if (value) overview.append(element("span", value));
  }
  renderKeywords(card.querySelector(".mail-keywords"), notice.keywords?.slice(0, 3));
}

async function renderMail() {
  const sort = $("mail-sort").value;
  const notices = await call(`/api/mail?sort=${encodeURIComponent(sort)}`);
  if ($("mail-sort").value !== sort) return;
  const list = $("mail-list");
  list.replaceChildren();
  if (!notices.length) {
    list.append(element("p", "收件台暂无已导入的通知。", "muted"));
    return;
  }
  for (const notice of notices) {
    const box = element("article", null, "panel mail-entry");
    box.dataset.noticeId = notice.id;
    const overview = element("div");
    overview.append(element("h2", null, "lecture-title mail-title"), element("div", null, "lecture-meta"),
      element("div", null, "mail-keywords"));
    const button = element("button", "查看详情", "button secondary mail-open");
    button.type = "button";
    bindLectureOpen(box, button, () => {
      const event = state.events.find((row) => row.id === (notice.related_lecture || `mail-${notice.id}`));
      openLecture({...event, title: notice.subject, notice_text: notice.notice_text, mail_notice_id: notice.id, mail_notice: notice});
    });
    box.append(overview, button);
    renderMailOverview(box, notice);
    list.append(box);
  }
}

function lectureMetadata(event, notice) {
  const info = notice?.lecture_info || {};
  const title = notice?.display_title || displayedTitle(event);
  const original = notice?.subject || event.title;
  renderLectureTitle($("detail-title"), title);
  $("detail-original-title").hidden = !original || title === original;
  $("detail-original-title").textContent = original && title !== original ? `原公告标题 · ${original}` : "";
  renderKeywords($("detail-keywords"), notice?.keywords || event.keywords);
  const eventType = info.event_type || event.event_type || "";
  const defense = eventType.includes("答辩");
  const fields = [
    ["高校", info.school || (event.school !== "我的邮箱" ? event.school : "")],
    ["讲座方向", [info.discipline || event.discipline, eventType].filter(Boolean).join(" · ")],
    [defense ? "答辩人" : "讲者", info.speaker || event.speaker],
    ["时间", notice?.schedule?.evidence || notice?.schedule?.starts_at?.slice(0, 16).replace("T", " ")
      || event.time_text || event.starts_at?.slice(0, 16).replace("T", " ")],
    ["地点", info.location || event.location],
    defense ? ["导师", info.advisor || event.advisor] : ["邀请人", info.organizer || event.organizer],
  ];
  const registration = info.registration || event.registration;
  if (registration) fields.push(["报名方式", registration]);
  if (event.published_on) fields.push(["公告发布", event.published_on]);
  if (notice?.sender) fields.push(["发件人", notice.sender]);
  if (notice?.last_received_at) fields.push(["收信时间", notice.last_received_at.slice(0, 16).replace("T", " ")]);
  $("detail-meta").replaceChildren();
  for (const [label, value] of fields) {
    const cell = element("div");
    const description = element("dd", value || "待核实");
    if (label === "报名方式" && value) {
      description.replaceChildren(...value.split(/(https:\/\/[^\s，。；<>]+)/i)
        .filter(Boolean).map((part) => part.startsWith("https://") ? link("打开报名入口", part) : part));
    }
    cell.append(element("dt", label), description);
    $("detail-meta").append(cell);
  }
  $("detail-summary").textContent = info.summary || event.summary || "";
}

function isWeChatNotice(event) {
  return Boolean(event.source_url?.startsWith("https://mp.weixin.qq.com/"));
}

function renderNoticeContent(event, posters) {
  const content = $("notice-text");
  content.replaceChildren();
  if (!event.mail_notice_id && (event.notice_fields?.length || event.notice_paragraphs?.length)) {
    if (event.notice_fields?.length) {
      const fields = element("dl", null, "notice-fields");
      for (const row of event.notice_fields) fields.append(element("dt", row.label), element("dd", row.value));
      content.append(fields);
    }
    if (event.notice_paragraphs?.length) {
      const paragraphs = element("div", null, "notice-paragraphs");
      paragraphs.append(...event.notice_paragraphs.map((line) => element("p", line)));
      content.append(paragraphs);
    }
  } else {
    content.textContent = event.notice_text || (posters.length || event.push_images?.length ? "请查看下方公告海报。" : isWeChatNotice(event)
      ? "公众号暂未返回可读正文。可打开原公告并补充截图或正文。" : "正文暂未提取，可查看原公告。");
  }
}

function renderPublicPosters(event, posters) {
  const media = $("detail-media");
  const uploaded = event.push_images || [];
  if (!posters.length && !uploaded.length) return;
  media.append(element("h3", uploaded.length ? "公告海报与截图" : "公告海报"));
  if (event.poster_note && !event.poster_note.includes("二维码")) media.append(element("p", event.poster_note));
  for (const item of uploaded) {
    const figure = element("figure");
    const url = `/api/lectures/${encodeURIComponent(event.id)}/push-images/${encodeURIComponent(item.id)}`;
    const image = element("img");
    image.src = url;
    image.alt = "公众号公告截图";
    image.loading = "lazy";
    const full = element("a", "打开原图");
    full.href = url;
    full.target = "_blank";
    full.rel = "noopener noreferrer";
    figure.append(image, full);
    media.append(figure);
  }
  for (const url of posters) {
    const mediaLink = link("打开公告海报", url);
    if (mediaLink.nodeName !== "A") continue;
    const image = element("img");
    image.src = mediaLink.href;
    image.alt = "公告海报，点击打开大图";
    image.loading = "lazy";
    image.referrerPolicy = "no-referrer";
    image.addEventListener("error", () => { image.hidden = true; });
    mediaLink.prepend(image);
    media.append(mediaLink);
  }
}

function missingPosterFields(event) {
  const missing = [];
  if (!event.speaker) missing.push("讲者");
  if ((event.starts_at || "").length <= 10) missing.push("具体时间");
  if (!event.location) missing.push("地点");
  return missing;
}

function isLectureDetailOpening(opening) {
  return $("detail").open && lectureDetailOpening === opening;
}

async function loadPublicLecture(event, retry = false) {
  const opening = lectureDetailOpening;
  const status = $("poster-status");
  const button = $("poster-retry");
  status.textContent = "正在整理讲题、基本信息和关键词…";
  button.hidden = true;
  try {
    const result = await call("/api/lectures/" + encodeURIComponent(event.id) + "/lecture-info", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ retry }),
    });
    if (!isLectureDetailOpening(opening) || state.activeEvent !== event) return;
    const updated = result.event;
    if (!updated) throw new Error("这条讲座已从列表移除。");
    lectureMetadata(updated);
    state.activeEvent = updated;
    const posters = updated.poster_urls?.length ? updated.poster_urls : [updated.thumbnail_url].filter(Boolean);
    $("detail-media").replaceChildren();
    renderPublicPosters(updated, posters);
    const hasPoster = Boolean(posters.length || updated.push_images?.length);
    const missing = hasPoster ? missingPosterFields(updated) : [];
    const unread = hasPoster && updated.poster_read === false;
    status.textContent = unread ? "已整理公告文字，海报暂未识别。可打开原图或重试。" : missing.length
      ? "已检查海报，仍待核实 " + missing.join("、") + "。"
      : "讲座信息已载入。";
    button.hidden = !unread && !missing.length;
    if (!result.cached) setSource(await call("/api/lectures"));
  } catch (error) {
    if (!isLectureDetailOpening(opening) || state.activeEvent !== event) return;
    status.textContent = error.message;
    button.hidden = false;
  }
}

function renderMailImages(notice) {
  const section = $("detail-media");
  section.replaceChildren();
  const images = notice?.images || [];
  const imageUrls = notice?.image_urls || [];
  const posterNote = notice?.lecture_info?.poster_note;
  if (!images.length && !imageUrls.length && !posterNote && !notice?.media_unavailable) return;
  section.append(element("h3", "公告海报"));
  if (posterNote && !posterNote.includes("二维码")) section.append(element("p", posterNote));
  if (notice.media_unavailable) section.append(element("p", "暂时无法取回旧邮件的原件。也可重新导入原邮件补充图片。", "muted"));
  for (const item of images) {
    const figure = document.createElement("figure");
    const url = `/api/mail/${encodeURIComponent(notice.id)}/images/${encodeURIComponent(item.id)}`;
    const image = element("img");
    image.src = url;
    image.alt = "邮件内嵌海报或公告图片";
    image.loading = "lazy";
    const full = element("a", "打开大图");
    full.href = url;
    full.target = "_blank";
    full.rel = "noopener noreferrer";
    figure.append(image, full);
    section.append(figure);
  }
  if (imageUrls.length) {
    const external = document.createElement("details");
    external.append(element("summary", "邮件中的外链图片"));
    for (const [index, url] of imageUrls.entries()) external.append(link(`查看外链图片 ${index + 1}`, url), " ");
    section.append(external);
  }
  if ((notice.media_unavailable || imageUrls.length) && state.activeEvent?.mail_notice_id) {
    const button = element("button", "重新读取图片", "button secondary");
    button.type = "button";
    button.addEventListener("click", () => action(button, "正在读取", () => loadMailLecture(state.activeEvent, true)));
    section.append(button);
  }
}

async function loadMailLecture(event, retryMedia = false) {
  const opening = lectureDetailOpening;
  $("detail-status").textContent = "正在整理讲座信息和邮件图片…";
  try {
    const result = await call(`/api/mail/${encodeURIComponent(event.mail_notice_id)}/lecture-info`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ retry_media: retryMedia }),
    });
    if (!isLectureDetailOpening(opening)) return;
    if (event.mail_notice) Object.assign(event.mail_notice, result.notice);
    lectureMetadata(event, result.notice);
    $("notice-text").textContent = result.notice.notice_text || "该邮件没有可读的正文。";
    renderMailImages(result.notice);
    const entry = $("mail-list").querySelector('[data-notice-id="' + CSS.escape(result.notice.id) + '"]');
    if (entry) renderMailOverview(entry, result.notice);
    $("detail-status").textContent = result.analysis_error || (result.model_configured
      ? "AI 根据邮件及可用海报整理，报名信息请以原文为准。" : "时间和地点请对照邮件原文。");
    if (result.analyzed || (result.notice.schedule?.starts_at && result.notice.schedule.starts_at !== event.starts_at)) {
      setSource(await call("/api/lectures"));
    }
  } catch (error) {
    if (isLectureDetailOpening(opening)) $("detail-status").textContent = error.message;
  }
}

function openLecture(event, enrich = true) {
  lectureDetailOpening++;
  state.activeEvent = event;
  $("detail-scroll").scrollTop = 0;
  lectureMetadata(event, event.mail_notice);
  renderMailImages(event.mail_notice);
  const posters = event.poster_urls?.length ? event.poster_urls : [event.thumbnail_url].filter(Boolean);
  renderNoticeContent(event, posters);
  if (!event.mail_notice_id) renderPublicPosters(event, posters);
  $("detail-links").replaceChildren();
  if (event.source_evidence_url) {
    $("detail-links").append(link(event.szu_channel ? `查看${event.szu_channel}原文` : "查看主办方公告", event.source_evidence_url));
  }
  if (event.source_url) $("detail-links").append(link(isWeChatNotice(event) ? "查看公众号原公告" : "查看官网原文", event.source_url));
  $("push-source").hidden = Boolean(event.mail_notice_id || event.trashed_at || !isWeChatNotice(event));
  $("push-text").value = event.pasted_text || "";
  $("push-images").value = "";
  $("push-status").textContent = "";
  $("detail-status").textContent = state.services?.model_configured
    ? event.info_basis || "" : "配置模型后可生成中文准备卡。现在可以查找相关论文。";
  $("detail-status").classList.remove("error");
  $("preparation-status").textContent = event.mail_notice_id && !event.trashed_at
    ? "生成准备卡时，DeepSeek 会读取这封邮件的正文和可用海报。" : "";
  $("preparation-status").classList.remove("error");
  $("detail-results").replaceChildren();
  $("prepare").disabled = false;
  $("paper-lookup").disabled = false;
  $("prepare").hidden = !(event.source_url || event.mail_notice_id) || !!event.trashed_at;
  $("paper-lookup").hidden = !event.source_url || !!event.trashed_at;
  const compareDetail = $("compare-detail");
  compareDetail.hidden = !state.events.some(current => current.id === event.id);
  compareDetail.dataset.compareId = event.id || "";
  updateCompareToggle(compareDetail);
  $("compare-detail-status").hidden = true;
  $("topic-detail").hidden = !state.events.some(current => current.id === event.id);
  topicMessage("topic-detail-status", "");
  $("trash-detail").hidden = !!event.trashed_at || !event.id;
  const hasPoster = Boolean(posters.length || event.push_images?.length);
  const posterNeedsReading = Boolean(hasPoster && !event.mail_notice_id && !event.trashed_at && missingPosterFields(event).length);
  const visionEnabled = Boolean(state.services?.model_configured && state.services?.model_vision);
  const webNeedsSummary = Boolean(event.source_url && !event.mail_notice_id && !event.trashed_at
    && !event.presentation_ready && (event.notice_text || hasPoster));
  const canSummarize = Boolean(state.services?.model_configured && (visionEnabled || !posterNeedsReading || event.notice_text));
  $("poster-recognition").hidden = !posterNeedsReading && !(webNeedsSummary && canSummarize);
  $("poster-retry").hidden = true;
  $("poster-retry").textContent = hasPoster ? "重新识别海报" : "重新整理讲座";
  $("poster-status").textContent = posterNeedsReading && !visionEnabled ? "配置支持图片识别的模型后，可读取海报里的讲者、时间和地点。" : "";
  if (event.mail_notice_id) $("detail-status").textContent = "时间和地点请对照邮件原文。";
  if (!$("detail").open) $("detail").showModal();
  if (enrich && event.mail_notice_id && !event.trashed_at) loadMailLecture(event);
  if (enrich && ((webNeedsSummary && canSummarize) || (posterNeedsReading && visionEnabled))) loadPublicLecture(event);
}

function resultsSection(title) {
  const node = element("section", null, "results-section");
  node.append(element("h3", title));
  $("detail-results").append(node);
  return node;
}

function bulletList(parent, items, ordered = false) {
  const list = element(ordered ? "ol" : "ul");
  for (const item of items) list.append(element("li", item));
  parent.append(list);
}

function renderResults(result) {
  $("detail-results").replaceChildren();
  const card = result.card;
  if (card) {
    const prep = resultsSection("会前准备卡");
    const modelInfo = result.cached ? "沿用上次生成" : "本次生成";
    const tokens = result.usage?.total_tokens;
    prep.append(element("p", `${result.model} · ${modelInfo}${Number.isFinite(tokens) ? ` · ${tokens} tokens` : ""}`, "muted"));
    for (const [label, content] of [
      ["中文讲题", card.zh_title], ["讲者背景", card.speaker_background],
      ["中文内容摘要", card.summary], ["背景知识", card.background],
      ["与研究方向的关系", card.relevance],
    ]) {
      prep.append(element("strong", label), element("p", content));
    }
    bulletList(resultsSection("准备步骤"), card.steps, true);
    bulletList(resultsSection("现场提问"), card.questions);
  }
  if (!result.lookup) return;
  const list = resultsSection("Crossref 候选论文");
  list.append(element("p", result.lookup, "muted"));
  if (!result.papers.length) {
    list.append(element("p", "暂无可列出的论文。"));
    return;
  }
  const items = element("ul");
  for (const paper of result.papers) {
    const item = element("li");
    item.append(link(paper.title, paper.url));
    const byline = [paper.authors, paper.year].filter(Boolean).join(" · ");
    if (byline) item.append(element("p", byline, "muted"));
    const reason = card?.readings.find((entry) => entry.id === paper.id)?.reason;
    if (reason) item.append(element("p", reason));
    const lecture = state.activeEvent;
    item.append(topicButton("加入课题", () => chooseTopic(lecture, {
      title: paper.title, authors: paper.authors || "", year: paper.year || "",
      url: paper.url, abstract: paper.abstract || "",
    })));
    items.append(item);
  }
  list.append(items);
}

async function prepare(generate) {
  const current = state.activeEvent;
  const opening = lectureDetailOpening;
  const noticeId = generate && current.mail_notice_id;
  const eventId = noticeId ? `mail-${noticeId}` : current.id;
  const status = $("preparation-status");
  $("paper-lookup").disabled = true;
  $("prepare").disabled = true;
  status.classList.remove("error");
  status.textContent = noticeId ? "正在根据邮件正文和可用海报生成准备卡…"
    : generate ? "正在查找论文并生成准备卡…" : "正在查询 Crossref…";
  try {
    const result = await call(`/api/prepare/${encodeURIComponent(eventId)}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ generate }),
    });
    if (!isLectureDetailOpening(opening)) return;
    status.textContent = result.material_note || "";
    renderResults(result);
  } catch (error) {
    if (!isLectureDetailOpening(opening)) return;
    status.classList.add("error");
    status.textContent = error.message;
  } finally {
    if (isLectureDetailOpening(opening)) {
      $("paper-lookup").disabled = false;
      $("prepare").disabled = false;
    }
  }
}

async function switchView(view) {
    const browse = ["discovery", "lectures", "topics"].includes(view);
    showNotice("");
    document.querySelector(".workspace").classList.toggle("discovery-workspace", view === "discovery");
    document.querySelector(".workspace").classList.toggle("library-workspace", view === "lectures");
    if (view !== "lectures") clearLibraryDrag();
    $("compare-dock").hidden = !browse;
    if (browse) comparison.lastBrowse = view;
    for (const section of document.querySelectorAll(".view")) section.hidden = section.id !== view;
    for (const button of document.querySelectorAll("[data-view]")) {
      button.setAttribute("aria-pressed", String(button.dataset.view === view));
    }
    if (view === "comparison") {
      window.scrollTo(0, 0);
      $("compare-heading").focus({ preventScroll: true });
    }
    try {
      if (view === "mail") {
        await Promise.all([
          call("/api/lectures").then(setSource),
          call("/api/status").then(renderServices),
          renderMail(),
          loadMailConnections(),
        ]);
      }
      if (view === "trash") await renderTrash();
      if (view === "topics") await showTopicWorkspace();
    } catch (error) {
      showNotice(error.message, true);
    }
}
for (const tab of document.querySelectorAll("[data-view]")) tab.addEventListener("click", () => switchView(tab.dataset.view));
$("open-library").addEventListener("click", () => document.querySelector('[data-view="lectures"]').click());

$("profile-form").addEventListener("submit", (event) => {
  event.preventDefault();
  action(event.currentTarget.querySelector("button"), "正在保存", async () => {
    const selection = await call("/api/profile", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        direction: $("direction").value, terms: $("terms").value,
      }),
    });
    renderProfile(selection);
    renderComparison();
    $("research-profile").open = false;
    $("research-profile").querySelector("summary").focus();
    renderLectures();
    showNotice("研究方向已保存。");
  });
});

function enrichmentStatus(info) {
  if (!info) return "";
  const extra = [info.failed ? `${info.failed} 条待重试` : "", info.pending ? `${info.pending} 条留待下次整理` : ""].filter(Boolean);
  return `已整理 ${info.processed} 条${extra.length ? `，${extra.join("，")}` : ""}。`;
}

const refreshLibrarySources = (event) => action(event.currentTarget, "正在采集并整理", async () => {
  const data = await call("/api/refresh", { method: "POST" });
  setSource(data);
  const failed = (data.refresh_results || []).filter((result) => !result.ok);
  const summary = `刷新完成，读取 ${data.refreshed_count} 条讲座。${enrichmentStatus(data.enrichment)}`;
  showNotice(failed.length ? `${summary} 以下来源暂未更新，已保留旧数据：${failed.map((result) => result.label).join("、")}。` : summary);
});
$("refresh").addEventListener("click", refreshLibrarySources);
$("library-refresh").addEventListener("click", refreshLibrarySources);

$("discovery-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = event.submitter || $("discover-filter");
  const useModel = button.id === "discover-ai";
  if (useModel) $("discovery-sort").value = "relevance";
  const other = $(useModel ? "discover-filter" : "discover-ai");
  const otherWasDisabled = other.disabled;
  const sources = new FormData(event.currentTarget).getAll("sources");
  state.discoveryPreview = false;
  for (const picker of document.querySelectorAll(".filter-picker[open]")) picker.open = false;
  $("discovery-heading").textContent = useModel ? "推荐讲座" : "筛选结果";
  $("discovery-status").textContent = "";
  state.discoveryResult = null;
  $("discovery-results").replaceChildren();
  showNotice("");
  other.disabled = true;
  try {
    await action(button, useModel ? "正在推荐" : "正在筛选", async () => {
      const result = await call("/api/discovery/search", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          sources, period: $("discovery-period").value,
          discipline: $("discovery-discipline").value, topic: $("discovery-topic").value,
          question: $("discovery-question").value, use_model: useModel,
        }),
      });
      state.discoveryResult = result;
      renderRecommendations(result);
      await orderDiscoveryResults({ recommend: useModel, result });
    });
  } finally {
    other.disabled = otherWasDisabled;
  }
});

$("mail-form").addEventListener("submit", (event) => {
  event.preventDefault();
  action(event.currentTarget.querySelector('[type="submit"]'), "正在导入", async () => {
    const form = new FormData();
    form.append("mail", $("mail-file").files[0]);
    const result = await call("/api/mail/import", { method: "POST", body: form });
    setSource(await call("/api/lectures"));
    await renderMail();
    $("mail-file").value = "";
    showNotice(result.ignored ? "已跳过撤回通知。" : result.added ? `已导入邮件。${enrichmentStatus(result.enrichment)}` : "此邮件已有收录。");
  });
});

function syncMail(path) {
  return call(path, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ start_date: $("mail-start").value, end_date: $("mail-end").value }),
  });
}

$("mail-sync").addEventListener("click", (event) => action(event.currentTarget, "正在同步并整理", async () => {
  const result = await syncMail("/api/mail/sync");
  setSource(await call("/api/lectures"));
  await renderMail();
  showNotice(`识别到 ${result.matched} 封通知，新导入 ${result.added} 封。${enrichmentStatus(result.enrichment)}`);
}));

$("campus-mail-sync").addEventListener("click", (event) => action(event.currentTarget, "正在同步并整理", async () => {
  const result = await syncMail("/api/mail/sustech/sync");
  setSource(await call("/api/lectures"));
  renderServices(await call("/api/status"));
  await renderMail();
  showNotice(`识别到 ${result.matched} 封南科大邮箱通知，新收录 ${result.added} 封。${enrichmentStatus(result.enrichment)}`);
}));

$("mail-sort").addEventListener("change", () => renderMail().catch((error) => showNotice(error.message, true)));
$("mail-refresh-info").addEventListener("click", (event) => action(event.currentTarget, "正在整理讲座信息", async () => {
  const result = await call("/api/mail/refresh-info", { method: "POST" });
  setSource(await call("/api/lectures"));
  await renderMail();
  showNotice(result.enrichment ? enrichmentStatus(result.enrichment) : "配置 DeepSeek 后可批量整理邮件讲座。");
}));
$("push-source").addEventListener("submit", (event) => {
  event.preventDefault();
  const lecture = state.activeEvent;
  const form = event.currentTarget;
  const files = [...$("push-images").files];
  if (files.length > 2 || files.some((file) => file.size > 4 * 1024 * 1024)) {
    $("push-status").textContent = "最多上传 2 张，每张不超过 4 MB。";
    return;
  }
  $("push-status").textContent = "";
  action(form.querySelector("button"), "正在保存和识别", async () => {
    const data = await call(`/api/lectures/${encodeURIComponent(lecture.id)}/push-text`, {
      method: "POST", body: new FormData(form),
    });
    setSource(await call("/api/lectures"));
    if (state.activeEvent === lecture && data.event) {
      openLecture(data.event, false);
      const visionEnabled = state.services?.model_configured && state.services?.model_vision;
      $("push-status").textContent = data.analysis_error || (files.length && !visionEnabled
        ? "截图已保存。启用支持图片识别的模型后可整理截图内容。"
        : `补充资料已保存。${enrichmentStatus(data.enrichment)}`);
      if (data.analysis_error && (data.event.push_images?.length || data.event.poster_urls?.length)) {
        $("poster-recognition").hidden = false;
        $("poster-retry").hidden = false;
      }
    }
  });
});

bindLectureComparison();
bindTopicWorkspace();
bindReleaseUI();
$("topic-detail").addEventListener("click", () => chooseTopic(state.activeEvent));
bindLibrary();
bindSelection("trash-list", "select-trashed", "restore-selected", "restore");
$("trash-detail").addEventListener("click", (event) => action(event.currentTarget, "正在移动", async () => {
  const id = state.activeEvent.id;
  await moveLectures("trash", [id]);
  $("detail").close();
}));

$("filter").addEventListener("input", renderLectures);
$("sort").addEventListener("change", orderLibraryResults);
$("lecture-source").addEventListener("change", renderLectures);
$("discovery-discipline").addEventListener("change", renderDirections);
$("discovery-topic").addEventListener("change", updateFilterCaptions);
$("discovery-sources").addEventListener("change", updateFilterCaptions);
document.addEventListener("click", event => {
  for (const picker of document.querySelectorAll(".filter-picker[open]")) {
    if (!picker.contains(event.target)) picker.open = false;
  }
});
document.addEventListener("keydown", event => {
  const picker = event.target.closest(".filter-picker[open]");
  if (event.key === "Escape" && picker) {
    picker.open = false;
    picker.querySelector("summary").focus();
  }
});
$("paper-lookup").addEventListener("click", () => prepare(false));
$("prepare").addEventListener("click", () => prepare(true));
$("poster-retry").addEventListener("click", () => {
  if (state.activeEvent) loadPublicLecture(state.activeEvent, true);
});
$("open-profile").addEventListener("click", () => {
  if ($("discovery").hidden) document.querySelector('[data-view="discovery"]').click();
  $("research-profile").open = true;
  $("direction").focus();
});
const lectureDialog = $("detail");
let pressedBackdrop = false;
function isLectureBackdrop(event) {
  if (event.target !== lectureDialog) return false;
  const { left, right, top, bottom } = lectureDialog.getBoundingClientRect();
  return event.clientX < left || event.clientX > right || event.clientY < top || event.clientY > bottom;
}
lectureDialog.addEventListener("pointerdown", (event) => {
  pressedBackdrop = event.button === 0 && isLectureBackdrop(event);
});
lectureDialog.addEventListener("pointercancel", () => { pressedBackdrop = false; });
lectureDialog.addEventListener("click", (event) => {
  if (pressedBackdrop && isLectureBackdrop(event)) lectureDialog.close();
  pressedBackdrop = false;
});
lectureDialog.addEventListener("close", () => {
  pressedBackdrop = false;
  if (!lectureDialog.open) state.activeEvent = null;
});

Promise.all([call("/api/lectures"), call("/api/profile"), call("/api/status"), call("/api/discovery/options")])
  .then(([lectures, profile, services, options]) => {
    renderProfile(profile);
    renderServices(services);
    state.topics = options.topics;
    renderTopics();
    setSource(lectures);
  })
  .catch((error) => showNotice(error.message, true));
