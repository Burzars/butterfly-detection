'use strict';
const $ = id => document.getElementById(id);
const NS = 'http://www.w3.org/2000/svg';
const GROUPS = {
  '01_bbox_training': 'Обучение рамкам', '02_bbox_exam': 'Экзамен по рамкам',
  '03_review_training': 'Обучение review', '04_review_exam': 'Экзамен review',
  '05_review_control': 'Контроль review',
};
const REASONS = {missing:'Пропущенный объект', extra:'Лишняя рамка', bounds:'Неверные границы', duplicate:'Повторное выделение', merged:'Объединение объектов', hidden_parts:'Достроенные скрытые части'};
let dataset, annotations = {}, currentId, group = '01_bbox_training', filter = 'all';
let layer = 'gold', tool = 'draw', selected = -1, view, gesture, space = false;
let undo = {}, redo = {}, saveTimer, toastTimer, saving = null, saveFailure = false;
const queue = new Map();
const clone = x => JSON.parse(JSON.stringify(x));
const item = () => dataset.items.find(i => i.id === currentId);
const isReview = () => item().section.includes('review');
const isTraining = () => item().section.includes('training');
const empty = () => ({gold_status:null, gold_regions:[], review_regions:[], review_initialized:false, review_verdict:null, review_reasons:[], hint:'', note:'', complete:false});
const a = () => annotations[currentId] || (annotations[currentId] = empty());
const activeRegions = () => a()[layer === 'gold' ? 'gold_regions' : 'review_regions'];
const clamp = (v,min=0,max=1) => Math.max(min,Math.min(max,v));
function toast(text) { $('toast').textContent=text; $('toast').classList.add('visible'); clearTimeout(toastTimer); toastTimer=setTimeout(()=>$('toast').classList.remove('visible'),4200); }
async function api(path, payload) { const r=await fetch(path, payload === undefined ? {} : {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)}); const data=await r.json(); if(!r.ok) throw new Error(data.error || 'Не удалось сохранить'); return data; }
const cacheKey = () => 'butterfly-gold-v1-' + dataset.fingerprint;
function cache() { try { localStorage.setItem(cacheKey(), JSON.stringify(annotations)); } catch(e) { console.warn('Browser recovery cache unavailable',e); } }
function saveIndicator(text, error=false) { $('saveStatus').textContent=text; $('saveStatus').classList.toggle('error',error); }
function changed() {
  a().complete=false; a().updated_at=new Date().toISOString(); cache(); queue.set(currentId,clone(a()));
  saveIndicator('Сохраняю…'); clearTimeout(saveTimer); saveTimer=setTimeout(drain,350);
  updateProgress(); renderSidebar(); renderDetails(); renderBoxes();
}
async function drain() {
  if(saving) { await saving; if(queue.size && !saveFailure) return drain(); return !saveFailure; }
  saveFailure=false;
  saving=(async()=>{ while(queue.size) {
    const [photo_id,annotation] = queue.entries().next().value;
    try { await api('/api/annotation',{photo_id,annotation}); if(queue.get(photo_id)===annotation) queue.delete(photo_id); }
    catch(e) { saveFailure=true; saveIndicator('Не сохранено на диск · нажми здесь',true); $('saveStatus').title=e.message; toast('Сохранение на диск не удалось. Черновик есть в браузере. ' + e.message); return; }
  } saveIndicator('✓ Сохранено на диск'); })();
  await saving; saving=null; return !saveFailure;
}
function pushUndo() { (undo[currentId] ||= []).push(clone(a())); if(undo[currentId].length>60)undo[currentId].shift(); redo[currentId]=[]; }
function history(back) { const src=back?undo:redo,dst=back?redo:undo; if(!(src[currentId]||[]).length)return; (dst[currentId] ||= []).push(clone(a())); annotations[currentId]=src[currentId].pop(); selected=-1; changed(); render(); }
function visibleItems() { const q=$('search').value.toLowerCase().trim(); return dataset.items.filter(i=>i.section===group && (filter==='all'||Boolean(annotations[i.id]?.complete)===(filter==='done')) && (!q||(i.id+' '+i.scenario).toLowerCase().includes(q))); }
function updateProgress() { const n=dataset.items.filter(i=>annotations[i.id]?.complete).length; $('totalProgress').textContent=n+' / '+dataset.items.length; $('progressBar').style.width=(n/dataset.items.length*100)+'%'; }
function renderSidebar() {
  $('groups').replaceChildren();
  Object.entries(GROUPS).forEach(([key,label],idx)=>{ const items=dataset.items.filter(i=>i.section===key); const b=document.createElement('button'); b.className=key===group?'active':''; b.innerHTML='<span class="group-num">0'+(idx+1)+'</span><span></span><span class="group-progress"></span>'; b.children[1].textContent=label; b.lastChild.textContent=items.filter(i=>annotations[i.id]?.complete).length+'/'+items.length; b.onclick=()=>{group=key;filter='all';$('search').value='';updateFilterButtons(); renderSidebar();openPhoto(items.find(i=>!annotations[i.id]?.complete)?.id||items[0].id);}; $('groups').append(b); });
  $('photoList').replaceChildren();
  visibleItems().forEach(i=>{ const b=document.createElement('button'); b.className='photo-row'+(i.id===currentId?' active':''); const im=document.createElement('img'); im.src=i.image;im.loading='lazy';im.alt=''; const txt=document.createElement('div');txt.className='row-text'; const title=document.createElement('strong'); title.textContent=String(i.slot).padStart(2,'0')+' · '+i.id;const sub=document.createElement('span');sub.textContent=i.scenario;txt.append(title,sub);const st=document.createElement('span');st.className='row-state'+(annotations[i.id]?.complete?' done':'');st.textContent=annotations[i.id]?.complete?'✓':annotations[i.id]?'◐':'○';b.append(im,txt,st);b.onclick=()=>openPhoto(i.id);$('photoList').append(b); });
  if(!visibleItems().length) { const p=document.createElement('p');p.className='small';p.textContent='Нет фотографий по этому фильтру.';$('photoList').append(p); }
}
function updateFilterButtons(){['all','pending','done'].forEach(v=>$(v+'Filter').classList.toggle('active',filter===v));}
function openPhoto(id) {
  if(gesture)finishGesture();
  clearTimeout(saveTimer);drain();currentId=id;layer='gold';selected=-1;view={x:0,y:0,w:item().width,h:item().height};
  $('photo').setAttribute('href',item().image);$('photo').setAttribute('width',item().width);$('photo').setAttribute('height',item().height);
  $('imageError').hidden=true; localStorage.setItem(cacheKey()+'-last',id);render();
  const img=new Image();img.onerror=()=>{if(currentId===id)$('imageError').hidden=false;};img.src=item().image;
}
function navigate(delta){const all=dataset.items;const idx=all.findIndex(i=>i.id===currentId);const next=all[idx+delta];if(next){group=next.section;openPhoto(next.id);}}
function render() {
  $('groupLabel').textContent=GROUPS[item().section];$('photoTitle').textContent='Фото '+String(item().slot).padStart(2,'0')+' · '+currentId;
  $('photoMeta').textContent=item().width+' × '+item().height+' px · '+(isReview()?'эталон и предъявляемый вариант':'эталонные рамки');
  const idx=dataset.items.findIndex(i=>i.id===currentId);$('position').textContent=(idx+1)+' / '+dataset.items.length;$('prevBtn').disabled=idx===0;$('nextBtn').disabled=idx===dataset.items.length-1;
  $('scenario').textContent=item().scenario;$('description').textContent=item().description;$('preparation').textContent=item().prepare_annotation;
  $('suggestion').textContent='В исходных метаданных: '+item().presence+'; '+item().count+'. Проверь вручную.';
  $('reviewLayer').hidden=!isReview();$('reviewControls').hidden=!isReview();$('hintRequired').textContent=isTraining()?'обязательно для обучения':'необязательно';
  $('hint').value=a().hint||'';$('note').value=a().note||'';
  $('sourceLink').href=item().observation_url;$('attribution').textContent='CC0 · '+item().observer_login;
  updateProgress();renderSidebar();renderDetails();renderBoxes();setTool(tool);
}
function renderDetails(){
  ['objects','empty'].forEach(s=>$(s==='objects'?'hasObjects':'noObjects').classList.toggle('active',a().gold_status===s));
  $('goldLayer').classList.toggle('active',layer==='gold');$('reviewLayer').classList.toggle('active',layer==='review');
  $('layerHint').textContent=layer==='gold'?'Все взрослые бабочки · плотно по видимым частям':'То, что увидит ревьюер';
  document.querySelectorAll('input[name="verdict"]').forEach(e=>e.checked=e.value===a().review_verdict);
  $('reasonFields').hidden=a().review_verdict!=='reject';
  document.querySelectorAll('#reasons input').forEach(e=>e.checked=a().review_reasons.includes(e.value));
  $('reviewSummary').textContent=a().review_initialized?'В варианте: '+a().review_regions.length+' рамок.':'Вариант ещё не подготовлен.';
  $('countLabel').textContent=(layer==='gold'?'Эталон':'Вариант для review')+' · рамок: '+activeRegions().length;
  $('boxList').replaceChildren();
  activeRegions().forEach((r,idx)=>{const b=document.createElement('button');b.className=idx===selected?'active':'';const d=r.data;b.textContent='Рамка '+(idx+1)+' · '+Math.round((d.p2.x-d.p1.x)*item().width)+' × '+Math.round((d.p2.y-d.p1.y)*item().height)+' px';b.onclick=()=>{selected=idx;setTool('select');renderBoxes();renderDetails();};$('boxList').append(b);});
  if(!activeRegions().length){const t=document.createElement('small');t.textContent='Рамок пока нет';$('boxList').append(t);}
  $('completeBtn').textContent=a().complete?'✓ Готово · следующее':'✓ Готово, следующее';
  $('undoBtn').disabled=!(undo[currentId]||[]).length;$('redoBtn').disabled=!(redo[currentId]||[]).length;
  $('deleteBtn').disabled=selected<0;$('selectionLabel').textContent=selected>=0?'Рамка '+(selected+1)+': двигай целиком или тяни за углы':'Выбери рамку, чтобы изменить её границы';
  $('validationMessage').classList.remove('error');$('validationMessage').textContent=a().complete?'Эталон проверен и отмечен готовым.':isReview()?'Нужны эталон, предъявляемый вариант и правильный вердикт.':'Проверь рамки и наличие бабочек, затем отметь фото готовым.';
}
function svgElement(name,attrs){const el=document.createElementNS(NS,name);Object.entries(attrs).forEach(([k,v])=>el.setAttribute(k,v));return el;}
function renderBoxes(){
  if(!view)return;$('canvas').setAttribute('viewBox',[view.x,view.y,view.w,view.h].join(' '));$('zoomLabel').textContent=Math.round(item().width/view.w*100)+'%';
  const g=$('boxes');g.replaceChildren();const scale=view.w/Math.max($('canvas').getBoundingClientRect().width,200);const color=layer==='gold'?'#a6f179':'#ffc671';
  activeRegions().forEach((r,idx)=>{const d=r.data;const x=d.p1.x*item().width,y=d.p1.y*item().height,w=(d.p2.x-d.p1.x)*item().width,h=(d.p2.y-d.p1.y)*item().height;
    const rect=svgElement('rect',{x,y,width:w,height:h,fill:idx===selected?color+'28':color+'0b',stroke:color,'stroke-width':idx===selected?2.5:1.6,'vector-effect':'non-scaling-stroke','data-index':idx});g.append(rect);
    const bg=svgElement('rect',{x,y:Math.max(0,y-19*scale),width:23*scale,height:19*scale,fill:color,'pointer-events':'none'});const text=svgElement('text',{x:x+6*scale,y:Math.max(0,y-19*scale)+13*scale,fill:'#15251b','font-size':11*scale,'font-weight':'650','pointer-events':'none'});text.textContent=idx+1;g.append(bg,text);
    if(idx===selected)for(const corner of ['nw','ne','sw','se']){const hx=corner.includes('w')?x:x+w,hy=corner.includes('n')?y:y+h;g.append(svgElement('rect',{x:hx-4*scale,y:hy-4*scale,width:8*scale,height:8*scale,fill:'#fff',stroke:color,'stroke-width':1.5,'vector-effect':'non-scaling-stroke','data-handle':corner,'data-index':idx}));}
  });
}
function point(e){const matrix=$('canvas').getScreenCTM();const p=new DOMPoint(e.clientX,e.clientY).matrixTransform(matrix.inverse());return{x:clamp(p.x/item().width),y:clamp(p.y/item().height)};}
function setTool(value){tool=value;['draw','select','pan'].forEach(v=>$(v+'Tool').classList.toggle('active',tool===v));$('canvas').style.cursor=space||tool==='pan'?'grab':tool==='draw'?'crosshair':'default';}
function pointerDown(e){
  if(e.button!==0)return;e.preventDefault();$('canvas').focus();const p=point(e);const idx=e.target.getAttribute('data-index'),handle=e.target.getAttribute('data-handle');
  $('canvas').setPointerCapture(e.pointerId);
  if(space||tool==='pan'){gesture={kind:'pan',sx:e.clientX,sy:e.clientY,view:{...view}};return;}
  if((tool==='select'&&idx!==null)||handle){selected=Number(idx);pushUndo();gesture={kind:handle?'resize':'move',start:p,before:clone(activeRegions()[selected]),handle};renderDetails();renderBoxes();return;}
  if(tool==='draw'){pushUndo();const regions=activeRegions();selected=regions.length;regions.push({type:'rectangle',data:{p1:p,p2:{...p}}});gesture={kind:'draw',start:p};renderBoxes();return;}
  selected=-1;renderDetails();renderBoxes();
}
function pointerMove(e){
  if(!gesture)return;const p=point(e),g=gesture;
  if(g.kind==='pan'){const rect=$('canvas').getBoundingClientRect();const effective=Math.min(rect.width/g.view.w,rect.height/g.view.h);view.x=g.view.x-(e.clientX-g.sx)/effective;view.y=g.view.y-(e.clientY-g.sy)/effective;renderBoxes();return;}
  const r=activeRegions()[selected];if(!r)return;
  if(g.kind==='draw')r.data={p1:{x:Math.min(p.x,g.start.x),y:Math.min(p.y,g.start.y)},p2:{x:Math.max(p.x,g.start.x),y:Math.max(p.y,g.start.y)}};
  if(g.kind==='move'){const d=g.before.data;const dx=clamp(p.x-g.start.x,-d.p1.x,1-d.p2.x),dy=clamp(p.y-g.start.y,-d.p1.y,1-d.p2.y);r.data={p1:{x:d.p1.x+dx,y:d.p1.y+dy},p2:{x:d.p2.x+dx,y:d.p2.y+dy}};}
  if(g.kind==='resize'){const d=clone(g.before.data);if(g.handle.includes('w'))d.p1.x=p.x;else d.p2.x=p.x;if(g.handle.includes('n'))d.p1.y=p.y;else d.p2.y=p.y;r.data={p1:{x:Math.min(d.p1.x,d.p2.x),y:Math.min(d.p1.y,d.p2.y)},p2:{x:Math.max(d.p1.x,d.p2.x),y:Math.max(d.p1.y,d.p2.y)}};}
  renderBoxes();
}
function finishGesture(){if(!gesture)return;const kind=gesture.kind;gesture=null;if(kind==='pan')return;const boxes=activeRegions();const r=boxes[selected];if(r&&((r.data.p2.x-r.data.p1.x)*item().width<2||(r.data.p2.y-r.data.p1.y)*item().height<2)){boxes.splice(selected,1);selected=-1;}if(layer==='gold'&&boxes.length)a().gold_status='objects';if(layer==='review')a().review_initialized=true;changed();}
function zoom(factor,anchor){const old={...view};const next=clamp(view.w/factor,item().width/12,item().width*2);const k=next/view.w;const c=anchor?{x:anchor.x*item().width,y:anchor.y*item().height}:{x:view.x+view.w/2,y:view.y+view.h/2};view={x:c.x-(c.x-old.x)*k,y:c.y-(c.y-old.y)*k,w:next,h:item().height*next/item().width};renderBoxes();}
function removeSelected(){if(selected<0)return;pushUndo();activeRegions().splice(selected,1);selected=-1;if(layer==='review')a().review_initialized=true;changed();}
function errors(){const errors=[];if(!a().gold_status)errors.push('Подтверди, есть ли взрослые бабочки.');if(a().gold_status==='objects'&&!a().gold_regions.length)errors.push('Нарисуй эталонные рамки.');if(a().gold_status==='empty'&&a().gold_regions.length)errors.push('Для отсутствия бабочек эталон должен быть пустым.');if(isTraining()&&!a().hint.trim())errors.push('Добавь объяснение для обучения.');if(isReview()){if(!a().review_initialized)errors.push('Подготовь вариант для ревьюера: скопируй эталон или нарисуй рамки во втором слое.');if(!a().review_verdict)errors.push('Выбери правильный вердикт review.');const same=JSON.stringify(a().gold_regions)===JSON.stringify(a().review_regions);if(a().review_verdict==='accept'&&!same)errors.push('Для верного варианта скопируй эталон без изменений.');if(a().review_verdict==='reject'){if(!a().review_reasons.length)errors.push('Выбери причину ошибки.');if(same)errors.push('В ошибочном варианте должна быть намеренная ошибка относительно эталона.');}}return errors;}
async function complete(){
  if(gesture)finishGesture();const issues=errors();if(issues.length){$('validationMessage').textContent=issues.join(' ');$('validationMessage').classList.add('error');toast(issues[0]);return;}
  a().complete=true;a().updated_at=new Date().toISOString();cache();queue.set(currentId,clone(a()));saveIndicator('Сохраняю…');if(!await drain())return;updateProgress();renderSidebar();renderDetails();
  const all=dataset.items,idx=all.findIndex(i=>i.id===currentId);const next=all.slice(idx+1).find(i=>!annotations[i.id]?.complete)||all.slice(0,idx).find(i=>!annotations[i.id]?.complete);toast('Фото отмечено готовым и сохранено на диск.');if(next){group=next.section;openPhoto(next.id);}else toast('Все 66 фото готовы. Скачай разметку.');
}
function escapeFocus(e){return ['INPUT','TEXTAREA','SELECT'].includes(e.target.tagName)||e.target.isContentEditable;}
async function start(){
  try{
    [dataset,annotations]=await Promise.all([fetch('/dataset.json').then(r=>r.json()),api('/api/state').then(s=>s.annotations)]);
    try {const cached=JSON.parse(localStorage.getItem(cacheKey())||'{}');Object.entries(cached).forEach(([id,value])=>{if(dataset.items.some(i=>i.id===id)&&(!annotations[id]||(value.updated_at||'')>(annotations[id].updated_at||''))){annotations[id]=value;queue.set(id,clone(value));}});}catch(e){console.warn(e);}
    Object.entries(REASONS).forEach(([value,text])=>{const label=document.createElement('label');const input=document.createElement('input');input.type='checkbox';input.value=value;input.onchange=()=>{pushUndo();a().review_reasons=Array.from(document.querySelectorAll('#reasons input:checked')).map(e=>e.value);changed();};label.append(input,document.createTextNode(text));$('reasons').append(label);});
    const last=localStorage.getItem(cacheKey()+'-last');currentId=dataset.items.some(i=>i.id===last)?last:dataset.items.find(i=>!annotations[i.id]?.complete)?.id||dataset.items[0].id;group=dataset.items.find(i=>i.id===currentId).section;openPhoto(currentId);if(!queue.size)saveIndicator('✓ Сохранено на диск');
  }catch(e){$('photoTitle').textContent='Не удалось открыть набор';toast('Открой сайт через локальный сервер. '+e.message);saveIndicator('Ошибка загрузки',true);}
}
['all','pending','done'].forEach(v=>$(v+'Filter').onclick=()=>{filter=v;updateFilterButtons();renderSidebar();});$('search').oninput=renderSidebar;
$('prevBtn').onclick=()=>navigate(-1);$('nextBtn').onclick=()=>navigate(1);
$('goldLayer').onclick=()=>{layer='gold';selected=-1;renderDetails();renderBoxes();};$('reviewLayer').onclick=()=>{layer='review';selected=-1;renderDetails();renderBoxes();};
['draw','select','pan'].forEach(v=>$(v+'Tool').onclick=()=>setTool(v));
$('canvas').addEventListener('pointerdown',pointerDown);$('canvas').addEventListener('pointermove',pointerMove);$('canvas').addEventListener('pointerup',finishGesture);$('canvas').addEventListener('pointercancel',finishGesture);$('canvas').addEventListener('lostpointercapture',finishGesture);
$('canvas').addEventListener('wheel',e=>{e.preventDefault();zoom(e.deltaY<0?1.15:1/1.15,point(e));},{passive:false});
$('zoomIn').onclick=()=>zoom(1.3);$('zoomOut').onclick=()=>zoom(1/1.3);$('fitBtn').onclick=()=>{view={x:0,y:0,w:item().width,h:item().height};renderBoxes();};
$('undoBtn').onclick=()=>history(true);$('redoBtn').onclick=()=>history(false);$('deleteBtn').onclick=removeSelected;
$('clearBtn').onclick=()=>{if(activeRegions().length&&!confirm('Удалить все рамки только в текущем слое? Это можно отменить.'))return;pushUndo();a()[layer==='gold'?'gold_regions':'review_regions']=[];if(layer==='review')a().review_initialized=true;selected=-1;changed();};
['hasObjects','noObjects'].forEach(id=>$(id).onclick=()=>{const status=$(id).dataset.status;if(status==='empty'&&a().gold_regions.length&&!confirm('Подтвердить отсутствие бабочек и удалить эталонные рамки?'))return;pushUndo();a().gold_status=status;if(status==='empty'){a().gold_regions=[];if(layer==='gold')selected=-1;}changed();});
$('copyGold').onclick=()=>{if(a().review_initialized&&!confirm('Заменить предъявляемый вариант копией эталона? Предыдущее состояние можно отменить.'))return;pushUndo();a().review_regions=clone(a().gold_regions);a().review_initialized=true;layer='review';selected=-1;changed();toast('Эталон скопирован. Теперь подготовь вариант по сценарию.');};
document.querySelectorAll('input[name="verdict"]').forEach(input=>input.onchange=()=>{pushUndo();a().review_verdict=input.value;if(input.value==='accept')a().review_reasons=[];changed();});
['hint','note'].forEach(id=>$(id).oninput=()=>{a()[id]=$(id).value;changed();});
$('completeBtn').onclick=complete;$('saveStatus').onclick=()=>drain();
$('exportBtn').onclick=async()=>{if(!await drain())return;try{const {bundle,path}=await api('/api/export',{});const blob=new Blob([JSON.stringify(bundle,null,2)],{type:'application/json'});const link=document.createElement('a');link.href=URL.createObjectURL(blob);link.download=path.split('/').pop();link.click();setTimeout(()=>URL.revokeObjectURL(link.href),1000);toast('Экспортировано '+bundle.completed+' готовых из 66. Копии JSON и JSONL сохранены в папке exports.');}catch(e){toast(e.message);}};
$('importBtn').onclick=()=>$('importFile').click();$('importFile').onchange=async e=>{const file=e.target.files[0];if(!file)return;try{const imported=JSON.parse(await file.text());if(!confirm('Импортировать разметку из файла? Совпадающие записи будут заменены; предыдущая копия сохранится на диске.'))return;if(!await drain())return;const state=await api('/api/import',imported);annotations=state.annotations;cache();openPhoto(currentId);toast('Разметка импортирована.');}catch(err){toast('Импорт не выполнен: '+err.message);}finally{e.target.value='';}};
document.addEventListener('keydown',e=>{if(escapeFocus(e)||!dataset)return;const mod=e.ctrlKey||e.metaKey;if(mod&&e.key.toLowerCase()==='z'){e.preventDefault();history(!e.shiftKey);return;}if(mod&&e.key.toLowerCase()==='y'){e.preventDefault();history(false);return;}if(e.code==='Space'){e.preventDefault();space=true;setTool(tool);}if(e.key.toLowerCase()==='r')setTool('draw');if(e.key.toLowerCase()==='v')setTool('select');if(e.key==='Delete'||e.key==='Backspace'){e.preventDefault();removeSelected();}if(e.key==='Escape'){selected=-1;renderDetails();renderBoxes();}if(e.key==='ArrowRight'){e.preventDefault();navigate(1);}if(e.key==='ArrowLeft'){e.preventDefault();navigate(-1);}});
document.addEventListener('keyup',e=>{if(e.code==='Space'){space=false;setTool(tool);}});
window.addEventListener('blur',()=>{space=false;if(dataset)setTool(tool);});
window.addEventListener('beforeunload',e=>{if(queue.size){e.preventDefault();e.returnValue='';}});
window.addEventListener('resize',()=>{if(dataset)renderBoxes();});
start();
