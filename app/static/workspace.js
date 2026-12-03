'use strict';
function renderBaseOverview(embedded = false) {
  const day=Number(S.baseWeekday??0),kind=S.baseKind||'classes',field={classes:'classIds',teachers:'teacherIds',rooms:'roomIds'}[kind];
  const date=addDays(S.data.school.rotation?baseCycleMonday():mondayOf(S.date),day),lessons=(S.data.rotationWeeks?.[String(S.rotationWeek||1)]||S.data.baseLessons).filter(l=>Number(l.day)===day);
  const editable=S.workspace==='draft',query=(S.baseQuery||'').toLocaleLowerCase('ru');
  const rows=S.data[kind].filter(r=>!r.archived && r.name.toLocaleLowerCase('ru').includes(query));
  const content=`<div class="annual-grid-tools">
    <div class="segmented" role="group" aria-label="День недели">${DAYS.map((d,i)=>`<button type="button" data-action="base-day" data-day="${i}" class="${day===i?'active':''}" aria-pressed="${day===i}">${esc(d)}</button>`).join('')}</div>
    <div class="filter-bar"><div class="segmented" role="group" aria-label="Строки расписания">${[['classes','Классы'],['teachers','Учителя'],['rooms','Кабинеты']].map(([k,n])=>`<button type="button" data-action="base-kind" data-kind="${k}" class="${kind===k?'active':''}" aria-pressed="${kind===k}">${n}</button>`).join('')}</div>
      <label class="search">${icon('search')}<input id="base-query" type="search" aria-label="Поиск в общей таблице" placeholder="Найти…" value="${esc(S.baseQuery||'')}"></label></div>
  </div>
  <div class="table-card"><div class="table-scroll"><table class="base-table"><thead><tr><th>${{classes:'Класс',teachers:'Учитель',rooms:'Кабинет'}[kind]}</th>${S.data.school.bells.map((b,i)=>`<th>${i+1}<small>${esc(b)}</small></th>`).join('')}</tr></thead><tbody>${rows.map(r=>`<tr><th><button class="text-btn" data-action="base-row" data-id="${esc(r.id)}" data-kind="${kind}">${esc(r.name)}</button></th>${S.data.school.bells.map((b,i)=>{
    const list=lessons.filter(l=>l[field].includes(r.id)&&Number(l.period)===i+1);const external=baseExternalRows(day,i+1,kind,r.id);
    const summary=list.map(describe).concat(external.map(activity=>externalDisplay(activity,kind).title)).join(' · ');
    const label=`${r.name}, урок ${i+1}, ${summary || 'нет занятия'}`;
    if (embedded) return `<td>${annualCell(kind,r.id,date,i+1,list,external,label)}</td>`;
    return `<td><button type="button" class="week-edit" ${editable&&(list.length||!external.length)?'data-week-edit="1"':''} data-scope="base" data-date="${date}" data-period="${i+1}" data-row-kind="${kind}" data-row="${esc(r.id)}" data-lesson="${esc(list[0]?.id||'')}" draggable="${editable&&list.length?'true':'false'}" aria-label="${esc(label)}">${weekTiles(kind,list,external)}</button></td>`;
  }).join('')}</tr>`).join('') || `<tr><td class="table-empty" colspan="${S.data.school.bells.length+1}">Строки не найдены.</td></tr>`}</tbody></table></div></div>`;
  if (embedded) return content;
  return `<div class="page base-overview">${pageHead('','Базовая неделя','',button('Редактор базового расписания','base-edit','primary')+button('Неделя класса или учителя','base-individual','ghost'))}
    ${rotationControls()}${content}</div>`;
}

async function showSchoolAdvisor() {
  const editable=S.workspace==='draft';
  openSheet({title:'Помощь с учебным планом',sub:'Проверка и предложения перед изменением базовой недели',body:`<p>Можно попросить объяснить ошибки или изменить часы существующих строк плана. Помощник получает учебный план и результаты проверки, без истории диалогов и полной сетки уроков.</p><label class="field"><span>Задача</span><textarea class="input" name="message" rows="4" required maxlength="2000">Проверь учебный план, объясни проблемы и что нужно исправить.</textarea></label><p class="muted">Для изменения плана сначала откройте редактор базовой недели. Предложения применяются только в черновике.</p>`,foot:button('Закрыть','close-sheet','ghost')+'<button class="btn primary" type="submit">Спросить помощника</button>',submit:async form=>{
    const submit=form.querySelector('[type="submit"]');submit.disabled=true;submit.textContent='Проверяем…';
    try{
      const r=await api('/annual/advice',{revision:S.revision,workspace:S.workspace||'live',message:new FormData(form).get('message')});S.planAdvice=r;
      openSheet({title:'Предложение помощника',body:`<p class="advisor-reply">${esc(r.reply)}</p>${r.changes.length?`<table class="data"><thead><tr><th>Строка плана</th><th>Было</th><th>Будет</th></tr></thead><tbody>${r.changes.map(c=>{const p=S.data.plan.find(p=>p.id===c.planId);return `<tr><td>${esc(namesOf('classes',p.classIds)+' · '+subjectName(p.subjectId)+' · '+namesOf('teachers',p.teacherIds))}</td><td>${c.before}</td><td>${c.hours}</td></tr>`;}).join('')}</tbody></table>`:''}`,foot:button('Закрыть','close-sheet','ghost')+(editable&&r.changes.length?button('Применить в черновике','advisor-apply','primary'):'')});
    }catch(e){submit.disabled=false;submit.textContent='Спросить помощника';throw e;}
  }});
}

document.addEventListener('click',async e=>{
  const n=e.target.closest('[data-action]');if(!n)return;
  try {
    const a=n.dataset.action;
    if(a==='base-overview'){S.weekOverview=true;render();}
    if(a==='base-individual'){S.weekOverview=false;render();}
    if(a==='base-edit')await openAnnualDraft();
    if(a==='base-day'){S.baseWeekday=Number(n.dataset.day);render();}
    if(a==='base-kind'){S.baseKind=n.dataset.kind;S.baseQuery='';render();}
    if(a==='base-row'){
      const {kind,id}=n.dataset;
      if(S.page==='annual') {
        S.annualTab='week';S.annualWeekKind=kind;
        if(kind==='classes')S.annualClass=id;
        else S.annualWeekEntity=id;
      } else {
        S.weekKind=kind==='rooms'?'teachers':kind;S.weekId=kind==='rooms'?'':id;S.weekOverview=false;
      }
      render();
    }
    if(a==='absence-reset'){S.absenceTeacher='';S.absenceFrom='';S.absenceTo='';render();}
    if(a==='chat-toggle'){S.chatHidden=!S.chatHidden;render();}
    if(a==='school-advisor')await showSchoolAdvisor();
    if(a==='advisor-apply'){
      const r=await api('/annual/advice/apply',{revision:S.planAdvice.revision,previewId:S.planAdvice.previewId});S.data=r.state;S.revision=r.revision;closeSheet();S.page='plan';render();toast('Предложение сохранено в черновике. Проверьте расстановку уроков.');
    }
    if(a==='draft-undo'||a==='draft-redo'){
      const r=await api('/annual/history',{revision:S.revision,direction:a==='draft-undo'?'undo':'redo'});
      updateAnnualState(r);
    }
  }catch(error){toast(error.message,'error');}
});
document.addEventListener('change',e=>{const key=e.target.dataset.absenceFilter;if(key){S[key]=e.target.value;render();}});
document.addEventListener('input',e=>{
  if(e.target.id==='base-query'){const pos=e.target.selectionStart;S.baseQuery=e.target.value;render();const field=document.querySelector('#base-query');field.focus();field.setSelectionRange(pos,pos);}
});
