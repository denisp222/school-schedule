"""Review permanent assignments and timetable edits before opening a draft."""

import json
import re
from copy import deepcopy
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import model
from .annual_edit import assignment_rows, build_assignments, change_assignments, placement
from .annual_repair import batch_rearrangements, new_gaps
from .annual_workspace import DraftStore, clean_project, context, move_options, router
from .assistant_history import AssistantHistory
from .day_request import _normalize, _periods, _subject_mentions, mentioned_entities, teaching_scopes
from .previews import PreviewStore
from .rotation import editing_week, project
from .schemas import integer
from .solver_process import calculate, isolated
from .store import Conflict


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class Hours(Strict):
    teacherId: str
    hours: int = Field(ge=1, le=40)


class Assign(Strict):
    type: Literal['assign']
    classId: str
    subjectId: str
    assignments: list[Hours] = Field(max_length=20)


class Move(Strict):
    type: Literal['move']
    lessonId: str
    day: int = Field(ge=0, le=4)
    period: int = Field(ge=1, le=8)
    roomIds: list[str] | None = None


class Place(Strict):
    type: Literal['place']
    planId: str
    day: int = Field(ge=0, le=4)
    period: int = Field(ge=1, le=8)
    roomIds: list[str] | None = None


class Unplace(Strict):
    type: Literal['unplace']
    lessonId: str


Operation = Annotated[Assign | Move | Place | Unplace, Field(discriminator='type')]


class Reply(Strict):
    reply: str = Field(max_length=3000)
    operations: list[Operation] = Field(max_length=12)
    questions: list[str] = Field(max_length=8)


previews = PreviewStore(limit=8, ttl=600)


def _weekdays(text):
    stems = ('понедельник', 'вторник', 'сред', 'четверг', 'пятниц')
    return {i for i, stem in enumerate(stems) if re.search(r'\b'+stem+r'\w*\b', text)}


def _local_reply(state, message):
    text = _normalize(message)
    assignments = list(teaching_scopes(state, message))
    if assignments and not any(periods for *_, periods in assignments) and not re.search(
            r'\b(?:перен\w*|постав\w*|снять|убра\w*|отмен\w*|часов|часть|раздел\w*|урок\w*\s+подряд)\b', text):
        operations = []
        for cid, sid, tid, _ in assignments:
            hours = sum(p['hours'] for p in assignment_rows(state, cid, sid))
            if not hours:
                return Reply(reply='У этого класса предмета ещё нет в учебном плане.', operations=[],
                             questions=['Сколько часов в неделю нужно добавить?'])
            operations.append(Assign(type='assign', classId=cid, subjectId=sid,
                                     assignments=[Hours(teacherId=tid, hours=hours)]))
        return Reply(reply='Подготовил распределение часов по учебному плану.', operations=operations, questions=[])

    refs = mentioned_entities(state, text)
    subjects = refs['subjects'] or _subject_mentions(state, text)
    days, periods = _weekdays(text), _periods(text)
    move = re.search(r'\b(?:перен\w*|постав\w*|перестав\w*)\b', text)
    if move and len(days) == len(periods) == len(refs['classes']) == len(subjects) == 1:
        cid, sid = next(iter(refs['classes'])), next(iter(subjects))
        rows = [r for r in state['baseLessons'] if r['classIds'] == [cid] and r['subjectId'] == sid]
        if len(rows) == 1:
            operation = Move(type='move', lessonId=rows[0]['id'], day=next(iter(days)), period=next(iter(periods)))
            return Reply(reply='Подготовил перестановку урока.', operations=[operation], questions=[])

    if re.search(r'\b(?:покаж\w*|какие|что|кто|сколько)\b', text) and not move and (
            refs['classes'] or refs['teachers']) and not assignments:
        ix = model.indexes(state)
        lessons = [r for r in state['baseLessons'] if (not refs['classes'] or refs['classes'].intersection(r['classIds']))
                   and (not refs['teachers'] or refs['teachers'].intersection(r['teacherIds']))
                   and (not subjects or r['subjectId'] in subjects)
                   and (not days or r['day'] in days) and (not periods or r['period'] in periods)]
        if re.search(r'\bсколько\s+час\w*\b', text):
            hours = [p for p in state['plan'] if (not refs['classes'] or refs['classes'].intersection(p['classIds']))
                     and (not refs['teachers'] or refs['teachers'].intersection(p['teacherIds']))
                     and (not subjects or p['subjectId'] in subjects)]
            return Reply(reply=f'В учебном плане · {sum(p["hours"] for p in hours)} ч. В сетке · {len(lessons)} ч.',
                         operations=[], questions=[])
        lines = []
        for row in sorted(lessons,key=lambda r: (r['day'], r['period'], r['id']))[:35]:
            names = lambda kind, ids: ', '.join(ix[kind][ident]['name'] for ident in ids)
            lines.append(f"{model.DAYS[row['day']]}, {row['period']}-й урок · {names('classes',row['classIds'])} · "
                         f"{ix['subjects'][row['subjectId']]['name']} · {names('teachers',row['teacherIds'])}"
                         + (f" · каб. {names('rooms',row['roomIds'])}" if row['roomIds'] else ''))
        if len(lessons) > 35:
            lines.append('Укажите день или предмет, чтобы сократить список.')
        return Reply(reply='\n'.join(lines)[:3000] or 'Подходящих уроков в этой неделе нет.', operations=[], questions=[])
    return None


def _interpret(state, week, message, past):
    local = _local_reply(state, message)
    if local is not None:
        return local
    from .assistant_api import connection

    service = connection()
    if not service.status()['configured']:
        return Reply(reply='Укажите класс, предмет и преподавателя либо назовите день и номер урока.',
                     operations=[], questions=[])
    compact = {
        'catalogs': {key: {row['id']: row['name'] for row in state[key] if not row.get('archived')}
                     for key in ('classes','subjects','teachers','rooms')},
        'plan': [[p['id'], p['classIds'], p['subjectId'], p['teacherIds'], p['hours']] for p in state['plan']],
        'lessons': [[r['id'], r['day'], r['period'], r['classIds'], r['subjectId'], r['teacherIds'], r['roomIds']]
                    for r in state['baseLessons']],
        'cycleWeek': week,
    }
    instructions = (
        'Ты помогаешь завучу изменить базовое расписание. Конкретный перенос действует в выбранной неделе цикла. '
        'Смена преподавателя и часов в учебном плане действует на весь цикл. Только при явной просьбе предложи операции. '
        'Одно назначение assign содержит всё новое распределение часов предмета между учителями этого класса. '
        'Сохраняй суммарное число часов, если пользователь не попросил его изменить. move переносит существующий урок. '
        'place ставит нерасставленные часы из плана. unplace снимает урок с сетки, часы остаются в плане. '
        'Могут быть несколько операций в одной просьбе. Используй идентификаторы из контекста. Учителя и кабинеты не выдумывай. '
        'Понедельник — 0, пятница — 4. Если есть неоднозначность, спроси в questions и оставь operations пустым. '
        'На вопрос ответь в reply без операций. JSON с reply, operations и questions. '
        'plan: id, классы, предмет, учителя, часы. lessons: id, день, урок, классы, предмет, учителя, кабинеты. '
        + json.dumps(compact, ensure_ascii=False, separators=(',',':'))
    )
    messages = [{'role':'system','content':instructions}, *past, {'role':'user','content':message}]
    raw, _ = service.interpret(messages, response_schema=Reply.model_json_schema(), max_output_tokens=2200)
    try:
        return Reply.model_validate(raw)
    except ValidationError:
        raise ValueError('Не удалось проверить предложение. Уточните класс, предмет или время урока.') from None


def _with_week(state, week, rows):
    if state.get('rotationWeeks'):
        rotation_weeks = {**state['rotationWeeks'], str(week): rows}
        return {**state, 'rotationWeeks': rotation_weeks, 'baseLessons': rotation_weeks['1']}
    return {**state, 'baseLessons': rows}


def _apply_operations(state, week, operations):
    server = context()
    work = state
    original_rows = work.get('rotationWeeks', {}).get(str(week), work['baseLessons'])
    for op in (item for item in operations if isinstance(item, Assign)):
        arguments = {**op.model_dump(), 'confirmHours':True}
        plans, teachers, paired = change_assignments(work, arguments, lambda r: server._default_record('teachers',r))
        payload = {'state':work, 'class_id':op.classId, 'subject_id':op.subjectId,
                   'plans':plans, 'teachers':teachers, 'paired':paired}
        result = calculate('base-assignments', payload) if isolated() else build_assignments(**payload)
        if result.get('message'):
            raise ValueError(result['message'])
        work = result['state']

    projected = {**work,'baseLessons':work.get('rotationWeeks', {}).get(str(week), work['baseLessons'])}
    for op in (item for item in operations if isinstance(item, Unplace)):
        lesson = next((r for r in projected['baseLessons'] if r['id'] == op.lessonId), None)
        if lesson is None:
            raise ValueError('Урок для снятия больше не стоит в этой неделе.')
        placement(projected, {'lessonId':op.lessonId, 'remove':True}, lesson['day'], lesson['period'])

    requests = []
    for op in (item for item in operations if isinstance(item, (Move, Place))):
        body = op.model_dump()
        if isinstance(op, Move) and not any(l['id'] == op.lessonId for l in projected['baseLessons']):
            original = next((l for l in original_rows if l['id'] == op.lessonId), None)
            plans = [p for p in projected['plan'] if original and p['classIds'] == original['classIds']
                     and p['subjectId'] == original['subjectId']]
            if len(plans) == 1 and plans[0]['teacherIds'] != original['teacherIds']:
                body = {'planId':plans[0]['id'], 'roomIds':op.roomIds}
            else:
                raise ValueError('После перераспределения уточните, какой урок и какого учителя нужно поставить.')
        requests.append((body,op.day,op.period))

    if not requests:
        rows = [projected['baseLessons']]
    elif len(requests) == 1:
        rows = [entry['lessons'] for entry in move_options(projected,*requests[0],week)]
    else:
        arguments = {'state':projected, 'requests':requests, 'week':week}
        rows = calculate('base-multi-move',arguments) if isolated() else batch_rearrangements(**arguments)
        if isinstance(rows, dict):
            raise ValueError(rows['message'])
        if not rows:
            raise ValueError('Не удалось совместить все заданные места. Уточните время или кабинет одного из уроков.')
    return [_with_week(work, week, lessons) for lessons in rows]


def _review(before, after):
    ix = model.indexes(after)
    if before['plan'] == after['plan']:
        allocations = []
    else:
        keys = {(r['classIds'][0],r['subjectId']) for r in before['plan'] + after['plan'] if len(r['classIds']) == 1}
        allocations = []
        for cid, sid in sorted(keys):
            def assignment(state):
                return sorted((tuple(p['teacherIds']),p['hours']) for p in state['plan']
                              if p['classIds'] == [cid] and p['subjectId'] == sid)
            old, new = assignment(before), assignment(after)
            if old != new:
                def label(rows):
                    return ', '.join(' / '.join(ix['teachers'][tid]['name'] for tid in tids)+f' · {hours} ч'
                                     for tids, hours in rows) or 'Снято с плана'
                allocations.append({'name':f"{ix['classes'][cid]['name']} · {ix['subjects'][sid]['name']}",
                                    'before':label(old), 'after':label(new)})
    weeks = []
    for key, rows in (after.get('rotationWeeks') or {'1':after['baseLessons']}).items():
        old = before.get('rotationWeeks', {}).get(key, before['baseLessons'])
        changes = model.diff_lessons(old, rows)
        missing = model.plan_report({**after,'baseLessons':rows})['missing']
        if changes or allocations:
            weeks.append({'week':int(key), 'changes':changes, 'newGaps':new_gaps(old,rows),
                          'missing':sum(r['delta'] for r in missing)})
    return allocations, weeks


@router.post('/assistant')
def interpret(body: dict):
    server = context()
    current = server.store.read()
    revision = server.require_revision(body)
    if current['revision'] != revision:
        raise Conflict('Расписание изменилось. Повторите просьбу.')
    message = body.get('message')
    if not isinstance(message, str) or not message.strip() or len(message) > 4000:
        raise ValueError('Напишите просьбу длиной до 4000 символов.')
    draft = current['state'].get('annualDraft')
    before = draft['state'] if draft else clean_project(current['state'])
    week = integer(body.get('week', 1), 'Неделя цикла', minimum=1, maximum=4)
    week = week if before.get('rotationWeeks') else 1
    log = AssistantHistory(server.store)
    thread = log.get(body['threadId']) if body.get('threadId') else None
    if thread and any(r['response'] and r['response'].get('mode') != 'annual' for r in thread['turns']):
        raise ValueError('Откройте новый диалог для базового расписания.')
    day = thread['date'] if thread else server.school_today()
    thread_id, turn_id = log.start(body.get('threadId'),day,message)
    past = []
    for turn in (thread or {}).get('turns', [])[-4:]:
        past.append({'role':'user', 'content':turn['request']})
        if turn['response']:
            past.append({'role':'assistant', 'content':turn['response']['reply']})
    token = editing_week.set(week)
    try:
        selected = project(before, week)
        reply = _interpret(selected, week, message, past)
        result = {'reply':reply.reply, 'questions':reply.questions, 'mode':'annual', 'baseWeek':week,
                  'date':day, 'threadId':thread_id, 'turnId':turn_id, 'revision':revision, 'variants':[]}
        if reply.operations and not reply.questions:
            for candidate in _apply_operations(deepcopy(before), week, reply.operations):
                model.validate_state(candidate)
                allocations, weeks = _review(before,candidate)
                if allocations or any(row['changes'] for row in weeks):
                    ident = uuid4().hex
                    previews[ident] = {'revision':revision, 'state':candidate, 'turnId':turn_id, 'week':week}
                    result['variants'].append({'id':ident, 'assignments':allocations, 'weeks':weeks})
            if not result['variants']:
                result['reply'] = 'Эти назначения уже есть в базовом расписании.'
        log.finish(turn_id,response=result)
        return result
    except Exception as exc:
        log.finish(turn_id, error=str(exc) if isinstance(exc, ValueError) else 'Не удалось подготовить изменения.', status='error')
        raise
    finally:
        editing_week.reset(token)


@router.post('/assistant/apply')
def apply(body: dict):
    server = context()
    revision = server.require_revision(body)
    row = previews.get(body.get('previewId'))
    if not row or row['revision'] != revision:
        raise Conflict('Предложение устарело. Повторите просьбу.')
    log = AssistantHistory(server.store)
    token = editing_week.set(row['week'])
    try:
        saved = DraftStore(server.store).mutate(revision, 'Правки по просьбе AI-помощника',
                                               lambda _: deepcopy(row['state']), whole_cycle=True, create=True)
    finally:
        editing_week.reset(token)
    log.finish(row['turnId'], status='applied')
    return saved
