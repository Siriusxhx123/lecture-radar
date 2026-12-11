"use strict";

const topicWorkspace = { topics: [], selected: "", tab: "materials", picker: null, editor: null, generating: false,
  ordering: false, focusedNode: "" };

function topicButton(label, handler, className = "text-button") {
  const button = element("button", label, className);
  button.type = "button";
  button.addEventListener("click", handler);
  return button;
}

function currentTopic() {
  return topicWorkspace.topics.find(topic => topic.id === topicWorkspace.selected);
}

function topicPost(path, data) {
  return call(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) });
}

function rememberTopic(topic) {
  const existing = topicWorkspace.topics.findIndex(record => record.id === topic.id);
  if (existing < 0) topicWorkspace.topics.push(topic);
  else if (topicWorkspace.topics[existing].revision <= topic.revision) topicWorkspace.topics[existing] = topic;
}

async function loadTopics() {
  const { topics } = await call("/api/topics");
  const live = new Set(topics.map(topic => topic.id));
  topicWorkspace.topics = topicWorkspace.topics.filter(topic => live.has(topic.id));
  topics.forEach(rememberTopic);
  if (!currentTopic()) topicWorkspace.selected = topicWorkspace.topics[0]?.id || "";
}

function topicMessage(id, message, error = false) {
  const status = $(id);
  if (!status) return;
  status.textContent = message;
  status.hidden = !message;
  status.classList.toggle("error", error);
}

async function topicAction(button, status, work) {
  button.disabled = true;
  topicMessage(status, "正在处理…");
  try {
    await work();
    if ($(status)?.textContent === "正在处理…") topicMessage(status, "");
  } catch (error) {
    topicMessage(status, error.message, true);
  } finally {
    if (button.isConnected) button.disabled = false;
  }
}

function showTopicLecture(lecture) {
  const catalog = state.events.find(event => event.id === lecture.id);
  if (catalog) openLecture(catalog);
  else openLecture({ ...lecture, notice_text: lecture.excerpt, trashed_at: true }, false);
}

function topicSources(topic, refs, evidence = {}) {
  const list = element("ul", null, "topic-references");
  for (const ref of refs || []) {
    const prefix = ref.indexOf(":");
    const kind = ref.slice(0, prefix);
    const records = kind === "lecture" ? topic.lectures : topic.papers;
    const record = records.find(item => item.id === ref.slice(prefix + 1));
    const row = element("li");
    if (!record) row.textContent = "资料已移出";
    else if (kind === "lecture") row.append(topicButton(record.title, () => showTopicLecture(record)));
    else row.append(record.url ? link(record.title, record.url) : document.createTextNode(record.title));
    if (evidence[ref]) {
      row.prepend(element("span", evidence[ref].basis, "topic-evidence-basis"));
      row.append(element("p", evidence[ref].reason, "muted"));
    }
    list.append(row);
  }
  list.classList.toggle("topic-evidence", Object.keys(evidence).length > 0);
  return list;
}

function topicRecord(main, actions) {
  const entry = element("li", null, "topic-record");
  const tools = element("div", null, "topic-record-actions");
  tools.append(...actions);
  entry.append(main, tools);
  return entry;
}

function topicMaterials(topic) {
  const lectures = $("topic-lectures");
  lectures.replaceChildren(...topic.lectures.map(lecture => {
    const main = element("div");
    const context = [lecture.speaker, lecture.school, lecture.starts_at?.slice(0, 16).replace("T", " ")].filter(Boolean);
    main.append(topicButton(lecture.title, () => showTopicLecture(lecture), "topic-record-title"));
    if (context.length) main.append(element("p", context.join(" · "), "muted"));
    const remove = topicButton("移出", event => {
      if (window.confirm(`从当前课题移出《${lecture.title}》？`)) {
        topicAction(event.currentTarget, "topic-page-status", () =>
          saveTopicChange(topic.id, { operation: "lecture.remove", id: lecture.id }));
      }
    });
    return topicRecord(main, [remove]);
  }));
  if (!topic.lectures.length) lectures.append(element("li", "还没有加入讲座。", "muted"));

  const papers = $("topic-papers");
  papers.replaceChildren(...topic.papers.map(paper => {
    const main = element("div");
    const lecture = topic.lectures.find(item => item.id === paper.lecture_id);
    const title = paper.url ? link(paper.title, paper.url) : element("strong", paper.title);
    title.className = "topic-record-title";
    main.append(title);
    const context = [paper.authors, paper.year].filter(Boolean);
    if (context.length) main.append(element("p", context.join(" · "), "muted"));
    if (lecture) main.append(element("p", `关联讲座 · ${lecture.title}`, "muted"));
    if (paper.note) main.append(element("p", paper.note));
    return topicRecord(main, [topicButton("编辑", () => openTopicEditor("paper", paper))]);
  }));
  if (!topic.papers.length) papers.append(element("li", "可手动添加，也可从讲座详情的候选论文加入。", "muted"));
}

function linkedNodeId(topic, task) {
  if (task.node_id !== undefined) return task.node_id;
  if (!task.origin?.startsWith("local:")) return "";
  return topic.nodes.find(node => node.origin === task.origin)?.id || "";
}

function nodeProgress(topic) {
  const progress = new Map();
  for (const task of topic.tasks) {
    const id = linkedNodeId(topic, task);
    if (id && progress.get(id) !== "todo") progress.set(id, task.status);
  }
  return progress;
}

function renderTopicMap(topic, progress, ranks) {
  const container = $("topic-map");
  const scroll = { left: container.scrollLeft, top: container.scrollTop };
  const root = element("div", topic.name, "topic-map-root");
  const groups = new Map();
  for (const node of topic.nodes) {
    if (!groups.has(node.parent)) groups.set(node.parent, []);
    groups.get(node.parent).push(node);
  }
  function branches(parent) {
    const list = element("ul", null, "topic-map-branches");
    for (const node of groups.get(parent)) {
      const branch = element("li");
      const button = topicButton(node.title, () => openTopicEditor("node", node), "topic-map-node");
      button.dataset.nodeId = node.id;
      button.classList.toggle("is-located", topicWorkspace.focusedNode === node.id);
      if (node.section) {
        button.classList.add("topic-map-section");
      } else {
        const status = progress.get(node.id);
        const badge = element("span", status === "done" ? "已学" : status ? "待补" : "待补 · 未加入", "topic-node-state");
        button.dataset.studyStatus = status || "untracked";
        badge.title = status ? "" : "尚未加入学习待办";
        const footer = element("span", null, "topic-node-footer");
        footer.append(badge);
        const number = ranks.get(node.id);
        if (number && status !== "done") footer.append(element("span", `第 ${number} 步`, "topic-node-order"));
        button.append(footer);
      }
      branch.append(button);
      if (groups.has(node.id)) branch.append(branches(node.id));
      list.append(branch);
    }
    return list;
  }
  const tree = element("div", null, "topic-map-tree");
  tree.append(root);
  if (groups.has("")) tree.append(branches(""));
  else tree.append(topicButton("添加第一个分支", () => openTopicEditor("node"), "button secondary"));
  container.replaceChildren(tree);
  container.scrollTo(scroll);
}

function jumpToTopicNode(nodeId) {
  topicWorkspace.focusedNode = nodeId;
  topicWorkspace.tab = "map";
  renderTopicWorkspace();
  const target = $("topic-map").querySelector(`[data-node-id="${CSS.escape(nodeId)}"]`);
  target?.scrollIntoView({ block: "nearest", inline: "center" });
  target?.focus({ preventScroll: true });
}

function renderTopicTasks(topic, ranks = studyRanks(topic)) {
  const filter = $("topic-task-filter").value;
  const list = $("topic-tasks");
  list.replaceChildren();
  const tasks = topic.tasks.map(task => ({ task, nodeId: linkedNodeId(topic, task) }));
  const rank = nodeId => ranks.get(nodeId) ?? Number.MAX_SAFE_INTEGER;
  const liveIds = new Set(topic.nodes.map(node => node.id));
  tasks.sort((a, b) => Number(a.task.status === "done") - Number(b.task.status === "done") || rank(a.nodeId) - rank(b.nodeId));
  for (const { task, nodeId } of tasks) {
    if (filter !== "all" && task.status !== filter) continue;
    const main = element("div");
    const title = element("div", null, "topic-task-title");
    const checkbox = element("input");
    checkbox.type = "checkbox";
    checkbox.dataset.taskId = task.id;
    checkbox.checked = task.status === "done";
    checkbox.setAttribute("aria-label", `${checkbox.checked ? "标为待补" : "标为已学"}：${task.title}`);
    checkbox.addEventListener("change", async () => {
      const checked = checkbox.checked;
      await topicAction(checkbox, "topic-page-status", () =>
        saveTopicChange(topic.id, { operation: "task.status", id: task.id, status: checked ? "done" : "todo" }));
      if (checkbox.isConnected) checkbox.checked = !checked;
      else if (topicWorkspace.selected === topic.id && topicWorkspace.tab === "tasks") {
        (list.querySelector(`[data-task-id="${CSS.escape(task.id)}"]`) || $("topic-task-filter")).focus();
      }
    });
    title.append(checkbox);
    if (liveIds.has(nodeId)) {
      const open = topicButton(task.title, () => jumpToTopicNode(nodeId), "topic-record-title topic-task-node-link");
      open.title = "定位到思维导图中的对应节点";
      title.append(open);
    } else {
      title.append(element("span", task.title));
    }
    main.append(title);
    if (task.note) main.append(element("p", task.note, "muted"));
    if (task.refs.length) main.append(topicSources(topic, task.refs));
    const tools = [element("span", task.status === "done" ? "已学" : "待补", "topic-task-state")];
    tools.push(topicButton("编辑", () => openTopicEditor("task", task)));
    const row = topicRecord(main, tools);
    row.classList.toggle("is-done", checkbox.checked);
    list.append(row);
  }
  if (!list.children.length) list.append(element("li", "当前没有待办。", "muted"));
}

function studyRanks(topic) {
  const ranks = new Map();
  if (topic.study_order?.stale) return ranks;
  for (const [index, step] of (topic.study_order?.steps || []).entries()) ranks.set(step.node_id, index + 1);
  return ranks;
}

function renderStudyRoute(topic, progress) {
  const route = $("topic-study-route");
  if (!route) return;
  const button = $("topic-study-order");
  const nodes = new Map(topic.nodes.filter(node => !node.section).map(node => [node.id, node]));
  button.disabled = topicWorkspace.ordering || !nodes.size || !state.services?.model_configured;
  button.title = !state.services?.model_configured ? "配置模型 API 后可用" : !nodes.size ? "请先生成或添加导图节点" : "";
  const order = topic.study_order;
  const steps = (order?.steps || []).filter(step => nodes.has(step.node_id));
  route.hidden = !steps.length;
  const list = $("topic-study-steps");
  list.replaceChildren();
  if (!steps.length) return;
  $("topic-study-hint").textContent = order.stale ? "导图有更新，重排后可同步新的前置关系。"
    : order.considered < order.total_candidates ? `已排列前 ${order.considered} 个知识节点。` : "";
  for (const step of steps) {
    const node = nodes.get(step.node_id);
    const status = progress.get(node.id);
    const row = element("li", null, "topic-study-step");
    const title = element("div", null, "topic-study-step-header");
    const badge = element("span", status === "done" ? "已学" : "待补", "topic-node-state");
    badge.dataset.status = status || "untracked";
    title.append(topicButton(node.title, () => jumpToTopicNode(node.id), "topic-record-title"), badge);
    if (!status) title.append(topicButton("加入待办", event => topicAction(event.currentTarget, "topic-page-status", () =>
      saveTopicChange(topic.id, { operation: "task.from_node", id: node.id }))));
    row.append(title);
    if (step.reason) row.append(element("p", step.reason, "muted"));
    const prerequisites = step.requires.filter(requirement => nodes.has(requirement.node_id));
    if (prerequisites.length) {
      const refs = element("ul", null, "topic-study-prerequisites");
      for (const requirement of prerequisites) {
        const before = nodes.get(requirement.node_id);
        const connection = element("li");
        const learned = progress.get(before.id) === "done";
        connection.append(learned ? "前置已学 · " : "先补 · ",
          topicButton(before.title, () => jumpToTopicNode(before.id)), ` · ${requirement.reason}`);
        refs.append(connection);
      }
      row.append(refs);
    }
    list.append(row);
  }
}

function renderTopicWorkspace() {
  const topic = currentTopic();
  $("topic-overview-open").hidden = topicWorkspace.topics.length < 2;
  $("topic-example").hidden = topicWorkspace.topics.some(record => record.example);
  const list = $("topic-list");
  list.replaceChildren(...topicWorkspace.topics.map(record => {
    const item = element("li");
    const button = topicButton(record.name, () => {
      topicWorkspace.selected = record.id;
      topicWorkspace.tab = "materials";
      topicWorkspace.focusedNode = "";
      $("topic-task-filter").value = "all";
      topicMessage("topic-page-status", "");
      renderTopicWorkspace();
      $("topic-list").querySelector('[aria-pressed="true"]')?.focus();
    }, "topic-select");
    button.setAttribute("aria-pressed", String(record.id === topic?.id));
    item.append(button);
    return item;
  }));
  $("topic-board").hidden = !topic;
  $("topic-empty").hidden = Boolean(topic);
  if (!topic) return;
  $("topic-name").textContent = topic.name;
  $("topic-description").textContent = topic.description;
  const completed = topic.tasks.filter(task => task.status === "done").length;
  $("topic-progress-label").textContent = `待办 · 已学 ${completed} 项 · 待补 ${topic.tasks.length - completed} 项`;
  $("topic-progress").max = topic.tasks.length || 1;
  $("topic-progress").value = completed;
  const ready = topic.lectures.length + topic.papers.length > 0;
  $("topic-generate").disabled = !ready || topicWorkspace.generating;
  $("topic-ai").disabled = topicWorkspace.generating || !state.services?.model_configured || !ready;
  $("topic-ai").title = state.services?.model_configured ? "用模型综合已保存的讲座与论文" : "配置模型 API 后可用";
  topicMaterials(topic);
  const progress = nodeProgress(topic);
  const ranks = studyRanks(topic);
  renderTopicMap(topic, progress, ranks);
  renderTopicTasks(topic, ranks);
  renderStudyRoute(topic, progress);
  for (const button of document.querySelectorAll("[data-topic-tab]")) {
    button.setAttribute("aria-pressed", String(button.dataset.topicTab === topicWorkspace.tab));
  }
  for (const panel of document.querySelectorAll("[data-topic-panel]")) panel.hidden = panel.dataset.topicPanel !== topicWorkspace.tab;
}

async function saveTopicChange(id, data) {
  const { topic } = await topicPost(`/api/topics/${encodeURIComponent(id)}`, data);
  rememberTopic(topic);
  renderTopicWorkspace();
  return topic;
}

async function showTopicWorkspace() {
  window.scrollTo(0, 0);
  $("topics-heading").focus({ preventScroll: true });
  try {
    await loadTopics();
    renderTopicWorkspace();
  } catch (error) {
    topicMessage("topic-page-status", error.message, true);
  }
}

function updateTopicDestination() {
  const create = !$("topic-destination").value;
  $("topic-picker-new").hidden = !create;
  $("topic-picker-name").required = create;
}

async function chooseTopic(event, paper = null) {
  const dialog = $("topic-picker");
  const picker = { lectureId: event?.id || "", paper };
  topicWorkspace.picker = picker;
  $("topic-picker-source").textContent = paper?.title || displayedTitle(event);
  $("topic-picker-name").value = "";
  $("topic-destination").replaceChildren();
  $("topic-picker-new").hidden = true;
  const submit = $("topic-picker-form").querySelector('button[type="submit"]');
  submit.disabled = true;
  topicMessage("topic-picker-status", "正在读取课题…");
  if (!dialog.open) dialog.showModal();
  try {
    await loadTopics();
    if (topicWorkspace.picker !== picker || !dialog.open) return;
    const select = $("topic-destination");
    select.replaceChildren(...topicWorkspace.topics.map(topic => new Option(topic.name, topic.id)), new Option("新建课题", ""));
    select.value = topicWorkspace.selected;
    updateTopicDestination();
    topicMessage("topic-picker-status", "");
    submit.disabled = false;
    (select.value ? select : $("topic-picker-name")).focus();
  } catch (error) {
    topicMessage("topic-picker-status", error.message, true);
  }
}

function topicField(parent, name, label, value, size, options) {
  const holder = element("div");
  const long = name === "description" || name === "note";
  const control = element(options ? "select" : long ? "textarea" : "input");
  control.id = `topic-field-${name}`;
  control.name = name;
  if (size) control.maxLength = size;
  if (long) control.rows = 4;
  if (name === "url") control.type = "url";
  control.required = name === "name" || name === "title";
  if (options) control.replaceChildren(...options.map(([id, title]) => new Option(title, id)));
  control.value = value || "";
  const caption = element("label", label);
  caption.htmlFor = control.id;
  holder.append(caption, control);
  parent.append(holder);
}

function openTopicEditor(kind, item = null, parent = "") {
  const topic = currentTopic();
  const dialog = $("topic-editor");
  const fields = $("topic-editor-fields");
  topicWorkspace.editor = { kind, item, topicId: topic?.id };
  let heading;
  fields.replaceChildren();
  if (kind === "create" || kind === "rename") {
    heading = kind === "create" ? "新建课题" : "编辑课题";
    topicField(fields, "name", "课题名称", item?.name, 80);
    topicField(fields, "description", "要研究的问题", item?.description, 800);
    enableQuestionSuggestion();
  } else {
    const label = { node: "导图节点", task: "学习待办", paper: "论文" }[kind];
    heading = `${item ? "编辑" : "添加"}${label}`;
    topicField(fields, "title", kind === "paper" ? "论文题目" : "标题", item?.title, 400);
    if (kind === "paper") {
      topicField(fields, "url", "论文链接", item?.url, 800);
      if (item) {
        topicField(fields, "authors", "作者", item.authors, 300);
        topicField(fields, "lecture_id", "关联讲座", item.lecture_id, null,
          [["", "无"], ...topic.lectures.map(lecture => [lecture.id, lecture.title])]);
      } else {
        enablePaperLookup(fields, topic);
      }
    }
    if (kind === "node") {
      const excluded = new Set([item?.id]);
      for (const id of excluded) for (const node of topic.nodes) if (node.parent === id) excluded.add(node.id);
      topicField(fields, "parent", "上级节点", item?.parent || parent, null,
        [["", "课题根节点"], ...topic.nodes.filter(node => !excluded.has(node.id)).map(node => [node.id, node.title])]);
    }
    if (kind === "task") {
      topicField(fields, "node_id", "对应导图节点", item ? linkedNodeId(topic, item) : "", null,
        [["", "无"], ...topic.nodes.filter(node => !node.section).map(node => [node.id, node.title])]);
    }
    if (kind !== "paper" || item) topicField(fields, "note", "笔记", item?.note, 1800);
    if (kind === "node" && !item?.section) {
      topicField(fields, "study_step", "建议学习动作", item?.study_step, 400);
    }
  }
  $("topic-editor-heading").textContent = heading;
  $("topic-child").hidden = kind !== "node" || !item;
  $("topic-remove").hidden = !["node", "task", "paper"].includes(kind) || !item;
  const references = $("topic-editor-references");
  references.replaceChildren();
  if (item?.refs?.length) references.append(element("h3", "关联讲座与论文"), topicSources(topic, item.refs, item.evidence));
  if (kind === "node" && item?.related?.length) {
    const linked = topic.nodes.filter(node => item.related.includes(node.id));
    if (linked.length) {
      const links = element("ul", null, "topic-references");
      for (const node of linked) {
        const entry = element("li");
        entry.append(topicButton(node.title, () => openTopicEditor("node", node)));
        links.append(entry);
      }
      references.append(element("h3", "相关节点"), links);
    }
  }
  updateNodeTaskButton(topic, kind === "node" ? item : null);
  topicMessage("topic-editor-status", "");
  if (!dialog.open) dialog.showModal();
  fields.querySelector("input")?.focus();
}

function updateNodeTaskButton(topic, node) {
  const button = $("topic-node-task");
  if (!button) return;
  button.hidden = !node || Boolean(node.section);
  const progress = node && nodeProgress(topic).get(node.id);
  button.disabled = Boolean(progress);
  button.textContent = progress === "done" ? "已学" : progress ? "已加入待办" : "加入学习待办";
}

function bindTopicWorkspace() {
  $("topic-create").addEventListener("click", () => openTopicEditor("create"));
  $("topic-example").addEventListener("click", event => topicAction(event.currentTarget, "topic-page-status", async () => {
    const { topic } = await topicPost("/api/topics/example", {});
    rememberTopic(topic);
    topicWorkspace.selected = topic.id;
    topicWorkspace.tab = "materials";
    topicWorkspace.focusedNode = "";
    $("topic-task-filter").value = "all";
    renderTopicWorkspace();
    $("topic-list").querySelector('[aria-pressed="true"]')?.focus();
  }));
  $("topic-rename").addEventListener("click", () => openTopicEditor("rename", currentTopic()));
  $("topic-delete").addEventListener("click", event => {
    const topic = currentTopic();
    if (!window.confirm(`删除课题「${topic.name}」及其导图、笔记和待办？此操作不可恢复。`)) return;
    topicAction(event.currentTarget, "topic-page-status", async () => {
      await topicPost(`/api/topics/${encodeURIComponent(topic.id)}`, { operation: "delete" });
      topicWorkspace.topics = topicWorkspace.topics.filter(record => record.id !== topic.id);
      if (topicWorkspace.selected === topic.id) {
        topicWorkspace.selected = topicWorkspace.topics[0]?.id || "";
        topicWorkspace.tab = "materials";
      }
      renderTopicWorkspace();
    });
  });
  $("topic-paper").addEventListener("click", () => openTopicEditor("paper"));
  $("topic-node").addEventListener("click", () => openTopicEditor("node"));
  $("topic-task").addEventListener("click", () => openTopicEditor("task"));
  $("topic-find").addEventListener("click", () => {
    document.querySelector('[data-view="discovery"]').click();
    window.scrollTo(0, 0);
  });
  $("topic-child").addEventListener("click", () => openTopicEditor("node", null, topicWorkspace.editor.item.id));
  $("topic-node-task")?.addEventListener("click", async event => {
    const { item, topicId } = topicWorkspace.editor;
    await topicAction(event.currentTarget, "topic-editor-status", async () => {
      await saveTopicChange(topicId, { operation: "task.from_node", id: item.id });
      if (topicWorkspace.editor.item === item) topicMessage("topic-editor-status", "已加入「学习待办」。");
    });
    const { kind, item: active } = topicWorkspace.editor;
    updateNodeTaskButton(currentTopic(), kind === "node" ? active : null);
  });
  $("topic-task-filter").addEventListener("change", () => renderTopicTasks(currentTopic()));
  $("topic-study-order")?.addEventListener("click", async event => {
    const target = currentTopic().id;
    topicWorkspace.ordering = true;
    try {
      await topicAction(event.currentTarget, "topic-page-status", async () => {
        const result = await topicPost(`/api/topics/${encodeURIComponent(target)}/study-order`, {});
        rememberTopic(result.topic);
        if (topicWorkspace.selected === target) {
          $("topic-study-route").open = true;
          topicMessage("topic-page-status", result.reused ? "已加载本课题的学习顺序。"
            : `已排列 ${result.topic.study_order.steps.length} 个知识节点。`);
        }
      });
    } finally {
      topicWorkspace.ordering = false;
      renderTopicWorkspace();
    }
  });
  for (const button of document.querySelectorAll("[data-topic-tab]")) {
    button.addEventListener("click", () => {
      topicWorkspace.tab = button.dataset.topicTab;
      renderTopicWorkspace();
    });
  }
  for (const [id, mode] of [["topic-generate", "local"], ["topic-ai", "ai"]]) {
    $(id).addEventListener("click", async event => {
      const target = currentTopic().id;
      topicWorkspace.generating = true;
      renderTopicWorkspace();
      try {
        await topicAction(event.currentTarget, "topic-page-status", async () => {
          const data = await topicPost(`/api/topics/${encodeURIComponent(target)}/generate`, { mode });
          rememberTopic(data.topic);
          if (topicWorkspace.selected === target) {
            topicWorkspace.tab = "map";
            const message = data.reused ? "已用当前资料进行过 AI 整理。"
              : mode === "ai" ? `新增 ${data.added.nodes} 个导图节点。打开节点可查看依据或加入待办。`
              : `新增 ${data.added.nodes} 个节点、${data.added.tasks} 项待办。`;
            topicMessage("topic-page-status", message);
          }
        });
      } finally {
        topicWorkspace.generating = false;
        renderTopicWorkspace();
      }
    });
  }
  $("topic-destination").addEventListener("change", updateTopicDestination);
  $("topic-picker-form").addEventListener("submit", event => {
    event.preventDefault();
    const picker = topicWorkspace.picker;
    const selected = $("topic-destination").value;
    const name = $("topic-picker-name").value;
    topicAction(event.submitter, "topic-picker-status", async () => {
      const payload = { lecture_id: picker.lectureId, paper: picker.paper };
      const response = selected
        ? await topicPost(`/api/topics/${encodeURIComponent(selected)}`, { operation: "materials.add", ...payload })
        : await topicPost("/api/topics", { name, ...payload });
      rememberTopic(response.topic);
      topicWorkspace.selected = response.topic.id;
      topicWorkspace.tab = "materials";
      renderTopicWorkspace();
      if (topicWorkspace.picker !== picker) return;
      $("topic-picker").close();
      const message = `已加入「${response.topic.name}」。`;
      if ($("detail").open) topicMessage("topic-detail-status", message);
      else showNotice(message);
    });
  });
  $("topic-editor-form").addEventListener("submit", event => {
    event.preventDefault();
    const { kind, item, topicId, paperCandidate } = topicWorkspace.editor;
    const fields = Object.fromEntries(new FormData(event.currentTarget));
    topicAction(event.submitter, "topic-editor-status", async () => {
      if (kind === "create") {
        const { topic } = await topicPost("/api/topics", fields);
        rememberTopic(topic);
        topicWorkspace.selected = topic.id;
        topicWorkspace.tab = "materials";
        renderTopicWorkspace();
      } else if (kind === "paper" && !item) {
        const metadata = paperCandidate?.title === fields.title && paperCandidate?.url === fields.url ? paperCandidate : {};
        await saveTopicChange(topicId, { operation: "materials.add", paper: { ...metadata, ...fields } });
      } else {
        const operation = kind === "rename" ? kind : `${kind}.${item ? "edit" : "add"}`;
        await saveTopicChange(topicId, { operation, id: item?.id, ...fields });
      }
      $("topic-editor").close();
    });
  });
  $("topic-remove").addEventListener("click", event => {
    const { kind, item, topicId } = topicWorkspace.editor;
    if (!window.confirm(`移除「${item.title}」？`)) return;
    topicAction(event.currentTarget, "topic-editor-status", async () => {
      await saveTopicChange(topicId, { operation: `${kind}.remove`, id: item.id });
      $("topic-editor").close();
    });
  });
}
