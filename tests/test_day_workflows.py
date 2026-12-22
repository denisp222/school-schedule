"""Independent regression scenarios for daily planning, room edits and saved variants."""
from copy import deepcopy

import pytest
from fastapi.testclient import TestClient

from app import ai_planner, server
from app.assistant_history import AssistantHistory
from app.model import absence_periods, check_slots, lessons_for_day, normalize_state, validate_state
from app.store import Store


DAY='2026-11-23'


def school():
    return normalize_state({
        'teachers':[{'id':ident,'name':f'Учитель {ident}','subjectIds':['math']} for ident in ('a','b','free')],
        'rooms':[{'id':'r1','name':'101','teacherId':'a'}, {'id':'r2','name':'305','teacherId':'b'},
                 {'id':'r3','name':'313'}, {'id':'r4','name':'312'}, {'id':'hall','name':'Актовый зал'}],
        'classes':[{'id':ident,'name':name} for ident,name in [('a','8а'),('b','5б')]],
        'subjects':[{'id':'math','name':'Математика'}],
        'baseLessons':[{'id':f'{c}-{p}','day':0,'period':p,'classIds':[c],'subjectId':'math',
                        'teacherIds':[c],'roomIds':[room]} for c,room in (('a','r1'),('b','r2')) for p in (1,2,3)],
    })


@pytest.fixture
def desk(tmp_path,monkeypatch):
    store=Store(tmp_path/'schedule-test.sqlite3',school)
    monkeypatch.setattr(server,'store',store)
    return TestClient(server.app),store


def post(client, path, payload):
    reply=client.post('/api'+path,json=payload)
    assert reply.status_code==200, reply.text
    return reply.json()


def recorded_plan(store,teacher='a'):
    account=AssistantHistory(store)
    thread,turn=account.start(None,DAY,'Учитель отсутствует весь день.')
    account.finish(turn,response={'date':DAY,'reply':'Условия поняты.','questions':[],'unsupported':[],
                                  'actions':[{'type':'teacher_absence','teacherId':teacher,'first':1,'last':8}]})
    return {'threadId':thread,'turnId':turn}


DAY_WINDOW='2026-11-25'


def window_school():
    state=school()
    state['teachers'][0]['name']='Альфова Т.Т.'
    state['classes'].append({'id':'ninth','name':'9б'})
    state['individualLearners']=[
        {'id':'pupil-1','name':'Тестовый Ученик','classId':'ninth','allowGaps':True},
        {'id':'pupil-2','name':'Примерный Ученик','classId':'a','allowGaps':True},
    ]
    state['baseLessons']=[
        {'id':f'fifth-{period}','day':2,'period':period,'classIds':['b'],'subjectId':'math',
         'teacherIds':['a' if period>4 else 'b'],'roomIds':['r1' if period>4 else 'r2']}
        for period in range(1,7)]
    state['baseLessons'] += [
        {'id':f'ninth-{period}','day':2,'period':period,'classIds':['ninth'],'subjectId':'math',
         'teacherIds':['a' if period==3 else 'free'],'roomIds':['r1' if period==3 else 'r3']}
        for period in range(1,4)]
    state['externalActivities']=[
        {'id':ident,'kind':'individual','label':'Индивидуальное занятие','learnerId':pupil,
         'subjectId':'math','teacherId':teacher,'roomId':room,'weekday':2,'first':period,'last':period,
         'allowEighth':period==8}
        for ident,pupil,teacher,room,period in [('early','pupil-1','a','r1',1),
                                               ('late','pupil-1','free','r3',8),
                                               ('other','pupil-2','a','r1',2)]
    ]
    return normalize_state(state)


def test_mixed_dialogue_can_cancel_individuals_limit_teacher_and_export_all_outputs(tmp_path,monkeypatch):
    from app import assistant_api
    from app.commitments import matching
    store=Store(tmp_path/'schedule-test.sqlite3',window_school)
    monkeypatch.setattr(server,'store',store)
    client=TestClient(server.app)
    note='Отдельный вопрос о другом дне.'
    fake_key='sk-or-v1-'+'testing'*8

    class Model:
        def status(self):
            return {'paidEnabled':True,'provider':'deepseek','model':'deepseek-chat'}

        def interpret(self,messages,**options):
            context=messages[0]['content']
            assert 'Тестовый Ученик' not in context
            assert 'pupil-1' in context and 'инд 9б' in context
            return {'date':DAY_WINDOW,'reply':'Проверьте условия. '+fake_key,'actions':[
                {'type':'cancel_lesson','lessonId':'ninth-1'},
                {'type':'unknown_action'},
            ],'questions':[],'unsupported':['Отмена индивидуальных занятий 9б недоступна.',note]}, 'model'

    monkeypatch.setattr(assistant_api,'connection',lambda:Model())
    result=post(client,'/assistant/interpret',{'revision':1,'date':DAY_WINDOW,
        'message':'Не будет индивидуальника 9б. Альфовой поставить с 1 по 4 уроки только 5 классы, остальные ей снять.'})
    assert {r['type'] for r in result['actions']}=={'cancel_individual','teacher_lesson_window'}
    assert result['unsupported']==[note] and result['questions']
    assert not result['draftId'] and result['partialDraftId']
    assert client.post('/api/assistant/preview',json={'revision':1,'draftId':result['partialDraftId']}).status_code==422

    recorded={k:result[k] for k in ('threadId','turnId')}
    monkeypatch.setattr(assistant_api,'connection',lambda:pytest.fail('Подбор по истории выполняется локально'))
    preview=post(client,'/assistant/replay',{'revision':1,**recorded,'confirmedOnly':True})
    option=preview['variants'][0]
    assert store.read()['revision']==1
    assert note in option['unfulfilled']
    assert option['stats']['externalCancelled']==2
    assert {r['id'] for r in option['day']['externalChanges']}=={'early','late'}
    assert {r['id'] for r in option['day']['externalActivities'] if r['cancelled']}=={'early','late'}
    assert 'ninth-1' in {r['id'] for r in option['after']}
    taught=[r for r in option['after'] if 'a' in r['teacherIds']]
    assert len(taught)==2 and all(r['classIds']==['b'] and r['period']<=4 for r in taught)

    saved=post(client,'/assistant/apply',{'revision':1,'previewId':option['previewId']})
    assert {r['id'] for r in matching(saved['state'],DAY_WINDOW)}=={'other'}
    assert {r['id'] for r in matching(saved['state'],'2026-12-02')}=={'early','late','other'}
    assert any(r['id']=='ninth-3' for r in lessons_for_day(saved['state'],'2026-12-02'))
    export=client.get('/api/assistant/conversations-export')
    assert export.status_code==200 and 'attachment' in export.headers['content-disposition']
    turn=export.json()['conversations'][0]['turns'][0]
    assert turn['status']=='applied' and turn['response']['unsupported']==[note]
    assert {'actions','labels','questions','events'}<=turn['response'].keys()
    assert [r['kind'] for r in turn['response']['events']]==['preview','applied']
    assert fake_key not in export.text


def test_individual_aliases_require_disambiguation_and_teacher_scope_can_be_corrected():
    from app.day_request import ground_reply
    state=window_school()
    state['individualLearners'].append({'id':'pupil-3','name':'Другой Ученик','classId':'ninth'})
    raw={'date':DAY_WINDOW,'reply':'','questions':[],'unsupported':[],'actions':[
        {'type':'cancel_individual','learnerId':'pupil-1'},
        {'type':'teacher_lesson_window','teacherId':'a','classIds':['b'],'first':1,'last':4},
    ]}
    old='Альфовой поставить с 1 по 4 уроки только 5 классы.'
    corrected='Снять только девятые классы у Альфовой. Альфова уходит после четвёртого урока.'
    actual=ground_reply(raw,state,DAY_WINDOW,[old,corrected,'Отменить все уроки у индивидуальника 9б.'])
    assert 'инд1 9б, инд2 9б' in actual['questions'][0]
    assert actual['actions']==[{'type':'cancel_lesson','lessonId':'ninth-3'},
                               {'type':'teacher_lesson_window','teacherId':'a','classIds':['b'],'first':1,'last':4,'cancelOtherClasses':False},
                               {'type':'teacher_absence','teacherId':'a','first':5,'last':8}]
    resolved=ground_reply(raw,state,DAY_WINDOW,[old,corrected,'Не будет инд2 9б.'])
    assert {'type':'cancel_individual','learnerId':'pupil-3'} in resolved['actions']
    assert not any(r.get('learnerId')=='pupil-1' for r in resolved['actions'])


def local_school():
    state=window_school()
    state['individualLearners'][0]['name']='Леснова'
    state['individualLearners'][1]['name']='Речной'
    return state


@pytest.fixture
def offline(tmp_path,monkeypatch):
    from app import assistant_api
    store=Store(tmp_path/'day.sqlite3',local_school)
    monkeypatch.setattr(server,'store',store)
    class Offline:
        def status(self):return {'provider':'deepseek','model':'test','paidEnabled':False}
        def interpret(self,*args,**kwargs):pytest.fail('Достаточно локального расписания')
    monkeypatch.setattr(assistant_api,'connection',Offline)
    return TestClient(server.app),store


def test_surnames_without_keyword_follow_up_and_replay(offline):
    from app.commitments import matching
    client,store=offline
    base={'revision':1,'date':DAY_WINDOW}
    first=post(client,'/assistant/interpret',{**base,'message':'Отменить уроки в 5б с 5 по 7.'})
    assert first['draftId'] and not first['questions']
    body={**base,'threadId':first['threadId'],'message':'Отменить уроки на весь день у Лесновой и Речного.'}
    for _ in range(2):
        response=post(client,'/assistant/interpret',body)
        assert not response['questions'] and not response['unsupported']
        assert {a.get('lessonId') or a.get('learnerId') for a in response['actions']}=={
            'fifth-5','fifth-6','pupil-1','pupil-2'}
    option=post(client,'/assistant/replay',{**base,'threadId':first['threadId'],
        'turnId':response['turnId']})['variants'][0]
    assert option['stats']['externalCancelled']==3 and option['stats']['requestedCancelled']==2
    assert len(matching(store.read()['state'],DAY_WINDOW))==3
    result=post(client,'/assistant/apply',{'revision':1,'previewId':option['previewId']})
    assert not matching(result['state'],DAY_WINDOW)
    assert len(matching(result['state'],'2026-12-02'))==3
    assert all(l['classIds']!=['b'] or l['period']<5 for l in result['day']['lessons'])


def test_class_range_overrides_bad_model_ids_and_retains_other_requirements():
    from app.day_request import ground_reply
    state=local_school()
    absent={'type':'teacher_absence','teacherId':'free','first':1,'last':2}
    raw={'date':DAY_WINDOW,'reply':'','questions':['Отменить все уроки 5б или отдельные предметы?',
        'Какой кабинет выбрать?'],'unsupported':[],'actions':[absent]+[
            {'type':'cancel_lesson','lessonId':ident} for ident in ('fifth-1','ninth-1','fifth-5')]}
    grounded=ground_reply(raw,state,DAY_WINDOW,['Отменить уроки в 5 б с 5 по 7.'])
    assert grounded['questions']==['Какой кабинет выбрать?']
    assert absent in grounded['actions']
    assert {a['lessonId'] for a in grounded['actions'] if a['type']=='cancel_lesson'}=={'fifth-5','fifth-6'}
    both=ground_reply(raw,state,DAY_WINDOW,['Снять занятия на весь день у 5б и 9 б классов.','5б уроки оставить'])
    assert {a['lessonId'] for a in both['actions'] if a['type']=='cancel_lesson'}=={'ninth-1','ninth-2','ninth-3'}


@pytest.mark.parametrize('message',[
    'Не отменять уроки Лесновой.', 'Отменить третий урок у Лесновой.',
    'Можно ли отменить все уроки у Лесновой?', 'Отменить 5б с 6 по 3.',
    'Отменить математику у 5б.', 'Если Лесновой не будет, снять уроки.',
    'Отменить все уроки у Лесновой и Неизвестного.',
    'Отменить уроки в 5б кроме математики.', 'Отменить уроки у Лесновой на 2–3 уроках.',
])
def test_no_implicit_whole_day_cancellation(message):
    from app.day_cancellations import resolve
    assert not resolve(local_school(),DAY_WINDOW,[message]).actions()


def test_date_and_group_words_do_not_widen_a_cancellation():
    from app.day_cancellations import resolve
    state=local_school()
    def targets(text):return resolve(state,DAY_WINDOW,[text]).actions()
    assert len(targets('Отменить уроки 9 б на 25 ноября.'))==3
    assert len(targets('Отменить уроки в 9б на 25.11.2026.'))==3
    assert len(targets('Отменить все индивидуальные занятия.'))==2
    assert not targets('Отменить уроки 9б на 25 ноября 2027.')
    assert not targets('Отменить уроки 9б на 26.11.2026.')
    assert not targets('Отменить уроки у всех индивидуальников 5я.')
    assert not targets('Отменить все уроки у 9б и 5я.')


def test_offline_confirmation_keeps_list_and_does_not_apply(offline):
    client,store=offline
    base={'revision':1,'date':DAY_WINDOW}
    first=post(client,'/assistant/interpret',{**base,'message':'Отменить уроки у Лесновой.'})
    reply=post(client,'/assistant/interpret',{**base,'threadId':first['threadId'],'message':'Всё верно!'})
    assert first['actions']==reply['actions']==[{'type':'cancel_individual','learnerId':'pupil-1'}]
    assert not reply['questions'] and store.read()['revision']==1


def test_recheck_an_unresolved_old_turn_without_model_or_mutation(offline):
    client,store=offline
    log=AssistantHistory(store)
    thread,turn=log.start(None,DAY_WINDOW,'Отменить уроки на весь день у Лесновой и Речного.')
    old='Для отмены индивидуальных занятий укажите ученика и подтвердите отмену всех его занятий на эту дату.'
    log.finish(turn,{'date':DAY_WINDOW,'reply':'Уточните ученика.','questions':[old],'unsupported':[],'actions':[]})
    payload={'threadId':thread,'turnId':turn,'revision':1}
    reviewed=post(client,'/assistant/recheck',payload)
    assert not reviewed['questions'] and len(reviewed['labels'])==2
    assert {row['learnerId'] for row in reviewed['actions']}=={'pupil-1','pupil-2'}
    assert log.get(thread)['turns'][0]['response']['questions']==[old]
    assert client.post('/api/assistant/recheck',json={**payload,'revision':0}).status_code==409
    option=post(client,'/assistant/replay',payload)['variants'][0]
    assert option['stats']['externalCancelled']==3 and store.read()['revision']==1


def test_edited_conditions_override_original_request_in_replay_and_followup(offline):
    client,store=offline
    revision={'revision':1,'date':DAY_WINDOW}
    original=post(client,'/assistant/interpret',{**revision,'message':'Отменить уроки у Лесновой.'})
    address={'threadId':original['threadId'],'turnId':original['turnId'],'revision':1}
    edited=post(client,'/assistant/edit-conditions',{**address,'actions':[
        {'type':'cancel_individual','learnerId':'pupil-2'},
        {'type':'pin_lesson','lessonId':'ninth-1','period':1},
    ]})
    assert edited['mode']=='manual' and edited['turnId']!=original['turnId']
    assert len(edited['actions'])==2
    assert store.read()['revision']==1
    assert client.post('/api/assistant/edit-conditions',json={**address,'actions':[]}).status_code==409
    edited_address={**address,'turnId':edited['turnId']}
    reopened=post(client,'/assistant/recheck',edited_address)
    assert reopened['actions']==edited['actions']
    additional=post(client,'/assistant/interpret',{**revision,'threadId':edited['threadId'],
        'message':'Отменить математику 5б с 5 по 6 урок.'})
    assert not additional['questions']
    assert [a['learnerId'] for a in additional['actions'] if a['type']=='cancel_individual']==['pupil-2']
    assert {a['lessonId'] for a in additional['actions'] if a['type']=='cancel_lesson'}=={'fifth-5','fifth-6'}
    option=post(client,'/assistant/replay',{**address,'turnId':additional['turnId']})['variants'][0]
    saved=post(client,'/assistant/apply',{'revision':1,'previewId':option['previewId']})
    assert {l.get('learnerId') for l in saved['day']['externalActivities'] if l['cancelled']}=={'pupil-2'}


def test_manual_form_can_resolve_a_question_without_changing_school_data(offline):
    client,store=offline
    log=AssistantHistory(store)
    thread,turn=log.start(None,DAY_WINDOW,'Поставить математику позже.')
    questions=['Какой урок поставить?', 'В какой кабинет?']
    log.finish(turn,{'date':DAY_WINDOW,'reply':'Уточните занятие.','questions':questions,'unsupported':[],'actions':[]})
    address={'threadId':thread,'turnId':turn,'revision':1}
    pin={'type':'pin_lesson','lessonId':'fifth-1','period':3}
    invalid=client.post('/api/assistant/edit-conditions',json={**address,'actions':[{**pin,'lessonId':'unknown'}]})
    assert invalid.status_code==422
    assert len(log.get(thread)['turns'])==1 and store.read()['revision']==1
    response=post(client,'/assistant/edit-conditions',{**address,'actions':[pin],'questions':questions[1:]})
    assert response['questions']==questions[1:]
    assert response['actions']==[pin]
    assert log.get(thread)['turns'][0]['response']['questions']==questions
    assert store.read()['revision']==1


def test_explicit_mixed_commands_need_no_provider(offline):
    client,_=offline
    result=post(client,'/assistant/interpret',{'revision':1,'date':DAY_WINDOW,
        'message':'Альфова отсутствует на втором уроке. 9б ко второму уроку. Отменить математику 5б с 5 по 6 урок.'})
    assert not result['questions'] and not result['unsupported']
    assert {'type':'teacher_absence','teacherId':'a','first':2,'last':2} in result['actions']
    assert {'type':'class_day','classId':'ninth','first':2,'last':7} in result['actions']
    assert {a['lessonId'] for a in result['actions'] if a['type']=='cancel_lesson'}=={'fifth-5','fifth-6'}


def test_redundant_questions_are_removed_without_hiding_unresolved_items():
    from app.day_request import ground_reply
    raw={'date':DAY_WINDOW,'reply':'Уточните время.','actions':[],
         'questions':['Альфова весь день или только на части уроков?','К какому уроку приходит 9б?',
                      'В какой кабинет?','В какой кабинет?'],'unsupported':[]}
    grounded=ground_reply(raw,local_school(),DAY_WINDOW,[
        'Альфова отсутствует на втором уроке. 9б ко второму уроку.'])
    assert grounded['questions']==['В какой кабинет?']


def test_ordered_pins_grade_scope_and_distinct_subjects():
    from app.day_request import lesson_requests, _subject_mentions
    state=school()
    state['classes'][1]['name']='8б'
    state['subjects'].extend({'id':ident,'name':name} for ident,name in [
        ('chem','Химия'),('elective','Химия в задачах'),('literature','Литература'),
        ('native','Родная литература'),('prob','Вероятность и статистика')])
    assert _subject_mentions(state,'родную литературу')=={'native'}
    assert _subject_mentions(state,'вероятнось')=={'prob'}
    assert _subject_mentions(state,'математику и химию')=={'math','chem'}
    for row in state['baseLessons']:
        if row['period']==1 or row['id']=='b-3':row['subjectId']='chem'
    def slots(*texts):
        return {r['lessonId']:r['period'] for r in lesson_requests(state,DAY,texts)[0]}
    assert slots('Учитель b не будет 1 и 2 уроки.','8б и 8а химию переставить на 6 и 7 уроки.')=={'b-1':6,'a-1':7}
    assert not slots('8б и 8а математику и химию переставить на 6 и 7 уроки.')
    state['baseLessons']=[row for row in state['baseLessons'] if row['id']!='b-3']
    assert slots('6-м уроком поставить в 8-х классах химию.')=={'a-1':6,'b-1':6}
    from app.day_request import ground_reply
    state['classes'].append({'id':'c','name':'8в'})
    state['baseLessons'].append({**state['baseLessons'][0],'id':'c-1','classIds':['c']})
    raw={'date':DAY,'reply':'','questions':['Какой предмет поставить в восьмых классах на 6-м уроке?'],
         'actions':[],'unsupported':[]}
    messages=['6-м уроком поставить в 8-х классах химию.']
    all_classes=ground_reply(raw,state,DAY,messages)
    assert not all_classes['questions'] and len(all_classes['actions'])==3
    subset=ground_reply(all_classes,state,DAY,messages+['Химию закрепить на 6-м уроке 8а и 8в.'])
    assert {a['lessonId'] for a in subset['actions']}=={'a-1','c-1'}


def test_learner_identifiers_and_names_are_masked_in_message_and_history():
    import json
    state=local_school()
    state['individualLearners'][0]['id']='named-learner'
    for row in state['externalActivities']:
        if row.get('learnerId')=='pupil-1':row['learnerId']='named-learner'
    history=[{'role':'assistant','content':'{"learnerId":"named-learner"}'}]
    text='Отменить уроки у Лесновой и Речного. Переставить другие занятия.'
    prompt=json.dumps(ai_planner.messages_for(state,DAY_WINDOW,text,history,full_context=True),ensure_ascii=False)
    assert 'Леснов' not in prompt and 'Речного' not in prompt and 'named-learner' not in prompt
    assert 'инд 9б' in prompt


def test_bulk_cancel_and_return_do_not_touch_base_or_other_pupils(offline):
    from app.commitments import matching
    client,store=offline
    route='/extras/individual-day'
    body={'date':DAY_WINDOW,'revision':1,'learnerIds':['pupil-1'],'cancelled':True}
    assert client.post('/api'+route,json={**body,'learnerIds':['pupil-1','gone']}).status_code==422
    before=store.read()['state']
    result=post(client,route,body)
    assert {r['id'] for r in matching(result['state'],DAY_WINDOW)}=={'other'}
    assert result['state']['externalActivities']==before['externalActivities']
    assert lessons_for_day(result['state'],DAY_WINDOW)==lessons_for_day(before,DAY_WINDOW)
    returned=post(client,route,{**body,'revision':result['revision'],'cancelled':False})
    assert len(matching(returned['state'],DAY_WINDOW))==3


def test_pin_with_individual_shift_is_opt_in_atomic_and_dated(offline):
    from app.commitments import matching
    client,store=offline
    history=AssistantHistory(store)
    thread,turn=history.start(None,DAY_WINDOW,'Урок 9б перенести на первый.')
    history.finish(turn,{'date':DAY_WINDOW,'reply':'','questions':[],'unsupported':[],
        'actions':[{'type':'pin_lesson','lessonId':'ninth-3','period':1}]})
    data={'threadId':thread,'turnId':turn,'revision':1}
    fixed=post(client,'/assistant/replay',data)['variants'][0]
    assert not fixed['day']['externalChanges'] and fixed['unfulfilled']
    assert 'индивидуальное занятие' in fixed['unfulfilled'][0]
    result=post(client,'/assistant/replay',{**data,'allowIndividualMoves':True})['variants'][0]
    change=result['day']['externalChanges'][0]
    assert change['before']['first']==1 and change['after']['first']!=1
    assert change['before']['teacherId']==change['after']['teacherId']
    assert any('→' in label for label in result['warnings'])
    assert not result['unfulfilled']
    assert matching(store.read()['state'],DAY_WINDOW,1)
    saved=post(client,'/assistant/apply',{'revision':1,'previewId':result['previewId']})
    assert not matching(saved['state'],DAY_WINDOW,1)
    assert matching(saved['state'],'2026-12-02',1)
    validate_state(saved['state'])


def test_explains_selected_and_compares_saved_variants_without_changing_schedule(desk,monkeypatch):
    from app import assistant_api
    client,store=desk
    recorded=recorded_plan(store)
    option=post(client,'/assistant/replay',{'revision':1,**recorded})['variants'][0]
    prompts=[]

    class Model:
        def status(self):return {'configured':True}

        def interpret(self,messages,**kwargs):
            prompts.append(messages)
            assert 'условия' in messages[0]['content'] or 'проверенными фактами' in messages[0]['content']
            assert 'teacher_absence' in messages[0]['content']
            assert '"moved":' in messages[0]['content'] and 'proven' in messages[0]['content']
            return {'reply':'Вариант сохраняет занятия доступных преподавателей.'},'testing'

    monkeypatch.setattr(assistant_api,'connection',lambda:Model())
    explained=post(client,'/assistant/explain',{'revision':1,'previewId':option['previewId']})
    assert explained['model']=='testing' and explained['program']['insight']
    compare=post(client,'/assistant/interpret',{'revision':1,'date':DAY,'threadId':recorded['threadId'],
                                                'message':'Сравни варианты и объясни перестановки.'})
    assert compare['draftId'] is None and compare['actions']==[] and compare['reply']==explained['reply']
    assert len(prompts)==2 and store.read()['revision']==1
    exported=client.get('/api/assistant/conversations-export').json()['conversations'][0]
    assert all(turn['response']['program']['insight'] for turn in exported['turns'][1:])


def test_substitution_is_qualified_explicit_and_only_on_the_selected_date(desk):
    client,store=desk
    request={'date':DAY,'revision':1,'lessonId':'a-1','teacherId':'free','allLessons':True}
    route='/api/assistant/substitution-preview'
    assert client.post(route,json=request).status_code==422
    assert client.post(route,json={**request,'teacherId':'missing','approveSubstitutions':True}).status_code==422
    option=post(client,'/assistant/substitution-preview',{**request,'approveSubstitutions':True})['variants'][0]
    assert option['stats']['substitutions']==3 and option['stats']['moved']==0
    assert store.read()['revision']==1
    saved=post(client,'/assistant/apply',{'revision':1,'previewId':option['previewId']})
    assert all(l['teacherIds']==['free'] for l in saved['day']['lessons'] if l['id'].startswith('a-'))
    state=saved['state']
    assert all(l['teacherIds']==['a'] for l in lessons_for_day(state,'2026-11-30') if l['id'].startswith('a-'))
    assert state['plan']==school()['plan']
    assert all(row['type']=='replace_teacher' for row in state['assistantConditions'][DAY])
    repaired=post(client,'/repair',{'revision':2,'date':DAY})['variants'][0]
    assert all(l['teacherIds']==['free'] for l in repaired['after'] if l['id'].startswith('a-'))


def test_assistant_substitution_does_not_follow_from_absence_or_preview_without_consent(desk,monkeypatch):
    from app import assistant_api
    client,store=desk
    substitution={'type':'replace_teacher','lessonId':'a-1','originalTeacherId':'a','teacherId':'free'}

    class Model:
        def status(self):return {'configured':True,'paidEnabled':False,'provider':'deepseek','model':'test'}

        def interpret(self,*args,**kwargs):
            return {'date':DAY,'reply':'Разовая замена','actions':[substitution],'questions':[],'unsupported':[]},'test'

    monkeypatch.setattr(assistant_api,'connection',lambda:Model())
    body={'revision':1,'date':DAY,'message':'Что у нас на понедельник?'}
    assert client.post('/api/assistant/interpret',json=body).status_code==422
    draft=post(client,'/assistant/interpret',{**body,'message':'Пусть свободный преподаватель проведёт 8а вместо исходного.'})
    replay={key:draft[key] for key in ('threadId','turnId')}
    for path,selection in [('/preview',{'draftId':draft['draftId']}),('/replay',replay)]:
        assert client.post('/api/assistant'+path,json={'revision':1,**selection}).status_code==422
    result=post(client,'/assistant/replay',{'revision':1,**replay,'approveSubstitutions':True})
    assert result['variants'][0]['stats']['substitutions']==1 and store.read()['revision']==1


def test_substitute_cannot_cover_more_than_daily_limit(tmp_path,monkeypatch):
    state=school()
    next(t for t in state['teachers'] if t['id']=='free')['maxDaily']=2
    store=Store(tmp_path/'test.sqlite3',lambda:state)
    monkeypatch.setattr(server,'store',store)
    client=TestClient(server.app)
    request={'revision':1,'date':DAY,'lessonId':'a-1','teacherId':'free','allLessons':True,'approveSubstitutions':True}
    result=post(client,'/assistant/substitution-preview',request)
    assert not result['variants'] and 'не помещается' in result['message']
    assert store.read()['revision']==1


def test_grounded_day_questions_work_without_model_and_do_not_invent_another_date(desk,monkeypatch):
    from types import SimpleNamespace
    from app import assistant_api
    client,store=desk
    monkeypatch.setattr(assistant_api,'connection',lambda:SimpleNamespace(status=lambda:{'configured':False}))
    inspected=post(client,'/assistant/interpret',{'revision':1,'date':DAY,'message':'Какие уроки у 5б?'})
    assert inspected['program']['insight'] and '1-й урок · 5б · Математика' in inspected['reply']
    wrong_day=post(client,'/assistant/interpret',{'revision':1,'date':DAY,'message':'Какие уроки у 5б 25.11?'})
    assert 'Выберите нужную дату' in wrong_day['reply'] and 'Математика' not in wrong_day['reply']
    assert store.read()['revision']==1


def test_repeats_a_saved_conversation_without_a_model_and_checks_the_revision(desk,monkeypatch):
    from app import assistant_api
    client,store=desk
    recorded=recorded_plan(store)
    monkeypatch.setattr(assistant_api,'connection',lambda:pytest.fail('Replay must be entirely local'))
    response=post(client,'/assistant/replay',{'revision':1,**recorded})
    option=response['variants'][0]
    assert not any('a' in r['teacherIds'] for r in option['day']['lessons'])
    assert store.read()['revision']==1
    saved=post(client,'/assistant/apply',{'revision':1,'previewId':option['previewId']})
    assert saved['revision']==2
    opened=client.get('/api/assistant/conversations/'+recorded['threadId']).json()
    assert opened['turns'][-1]['status']=='applied'
    repeated=post(client,'/assistant/replay',{'revision':2,**recorded})
    assert repeated['variants'][0]['status']=='unchanged'
    assert client.post('/api/assistant/replay',json={'revision':1,**recorded}).status_code==409


def test_occupied_room_preview_lists_the_chain_and_only_applies_the_selected_result(desk):
    client,store=desk
    change={'revision':1,'date':DAY,'lessonId':'a-2','roomIds':['r2'],'period':2}
    options=post(client,'/lesson/placement-preview',change)['variants']
    assert 2<=len(options)<=3
    assert not store.read()['state']['days']
    for option in options:
        rows={l['id']:l for l in option['day']['lessons']}
        assert rows['a-2']['period']==2 and rows['a-2']['roomIds']==['r2']
        assert rows['b-2']['teacherIds']==['b'] and rows['b-2']['classIds']==['b']
        assert rows['b-2']['roomIds']!=['hall'] and not option['cancelled']
        assert {'a-2','b-2'} <= {c['id'] for c in option['changes']}
        assert not check_slots(list(rows.values()))
    choice=options[1]
    saved=post(client,'/assistant/apply',{'revision':1,'previewId':choice['previewId']})
    assert saved['day']['lessons']==choice['day']['lessons']
    assert not any(r['type']=='place_lesson' for r in saved['state']['assistantConditions'][DAY])


def test_ordinary_room_and_teacher_usual_room_are_preferred():
    from app.room_policy import improve_assignments
    state=school()
    before=lessons_for_day(state,DAY)
    after=deepcopy(before)
    own=next(l for l in after if l['id']=='b-1')
    own['roomIds']=['hall']
    improve_assignments(state,DAY,before,after)
    assert own['roomIds']==['r2']
    own['roomIds']=['hall']
    room=next(r for r in state['rooms'] if r['id']=='r2')
    room['unavailable']=[[0,1]]
    improve_assignments(state,DAY,before,after)
    assert own['roomIds'] in (['r3'],['r4'])
    own['roomIds']=['hall']
    improve_assignments(state,DAY,before,after,protected={'b-1'})
    assert own['roomIds']==['hall']


def test_much_worse_alternatives_are_not_presented():
    scores=[{'after':[],'stats':{'moved':n,'classGapsAfter':0,'lostHours':3,'youngerLate':0}} for n in (71,19,82,21,23)]
    assert [r['stats']['moved'] for r in ai_planner.comparable(scores)]==[19,21,23]


@pytest.mark.parametrize('worker_interrupted',[False,True])
def test_reserve_keeps_feasible_lessons_and_explains_an_impossible_arrival(monkeypatch,worker_interrupted):
    from app.solver_process import DaySolverUnavailable
    from app import repair_constraints
    state=school()
    for lesson in state['baseLessons']:
        lesson['locked']=True
    request=[{'type':'class_day','classId':'a','first':4,'last':7},
             {'type':'teacher_absence','teacherId':'b','first':2,'last':2}]
    if worker_interrupted:
        def unavailable(*args,**kwargs):
            raise DaySolverUnavailable()
        monkeypatch.setattr(repair_constraints,'solve_day',unavailable)
    options=ai_planner.variants(state,DAY,request)
    assert options
    result=options[0]
    assert any('8а' in text for text in result['unfulfilled'])
    assert 'b-2' not in {l['id'] for l in result['after']}
    assert {'a-1','a-2','a-3','b-1','b-3'}=={l['id'] for l in result['after']}
    assert not ai_planner.condition_problems(state,DAY,result['actions'],result)
    saved=validate_state(ai_planner.commit(deepcopy(state),DAY,result['actions'],result))
    assert saved['dayNotices'][DAY] and saved['baseLessons']==state['baseLessons']


def test_store_a_backup_variant_and_switch_without_changing_other_dates(desk):
    client,store=desk
    store.mutate(1,'Existing absence',lambda s:s['absences'].append(
        {'id':'range','teacherId':'free','start':'2026-11-20','end':'2026-11-24','first':2,'last':3,'reason':'Плановое'}))
    prefix=f'/day/{DAY}/versions'
    first=post(client,prefix+'/save',{'revision':2,'title':'Обычный день'})
    anchor=first['versions'][0]['id']
    request=recorded_plan(store)
    choices=post(client,'/assistant/replay',{'revision':3,**request})['variants']
    substitute=choices[0]
    stored=post(client,prefix+'/save',{'revision':3,'title':'План на случай отсутствия','previewId':substitute['previewId']})
    reserve=stored['versions'][0]['id']
    assert stored['versions'][1]['active'] and not stored['versions'][0]['active']
    assert len(stored['day']['lessons'])==6 and not absence_periods(stored['state'],'a',DAY)
    preview=post(client,prefix+'/preview',{'revision':4,'id':reserve})['variants'][0]
    assert preview['stats']['cancelled']==3 and store.read()['revision']==4
    saved=post(client,prefix+'/apply',{'revision':4,'id':reserve})
    assert absence_periods(saved['state'],'a',DAY)==set(range(1,9))
    restored=post(client,prefix+'/apply',{'revision':5,'id':anchor})
    assert not absence_periods(restored['state'],'a',DAY)
    for date in ('2026-11-20',DAY,'2026-11-24'):
        assert absence_periods(restored['state'],'free',date)=={2,3}
    assert restored['state']['baseLessons']==school()['baseLessons']
    assert len(restored['state']['dayVariants'][DAY])==2
    validate_state(deepcopy(restored['state']))


def test_yesterdays_class_hour_must_not_block_todays_schedule():
    from app.class_hours import create,ensure_subject
    state=school()
    state['classes'][0]['homeroomTeacherId']='a'
    state['teachers'][0]['homeroomRoomId']='r1'
    state['baseLessons'].append({**state['baseLessons'][0],'id':'tuesday-a','day':1})
    ensure_subject(state)
    event=create(state,DAY,'a','a-1',None,1)
    state['dayBases'][DAY]=lessons_for_day(state,DAY)
    state['days'][DAY]=[l for l in lessons_for_day(state,DAY) if l['id']!='a-1']+[event]
    tomorrow='2026-11-24'
    options=ai_planner.variants(state,tomorrow,[{'type':'teacher_absence','teacherId':'a','first':1,'last':8}])
    assert options and not options[0]['after']
    assert not options[0].get('unfulfilled')
    assert ai_planner.commit(deepcopy(state),tomorrow,options[0]['actions'],options[0])['days'][DAY]==state['days'][DAY]
