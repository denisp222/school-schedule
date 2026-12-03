'use strict';

function annualDraftBanner() {
  return `<div class="annual-draft-bar">
    <div><strong>Правки базового расписания</strong><small>Сохраняются автоматически до ввода с даты.</small></div>
    ${button('Открыть редактор','annual-editor','primary','grid')}
  </div>`;
}

async function ensureAnnualStatus() {
  if (S.annualLoading) return;
  S.annualLoading = true;
  S.annualForRevision = S.revision;
  try { S.annual = await api('/annual/status'); }
  catch (error) { S.annual = {error: error.message, revision: S.revision}; }
  finally {
    S.annualLoading = false;
    if (S.page === 'annual') render();
  }
}

function renderAnnual() {
  if (!S.annual || S.annualForRevision !== S.revision) ensureAnnualStatus();
  const active = S.workspace === 'draft';
  const status = S.annual;
  const edition = status?.versions?.at(-1)?.start;
  const tab = S.annualTab || 'days';
  const actions = active
    ? button('Закрыть редактор','annual-close','ghost') + button('Проверить и ввести','annual-review','primary','check')
    : button(status?.hasDraft ? 'Продолжить редактирование' : 'Редактировать расписание','annual-open','primary','grid');
  const subtitle = active
    ? 'Правки сохраняются автоматически. Выберите дату начала, когда расписание будет готово.'
    : edition ? `Редакция с ${fmtDate(edition)}` : 'Постоянное расписание на учебный год';
  return `<div class="page annual-workspace">
    ${pageHead('', active ? 'Редактор базового расписания' : 'Базовое расписание', subtitle, actions)}
    ${status?.error ? notice(status.error, 'warn') : ''}
    <div class="annual-viewbar">
      <div class="segmented" role="group" aria-label="Вид базового расписания">
        ${[['days','По дням'],['week','Неделя класса'],['staff','Учителя и часы']].map(([key,title]) =>
          `<button type="button" class="${key===tab?'active':''}" aria-pressed="${key===tab}" data-action="annual-tab" data-tab="${key}">${title}</button>`).join('')}
      </div>
      ${active ? `<div class="annual-history-actions">
        ${button('Отменить правку','draft-undo','small ghost','undo',status?.canUndo?'':'disabled')}
        ${button('Повторить','draft-redo','small ghost','',status?.canRedo?'':'disabled')}
      </div>` : ''}
    </div>
    ${rotationControls()}
    ${active && tab !== 'staff' ? renderAnnualPending() : ''}
    ${active && tab !== 'staff' ? '<p class="annual-grid-hint">Нажмите на клетку, чтобы поставить или перенести урок. Для обмена можно перетащить урок на другой.</p>' : ''}
    ${tab==='staff' ? renderAnnualStaff(active) : tab==='week' ? renderWeek(true) : renderBaseOverview(true)}
    <div class="annual-foot">
      ${active ? `<details class="annual-tools"><summary>Инструменты редактора</summary><div class="assistant-actions">
        ${button('Достроить недостающие часы','fill-missing','ghost','plus')}
        ${button('Составить неделю заново','build-week','ghost','spark')}
        ${button('Открыть полный учебный план','nav','ghost','','data-page="plan"')}
        ${button('Очистить неделю','annual-clear','ghost')}
        ${button('Удалить все правки редактора','annual-discard','ghost')}
      </div></details>` : ''}
      ${status?.versions?.length ? `<details class="annual-tools"><summary>Редакции расписания</summary>
        <ul>${[...status.versions].reverse().map(v=>`<li>С ${fmtDate(v.start)}</li>`).join('')}</ul></details>` : ''}
    </div>
  </div>`;
}

async function openAnnualDraft({navigate = true} = {}) {
  if (S.workspace!=='draft') {
    const result = await api('/annual/start', {revision:S.revision});
    S.workspace='draft'; S.data=result.state; S.revision=result.revision; S.annual=null; S.report=null;
  }
  S.weekActual=false;
  if (navigate) {
    S.page='annual'; history.replaceState(null,'','#annual');
    $('#main').scrollTop=0;
    render();
  }
}

async function closeAnnualDraft() {
  S.workspace='live'; S.annual=null;
  await loadState();
  await setPage('annual');
  history.replaceState(null,'','#annual');
}

function annualChangeLine(lesson, names = nameOf) {
  if (!lesson) return '—';
  const text = [DAYS[lesson.day], `${lesson.period}-й урок`, ...lesson.teacherIds.map(id=>names('teachers',id))];
  if (lesson.roomIds?.length) text.push(lesson.roomIds.map(id=>nameOf('rooms',id)).join(', '));
  return text.join(' · ');
}

function annualChanges(changes, names = nameOf) {
  if (!changes.length) return '';
  return `<ul class="annual-changes">${changes.map(change=>{
    const lesson=change.after || change.before;
    const title=`${namesOf('classes',lesson.classIds)} · ${subjectName(lesson.subjectId)}`;
    return `<li><strong>${esc(title)}</strong>
      <span class="annual-change-time"><span>${esc(annualChangeLine(change.before,names))}</span><b aria-hidden="true">→</b>
        <span>${esc(change.after ? annualChangeLine(change.after,names) : 'Снято с сетки')}</span></span></li>`;
  }).join('')}</ul>`;
}

async function reviewAnnualDraft() {
  const result = await api('/annual/review');
  if (S.workspace!=='draft' || result.revision!==S.revision) return;
  const status = await api('/annual/status');
  if (status.revision!==result.revision || result.revision!==S.revision) throw new Error('Расписание обновилось. Повторите проверку.');
  const errors = result.issues.filter(row=>row.level==='error');
  const omitted = result.weeks.reduce((sum,w)=>sum+w.report.missing.reduce((n,r)=>n+r.delta,0),0);
  const excess = result.weeks.reduce((sum,w)=>sum+w.report.extra.reduce((n,r)=>n-r.delta,0),0);
  const placed = result.weeks.some(w=>w.count>0);
  const canPublish = placed && !errors.length && !omitted && !excess;
  const total = result.weeks.reduce((sum,w)=>sum+w.changes.length,0);
  const latest = status.versions.at(-1)?.start || S.data.school.start || S.today;
  const min = addDays(latest,1);
  let start = addDays(mondayOf(S.today),7);
  if (start<min) start=min;
  while (isWeekend(start)) start=addDays(start,1);
  const report = result.weeks.map(week=>{
    const issues = result.issues.filter(row=>(row.cycleWeek||1)===week.week);
    const missing = week.report.missing.map(row=>`<li>${esc(namesOf('classes',row.classIds))} · ${esc(subjectShort(row.subjectId))} · ${esc(namesOf('teachers',row.teacherIds))} · ${row.delta} ч нужно поставить</li>`);
    const extra = week.report.extra.map(row=>`<li>${esc(namesOf('classes',row.classIds))} · ${esc(subjectShort(row.subjectId))} · ${esc(namesOf('teachers',row.teacherIds))} · ${-row.delta} ч сверх плана</li>`);
    const flags=issues.length+missing.length+extra.length;
    return `<details class="annual-review-week" ${flags?'open':''}><summary>
      ${result.weeks.length===1?'Базовая неделя':`Неделя ${week.week}`} · ${week.changes.length} изм.${flags?` · ${flags} замеч.`:''}</summary>
      ${flags?`<ul>${issues.map(row=>`<li>${esc(row.message)}${row.lessonIds?.length ? button('Показать в сетке','annual-locate','small ghost','',`data-week="${week.week}" data-id="${esc(row.lessonIds[0])}"`) : ''}</li>`).join('')}${missing.join('')}${extra.join('')}</ul>`:''}
      ${annualChanges(week.changes)}
      ${!flags&&!week.changes.length?'<p class="muted">Уроки на прежних местах.</p>':''}</details>`;
  }).join('');
  openSheet({
    title:'Проверка базового расписания',
    body:`<div class="form-grid annual-review">
      ${canPublish ? notice(`Готово к вводу. В сетке изменено ${total} ${plural(total,'занятие','занятия','занятий')}.`)
        : notice(!placed ? 'Сначала расставьте уроки в сетке.' : 'Исправьте замечания перед вводом расписания.', 'warn')}
      <div>${report}</div>
      ${canPublish ? `<label class="field"><span>Дата начала</span><input class="input annual-date" type="date" name="start" min="${esc(min)}" value="${esc(start)}" required></label>
        <p class="muted">До этой даты действует прежняя редакция.</p>
        <div id="annual-future-days"></div>` : ''}
    </div>`,
    foot: button('Вернуться в редактор','close-sheet','ghost')
      + (canPublish ? '<button class="btn primary" type="submit">Ввести с выбранной даты</button>' : ''),
    submit: canPublish ? async form=>{
      const data = new FormData(form);
      const date = data.get('start');
      if (!date || date<min || isWeekend(date)) throw new Error('Выберите будний день позже начала последней редакции.');
      const keep = data.get('datedChanges') !== 'remove';
      if (!keep && !await askConfirm({title:'Снять правки на будущие даты?',text:'С выбранной даты будет применяться новая базовая неделя. Сохранённые перестановки и условия этих дат будут сняты.',yes:'Ввести расписание'})) return;
      const saved = await api('/annual/publish',{revision:result.revision,start:date,keepDays:keep,acceptIncomplete:false});
      S.workspace='live'; S.data=saved.state; S.revision=saved.revision; S.annual=null; S.date=date;
      await setPage('day');
      history.replaceState(null,'','#day');
      toast(`Расписание введено с ${fmtDate(date)}.`);
    } : null,
  });
  const input = $('#sheet-form [name=start]');
  function showFutureDays() {
    const count=status.futureDays.filter(date=>date>=input.value).length;
    $('#annual-future-days').innerHTML = count ? `<label class="field"><span>Правки на даты с ${fmtDate(input.value)} · ${count} ${plural(count,'день','дня','дней')}</span>
      <select class="input" name="datedChanges"><option value="keep">Оставить подготовленные правки</option><option value="remove">Применить новую неделю и к этим датам</option></select></label>` : '';
  }
  if (input) { input.addEventListener('change', showFutureDays); showFutureDays(); }
}

document.addEventListener('click', async event=>{
  const node=event.target.closest('[data-action^="annual-"]');
  if (!node) return;
  const action=node.dataset.action;
  try {
    if (action==='annual-open' || action==='annual-editor') {
      node.disabled=true;
      try { await openAnnualDraft(); }
      finally { node.disabled=false; }
    }
    if (action==='annual-close') await closeAnnualDraft();
    if (action==='annual-tab') {
      S.annualTab=node.dataset.tab;
      if (S.annualTab==='week') S.annualWeekKind='classes';
      render();
    }
    if (action==='annual-review') await reviewAnnualDraft();
    if (action==='annual-discard') {
      if (!await askConfirm({title:'Удалить все правки редактора?',text:'Подготовленную редакцию придётся создать заново.',yes:'Удалить правки',danger:true})) return;
      await api('/annual/discard',{revision:S.revision});
      await closeAnnualDraft();
    }
    if (action==='annual-clear') {
      if (!await askConfirm({title:'Очистить выбранную неделю?',text:'Учебный план сохранит все часы. Их можно будет расставить заново.',yes:'Очистить неделю',danger:true})) return;
      const saved=await api('/annual/clear',{revision:S.revision});
      updateAnnualState(saved);
    }
    if (action==='annual-locate') {
      const week=Number(node.dataset.week);
      if (week!==(S.rotationWeek||1)) { S.rotationWeek=week; await loadState(); }
      const lesson=S.data.baseLessons.find(l=>l.id===node.dataset.id);
      if (lesson) {
        S.annualTab='days'; S.baseWeekday=lesson.day; S.baseKind='classes'; S.baseQuery=nameOf('classes',lesson.classIds[0]);
        closeSheet(); render();
      }
    }
  } catch (error) { toast(error.message,'error'); }
});
