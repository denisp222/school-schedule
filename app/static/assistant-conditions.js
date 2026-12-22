'use strict';

const CONDITION_TYPES = {
  teacher_absence: 'Отсутствие учителя', class_day: 'Время занятий класса',
  group_day: 'Время занятий подгруппы', pin_lesson: 'Урок на заданное время',
  cancel_lesson: 'Отмена урока', cancel_individual: 'Отмена индивидуальных занятий',
  replace_teacher: 'Замена преподавателя', room_unavailable: 'Недоступный кабинет',
  teacher_lesson_window: 'Время уроков преподавателя', consecutive_lessons: 'Уроки подряд',
  join_lessons: 'Совместный урок', class_hour: 'Классный час',
  allow_eighth: 'Разрешение на восьмой урок',
};
const LESSON_CONDITIONS = ['pin_lesson','cancel_lesson','replace_teacher','allow_eighth'];

function assistantHistoryToggle(expanded) {
  const label=expanded?'Свернуть диалоги':'Развернуть диалоги';
  return `<button type="button" class="conversation-toggle" data-action="assistant-toggle-history"
    aria-label="${label}" title="${label}" aria-controls="assistant-history" aria-expanded="${expanded}">
    ${icon(expanded?'chevronLeft':'chevronRight',18)}</button>`;
}

function selectedConversationPlan() {
  const {response,replay} = S.ai;
  return response && !response.program && response.mode!=='annual' ? response : replay;
}

function conditionIcon(action,label,index,iconName) {
  return `<button type="button" class="condition-icon" data-action="${action}" data-index="${index}"
    aria-label="${esc(label)}" title="${esc(label)}" ${S.ai.pending?'disabled':''}>${icon(iconName,17)}</button>`;
}

function renderConditionPanel(plan) {
  const rows=plan.actions||[];
  const issues=['questions','unsupported'].flatMap(field=>(plan[field]||[]).map((text,index)=>({field,text,index})));
  const edit=S.ai.conditionEditor?.turnId===plan.turnId ? S.ai.conditionEditor : null;
  const disabled=S.ai.pending || edit ? 'disabled' : '';
  return `<details class="assistant-condition-panel" ${S.ai.conditionsOpen!==false || edit?'open':''}>
    <summary class="assistant-condition-heading">
      <span class="condition-heading-icon">${icon('sliders',20)}</span>
      <span><strong>Условия подбора</strong><small>${esc(fmtDate(S.ai.date))} · ${rows.length} в списке</small></span>
      ${issues.length ? `<span class="condition-count">Проверить · ${issues.length}</span>` : ''}
      <span class="condition-expand">${icon('chevronDown',18)}</span>
    </summary>
    <div class="assistant-condition-body">
      ${issues.length ? `<div class="condition-notices">
        ${issues.map(({field,text,index})=>`<div class="condition-notice">
          ${reviewQuestion(text)}
          <button type="button" class="text-btn" data-action="assistant-dismiss-question" data-field="${field}"
            data-index="${index}" ${disabled}>Убрать из запроса</button>
        </div>`).join('')}
        ${plan.turnId ? button('Перепроверить условия','assistant-recheck','small ghost','',disabled) : ''}
      </div>` : ''}
      ${rows.length ? `<ol class="assistant-condition-list">
        ${rows.map((row,index)=>{
          if(edit?.index===index)return `<li>${conditionEditor(edit)}</li>`;
          const label=plan.labels?.[index]||assistantConditionLabel(row);
          return `<li class="assistant-condition-row">
            <div class="condition-title"><small>${esc(CONDITION_TYPES[row.type]||'Особое условие')}</small><strong>${esc(label)}</strong></div>
            <div class="condition-row-actions">
              ${plan.turnId && CONDITION_TYPES[row.type] ? conditionIcon('assistant-edit-condition','Изменить '+label,index,'edit') : ''}
              ${plan.turnId ? conditionIcon('assistant-remove-condition','Убрать '+label,index,'close') : ''}
            </div>
          </li>`;
        }).join('')}
      </ol>` : '<p class="condition-empty">Добавьте условие из справочника школы.</p>'}
      ${rows.some(row=>row.type==='cancel_individual') ? reviewCancellations(
        {actions:rows.filter(row=>row.type==='cancel_individual')},S.ai.date) : ''}
      ${edit?.index===-1 ? conditionEditor(edit) : ''}
      ${plan.turnId && !edit && rows.length<64 ? button('Добавить условие','assistant-add-condition','ghost small','plus',disabled) : ''}
    </div>
  </details>`;
}

function conditionSelect(name,label,options,value,placeholder='Выберите') {
  return `<label class="field"><span>${esc(label)}</span><select name="${name}" class="input" ${S.ai.pending?'disabled':''}>
    ${placeholder===null?'':`<option value="">${esc(placeholder)}</option>`}
    ${options.map(([id,text])=>annualOption(id,text,String(id)===String(value))).join('')}</select></label>`;
}

function conditionChoices(name,label,options,chosen) {
  return `<fieldset class="condition-choices"><legend>${esc(label)}</legend>
    ${options.map(([id,text])=>`<label class="check">
      <input type="checkbox" name="${name}" value="${esc(id)}" ${chosen.includes(id)?'checked':''} ${S.ai.pending?'disabled':''}>
      <span>${esc(text)}</span></label>`).join('') || '<p>Подходящих записей нет.</p>'}
  </fieldset>`;
}

function conditionLessons(type) {
  const date=S.ai.date;
  const rows=new Map(lessonsFor(date).flatMap(row=>[row,...(row.joint?.sources||[])]).map(row=>[row.id,row]));
  if(['pin_lesson','replace_teacher'].includes(type)) {
    for(const row of baseFor(date))if(!rows.has(row.id))rows.set(row.id,row);
  }
  return [...rows.values()].sort((a,b)=>a.period-b.period || describe(a).localeCompare(describe(b),'ru'));
}

function conditionEditor(edit) {
  const row=edit.values;
  const type=row.type;
  const classes=S.data.classes.filter(c=>!c.archived).map(c=>[c.id,c.name]);
  const teachers=S.data.teachers.filter(t=>!t.archived);
  const rooms=S.data.rooms.map(r=>[r.id,r.name]);
  const periods=(key,label,max=8)=>conditionSelect(key,label,
    Array.from({length:max},(_,i)=>[i+1,`${i+1}-й урок`]),row[key] ?? (key==='last'?max:1),null);
  const teacher=(options=teachers)=>conditionSelect('teacherId','Преподаватель',options.map(t=>[t.id,t.name]),row.teacherId);
  const classSelect=()=>conditionSelect('classId','Класс',classes,row.classId);
  const filter=()=>conditionSelect('classFilter','Показать уроки класса',classes,edit.classFilter,'Все классы');
  const range=()=>periods('first',type==='class_day' || type==='group_day'?'Начало с урока':'С урока')+periods('last','По урок');
  const lessons=conditionLessons(type);
  const options=lessons.filter(l=>!edit.classFilter || l.classIds.includes(edit.classFilter) || l.id===row.lessonId)
    .map(l=>[l.id,`${l.period}-й · ${describe(l)} · ${namesOf('teachers',l.teacherIds)}`]);
  let fields='';
  if(LESSON_CONDITIONS.includes(type)) {
    fields=filter()+conditionSelect('lessonId','Занятие',options,row.lessonId);
    if(type==='pin_lesson')fields+=periods('period','Поставить на');
    if(type==='replace_teacher') {
      const lesson=lessons.find(l=>l.id===row.lessonId);
      fields+=teacher(lesson ? teachers.filter(t=>t.subjectIds?.includes(lesson.subjectId) &&
        (t.id===row.teacherId || !lesson.teacherIds.includes(t.id))) : []);
    }
  } else if(type==='teacher_absence') {
    fields=teacher()+range();
  } else if(type==='room_unavailable') {
    fields=conditionSelect('roomId','Кабинет',rooms,row.roomId)+range();
  } else if(type==='class_day' || type==='group_day') {
    fields=classSelect();
    if(type==='group_day')fields+=conditionSelect('groupIndex','Подгруппа',
      [0,1].map(i=>[i,row.classId?subgroupName(row.classId,i):'Группа '+(i+1)]),row.groupIndex??0,null);
    fields+=range();
  } else if(type==='cancel_individual') {
    const active=new Set(externalForDate(S.ai.date).map(l=>l.learnerId));
    fields=conditionSelect('learnerId','Индивидуальный ученик',
      (S.data.individualLearners||[]).filter(l=>active.has(l.id)||l.id===row.learnerId)
        .map(l=>[l.id,`${individualLabel(l.id)} · ${l.name}`]),row.learnerId);
  } else if(type==='teacher_lesson_window') {
    fields=teacher()+range()+conditionChoices('classIds','Классы',classes,row.classIds||[])
      +`<label class="check"><input type="checkbox" name="cancelOtherClasses" ${row.cancelOtherClasses?'checked':''} ${S.ai.pending?'disabled':''}>
        Снять остальные уроки этого учителя</label>`;
  } else if(type==='class_hour') {
    fields=classSelect()+periods('period','Поставить на',7);
    if(row.classId)fields+=conditionSelect('replaceLessonId','Вместо урока',
      lessons.filter(l=>l.classIds.length===1 && l.classIds[0]===row.classId).map(l=>[l.id,`${l.period}-й · ${describe(l)}`]),
      row.replaceLessonId,'Подобрать по расписанию');
  } else {
    fields=filter()+conditionChoices('lessonIds','Выберите занятия',options,row.lessonIds||[]);
    if(type==='join_lessons')fields+=teacher()+periods('period','Поставить на',7)
      +conditionSelect('roomId','Кабинет',rooms,row.roomId,'Подобрать кабинет');
  }
  return `<form class="condition-editor" id="assistant-condition-form">
    ${edit.index===-1 ? conditionSelect('type','Условие',Object.entries(CONDITION_TYPES),type,null)
      : `<h3>${esc(CONDITION_TYPES[type])}</h3>`}
    <div class="condition-fields">${fields}</div>
    <p class="condition-error" role="alert" ${edit.error?'':'hidden'}>${esc(edit.error||'')}</p>
    <div class="condition-editor-actions">
      ${button('Отмена','assistant-close-condition','ghost small','',S.ai.pending?'disabled':'')}
      <button class="btn primary small" type="submit" ${S.ai.pending?'disabled':''}>${edit.index===-1?'Добавить':'Сохранить правку'}</button>
    </div>
  </form>`;
}

function readConditionForm(form) {
  const edit=S.ai.conditionEditor;
  const data=new FormData(form);
  const previous=edit.values;
  const type=data.get('type') || previous.type;
  if(type!==previous.type) {
    edit.classFilter='';
    return {type};
  }
  const row={type};
  for(const name of ['teacherId','roomId','lessonId','classId','learnerId','replaceLessonId']) {
    if(data.get(name))row[name]=data.get(name);
  }
  for(const name of ['period','first','last','groupIndex']) {
    if(data.has(name))row[name]=Number(data.get(name));
  }
  if(data.has('classFilter'))edit.classFilter=data.get('classFilter');
  if(type==='teacher_lesson_window') {
    row.classIds=data.getAll('classIds');
    row.cancelOtherClasses=data.has('cancelOtherClasses');
  }
  if(type==='join_lessons' || type==='consecutive_lessons') {
    const visible=new Set([...form.querySelectorAll('input[name="lessonIds"]')].map(e=>e.value));
    row.lessonIds=[...(previous.lessonIds||[]).filter(id=>!visible.has(id)),...data.getAll('lessonIds')];
    if(type==='join_lessons')row.roomId=row.roomId||null;
  }
  if(type==='class_hour') {
    row.lessonId=row.classId===previous.classId ? previous.lessonId||null : null;
    row.replaceLessonId=row.classId===previous.classId ? row.replaceLessonId||null : null;
  }
  if(type==='replace_teacher') {
    const lesson=conditionLessons(type).find(l=>l.id===row.lessonId);
    if(lesson?.teacherIds.length===1)row.originalTeacherId=row.lessonId===previous.lessonId &&
      previous.originalTeacherId ? previous.originalTeacherId : lesson.teacherIds[0];
    if(row.lessonId!==previous.lessonId)delete row.teacherId;
  }
  return row;
}

function conditionFormError(row) {
  if(LESSON_CONDITIONS.includes(row.type) && !row.lessonId)return 'Выберите урок.';
  if(['teacher_absence','teacher_lesson_window','replace_teacher','join_lessons'].includes(row.type) && !row.teacherId)
    return 'Выберите преподавателя.';
  if(row.type==='replace_teacher' && !row.originalTeacherId)return 'Выберите занятие с одним преподавателем.';
  if(row.last<row.first)return 'Конец диапазона должен быть не раньше начала.';
  if(['class_day','group_day','class_hour'].includes(row.type) && !row.classId)return 'Выберите класс.';
  if(row.type==='room_unavailable' && !row.roomId)return 'Выберите кабинет.';
  if(row.type==='cancel_individual' && !row.learnerId)return 'Выберите ученика.';
  if(row.type==='teacher_lesson_window' && !row.classIds?.length)return 'Отметьте хотя бы один класс.';
  if(['join_lessons','consecutive_lessons'].includes(row.type) && (row.lessonIds?.length||0)<2)
    return 'Отметьте как минимум два занятия.';
  return '';
}

async function saveConversationConditions(plan, patch) {
  const a=S.ai;
  if(a.pending || !plan.turnId)return;
  a.pending='Проверяем условия…';
  a.error='';
  render();
  try {
    const checked=await api('/assistant/edit-conditions',{
      revision:plan.revision ?? S.revision,threadId:a.threadId,turnId:plan.turnId,
      actions:plan.actions||[],...patch,
    });
    a.response=checked;
    a.replay=checked.actions.length ? {...checked,id:checked.turnId} : null;
    a.conditionEditor=null;
    a.preview=null;
    a.history=null;
    toast('Условия в диалоге обновлены.');
  } catch(error) {
    if(plan.revision!=null && plan.revision!==S.revision) {
      a.conditionEditor=null;
      try { await recheckTurn(plan.turnId); } catch { /* Keep the last response visible. */ }
      a.error='Расписание изменилось. Проверьте обновлённый список и повторите правку.';
    } else if(a.conditionEditor)a.conditionEditor.error=error.message;
    else a.error=error.message;
  } finally {
    a.pending='';
    render();
    document.querySelector(a.conditionEditor?'#assistant-condition-form select':'.assistant-condition-heading')?.focus({preventScroll:true});
  }
}

document.addEventListener('toggle',event=>{
  if(event.target.matches?.('.assistant-condition-panel') && event.target.isConnected)S.ai.conditionsOpen=event.target.open;
},true);

document.addEventListener('change',event=>{
  const form=event.target.closest('#assistant-condition-form');
  if(!form || S.ai.pending)return;
  const edit=S.ai.conditionEditor;
  edit.values=readConditionForm(form);
  if(['type','classFilter','classId','lessonId'].includes(event.target.name)) {
    const name=event.target.name;
    form.outerHTML=conditionEditor(edit);
    document.querySelector(`#assistant-condition-form [name="${name}"]`)?.focus();
  }
});

document.addEventListener('submit',async event=>{
  if(event.target.id!=='assistant-condition-form')return;
  event.preventDefault();
  if(S.ai.pending)return;
  const plan=selectedConversationPlan();
  const edit=S.ai.conditionEditor;
  if(!plan || edit?.turnId!==plan.turnId)return;
  edit.values=readConditionForm(event.target);
  const error=conditionFormError(edit.values);
  if(error) {
    const notice=event.target.querySelector('.condition-error');
    notice.hidden=false;
    notice.textContent=error;
    return;
  }
  const actions=[...(plan.actions||[])];
  if(edit.index<0)actions.push(edit.values);
  else actions[edit.index]=edit.values;
  await saveConversationConditions(plan,{actions});
});

document.addEventListener('click',async event=>{
  const node=event.target.closest('[data-action]');
  if(!node || S.page!=='assistant')return;
  const {action,field}=node.dataset;
  const a=S.ai;
  if(action==='assistant-toggle-history') {
    S.chatHidden=!S.chatHidden;
    localStorage.setItem('assistant-history-collapsed',String(S.chatHidden));
    render();
    document.querySelector('.conversation-toggle')?.focus({preventScroll:true});
    return;
  }
  if(a.pending)return;
  const plan=selectedConversationPlan();
  if(!plan?.turnId)return;
  const index=Number(node.dataset.index);
  const row=plan.actions?.[index];
  if(action==='assistant-edit-condition' && row || action==='assistant-add-condition') {
    a.conditionEditor={turnId:plan.turnId,index:row?index:-1,values:row?structuredClone(row):{type:'teacher_absence'},classFilter:''};
    a.conditionsOpen=true;
    render();
    document.querySelector('#assistant-condition-form select')?.focus();
  } else if(action==='assistant-close-condition') {
    a.conditionEditor=null;
    render();
  } else if(action==='assistant-remove-condition' && row) {
    a.conditionEditor=null;
    await saveConversationConditions(plan,{actions:plan.actions.filter((_,i)=>i!==index)});
  } else if(action==='assistant-dismiss-question' && ['questions','unsupported'].includes(field)) {
    await saveConversationConditions(plan,{[field]:plan[field].filter((_,i)=>i!==index)});
  }
});
