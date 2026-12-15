"use strict";
const $=id=>document.getElementById(id);
let modelState=null;
let busy=false;
const modelHeaders=()=>modelState?{"X-Model-Revision":modelState.revision}:{};
const STATUS = { saved: "Сохранено", sent: "Отправил", interview: "Собеседование", offer: "Оффер", rejected: "Отказ" };

function showError(message){
  const alert=$("error");
  alert.textContent=message;
  alert.classList.remove("hidden");
}
const hideError=()=>$("error").classList.add("hidden");
async function request(method,path,payload){
  const headers=new Headers(modelHeaders());
  const options={method,headers,cache:"no-store"};
  if(payload!==undefined){
    headers.set("Content-Type","application/json");
    options.body=JSON.stringify(payload);
  }
  const response=await fetch("/api"+path,options);
  const data=await response.json().catch(()=>({}));
  if(response.ok)return data;
  // Don't echo validation inputs, especially credentials, into notifications.
  const reason=typeof data.detail==="string"?data.detail:"Не удалось выполнить запрос. Проверьте поля и доступность сервиса.";
  throw Error(method+" "+path+" → "+response.status+" · "+reason);
}

const tabButtons = [...document.querySelectorAll(".tabs button")];
const activeTabKey = "career-assistant.active-tab";

for(const button of tabButtons){
  button.addEventListener("click",()=>{
    const panel=button.dataset.tab;
    for(const other of tabButtons){
      other.classList.toggle("active",other===button);
      other.setAttribute("aria-pressed",String(other===button));
      $("tab-"+other.dataset.tab).classList.toggle("hidden",other!==button);
    }
    if(panel==="resume")$("destination").append($("geo"));
    else $("extra").after($("geo"));
    try{sessionStorage.setItem(activeTabKey,panel);}catch{}
    if(panel==="applications")loadApplications();
    window.careerView?.(panel);
  });
}
function escapeHtml(text){
  const span=document.createElement("span");
  span.textContent=String(text);
  return span.innerHTML.replaceAll('"',"&quot;").replaceAll("'","&#39;");
}

async function loadVacancies(target='vacancies') {
  try {
    const list = await request("GET", "/" + target);
    if (!Array.isArray(list)) throw new Error("GET /vacancies вернул не список");
    const previous = new Map([...$(target).children].map(li=>[li.dataset.key,li]));
    $(target).innerHTML = list.length ? "" : target==="favorites" ? "<li>Нажмите звезду на карточке вакансии, чтобы сохранить её здесь.</li>" : "<li>Нет вакансий. Проверьте запрос, страны и фильтры.</li>";
    for (const v of list) {
      const key = String(v.id);
      const old = previous.get(key);
      if(old && old.dataset.star===String(v.favorite) && !old.querySelector(".actions")?.classList.contains("hidden") && old.dataset.score===String(v.fit?.score)) {
        $(target).append(old);
        continue;
      }
      const li = document.createElement("li");
      li.dataset.key = key; li.dataset.star=String(v.favorite);
      li.dataset.score = String(v.fit?.score);
      li.innerHTML = `
        ${v.fit ? `<span class="fit-score" title="Соответствие резюме">${v.fit.score}%</span>` : ""}
        <button class="star" data-act="star" aria-label="Избранное">${v.favorite?"★":"☆"}</button><div class="title">#${v.id} ${escapeHtml(v.title)}</div>
        <div class="meta">${escapeHtml(v.company)} · ${escapeHtml(v.salary)} · ${escapeHtml(v.format)} · ${escapeHtml(v.city)}</div>
        <div class="origin"><a href="${escapeHtml(v.url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(v.source)} ↗</a> · ${v.country} · ${escapeHtml(v.published)}
          </div>
          ${v.fit ? `<div class="fit-reason">${escapeHtml(v.fit.reason)}</div>
          <div class="meta">${escapeHtml(Object.entries(v.fit.axes||{}).map(([k,p])=>k+" "+p.join("/")).join(" · "))}<br>Уточнить: ${escapeHtml(v.fit.unknown?.join(", ")||"—")}</div>` : ""}
        <div class="actions hidden">
          <button data-act="analyze">Разобрать и сравнить с резюме</button>
          <button data-act="ask">Обсудить в чате</button>
          <button data-act="cv">Адаптировать резюме</button><button data-act="letter">Создать письмо</button><button data-act="train">Собеседование</button><button data-act="save">Сохранить в «Отклики»</button>
        </div>
        <div class="analysis hidden"></div>`;
      li.querySelector('[data-act="star"]').onclick=()=>guard(async()=>{
        await request("PUT","/favorites/"+v.id+"?enabled="+(!v.favorite),{});
        await loadVacancies(); if(target==="favorites")await loadVacancies(target);
      });
      for(const act of ["cv","letter","train"])li.querySelector('[data-act="'+act+'"]').onclick=()=>startStudio(v.id,act);
      const controls=li.querySelector(".actions");
      li.addEventListener("click",event=>{
        if(!event.target.closest("button,a,.analysis"))controls.classList.toggle("hidden");
      });
      const analyzeButton=li.querySelector('[data-act=analyze]');
      analyzeButton.onclick=()=>guard(()=>analyze(v.id,li.querySelector(".analysis")),analyzeButton);
      const save=li.querySelector('[data-act=save]');
      save.onclick=()=>guard(async()=>{
        await request("POST","/applications/"+key,{});
        save.textContent="В откликах";
        await loadApplications();
      },save);
      li.querySelector('[data-act="ask"]').onclick = async () => {

        go("chats"); $("input").value = `Разбери вакансию #${v.id}. Какие навыки требуются и как подготовиться?`;
        $("input").focus();
      };
      $(target).appendChild(li);
    }
  } catch (e) {
    if (!String(e.message).includes("404")) showError(e.message);
  }
}

async function analyze(id,box){
  box.classList.remove("hidden");
  box.textContent="Сравниваем с сохранённым резюме…";
  try{
    const vacancy=await request("GET","/vacancies/"+id);
    const result=await request("POST","/vacancies/analyze",{vacancy_id:id,text:JSON.stringify(vacancy)});
    const section=(title,rows)=>"<h4>"+title+"</h4><ul>"+rows.map(value=>"<li>"+escapeHtml(value)+"</li>").join("")+"</ul>";
    const range=[result.salary_from,result.salary_to].filter(n=>n!=null).join("–");
    box.innerHTML="<strong>Соответствие "+Number(result.match.score)+"%</strong><p>"+
      escapeHtml([result.format,range,result.currency].filter(Boolean).join(" · "))+"</p>"+
      section("Требования",result.skills)+section("Подтверждённый опыт",result.match.strengths)+section("Что уточнить",result.match.gaps);
  }catch(error){box.textContent=error.message;}
}

async function loadApplications(){
  try{
    const list=await request("GET","/applications");
    $("apps-count").textContent=list.length||"";
    $("applications").setAttribute("aria-label",list.length?"Доска откликов":"Пока нет откликов");
    const columns=boardColumns(list);
    for (const a of list) {
      const li = document.createElement("li");
      li.innerHTML = `
        <div class="title">${escapeHtml(a.company)}</div>
        <div class="meta">${escapeHtml(a.position)}${a.vacancy_id ? " · вакансия #" + a.vacancy_id : ""}</div>
        <span class="status">${escapeHtml(STATUS[a.status] ?? a.status)}</span>
        ${a.note ? `<div class="note">${escapeHtml(a.note)}</div>` : ""}`;
      const details = document.createElement("details");
      details.className = "analysis";
      const summary = document.createElement("summary");
      summary.textContent = "Посмотреть вакансию";
      const body = document.createElement("div");
      details.append(summary, body);
      details.addEventListener("toggle", async () => {
        if (!details.open || details.dataset.state) return;
        details.dataset.state = "loading";
        body.textContent = "Загружаю объявление…";
        try {
          const vacancy = await request("GET", `/applications/${a.id}/vacancy`);
          const salary = [vacancy.salary_from, vacancy.salary_to]
            .filter(value => value != null).join("–");
          const meta = document.createElement("p");
          meta.className = "meta";
          meta.textContent = [vacancy.city, vacancy.format, vacancy.experience,
            salary && [salary, vacancy.currency].filter(Boolean).join(" ")].filter(Boolean).join(" · ");
          const description = document.createElement("div");
          description.style.whiteSpace = "pre-wrap";
          description.textContent = vacancy.text || "Для этой записи нет сохранённого описания вакансии.";
          body.replaceChildren(meta, description);
          if (/^https?:\/\//i.test(vacancy.url ?? "")) {
            const link = document.createElement("a");
            link.href = vacancy.url;
            link.target = "_blank";
            link.rel = "noopener noreferrer";
            link.textContent = "Открыть объявление на сайте";
            const source = document.createElement("p");
            source.append(link);
            body.append(source);
          }
          details.dataset.state = "loaded";
        } catch {
          delete details.dataset.state;
          body.textContent = "Не удалось загрузить объявление. Сверните и откройте его снова.";
        }
      });
      li.append(details);
      populateCard(li,a,columns);
    }
  } catch (e) {
    showError(e.message);
  }
}

async function loadResume(){
  const editor=$("resume");
  try{
    const profile=await request("GET","/resume");
    if(!editor.value)editor.value=profile.text;
  }catch(error){showError(error.message);}
}

function addBubble(role,initial=""){
  const holder=$("messages");
  holder.querySelector(".hint")?.remove();
  const bubble=document.createElement("article");
  bubble.classList.add("msg",role);
  bubble.textContent=initial;
  holder.append(bubble);
  return bubble;
}
function addTool(event){
  const widget=document.createElement("details");
  widget.className="tool";
  const label=document.createElement("summary");
  label.textContent=event.name+" · "+Object.values(event.input||{}).join(", ").slice(0,100);
  widget.append(label,document.createElement("pre"));
  $("messages").append(widget);
  return widget;
}

function render(text) {
  const fragment = document.createDocumentFragment();
  const tokens = /\[([^\]\n]+)\]\(((?:https?:\/\/|www\.)(?:[^\s<>()]+|\([^\s<>()]*\))+)\)|((?:https?:\/\/|www\.)(?:[^\s<>()*]+|\([^\s<>()]*\))+)|\*\*([^\n]+?)\*\*/gi;
  let end = 0;
  for (const match of text.matchAll(tokens)) {
    const [token, label, destination, bareUrl, bold] = match;
    fragment.append(text.slice(end, match.index));
    end = match.index + token.length;
    if (bold) {
      const element = document.createElement("b");
      element.append(render(bold));
      fragment.append(element);
      continue;
    }

    const url = destination ?? bareUrl.replace(/[.,!?;:\]}»”]+$/u, "");
    let target;
    try {
      target = new URL(/^www\./i.test(url) ? "https://" + url : url);
    } catch {
      fragment.append(token);
      continue;
    }
    if (!["http:", "https:"].includes(target.protocol)) {
      fragment.append(token);
      continue;
    }
    const link = document.createElement("a");
    link.href = target.href;
    link.textContent = label ?? url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    fragment.append(link);
    if (bareUrl) fragment.append(bareUrl.slice(url.length));
  }
  fragment.append(text.slice(end));
  return fragment;
}

function scrollDown() { $("messages").scrollTop = $("messages").scrollHeight; }

let restoredTab;
try {
  const savedTab = sessionStorage.getItem(activeTabKey);
  restoredTab = tabButtons.find((button) => button.dataset.tab === savedTab);
} catch {}

loadResume();

let lastCheck, lastScores, lastRunning;
const selected = () => [...document.querySelectorAll("#countries input:checked")].map(x => x.value);
const customSitesKey = "career-assistant.job-sites";
let siteCatalog = {};
let customSites = {};

function jobSiteUrl(value) {
  const raw = value.trim();
  const url = new URL(/^[a-z][a-z\d+.-]*:\/\//i.test(raw) ? raw : "https://" + raw);
  if (!["https:", "http:"].includes(url.protocol) || !url.hostname.includes(".")
      || url.username || url.password) throw new Error("Введите адрес сайта, например example.com/careers.");
  url.hash = "";
  return url;
}

function renderJobSites() {
  const country = $("site-country").value;
  const overrides = customSites[country] ?? [];
  const urls = overrides.length ? overrides : (siteCatalog[country] ?? []);
  const hasOverride = selected().some(code => customSites[code]?.length);
  $("site-mode").textContent = hasOverride
    ? "Поиск использует только свои сайты для выбранных стран."
    : "Поиск использует пять встроенных сайтов для каждой выбранной страны.";
  const list = $("site-list");
  list.replaceChildren();
  urls.forEach(value => {
    let url;
    try { url = jobSiteUrl(value); } catch { return; }
    const row = document.createElement("li");
    const link = document.createElement("a");
    link.href = url.href;
    link.textContent = url.hostname.replace(/^www\./, "");
    const search = document.createElement("a");
    search.textContent = "Поиск";
    search.setAttribute("aria-label", "Поиск на " + link.textContent);
    const query = $("query").value.trim();
    const scope = url.hostname + (url.pathname === "/" ? "" : url.pathname);
    const region = $("site-country").selectedOptions[0]?.dataset.region ?? country;
    const terms = [query, region, "site:" + scope].filter(Boolean).join(" ");
    search.href = "https://www.google.com/search?" + new URLSearchParams({q: terms});
    for (const anchor of [link, search]) {
      anchor.target = "_blank";
      anchor.rel = "noopener noreferrer";
    }
    row.append(link, " · ", search);
    if (overrides.length) {
      const remove = document.createElement("button");
      remove.type = "button";
      remove.textContent = "Убрать";
      remove.onclick = async () => {
        remove.disabled = true;
        try { await changeSite(country, value, true); }
        catch (error) { showError(error.message); remove.disabled = false; }
      };
      row.append(" ", remove);
    }
    list.append(row);
  });
}

async function changeSite(country, url, remove = false) {
  customSites = await request("POST", `/job-sites/${country}`, {url, remove});
  renderJobSites();
  await loadVacancies();
}

async function migrateJobSites() {
  let saved;
  try { saved = JSON.parse(localStorage.getItem(customSitesKey)); } catch { return; }
  if (!saved) return;
  for (const [country, urls] of Object.entries(saved)) {
    if (!siteCatalog[country] || !Array.isArray(urls)) continue;
    for (const url of urls) {
      customSites = await request("POST", `/job-sites/${country}`, {url});
    }
  }
  try { localStorage.removeItem(customSitesKey); } catch {}
}

$("site-country").onchange = renderJobSites;
$("add-site").onclick = () => {
  $("site-editor").classList.toggle("hidden");
  if (!$("site-editor").classList.contains("hidden")) $("site-url").focus();
};
$("save-site").onclick = async () => {
  if ($("save-site").disabled) return;
  $("save-site").disabled = true;
  try {
    const country = $("site-country").value;
    if (!country) throw new Error("Выберите страну для сайта.");
    const url = jobSiteUrl($("site-url").value).href;
    await changeSite(country, url);
    $("site-error").textContent = "";
    $("site-url").value = "";
    $("site-editor").classList.add("hidden");
  } catch (error) {
    $("site-error").textContent = error.message;
  } finally {
    $("save-site").disabled = false;
  }
};
$("site-url").addEventListener("keydown", event => {
  if (event.key !== "Enter") return;
  event.preventDefault();
  $("save-site").click();
});

function geoTitle() {
  const names = [...document.querySelectorAll("#countries input:checked")].map(x => x.parentElement.textContent);
  $("geo-title").textContent = names.length > 3 ? "Выбрано стран: " + names.length : names.join(", ") || "Выберите страны";
  const codes = selected();
  if (codes.length && !codes.includes($("site-country").value)) {
    $("site-country").value = codes[0];
  }
  renderJobSites();
}
async function statusSearch(init=false) {
  const state = await request("GET", "/search");
  siteCatalog = state.site_catalog;
  const sitesChanged = JSON.stringify(customSites) !== JSON.stringify(state.custom_sites);
  customSites = state.custom_sites;
  if (init) {
    $("site-country").replaceChildren(); $("countries").replaceChildren();
    setupSearch(state);
    $("query").value=state.query;
    $("interval").value=state.auto_hours;
    $("extra").value=state.report?.extra || "";
    $("extra").classList.toggle("hidden",!$("extra").value);
    const groups = new Map();
    for (const [code,country] of Object.entries(state.countries)) {
      const option = new Option(country.name, code);
      option.dataset.region = country.english;
      $("site-country").append(option);
      if (!groups.has(country.group)) {
        const group=document.createElement("section");
        const toggle=document.createElement("button");
        toggle.type="button";
        toggle.textContent=country.group;
        toggle.onclick=()=>{
          const items=[...group.querySelectorAll("input")];
          const check=items.some(x=>!x.checked);
          items.forEach(x=>x.checked=check);
          geoTitle();
        };
        group.append(toggle);
        $("countries").append(group);
        groups.set(country.group,group);
      }
      const label=document.createElement("label");
      const item=document.createElement("input");
      item.type="checkbox";
      item.value=code;
      item.checked=state.codes.includes(code);
      item.onchange=geoTitle;
      label.append(item,country.name);
      groups.get(country.group).append(label);
    }
    geoTitle();
    try { await migrateJobSites(); renderJobSites(); }
    catch (error) { showError("Не удалось перенести свои сайты на сервер. " + error.message); }
  }
  if (sitesChanged) renderJobSites();
  const r=state.report||{};
  $("summary").textContent=state.running || state.sites_pending ? "Обновляем вакансии…" : state.checked ?
    state.query+" · "+state.codes.join(", ")+" · найдено "+r.count+" · "+new Date(state.checked).toLocaleString("ru-RU",{day:"numeric",month:"short",hour:"2-digit",minute:"2-digit"}) : "Поиск ещё не запускался";
  if(r.warning&&!state.running&&!state.sites_pending)$("summary").textContent=r.warning; else if(r.duplicates)$("summary").textContent+=" · объединено "+r.duplicates;
  $("providers").replaceChildren();
  for (const [name,n] of Object.entries(r.sources||{})) {
    const line=document.createElement("div");
    line.textContent=name+" · "+n;
    if (typeof n==="string") line.style.color="#ac3429";
    $("providers").append(line);
  }
  for(const entry of r.links||[]) {
    const a=document.createElement("a");
    a.href=entry.url;
    a.textContent="Веб · "+entry.title;
    a.target="_blank";
    a.rel="noopener noreferrer";
    $("providers").append(a);
  }
  const grading = state.scoring?.running;
  $("progress").textContent=grading ? "Модель сравнивает опыт с требованиями…" : state.scoring?.error || "";
  $("retry").classList.toggle("hidden",!state.scoring?.error || grading);
  if (init || state.checked!==lastCheck || state.scored!==lastScores || grading!==lastRunning) await loadVacancies();
  lastScores=state.scored;
  lastRunning=grading;
  lastCheck=state.checked;
}
$("search-form").onsubmit=async e=>{
  e.preventDefault();
  hideError();
  if (!selected().length) return showError("Выберите хотя бы одну страну");
  $("find").disabled=true;
  $("geo").open=false;
  $("summary").textContent="Поиск и индексация…";
  try {
    const report=await request("POST","/search",searchPayload());if(report.warning)showError(report.warning);
    await statusSearch();
  } catch(e) {showError(e.message); $("summary").textContent="Обновление не завершено";await loadVacancies();}
  finally {$("find").disabled=false;}
};
function resetPlan(){
  $("plan").classList.add("hidden");
  $("match-button").classList.add("hidden");
  $("plan-summary").textContent="";
  $("saved").textContent="";
}
function profileBusy(value){
  for(const id of ["file","plan-button","match-button","save-profile","clear-profile","resume"]) $(id).disabled=value;
}
async function propose(){
  if(!selected().length)throw Error("Отметьте страны поиска.");
  const text=$("resume").value.trim();
  if(text.length<20)throw Error("Добавьте опыт работы и навыки.");
  resetPlan();
  $("saved").textContent="Модель анализирует опыт и подбирает запросы…";
  const r=await request("POST","/resume/plan",{text,codes:selected()});
  $("role").value=r.role;
  $("skill").value=r.keyword;
  $("plan-summary").textContent=r.summary;
  $("plan").classList.remove("hidden");
  $("match-button").classList.remove("hidden");
  $("editor").open=false;
  $("match-button").scrollIntoView({block:"nearest"});
  $("saved").textContent="";
}
async function profileTask(action){
  hideError();
  profileBusy(true);
  try {await action();}
  catch(e){$("saved").textContent=e.message;showError(e.message);}
  finally{profileBusy(false);}
}
function upload(file){
  if(!file || $("file").disabled)return;
  profileTask(async()=>{
    resetPlan();
    $("file-status").textContent="";
    if(file.size>10*1024*1024)throw Error("Файл больше 10 МБ.");
    const form=new FormData();
    form.append("file",file);
    $("saved").textContent="Читаю документ…";
    const response=await fetch(API+"/resume/extract",{method:"POST",body:form});
    const result=await response.json();
    if(!response.ok)throw Error(result.detail || "Ошибка чтения файла");
    if($("resume").value.trim() && !confirm("Заменить основное резюме? Нажмите «Отмена», чтобы сохранить загрузку отдельной версией.")){
      await request("POST","/materials",{kind:"cv",title:file.name.slice(0,150),content:result.text});
      $("saved").textContent="Версия сохранена в документах.";return;
    }
    const saved = await request("PUT", "/resume", {text: result.text});
    $("resume").value=saved.text;
    $("file-status").textContent=file.name+" · резюме сохранено";
    $("editor").open=true;
    if (selected().length) await propose();
    else $("saved").textContent="Выберите страны, чтобы подобрать вакансии.";
  });
}
$("file").addEventListener("change", e=>{upload(e.target.files[0]);e.target.value="";});
$("upload-zone").ondragover=e=>e.preventDefault();
$("upload-zone").ondrop=e=>{e.preventDefault();upload(e.dataTransfer.files[0]);};
$("resume").oninput=resetPlan;
$("plan-button").onclick=()=>profileTask(propose);
$("go-profile").onclick=()=>document.querySelector('[data-tab="resume"]').click();
$("match-button").onclick=()=>profileTask(async()=>{
  if (!selected().length || !$("role").value.trim())throw Error("Укажите страну и должность.");
  const args={query:$("role").value.trim(),extra:$("skill").value.trim(),codes:selected(),auto_hours:Number($("interval").value)};
  if([args.extra,args.query].some(q=>/@|https?:|\d{4}/i.test(q)))throw Error("Уберите из запросов контакты и ссылки.");
  $("saved").textContent="Сохраняю резюме…";
  await request("PUT","/resume",{text:$("resume").value,pending_search:true});
  $("query").value=args.query;
  $("extra").value=args.extra;
  $("extra").classList.toggle("hidden",!args.extra);
  $("saved").textContent="Резюме сохранено.";
  $("vacancies").replaceChildren();
  document.querySelector('[data-tab="vacancies"]').click();
  $("tab-vacancies").scrollTop=0;
  $("search-form").requestSubmit();
});
async function saveProfile(text){
  const r=text ? await request("PUT","/resume",{text}) : await request("DELETE","/resume");
  $("resume").value=r.text;
  resetPlan();
  $("file-status").textContent="";
  $("saved").textContent=r.text?"Сохранено. Модель проверит текущую подборку.":"Резюме удалено.";
  if(!r.text){
    $("interval").value=(await request("GET","/search")).auto_hours;
    $("extra").value="";
    $("extra").classList.add("hidden");
  }
  await loadVacancies();
}
$("save-profile").onclick=()=>profileTask(async()=>{
  if(!$("resume").value.trim())throw Error("Добавьте резюме перед сохранением.");
  await saveProfile($("resume").value);
});
$("clear-profile").onclick=()=>{if(confirm("Удалить сохранённое резюме и остановить подбор по нему?"))profileTask(()=>saveProfile(""));};
$("retry").onclick=async()=>{await request("POST","/resume/retry",{});await statusSearch();};
$("query").oninput=()=>{$("extra").value="";$("extra").classList.add("hidden");renderJobSites();};
async function monitor(initial=false){
  try{if(!$("find").disabled)await statusSearch(initial);}
  catch(e){if(initial)showError(e.message);}
  finally{setTimeout(()=>monitor(),lastRunning?3000:10000);}
}
