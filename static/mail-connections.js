"use strict";

let mailConnections = [];
let automaticMailAvailable = false;
const mailTime = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false,
});

function mailDates() {
  return { start_date: $("mail-start").value, end_date: $("mail-end").value };
}

async function refreshReceivedLectures() {
  setSource(await call("/api/lectures"));
  await renderMail();
}

async function changeMailConnection(button, connection, data) {
  await topicAction(button, "mail-connection-status", async () => {
    const result = await topicPost(`/api/mail/connections/${encodeURIComponent(connection.id)}`, data);
    renderMailConnections(result.connections);
    if (data.operation === "sync") {
      await refreshReceivedLectures();
      topicMessage("mail-connection-status", `同步完成，新增 ${result.added} 条通知。`);
    }
  });
}

function renderMailConnections(records) {
  mailConnections = records;
  const list = $("mail-connection-list");
  list.replaceChildren(...records.map(connection => {
    const row = element("div", null, "saved-mail-row");
    const detail = element("div");
    detail.append(element("strong", connection.address));
    const provider = connection.provider === "sustech" ? "南科大邮箱" : "QQ 邮箱";
    const last = connection.last_sync ? ` · 上次同步 ${mailTime.format(new Date(connection.last_sync))}` : "";
    detail.append(element("p", provider + last, "muted"));
    const schedule = connection.automatic
      ? `每 15 分钟自动同步 · 下次约 ${mailTime.format(new Date(connection.next_sync_at * 1000))}`
      : "自动同步已关闭";
    detail.append(element("p", schedule, "muted"));
    if (connection.error) detail.append(element("p", connection.error, "error"));

    const actions = element("div", null, "topic-actions");
    const sync = topicButton("立即同步", event => changeMailConnection(event.currentTarget,
      connection, { operation: "sync", ...mailDates() }), "button secondary");
    const toggle = topicButton(connection.automatic ? "关闭自动同步" : "开启 15 分钟自动同步", event =>
      changeMailConnection(event.currentTarget, connection, { operation: "automatic", enabled: !connection.automatic }), "button secondary");
    toggle.setAttribute("aria-pressed", String(connection.automatic));
    toggle.disabled = !automaticMailAvailable && !connection.automatic;
    if (toggle.disabled) toggle.title = "自动同步服务暂不可用";
    const disconnect = topicButton("断开", event => {
      if (window.confirm(`断开 ${connection.address}？已同步的讲座会保留。`)) {
        changeMailConnection(event.currentTarget, connection, { operation: "disconnect" });
      }
    });
    actions.append(sync, toggle, disconnect);
    row.append(detail, actions);
    return row;
  }));
  if (!records.length) list.append(element("p", "请在下方连接 QQ 或南科大邮箱。", "muted"));
}

async function loadMailConnections(refresh = false) {
  if (!$("mail-connections")) return;
  const { connections, automatic_available } = await call("/api/mail/connections");
  const newMail = connections.some(connection => connection.last_sync !==
    mailConnections.find(old => old.id === connection.id)?.last_sync);
  if (automaticMailAvailable !== automatic_available || JSON.stringify(mailConnections) !== JSON.stringify(connections)
      || !$("mail-connection-list").dataset.loaded) {
    automaticMailAvailable = automatic_available;
    renderMailConnections(connections);
    $("mail-connection-list").dataset.loaded = "true";
  }
  if (refresh && newMail) await refreshReceivedLectures();
}

function bindPersonalMail() {
  $("personal-mail").addEventListener("submit", event => {
    event.preventDefault();
    const form = event.currentTarget;
    const data = Object.fromEntries(new FormData(form));
    data.verify_only = event.submitter.value === "verify";
    data.remember = Boolean($("mail-connections"));
    topicAction(event.submitter, "personal-mail-status", async () => {
      const result = await topicPost("/api/mail/connect", data);
      if (!data.verify_only) {
        await loadMailConnections();
        await refreshReceivedLectures();
      }
      const message = data.verify_only ? "连接验证成功。" : `${data.remember ? "已连接。 " : ""}同步完成，新增 ${result.added} 条通知。`;
      topicMessage("personal-mail-status", message);
    }).finally(() => form.elements.code.value = "");
  });
  if ($("mail-connections")) {
    setInterval(() => {
      if (!$("mail").hidden && document.visibilityState === "visible" && mailConnections.some(row => row.automatic)) {
        loadMailConnections(true).catch(error => topicMessage("mail-connection-status", error.message, true));
      }
    }, 60000);
  }
}
