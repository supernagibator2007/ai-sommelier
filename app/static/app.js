"use strict";
const $ = id => document.getElementById(id);
const store = localStorage;
let uid = store.getItem("wine.user"), cid = store.getItem("wine.chat");
let me, chat, page = "chat", busy = false, timer;
const names = {F:"Сочетание с блюдом", T:"Вкус", S:"Сходство", P:"Личный профиль", C:"Повод", R:"Рейтинг"};
const fields = {color:"Цвет", sweetness:"Сахар", region:"Регион", grapes:"Сорта", levels:"Вкус", descriptors:"Другие предпочтения"};
const axes = {body:"Плотность", acidity:"Кислотность", tannin_intensity:"Терпкость"};
const events = {like:"Нравится", dislike:"Не нравится", preference:"Предпочтение", view:"Просмотр"};

function node(tag, text, cls) {
  const el = document.createElement(tag);
  if (text != null) el.textContent = text;
  if (cls) el.className = cls;
  return el;
}
function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const use = document.createElementNS(svg.namespaceURI, "use");
  use.setAttribute("href", "#" + name);
  svg.setAttribute("aria-hidden", "true");
  svg.append(use);
  return svg;
}
function button(label, fn, cls, symbol) {
  const b = node("button", symbol ? null : label, cls);
  if (symbol) {
    b.append(icon(symbol));
    b.title = label;
    b.setAttribute("aria-label", label);
  }
  b.onclick = () => { if (!busy) fn(); };
  return b;
}
function notice(msg) {
  clearTimeout(timer);
  $("notice").textContent = msg;
  $("notice").hidden = false;
  timer = setTimeout(() => $("notice").hidden = true, 5500);
}
async function api(path, body, method, user = uid) {
  const headers = user ? {"X-User-ID":user} : {};
  if (body) headers["Content-Type"] = "application/json";
  const r = await fetch("/api/" + path, {method:method || (body ? "POST" : "GET"),
    headers, body:body ? JSON.stringify(body) : undefined, cache:"no-store"});
  if (!r.ok) {
    const data = await r.json().catch(() => ({}));
    const error = new Error(data.detail || "Ошибка сервера. Попробуйте ещё раз.");
    error.status = r.status;
    throw error;
  }
  return r.json();
}
async function task(fn) {
  if (busy) return;
  busy = true;
  $("notice").hidden = true;
  $("shell").setAttribute("aria-busy","true");
  $("form").querySelector("button").disabled = $("accept").disabled = true;
  try { await fn(); }
  catch (e) { notice(e.message === "Failed to fetch" ? "Сервер недоступен. Проверьте запуск приложения." : e.message); }
  finally {
    busy = false;
    $("shell").removeAttribute("aria-busy");
    $("form").querySelector("button").disabled = $("accept").disabled = false;
  }
}
function promptValue(heading, label, confirm, fn) {
  $("heading").textContent = heading;
  $("label").textContent = label;
  $("value").value = "";
  $("confirm").textContent = confirm;
  $("details").onsubmit = e => {
    e.preventDefault();
    $("modal").close();
    fn($("value").value.trim());
  };
  $("modal").showModal();
  $("value").focus();
}
$("cancel").onclick = () => $("modal").close();
function switchUser(id) {
  return task(async () => {
    const account = await api("me", null, "GET", id);
    uid = id;
    me = account;
    store.setItem("wine.user", uid);
    await openChat(me.chats[0]?.id);
  });
}
async function enter() {
  if (!uid) {
    uid = (await api("users", {})).id;
    store.setItem("wine.user", uid);
  }
  try { me = await api("me"); }
  catch (error) {
    if (![400,422].includes(error.status)) throw error;
    $("gateInfo").textContent = "Сохранённый профиль не найден в этой базе.";
    $("accept").textContent = "Создать новый профиль";
    $("accept").onclick = () => {
      uid = null;
      store.removeItem("wine.user");
      task(enter);
    };
    return;
  }
  await openChat(me.chats.find(c => c.id === cid)?.id || me.chats[0]?.id);
}
$("accept").onclick = () => task(async () => {
  store.setItem("wine.adult","yes");
  await enter();
});
$("decline").onclick = () => {
  if (busy) return;
  store.removeItem("wine.adult");
  $("gateInfo").textContent = "Подбор вина доступен только совершеннолетним.";
  $("accept").hidden = $("decline").hidden = true;
};
$("menu").onclick = () => $("shell").classList.toggle("open");
$("shade").onclick = () => $("shell").classList.remove("open");
document.addEventListener("keydown", e => { if (e.key === "Escape") $("shade").click(); });

function sidebar() {
  $("shell").classList.remove("open");
  $("count").textContent = me.favorites.length || "";
  for (const id of ["saved","profile"]) $(id).classList.toggle("active", page === id);
  $("history").replaceChildren();
  if (!me.chats.length) $("history").append(node("small","Здесь появятся ваши диалоги"));
  for (const c of me.chats) {
    const btn = button(c.title, () => task(() => openChat(c.id)), page === "chat" && cid === c.id ? "active" : "");
    btn.title = c.title;
    $("history").append(btn);
  }
}
function screen(title, empty = false) {
  sidebar();
  $("surface").classList.toggle("start", empty);
  $("compose").hidden = page !== "chat";
  $("title").textContent = title;
  $("reset").hidden = page !== "chat" || empty;
  const wrap = node("section", null, "wrap");
  $("feed").replaceChildren(wrap);
  $("feed").scrollTop = 0;
  return wrap;
}
async function openChat(id) {
  const data = id ? await api("chats/" + id) : {messages:[],options:{}};
  chat = data;
  cid = id;
  page = "chat";
  if (id) store.setItem("wine.chat", id);
  else store.removeItem("wine.chat");
  $("text").value = "";
  $("gate").hidden = true;
  $("shell").hidden = false;
  renderChat();
}
$("new").onclick = () => task(() => openChat(null));
$("reset").onclick = () => { if (!busy) submit("Сбросить условия",{action:"reset"}); };
function controls(action, extra = {}) {
  const title = {more:"Ещё " + extra.count, compare:"Сравнить", similar:"Похожие",
    relax:"Снять ограничение на " + chat.options[extra.field], choose:"Выбери сам"}[action];
  return button(title, () => submit(title, {action,...extra}));
}
function renderChat(keepPosition=false) {
  const old = $("feed").scrollTop;
  const list = chat.messages;
  const wrap = screen(me.chats.find(c => c.id === cid)?.title || "Новый диалог", !list.length);
  const latest = list.filter(m => m.recommendations.length).at(-1);
  for (const m of list) {
    if (m.role === "user") {
      wrap.append(node("div", m.content, "bubble mine"));
      continue;
    }
    const block = node("article",null,"answer");
    const tag = node("div","Сомелье","sender");
    tag.prepend(icon("glass"));
    block.append(tag);
    const parts = m.content.split("\n\n");
    if (!m.recommendations.length) block.append(node("div",m.content,"bubble"));
    else {
      block.append(node("div",parts.shift(),"bubble"));
      const grid = node("div",null,"grid");
      m.recommendations.forEach((wine,i) => grid.append(card(wine,i+1,m.id,m === latest && chat.size > 0)));
      block.append(grid);
      for (const part of parts) block.append(node("p",part,"sub"));
    }
    wrap.append(block);
  }
  if (chat.filters && Object.keys(chat.filters).length) {
    const filterNames = {...fields, min_price:"Цена от",max_price:"Цена до", in_stock:"В наличии",
      food:"Блюдо",food_required:"Блюдо обязательно",tannin_min:"Терпкость от",tannin_max:"Терпкость до",
      semantic_query:"Пожелания",avoid_query:"Избегать",recipient:"Для кого",occasion:"Повод",
      exclude_regions:"Исключённые регионы",exclude_grapes:"Исключённые сорта",exclude_colors:"Исключённые цвета",...axes};
    const recipients = {self:"для себя",gift:"подарок",group:"компания",other:"для другого человека"};
    const box = node("details",null,"sub");
    box.append(node("summary","Текущие условия"));
    for (const [k,v] of Object.entries(chat.filters)) {
      const value = k === "recipient" ? recipients[v] : typeof v === "boolean" ? (v ? "да":"нет") :
        Array.isArray(v) ? v.join(", ") : v;
      box.append(node("div",(filterNames[k] || k) + " · " + value + (k.endsWith("_price")?" ₽":"")));
    }
    wrap.append(box);
  }
  const actions = node("div",null,"actions");
  for (const field of Object.keys(chat.options)) actions.append(controls("relax",{field}));
  if (chat.question) actions.append(controls("choose"));
  if (chat.size) {
    actions.append(controls("more",{count:3}),controls("more",{count:10}));
    if (chat.size > 1) actions.append(controls("compare"));
  }
  wrap.append(actions);
  if (keepPosition) $("feed").scrollTop = old;
  else wrap.querySelector(".answer:last-of-type")?.scrollIntoView({block:"start"});
}
function source(w) {
  if (!w.source) return "Источник цены и остатка неизвестен";
  return ["offers.csv","offers_test.csv"].includes(w.source) ?
    "Цена и остаток тестовые · " + w.source : "Данные магазина · " + w.source;
}
function card(w, index, messageId, current) {
  const box = node("article",null,"card");
  const visual = node("div",null,"visual");
  const fallback = icon("glass");
  visual.append(fallback);
  if (w.image_url?.startsWith("https://api.vino-svoe.ru/")) {
    const img = node("img");
    img.alt = "";
    img.loading = "lazy";
    img.referrerPolicy = "no-referrer";
    img.onload = () => fallback.remove();
    img.onerror = () => img.remove();
    img.src = w.image_url;
    visual.append(img);
  }
  if (index) visual.append(node("b","№ " + index,"number"));
  const personal = w.recipient === "self";
  const saved = me.favorites.some(v => v.slug === w.slug);
  if (personal || !messageId) {
    const btn = button(saved ? "Убрать из избранного" : "В избранное",
      () => rate(w, messageId, saved ? "unfavorite" : "favorite"), saved ? "selected" : "", "heart");
    btn.setAttribute("aria-pressed",String(saved));
    visual.append(btn);
  }
  box.append(visual,node("h3",w.name),node("p",w.winery + " · " + w.region,"sub"),
    node("p",w.color + " · " + w.sweetness));
  if (w.grape_varieties?.length) box.append(node("small",w.grape_varieties.join(", ")));
  const line = node("div",null,"row");
  const stock = w.active === false ? "Вне каталога" : w.in_stock == null ? "Остаток неизвестен" :
    w.in_stock ? "В наличии" : "Нет в наличии";
  line.append(node("span",w.price == null ? "Нет цены" : Number(w.price).toLocaleString("ru-RU") + " ₽","price"),
    node("span",stock,w.in_stock ? "stock":"sub"));
  box.append(line,node("small",source(w)));
  if (w.parts) {
    const det = node("details");
    det.append(node("summary", w.total == null ? "Как подобрано" : "Почему " + w.total.toFixed(1) + " из 100?"));
    for (const reason of w.reasons.slice(1)) det.append(node("p",reason));
    for (const [k,v] of Object.entries(w.parts)) det.append(node("div", names[k] + " · " + Math.round(v*100) + "%"));
    if (w.penalty) det.append(node("p","За повтор производителя или сорта −" + w.penalty));
    det.append(node("small","ID каталога · " + w.slug));
    if (w.reasons.length) box.append(node("p",w.reasons[0]));
    else if (w.parts.S != null) box.append(node("p","Учтено сходство описаний"));
    else if (w.parts.R != null) box.append(node("p","Оценка в каталоге · " + (5*w.parts.R).toFixed(2) + " из 5"));
    box.append(det);
  }
  const bottom = node("div",null,"bottom");
  if (w.source_url?.startsWith("https://vino-svoe.ru/wines/")) {
    const a = node("a","В каталоге ↗");
    a.href = w.source_url;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    bottom.append(a);
  }
  const actions = node("div",null,"row");
  if (personal) {
    for (const action of ["like","dislike"]) {
      const down = action === "dislike";
      const btn = button(events[action], () => down ?
        promptValue("Что не понравилось?", "Причина по желанию", "Оценить", reason => rate(w,messageId,action,reason)) :
        rate(w,messageId,action), down ? "down" : "", "like");
      const on = me.ratings[w.slug] === action;
      btn.classList.toggle("selected",on);
      btn.setAttribute("aria-pressed",String(on));
      actions.append(btn);
    }
  }
  if (current) actions.append(controls("similar",{index}));
  if (messageId && !personal) bottom.append(node("small",w.recipient ? "Для других · без личных оценок" : "Архивная подборка"));
  bottom.append(actions);
  box.append(bottom);
  return box;
}
function rate(w, mid, action, reason = "") {
  task(async () => {
    if (!mid) await api("favorites/" + encodeURIComponent(w.slug),null,"DELETE");
    else await api("chats/" + cid + "/ratings",{message_id:mid,slug:w.slug,action,reason});
    me = await api("me");
    if (page === "saved") renderSaved();
    else renderChat(true);
    notice(action === "favorite" ? "Добавлено в избранное" : action === "unfavorite" ?
      "Убрано из избранного" : "Оценка сохранена. Вкусовой профиль обновлён.");
  });
}
function renderSaved() {
  page = "saved";
  const wrap = screen("Избранное");
  wrap.append(node("h2","Сохранённые вина"));
  if (!me.favorites.length) wrap.append(node("p","Нажмите на сердце в карточке вина, чтобы сохранить его здесь."));
  const grid = node("div",null,"grid");
  for (const wine of me.favorites) grid.append(card(wine));
  wrap.append(grid);
}
$("saved").onclick = () => task(async () => { me = await api("me");renderSaved(); });
$("profile").onclick = () => task(async () => {
  const [user, history] = await Promise.all([api("me"),api("feedback")]);
  me = user;
  page = "profile";
  const wrap = screen("Мой вкус");
  const panel = node("div",null,"panel");
  panel.append(node("h2","Мой вкус"));
  const keys = Object.keys(fields).filter(k => me.profile[k]);
  panel.append(node("p",keys.length ?
    "Полосы показывают относительный вес ваших предпочтений. Справа — что нравится, слева — чего лучше избегать." :
    "Пока мало данных. Оцените вино, добавьте его в избранное или напишите в чате «Запомни, я люблю белые сухие вина»."));
  const max = Math.max(1,...keys.flatMap(k => Object.values(me.profile[k]).map(Math.abs)));
  for (const k of keys) {
    panel.append(node("h3",fields[k]));
    for (const [key,n] of Object.entries(me.profile[k]).sort((a,b) => b[1]-a[1])) {
      const row = node("div",null,"row");
      row.append(node("span",axes[key] || key),node("small",(n>0?"+":"")+n));
      const bar = node("div",null,"meter");
      const part = node("i",null,n>0?"pos":"neg");
      part.style.width = Math.abs(n)*100/max + "%";
      bar.append(part);
      panel.append(row,bar);
    }
  }
  if (me.profile.disliked?.length) panel.append(node("p","Исключено по вашим оценкам · " + me.profile.disliked.length));
  panel.append(node("h3","Мои оценки и пожелания"));
  if (!history.length) panel.append(node("p","История пока пуста.","sub"));
  for (const h of history.reverse()) {
    panel.append(node("hr"),node("strong",[events[h.action],h.name].filter(Boolean).join(" · ")));
    if (h.reason) panel.append(node("div",h.reason));
    panel.append(node("small",new Date(h.created_at).toLocaleString("ru-RU") +
      (h.recipient !== "self" ? " · Для других, вне личного профиля" : "")));
  }
  panel.append(node("h3","Локальный профиль"),node("p",uid,"sub"),
    button("Открыть по UUID", () => promptValue("Открыть профиль","UUID из терминала или другого браузера","Открыть",
      id => { if(id) switchUser(id); }),"outline"));
  wrap.append(panel);
});
function submit(label,control) {
  if (!label || page !== "chat") return;
  task(async () => {
    $("surface").classList.remove("start");
    const wrap = $("feed").firstElementChild;
    const input = node("div",label,"bubble mine");
    const wait = node("p","Сомелье подбирает ответ…","sub");
    wrap.append(input,wait);
    wait.scrollIntoView();
    let sent = false;
    if (!control) $("text").value = "";
    try {
      if (!cid) {
        cid = (await api("chats",{})).id;
        store.setItem("wine.chat",cid);
      }
      const path = "chats/" + cid;
      if (control) await api(path + "/controls",{...control,last_id:chat.messages.at(-1).id});
      else await api(path + "/messages",{text:label});
      sent = true;
      [me,chat] = await Promise.all([api("me"),api(path)]);
      renderChat();
    } catch (err) {
      input.remove();wait.remove();
      if (!chat.messages.length) $("surface").classList.add("start");
      if (!sent && !control && !$("text").value) $("text").value = label;
      if (sent) throw new Error("Ответ сохранён. Обновите страницу для просмотра.");
      throw err;
    }
  });
}
$("form").onsubmit = e => {e.preventDefault();submit($("text").value.trim());};
$("text").onkeydown = e => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); $("form").requestSubmit(); }
};
const ideas = ["Красное сухое до 1500 рублей к стейку, только в наличии",
  "Подбери вино в подарок до 2500 рублей", "Хочу лёгкое белое с цитрусовыми нотками"];
Array.from($("ideas").children).forEach((b,i) => b.onclick = () => {
  $("text").value = ideas[i]; $("text").focus();
});
if (store.getItem("wine.adult") === "yes") task(enter);
