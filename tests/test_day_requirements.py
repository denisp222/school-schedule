"""Dated requests survive a separate review and the regular repair entry point."""
from copy import deepcopy

from fastapi.testclient import TestClient

from app import ai_planner, server
from app.assistant_history import AssistantHistory
from app.day_conditions import requirements_for
from app.day_request import ground_reply
from app.model import absence_periods, lessons_for_day, normalize_state, validate_state
from app.store import Store


DAY = '2026-12-04'
ABSENCE = {'type':'teacher_absence','teacherId':'early','first':2,'last':8}
PIN = {'type':'pin_lesson','lessonId':'seventh-algebra','period':1}
PAIR = {'type':'consecutive_lessons','lessonIds':['pair-algebra','pair-geometry']}


def school():
    return normalize_state({
        'classes':[{'id':'fifth','name':'5ж'},{'id':'seventh','name':'7д'},{'id':'ninth','name':'9г'}],
        'teachers':[{'id':'early','name':'Кожемякина В.В.'},{'id':'pair','name':'Чертова Н.М.'},
                    {'id':'other','name':'Чертова А.П.'}],
        'rooms':[{'id':'home','name':'201'},{'id':'spare','name':'202'},{'id':'extra','name':'203'}],
        'subjects':[{'id':'algebra','name':'Алгебра'},{'id':'geom','name':'Геометрия'},
                    {'id':'math','name':'Математика'},{'id':'lit','name':'Литература'}],
        'baseLessons':[
            {'id':ident,'day':4,'period':period,'classIds':[cls],'teacherIds':[teacher],
             'subjectId':subject,'roomIds':[room]}
            for ident,period,cls,teacher,subject,room in [
                ('fifth-math',1,'fifth','early','math','home'),
                ('fifth-lit',2,'fifth','other','lit','extra'),
                ('seventh-algebra',2,'seventh','early','algebra','home'),
                ('pair-algebra',1,'ninth','pair','algebra','spare'),
                ('ninth-lit',3,'ninth','other','lit','spare'),
                ('pair-geometry',2,'ninth','pair','geom','spare'),
            ]],
    })


def decoded(state):
    request = [
        'Со второго урока не будет Кожемякиной. Ей нужно поставить первым уроком алгебру 7D класс.',
        'У Чертовой Н.М. уроки в 9г поставить подряд.',
    ]
    output = {'date':DAY,'reply':'Учту.', 'actions':[ABSENCE],
              'questions':[], 'unsupported':['Уроки 9г у Чертовой Н.М. подряд пока не поддерживаются.']}
    verified = ground_reply(output,state,DAY,request)
    return ai_planner.validate_interpretation(verified,state,DAY,'\n'.join(request))[0],request


def test_named_class_subject_and_teacher_resolve_all_its_lessons_on_the_date():
    state = school()
    original = next(row for row in state['baseLessons'] if row['id']=='seventh-algebra')
    state['baseLessons'].extend([
        {**original,'id':'second-algebra','period':3},
        {**original,'id':'different-day','day':2},
    ])
    other = next(row for row in state['teachers'] if row['id']=='other')
    other['subjectIds'].append('algebra')
    state['days'][DAY] = [row for row in lessons_for_day(state,DAY) if row['id']!='second-algebra']
    raw = {'date':DAY,'reply':'Уточните.','actions':[],'unsupported':[],
           'questions':['Разовая замена требует явной просьбы. Назовите уроки и преподавателя.']}
    request = 'Алгебру в 7д будет вести Чертова А.П.'
    grounded = ground_reply(raw,state,DAY,[request])
    parsed,_ = ai_planner.validate_interpretation(grounded,state,DAY,request)
    assert not parsed['questions']
    assert {r['lessonId']:r['teacherId'] for r in parsed['actions']} == {
        'seventh-algebra':'other','second-algebra':'other'}
    planned = ai_planner.prepared_state(state,DAY,parsed['actions'])
    assert {r['id'] for r in planned['days'][DAY] if r['teacherIds']==['other']} >= {
        'seventh-algebra','second-algebra'}
    assert next(r for r in planned['baseLessons'] if r['id']=='different-day')['teacherIds']==['early']


def post(client,path,data):
    result=client.post('/api'+path,json=data)
    assert result.status_code==200,result.text
    return result.json()


def test_grounding_recovers_pin_and_pair_and_checks_selected_day():
    state = school()
    # Keep one different lesson at period 2; the requested lessons must move.
    by_id={row['id']:row for row in state['baseLessons']}
    by_id['ninth-lit']['period']=2
    by_id['ninth-lit']['roomIds']=['extra']
    by_id['fifth-lit']['period']=3
    by_id['pair-geometry']['period']=3
    draft,_=decoded(state)
    assert PIN in draft['actions'] and PAIR in draft['actions']
    assert not draft['unsupported'] and not draft['questions']
    results=ai_planner.variants(state,DAY,draft['actions'])
    assert results
    for result in results:
        rows={row['id']:row for row in result['after']}
        assert rows['seventh-algebra']['period']==1
        assert 'fifth-math' not in rows
        assert abs(rows['pair-algebra']['period'] - rows['pair-geometry']['period'])==1
        assert result['stats']['classGapsAfter']==0
        assert not result.get('unfulfilled')
    state['baseLessons'].remove(by_id['pair-geometry'])
    other_day,_=decoded(state)
    assert not any(row['type']=='consecutive_lessons' for row in other_day['actions'])
    assert any('есть только Алгебра' in text for text in other_day['questions'])


def test_main_repair_uses_saved_chat_conditions_recovers_cancelled_lesson_and_ignores_removed_absence(tmp_path,monkeypatch):
    state=school()
    state['days'][DAY]=[row for row in lessons_for_day(state,DAY) if row['id']!='seventh-algebra']
    state['days']['2026-12-11']=lessons_for_day(state,'2026-12-11')
    old_mirror={'type':'teacher_absence','teacherId':'other','first':1,'last':8}
    state['assistantConditions']={DAY:[old_mirror]}
    store=Store(tmp_path/'requirements.sqlite3',lambda:state)
    monkeypatch.setattr(server,'store',store)
    client=TestClient(server.app)
    history=AssistantHistory(store)
    draft,request=decoded(state)
    thread,turn=history.start(None,DAY,'\n'.join(request))
    history.finish(turn,response=draft)
    revision=store.read()['revision']
    saved=post(client,'/assistant/save-conditions',{'revision':revision,'threadId':thread,'turnId':turn})
    assert saved['day']['lessons']==state['days'][DAY]
    assert PIN in saved['day']['requirements'] and PAIR in saved['day']['requirements']
    assert absence_periods(saved['state'],'early',DAY)==set(range(2,9))
    assert not absence_periods(saved['state'],'other',DAY)

    calculation=post(client,'/repair',{'revision':saved['revision'],'date':DAY})
    assert calculation['variants']
    result=post(client,'/repair/apply',{'revision':saved['revision'],'date':DAY,
                                       'previewId':calculation['variants'][0]['previewId']})
    lessons={row['id']:row for row in result['day']['lessons']}
    assert lessons['seventh-algebra']['period']==1
    assert lessons['fifth-lit']['teacherIds']==['other']
    assert lessons['ninth-lit']['teacherIds']==['other']
    assert result['day']['stats']['gaps']==0
    assert PAIR in requirements_for(result['state'],DAY)
    assert not any(row['type']=='teacher_absence' for row in result['state']['assistantConditions'][DAY])

    cleared=post(client,f'/day/{DAY}/requirements',{'revision':result['revision'],'requirements':[]})
    assert cleared['day']['lessons']==result['day']['lessons']
    assert not cleared['day']['requirements']
    assert absence_periods(cleared['state'],'early',DAY)==set(range(2,9))
    rerun=post(client,'/repair',{'revision':cleared['revision'],'date':DAY})
    applied=post(client,'/repair/apply',{'revision':cleared['revision'],'date':DAY,
                                        'previewId':rerun['variants'][0]['previewId']})
    assert not next(row for row in applied['day']['lessons'] if row['id']=='seventh-algebra')['locked']


def test_fallback_keeps_the_feasible_pin_when_an_unrelated_arrival_is_impossible():
    state=school()
    for row in state['baseLessons']:
        if row['classIds']==['ninth']:
            row['locked']=True
    wish={'type':'class_day','classId':'ninth','first':4,'last':7}
    result=ai_planner.variants(state,DAY,[ABSENCE,PIN,wish])[0]
    assert next(row for row in result['after'] if row['id']=='seventh-algebra')['period']==1
    assert result['unfulfilled'] and all('9г' in row for row in result['unfulfilled'])
    validate_state(ai_planner.commit(deepcopy(state),DAY,result['actions'],result))
