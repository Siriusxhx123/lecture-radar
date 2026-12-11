"use strict";

const comparisonLimit = 3;
const comparisonKey = ["lecture-radar.compare", document.body.dataset.workspace].filter(Boolean).join(".");
const comparison = { ids: [], terms: [], lastBrowse: "discovery", dragging: "" };

function currentPreference() {
  const group = [...comparison.ids].sort().join("|");
  return (state.profile?.preferences || []).find(item => item.group.join("|") === group);
}

function comparisonContextKey() {
  return JSON.stringify([comparison.ids, state.profile?.direction, state.profile?.terms]);
}

function saveComparison() {
  try { localStorage.setItem(comparisonKey, JSON.stringify(comparison.ids)); }
  catch { /* The selection remains usable in this tab. */ }
}

function updateCompareToggle(button) {
  const selected = comparison.ids.includes(button.dataset.compareId);
  button.textContent = selected ? "已加入" : "加入对比";
  button.title = selected ? "点击移出对比" : "加入讲座对比";
  button.setAttribute("aria-pressed", String(selected));
}

function compareToggle(event) {
  const button = element("button", null, "button secondary compare-toggle");
  button.type = "button";
  button.dataset.compareId = event.id;
  button.setAttribute("aria-label", `对比 ${displayedTitle(event)}`);
  updateCompareToggle(button);
  return button;
}

function changeComparison(id, toggle = false) {
  const event = state.events.find(event => event.id === id);
  if (!event) return;
  const selected = comparison.ids.includes(id);
  let message;
  if (selected && toggle) {
    comparison.ids = comparison.ids.filter(value => value !== id);
    message = `已移出：${displayedTitle(event)}`;
  } else if (selected) {
    message = "这场讲座已在对比中。";
  } else if (comparison.ids.length >= comparisonLimit) {
    message = "最多对比 3 场，请先移出一场。";
  } else {
    comparison.ids.push(id);
    message = `已加入：${displayedTitle(event)}`;
  }
  saveComparison();
  renderComparison();
  $("compare-feedback").textContent = message;
  const dock = $("compare-dock");
  if (!dock.hidden) {
    $("compare-hint").textContent = message;
    dock.classList.add("has-feedback");
  }
  if ($("detail").open) {
    $("compare-detail-status").textContent = message;
    $("compare-detail-status").hidden = false;
  }
}

function matchedResearchTerms(event) {
  const text = [displayedTitle(event), event.discipline, event.summary, ...(event.keywords || [])]
    .filter(Boolean).join(" ").toLowerCase();
  return [...new Set(comparison.terms)].filter(term => {
    const value = term.toLowerCase();
    if (!/^[a-z0-9][a-z0-9 .+/-]*$/i.test(value)) return text.includes(value);
    const literal = value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    return new RegExp(`(^|[^a-z0-9])${literal}(?=$|[^a-z0-9])`).test(text);
  });
}

function compareSchedule(events) {
  const dates = events.map(event => event.starts_at?.slice(0, 10)).filter(Boolean);
  const timed = events.filter(event => event.starts_at?.length > 10)
    .map(event => Date.parse(event.starts_at)).filter(Number.isFinite);
  if (new Set(timed).size < timed.length) return "有讲座的开始时间相同，请核对详情后取舍。";
  if (new Set(dates).size < dates.length) return "有讲座安排在同一天，可打开详情核对能否连场。";
  return "";
}

function compareHead(event) {
  const heading = element("th");
  heading.scope = "col";
  const title = renderLectureTitle(element("button", null, "compare-title"), displayedTitle(event));
  title.type = "button";
  title.addEventListener("click", () => openLecture(event));
  const remove = element("button", "移出", "text-button compare-remove");
  remove.type = "button";
  remove.setAttribute("aria-label", `移出 ${displayedTitle(event)}`);
  remove.addEventListener("click", () => {
    changeComparison(event.id, true);
    (document.querySelector("#compare-table .compare-remove") || $("compare-back")).focus();
  });
  const actions = element("div", null, "compare-topic-actions");
  actions.append(topicButton("加入课题", () => chooseTopic(event)), remove);
  heading.append(title, actions);
  return heading;
}

function renderComparison() {
  const catalog = new Map(state.events.map(event => [event.id, event]));
  const events = comparison.ids.map(id => catalog.get(id)).filter(Boolean);
  if (events.length !== comparison.ids.length) {
    comparison.ids = events.map(event => event.id);
    saveComparison();
  }
  const count = events.length;
  const preferred = currentPreference()?.id;
  const dock = $("compare-dock");
  const selection = $("compare-dock-selection");
  selection.hidden = !count;
  selection.replaceChildren(...events.map(event => {
    const title = displayedTitle(event);
    const row = element("li");
    const remove = topicButton("×", () => {
      const index = comparison.ids.indexOf(event.id);
      changeComparison(event.id, true);
      const remaining = selection.querySelectorAll("button");
      (remaining[Math.min(index, remaining.length - 1)] || $("compare-open")).focus();
    }, "text-button compare-dock-remove");
    remove.setAttribute("aria-label", `移出对比：${title}`);
    row.append(element("span", title), remove);
    return row;
  }));
  dock.classList.toggle("has-selection", count > 0);
  $("compare-dock-clear").hidden = !count;
  $("compare-count").textContent = `${count} / ${comparisonLimit}`;
  dock.classList.remove("has-feedback");
  $("compare-hint").textContent = count < 2 ? "拖入讲座，至少选 2 场" : "打开并排对比";
  for (const button of document.querySelectorAll(".compare-toggle[data-compare-id]")) updateCompareToggle(button);
  $("compare-clear").hidden = !count;
  $("compare-empty").hidden = count >= 2;
  $("compare-scroll").hidden = count < 2;
  $("compare-analysis").hidden = count < 2;
  const table = $("compare-table");
  table.replaceChildren();
  const schedule = count >= 2 ? compareSchedule(events) : "";
  $("compare-schedule").textContent = schedule;
  $("compare-schedule").hidden = !schedule;

  if (count < 2) {
    const empty = $("compare-empty");
    empty.replaceChildren(element("h2", count ? "再添加一场即可对比" : "先选两场感兴趣的讲座"));
    if (count) {
      const selected = element("p", `已选：${displayedTitle(events[0])}`);
      const remove = element("button", "移出", "text-button");
      remove.type = "button";
      remove.addEventListener("click", () => {
        changeComparison(events[0].id, true);
        $("compare-back").focus();
      });
      selected.append(" ", remove);
      empty.append(selected);
    }
    empty.append(element("p", "在「找讲座」或「讲座库」中，把讲座拖到对比托盘，也可以点「加入对比」。", "muted"));
    return;
  }

  table.dataset.count = count;
  const corner = element("th", "对比项");
  corner.scope = "col";
  const headings = events.map(event => {
    const head = compareHead(event);
    head.classList.toggle("compare-dimmed", Boolean(preferred && event.id !== preferred));
    return head;
  });
  table.createTHead().insertRow().append(corner, ...headings);
  const body = table.createTBody();
  const fields = [
    ["讲者", event => event.speaker],
    ["时间", event => event.time_text || event.starts_at?.slice(0, 16).replace("T", " ")
      || (isWeChatNotice(event) ? "请见公众号原公告" : "")],
    ["地点", event => event.location],
    ["高校 / 来源", event => [event.host_school || event.school, event.department].filter(Boolean).join(" · ")],
    ["学科 / 类型", event => [event.discipline, event.event_type].filter(Boolean).join(" · ")],
    ["主题关键词", event => event.keywords || []],
    ["研究方向匹配", event => comparison.terms.length
      ? matchedResearchTerms(event).join("、") || "暂无已保存的关键词命中" : "可在研究方向中设置关键词"],
    ["内容摘要", event => event.summary || "暂无摘要，可查看详情"],
    ["报名方式", event => event.registration || "请以原公告为准"],
    ["会前准备", event => {
      const button = element("button", "查看详情与准备资料", "text-button");
      button.type = "button";
      button.addEventListener("click", () => openLecture(event));
      return button;
    }],
  ];
  for (const [label, getValue] of fields) {
    const row = body.insertRow();
    const heading = element("th", label);
    heading.scope = "row";
    row.append(heading);
    for (const event of events) {
      const cell = row.insertCell();
      cell.classList.toggle("compare-dimmed", Boolean(preferred && event.id !== preferred));
      const value = getValue(event);
      if (Array.isArray(value) && value.length) renderKeywords(cell, value);
      else if (value instanceof Node) cell.append(value);
      else cell.textContent = typeof value === "string" && value ? value : "未收录";
    }
  }
  renderComparisonAdvice(events, preferred);
}

function renderComparisonAdvice(events, preferred) {
  const action = $("compare-ai");
  const mail = events.some(event => event.mail_notice_id);
  action.disabled = Boolean(comparison.pending || !state.services?.model_configured || mail);
  const target = $("compare-conclusion");
  target.replaceChildren();
  if (mail) target.textContent = "含邮件通知的场次可使用表格比较并记录偏好。";
  const advice = comparison.advice;
  if (advice?.key === comparisonContextKey()) {
    if (advice.result.summary) target.append(element("p", advice.result.summary));
    for (const choice of advice.result.choices) {
      const lecture = events.find(event => event.id === choice.id);
      if (lecture) target.append(element("p", `更关注「${choice.focus}」时，可优先看《${displayedTitle(lecture)}》。${choice.reason}`));
    }
  }
  const controls = $("compare-preferences");
  controls.replaceChildren(element("p", "我更偏向"));
  for (const lecture of events) {
    const button = topicButton(displayedTitle(lecture), event => topicAction(event.currentTarget, "compare-feedback", async () => {
      await changePreference({ operation: "choose", ids: [...comparison.ids], preferred: lecture.id });
    }), "button secondary");
    button.setAttribute("aria-pressed", String(preferred === lecture.id));
    controls.append(button);
  }
  if (preferred) controls.append(topicButton("取消偏好", event => topicAction(event.currentTarget, "compare-feedback", () =>
    changePreference({ operation: "remove", group: currentPreference().group }))));
}

function clearCompareDrag() {
  comparison.dragging = "";
  $("compare-dock").classList.remove("is-drop-target", "is-over");
  document.querySelector("#discovery-results .is-dragging")?.classList.remove("is-dragging");
}

function startCompareDrag(id) {
  comparison.dragging = id;
  $("compare-dock").classList.add("is-drop-target");
}

function bindLectureComparison() {
  try {
    const stored = JSON.parse(localStorage.getItem(comparisonKey) || "[]");
    if (Array.isArray(stored)) {
      comparison.ids = [...new Set(stored.filter(id => typeof id === "string"))].slice(0, comparisonLimit);
    }
  } catch { /* Start without a saved selection. */ }
  document.addEventListener("click", event => {
    const toggle = event.target.closest(".compare-toggle[data-compare-id]");
    if (toggle) changeComparison(toggle.dataset.compareId, true);
  });
  const dock = $("compare-dock");
  const list = $("discovery-results");
  list.addEventListener("dragstart", event => {
    const card = event.target.closest(".lecture-card[draggable]");
    if (!card || !event.dataTransfer || event.target.closest("button, a, input")) return;
    event.dataTransfer.effectAllowed = "copy";
    event.dataTransfer.setData("text/plain", card.dataset.eventId);
    card.classList.add("is-dragging");
    startCompareDrag(card.dataset.eventId);
  });
  list.addEventListener("dragend", clearCompareDrag);
  dock.addEventListener("dragover", event => {
    if (!comparison.dragging) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "copy";
    dock.classList.add("is-over");
  });
  dock.addEventListener("dragleave", event => {
    if (!dock.contains(event.relatedTarget)) dock.classList.remove("is-over");
  });
  dock.addEventListener("drop", event => {
    if (!comparison.dragging) return;
    event.preventDefault();
    changeComparison(comparison.dragging);
    clearLibraryDrag();
  });
  $("compare-open").addEventListener("click", () => switchView("comparison"));
  $("compare-back").addEventListener("click", () => switchView(comparison.lastBrowse));
  function clearSelection() {
    comparison.ids = [];
    saveComparison();
    renderComparison();
    $("compare-feedback").textContent = "已清空对比。";
  }
  $("compare-clear").addEventListener("click", () => {
    clearSelection();
    $("compare-back").focus();
  });
  $("compare-dock-clear").addEventListener("click", () => {
    clearSelection();
    $("compare-open").focus();
  });
  $("compare-dock-min").addEventListener("click", event => {
    const collapsed = dock.classList.toggle("is-collapsed");
    const button = event.currentTarget;
    $("compare-dock-body").hidden = collapsed;
    button.setAttribute("aria-expanded", String(!collapsed));
    button.textContent = collapsed ? "＋" : "−";
    button.setAttribute("aria-label", collapsed ? "展开对比托盘" : "收起对比托盘");
    button.title = collapsed ? "展开托盘" : "收起托盘";
  });
  $("compare-ai").addEventListener("click", async () => {
    const key = comparisonContextKey();
    comparison.pending = true;
    $("compare-ai").disabled = true;
    $("compare-conclusion").textContent = "正在阅读对比资料…";
    let failure;
    try {
      const result = await topicPost("/api/comparison/conclusion", { ids: [...comparison.ids] });
      comparison.advice = { key, result };
    } catch (error) {
      failure = error.message;
    } finally {
      comparison.pending = false;
      renderComparison();
      if (failure && key === comparisonContextKey()) $("compare-conclusion").textContent = failure;
    }
  });
}
