'use strict';

function annualOption(value, label, selected = false) {
  return `<option value="${esc(value)}" ${selected?'selected':''}>${esc(label)}</option>`;
}

function updateAnnualState(saved) {
  S.data=saved.state;
  S.revision=saved.revision;
  render();
}

function annualClassId() {
  const classes=S.data.classes.filter(row=>!row.archived);
  return classes.some(row=>row.id===S.annualClass) ? S.annualClass : classes[0]?.id || '';
}

function annualClassSelect() {
  return `<label class="field annual-class-picker"><span>Класс</span><select id="annual-class" class="input">
    ${S.data.classes.filter(row=>!row.archived).map(row=>annualOption(row.id,row.name,annualClassId()===row.id)).join('')}
  </select></label>`;
}

function annualCell(kind,id,date,period,lessons,extra,label,gap=false) {
  const body=weekTiles(kind,lessons,extra,{gap});
  if (S.workspace!=='draft' || !lessons.length && extra.length) return body;
  const draggable=lessons.length===1 && !lessons[0].locked;
  return `<button type="button" class="week-edit annual-cell" data-action="annual-cell" data-scope="base"
    data-date="${esc(date)}" data-period="${period}" data-row-kind="${kind}" data-row="${esc(id)}"
    data-lesson="${esc(lessons.length===1?lessons[0].id:'')}" data-lesson-ids="${esc(JSON.stringify(lessons.map(row=>row.id)))}"
    draggable="${draggable}" aria-label="${esc(label)}">${body}</button>`;
}

function pendingAnnualPlans() {
  const placed=planPlaced();
  return S.data.plan.map(plan=>({plan, missing:plan.hours-(placed.get(planKey(plan))||0)})).filter(row=>row.missing>0);
}

function renderAnnualPending() {
  const pending=pendingAnnualPlans();
  if (!pending.length) return '';
  const count=pending.reduce((sum,row)=>sum+row.missing,0);
  return `<details class="annual-pending" ${S.annualPendingOpen?'open':''}>
    <summary>Нужно расставить ${count} ${plural(count,'урок','урока','уроков')}</summary>
    <ul>${pending.map(({plan,missing})=>`<li><span><strong>${esc(namesOf('classes',plan.classIds))} · ${esc(subjectShort(plan.subjectId))}</strong>
      <small>${esc(namesOf('teachers',plan.teacherIds))} · ${missing} ч</small></span>
      ${button('Поставить','annual-place-plan','small','plus',`data-plan="${esc(plan.id)}"`)}</li>`).join('')}</ul>
  </details>`;
}

function renderAnnualStaff(active) {
  const classId=annualClassId();
  const groups=new Map();
  for (const plan of S.data.plan.filter(row=>row.classIds.includes(classId))) {
    if (!groups.has(plan.subjectId)) groups.set(plan.subjectId,[]);
    groups.get(plan.subjectId).push(plan);
  }
  const counts=planPlaced();
  const sorted=[...groups].sort(([a],[b])=>subjectName(a).localeCompare(subjectName(b),'ru'));
  const selector=classId ? annualClassSelect() : '';
  return `<section class="annual-staff" aria-label="Учителя и часы">
    <div class="annual-staff-toolbar">${selector}
      <div class="assistant-actions">
        ${active && classId ? button('Добавить предмет','annual-new-subject','ghost','plus') : ''}
        ${active ? button('Добавить учителя','annual-new-teacher','ghost','plus') : ''}
      </div>
    </div>
    ${!classId ? notice('Добавьте класс в справочнике, чтобы задать ему уроки.') : ''}
    ${classId ? `<div class="table-card"><div class="table-scroll"><table class="data annual-staff-table">
      <thead><tr><th>Предмет</th><th>Преподаватели и часы в неделю</th><th>Стоит в сетке</th>${active?'<th></th>':''}</tr></thead>
      <tbody>${sorted.map(([subjectId,plans])=>{
        const total=plans.reduce((n,row)=>n+row.hours,0);
        const placed=plans.reduce((n,row)=>n+(counts.get(planKey(row))||0),0);
        const special=plans.some(row=>row.classIds.length!==1 || row.teacherIds.length>1 || row.syncGroup || 'groupIndex' in row);
        return `<tr><td class="title">${esc(subjectName(subjectId))}</td>
          <td><ul class="annual-staff-load">${plans.map(row=>`<li>${esc(namesOf('teachers',row.teacherIds)||'Назначьте учителя')} <strong>${row.hours} ч</strong></li>`).join('')}</ul></td>
          <td><span class="${placed===total?'':'annual-count-missing'}">${placed} из ${total}</span></td>
          ${active ? `<td>${special ? button('Поточные занятия','nav','small ghost','','data-page="streams"')
            : button('Распределить','annual-assign','small ghost','',`data-class="${esc(classId)}" data-subject="${esc(subjectId)}" aria-label="${esc('Распределить часы. '+subjectName(subjectId))}"`)}</td>` : ''}</tr>`;
      }).join('') || `<tr><td colspan="${active?4:3}" class="table-empty">В учебном плане класса пока нет предметов.</td></tr>`}</tbody>
    </table></div></div>` : ''}
  </section>`;
}

function openAnnualSubject(classId) {
  const used=new Set(S.data.plan.filter(plan=>plan.classIds.includes(classId)).map(plan=>plan.subjectId));
  const options=S.data.subjects.filter(s=>!s.archived && !used.has(s.id));
  openSheet({
    title:'Добавить предмет в учебный план',
    sub:nameOf('classes',classId),
    body:options.length ? `<label class="field"><span>Предмет</span><select name="subject" class="input" required>
      ${options.map(row=>annualOption(row.id,row.name)).join('')}</select></label>`
      : notice('Для нового предмета сначала добавьте его в справочнике.'),
    foot:button('Закрыть','close-sheet','ghost')
      +(options.length?'<button class="btn primary" type="submit">Назначить преподавателей</button>':''),
    submit:options.length ? form=>openAnnualAssignment(classId,new FormData(form).get('subject')) : null,
  });
}

function openAnnualAssignment(classId, subjectId, initial = null) {
  const original=S.data.plan.filter(plan=>plan.classIds.includes(classId) && plan.subjectId===subjectId);
  if (original.some(row=>row.classIds.length!==1 || row.teacherIds.length>1 || row.syncGroup || 'groupIndex' in row)) {
    toast('Это назначение редактируется в разделе «Поточные занятия».','error');
    return;
  }
  const oldTeachers=new Set(original.flatMap(row=>row.teacherIds));
  const teachers=S.data.teachers.filter(row=>!row.archived && (row.subjectIds?.includes(subjectId) || oldTeachers.has(row.id)))
    .sort((a,b)=>a.name.localeCompare(b.name,'ru'));
  const originalHours=original.reduce((sum,row)=>sum+row.hours,0);
  const initialRows=initial?.assignments || (original.length ? original.map(row=>({teacherId:row.teacherIds[0],hours:row.hours}))
    : [{teacherId:'',hours:1}]);
  function line(row = {}) {
    const newTeacher=row.newTeacher || {};
    return `<div class="annual-assignment-row">
      <label class="field"><span>Учитель</span><select class="input" data-teacher required>
        ${annualOption('','Выберите учителя',!row.teacherId && !row.newTeacher)}
        ${teachers.map(t=>annualOption(t.id,t.name,t.id===row.teacherId)).join('')}
        ${annualOption('new:teacher','Новый преподаватель…',Boolean(row.newTeacher))}
      </select></label>
      <label class="field annual-hours"><span>Часов</span><input class="input" data-hours type="number" min="1" max="40" step="1" value="${esc(row.hours??1)}" required></label>
      <button type="button" class="btn small ghost annual-remove-row" data-remove aria-label="Убрать преподавателя из распределения">${icon('trash')}</button>
      <div class="annual-new-teacher-fields" ${row.newTeacher?'':'hidden'}>
        <label class="field"><span>Фамилия и инициалы</span><input class="input" data-teacher-name maxlength="120" value="${esc(newTeacher.name||'')}"></label>
        <label class="field"><span>Норма в неделю</span><input class="input" data-teacher-target type="number" min="0" max="60" step="1" placeholder="По необходимости" value="${esc(newTeacher.weeklyTarget??'')}"></label>
      </div>
    </div>`;
  }
  openSheet({
    title:'Распределить часы',
    sub:`${nameOf('classes',classId)} · ${subjectName(subjectId)}`,
    body:`<div class="form-grid annual-assignment-form">
      <p class="muted">Укажите, сколько уроков в неделю ведёт каждый учитель.${S.data.school.rotation?' Назначение применяется ко всем четырём неделям цикла.':''}</p>
      ${original.some(row=>row.doubleLessons)?notice('Этот предмет идёт парами. Часы каждого преподавателя должны делиться на два.') : ''}
      <div id="annual-assignments">${initialRows.map(line).join('')}</div>
      <div>${button('Добавить преподавателя','annual-add-assignment','ghost','plus')}</div>
      <div class="annual-hours-total" role="status"><span>Было <strong>${originalHours} ч</strong></span><span>Будет <strong id="annual-hours-sum"></strong></span></div>
      <label class="check annual-hours-confirm" hidden><input type="checkbox" name="confirmHours" ${initial?.confirmHours?'checked':''}>Изменить общее число часов по предмету</label>
    </div>`,
    foot:button('Закрыть','close-sheet','ghost')+'<button class="btn primary" type="submit">Проверить распределение</button>',
    submit:async form=>{
      if (!form.reportValidity()) return;
      const assignments=$$('.annual-assignment-row',form).map(row=>{
        const teacher=$('[data-teacher]',row).value;
        const hours=$('[data-hours]',row).valueAsNumber;
        if (!teacher) throw new Error('Выберите преподавателя для каждой строки.');
        if (teacher!=='new:teacher') return {teacherId:teacher,hours};
        const name=$('[data-teacher-name]',row).value.trim();
        const target=$('[data-teacher-target]',row);
        if (!name) throw new Error('Укажите фамилию и инициалы нового преподавателя.');
        return {newTeacher:{name,weeklyTarget:target.value===''?null:target.valueAsNumber},hours};
      });
      const body={revision:S.revision,classId,subjectId,assignments,confirmHours:new FormData(form).has('confirmHours')};
      const result=await withScheduleCalculation('Проверяем распределение часов',()=>api('/annual/assignments/preview',body));
      if (container.isConnected) showAnnualAssignment(classId,subjectId,body,result);
    },
  });
  const container=$('#annual-assignments');
  function syncRows() {
    let hours=0;
    for (const row of $$('.annual-assignment-row',container)) {
      hours+=Number($('[data-hours]',row).value)||0;
      const named=$('[data-teacher]',row).value==='new:teacher';
      $('.annual-new-teacher-fields',row).hidden=!named;
      $('[data-teacher-name]',row).required=named;
      $('[data-teacher-target]',row).disabled=!named;
    }
    $('#annual-hours-sum').textContent=`${hours} ч`;
    const field=$('.annual-hours-confirm');
    field.hidden=hours===originalHours;
    $('input',field).required=!field.hidden;
    if (field.hidden) $('input',field).checked=false;
  }
  syncRows();
  container.addEventListener('change',syncRows);
  container.addEventListener('input',event=>{ if (event.target.matches('[data-hours]')) syncRows(); });
  container.addEventListener('click',event=>{
    const remove=event.target.closest('[data-remove]');
    if (remove) { remove.closest('.annual-assignment-row').remove(); syncRows(); }
  });
  $('[data-action="annual-add-assignment"]').addEventListener('click',()=>{
    container.insertAdjacentHTML('beforeend',line());
    syncRows();
    $$('.annual-assignment-row select',container).at(-1).focus();
  });
}

function showAnnualAssignment(classId, subjectId, input, result) {
  const newNames=new Map(result.newTeachers.map(t=>[t.id,t.name]));
  const names=(kind,id)=>kind==='teachers' && newNames.has(id) ? newNames.get(id) : nameOf(kind,id);
  const needsSlots=result.weeks.some(row=>row.missing.length);
  openSheet({
    title:'Проверьте распределение',
    sub:`${nameOf('classes',classId)} · ${subjectName(subjectId)}`,
    body:`<div class="form-grid annual-review">
      <ul class="annual-staff-load">${result.assignments.map(plan=>`<li>${esc(names('teachers',plan.teacherIds[0]))} <strong>${plan.hours} ч</strong></li>`).join('') || '<li>Предмет снят с учебного плана класса.</li>'}</ul>
      ${needsSlots ? notice('Некоторым урокам нужно выбрать новое время. Они будут в списке «Нужно расставить».', 'warn') : ''}
      <div>${result.weeks.map(week=>`<details class="annual-review-week" ${result.weeks.length===1||week.missing.length?'open':''}>
        <summary>${result.weeks.length===1?'Базовая неделя':`Неделя ${week.week}`} · ${week.retained} на прежнем времени
          ${week.missing.length?` · требуется расставить ${week.missing.reduce((sum,row)=>sum+row.hours,0)} ч`:''}</summary>
        ${week.missing.length?`<ul>${week.missing.map(row=>`<li>${esc(names('teachers',row.teacherId))} · ${row.hours} ч</li>`).join('')}</ul>`:''}
        ${annualChanges(week.changes,names)}
      </details>`).join('')}</div>
    </div>`,
    foot:'<button type="button" class="btn ghost" id="annual-assignment-back">Изменить часы</button><button type="submit" class="btn primary">Сохранить распределение</button>',
    submit:async ()=>{
      const saved=await withScheduleCalculation('Сохраняем учебный план',()=>
        api('/annual/assignments/apply',{revision:result.revision,previewId:result.previewId}));
      if (needsSlots) {
        S.annualTab='week'; S.annualClass=classId; S.annualWeekKind='classes'; S.annualPendingOpen=true;
        const missingWeeks=result.weeks.filter(row=>row.missing.length);
        const week=missingWeeks.find(row=>row.week===S.rotationWeek)?.week || missingWeeks[0].week;
        S.rotationWeek=week;
      }
      closeSheet();
      updateAnnualState(weekProjection(saved));
      toast('Распределение сохранено в редакторе.');
    },
  });
  $('#annual-assignment-back').addEventListener('click',()=>openAnnualAssignment(classId,subjectId,input));
}

function weekProjection(saved) {
  const week=saved.state.rotationWeeks?.[String(S.rotationWeek||1)];
  return week ? {...saved,state:{...saved.state,baseLessons:week}} : saved;
}

function openAnnualLesson({date, period: rawPeriod, lesson = '', lessonIds = '[]', rowKind = 'classes', row = '', planId = ''}) {
  const period=Number(rawPeriod)||1;
  const weekStart=mondayOf(date || S.today);
  const startDay=date ? dayIndex(date) : Number(S.baseWeekday||0);
  const ids=JSON.parse(lessonIds);
  if (ids.length>1) {
    openSheet({
      title:'Выберите занятие',
      sub:`${DAYS[startDay]} · ${period}-й урок`,
      body:`<div class="form-grid">${ids.map(id=>{
        const item=S.data.baseLessons.find(l=>l.id===id);
        return item ? button(describe(item),'annual-pick-lesson','ghost','',`data-id="${esc(id)}" data-date="${esc(date)}" data-period="${period}"`) : '';
      }).join('')}</div>`,
      foot:button('Закрыть','close-sheet','ghost'),
    });
    return;
  }
  const existing=S.data.baseLessons.find(item=>item.id===(lesson||ids[0]));
  const column={classes:'classIds',teachers:'teacherIds',rooms:'roomIds'}[rowKind];
  const pending=pendingAnnualPlans().filter(({plan})=>plan.teacherIds.length && (
    planId ? plan.id===planId : !row || rowKind==='rooms' || plan[column]?.includes(row)
  ));
  if (!existing && !pending.length) {
    const canAssign=rowKind==='classes' && row;
    openSheet({title:'Свободная клетка',sub:`${DAYS[startDay]} · ${period}-й урок`,
      body:notice('Все часы по выбранной строке уже расставлены. Для нового урока добавьте часы в учебный план.'),
      foot:button('Закрыть','close-sheet','ghost')+(canAssign ? button('Открыть учителей и часы','annual-staff-for','primary','',`data-class="${esc(row)}"`) : '')});
    return;
  }
  const roomOptions=S.data.rooms.filter(r=>!r.archived || existing?.roomIds.includes(r.id));
  const periods=S.data.school.bells.map((_,i)=>i+1).filter(p=>p<=7 || p===8 && (
    existing?.period===8 || pending.some(({plan})=>S.data.school.eighthPeriodException?.subjectId===plan.subjectId)
  ));
  if (!periods.includes(period)) {
    toast('Восьмой урок доступен только для исключения, заданного в ограничениях школы.','error');
    return;
  }
  openSheet({
    title:existing?'Изменить положение урока':'Поставить урок',
    sub:existing?fullLesson(existing):'Выберите занятие из учебного плана',
    body:`<div class="form-grid annual-lesson-editor">
      ${existing?'':`<label class="field"><span>Занятие</span><select class="input" name="planId" required>
        ${pending.map(({plan,missing})=>annualOption(plan.id,`${namesOf('classes',plan.classIds)} · ${subjectShort(plan.subjectId)} · ${namesOf('teachers',plan.teacherIds)} (${missing} ч)`,plan.id===planId)).join('')}
      </select></label>
      <div class="annual-place-options"><button type="button" class="btn ghost" id="annual-find-slots">Найти свободные места</button>
        <div id="annual-free-slots" role="status"></div></div>`}
      <div class="form-grid two">
        <label class="field"><span>День недели</span><select class="input" name="weekday">${DAYS.map((day,i)=>annualOption(i,day,i===startDay)).join('')}</select></label>
        <label class="field"><span>Номер урока</span><select class="input" name="period">${periods.map(p=>annualOption(p,p,p===period)).join('')}</select></label>
      </div>
      <div class="form-grid" id="annual-place-rooms"></div>
      ${existing ? `<label class="check"><input type="checkbox" name="locked" ${existing.locked?'checked':''}>Закрепить время урока</label>
        ${S.data.school.rotation?'<label class="check"><input type="checkbox" name="allWeeks">Применить ко всем четырём неделям</label>':''}
        <div>${button('Назначения учителей этого класса','annual-staff-for','ghost','',`data-class="${esc(existing.classIds[0])}"`)}</div>` : ''}
    </div>`,
    foot:`${existing&&!existing.locked?'<button type="button" class="btn ghost left" id="annual-unplace">Снять с сетки</button>':''}
      ${button('Закрыть','close-sheet','ghost')}<button class="btn primary" type="submit">Сохранить урок</button>`,
    submit:async form=>{
      const data=new FormData(form);
      const rooms=data.getAll('roomId').filter(Boolean);
      const selectedRoomUnchanged=existing && rooms.join()===existing.roomIds.join();
      await saveAnnualMove({lessonId:existing?.id,planId:data.get('planId'),
        targetDate:addDays(weekStart,Number(data.get('weekday'))),period:Number(data.get('period')),
        roomIds:selectedRoomUnchanged?null:rooms,locked:data.has('locked'),
        allWeeks:data.has('allWeeks')});
    },
  });
  const form=$('#sheet-form');
  const choose=(key)=>form.elements.namedItem(key);
  function drawRooms(suggestion = null) {
    const selected=existing || pending.find(({plan})=>plan.id===choose('planId').value)?.plan;
    const defaults=selected?.roomIds || [];
    const current=suggestion!==null?suggestion:rowKind==='rooms' && row && !existing ? [row] : defaults;
    const count=Math.max(1,current.length);
    $('#annual-place-rooms').innerHTML=Array.from({length:count},(_,i)=>
      `<label class="field"><span>${count>1?esc(nameOf('teachers',selected.teacherIds[i]))+' · кабинет':'Кабинет'}</span><select class="input" name="roomId">
        ${annualOption('','Без кабинета',!current[i])}${roomOptions.map(r=>annualOption(r.id,r.name,r.id===current[i])).join('')}
      </select></label>`).join('');
  }
  drawRooms();
  const search=$('#annual-find-slots');
  const free=$('#annual-free-slots');
  async function findSlots() {
    const selected=choose('planId').value;
    const week=S.rotationWeek||1;
    search.disabled=true;
    free.textContent='Проверяем занятость…';
    try {
      const result=await api('/annual/slots?planId='+encodeURIComponent(selected));
      if (!free.isConnected || selected!==choose('planId').value) return;
      if (result.revision!==S.revision || week!==(S.rotationWeek||1)) {
        free.textContent='Расписание обновилось. Повторите поиск.';
        return;
      }
      if (!result.slots.length) {
        free.textContent='Свободных мест не найдено. Выберите день и урок для подбора перестановок.';
        return;
      }
      free.innerHTML=`<label class="field"><span>Свободное место</span><select class="input">
        ${annualOption('','Выберите время')}${result.slots.map((slot,i)=>annualOption(i,
          `${DAYS[slot.day]}, ${slot.period}${slot.count>1?`–${slot.period+slot.count-1}`:''} ур.${slot.roomIds.length?' · '+namesOf('rooms',slot.roomIds):''}`)).join('')}
      </select></label>`;
      const menu=$('select',free);
      function selectSlot() {
        if (menu.value==='') return;
        const slot=result.slots[Number(menu.value)];
        choose('weekday').value=slot.day;
        choose('period').value=slot.period;
        drawRooms(slot.roomIds);
      }
      menu.addEventListener('change',selectSlot);
      if (planId) { menu.selectedIndex=1; selectSlot(); }
    } catch (error) {
      if (free.isConnected) free.textContent=error.message;
    } finally { search.disabled=false; }
  }
  choose('planId')?.addEventListener('change',()=>{ drawRooms(); free.textContent=''; });
  search?.addEventListener('click',findSlots);
  if (planId && search) findSlots();
  $('#annual-unplace')?.addEventListener('click', async()=>{
    if (!await askConfirm({title:'Снять урок с сетки?',text:'Часы останутся в плане, их можно расставить заново.',yes:'Снять с сетки'})) return;
    try {
      const saved=await withScheduleCalculation('Снимаем урок с сетки',()=>
        api('/annual/move',{revision:S.revision,lessonId:existing.id,
          targetDate:addDays(weekStart,existing.day),period:existing.period,remove:true}));
      closeSheet(); S.annualPendingOpen=true; updateAnnualState(saved);
    } catch (error) { sheetError(error.message); }
  });
}

async function saveAnnualMove(input) {
  const result = await withScheduleCalculation('Проверяем место для урока', () =>
    api('/annual/move', {...input, revision:S.revision, withOptions:true}));
  if (result.variants) {
    showAnnualMoves(result);
    return;
  }
  closeSheet();
  if (S.page==='day') {
    S.data=result.state;
    S.revision=result.revision;
    await loadDay();
  }
  updateAnnualState(result);
  toast('Урок сохранён в редакторе.');
}

function showAnnualMoves(result, index = 0) {
  const option = result.variants[index];
  const rotating = !!S.data.school.rotation;
  openSheet({
    title: 'Перестановки в базовом расписании',
    body: `<div class="form-grid annual-review">
      ${result.variants.length > 1 ? `<div class="variant-strip">${result.variants.map((item, i) =>
        `<button type="button" class="variant-card ${i===index?'active':''}" aria-pressed="${i===index}" data-base-variant="${i}">
          <strong>${i===0?'Основной вариант':`Вариант ${i+1}`}</strong>
          <span>Изменений · ${item.weeks.reduce((sum,w)=>sum+w.changes.length,0)}</span>
        </button>`).join('')}</div>` : ''}
      ${option.weeks.map(week => `<section class="annual-review-week">
        ${rotating ? `<h3>Неделя ${week.week}</h3>` : ''}
        ${week.newGaps ? notice(`Добавятся окна у учеников · ${week.newGaps}`, 'warn') : ''}
        ${annualChanges(week.changes)}
      </section>`).join('')}</div>`,
    foot: button('Назад','close-sheet','ghost')+'<button type="submit" class="btn primary">Сохранить в редакторе</button>',
    submit: async () => {
      const saved = await withScheduleCalculation('Сохраняем перестановку', () =>
        api('/annual/move/apply', {revision:result.revision, previewId:option.id}));
      closeSheet();
      if (S.page==='day') {
        S.data=saved.state;
        S.revision=saved.revision;
        await loadDay();
      }
      updateAnnualState(saved);
      toast('Перестановка сохранена в редакторе.');
    },
  });
  $$('#sheet-body [data-base-variant]').forEach(node=>node.addEventListener('click',()=>
    showAnnualMoves(result, Number(node.dataset.baseVariant))));
}

async function dropAnnualLesson(cell, drag) {
  const source=S.data.baseLessons.find(row=>row.id===drag.id);
  clearDropTargets();
  $$('.week-edit.dragging').forEach(item=>item.classList.remove('dragging'));
  S.dragLesson=null;
  S.suppressClickUntil=Date.now()+900;
  if (!source || cell.dataset.action!=='annual-cell' ||
      source.day===dayIndex(cell.dataset.date) && source.period===Number(cell.dataset.period)) return;
  if (cell.dataset.row!==drag.row || cell.dataset.rowKind!==drag.rowKind) {
    toast('Выберите место в строке этого класса, учителя или кабинета.','error');
    return;
  }
  try {
    await saveAnnualMove({lessonId:source.id,targetDate:cell.dataset.date,period:Number(cell.dataset.period)});
  } catch (error) { toast(error.message,'error'); }
}

document.addEventListener('click', async event=>{
  const node=event.target.closest('[data-action^="annual-"]');
  if (!node) return;
  try {
    const action=node.dataset.action;
    if (action==='annual-new-teacher') openEntitySheet('teachers');
    if (action==='annual-new-subject') openAnnualSubject(annualClassId());
    if (action==='annual-week-kind') { S.annualWeekKind=node.dataset.kind; S.annualWeekEntity=''; render(); }
    if (action==='annual-assign') openAnnualAssignment(node.dataset.class,node.dataset.subject);
    if (action==='annual-cell' && Date.now()>S.suppressClickUntil) openAnnualLesson(node.dataset);
    if (action==='annual-pick-lesson') openAnnualLesson({lesson:node.dataset.id,date:node.dataset.date,period:node.dataset.period});
    if (action==='annual-place-plan') openAnnualLesson({planId:node.dataset.plan});
    if (action==='annual-staff-for') {
      closeSheet(); S.annualTab='staff'; S.annualClass=node.dataset.class; render();
    }
  } catch (error) { toast(error.message,'error'); }
});

document.addEventListener('change',event=>{
  if (event.target.id==='annual-class') { S.annualClass=event.target.value; render(); }
  if (event.target.id==='annual-week-entity') { S.annualWeekEntity=event.target.value; render(); }
});
document.addEventListener('toggle',event=>{
  if (event.target.matches?.('.annual-pending')) S.annualPendingOpen=event.target.open;
},true);
