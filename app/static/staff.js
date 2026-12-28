"use strict";

const $ = (id) => document.getElementById(id);
const POLL_MS = 4000;
let openId = null;
let shown = ""; // what the message list currently shows, to avoid redrawing for nothing
const drafts = {};

// ---------------------------------------------------------------- helpers

async function api(path, body) {
  const options = body === undefined ? {} : {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  };
  let response;
  try {
    response = await fetch("/api" + path, options);
  } catch {
    throw new Error("No connection. Trying again…");
  }
  const data = await response.json().catch(() => ({}));
  if (response.status === 401 && path !== "/login") showLogin();
  if (!response.ok) {
    const detail = typeof data.detail === "string" ? data.detail : "Something went wrong.";
    throw Object.assign(new Error(detail), { status: response.status });
  }
  return data;
}

function problem(text) {
  $("problem").textContent = text || "";
  $("problem").hidden = !text;
}

// Text only, never HTML: these are words typed by strangers.
function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function when(seconds) {
  const date = new Date(seconds * 1000);
  const time = date.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  if (date.toDateString() === new Date().toDateString()) return time;
  return date.toLocaleDateString([], { day: "numeric", month: "short" }) + ", " + time;
}

const label = (chat) => chat.name || chat.phone;

// ---------------------------------------------------------------- login

function showLogin() {
  $("app").hidden = true;
  $("login").hidden = false;
}

function showApp() {
  $("login").hidden = true;
  $("app").hidden = false;
  openFromAddress();
}

$("login").addEventListener("submit", async (event) => {
  event.preventDefault();
  $("login-error").textContent = "";
  try {
    await api("/login", { name: $("login-name").value, password: $("login-password").value });
    $("login-password").value = "";
    showApp();
  } catch (error) {
    $("login-error").textContent = error.message;
  }
});

$("logout").addEventListener("click", async () => {
  await api("/logout", {}).catch(() => {});
  $("chats").replaceChildren();
  $("messages").replaceChildren();
  shown = "";
  showLogin();
});

// ---------------------------------------------------------------- list of chats

function drawChats(chats) {
  const rows = chats.map((chat) => {
    const button = el("button");
    button.type = "button";
    button.dataset.id = chat.id;
    button.setAttribute("aria-current", String(chat.id === openId));
    button.append(el("span", "name", label(chat)));
    button.append(el("span", "when", chat.last ? when(chat.last.at) : ""));
    const from = { bot: "Bot: ", staff: "Staff: " }[chat.last?.sender] || "";
    button.append(el("span", "preview", chat.last ? from + chat.last.text : ""));
    button.append(el("span", "flag", chat.needs_reply ? "Needs reply" : ""));
    button.addEventListener("click", () => { location.hash = chat.id; });
    const row = el("li");
    row.append(button);
    return row;
  });
  const focused = document.activeElement?.dataset?.id;
  $("chats").replaceChildren(...rows);
  if (focused) $("chats").querySelector(`[data-id="${focused}"]`)?.focus();
  $("no-chats").hidden = chats.length > 0;
}

// ---------------------------------------------------------------- one chat

function drawChat(chat) {
  $("chat-name").textContent = label(chat);
  $("chat-phone").textContent = chat.name ? chat.phone : "";
  $("done").hidden = !chat.needs_reply;
  $("bot").textContent = chat.bot_on ? "Turn bot off" : "Turn bot on";
  $("bot").className = chat.bot_on ? "quiet" : "";
  $("bot").dataset.on = chat.bot_on;
  $("bot-note").textContent = chat.bot_on
    ? "The bot is answering this chat."
    : chat.bot_back_at
      ? `The bot is quiet until ${when(chat.bot_back_at)}, because staff replied.`
      : "The bot is off for this chat.";
  $("text").disabled = $("send").disabled = !chat.can_reply;
  $("text").placeholder = chat.can_reply
    ? "Message to the customer"
    : "WhatsApp only allows replies within 24 hours of the customer's last message";

  const now = JSON.stringify([chat.id, chat.messages]);
  if (now === shown) return;
  shown = now;
  const box = $("messages");
  const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 80;
  const sameChat = box.dataset.id === String(chat.id);
  box.dataset.id = chat.id;
  box.replaceChildren(...chat.messages.map((message) => {
    const failed = message.status === "failed";
    const bubble = el("div", `message ${message.sender}${failed ? " failed" : ""}`);
    const who = { customer: "Customer", bot: "Bot", staff: message.staff_name || "Staff" };
    const status = failed ? "not delivered" : message.status;
    const facts = [who[message.sender], when(message.at), status].filter(Boolean);
    bubble.append(el("p", "", message.text), el("small", "", facts.join(" · ")));
    return bubble;
  }));
  if (atBottom || !sameChat) box.scrollTop = box.scrollHeight;
}

function openFromAddress() {
  if (openId) drafts[openId] = $("text").value;
  openId = Number(location.hash.slice(1)) || null;
  $("text").value = drafts[openId] || "";
  $("app").classList.toggle("reading", openId !== null);
  $("pick").hidden = openId !== null;
  $("open").hidden = true;
  refresh();
}

window.addEventListener("hashchange", openFromAddress);
$("back").addEventListener("click", () => { location.hash = ""; });

$("reply").addEventListener("submit", async (event) => {
  event.preventDefault();
  const text = $("text").value.trim();
  const id = openId;
  if (!text || $("send").disabled) return;
  $("send").disabled = true;
  try {
    await api(`/chats/${id}/messages`, { text });
    drafts[id] = "";
    if (openId === id) $("text").value = "";
    problem("");
  } catch (error) {
    problem(error.message); // the text stays in the box, so nothing is lost
  }
  $("send").disabled = false;
  await refresh(true);
});

$("text").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) $("reply").requestSubmit();
});

async function act(path, body) {
  try {
    await api(`/chats/${openId}${path}`, body);
    problem("");
  } catch (error) {
    problem(error.message);
  }
  await refresh(true);
}
$("bot").addEventListener("click", () => act("/bot", { on: $("bot").dataset.on !== "true" }));
$("done").addEventListener("click", () => act("/done", {}));

// ---------------------------------------------------------------- keeping it fresh

async function refresh(keepProblem = false) {
  if ($("app").hidden) return;
  const id = openId;
  try {
    const [chats, chat] = await Promise.all([api("/chats"), id ? api(`/chats/${id}`) : null]);
    drawChats(chats);
    if (chat && id === openId) {
      drawChat(chat);
      $("open").hidden = false;
    }
    if (!keepProblem) problem("");
  } catch (error) {
    if (error.status === 404) location.hash = "";
    else if (error.status !== 401) problem(error.message);
  }
}

setInterval(() => { if (!document.hidden) refresh(); }, POLL_MS);
document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });

api("/me").then(showApp, showLogin);
