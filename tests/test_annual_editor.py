"""Permanent teacher allocations and manual placements use a single dated editor."""

from copy import deepcopy

from fastapi.testclient import TestClient

from app import model, server
from app.store import Store


START = '2026-12-07'


def school():
    teachers = [{'id': tid, 'name': name, 'subjectIds': ['algebra', 'reading']} for tid, name in [
        ('old', 'Схемова О.О.'), ('first', 'Учитель А.А.'), ('second', 'Учитель Б.Б.'), ('reader', 'Учитель В.В.')]]
    lessons = [
        {'id': f'{sid}-{day}', 'day': day, 'period': period, 'classIds': ['fifth'], 'subjectId': sid,
         'teacherIds': [tid], 'roomIds': ['room'], 'planId': 'old-plan' if sid=='algebra' else 'reading-plan'}
        for day in range(4) for period, sid, tid in [(1, 'reading', 'reader'), (2, 'algebra', 'old')]
    ]
    return model.normalize_state({
        'school': {'rotation': {'length':4,'anchor':'2026-11-23'}, 'start':'2026-09-01'},
        'classes': [{'id':'fifth','name':'5а'}],
        'teachers': teachers,
        'subjects': [{'id':'algebra','name':'Алгебра'}, {'id':'reading','name':'Чтение'}],
        'rooms': [{'id':'room','name':'201'}, {'id':'other','name':'202'}],
        'baseLessons': lessons,
        'rotationWeeks': {str(i): deepcopy(lessons) for i in range(1,5)},
        'plan': [{'id': pid, 'subjectId': sid, 'teacherIds': [tid], 'classIds': ['fifth'],
                  'roomIds': ['room'], 'hours': 4}
                 for pid, sid, tid in [('old-plan','algebra','old'),('reading-plan','reading','reader')]],
        'externalActivities': [
            {'id': f'external-{day}', 'kind': 'primary', 'label': '3а', 'teacherId': 'first',
             'weekday': day, 'first': 2, 'last': 2, 'roomId': 'other', 'cycleWeeks': [2]}
            for day in (0, 1, 2)
        ],
    })


def client_for(tmp_path, monkeypatch, state):
    store = Store(tmp_path/'editor.sqlite3', lambda: state)
    monkeypatch.setattr(server, 'store', store)
    return TestClient(server.app), store


def post(client, route, body, week=1):
    response=client.post('/api/annual/'+route,json=body,headers={'X-Schedule-Cycle-Week':str(week)})
    assert response.status_code==200,response.text
    return response.json()


def assignments(revision):
    return {'revision':revision, 'classId':'fifth','subjectId':'algebra','assignments':[
        {'teacherId':'first','hours':1}, {'teacherId':'second','hours':1},
        {'newTeacher':{'name':'Новая У.У.','weeklyTarget':3},'hours':2}]}


def test_three_teachers_keep_times_in_all_weeks_and_publish_on_requested_date(tmp_path, monkeypatch):
    state=school()
    before=deepcopy(state)
    client,store=client_for(tmp_path,monkeypatch,state)
    started=post(client,'start',{'revision':1},week=3)
    proposal=post(client,'assignments/preview',assignments(started['revision']),week=3)
    assert all(week['retained']==4 and not week['missing'] for week in proposal['weeks'])
    new=proposal['newTeachers'][0]
    assert new['subjectIds']==['algebra']
    assert store.read()['revision']==started['revision']
    assert all(t['id']!=new['id'] for t in store.read()['state']['teachers'])
    updated=post(client,'assignments/apply',{'revision':proposal['revision'],'previewId':proposal['previewId']},week=3)
    for week, lessons in updated['state']['rotationWeeks'].items():
        mapped={row['id']:row for row in lessons}
        assert [row for row in lessons if row['subjectId']=='reading']==[row for row in before['baseLessons'] if row['subjectId']=='reading']
        assert {tuple(row['teacherIds']) for row in lessons if row['subjectId']=='algebra'}=={('first',),('second',),(new['id'],)}
        if week=='2':
            assert mapped['algebra-3']['teacherIds']==['first']
        assert [(mapped[f'algebra-{day}']['day'],mapped[f'algebra-{day}']['period']) for day in range(4)]==[(d,2) for d in range(4)]
    assert store.read()['state']['baseLessons']==before['baseLessons']
    review=client.get('/api/annual/review').json()
    assert len(review['weeks'])==4 and not review['issues']
    published=post(client,'publish',{'revision':updated['revision'],'start':START,'keepDays':True})
    assert model.lessons_for_day(published['state'],'2026-12-03')==model.lessons_for_day(before,'2026-12-03')
    assert next(l for l in model.lessons_for_day(published['state'],START) if l['subjectId']=='algebra')['teacherIds']!=['old']
    assert 'annualDraft' not in published['state']


def test_pending_work_can_be_placed_at_verified_free_time_and_undone(tmp_path,monkeypatch):
    state=school()
    state['teachers'][1]['unavailable']=[[day,2] for day in range(4)]
    client,store=client_for(tmp_path,monkeypatch,state)
    start=post(client,'start',{'revision':1},week=2)
    preview=post(client,'assignments/preview',assignments(start['revision']),week=2)
    assert all(week['missing']==[{'teacherId':'first','hours':1}] for week in preview['weeks'])
    applied=post(client,'assignments/apply',{'revision':preview['revision'],'previewId':preview['previewId']},week=2)
    plan=next(row for row in applied['state']['plan'] if row['subjectId']=='algebra' and row['teacherIds']==['first'])
    choices=client.get('/api/annual/slots',params={'planId':plan['id']},headers={'X-Schedule-Cycle-Week':'2'}).json()
    assert choices['slots'] and all(s['period']!=2 or s['day']==4 for s in choices['slots'])
    conflict=client.post('/api/annual/move',json={'revision':applied['revision'],'planId':plan['id'],'targetDate':START,'period':1})
    assert conflict.status_code==422
    assert store.read()['revision']==applied['revision']
    slot=choices['slots'][0]
    moved=post(client,'move',{'revision':applied['revision'],'planId':plan['id'],'targetDate':f'2026-12-{7+slot["day"]:02d}',
                              'period':slot['period'],'roomIds':slot['roomIds']},week=2)
    assert any(r['planId']==plan['id'] for r in moved['state']['baseLessons'])
    assert not any(r['planId']==plan['id'] for r in moved['state']['rotationWeeks']['1'])
    restored=post(client,'history',{'revision':moved['revision'],'direction':'undo'},week=2)
    assert restored['state']['baseLessons']==applied['state']['baseLessons']


def test_allocation_checks_hours_and_rejects_an_outdated_preview(tmp_path,monkeypatch):
    client,store=client_for(tmp_path,monkeypatch,school())
    start=post(client,'start',{'revision':1})
    bad=assignments(start['revision'])
    bad['assignments'][0]['hours']=2
    response=client.post('/api/annual/assignments/preview',json=bad)
    assert response.status_code==422 and 'общего числа' in response.json()['detail']
    proposal=post(client,'assignments/preview',assignments(start['revision']))
    after=post(client,'move',{'revision':start['revision'],'lessonId':'algebra-0',
                              'targetDate':START,'period':2,'locked':True})
    assert client.post('/api/annual/assignments/apply',json={'revision':after['revision'],'previewId':proposal['previewId']}).status_code==409
    assert len(store.read()['state']['annualDraft']['state']['teachers'])==4


def test_review_checks_unplanned_lessons_in_other_weeks(tmp_path,monkeypatch):
    state=school()
    changed=state['rotationWeeks']['4'][1]
    changed['teacherIds']=['second']
    client,_=client_for(tmp_path,monkeypatch,state)
    started=post(client,'start',{'revision':1})
    result=client.get('/api/annual/review').json()
    assert any(row['code']=='unplanned' and row['cycleWeek']==4 for row in result['issues'])
    attempt=client.post('/api/annual/publish',json={'revision':started['revision'],'start':START,
                                                  'keepDays':True,'acceptIncomplete':True})
    assert attempt.status_code==422


def test_moving_a_double_lesson_moves_both_hours_in_the_selected_week(tmp_path,monkeypatch):
    state=school()
    state['plan'][0]['doubleLessons']=True
    for lessons in [state['baseLessons'],*state['rotationWeeks'].values()]:
        for lesson in lessons:
            if lesson['subjectId']=='algebra':
                lesson['period']=2+lesson['day']%2
                lesson['day']-=lesson['day']%2
    client,_=client_for(tmp_path,monkeypatch,state)
    started=post(client,'start',{'revision':1},week=4)
    changed=post(client,'move',{'revision':started['revision'],'lessonId':'algebra-0',
                                'targetDate':'2026-12-11','period':2},week=4)
    rows={r['id']:(r['day'],r['period']) for r in changed['state']['baseLessons']}
    assert rows['algebra-0']==(4,2) and rows['algebra-1']==(4,3)
    assert changed['state']['rotationWeeks']['1']==state['rotationWeeks']['1']


def test_cycle_wide_move_is_atomic_if_a_room_is_occupied_in_one_week(tmp_path,monkeypatch):
    state=school()
    state['externalActivities'].append({'id':'occupied-room','kind':'primary','label':'3а','teacherId':'first',
                                        'roomId':'room','weekday':4,'first':2,'last':2,'cycleWeeks':[2]})
    client,store=client_for(tmp_path,monkeypatch,state)
    started=post(client,'start',{'revision':1},week=3)
    body={'revision':started['revision'],'lessonId':'algebra-0','targetDate':'2026-12-11','period':2,'allWeeks':True}
    bad=client.post('/api/annual/move',json=body,headers={'X-Schedule-Cycle-Week':'3'})
    assert bad.status_code==422 and 'Неделя 2' in bad.json()['detail']
    assert store.read()['revision']==started['revision']
    assert store.read()['state']['annualDraft']['state']['rotationWeeks']==state['rotationWeeks']
    moved=post(client,'move',{**body,'period':3},week=3)
    for rows in moved['state']['rotationWeeks'].values():
        lesson=next(l for l in rows if l['id']=='algebra-0')
        assert (lesson['day'],lesson['period'])==(4,3)
    assert store.read()['state']['baseLessons']==state['baseLessons']


def test_plan_can_allocate_and_place_hours_above_old_weekly_target(tmp_path, monkeypatch):
    state = school()
    state['teachers'][1]['weeklyTarget'] = 1
    client, store = client_for(tmp_path, monkeypatch, state)
    draft = post(client, 'start', {'revision':1}, week=2)
    proposal = post(client, 'assignments/preview', {
        'revision':draft['revision'], 'classId':'fifth', 'subjectId':'algebra',
        'assignments':[{'teacherId':'first','hours':4}],
    }, week=2)
    changed = post(client, 'assignments/apply', {
        'revision':draft['revision'], 'previewId':proposal['previewId'],
    }, week=2)
    plan = proposal['assignments'][0]['id']
    available = client.get('/api/annual/slots', params={'planId':plan},
                           headers={'X-Schedule-Cycle-Week':'2'}).json()['slots']
    assert available
    slot = available[0]
    edited = post(client, 'move', {
        'revision':changed['revision'], 'planId':plan, 'targetDate':f'2026-12-{7+slot["day"]:02d}',
        'period':slot['period'], 'roomIds':slot['roomIds'], 'withOptions':True,
    }, week=2)
    rows = (edited.get('state') or post(client,'move/apply',{
        'revision':changed['revision'],'previewId':edited['variants'][0]['id']},week=2)['state'])['baseLessons']
    assert sum(row['teacherIds']==['first'] for row in rows) == 2
    assert next(t for t in store.read()['state']['teachers'] if t['id']=='first')['weeklyTarget'] == 1


def test_occupied_base_slot_previews_rearrangements_and_applies_only_selected_week(tmp_path, monkeypatch):
    state = school()
    client, store = client_for(tmp_path, monkeypatch, state)
    draft = post(client, 'start', {'revision':1}, week=4)
    result = post(client, 'move', {
        'revision':draft['revision'], 'lessonId':'algebra-2', 'targetDate':'2026-12-09',
        'period':1, 'withOptions':True,
    }, week=4)
    assert 1 <= len(result['variants']) <= 3
    assert result['variants'][0]['weeks'][0]['newGaps'] == 0
    assert store.read()['revision'] == draft['revision']
    selected = result['variants'][0]
    saved = post(client, 'move/apply', {'revision':draft['revision'],'previewId':selected['id']}, week=4)
    projected = saved['state']['baseLessons']
    assert next(row for row in projected if row['id']=='algebra-2')['period']==1
    assert next(row for row in projected if row['id']=='reading-2')['period']==2
    assert len(projected)==len(state['baseLessons'])
    assert saved['state']['rotationWeeks']['1']==state['rotationWeeks']['1']
    assert store.read()['state']['baseLessons']==state['baseLessons']


def test_base_assistant_reviews_teacher_changes_and_stages_only_on_confirmation(tmp_path, monkeypatch):
    state = school()
    client, store = client_for(tmp_path, monkeypatch, state)
    interpreted = post(client, 'assistant', {
        'revision':1, 'week':4, 'message':'Алгебру в 5а будет вести Учитель Б.Б.',
    })
    assert interpreted['mode']=='annual' and interpreted['baseWeek']==4
    assert not interpreted['questions']
    assert len(interpreted['variants'][0]['weeks'])==4
    assert not store.read()['state'].get('annualDraft')
    saved = post(client, 'assistant/apply', {
        'revision':1, 'previewId':interpreted['variants'][0]['id'],
    })
    assert all(l['teacherIds']==['second'] for l in saved['state']['baseLessons'] if l['subjectId']=='algebra')
    project = store.read()['state']
    assert project['baseLessons']==state['baseLessons']
    assert 'annualDraft' in project
    history = client.get('/api/assistant/conversations/'+interpreted['threadId']).json()
    assert history['turns'][0]['status']=='applied'
    assert history['turns'][0]['response']['mode']=='annual'


def test_base_assistant_preserves_all_requested_places_in_a_combined_edit(tmp_path, monkeypatch):
    from app import annual_assistant
    proposal = annual_assistant.Reply(reply='Переставим два урока.',questions=[],operations=[
        annual_assistant.Move(type='move',lessonId='algebra-2',day=2,period=1),
        annual_assistant.Move(type='move',lessonId='reading-2',day=2,period=2),
    ])
    monkeypatch.setattr(annual_assistant,'_interpret',lambda *_:proposal)
    client,store = client_for(tmp_path,monkeypatch,school())
    reviewed = post(client,'assistant',{'revision':1,'week':4,'message':'Поменять два урока местами.'})
    variant = reviewed['variants'][0]
    saved = post(client,'assistant/apply',{'revision':1,'previewId':variant['id']})
    rows = {r['id']:r for r in saved['state']['baseLessons']}
    assert rows['algebra-2']['period']==1 and rows['reading-2']['period']==2
    assert store.read()['state']['rotationWeeks']['4']!=saved['state']['rotationWeeks']['4']
