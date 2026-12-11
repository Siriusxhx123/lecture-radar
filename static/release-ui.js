"use strict";

async function changePreference(data) {
  const result = await topicPost("/api/profile/preference", data);
  renderProfile(result, false);
  state.library.ranks = null;
  renderComparison();
}

function renderResearchPreferences(preferences) {
  const box = $("research-preferences");
  box.hidden = preferences.length === 0;
  box.replaceChildren();
  if (!preferences.length) return;
  const keywords = [...new Set(preferences.flatMap(item => item.keywords))].slice(-10);
  box.append(element("h3", "讲座偏好"));
  if (keywords.length) box.append(element("p", `近期关注 · ${keywords.join("、")}`, "muted"));
  const list = element("ul");
  for (const item of [...preferences].reverse()) {
    const row = element("li");
    row.append(element("strong", item.title, "preference-title"));
    if (item.note) row.append(element("p", item.note, "muted"));
    const actions = element("div", null, "preference-actions");
    actions.append(
      topicButton("修改说明", event => {
        const note = window.prompt("这场讲座更吸引你的地方", item.note);
        if (note !== null) action(event.currentTarget, "正在保存", () => changePreference({ operation: "edit", group: item.group, note }));
      }),
      topicButton("取消偏好", event => action(event.currentTarget, "正在移除", () => changePreference({ operation: "remove", group: item.group }))),
    );
    row.append(actions);
    list.append(row);
  }
  box.append(list);
}

async function orderLibraryResults() {
  renderLectures();
  if ($("sort").value !== "relevance" || !state.events.length) return;
  showNotice("正在按研究方向排列讲座…");
  try {
    const output = await topicPost("/api/lectures/rank", { ids: state.events.slice(0, 500).map(event => event.id) });
    if ($("sort").value !== "relevance") return;
    state.library.ranks = new Map(output.ids.map((id, index) => [id, index]));
    renderLectures();
    showNotice(output.ai_count ? `AI 已重排 ${output.ai_count} 场公开讲座，其余按关键词排列。` : "已按关键词相关度排列。");
  } catch (error) {
    if ($("sort").value === "relevance") showNotice(error.message, true);
  }
}

async function orderDiscoveryResults({ recommend = false, result = state.discoveryResult } = {}) {
  const list = $("discovery-results");
  const cards = [...list.querySelectorAll("[data-event-id]")];
  if (!cards.length) return;
  const sort = $("discovery-sort").value;
  const current = result ? (result.matches.length ? result.matches : result.alternatives || []).map(row => row.event) : state.events;
  const events = new Map(current.map(event => [event.id, event]));
  if (sort === "time") {
    cards.sort((a, b) => (events.get(b.dataset.eventId)?.starts_at || "").localeCompare(events.get(a.dataset.eventId)?.starts_at || ""));
  } else if (recommend || result?.mode === "model") {
    const order = [...events.keys()];
    cards.sort((a, b) => order.indexOf(a.dataset.eventId) - order.indexOf(b.dataset.eventId));
  } else {
    try {
      const response = await topicPost("/api/lectures/rank", { ids: cards.map(card => card.dataset.eventId),
        question: $("discovery-question").value });
      if (state.discoveryResult !== result || $("discovery-sort").value !== sort) return;
      const order = new Map(response.ids.map((id, index) => [id, index]));
      cards.sort((a, b) => (order.get(a.dataset.eventId) ?? Infinity) - (order.get(b.dataset.eventId) ?? Infinity));
      $("discovery-status").append(response.ai_count ? ` · AI 重排 ${response.ai_count} 场` : " · 关键词相关度");
    } catch (error) {
      showNotice(error.message, true);
    }
  }
  list.append(...cards);
}

function closeOnBackdrop(dialog) {
  const outside = event => {
    const area = dialog.getBoundingClientRect();
    return event.target === dialog && (event.clientX < area.left || event.clientX > area.right ||
      event.clientY < area.top || event.clientY > area.bottom);
  };
  let beganOutside = false;
  dialog.addEventListener("pointerdown", event => { beganOutside = event.button === 0 && outside(event); });
  dialog.addEventListener("pointercancel", () => { beganOutside = false; });
  dialog.addEventListener("click", event => {
    if (beganOutside && outside(event)) dialog.close();
    beganOutside = false;
  });
}

const questionCache = new Map();
function enableQuestionSuggestion() {
  const name = $("topic-field-name");
  const description = $("topic-field-description");
  const hint = element("p", null, "muted ghost-hint");
  hint.setAttribute("role", "status");
  description.after(hint);
  let timer;
  let suggested = "";
  function show(question) {
    suggested = question;
    description.placeholder = question;
    hint.textContent = question ? "AI 建议 · 在问题框按 Tab 采纳" : "";
  }
  async function suggest() {
    const title = name.value.trim();
    if (!state.services?.model_configured || title.length < 2 || description.value.trim()) return;
    try {
      const data = questionCache.has(title) ? { question: questionCache.get(title) }
        : await topicPost("/api/topics/suggest-question", { name: title });
      questionCache.set(title, data.question);
      if (name.value.trim() === title && !description.value.trim()) show(data.question);
    } catch {
      if (name.value.trim() === title) hint.textContent = "AI 建议暂不可用，可直接填写。";
    }
  }
  name.addEventListener("input", () => {
    show("");
    clearTimeout(timer);
    timer = setTimeout(suggest, 950);
  });
  description.addEventListener("keydown", event => {
    if (event.key !== "Tab" || event.shiftKey || !suggested || description.value.trim()) return;
    event.preventDefault();
    description.value = suggested;
    show("");
  });
}

function enablePaperLookup(fields, topic) {
  const editor = topicWorkspace.editor;
  const title = fields.querySelector("[name=title]");
  const url = fields.querySelector("[name=url]");
  const heading = element("p", "可用题目、DOI 链接或 PDF 对照文献索引。", "muted");
  const zone = element("label", "选取或拖入含文本的 PDF", "paper-drop");
  const file = element("input");
  file.type = "file";
  file.accept = "application/pdf,.pdf";
  zone.append(file);
  const status = element("p", "", "muted");
  status.id = "paper-lookup-status";
  status.setAttribute("role", "status");
  const list = element("div", null, "paper-candidates");
  let dropped;
  const lookup = topicButton("查询并识别", event => find(event.currentTarget, false), "button secondary");
  const suggest = topicButton("AI 推荐论文", event => find(event.currentTarget, true), "button secondary");
  async function find(button, recommend) {
    await topicAction(button, status.id, async () => {
      const payload = new FormData();
      const input = url.value.trim();
      const query = recommend ? "" : input.match(/10\.\d{4,9}\//i) ? input : title.value.trim() || input;
      payload.set("query", query);
      if (recommend) payload.set("topic_id", topic.id);
      else if (dropped || file.files.length) payload.set("paper", dropped || file.files[0]);
      const { papers } = await call("/api/papers/lookup", { method: "POST", body: payload });
      if (editor !== topicWorkspace.editor || !$("topic-editor").open) return;
      list.replaceChildren();
      if (!papers.length) topicMessage(status.id, "索引未找到匹配，可换题名或手动填写。");
      for (const candidate of papers) {
        const entry = element("div", null, "paper-candidate");
        entry.append(link(candidate.title, candidate.url));
        entry.append(element("p", [candidate.authors, candidate.year].filter(Boolean).join(" · "), "muted"));
        entry.append(topicButton("选用这篇", () => {
          title.value = candidate.title;
          url.value = candidate.url;
          editor.paperCandidate = candidate;
          list.replaceChildren();
          topicMessage(status.id, "已填入题名和链接，可核对后保存。");
        }));
        list.append(entry);
      }
    });
  }
  zone.addEventListener("dragover", event => { event.preventDefault(); zone.classList.add("is-over"); });
  zone.addEventListener("dragleave", () => zone.classList.remove("is-over"));
  zone.addEventListener("drop", event => {
    event.preventDefault();
    zone.classList.remove("is-over");
    dropped = event.dataTransfer.files[0];
    if (dropped) find(lookup, false);
  });
  file.addEventListener("change", () => { dropped = null; if (file.files.length) find(lookup, false); });
  const actions = element("div", null, "topic-actions");
  actions.append(lookup, suggest);
  fields.append(heading, zone, actions, status, list);
}

function renderResearchOverview(model) {
  const topics = topicWorkspace.topics;
  const index = new Map();
  for (const topic of topics) {
    const words = new Set(topic.lectures.flatMap(item => item.keywords || []));
    for (const keyword of words) {
      if (!index.has(keyword)) index.set(keyword, []);
      index.get(keyword).push(topic);
    }
  }
  const common = model
    ? model.themes.map(theme => [theme.title, topics.filter(topic => theme.ids.includes(topic.id))]).filter(([, group]) => group.length)
    : [...index].filter(([, groups]) => groups.length >= 2).sort((a, b) => b[1].length - a[1].length).slice(0, 5);
  const diagram = element("div", null, "topic-map");
  const tree = element("div", null, "topic-map-tree");
  const trunk = element("ul", null, "topic-map-branches");
  tree.append(element("div", "我的研究方向", "topic-map-root"), trunk);
  function topicNode(topic) {
    return topicButton(topic.name, () => {
      $("topic-overview").close();
      topicWorkspace.selected = topic.id;
      topicWorkspace.tab = "materials";
      topicWorkspace.focusedNode = "";
      renderTopicWorkspace();
    }, "topic-map-node");
  }
  if (common.length) {
    for (const [keyword, groups] of common) {
      const row = element("li");
      const links = element("ul", null, "topic-map-branches");
      for (const topic of groups) {
        const child = element("li");
        child.append(topicNode(topic));
        links.append(child);
      }
      row.append(element("span", keyword, "topic-map-node topic-map-section"), links);
      trunk.append(row);
    }
  }
  const grouped = new Set(common.flatMap(([, group]) => group.map(topic => topic.id)));
  for (const topic of topics.filter(topic => !grouped.has(topic.id))) {
    const row = element("li");
    row.append(topicNode(topic));
    trunk.append(row);
  }
  diagram.append(tree);
  $("topic-overview-body").replaceChildren(element("p", model?.summary || (common.length
    ? "总览按跨课题出现的讲座关键词串联，点课题可返回工作台。"
    : "各课题已列在根节点下。可用 AI 按课题问题和资料归纳共同方向。"), "muted"), diagram);
}

let overviewMemo;
function overviewKey() {
  return JSON.stringify(topicWorkspace.topics.map(topic => [topic.id, topic.name, topic.description, topic.lectures.map(lecture => lecture.id)]));
}

function openResearchOverview() {
  topicMessage("topic-overview-status", "");
  renderResearchOverview(overviewMemo?.key === overviewKey() ? overviewMemo.result : undefined);
  $("topic-overview-ai").disabled = !state.services?.model_configured;
  $("topic-overview").showModal();
}

const guideSteps = [
  ["#discovery-question", "先输入你想听的方向，按回车获取 AI 推荐。也可以按高校和学科筛选。"],
  ["#compare-dock", "把讲座加入对比后，从左下角打开托盘。AI 可以帮你比较取舍。"],
  ['[data-view="topics"]', "把感兴趣的讲座和论文收进课题，用导图和待办跟踪学习。"],
  ['[data-view="mail"]', "在邮件通知里连接个人邮箱，也可以查看 IMAP 开启教程。"],
];
let guideStep = 0;
let guideReturn;
let guidePending = document.body.dataset.guide === "pending";

function positionGuide() {
  if ($("guide").hidden) return;
  const [selector, words] = guideSteps[guideStep];
  const target = document.querySelector(selector);
  const box = target.getBoundingClientRect();
  const ring = $("guide-ring");
  ring.style.left = `${Math.max(4, box.left - 6)}px`;
  ring.style.top = `${Math.max(4, box.top - 6)}px`;
  ring.style.width = `${Math.min(innerWidth - 8, box.width + 12)}px`;
  ring.style.height = `${box.height + 12}px`;
  $("guide-text").textContent = words;
  $("guide-next").textContent = guideStep === guideSteps.length - 1 ? "开始使用" : "下一步";
  const card = $("guide-card");
  const below = box.bottom + 30 + card.offsetHeight <= innerHeight;
  card.classList.toggle("is-above", !below);
  card.style.left = `${Math.max(12, Math.min(box.left, innerWidth - card.offsetWidth - 12))}px`;
  card.style.top = `${below ? box.bottom + 30 : Math.max(12, box.top - card.offsetHeight - 28)}px`;
}

function showGuide() {
  if (!$("guide").hidden) return;
  guideReturn = document.activeElement;
  switchView("discovery");
  guideStep = 0;
  $("guide").hidden = false;
  document.querySelector(".masthead").inert = true;
  document.querySelector(".workspace").inert = true;
  $("compare-dock").inert = true;
  $("guide-reopen").inert = true;
  document.querySelector(guideSteps[0][0]).scrollIntoView({ block: "center" });
  positionGuide();
  $("guide-next").focus();
}

function dismissGuide() {
  $("guide").hidden = true;
  for (const selector of [".masthead", ".workspace", "#compare-dock", "#guide-reopen"]) document.querySelector(selector).inert = false;
  if (guidePending) {
    call("/api/guide", { method: "POST", keepalive: true })
      .then(() => { guidePending = false; })
      .catch(() => { /* The guide can be marked again from the corner control. */ });
  } else if (!document.body.classList.contains("hosted")) {
    try { localStorage.setItem("radar-guide-seen", "1"); } catch { /* Continue without storage. */ }
  }
  if (guideReturn?.isConnected && !guideReturn.closest("[hidden]")) guideReturn.focus();
}

function bindReleaseUI() {
  $("discovery-sort").addEventListener("change", () => orderDiscoveryResults());
  $("discovery-question").addEventListener("keydown", event => {
    if (event.key !== "Enter" || event.shiftKey || event.isComposing || event.keyCode === 229) return;
    event.preventDefault();
    const ai = $("discover-ai");
    const submit = ai.disabled ? $("discover-filter") : ai;
    if (!submit.disabled) $("discovery-form").requestSubmit(submit);
  });
  for (const id of ["topic-editor", "topic-picker", "topic-overview"]) closeOnBackdrop($(id));
  $("topic-overview-open").addEventListener("click", openResearchOverview);
  $("topic-overview-ai").addEventListener("click", event => topicAction(event.currentTarget, "topic-overview-status", async () => {
    const key = overviewKey();
    const result = overviewMemo?.key === key ? overviewMemo.result : await topicPost("/api/topics/overview", {});
    overviewMemo = { key, result };
    if ($("topic-overview").open && key === overviewKey()) renderResearchOverview(result);
  }));
  $("personal-mail").addEventListener("submit", event => {
    event.preventDefault();
    const form = event.currentTarget;
    const data = Object.fromEntries(new FormData(form));
    data.verify_only = event.submitter.value === "verify";
    topicAction(event.submitter, "personal-mail-status", async () => {
      const result = await topicPost("/api/mail/connect", data);
      topicMessage("personal-mail-status", data.verify_only ? "连接验证成功。" : `同步成功，新增 ${result.added} 条。`);
      if (!data.verify_only) {
        setSource(await call("/api/lectures"));
        await renderMail();
      }
    }).finally(() => form.elements.code.value = "");
  });
  $("guide-reopen").addEventListener("click", showGuide);
  $("guide-skip").addEventListener("click", dismissGuide);
  $("guide-next").addEventListener("click", () => {
    if (guideStep >= guideSteps.length - 1) return dismissGuide();
    guideStep++;
    document.querySelector(guideSteps[guideStep][0]).scrollIntoView({ block: "center", inline: "nearest" });
    positionGuide();
  });
  window.addEventListener("resize", positionGuide);
  window.addEventListener("scroll", positionGuide, true);
  $("guide-card").addEventListener("keydown", event => {
    if (event.key === "Escape") dismissGuide();
    if (event.key === "Tab") {
      event.preventDefault();
      $(document.activeElement.id === "guide-skip" ? "guide-next" : "guide-skip").focus();
    }
  });
  if (guidePending) requestAnimationFrame(showGuide);
  else if (!document.body.classList.contains("hosted")) {
    try { if (!localStorage.getItem("radar-guide-seen")) requestAnimationFrame(showGuide); } catch { /* The help button remains available. */ }
  }
}
