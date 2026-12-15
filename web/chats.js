// Only the selected ID is kept in browser storage. PostgreSQL owns the history.
const chatKey = "career-assistant.chat";
const hint = $("messages").querySelector(".hint");
const drafts = new Map();
let currentChat = null;
let lastTurn = 0;
let shareRequired = false;
let view = 0;
let listRequest = 0;
let listTimer;
let turnTimer;
let submitting = false;
let editing;

function rememberChat(id) {
  currentChat = id;
  try {
    sessionStorage.setItem(chatKey, id || "");
    localStorage.setItem(chatKey, id || "");
  } catch {}
  for (const row of $("chat-list").children) row.classList.toggle("current", row.dataset.id === id);
}

function chatState(pending, message, runningId = 0) {
  busy = pending;
  $("stop-turn").hidden=!runningId;
  $("stop-turn").dataset.turn=String(runningId);
  $("chat-engine").disabled=pending;
  $("send").disabled = pending;
  $("chat-status").textContent = message;
}

function beginView(id) {
  clearTimeout(turnTimer);
  view++;
  if (currentChat !== id) {
    if ($("input").value) drafts.set(currentChat, $("input").value);
    else drafts.delete(currentChat);
    $("input").value = drafts.get(id) || "";
  }
  rememberChat(id);
  lastTurn = 0;
  shareRequired = false;
  $("messages").replaceChildren();
  hideError();
  return view;
}

function newChat() {
  if (submitting) return;
  beginView(null);
  $("chat-engine").value="";
  $("chat-title").textContent = "Новый чат";
  $("messages").append(hint);
  chatState(false, "Память в пределах этого чата");
  $("input").focus({preventScroll:true});
}

function button(label, text, action) {
  const b = document.createElement("button");
  b.type = "button";
  b.title = label;
  b.setAttribute("aria-label", label);
  b.textContent = text;
  b.onclick = action;
  return b;
}

async function listChats() {
  const token = ++listRequest;
  clearTimeout(listTimer);
  try {
    const q = $("chat-search").value.trim();
    const rows = await request("GET", "/chats" + (q ? "?q=" + encodeURIComponent(q) : ""));
    if (token !== listRequest) return;
    $("chat-list").replaceChildren();
    $("chats-empty").textContent = q ? "Совпадений нет" : "Напишите первое сообщение, чтобы сохранить чат.";
    $("chats-empty").classList.toggle("hidden", rows.length > 0);
    for (const row of rows) {
      const item = document.createElement("li");
      item.dataset.id = row.id;
      item.classList.toggle("current", row.id === currentChat);
      const open = button(row.title, "", () => {
        openChat(row.id);
        if (matchMedia("(max-width:800px)").matches) document.querySelector(".chat").scrollIntoView();
      });
      open.className = "open-chat";
      const title = document.createElement("strong");
      title.textContent = row.title;
      const preview = document.createElement("span");
      preview.textContent = row.running ? "Агент отвечает…" : row.preview;
      const when = document.createElement("small");
      when.textContent = new Date(row.updated_at).toLocaleString("ru-RU", {
        day:"numeric", month:"short", hour:"2-digit", minute:"2-digit"
      }) + " · " + row.model;
      open.append(title, preview, when);
      const rename = button("Переименовать чат", "✎", () => editChat(row, false));
      const remove = button("Удалить чат", "×", () => editChat(row, true));
      remove.disabled = row.running;
      item.append(open, rename, remove);
      $("chat-list").append(item);
    }
    if (rows.some(row => row.running)) listTimer = setTimeout(listChats, 3000);
  } catch (e) { if (token === listRequest) showError(e.message); }
}

function editChat(row, remove) {
  editing = {id:row.id, remove};
  $("action-title").textContent = remove ? "Удалить чат «" + row.title + "»?" : "Название чата";
  $("rename-chat").value = row.title;
  $("rename-chat").hidden = $("rename-chat").disabled = remove;
  $("delete-notice").hidden = !remove;
  $("accept-action").textContent = remove ? "Удалить" : "Сохранить";
  $("accept-action").classList.toggle("danger", remove);
  $("chat-action").showModal();
  if (!remove) $("rename-chat").select();
}
$("cancel-action").onclick = () => $("chat-action").close();
$("action-form").onsubmit = async e => {
  e.preventDefault();
  const {id, remove} = editing;
  const title = $("rename-chat").value.trim();
  if (!remove && !title) return $("rename-chat").focus();
  $("accept-action").disabled = true;
  try {
    await request(remove ? "DELETE" : "PATCH", "/chats/" + id, remove ? undefined : {title});
    if (remove) drafts.delete(id);
    if (id === currentChat) {
      if (remove) { $("input").value = ""; newChat(); }
      else $("chat-title").textContent = title;
    }
    listChats();
  } catch (err) { showError(err.message); }
  finally { $("accept-action").disabled = false; $("chat-action").close(); }
};

function drawSearchReport(tool,report){
  const summary=tool.querySelector("summary");
  summary.textContent="Поиск по сайтам · "+report.count+" карточек после удаления дублей";
  const details=document.createElement("div");
  details.className="search-results";
  const sources=Object.entries(report.sources);
  tool.open=sources.length<=12;
  for(const [name,n] of sources){
    const row=document.createElement("div");
    row.textContent=name+" · "+n;
    if(typeof n==="string")row.className="unavailable";
    details.append(row);
  }
  function link(label,url){
    if(!/^https:\/\//i.test(url))return;
    const a=document.createElement("a");
    a.href=url;
    a.textContent=label;
    a.target="_blank";
    a.rel="noopener noreferrer";
    details.append(a);
  }
  for(const [source,job] of Object.entries(report.examples)){
    link(source+" · #"+job.id+" "+job.title+" · "+job.company+" ↗",job.url);
  }
  for(const ref of report.links){
    link("Веб-поиск · "+ref.title+" ↗",ref.url);
  }
  tool.querySelector("pre").replaceWith(details);
}

function drawTurn(turn) {
  addBubble("user", turn.question);
  const tools = [];
  for (const event of turn.events) {
    if (event.type === "text" && event.text.trim()) {
      const bubble = addBubble("assistant");
      bubble.replaceChildren(render(event.text.trim()));
    } else if (event.type === "tool_call") {
      tools.push(addTool(event));
    } else if (event.type === "tool_result") {
      const tool = tools.shift();
      if (tool && event.report) drawSearchReport(tool,event.report);
      else if (tool) tool.querySelector("pre").textContent = event.output;
    }
  }
  if (turn.error) {
    const error = addBubble("assistant", turn.error + " ");
    error.classList.add("chat-failure");
    error.append(button("Вставить запрос в поле ввода", "Повторить", () => {
      $("input").value = turn.question;
      $("input").focus();
    }));
  }
}

async function readTurns(id, token, initial = false) {
  if (token !== view) return;
  try {
    const data = await request("GET", "/chats/" + id + "?after=" + lastTurn);
    if (token !== view) return;
    const container = $("messages");
    const scroll = container.scrollTop;
    const follow = initial || container.scrollHeight - scroll - container.clientHeight < 90;
    container.querySelectorAll(".in-progress").forEach(node => node.remove());
    $("chat-title").textContent = data.title;
    shareRequired = data.confirm;
    if(data.local_model && ![...$("chat-engine").options].some(o=>o.value===data.local_model))$("chat-engine").add(new Option(data.local_model,data.local_model));
    $("chat-engine").value=data.local_model||"";
    for (const turn of data.turns) {
      const offset = container.children.length;
      drawTurn(turn);
      if (turn.running) {
        for (const node of [...container.children].slice(offset)) node.classList.add("in-progress");
      } else {
        lastTurn = turn.id;
        if (!initial && turn.events.some(e => e.type === "tool_result" && e.name === "add_application")) loadApplications();
      }
    }
    if (follow) scrollDown();
    else container.scrollTop = scroll;
    const pending = Boolean(data.turns.at(-1)?.running);
    chatState(pending, pending ? "Агент отвечает…" : shareRequired ?
      "Для продолжения через другой API потребуется подтверждение" : "Сохранено · Память в пределах этого чата", pending ? data.turns.at(-1).id : 0);
    if (pending) turnTimer = setTimeout(() => readTurns(id, token), 550);
    else listChats();
  } catch (e) {
    if (token !== view) return;
    if (e.message.includes("→ 404")) { newChat(); listChats(); return; }
    if (/→ 4\d\d/.test(e.message)) { newChat(); showError(e.message); return; }
    chatState(true, "Восстанавливаем соединение…");
    turnTimer = setTimeout(() => readTurns(id,token,initial), 3000);
  }
}

function openChat(id) {
  if (submitting) return;
  const token = beginView(id);
  $("chat-title").textContent = "Открываем чат…";
  chatState(true, "Загрузка истории");
  return readTurns(id, token, true);
}

async function send(text) {
  if (busy || submitting || !text.trim()) return;
  if (shareRequired && !$("chat-engine").value && !confirm("Передать выбранному API последние сообщения и подходящие фрагменты истории этого чата?")) return;
  const first = !currentChat;
  const id = currentChat || crypto.randomUUID();
  submitting = true;
  hideError();
  chatState(true, "Сохраняем сообщение…");
  rememberChat(id);
  try {
    await request("POST", "/chats/" + id + "/messages", {
      text, new:first, last_id:lastTurn, share_history:shareRequired,local_model:$("chat-engine").value
    });
    if ($("input").value === text) $("input").value = "";
    drafts.delete(first ? null : id);
    listChats();
    readTurns(id, view, true);
  } catch (e) {
    if (first) rememberChat(null);
    if (!$("input").value) $("input").value = text;
    chatState(false, "Сообщение не отправлено");
    showError(e.message);
    listChats();
  } finally { submitting = false; }
}

$("chat-form").onsubmit = e => { e.preventDefault(); send($("input").value); };
$("input").onkeydown = e => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    $("chat-form").requestSubmit();
  }
};
hint.querySelectorAll(".prompt").forEach(b => b.onclick = () => send(b.textContent));
$("chat-search").oninput = () => {
  clearTimeout(listTimer);
  listTimer = setTimeout(listChats, 180);
};
$("new-chat").onclick = $("new-dialog").onclick = () => {
  newChat();
  if (matchMedia("(max-width:800px)").matches) document.querySelector(".chat").scrollIntoView();
};
document.querySelector('[data-tab="chats"]').addEventListener("click", listChats);
let restoredChat;
try { restoredChat = sessionStorage.getItem(chatKey) ?? localStorage.getItem(chatKey); } catch {}
if (/^[0-9a-f-]{36}$/i.test(restoredChat || "")) openChat(restoredChat);
else newChat();
listChats();

$("stop-turn").onclick=()=>guard(async()=>{
  const id=currentChat, turn=Number($("stop-turn").dataset.turn);
  if(!id || !turn)return;
  await request("POST","/chats/"+id+"/stop?turn="+turn,{});
  if(id===currentChat && busy)$("chat-status").textContent="Останавливаем…";
}, $("stop-turn"));
