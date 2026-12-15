"use strict";
const esc=escapeHtml;
const go=key=>document.querySelector('[data-tab="'+key+'"]').click();
const get=path=>request("GET",path);
const opt=(v,t)=>'<option value="'+esc(v)+'">'+esc(t)+'</option>';
const options=values=>values.map(v=>opt(v,v)).join("");
const dateLabel=v=>v?new Date(v).toLocaleString("ru-RU",{dateStyle:"short",timeStyle:"short"}):"—";
const fld=(name,title,type="text",values=[])=>'<label class="'+(type==="checkbox"?"check":"")+'">'+(type==="checkbox"?"":esc(title))+
 (type==="select"?'<select id="'+name+'">'+options(values)+'</select>':type==="textarea"?'<textarea id="'+name+'" rows="4"></textarea>':
 '<input type="'+type+'" id="'+name+'" '+(type==="number"?'min="0" step="any"':'')+'>' )+(type==="checkbox"?esc(title):"")+'</label>';
function fields(prefix,items,values={}) {
  for(const [name] of items) {
    const node=$(prefix+name);
    if(node.type==="checkbox")node.checked=Boolean(values[name]);
    else node.value=values[name]??"";
  }
}
function collect(prefix,items) {
  return Object.fromEntries(items.map(([name])=>{
    const node=$(prefix+name);
    return [name,node.type==="checkbox"?node.checked:node.type==="number"?Number(node.value):node.value.trim()];
  }));
}
const formFields=(prefix,items)=>items.map(([name,...args])=>fld(prefix+name,...args)).join("");
function toast(message){
  const n=$("feedback");
  n.textContent=message;
  n.hidden=false;
  clearTimeout(toast.timer);
  toast.timer=setTimeout(()=>n.hidden=true,3700);
}
async function guard(fn,btn){
  hideError();
  if(btn)btn.disabled=true;
  try{return await fn();}
  catch(e){showError(e.message);}
  finally{if(btn)btn.disabled=false;}
}
const bind=(id,fn)=>$(id).onclick=e=>{e.preventDefault();guard(fn,e.currentTarget);};
const languages=["Русский","English","Deutsch","Français","Español","Қазақша"];
const filters=[["city","Город"],["mode","Формат","select",["","удалённо","гибрид","офис"]],["currency","Валюта"],["salary","Зарплата от","number"],["days","За сколько дней","number"],["score","Совпадение от, %","number"],["exclude","Исключить через запятую"],["expand","Перевод и синонимы · дополнительные запросы","checkbox"],["dynamic","Обработать динамические страницы в Edge","checkbox"]];
let activeSearch=1;
function setupSearch(state){
  activeSearch=state.id;
  $("filters").innerHTML=formFields("f-",filters)+'<small>Ноль отключает порог. Для зарплаты проверяется верхняя граница вилки. Объявления без данных не проходят заданный порог.</small>';
  fields("f-",filters,state.filters);
  $("drop-profile").hidden=state.id===1;
  guard(async()=>{
    const profiles=await get("/profiles");
    $("search-profile").innerHTML=profiles.map(r=>opt(r.id,r.name+" · "+r.codes.join(", "))).join("");
    $("search-profile").value=activeSearch;
  });
}
function searchPayload(){
  return {profile_id:activeSearch,query:$("query").value.trim(),extra:$("extra").value.trim(),codes:selected(),auto_hours:Number($("interval").value),filters:collect("f-",filters)};
}
$("search-profile").onchange=()=>guard(async()=>{
  await request("PUT","/profiles/"+$("search-profile").value,{});
  await statusSearch(true);
});
bind("copy-profile",async()=>{
  const data=searchPayload();
  if(!data.codes.length||!data.query)throw Error("Укажите страны и запрос.");
  const name=prompt("Название отдельного поиска. Будут использованы стандартные сайты.",data.query+" · "+data.codes.join(", "));
  if(!name?.trim())return;
  await request("POST","/profiles",{...data,name:name.trim()});
  await statusSearch(true);
  $("search-form").requestSubmit();
});
bind("drop-profile",async()=>{
  if(confirm("Удалить этот поиск и расписание? Отклики и вакансии сохранятся.")){
    await request("DELETE","/profiles/"+activeSearch);
    await statusSearch(true);
  }
});
const memoryFields=[["cities","Страны и города"],["relocation","Условия переезда"],["mode","Формат","select",["","удалённо","гибрид","офис"]],["languages","Языки и уровни"],["salary","Желаемая зарплата в месяц","number"],["currency","Валюта (EUR, KZT, USD…)"],["excluded","Исключённые компании"],["goals","Цели и график","textarea"],["notes","Другие факты и причины отказов","textarea"],["cloud","Разрешить передачу памяти в чат внешнего API","checkbox"]];
async function memoryPage(){
  const data=await get("/memory");
  $("tab-memory").innerHTML='<h2>Моя память</h2><p>Общие предпочтения для всех чатов и оценки вакансий. Агент получает только сохранённые здесь факты. Для внешнего API нужно отдельное согласие.</p><div class="form-grid">'+formFields("m-",memoryFields)+'</div><div class="actions"><button id="save-memory">Сохранить</button><button id="use-memory">Применить к фильтрам</button><button id="forget-memory">Очистить память</button></div>';
  fields("m-",memoryFields,data);
  bind("save-memory",async()=>{
    const m=collect("m-",memoryFields);m.currency=m.currency.toUpperCase();
    await request("PUT","/memory",m);toast("Память обновлена");
  });
  bind("forget-memory",async()=>{
    if(!confirm("Удалить общие предпочтения? История чатов останется."))return;
    await request("PUT","/memory",{});await memoryPage();
  });
  bind("use-memory",()=>{
    const m=collect("m-",memoryFields);
    go("vacancies");fields("f-",filters,{...collect("f-",filters),salary:m.salary,currency:m.currency,exclude:m.excluded,mode:m.mode});
    $("filters").parentElement.open=true;toast("Проверьте фильтры и нажмите «Найти»");
  });
}
function boardColumns(list){
  const board=$("applications");board.replaceChildren();
  const columns={};
  for(const [value,title] of Object.entries(STATUS)){
    const col=document.createElement("section");
    col.innerHTML='<h3>'+esc(title)+' <b>'+list.filter(a=>a.status===value).length+'</b></h3><ul></ul>';
    col.ondragover=e=>{e.preventDefault();col.classList.add("drop")};
    col.ondragleave=()=>col.classList.remove("drop");
    col.ondrop=e=>{
      e.preventDefault();col.classList.remove("drop");
      const key=Number(e.dataTransfer.getData("application/id"));
      if(list.some(x=>x.id===key))guard(()=>moveCard(key,value));
    };
    board.append(col);columns[value]=col.querySelector("ul");
    if(!list.length && value==="saved")columns[value].innerHTML="<li>Сохраните вакансию из карточки или попросите агента добавить её по номеру.</li>";
  }
  return columns;
}
async function moveCard(key,status,more={}){
  await request("PATCH","/applications/"+key,{...more,status});
  await loadApplications();
}
function localTime(v){
  if(!v)return "";
  const d=new Date(v);return new Date(+d-d.getTimezoneOffset()*60000).toISOString().slice(0,16);
}
function populateCard(li,a,columns){
  li.draggable=true;
  li.ondragstart=e=>e.dataTransfer.setData("application/id",String(a.id));
  const select=document.createElement("select");
  select.setAttribute("aria-label","Этап отклика");
  select.innerHTML=Object.entries(STATUS).map(([v,t])=>opt(v,t)).join("");
  select.value=a.status;
  select.onchange=()=>guard(()=>moveCard(a.id,select.value));
  li.querySelector(".status").replaceWith(select);
  const edit=document.createElement("button");edit.textContent="Детали и история";
  edit.onclick=()=>guard(()=>editCard(a));
  if(a.interview_at)li.append("Интервью · "+dateLabel(a.interview_at));
  li.append(edit);
  (columns[a.status]||columns.saved).append(li);
}
async function editCard(a){
  const docs=await get("/materials");
  const controls=[["contact","Контакт рекрутера"],["applied_at","Дата отклика","datetime-local"],["interview_at","Собеседование","datetime-local"],["remind_at","Напоминание","datetime-local"],["note","Заметки","textarea"],["cv_id","Резюме","select"],["letter_id","Письмо","select"]];
  const dialog=$("detail-dialog");
  dialog.innerHTML='<h2>'+esc(a.position)+'</h2><p>'+esc(a.company)+'</p><div class="form-grid">'+formFields("a-",controls)+'</div><h3>История</h3><p>'+dateLabel(a.created_at)+' · Создано</p>'+a.history.map(h=>'<p>'+dateLabel(h.created_at)+' · '+esc(STATUS[h.stage])+'</p>').join("")+'<div class="actions"><button id="update-card">Сохранить</button><button id="close-card">Закрыть</button></div>';
  for(const kind of ["cv","letter"])$("a-"+kind+"_id").innerHTML=opt("","Не выбрано")+docs.filter(d=>d.kind===kind).map(d=>opt(d.id,d.title+" · "+dateLabel(d.created_at))).join("");
  const values={...a};
  for(const k of ["applied_at","interview_at","remind_at"])values[k]=localTime(a[k]);
  fields("a-",controls,values);
  $("close-card").onclick=()=>dialog.close();
  bind("update-card",async()=>{
    const data=collect("a-",controls);
    for(const k of ["applied_at","interview_at","remind_at"])data[k]=data[k]?new Date(data[k]).toISOString():null;
    for(const k of ["cv_id","letter_id"])data[k]=Number(data[k])||null;
    dialog.close();await moveCard(a.id,a.status,data);toast("Отклик обновлён");
  });
  dialog.showModal();
}
let studioTarget={};
function startStudio(id,kind){
  studioTarget={id,kind};go(kind==="train"?"practice":"docs");
}
function vacancySelect(rows, id='target-job'){
  const choices=rows.map(v=>opt(v.id,"#"+v.id+" · "+v.title+" · "+v.company)).join("");
  return '<label>Вакансия<select id="'+id+'">'+(studioTarget.id&&!rows.some(v=>v.id===studioTarget.id)?opt(studioTarget.id,"#"+studioTarget.id):"")+choices+'</select></label>';
}
bind("version",async()=>{
  const name=prompt("Название версии резюме");
  if(name?.trim()){await request("POST","/materials",{kind:"cv",title:name,content:$("resume").value});go("docs");}
});
async function documentsPage(){
  const [rows,docs]=await Promise.all([get("/vacancies"),get("/materials")]);
  const root=$("tab-docs");
  root.innerHTML='<h2>Документы</h2><p>Сначала проверьте факты в черновике. Исходное резюме не изменяется. Отправки работодателю нет.</p>'+
    vacancySelect(rows)+'<div class="form-grid"><label>Документ<select id="doc-kind">'+opt("cv","Адаптированное резюме")+opt("letter","Письмо")+'</select></label><label>Исходник<select id="doc-source">'+opt("","Текущее резюме")+docs.filter(d=>d.kind==="cv").map(d=>opt(d.id,d.title)).join("")+'</select></label>'+fld("doc-lang","Язык","select",languages)+fld("doc-tone","Стиль","select",["Деловой","Краткий","Дружелюбный"])+'</div><button id="generate-doc">Подготовить черновик</button><div id="draft"></div><h3>Сохранённые версии</h3><div id="versions"></div>';
  if(studioTarget.id)$("target-job").value=studioTarget.id;
  $("doc-kind").value=studioTarget.kind==="letter"?"letter":"cv";
  studioTarget={};
  function showDraft(d){
    $("draft").innerHTML='<h3>Редактор</h3><p class="review">'+esc(d.review)+'</p>'+fld("draft-title","Название")+fld("draft-text","Текст","textarea")+'<button id="save-doc">Сохранить новую версию</button>';
    $("draft-text").rows=16;$("draft-title").value=d.title;$("draft-text").value=d.content;
    bind("save-doc",async()=>{
      await request("POST","/materials",{...d,title:$("draft-title").value,content:$("draft-text").value});
      await documentsPage();toast("Сохранено в документах");
    });
  }
  bind("generate-doc",async()=>{
    if(!$("target-job").value)throw Error("Сначала выберите вакансию.");
    $("draft").textContent="Модель готовит черновик…";
    try{
      const data=await request("POST","/materials/draft",{vacancy_id:+$("target-job").value,kind:$("doc-kind").value,source_id:+$("doc-source").value||null,language:$("doc-lang").value,tone:$("doc-tone").value});
      showDraft(data);
    }catch(e){$("draft").textContent="";throw e;}
  });
  for(const d of docs){
    const row=document.createElement("article");
    row.innerHTML='<b>'+esc(d.title)+'</b><p>'+(d.kind==="cv"?"Резюме":"Письмо")+' · '+dateLabel(d.created_at)+'</p><div class="actions"><button>Открыть</button><a href="/api/materials/'+d.id+'/pdf">PDF</a><a href="/api/materials/'+d.id+'/docx">Word</a><button>Удалить</button></div>';
    row.querySelector("button").onclick=()=>guard(async()=>{showDraft(await get("/materials/"+d.id));$("draft").scrollIntoView();});
    row.querySelector("button:last-child").onclick=()=>guard(async()=>{if(confirm("Удалить версию и её привязки к откликам?")){await request("DELETE","/materials/"+d.id);await documentsPage();}});
    $("versions").append(row);
  }
}

async function practicePage(){
  const [rows,historyRows]=await Promise.all([get("/vacancies"),get("/interviews")]);
  $("tab-practice").innerHTML='<h2>Собеседования</h2><p>До пяти вопросов по вакансии. После ответа появятся разбор и следующий вопрос.</p>'+vacancySelect(rows,"training-job")+'<div class="form-grid">'+fld("train-mode","Сценарий","select",["HR","Техническое","Переговоры о зарплате"])+fld("train-lang","Язык","select",languages)+'</div><button id="begin">Начать интервью</button><div id="training"></div><h3>История</h3><div id="past"></div>';
  if(studioTarget.id)$("training-job").value=studioTarget.id;
  studioTarget={};
  function renderSession(session){
    const panel=$("training");
    panel.innerHTML=session.turns.map((t,i)=>'<article><b>'+(i+1)+'. '+esc(t.question)+'</b>'+(t.answer?'<p>'+esc(t.answer)+'</p><p class="review">'+esc(t.score)+'/100 · '+esc(t.feedback)+'</p>':"")+'</article>').join("");
    if(session.feedback){panel.insertAdjacentHTML("beforeend","<h3>Итог</h3><p>"+esc(session.feedback)+"</p>");}
    else{
      panel.insertAdjacentHTML("beforeend",fld("train-answer","Ваш ответ","textarea")+'<div class="actions"><button id="reply-train">Ответить</button><button id="finish-train">Ответить и завершить</button></div>');
      const reply=async finish=>{
        if(!$("train-answer").value.trim())throw Error("Введите ответ.");
        $("reply-train").disabled=$("finish-train").disabled=true;
        try{
          const r=await request("POST","/interviews",{vacancy_id:session.vacancy_id,session:session.id,answer:$("train-answer").value,finish,step:session.turns.length});
          renderSession(r);
        }finally{if($("reply-train"))$("reply-train").disabled=$("finish-train").disabled=false;}
      };
      bind("reply-train",()=>reply(false));bind("finish-train",()=>reply(true));
    }
    panel.lastElementChild?.scrollIntoView({block:"nearest"});
  }
  bind("begin",async()=>{
    if(!$("training-job").value)throw Error("Сначала выберите вакансию.");
    renderSession(await request("POST","/interviews",{vacancy_id:+$("training-job").value,mode:$("train-mode").value,language:$("train-lang").value}));
  });
  for(const item of historyRows){
    const btn=document.createElement("button");
    btn.textContent=item.title+" · "+item.mode+" · "+dateLabel(item.created_at)+(item.feedback?" · Итог":" · Продолжить");
    btn.onclick=()=>guard(async()=>renderSession((await get("/interviews")).find(x=>x.id===item.id)));
    $("past").append(btn);
  }
}
function bars(title,rows){
  const max=Math.max(1,...rows.map(v=>Number(v[1])));
  return '<article><h3>'+esc(title)+'</h3>'+(rows.map(([k,n])=>'<div class="bar"><span>'+esc(k)+'</span><meter min="0" max="'+max+'" value="'+Number(n)+'"></meter><b>'+esc(n)+'</b></div>').join("")||"<p>Пока нет данных</p>")+'</article>';
}
async function overview(tab){
  const d=await get("/dashboard");
  if(tab==="sources"){
    $("runs").innerHTML='<h3>Последние обновления</h3>'+d.runs.map(r=>'<details><summary>'+esc(r.name)+' · '+dateLabel(r.created_at)+' · '+r.report.count+' вакансий</summary>'+Object.entries(r.report.sources).map(([k,v])=>'<p>'+esc(k)+' · '+esc(v)+'</p>').join("")+'</details>').join("");
    return;
  }
  const metrics=[["В подборках",d.total],["Новых сегодня",d.today],["Совпадение ≥ 80%",d.strong],["Отправлено",d.funnel.sent],["Интервью",d.funnel.interviews],["Офферы",d.stages.offer||0]];
  const title=tab==="home"?"Обзор":"Аналитика";
  const heads='<h2>'+title+'</h2><p>По всем сохранённым поискам · вакансии за последние 14 дней</p>';
  const grid='<div class="metrics">'+metrics.map(([k,n])=>'<div><b>'+n+'</b>'+k+'</div>').join("")+'</div>';
  const conversion=d.funnel.sent?Math.round(d.funnel.interviews/d.funnel.sent*100)+"%":"—";
  $("tab-"+tab).innerHTML=heads+grid+'<p>Конверсия в интервью · '+conversion+'</p><div class="charts">'+
    bars("Новые вакансии",d.days.map(x=>[x.day,x.n]))+bars("Востребованные навыки",d.skills)+
    bars("Карточки по источникам",d.sources.map(x=>[x.source,x.n]))+
    bars("Этапы откликов",Object.entries(STATUS).map(([v,n])=>[n,d.stages[v]||0]))+
    '<article><h3>Средняя указанная зарплата</h3><p>По середине вилки или известной границе, без конвертации. Уточняйте период оплаты.</p>'+
    (d.salaries.map(x=>'<p><b>'+esc(x.country)+' · '+Number(x.amount).toLocaleString("ru-RU")+' '+esc(x.currency)+'</b> · '+x.n+' объявл.</p>').join("")||"Нет данных")+'</article>'+
    '<article><h3>Использование моделей сегодня</h3>'+d.usage.map(x=>'<p>'+esc(x.model)+' · '+x.n+' запросов · '+x.tokens+' токенов · '+(x.priced?"$"+Number(x.cost).toFixed(4):"без точной цены")+'</p>').join("")+'</article></div>';
}
const ruleFields=[["enabled","Новые совпадения в подборках","checkbox"],["threshold","Минимум соответствия, %","number"],["hour","Начиная с часа (0–23)","number"],["desktop","Windows","checkbox"],["telegram","Telegram","checkbox"],["email","Email","checkbox"]];
const loginFields=[["token","Токен бота","password"],["chat","Telegram Chat ID"],["smtp","SMTP-сервер · TLS 465"],["user","Почтовый адрес"],["password","Пароль приложения","password"],["recipient","Получатель"]];
async function inboxPage(){
  const d=await get("/inbox");
  $("tab-inbox").innerHTML='<h2>Уведомления</h2><p>Проверка раз в минуту при работающем локальном сервисе. Совпадения за последние 7 дней без повторов и откликов. Напоминания о контактах приходят в назначенный срок.</p><div class="form-grid">'+formFields("r-",ruleFields)+'</div><details id="delivery-settings"><summary>Настроить доставку · '+(d.configured?"учётные данные сохранены":"нет реквизитов")+'</summary><p>Внешние каналы получат должность, компанию и процент. Пустые поля сохраняют прежние настройки. Ключи шифруются Windows.</p><div class="form-grid">'+formFields("l-",loginFields.slice(0,2))+'</div><p>Введите токен из @BotFather. Для личного чата оставьте Chat ID пустым и нажмите кнопку ниже.</p><button id="tg-connect">Подключить Telegram</button><div id="tg-setup" role="status"></div><h3>Электронная почта</h3><div class="form-grid">'+formFields("l-",loginFields.slice(2))+'</div></details><div class="actions"><button id="save-rules">Сохранить</button><button id="read-all">Прочитать всё</button><button id="forget-login">Удалить реквизиты</button></div>'+
  d.items.map(row=>'<article><strong>'+(row.opened?"":"● ")+esc(row.message)+'</strong><p>'+dateLabel(row.created_at)+' · '+esc(({inbox:"В приложении",sent:"Отправлено",failed:"Ошибка доставки",pending:"В очереди"})[row.delivery])+'</p>'+(/^https:\/\//.test(row.url)?'<a href="'+esc(row.url)+'" target="_blank" rel="noopener noreferrer">Открыть вакансию ↗</a>':"")+'</article>').join("");
  fields("r-",ruleFields,{threshold:80,hour:9,...d.rules});
  const hint = document.createElement("p");
  $("delivery-settings").before(hint);
  $("r-threshold").oninput=()=>{
    hint.textContent=d.max_score==null ? "Пока нет оценок вакансий." :
      "Максимальное совпадение в оценённых подборках — "+d.max_score+"%."+
      (Number($("r-threshold").value)>d.max_score?" Сейчас ни одна вакансия не проходит этот порог.":"");
  };
  $("r-threshold").oninput();
  const setup=$("tg-setup");
  if(location.hash==="#telegram"){
    $("delivery-settings").open=true;
    $("l-token").focus();
    history.replaceState(null,"",location.pathname+location.search);
  }
  let pairing=null;
  function resetPairing(){
    pairing=null;
    setup.replaceChildren();
  }
  async function finishPairing(){
    const current=pairing;
    if(!current)return false;
    const result=await request("POST","/inbox/telegram",{token:current.token,code:current.code});
    if(!setup.isConnected||current!==pairing||credentials().token!==current.token)return false;
    $("l-chat").value=result.chat;
    ready();
    return true;
  }
  const credentials=()=>({token:$("l-token").value.trim(),chat:$("l-chat").value.trim()});
  $("l-token").oninput=$("l-chat").oninput=resetPairing;
  $("r-telegram").onchange=()=>{if($("r-telegram").checked)$("delivery-settings").open=true;else resetPairing();};
  function ready(){
    resetPairing();
    $("r-telegram").checked=true;
    setup.textContent="Чат найден. Для вакансий включите «Новые совпадения в подборках», выберите порог и нажмите «Сохранить».";
  }
  bind("tg-connect",async()=>{
    resetPairing();
    setup.textContent="Проверяю токен…";
    const input=credentials();
    try{
      const data=await request("POST","/inbox/telegram",input);
      if(!setup.isConnected||credentials().token!==input.token||credentials().chat!==input.chat)return;
      if(data.verified){ready();return;}
      $("r-telegram").checked=true;
      pairing={token:input.token,code:data.code};
      setup.innerHTML='<article><b>1. Запустите <span id="tg-name"></span></b>'+
        '<p>Сканируйте код камерой телефона. Откройте Telegram и нажмите «Запустить».</p>'+
        '<img id="tg-qr" alt="QR-код для запуска бота в Telegram">'+
        '<details id="tg-manual"><summary>Без камеры или через Telegram Web</summary>'+
        '<p>Откройте <a href="https://web.telegram.org/" target="_blank" rel="noopener noreferrer">Telegram Web</a> или приложение. Через поиск найдите <strong id="tg-handle"></strong>. Отправьте этому боту всю команду, включая код.</p>'+
        '<input id="tg-command" readonly aria-label="Команда для личного чата с ботом" autocomplete="off" spellcheck="false">'+
        '<button id="tg-copy">Скопировать команду</button>'+
        '<p><a id="tg-link" target="_blank" rel="noopener noreferrer">Открыть в Telegram Desktop ↗</a></p></details>'+
        '<p>Код действует 10 минут. Не пересылайте его другим людям.</p>'+
        '<b>2. Вернитесь сюда</b><p>Бот может не ответить в чате. Проверьте привязку здесь, затем сохраните настройки.</p>'+
        '<button id="tg-finish">Подтвердить привязку</button></article>';
      $("tg-name").textContent=$("tg-handle").textContent="@"+data.bot;
      $("tg-qr").src=data.qr;
      $("tg-link").href="https://t.me/"+encodeURIComponent(data.bot)+"?start="+encodeURIComponent(data.code);
      $("tg-command").value="/start "+data.code;
      $("tg-command").onclick=e=>e.target.select();
      bind("tg-copy",async()=>{
        const field=$("tg-command");
        try{
          await navigator.clipboard.writeText(field.value);
          toast("Команда скопирована. Отправьте её боту в Telegram.");
        }catch{
          field.focus();field.select();
          toast("Команда выделена. Скопируйте её вручную.");
        }
      });
      bind("tg-finish",finishPairing);
      setup.scrollIntoView({block:"start"});
    }catch(e){setup.textContent="";throw e;}
  });
  bind("save-rules",async()=>{
    if(pairing && !await finishPairing())return;
    const rules=collect("r-",ruleFields),login=collect("l-",loginFields);
    if((rules.email||rules.telegram)&&!confirm("Включить отправку уведомлений выбранным получателям?"))return;
    await request("PUT","/inbox",{rules,login:Object.values(login).some(Boolean)?login:null});await inboxPage();toast("Уведомления настроены");
  });
  bind("read-all",async()=>{await request("POST","/inbox/read",{});await inboxPage();unread();});
  bind("forget-login",async()=>{if(confirm("Отключить внешние каналы и удалить реквизиты?")){await request("PUT","/inbox",{rules:{...d.rules,email:false,telegram:false},clear:true});await inboxPage();}});
}
async function unread(){
  try{const r=await get("/inbox");const count=r.items.filter(n=>!n.opened).length;$("unread").textContent=count||"";}catch{}
}
async function enginesPage(){
  const d=await get("/engines");
  const extra=d.models, roles=[["scoring","Фоновая оценка",extra],["keywords","Перевод запросов",d.small?[...extra,"lab-0.8b"]:extra],["writing","Резюме и письма",d.large?[...extra,"colibri-35b"]:extra],["interview","Собеседования",extra],["vision","Текст с изображений",extra.filter(x=>x.includes("vl"))]];
  $("tab-engines").innerHTML='<h2>Модели и расходы</h2><p>'+esc(d.gpu||"Нет показателей GPU")+'</p><p>В работе · '+esc(d.running||"нет задач")+' / в очереди · '+d.queue+'</p><button id="manage-api">Настроить внешний API</button><h3>Локальные задачи</h3><p>Чат получает приоритет между задачами. Выбранный внешний API имеет приоритет для ручного анализа и документов. Перевод поисковых запросов всегда локальный. Для облачной фоновой оценки нужно отдельное разрешение.</p>'+
    '<div class="form-grid">'+roles.map(([id,n,models])=>'<label>'+n+'<select id="eng-'+id+'">'+opt("",id==="vision"?"Выключено":"Основная Qwen")+options(models)+'</select></label>').join("")+'</div>'+
    '<h3>Расчёт расходов API</h3><p>Тариф в USD за миллион токенов. Это ориентир, точную сумму проверьте у провайдера.</p><div class="form-grid">'+fld("rate-name","ID модели")+fld("rate-in","Вход","number")+fld("rate-out","Выход","number")+'</div><button id="save-engines">Сохранить настройки</button>';
  for(const [id] of roles)$("eng-"+id).value=d.routing[id]||"";
  const rates=d.routing.rates||{};
  $("rate-name").value=modelState?.active!=="local"?modelState?.profiles[modelState.active].model||"":"";
  $("rate-name").oninput=()=>{const rate=rates[$("rate-name").value]||[];$("rate-in").value=rate[0]??"";$("rate-out").value=rate[1]??"";};
  $("rate-name").oninput();
  bind("manage-api",()=>$("open-model").click());
  bind("save-engines",async()=>{
    if($("rate-name").value&&$("rate-in").value&&$("rate-out").value)rates[$("rate-name").value]=[+$("rate-in").value,+$("rate-out").value];
    await request("PUT","/engines",{...Object.fromEntries(roles.map(([key])=>[key,$("eng-"+key).value])),rates});
    toast("Настройки сохранены");
  });
}
window.careerView=tab=>{
  document.body.dataset.panel=tab;
  if(tab==="sources"){$("source-slot").append($("source-editor"));$("source-editor").open=true;}
  else if($("source-editor").parentElement===$("source-slot"))$("source-home").after($("source-editor"));
  const fn={home:()=>overview("home"),stats:()=>overview("stats"),sources:()=>overview("sources"),memory:memoryPage,docs:documentsPage,inbox:inboxPage,engines:enginesPage,practice:practicePage,favorites:()=>loadVacancies("favorites")}[tab];
  if(fn)guard(fn);
};
document.body.insertAdjacentHTML("beforeend",'<dialog id="detail-dialog"></dialog><div id="feedback" role="status" hidden></div>');
monitor(true);
unread();setInterval(unread,60000);
guard(async()=>{
  const data=await get("/engines");
  for(const name of data.models)if(![...$("chat-engine").options].some(o=>o.value===name))$("chat-engine").add(new Option(name,name));
});
if(location.hash==="#telegram")go("inbox");
else if(restoredTab)restoredTab.click();else window.careerView("vacancies");
window.addEventListener("hashchange",()=>{if(location.hash==="#telegram")go("inbox");});
if(restoredTab?.dataset.tab!=="applications")loadApplications();
