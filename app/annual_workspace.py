"""A durable annual editor, separate from live days, with dated publication."""
from contextvars import ContextVar
from copy import deepcopy
from datetime import date
from uuid import uuid4
from fastapi import APIRouter
from .previews import PreviewStore
from .rotation import DATED_DATA, validation_week
from .store import Conflict, Store

workspace=ContextVar('schedule_workspace',default='live')
router=APIRouter(prefix='/api/annual')
CATALOGS=('teachers','classes','rooms','subjects')
assignment_previews = PreviewStore(limit=8, ttl=600)
move_previews = PreviewStore(limit=8, ttl=600)


def clean_project(state):
    excluded=set(DATED_DATA) | {'annualDraft','baseVersions','journal','absences'}
    result=deepcopy({key:value for key,value in state.items() if key not in excluded})
    result.update({key:{} for key in DATED_DATA},journal=[],absences=[])
    from .class_hours import fill_leaders,sync_labels
    fill_leaders(result);sync_labels(result)
    return result


def effective_week(state,day):
    from .rotation import week
    return week(state,day)


def validate(state):
    from .model import validate_state
    draft=state.get('annualDraft')
    if draft is not None:
        if (not isinstance(draft,dict) or not isinstance(draft.get('state'),dict)
                or 'annualDraft' in draft['state'] or 'baseVersions' in draft['state']):
            raise ValueError('Не удалось прочитать черновик базового расписания.')
        try:validate_state(draft['state'])
        except (KeyError,TypeError,ValueError):raise ValueError('Повреждены данные черновика базового расписания.') from None
    versions=state.get('baseVersions',[])
    if not isinstance(versions,list) or len(versions)>40:raise ValueError('Слишком много редакций базового расписания.')
    seen=set()
    for row in versions:
        try:
            date.fromisoformat(row['start'])
            if row['start'] in seen:raise ValueError()
            seen.add(row['start'])
            if not isinstance(row['lessons'],list):raise ValueError()
            old=validation_week(state,row['lessons'])
            old['plan']=row.get('plan',state['plan'])
            if row.get('rotation'):
                old['school']['rotation']=row['rotation']
                old['rotationWeeks']=row['rotationWeeks']
            old['externalActivities']=row.get('externalActivities',[])
            validate_state(old)
        except (KeyError,TypeError,ValueError):raise ValueError('Повреждена редакция базового расписания.') from None


def publication_issues(state):
    from .model import issues
    if state.get('rotationWeeks'):
        from .rotation import editing_week,project
        combined=[]
        for week in range(1,5):
            token=editing_week.set(week)
            try:
                work=project(state,week);work.pop('rotationWeeks',None)
                combined.extend({**row,'message':f'Неделя {week}: '+row['message'],'cycleWeek':week} for row in publication_issues(work))
            finally:editing_week.reset(token)
        return combined
    checks=issues(state,state['baseLessons'],gaps=True)
    # Incomplete pairs are useful while editing a draft, but may not become
    # a permanent week. Teacher gaps deliberately remain unrestricted.
    for row in checks:
        if row['code'] in ('pair_incomplete','gap'):row['level']='error'
    return checks


class DraftStore:
    def __init__(self,main):self.main=main

    def read(self):
        value=self.main.read();draft=value['state'].get('annualDraft')
        if not draft:raise ValueError('Сначала создайте черновик базового расписания.')
        from .rotation import project
        return {'revision':value['revision'],'state':project(draft['state']),'savedAt':draft['updated']}

    def last_saved_at(self):return self.main.last_saved_at()

    def mutate(self,revision,label,fn,*,whole_cycle=False,create=False,**kwargs):
        if kwargs:raise ValueError('Это действие недоступно в редакторе базового расписания.')
        def change(state):
            draft=state.get('annualDraft')
            if not draft and create:
                draft={'id':uuid4().hex,'updated':Store.now(),'state':clean_project(state)}
                state['annualDraft']=draft
            if not draft:raise ValueError('Черновик больше не найден.')
            from .rotation import project,merge
            work=deepcopy(draft['state']) if whole_cycle else project(draft['state'])
            result=fn(work)
            draft.setdefault('undo',[]).append(draft['state'])
            draft['undo']=draft['undo'][-5:];draft['redo']=[]
            changed=work if result is None else result
            draft['state']=changed if whole_cycle else merge(draft['state'],changed)
            draft['updated']=Store.now()
        saved=self.main.mutate(revision,'Черновик: '+label,change)
        from .rotation import project
        return {'revision':saved['revision'],'state':project(saved['state']['annualDraft']['state']),'savedAt':saved['savedAt']}


def context():
    from . import server
    return server


def allowed_path(path):
    return (path in ('/api/state','/api/bootstrap','/api/save','/api/fill-missing','/api/plan/check','/api/report','/api/report/load','/api/annual/advice','/api/annual/advice/apply')
            or path=='/api/lesson' or path.startswith(('/api/lesson/','/api/entity/','/api/week/','/api/day/','/api/constraints/')))


@router.get('/status')
def status():
    value=context().store.read();state=value['state'];draft=state.get('annualDraft')
    return {'revision':value['revision'],'hasDraft':bool(draft),'updated':draft['updated'] if draft else None,
        'canUndo':bool(draft and draft.get('undo')), 'canRedo':bool(draft and draft.get('redo')),
        'versions':[{'start':r['start'],'label':r.get('label','Базовое расписание')}
                    for r in sorted(state.get('baseVersions',[]),key=lambda row:row['start'])],
        'futureDays':sorted(state['days'].keys() | state.get('dayRequirements',{}).keys() | state.get('externalDays',{}).keys())}


@router.post('/start')
def start(body:dict):
    server=context()
    revision=server.require_revision(body)
    current=server.store.read()
    if current['revision']!=revision:
        raise Conflict('Расписание изменилось. Откройте редактор снова.')
    if current['state'].get('annualDraft'):
        return DraftStore(server.store).read()
    def change(state):
        if state.get('annualDraft'):return
        state['annualDraft']={'id':uuid4().hex,'updated':Store.now(),'state':clean_project(state)}
    saved=server.store.mutate(revision,'Создан черновик базового расписания',change)
    from .rotation import project
    return {'revision':saved['revision'],'state':project(saved['state']['annualDraft']['state'])}


@router.post('/discard')
def discard(body:dict):
    server=context()
    def change(state):state.pop('annualDraft',None)
    return server.store.mutate(server.require_revision(body),'Удалён черновик базового расписания',change)


@router.post('/clear')
def clear(body:dict):
    server=context()
    def change(state):
        state['baseLessons']=[];state['unscheduledLessons']=[];state['sourceLessons']=[]
        state['loadedDays']=[]
    return DraftStore(server.store).mutate(server.require_revision(body),'Сетка очищена, учебный план сохранён',change)


@router.post('/move')
def move(body:dict):
    server=context();target=server.require_day(body.get('targetDate',''))
    from .annual_edit import placement,place_through_cycle
    from .model import parse_date
    from .schemas import integer
    period=integer(body.get('period'),'Номер урока',minimum=1,maximum=8)
    all_weeks=body.get('allWeeks',False)
    if type(all_weeks) is not bool:
        raise ValueError('Укажите, к каким неделям применить перестановку.')
    if body.get('withOptions') is True and not body.get('remove'):
        return preview_move(body, parse_date(target).weekday(), period)
    change=place_through_cycle if all_weeks else placement
    return DraftStore(server.store).mutate(server.require_revision(body),'Правка урока в базовой неделе',
                                          lambda state: change(state,body,parse_date(target).weekday(),period),
                                          whole_cycle=all_weeks)


def move_options(state, body, day, period, week, limit=3):
    from .annual_edit import placement
    from .annual_repair import new_gaps, rearrangements
    from .model import diff_lessons
    from .solver_process import calculate, isolated

    before = state['baseLessons']
    direct = {**state}
    try:
        placement(direct, body, day, period)
    except ValueError as exc:
        simple_error = str(exc)
        direct = None
    if direct is not None and not body.get('targetId') and not new_gaps(before, direct['baseLessons']):
        candidates = [direct['baseLessons']]
    else:
        arguments = {'state': state, 'body': body, 'day': day, 'period': period, 'week': week, 'limit': limit}
        candidates = calculate('base-repair', arguments) if isolated() else rearrangements(**arguments)
        if isinstance(candidates, dict):
            raise ValueError(candidates['message'])
        if direct is not None:
            candidates.append(direct['baseLessons'])
        if not candidates:
            raise ValueError('Перестановку с этим местом подобрать не удалось. ' + simple_error)

    result = {}
    for rows in candidates:
        changes = diff_lessons(before, rows)
        fingerprint = tuple(sorted((r['id'], r['day'], r['period'], tuple(r['roomIds'])) for r in rows))
        result[fingerprint] = {'week': week, 'lessons': rows, 'changes': changes, 'newGaps': new_gaps(before, rows)}
    return sorted(result.values(), key=lambda row: (row['newGaps'], len(row['changes'])))[:limit]


def preview_move(body, day, period):
    from .annual_edit import _counterpart
    from .rotation import editing_week

    server = context()
    revision = server.require_revision(body)
    draft = DraftStore(server.store)
    snapshot = draft.read()
    if snapshot['revision'] != revision:
        raise Conflict('Расписание изменилось. Откройте редактор урока снова.')
    state = snapshot['state']
    selected = editing_week.get() if state.get('rotationWeeks') else 1
    weeks = {str(selected): state['baseLessons']}
    if body.get('allWeeks') and state.get('rotationWeeks'):
        if body.get('planId'):
            raise ValueError('Для всех недель можно переносить только уже расставленный урок.')
        weeks = state['rotationWeeks']

    source = next((r for r in state['baseLessons'] if r['id'] == body.get('lessonId')), None)
    per_week = []
    for key, rows in sorted(weeks.items()):
        week = int(key)
        current = body
        location = day, period
        if week != selected and source:
            here = _counterpart(rows, source)
            current = {**body, 'lessonId': here['id'], 'targetId': None}
            if (source['day'], source['period']) == location:
                location = here['day'], here['period']
        token = editing_week.set(week)
        try:
            per_week.append(move_options({**state, 'baseLessons': rows}, current, *location, week))
        finally:
            editing_week.reset(token)

    options = [[rows[min(i, len(rows) - 1)] for rows in per_week] for i in range(max(map(len, per_week)))]
    if len(options) == 1 and all(len(r['changes']) <= 1 and not r['newGaps'] for r in options[0]):
        return apply_moves(draft, revision, options[0])
    return {'revision': revision, 'variants': [
        {'id': token, 'weeks': [{k: v for k, v in row.items() if k != 'lessons'} for row in option]}
        for option in options
        for token in [remember_move(revision, option)]]}


def remember_move(revision, option):
    token = uuid4().hex
    move_previews[token] = {'revision': revision, 'weeks': option}
    return token


def apply_moves(draft, revision, option):
    def update(state):
        if state.get('rotationWeeks'):
            for entry in option:
                state['rotationWeeks'][str(entry['week'])] = entry['lessons']
            state['baseLessons'] = state['rotationWeeks']['1']
        else:
            state['baseLessons'] = option[0]['lessons']
    return draft.mutate(revision, 'Правка урока в базовой неделе', update, whole_cycle=True)


@router.post('/move/apply')
def confirm_move(body: dict):
    server = context()
    revision = server.require_revision(body)
    preview = move_previews.get(body.get('previewId'))
    if not preview or preview['revision'] != revision:
        raise Conflict('Вариант устарел. Подберите перестановки ещё раз.')
    return apply_moves(DraftStore(server.store), revision, preview['weeks'])


@router.post('/assignments/preview')
def preview_assignments(body:dict):
    from .annual_edit import change_assignments,build_assignments
    from .model import validate_state
    from .solver_process import calculate,isolated

    server=context()
    current=server.store.read()
    if current['revision']!=server.require_revision(body):
        raise Conflict('Расписание изменилось. Откройте распределение часов снова.')
    draft=current['state'].get('annualDraft')
    if not draft:
        raise ValueError('Откройте редактор базового расписания.')
    work=draft['state']
    plans,teachers,paired=change_assignments(work,body,lambda record:server._default_record('teachers',record))
    args={'state':work,'class_id':body['classId'],'subject_id':body['subjectId'],'plans':plans,
          'teachers':teachers,'paired':paired}
    result=calculate('base-assignments',args) if isolated() else build_assignments(**args)
    if result.get('message'):
        raise ValueError(result['message'])
    proposal=validate_state(result['state'])
    token=uuid4().hex
    assignment_previews[token]={'revision':current['revision'],'state':proposal}
    return {'previewId':token,'revision':current['revision'],'assignments':plans,'newTeachers':teachers,'weeks':result['weeks']}


@router.post('/assignments/apply')
def apply_assignments(body:dict):
    server=context()
    revision=server.require_revision(body)
    proposal=assignment_previews.get(body.get('previewId'))
    if not proposal or proposal['revision']!=revision:
        raise Conflict('Просмотр устарел. Проверьте распределение часов ещё раз.')
    return DraftStore(server.store).mutate(revision,'Распределены часы преподавателей',
                                          lambda _:proposal['state'],whole_cycle=True)


@router.get('/slots')
def slots(planId: str):
    from .annual_edit import free_slots

    snapshot=DraftStore(context().store).read()
    return {'revision':snapshot['revision'],'slots':free_slots(snapshot['state'],planId)}


@router.post('/publish')
def publish(body:dict):
    server=context();start=server.require_day(body.get('start',''))
    if type(body.get('keepDays')) is not bool:raise ValueError('Укажите, сохранять ли подготовленные изменения на даты.')
    from .model import issues,plan_report,validate_state,base_for_day,period_allowed
    def change(state):
        draft=state.get('annualDraft')
        if not draft:raise ValueError('Сначала подготовьте черновик расписания.')
        work=deepcopy(draft['state'])
        report=plan_report(work)
        from .model import lesson_key
        planned={lesson_key(p) for p in work['plan']}
        weeks=work.get('rotationWeeks') or {'1':work['baseLessons']}
        if any(lesson_key(l) not in planned for rows in weeks.values() for l in rows):
            raise ValueError('В сетке есть уроки вне учебного плана. Добавьте их в план или уберите из черновика.')
        errors=[r for r in publication_issues(work) if r['level']=='error']
        if errors:raise ValueError('Сначала исправьте ошибки черновика: '+errors[0]['message'])
        if (report['missing'] or report['extra']) and body.get('acceptIncomplete') is not True:
            raise ValueError('Распределите часы учебного плана перед вводом расписания.')
        for week,variant in work.get('rotationWeeks',{}).items():
            other=plan_report({**work,'baseLessons':variant})
            if (other['missing'] or other['extra']) and body.get('acceptIncomplete') is not True:
                raise ValueError(f'Распределите часы учебного плана в {week}-й неделе цикла.')
        if not work['baseLessons']:raise ValueError('Нельзя ввести пустое расписание.')
        versions=state.get('baseVersions',[])
        if versions and start<=max(v['start'] for v in versions):raise ValueError('Выберите дату позже начала последней редакции базового расписания.')
        if not versions:
            original_start=min(state['school'].get('start','2026-09-01'),start)
            if original_start==start:raise ValueError('Выберите дату после начала действующего учебного года.')
            from .rotation import snapshot as cycle_snapshot
            versions=[{'id':uuid4().hex,'start':original_start,'label':'Прежнее расписание','lessons':deepcopy(state['baseLessons']),'plan':deepcopy(state['plan']),**cycle_snapshot(state)}]
        for day in sorted(state['days'].keys() | state.get('dayRequirements',{}).keys()):
            if day<start:continue
            if body['keepDays']:
                baseline=base_for_day(state,day)
                state['dayBases'].setdefault(day,baseline)
                state['days'].setdefault(day,deepcopy(baseline))
            else:
                for key in ('days','dayBases','assistantConditions','dayRequirements','dayNotices'):state.get(key,{}).pop(day,None)
                for row in state['journal']:
                    if row.get('date')==day:row['active']=False
        if not body['keepDays']:
            state['externalDays']={d:rows for d,rows in state.get('externalDays',{}).items() if d<start}
        for kind in CATALOGS:
            incoming=deepcopy(work[kind]);ids={r['id'] for r in incoming}
            for old in state[kind]:
                if old['id'] not in ids:
                    archived=deepcopy(old);archived['archived']=True
                    if kind=='teachers':archived['weeklyTarget']=None
                    incoming.append(archived)
            state[kind]=incoming
        state['school']=deepcopy(work['school']);state['plan']=deepcopy(work['plan'])
        if state['school'].get('rotation'):state['school']['rotationStart']=start
        state['externalActivities']=deepcopy(work.get('externalActivities',[]))
        state['individualLearners']=deepcopy(work.get('individualLearners',[]))
        lessons=deepcopy(work['baseLessons']);variants=deepcopy(work.get('rotationWeeks',{}))
        ids={l['id']:uuid4().hex for rows in [lessons,*variants.values()] for l in rows}
        for lesson in lessons:
            lesson['id']=ids[lesson['id']]
            if lesson.get('splitFrom') in ids:lesson['splitFrom']=ids[lesson['splitFrom']]
        for rows in variants.values():
            for lesson in rows:
                lesson['id']=ids[lesson['id']]
                if lesson.get('splitFrom') in ids:lesson['splitFrom']=ids[lesson['splitFrom']]
        if variants:state['rotationWeeks']=variants
        else:state.pop('rotationWeeks',None)
        state['baseLessons']=lessons
        state['unscheduledLessons']=deepcopy(work.get('unscheduledLessons',[]))
        from .rotation import snapshot as cycle_snapshot
        versions.append({'id':uuid4().hex,'start':start,'label':'Базовое расписание с '+start,'lessons':deepcopy(lessons),'plan':deepcopy(work['plan']),**cycle_snapshot(state)})
        state['baseVersions']=versions;state.pop('annualDraft',None)
        return validate_state(state)
    return server.store.mutate(server.require_revision(body),'Введено новое базовое расписание с '+start,change)


@router.get('/review')
def review():
    from .model import diff_lessons,plan_report,lesson_key
    from .rotation import editing_week,project

    current=context().store.read()
    live=current['state']
    draft=live.get('annualDraft')
    if not draft:
        raise ValueError('Откройте редактор базового расписания.')
    work=draft['state']
    checks=publication_issues(work)
    planned={lesson_key(p) for p in work['plan']}
    weeks=[]
    for week,lessons in sorted((work.get('rotationWeeks') or {'1':work['baseLessons']}).items()):
        unplanned=[l['id'] for l in lessons if lesson_key(l) not in planned]
        if unplanned:checks.append({'level':'error','code':'unplanned','message':'В сетке есть уроки вне учебного плана.',
                                    'lessonIds':unplanned,'cycleWeek':int(week)})
        report=plan_report({**work,'baseLessons':lessons})
        original=live.get('rotationWeeks',{}).get(week,live['baseLessons'])
        changes=diff_lessons(original,lessons)
        weeks.append({'week':int(week),'report':report,'changes':changes,'count':len(lessons)})
    return {'revision':current['revision'],'report':plan_report(project(work,editing_week.get())),'issues':checks,'weeks':weeks}


@router.post('/history')
def draft_history(body:dict):
    server=context();direction=body.get('direction')
    if direction not in ('undo','redo'):raise ValueError('Неизвестное действие.')
    def change(state):
        draft=state.get('annualDraft')
        if not draft or not draft.get(direction):raise ValueError('Нет правок для отмены.' if direction=='undo' else 'Нет правок для повтора.')
        other='redo' if direction=='undo' else 'undo'
        draft.setdefault(other,[]).append(deepcopy(draft['state']))
        draft[other]=draft[other][-5:];draft['state']=draft[direction].pop();draft['updated']=Store.now()
    saved=server.store.mutate(server.require_revision(body),'Отмена правки черновика' if direction=='undo' else 'Повтор правки черновика',change)
    from .rotation import project
    return {'revision':saved['revision'],'state':project(saved['state']['annualDraft']['state'])}
