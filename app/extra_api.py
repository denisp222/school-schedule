"""Separate primary/individual occupancy and explicit technology group data."""
from .rules import is_technology, is_rov, surname_stem, surname_matches
from copy import deepcopy
from datetime import date, timedelta
from uuid import uuid4

from fastapi import APIRouter

from . import commitments
from .model import lessons_for_day
from .rotation import number as cycle_number

router = APIRouter(prefix='/api/extras')


def context():
    from . import server
    return server


def group_rows(state):
    subjects = {s['id']: s for s in state['subjects']}
    teachers = {t['id']: t['name'] for t in state['teachers']}
    plans = {}
    for plan in state['plan']:
        name = subjects.get(plan['subjectId'], {}).get('name', '').lower()
        if len(plan['teacherIds']) != 2 or not (is_technology(name)):
            continue
        for cid in plan['classIds']:
            plans.setdefault(cid, plan)
    result = []
    for cls in state['classes']:
        if cls['id'] not in plans:
            continue
        assigned = plans[cls['id']]['teacherIds']
        result.append({'classId': cls['id'], 'className': cls['name'],
                       'teacherIds': list(assigned), 'teacherNames': [teachers[t] for t in assigned],
                       'groupNames': cls.get('groupNames', ['Подгруппа 1', 'Подгруппа 2']),
                       'groupRoles': cls.get('groupRoles', ['unknown', 'unknown']),
                       'groupSizes': cls.get('groupSizes', [0, 0])})
    return result


def selected_monday(week=None):
    try:
        actual = date.fromisoformat(week or str(context().school_today()))
    except (TypeError, ValueError):
        raise ValueError('Выберите неделю дополнительного расписания.') from None
    return actual-timedelta(days=actual.weekday())


def payload(snapshot, week=None):
    state = snapshot['state'];monday = selected_monday(week)
    problems = []
    for n in range(5):
        day = (monday+timedelta(days=n)).isoformat()
        for issue in commitments.conflicts(state, lessons_for_day(state, day), day):
            problems.append({**issue, 'date': day})
    return {'revision': snapshot['revision'], 'state': state,
            'activities': deepcopy(state.get('externalActivities', [])),
            'groups': group_rows(state), 'conflicts': problems, 'week': monday.isoformat(),
            'cycleWeek':cycle_number(state,monday)}


@router.get('')
def get_extras(week: str | None = None):
    return payload(context().store.read(), week)


@router.post('/upsert')
def upsert(body: dict):
    server = context();revision = server.require_revision(body)
    selected_monday(body.get('week'))
    raw = body.get('record')
    if not isinstance(raw, dict):
        raise ValueError('Заполните дополнительное занятие.')
    saved = {}
    def change(state):
        nonlocal saved
        saved = commitments.save(state, raw)
    snapshot = server.store.mutate(revision, 'Дополнительное занятие: '+str(raw.get('label', '')), change)
    return {**payload(snapshot, body.get('week')), 'id': saved['id']}


@router.post('/delete')
def delete(body: dict):
    server = context();revision = server.require_revision(body)
    selected_monday(body.get('week'))
    ident = body.get('id')
    if not isinstance(ident, str) or not ident:
        raise ValueError('Выберите дополнительное занятие.')
    snapshot = server.store.mutate(revision, 'Удалено дополнительное занятие', lambda state: commitments.delete(state, ident))
    return payload(snapshot, body.get('week'))


@router.post('/groups')
def save_groups(body: dict):
    server = context();revision = server.require_revision(body)
    selected_monday(body.get('week'))
    names = body.get('groupNames');roles = body.get('groupRoles');sizes = body.get('groupSizes')
    if not isinstance(names, list) or len(names) != 2 or any(not isinstance(n, str) or not n.strip() or len(n) > 80 for n in names):
        raise ValueError('Укажите короткие названия двух подгрупп.')
    if not isinstance(roles, list) or len(roles) != 2 or any(r not in ('unknown', 'girls', 'boys') for r in roles):
        raise ValueError('Выберите состав каждой подгруппы.')
    if not isinstance(sizes, list) or len(sizes) != 2 or any(type(n) is not int or not 0 <= n <= 200 for n in sizes):
        raise ValueError('Укажите число учеников в подгруппах, 0 если оно пока неизвестно.')
    cid = body.get('classId')
    def change(state):
        if cid not in {row['classId'] for row in group_rows(state)}:
            raise ValueError('Для этого класса не найдены две подгруппы технологии в учебном плане.')
        cls = next(c for c in state['classes'] if c['id'] == cid)
        if cls.get('size', 0) and sum(sizes) > cls['size']:
            raise ValueError('Число учеников в подгруппах больше численности класса.')
        cls.update(groupNames=[n.strip() for n in names], groupRoles=list(roles), groupSizes=list(sizes))
    snapshot = server.store.mutate(revision, 'Уточнены подгруппы технологии', change)
    return payload(snapshot, body.get('week'))


@router.post('/learner')
def save_learner(body: dict):
    server=context();raw=body.get('record')
    if not isinstance(raw,dict) or set(raw)-{'id','name','classId','allowGaps','short'}:
        raise ValueError('Укажите индивидуального ученика и его класс.')
    def change(state):
        record={**raw,'id':raw.get('id') or uuid4().hex}
        rows=state.setdefault('individualLearners',[])
        old=next((n for n,r in enumerate(rows) if r['id']==record['id']),None)
        if old is None:rows.append(record)
        else:rows[old]=record
    return payload(server.store.mutate(server.require_revision(body),'Индивидуальный ученик',change),body.get('week'))


@router.post('/cycle')
def save_cycle(body: dict):
    server=context()
    def change(state):
        cycle={'length':4,'anchor':body.get('anchor')}
        state['school']['rotation']=cycle
        state.setdefault('rotationWeeks',{str(w):deepcopy(state['baseLessons']) for w in range(1,5)})
    return payload(server.store.mutate(server.require_revision(body),'Настроен четырёхнедельный цикл',change),body.get('week'))


@router.post('/individual-day')
def individual_day(body: dict):
    from .individual_day import set_cancelled
    server=context()
    day=server.require_day(body.get('date',''))
    ids=body.get('learnerIds')
    cancel=body.get('cancelled')
    if (not isinstance(ids,list) or not ids or not all(isinstance(k,str) and k for k in ids)
            or type(cancel) is not bool):
        raise ValueError('Выберите индивидуальных учеников и действие.')
    def change(state):
        set_cancelled(state,day,set(ids),cancel)
    verb='Отменены' if cancel else 'Возвращены'
    saved=server.store.mutate(server.require_revision(body),f'{verb} индивидуальные занятия на {day}',change)
    return {**saved,'day':server._day_payload(saved['state'],day)}


@router.post('/day')
def save_day(body: dict):
    server=context();day=server.require_day(body.get('date',''));raw=body.get('record')
    if not isinstance(raw,dict):raise ValueError('Выберите индивидуальное или дополнительное занятие.')
    def change(state):
        rows=deepcopy(commitments.matching({**state,'absences':[]},day,include_cancelled=True))
        row=commitments.normalize_record(raw)
        row.setdefault('id',uuid4().hex)
        if row['weekday']!=date.fromisoformat(day).weekday():raise ValueError('Перенос на другую дату выполняется отдельно.')
        old=next((n for n,r in enumerate(rows) if r['id']==row['id']),None)
        if old is None:rows.append(row)
        else:rows[old]=row
        # Validate room/teacher/pupil occupancy without persisting a collision.
        commitments.validate(state,_rows=rows)
        candidate={**state,'externalDays':{**state.get('externalDays',{}),day:rows}}
        problems=commitments.conflicts(candidate,lessons_for_day(state,day),day)
        if problems:raise ValueError(problems[0]['message'])
        state.setdefault('externalDays',{})[day]=rows
    return payload(server.store.mutate(server.require_revision(body),'Изменены дополнительные занятия на '+day,change),day)


@router.get('/individual-report')
def individual_report(week: str|None=None,learnerId: str=''):
    from fastapi.responses import Response
    from .individual_report import export
    state=context().store.read()['state']
    return Response(export(state,selected_monday(week),learnerId),media_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document',headers={'Content-Disposition':'attachment; filename="individual-schedule.docx"'})
