"""Dated changes to individual lessons. Never change the recurring cycle."""
from . import commitments
from .display_labels import individual_labels
from .model import absence_periods, gap_slots, indexes, lessons_for_day, parse_date, unavailable


def set_cancelled(state, day, learner_ids, cancel):
    rows = commitments.matching({**state,'absences':[]},day,include_cancelled=True)
    selected = [r for r in rows if r['kind']=='individual' and r.get('learnerId') in learner_ids]
    if {r['learnerId'] for r in selected} != learner_ids:
        raise ValueError('У выбранного ученика нет занятий на эту дату.')
    for row in selected:
        row['cancelled'] = cancel
    if not cancel:
        commitments.validate(state,_rows=rows)
        candidate = {**state,'externalDays':{**state.get('externalDays',{}),day:rows}}
        conflicts = commitments.conflicts(candidate,lessons_for_day(state,day),day)
        if conflicts:
            raise ValueError(conflicts[0]['message'])
        # A manual return supersedes the earlier instruction on this date.
        for key in ('assistantConditions','dayRequirements'):
            if day in state.get(key,{}):
                state[key][day] = [r for r in state[key][day] if not (
                    r['type']=='cancel_individual' and r['learnerId'] in learner_ids)]
    state.setdefault('externalDays',{})[day] = rows


def shifts_for_pins(state,day,actions):
    """Only free a specifically requested slot. Keep pupil, teacher and room."""
    pins = {a['lessonId']:a['period'] for a in actions if a['type']=='pin_lesson'}
    if not pins:return []
    from .ai_planner import prepared_state
    work = prepared_state(state,day,actions)
    fixed = {(t,pins[l['id']]) for l in work['days'][day] if l['id'] in pins for t in l['teacherIds']}
    if not fixed:return []
    rows = commitments.matching(work,day)
    # Absence-derived cancellations should be able to return if the absence
    # is later removed, without creating an external collision.
    reserved = commitments.matching({**work,'absences':[]},day)
    index = indexes(work)
    weekday = parse_date(day).weekday()
    pupils = {r['id']:r for r in state.get('individualLearners',[])}
    moved=[]
    for i, row in enumerate(rows):
        teacher,room,pupil = row['teacherId'],row.get('roomId'),row.get('learnerId')
        origin = row['first']
        if ((teacher,origin) not in fixed or row['kind']!='individual'
                or pupil not in pupils or row['last']!=origin):
            continue
        occupied = {p for r in [*reserved,*rows] if r['id']!=row['id'] and (r['teacherId']==teacher or
                    r.get('learnerId')==pupil or room and r.get('roomId')==room)
                    for p in range(r['first'],r['last']+1)}
        busy = {p for t,p in fixed if t==teacher} | occupied | set(absence_periods(work,teacher,day))
        others = [r['first'] for j,r in enumerate(rows) if i!=j and r.get('learnerId')==pupil]
        old_gaps = len(gap_slots(others+[origin]))
        choices=[]
        for period in range(1,min(7,len(work['school']['bells']))+1):
            if period in busy or unavailable(index['teachers'][teacher],weekday,period):continue
            if room and unavailable(index['rooms'][room],weekday,period):continue
            added = max(0,len(gap_slots(others+[period]))-old_gaps)
            if added and not pupils[pupil].get('allowGaps'):continue
            overlaps = [l for l in work['days'][day] if pins.get(l['id'],l['period'])==period
                        and (teacher in l['teacherIds'] or room and room in l['roomIds'])]
            if any(l.get('locked') and not l.get('assistantPinned') for l in overlaps):continue
            choices.append((added,len(overlaps),abs(period-origin),period))
        if not choices:continue
        gaps,_,_,period = min(choices)
        rows[i]={**row,'first':period,'last':period}
        moved.append({'id':row['id'],'from':origin,'to':period,'gaps':gaps})
    return moved


def shifted(state,day,moves):
    if not moves:return state
    rows=commitments.matching({**state,'absences':[]},day,include_cancelled=True)
    by_id={r['id']:r for r in rows if r['kind']=='individual' and not r['cancelled']}
    for move in moves:
        row=by_id.get(move['id'])
        if not row or row['first']!=move['from']:
            raise ValueError('Время индивидуального занятия изменилось. Повторите подбор.')
        row['first']=row['last']=move['to']
    commitments.validate(state,_rows=rows)
    return {**state,'externalDays':{**state.get('externalDays',{}),day:rows}}


def shift_labels(state,day,moves):
    labels=individual_labels(state)
    teachers={t['id']:t['name'] for t in state['teachers']}
    activities={r['id']:r for r in commitments.matching(state,day)}
    for move in moves:
        row=activities[move['id']]
        yield (f"{labels[row['learnerId']]} · {teachers[row['teacherId']]} · "
               f"{move['from']}-й → {move['to']}-й урок" +
               (f". Новых окон у ученика — {move['gaps']}" if move['gaps'] else ''))
