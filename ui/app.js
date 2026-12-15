"use strict";
const LORE = "http://127.0.0.1:8001";
const STORY = "http://127.0.0.1:8002";
const $ = id => document.getElementById(id);
const eventTypes = {
  COMPANION_JOIN:"Присоединение спутника", NPC_APPEAR:"Появление персонажа",
  RELATIONSHIP:"Отношения", WORLD_STATE:"Состояние мира", PLOT_MILESTONE:"Сюжетный рубеж",
  REVELATION:"Раскрытие тайны", CHARACTER_BACKSTORY:"Прошлое персонажа", CHARACTER_DEATH:"Гибель персонажа"
};
const charTypes = {COMPANION:"Спутник",NPC:"NPC",PROTAGONIST:"Главный герой",ANTAGONIST:"Антагонист"};
const roles = {REQUIRES:"Предшествует сцене",CREATES:"Создаётся в сцене",REFERENCES:"Упоминается"};
const participantRoles = {PARTICIPANT:"Участник",INITIATOR:"Инициатор",TARGET:"Цель действия",WITNESS:"Свидетель"};
const tabs = {
  chronicle:"Хроника сюжета",
  editor:"Редактор текста",
  events:"Вехи канона",
  characters:"Персонажи",
  graph:"Граф причин и следствий"
};
const state = {events:[],characters:[],stories:[],issues:[],tab:"chronicle",view:"tree",editing:null,
  originalContent:null,selectedEvent:null,issueGeneration:0,searchGeneration:0,checkGeneration:0,
  issueOnly:false,canonStatus:"loading",canonById:new Map(),sourceEvents:new Set(),
  searchReady:false,loadedSearchKey:null,reordering:false};
const esc = v => String(v ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;","'":"&#39;"})[c]);
const idOf = v => v ? Number(v) : null;
const el = id => $(id);
const nameOf = (rows,id,prop="name") => rows.find(x => x.id===id)?.[prop] || ("Удалено #"+id);
const eventName = id => nameOf(state.events,id,"title");
const charName = id => nameOf(state.characters,id);
function button(label, action, id, cls="") {
  return '<button type="button" class="button small '+cls+'" data-action="'+action+'"'+(id!=null?' data-id="'+Number(id)+'"':'')+'>'+esc(label)+'</button>';
}
function option(value,label,selected) {return '<option value="'+esc(value)+'"'+(String(value)===String(selected)?" selected":"")+'>'+esc(label)+'</option>'}
function enumOptions(obj, selected) {return Object.entries(obj).map(([k,v])=>option(k,v,selected)).join("")}
function entityOptions(rows, selected=null, prop="name", placeholder="Выбрать…") {
  let result=placeholder===null?"":option("",placeholder,selected);
  result+=rows.map(x=>option(x.id,x[prop],selected)).join("");
  if(selected && !rows.some(x=>x.id===Number(selected)))result+=option(selected,"Удалено #"+selected,selected);
  return result;
}
function tag(text,kind=""){return '<span class="tag '+kind+'">'+esc(text)+'</span>'}
function empty(text){return '<div class="empty">'+esc(text)+'</div>'}
function setNotice(message,kind="good"){const n=$("notice");n.textContent=message;n.className="notice "+kind;n.hidden=!message}
function reportError(error){
  let message=error.message || String(error);
  const ids=error.meta?.story_ids;
  if(error.meta?.warnings?.length)message+="\n"+error.meta.warnings.map(w=>w.message).join("\n");
  if(ids?.length)message+="\nСначала отвяжи ресурс от историй: "+ids.map(i=>"#"+i).join(", ");
  setNotice(message,"error");
  if ($("modal").open) {
    let box=$("modal-error");
    if(!box){box=document.createElement("div");box.id="modal-error";box.className="notice error";$("modal-body").prepend(box);}
    box.textContent=message;
  }
}
class APIError extends Error {
  constructor(status, error, trace){super(error?.message || "Ошибка HTTP "+status);this.status=status;this.code=error?.code;this.meta=error?.meta;this.trace=trace}
}
async function api(base,path,method="GET",body){
  let res;
  try{res=await fetch(base+path,{method,headers:body===undefined?{}:{"Content-Type":"application/json"},body:body===undefined?undefined:JSON.stringify(body)});}
  catch(_){throw new Error("Нет связи с "+(base===LORE?"Lore Service":"Story Service")+". Проверь, запущен ли сервер.")}
  const value=await res.json().catch(()=>null);
  if(!res.ok)throw new APIError(res.status,value?.errors?.[0],res.headers.get("TraceId"));
  if(!value || !("data" in value))throw new Error("Несовместимый ответ API: "+path);
  return value;
}
const data = async (...args) => (await api(...args)).data;
async function allPages(base,path,filter={},direct=false){
  const result=[];let offset=0;
  for(;;){
    const pagination={type:"offset",offset,limit:100};
    const response=await api(base,path,"POST",direct?pagination:{filter,pagination});
    result.push(...response.data);
    const total=response.meta?.pagination?.total ?? result.length;
    offset+=response.data.length;
    if(!response.data.length || offset>=total)break;
  }
  return result;
}
async function loadCatalog(){
  const results=await Promise.allSettled([
    allPages(LORE,"/api/v1/characters:search"),allPages(LORE,"/api/v1/world-events:search")
  ]);
  ["characters","events"].forEach((key,i)=>{if(results[i].status==="fulfilled")state[key]=results[i].value});
  const err=results.find(x=>x.status==="rejected");if(err)reportError(err.reason);
  const cf=$("character-filter").value,tf=$("type-filter").value;
  $("character-filter").innerHTML=entityOptions(state.characters,cf,"name","Все персонажи");
  $("type-filter").innerHTML=option("","Все категории",tf)+enumOptions(eventTypes,tf);
}
async function reload(){
  setNotice("");
  await loadCatalog();
  if(state.tab==="editor")refreshEditorChoices();
  await Promise.all([loadChronicle(),refreshIssues()]);
  renderEvents();renderCharacters();
  if(state.tab==="graph")renderGraph();
}
function chronicleSearchKey(){return JSON.stringify([$("search").value.trim(),$("character-filter").value])}
async function loadChronicle(){
  const generation=++state.searchGeneration;
  const key=chronicleSearchKey();state.searchReady=false;renderChronicle();
  const f={};const q=$("search").value.trim();const char=idOf($("character-filter").value);
  if(q)f.query=q;if(char)f.character_id=char;
  try{const stories=await allPages(STORY,"/api/v1/stories:search",f);
    if(generation!==state.searchGeneration)return;
    state.stories=stories;state.loadedSearchKey=key;state.searchReady=true;renderChronicle();
  }catch(e){if(generation===state.searchGeneration)reportError(e)}
}
function switchTab(tab){
  if(tab==="issues"){tab="chronicle";state.issueOnly=true}
  if(!Object.hasOwn(tabs,tab))return;
  const changed=state.tab!==tab;
  state.tab=tab;
  if(changed){document.documentElement.scrollTop=0;document.body.scrollTop=0}
  if(location.hash!=="#"+tab)history.replaceState(null,"","#"+tab);
  document.querySelectorAll(".pane").forEach(p=>p.hidden=p.id!=="tab-"+tab);
  document.querySelectorAll(".nav").forEach(b=>{
    const active=b.dataset.tab===tab;
    b.classList.toggle("active",active);
    if(active){
      b.setAttribute("aria-current","page");
      const nav=b.parentElement, frame=nav.getBoundingClientRect(), rect=b.getBoundingClientRect();
      if(rect.left<frame.left)nav.scrollLeft-=frame.left-rect.left;
      else if(rect.right>frame.right)nav.scrollLeft+=rect.right-frame.right;
    }else b.removeAttribute("aria-current");
  });
  document.querySelectorAll("[data-section]").forEach(b=>b.hidden=b.dataset.section!==tab);
  $("heading").textContent=tabs[tab];document.title=tabs[tab];
  if(tab==="chronicle"){renderChronicle();if(changed){void loadChronicle();void refreshIssues()}}
  if(tab==="graph"){renderGraph();if(state.selectedEvent)showGraphDetail(state.selectedEvent)}
  if(tab==="characters")renderCharacters();
  if(tab==="events")renderEvents();
  if(tab==="editor")refreshEditorChoices();
}
function storyCheck(s){
  const result=state.canonStatus==="ready"?state.canonById.get(s.id):null;
  return {checked:Boolean(result?.canon_checked),warnings:result?.warnings||[]};
}
function canonMarker(s){
  const check=storyCheck(s);
  if(state.canonStatus==="loading")return "";
  if(!check.checked)return button("Не проверена","story-issues",s.id,"canon-marker unchecked");
  if(check.warnings.length)return button("⚠ Замечания: "+check.warnings.length,"story-issues",s.id,"canon-marker");
  return "";
}
function renderCanonFilter(){
  const b=$("canon-filter");
  const rows=state.canonStatus==="ready"?state.issues:state.stories;
  const problems=state.canonStatus==="ready"?rows.filter(s=>s.canon_checked&&s.warnings.length).length:0;
  const uncertain=state.canonStatus==="ready"?rows.filter(s=>!s.canon_checked).length:rows.length;
  b.setAttribute("aria-pressed",String(state.issueOnly));
  b.classList.toggle("selected",state.issueOnly);
  b.classList.toggle("has-issues",Boolean(problems||uncertain)&&state.canonStatus!=="loading");
  b.textContent=state.canonStatus==="loading"?"Канон: проверка…":
    state.canonStatus==="error"?"Канон: не проверен":
    problems||uncertain?[problems?"⚠ С замечаниями: "+problems:"",uncertain?"Не проверены: "+uncertain:""].filter(Boolean).join(" · "):
    rows.length?"✓ Без замечаний":"Канон: нет текстов";
  b.disabled=state.canonStatus==="loading"||(!state.issueOnly&&state.canonStatus==="ready"&&!problems&&!uncertain);
  b.title=state.issueOnly?"Показать все тексты":"Показать только тексты с замечаниями или без проверки (счётчик по всем историям)";
}
const isSource=s=>(s.events||[]).some(e=>e.role==="CREATES");
const storySort=(a,b)=>Number(isSource(b))-Number(isSource(a))||a.sort_order-b.sort_order||a.id-b.id;
function orderControls(s,move){
  if(!move)return "";
  const arrow=(symbol,label,neighbor)=>'<button type="button" class="button small story-arrow" data-action="story-move" data-id="'+s.id+'" data-event="'+move.eventId+'"'+(neighbor?' data-neighbor="'+neighbor+'"':'')+' aria-label="'+label+'" title="'+(move.blocked?"Сними фильтры, чтобы менять порядок":label)+'"'+(!neighbor||move.blocked||state.reordering?' disabled':'')+'>'+symbol+'</button>';
  return '<div class="story-order" role="group" aria-label="Порядок текста">'+arrow("▲","Переместить текст выше",move.up)+arrow("▼","Переместить текст ниже",move.down)+'</div>';
}
function storyCard(s,origin=false,move=null){
  const chips=(s.character_ids||[]).map(id=>tag(charName(id))).join("");
  return '<article class="story-card '+(origin?"origin":"")+'"><div class="left">'+
    (origin?'<div>'+tag("Текст-первоисточник","good")+'</div>':"")+'<h3>'+esc(s.title)+'</h3><p>'+esc(s.summary||"Без аннотации")+
    '</p><div class="tags">'+(s.file_path?tag(s.file_path.split(/[\\/]/).pop()):tag("Без файла","warn"))+chips+canonMarker(s)+'</div>'+
    (s.search_excerpt?'<div class="excerpt">'+esc(s.search_excerpt)+'</div>':"")+
    '</div><div class="actions">'+orderControls(s,move)+button("Читать","story-read",s.id)+button("Редактировать","story-edit",s.id)+button("Удалить","story-delete",s.id,"danger")+'</div></article>';
}
function renderChronicle(){
  $("view-tree").classList.toggle("selected",state.view==="tree");$("view-list").classList.toggle("selected",state.view==="list");
  renderCanonFilter();
  const category=$("type-filter").value, activeFilter=Boolean($("search").value.trim()||$("character-filter").value||state.issueOnly);
  const visibleStories=state.stories.filter(s=>{
    if(!state.issueOnly)return true;
    const check=storyCheck(s);
    return !check.checked||check.warnings.length;
  });
  const known=new Set(state.events.map(x=>x.id));
  const assigned=new Map(),outside=[];
  for(const s of visibleStories){
    // The API defines the same stable groups used when persisting order.
    const milestones=(s.chronicle_event_ids||[]).filter(id=>known.has(id));
    for(const milestone of milestones){if(!assigned.has(milestone))assigned.set(milestone,[]);assigned.get(milestone).push(s)}
    if(!milestones.length)outside.push(s);
  }
  if(state.view==="list"){
    const rows=visibleStories.filter(s=>!category||state.events.some(e=>e.type===category&&(e.id===s.primary_event_id||s.events.some(l=>l.event_id===e.id))));
    $("chronicle-list").innerHTML=rows.map(s=>storyCard(s,s.events.some(e=>e.role==="CREATES"))).join("")||empty(state.issueOnly?"Нет текстов с замечаниями или без проверки.":"Тексты не найдены.");return;
  }
  let html=state.events.filter(e=>(!category||e.type===category)&&(!activeFilter||assigned.has(e.id))).map(e=>{
    const rows=(assigned.get(e.id)||[]).sort(storySort);
    const ordinary=rows.filter(s=>!isSource(s));
    const blockMovement=activeFilter||!state.searchReady||state.loadedSearchKey!==chronicleSearchKey();
    return '<article class="milestone"><div class="milestone-head"><div class="stack compact"><div class="tags">'+tag("Веха "+e.sort_order)+tag(eventTypes[e.type]||e.type)+'</div><h2>'+esc(e.title)+'</h2><p class="muted">'+esc(e.description||"")+'</p><div class="tags">'+e.participants.map(p=>tag(charName(p.character_id))).join("")+'</div></div><div class="actions">'+button("+ Текст","story-at",e.id)+(state.canonStatus==="ready"&&!state.sourceEvents.has(e.id)?button("+ Первоисточник","story-origin",e.id):"")+button("Правка","event-edit",e.id)+'</div></div><div class="milestone-body">'+
      (rows.map(s=>{
        const i=ordinary.findIndex(row=>row.id===s.id);
        return storyCard(s,isSource(s),i<0?null:{eventId:e.id,up:ordinary[i-1]?.id,down:ordinary[i+1]?.id,blocked:blockMovement});
      }).join("")||'<p class="muted">Пока нет текстов в этом периоде.</p>')+'</div></article>';
  }).join("");
  if(outside.length&&!category)html+='<div class="panel stack"><h2>Вне ключевых вех</h2>'+outside.map(s=>storyCard(s,s.events.some(l=>l.role==="CREATES"))).join("")+'</div>';
  $("chronicle-list").innerHTML=html||empty(state.issueOnly?"Нет текстов с замечаниями или без проверки.":"Нет подходящих вех или текстов.");
}
function participantTags(e){return e.participants.map(p=>tag(charName(p.character_id)+" · "+(participantRoles[p.role]||p.role))).join("")}
function renderEvents(){
  $("event-list").innerHTML=state.events.map((e,i)=>'<article class="story-card"><div class="left"><div class="tags">'+tag("#"+e.sort_order)+tag(eventTypes[e.type]||e.type)+'</div><h3>'+esc(e.title)+'</h3><p>'+esc(e.description||"")+'</p><div class="tags">'+participantTags(e)+'</div>'+
   (e.parent_ids.length?'<small>Предпосылки: '+esc(e.parent_ids.map(eventName).join(", "))+'</small>':"")+'</div><div class="actions">'+
   '<button class="button small" data-action="up" data-id="'+e.id+'"'+(i===0?" disabled":"")+' aria-label="Переместить выше">↑</button><button class="button small" data-action="down" data-id="'+e.id+'"'+(i===state.events.length-1?" disabled":"")+' aria-label="Переместить ниже">↓</button>'+
   button("Граф","event-graph",e.id)+button("Редактировать","event-edit",e.id)+button("Удалить","event-delete",e.id,"danger")+'</div></article>').join("")||empty("Создай первую веху.");
}
function portrait(c){
  if(c.portrait_url && /^https?:\/\//i.test(c.portrait_url))return '<img class="portrait" src="'+esc(c.portrait_url)+'" alt="" referrerpolicy="no-referrer" loading="lazy">';
  return '<span class="portrait">'+esc(c.name.trim().slice(0,2).toUpperCase())+'</span>';
}
function renderCharacters(){
  $("character-list").innerHTML=state.characters.map(c=>'<article class="card"><div class="profile-head">'+portrait(c)+'<div><h3>'+esc(c.name)+'</h3><small>'+esc(charTypes[c.type]||c.type)+(c.faction?' · '+esc(c.faction):"")+'</small></div></div><p>'+esc(c.description||"Без описания")+'</p><div class="tags">'+tag((c.relationships?.length||0)+" связей")+'</div><div class="actions">'+button("Открыть карточку","character-read",c.id)+button("Правка","character-edit",c.id)+button("Удалить","character-delete",c.id,"danger")+'</div></article>').join("")||empty("Персонажей ещё нет.");
}
function showModal(title,body){const m=$("modal");$("modal-body").innerHTML='<div class="modal-top"><h2>'+esc(title)+'</h2><button type="button" class="button small" data-action="modal-close" aria-label="Закрыть">✕</button></div>'+body;if(!m.open)m.showModal()}
function closeModal(){$("modal").close()}
function warningHTML(warnings,checked=true,showCodes=true){
  if(!checked && !warnings.length)return '<p class="muted">Канон ещё не проверен.</p>';
  if(!warnings.length)return '<div class="tags">'+tag("Канон соблюдён","good")+'</div>';
  return '<ul class="warning-list">'+warnings.map(w=>'<li>'+(showCodes?'<strong>'+esc(w.code)+'</strong> — ':'')+esc(w.message)+'</li>').join("")+'</ul>';
}
async function showStoryIssues(id){
  const s=await data(STORY,"/api/v1/stories/"+id);
  if(state.canonStatus==="ready"){state.canonById.set(id,s);state.issues=state.issues.map(row=>row.id===id?s:row);renderChronicle()}
  showModal(s.title,'<div class="stack"><h3>Проверка канона</h3>'+warningHTML(s.warnings,s.canon_checked,false)+
    '<div class="actions">'+button("Исправить связи","story-edit",id,"primary")+'</div></div>');
}
async function readStory(id){
  const s=await data(STORY,"/api/v1/stories/"+id);
  showModal(s.title,'<div class="stack"><p class="muted">'+esc(s.summary||"")+'</p><div class="tags">'+(s.file_path?tag(s.file_path):tag("Файл отсутствует","warn"))+'</div>'+warningHTML(s.warnings,s.canon_checked)+'<div class="reading-text">'+esc(s.content??"Текст пока отсутствует.")+'</div><div class="actions">'+button("Редактировать","story-edit",id)+'</div></div>');
}
function characterChoices(selected){
  return state.characters.map(c=>'<label><input type="checkbox" value="'+c.id+'"'+(selected.includes(c.id)?" checked":"")+'>'+esc(c.name)+'</label>').join("")+
  selected.filter(id=>!state.characters.some(c=>c.id===id)).map(id=>'<label><input type="checkbox" value="'+id+'" checked>Удалён #'+id+'</label>').join("");
}
function checkedCharacters(){return Array.from($("story-characters").querySelectorAll("input:checked")).map(i=>Number(i.value))}
function addStoryLink(eventId=null,role="REQUIRES"){
  $("story-links").insertAdjacentHTML("beforeend",'<div class="row-fields story-link"><select class="link-id" aria-label="Веха">'+entityOptions(state.events,eventId,"title")+'</select><select class="link-role" aria-label="Роль">'+enumOptions(roles,role)+'</select>'+button("×","row-remove",null,"danger")+'</div>');
}
function refreshEditorChoices(){
  const selected=checkedCharacters();
  $("story-characters").innerHTML=characterChoices(selected)||'<p class="muted">Сначала создай персонажей.</p>';
  const primary=$("story-primary").value;$("story-primary").innerHTML=entityOptions(state.events,primary,"title","Без основной вехи");
  for(const row of $("story-links").querySelectorAll(".link-id")){const value=row.value;row.innerHTML=entityOptions(state.events,value,"title")}
}
function setEditor(s=null,primary=null,origin=false,openEditor=true){
  state.editing=s?.id??null;state.originalContent=s?.content??null;
  $("editor-title").textContent=s?"Редактирование истории":"Новая история";
  $("editor-id").textContent=s?"#"+s.id:"";$("story-title").value=s?.title??"";$("story-summary").value=s?.summary??"";$("story-content").value=s?.content??"";
  $("story-primary").innerHTML=entityOptions(state.events,s?.primary_event_id??primary,"title","Без основной вехи");
  $("story-characters").innerHTML=characterChoices(s?.character_ids??[]);
  $("story-links").innerHTML="";
  (s?.events??[]).forEach(e=>addStoryLink(e.event_id,e.role));
  if(origin&&primary)addStoryLink(primary,"CREATES");
  $("origin-options").open=false;$("new-event-title").value="";$("new-event-type").innerHTML=enumOptions(eventTypes,"PLOT_MILESTONE");
  $("precheck").innerHTML=s?warningHTML(s.warnings,s.canon_checked):'<p class="muted">Канон ещё не проверен.</p>';
  updateWordCount();if(openEditor)switchTab("editor");
}
async function editStory(id){const s=await data(STORY,"/api/v1/stories/"+id);closeModal();setEditor(s)}
function draft(){
  const events=Array.from($("story-links").querySelectorAll(".story-link")).map(r=>({event_id:idOf(r.querySelector(".link-id").value),role:r.querySelector(".link-role").value})).filter(e=>e.event_id);
  return {primary_event_id:idOf($("story-primary").value),character_ids:checkedCharacters(),events};
}
async function checkDraft(){
  const generation=++state.checkGeneration;
  $("precheck").textContent="Проверяю…";
  try{const result=await data(STORY,"/api/v1/stories:check","POST",draft());if(generation!==state.checkGeneration)return;
    $("precheck").innerHTML=warningHTML(result.warnings,result.canon_checked)+($("new-event-title").value.trim()?'<p class="muted">Новая веха будет дополнительно проверена после создания.</p>':"");
  }catch(e){if(generation===state.checkGeneration)$("precheck").textContent="Канон не проверен: "+e.message}
}
async function saveStory(e){
  e.preventDefault();const save=$("save-story");save.disabled=true;
  try{
    const title=$("story-title").value.trim();if(!title)throw new Error("Введи название.");
    let payload=draft();
    const newTitle=$("new-event-title").value.trim();
    if($("origin-options").open&&newTitle){
      const parents=[...new Set([...payload.events.filter(l=>l.role==="REQUIRES").map(l=>l.event_id),...(payload.primary_event_id?[payload.primary_event_id]:[])])];
      const created=await data(LORE,"/api/v1/world-events","POST",{title:newTitle,type:$("new-event-type").value,parent_ids:parents,participants:payload.character_ids.map(character_id=>({character_id,role:"PARTICIPANT"}))});
      await loadCatalog();
      $("story-primary").innerHTML=entityOptions(state.events,created.id,"title","Без основной вехи");
      parents.forEach(pid=>{if(!payload.events.some(l=>l.event_id===pid&&l.role==="REQUIRES"))addStoryLink(pid,"REQUIRES")});
      addStoryLink(created.id,"CREATES");$("new-event-title").value="";$("origin-options").open=false;payload=draft();
      setNotice("Веха создана. Если запись текста не удастся, она останется в каноне и будет доступна повторно.","warn");
    }
    const content=$("story-content").value;
    payload={...payload,title,summary:$("story-summary").value.trim()||null};
    if(!state.editing||content!==(state.originalContent??""))payload.content=content;
    const s=await data(STORY,"/api/v1/stories"+(state.editing?"/"+state.editing:""),state.editing?"PATCH":"POST",payload);
    state.editing=s.id;state.originalContent=content;$("editor-id").textContent="#"+s.id;$("editor-title").textContent="Редактирование истории";
    $("precheck").innerHTML=warningHTML(s.warnings,s.canon_checked);
    setNotice("Текст сохранён."+(s.warnings.length?" Есть замечания — они доступны здесь и в хронике.":""),s.warnings.length?"warn":"good");
    await Promise.all([loadChronicle(),refreshIssues()]);
  }catch(err){reportError(err)}finally{save.disabled=false}
}
function updateWordCount(){const value=$("story-content").value.trim();$("word-count").textContent=(value?value.split(/\s+/).length:0)+" слов"}
function rowSelect(rows,id,prop,role,roleOpts,kind){
  return '<div class="row-fields '+kind+'"><select class="item-id" aria-label="Объект">'+entityOptions(rows,id,prop)+'</select><select class="item-role" aria-label="Роль">'+enumOptions(roleOpts,role)+'</select>'+button("×","row-remove",null,"danger")+'</div>';
}
function eventModal(id=null){
  const e=state.events.find(x=>x.id===id);
  const parents=e?.parent_ids||[];
  showModal(e?"Редактировать веху":"Новая веха",'<form class="modal-form" id="event-form"><label>Название<input id="event-title" maxlength="200" required value="'+esc(e?.title)+'"></label><label>Тип<select id="event-type">'+enumOptions(eventTypes,e?.type||"PLOT_MILESTONE")+'</select></label><label>Описание<textarea id="event-desc" rows="3" maxlength="1000">'+esc(e?.description)+'</textarea></label><div class="section-title"><label>Участники и роли</label>'+button("+ Участник","participant-add")+'</div><div class="stack compact" id="participants">'+(e?.participants||[]).map(p=>rowSelect(state.characters,p.character_id,"name",p.role,participantRoles,"participant")).join("")+'</div><label>Предшествующие вехи</label><div class="choice-list" id="event-parents">'+state.events.filter(x=>x.id!==id).map(x=>'<label><input type="checkbox" value="'+x.id+'"'+(parents.includes(x.id)?" checked":"")+'>'+esc(x.title)+'</label>').join("")+'</div><button class="button primary" type="submit">Сохранить веху</button></form>');
  $("event-form").addEventListener("submit",async ev=>{
    ev.preventDefault();const submit=ev.target.querySelector('button[type="submit"]');submit.disabled=true;
    try{const payload={title:$("event-title").value.trim(),type:$("event-type").value,description:$("event-desc").value.trim()||null,
      parent_ids:Array.from($("event-parents").querySelectorAll("input:checked")).map(x=>Number(x.value)),
      participants:Array.from($("participants").querySelectorAll(".participant")).map(r=>({character_id:idOf(r.querySelector(".item-id").value),role:r.querySelector(".item-role").value})).filter(p=>p.character_id)};
      await data(LORE,"/api/v1/world-events"+(id?"/"+id:""),id?"PATCH":"POST",payload);
      closeModal();await afterCanonChange("Веха сохранена.");
    }catch(err){reportError(err)}finally{submit.disabled=false}
  });
}
async function moveEvent(id,amount){
  const index=state.events.findIndex(e=>e.id===id),target=index+amount;
  if(index<0||target<0||target>=state.events.length)return;
  const next=[...state.events];[next[index],next[target]]=[next[target],next[index]];
  const body={items:next.map((e,i)=>({event_id:e.id,sort_order:i+1})),confirmed_dependency_ids:[]};
  try{await data(LORE,"/api/v1/world-events:reorder","POST",body)}
  catch(e){const deps=e.meta?.dependencies;if(!deps?.length)throw e;
    if(!confirm("Новый порядок нарушит связи:\n"+deps.map(d=>d.parent_title+" → "+d.child_title).join("\n")+"\nУдалить только эти связи и переместить веху?"))return;
    body.confirmed_dependency_ids=e.meta.required_confirmation_ids;
    await data(LORE,"/api/v1/world-events:reorder","POST",body);
  }
  await afterCanonChange("Хронология обновлена.");
}
function relationshipRow(targetId=null,label="",currentId=null){
  return '<div class="row-fields relationship"><select class="target" aria-label="Персонаж">'+entityOptions(state.characters.filter(c=>c.id!==currentId),targetId)+'</select><input class="relation-label" maxlength="200" value="'+esc(label)+'" placeholder="Отношение" aria-label="Отношение">'+button("×","row-remove",null,"danger")+'</div>';
}
function characterModal(id=null){
  const c=state.characters.find(x=>x.id===id);
  showModal(c?"Редактировать персонажа":"Новый персонаж",'<form class="modal-form" id="character-form" data-id="'+(id||"")+'"><label>Имя<input id="char-name" maxlength="100" required value="'+esc(c?.name)+'"></label><label>Тип<select id="char-type">'+enumOptions(charTypes,c?.type||"COMPANION")+'</select></label><label>Краткое описание<textarea id="char-desc" maxlength="500" rows="3">'+esc(c?.description)+'</textarea></label><label>Биография<textarea id="char-bio" maxlength="8000" rows="6">'+esc(c?.biography)+'</textarea></label><label>Фракция<input id="char-faction" maxlength="200" value="'+esc(c?.faction)+'"></label><label>URL портрета (HTTP/HTTPS)<input id="char-portrait" type="url" value="'+esc(c?.portrait_url)+'" placeholder="https://…"></label><div class="section-title"><label>Отношения</label>'+button("+ Связь","relationship-add")+'</div><div class="stack compact" id="relationships">'+(c?.relationships||[]).map(r=>relationshipRow(r.target_id,r.label,id)).join("")+'</div><button class="button primary" type="submit">Сохранить персонажа</button></form>');
  $("character-form").addEventListener("submit",async e=>{e.preventDefault();const submit=e.target.querySelector('button[type="submit"]');submit.disabled=true;
    try{const payload={name:$("char-name").value.trim(),type:$("char-type").value,description:$("char-desc").value.trim()||null,biography:$("char-bio").value.trim()||null,
      faction:$("char-faction").value.trim()||null,portrait_url:$("char-portrait").value.trim()||null,
      relationships:Array.from($("relationships").querySelectorAll(".relationship")).map(r=>({target_id:idOf(r.querySelector(".target").value),label:r.querySelector(".relation-label").value.trim()})).filter(r=>r.target_id)};
      await data(LORE,"/api/v1/characters"+(id?"/"+id:""),id?"PATCH":"POST",payload);
      closeModal();await afterCanonChange("Персонаж сохранён.");
    }catch(err){reportError(err)}finally{submit.disabled=false}
  });
}
async function readCharacter(id){
  const c=await data(LORE,"/api/v1/characters/"+id);
  let stories=[];let storiesUnavailable=false;try{stories=await allPages(STORY,"/api/v1/stories:search",{character_id:id})}catch(_){storiesUnavailable=true}
  const events=state.events.filter(e=>e.participants.some(p=>p.character_id===id));
  showModal(c.name,'<div class="stack"><div class="profile-head">'+portrait(c)+'<div><h3>'+esc(charTypes[c.type]||c.type)+'</h3><small>'+esc(c.faction||"Без фракции")+'</small></div></div><p>'+esc(c.description||"")+'</p><h3>Биография</h3><div class="reading-text">'+esc(c.biography||"Биография ещё не заполнена.")+'</div><h3>Отношения</h3><div class="mini-list">'+(c.relationships.map(r=>'<button class="button" data-action="character-read" data-id="'+r.target_id+'">'+esc(charName(r.target_id))+' — '+esc(r.label)+'</button>').join("")||'<p>Нет связей.</p>')+'</div><h3>Личная хронология</h3><div class="mini-list">'+(events.map(e=>button("#"+e.sort_order+" "+e.title,"event-graph",e.id)).join("")||'<p>Нет вех.</p>')+'</div><h3>Истории персонажа</h3><div class="mini-list">'+(stories.map(s=>button(s.title,"story-read",s.id)).join("")||(storiesUnavailable?'<p>Story Service недоступен.</p>':'<p>Нет связанных текстов.</p>'))+'</div>'+button("Редактировать","character-edit",id)+'</div>');
}
function renderGraph(){
  const list=state.events;
  const columns=$("graph-columns");
  if(!list.length){columns.innerHTML=empty("Создай вехи, чтобы построить граф.");$("graph-lines").width=0;return}
  const levels=new Map(), byLevel=new Map();
  for(const e of list){
    const level=Math.max(0,...e.parent_ids.map(id=>(levels.get(id)??-1)+1));
    levels.set(e.id,level);if(!byLevel.has(level))byLevel.set(level,[]);byLevel.get(level).push(e);
  }
  columns.innerHTML=[...byLevel.entries()].sort((a,b)=>a[0]-b[0]).map(([level,rows])=>'<div class="graph-col"><small>Уровень '+(level+1)+'</small>'+rows.map(e=>
    '<button type="button" class="graph-node '+(state.selectedEvent===e.id?"selected":"")+'" id="node-'+e.id+'" data-action="graph-select" data-id="'+e.id+'"><small>#'+e.sort_order+' · '+esc(eventTypes[e.type]||e.type)+'</small><strong>'+esc(e.title)+'</strong><small>Предпосылки: '+e.parent_ids.length+' · Последствия: '+e.child_ids.length+'</small></button>').join("")+'</div>').join("");
  requestAnimationFrame(drawGraphEdges);
}
function drawGraphEdges(){
  if(state.tab!=="graph")return;
  const world=$("graph-world"),canvas=$("graph-lines"), rect=world.getBoundingClientRect();
  const scale=window.devicePixelRatio||1;
  canvas.width=Math.ceil(world.scrollWidth*scale);canvas.height=Math.ceil(world.scrollHeight*scale);
  canvas.style.width=world.scrollWidth+"px";canvas.style.height=world.scrollHeight+"px";
  const ctx=canvas.getContext("2d");if(!ctx)return;ctx.scale(scale,scale);ctx.lineWidth=1.7;
  for(const e of state.events){
    const child=$("node-"+e.id);if(!child)continue;const c=child.getBoundingClientRect();
    for(const parentId of e.parent_ids){
      const parent=$("node-"+parentId);if(!parent)continue;const p=parent.getBoundingClientRect();
      const x1=p.right-rect.left,y1=p.top+p.height/2-rect.top,x2=c.left-rect.left-5,y2=c.top+c.height/2-rect.top;
      const highlight=state.selectedEvent===e.id||state.selectedEvent===parentId;
      ctx.strokeStyle=highlight?"#8ce4de":"#668f96";ctx.fillStyle=ctx.strokeStyle;
      const mid=Math.max(18,(x2-x1)/2);ctx.beginPath();ctx.moveTo(x1,y1);ctx.bezierCurveTo(x1+mid,y1,x2-mid,y2,x2,y2);ctx.stroke();
      ctx.beginPath();ctx.moveTo(x2+5,y2);ctx.lineTo(x2-4,y2-4);ctx.lineTo(x2-4,y2+4);ctx.fill();
    }
  }
}
function closure(id,property){
  const result=new Set(),queue=[id];while(queue.length){
    const nextId=queue.shift();
    const current=state.events.find(e=>e.id===nextId);if(!current)continue;
    for(const next of current[property]||[]){if(!result.has(next)&&next!==id){result.add(next);queue.push(next)}}
  }
  return state.events.filter(e=>result.has(e.id));
}
async function showGraphDetail(id){
  const e=state.events.find(e=>e.id===id);if(!e){$("graph-detail").innerHTML=empty("Веха удалена.");return}
  state.selectedEvent=id;document.querySelectorAll(".graph-node").forEach(n=>n.classList.toggle("selected",Number(n.dataset.id)===id));drawGraphEdges();
  const ancestors=closure(id,"parent_ids"),descendants=closure(id,"child_ids");
  $("graph-detail").innerHTML='<div class="section-title"><h2>'+esc(e.title)+'</h2>'+button("Редактировать","event-edit",e.id)+'</div><p class="muted">'+esc(e.description||"")+'</p><div class="tags">'+participantTags(e)+'</div><h3>Предпосылки</h3><div class="mini-list">'+(ancestors.map(a=>button("#"+a.sort_order+" "+a.title,"graph-select",a.id)).join("")||'<p>Нет предпосылок.</p>')+'</div><h3>Зависимые события</h3><div class="mini-list">'+(descendants.map(a=>button("#"+a.sort_order+" "+a.title,"graph-select",a.id)).join("")||'<p>Нет зависимых событий.</p>')+'</div><h3>Связанные тексты</h3><div id="graph-stories" class="mini-list">Загрузка…</div>';
  try{const stories=await allPages(STORY,"/api/v1/stories:search",{event_id:id});
    if(state.selectedEvent===id&&$("graph-stories"))$("graph-stories").innerHTML=stories.map(s=>button(s.title,"story-read",s.id)).join("")||'<p>Нет связанных текстов.</p>';
  }catch(err){if(state.selectedEvent===id&&$("graph-stories"))$("graph-stories").textContent=err.message}
}
async function refreshIssues(){
  const generation=++state.issueGeneration;
  state.canonStatus="loading";renderChronicle();
  try{
    // Unfiltered metadata: source occupancy must not depend on Chronicle filters.
    const rows=await allPages(STORY,"/api/v1/stories:check-all",{},true);
    if(generation!==state.issueGeneration)return;
    state.issues=rows;state.canonById=new Map(rows.map(s=>[s.id,s]));
    state.sourceEvents=new Set(rows.flatMap(s=>s.events.filter(e=>e.role==="CREATES").map(e=>e.event_id)));
    state.canonStatus="ready";
  }catch(err){
    if(generation!==state.issueGeneration)return;
    state.canonStatus="error";state.canonById.clear();
  }
  renderChronicle();
}
async function afterCanonChange(message){
  await loadCatalog();renderEvents();renderCharacters();refreshEditorChoices();await Promise.all([loadChronicle(),refreshIssues()]);
  if(state.tab==="graph"){renderGraph();if(state.selectedEvent)await showGraphDetail(state.selectedEvent)}
  setNotice(message);
}
async function moveStory(trigger,id){
  if(state.reordering||trigger.disabled||state.view!=="tree")return;
  const eventId=idOf(trigger.dataset.event),neighbor=idOf(trigger.dataset.neighbor);
  if(!eventId||!neighbor)return;
  state.reordering=true;renderChronicle();
  try{
    const positions=await data(STORY,"/api/v1/stories:reorder","POST",{event_id:eventId,story_id:id,neighbor_id:neighbor});
    const byId=new Map(positions.map(row=>[row.id,row.sort_order]));
    for(const story of state.stories)if(byId.has(story.id))story.sort_order=byId.get(story.id);
    await loadChronicle();
  }catch(err){await loadChronicle();throw err}
  finally{state.reordering=false;renderChronicle()}
}
async function deleteResource(base,path,kind,id){
  if(!confirm("Удалить "+kind+" #"+id+"? Связанные записи будут защищены сервером."))return;
  await data(base,path+"/"+id,"DELETE");
  if(base===LORE)await afterCanonChange("Ресурс удалён.");
  else{if(state.editing===id)setEditor(null,null,false,false);await Promise.all([loadChronicle(),refreshIssues()]);setNotice("История удалена.")}
}
document.addEventListener("click",async ev=>{
  const tab=ev.target.closest("[data-tab]");if(tab){switchTab(tab.dataset.tab);return}
  const trigger=ev.target.closest("[data-action]");if(!trigger)return;
  const action=trigger.dataset.action,id=idOf(trigger.dataset.id);
  try{
    switch(action){
      case "modal-close":closeModal();break;
      case "row-remove":trigger.closest(".row-fields").remove();break;
      case "reload":await reload();break;
      case "story-new":if(!state.editing&&$("story-title").value.trim()&&!confirm("Очистить текущий черновик?"))return;setEditor();break;
      case "story-at":setEditor(null,id);break;
      case "story-origin":if(state.canonStatus==="ready"&&!state.sourceEvents.has(id))setEditor(null,id,true);break;
      case "story-issues":await showStoryIssues(id);break;
      case "story-move":await moveStory(trigger,id);break;
      case "story-read":await readStory(id);break;
      case "story-edit":await editStory(id);break;
      case "story-delete":await deleteResource(STORY,"/api/v1/stories","историю",id);break;
      case "story-link-add":addStoryLink();break;
      case "event-new":eventModal();break;
      case "event-edit":eventModal(id);break;
      case "event-delete":await deleteResource(LORE,"/api/v1/world-events","веху",id);break;
      case "up":await moveEvent(id,-1);break;
      case "down":await moveEvent(id,1);break;
      case "participant-add":$("participants").insertAdjacentHTML("beforeend",rowSelect(state.characters,null,"name","PARTICIPANT",participantRoles,"participant"));break;
      case "character-new":characterModal();break;
      case "character-edit":characterModal(id);break;
      case "character-read":await readCharacter(id);break;
      case "character-delete":await deleteResource(LORE,"/api/v1/characters","персонажа",id);break;
      case "relationship-add":$("relationships").insertAdjacentHTML("beforeend",relationshipRow(null,"",idOf($("character-form").dataset.id)));break;
      case "event-graph":closeModal();state.selectedEvent=id;switchTab("graph");break;
      case "graph-select":await showGraphDetail(id);break;
    }
  }catch(err){reportError(err)}
});
$("modal").addEventListener("click",e=>{if(e.target===$("modal"))closeModal()});
$("story-form").addEventListener("submit",saveStory);
$("check-draft").addEventListener("click",checkDraft);
$("canon-filter").addEventListener("click",()=>{state.issueOnly=!state.issueOnly;renderChronicle()});
$("story-content").addEventListener("input",updateWordCount);
let searchTimer; $("search").addEventListener("input",()=>{state.searchReady=false;renderChronicle();clearTimeout(searchTimer);searchTimer=setTimeout(loadChronicle,250)});
$("character-filter").addEventListener("change",loadChronicle);
$("type-filter").addEventListener("change",renderChronicle);
$("view-tree").addEventListener("click",()=>{state.view="tree";renderChronicle()});
$("view-list").addEventListener("click",()=>{state.view="list";renderChronicle()});
window.addEventListener("hashchange",()=>{const name=location.hash.slice(1);if((Object.hasOwn(tabs,name)||name==="issues")&&name!==state.tab)switchTab(name)});
window.addEventListener("resize",()=>requestAnimationFrame(drawGraphEdges));
(async()=>{const requested=location.hash.slice(1);await reload();setEditor(null,null,false,false);switchTab(Object.hasOwn(tabs,requested)||requested==="issues"?requested:"chronicle")})().catch(reportError);
