"""Slot conditions shared by daily proposals and independent acceptance."""


def reusable(rows):
    # Absence dates exist in the absence register. Gap allowance describes the
    # last selected proposal and must never relax a future calculation.
    return [row for row in rows if row['type'] not in ('teacher_absence','allow_class_gaps','place_lesson')]


def requirements_for(state,day):
    return reusable(state.get('dayRequirements',{}).get(day,state.get('assistantConditions',{}).get(day,[])))


def save_requirements(state,day,rows):
    from .search_policy import canonical_actions
    saved=canonical_actions(reusable(rows))
    values=state.setdefault('dayRequirements',{})
    if saved or reusable(state.get('assistantConditions',{}).get(day,[])):
        values[day]=saved
    else:
        values.pop(day,None)
    return saved


def action_scope(row):
    kind = row.get('type')
    if not isinstance(kind,str):return None
    if kind in ('pin_lesson','cancel_lesson'):
        return ('lesson_position',row['lessonId']) if isinstance(row.get('lessonId'),str) else None
    if kind=='consecutive_lessons':
        ids = row.get('lessonIds')
        return (kind,tuple(sorted(ids))) if isinstance(ids,list) and all(isinstance(value,str) for value in ids) else None
    if kind=='group_day':
        cid, group = row.get('classId'),row.get('groupIndex')
        return (kind,cid,group) if isinstance(cid,str) and type(group) is int else None
    if kind in ('room_unavailable','teacher_absence'):return None
    for field in ('classId','lessonId','teacherId','learnerId'):
        if isinstance(row.get(field),str):return kind,row[field]
    return None


def extend_requirements(state,day,actions):
    """A new value for the same lesson or class replaces its saved value."""
    from .search_policy import canonical_actions

    replaced={action_scope(row) for row in actions}-{None}
    removed={row['lessonId'] for row in actions if row['type']=='cancel_lesson'}
    sequences=lesson_references([row for row in actions if row['type']=='consecutive_lessons'])
    remaining=[row for row in requirements_for(state,day) if action_scope(row) not in replaced
               and not (row['type']=='consecutive_lessons' and (sequences|removed).intersection(row['lessonIds']))]
    combined=canonical_actions([*remaining,*actions])
    if len(reusable(combined))>64:
        raise ValueError('Можно сохранить до 64 условий на день. Удалите лишние в разделе «Условия дня».')
    return combined


def consecutive_lessons(rows):
    """Only a single class with the same teacher can form this sequence."""
    return bool(rows and all(row and len(row['classIds'])==len(row['teacherIds'])==1
                            and row['classIds']==rows[0]['classIds'] and row['teacherIds']==rows[0]['teacherIds']
                            and not any(flag in row for flag in ('groupIndex','classHour','joint','technologyJoint','splitFrom'))
                            for row in rows))


def lesson_references(rows):
    return {ident for row in rows for ident in (row['lessonIds'] if row['type']=='consecutive_lessons'
                                                else [row['lessonId']] if row['type'] in ('pin_lesson','replace_teacher') else [])}


def outgoing_lessons(state,day):
    return {row['lessonId'] for row in state.get('journal',()) if row.get('active')
            and row.get('date')==day and row.get('movedTo') and row.get('lessonId')}


def recover_requested_lessons(state,day,actions,current):
    """An explicit placement or replacement can bring back this day's lesson."""
    from .model import base_for_day

    available=lesson_references(actions)
    if not available:return []
    consumed={lesson.get('splitFrom',lesson['id']) for lesson in current}
    consumed.update(source['id'] for lesson in current for kind in ('joint','classHour')
                    for source in lesson.get(kind,{}).get('sources',[]))
    consumed.update(source['lessonId'] for lesson in current
                    for source in lesson.get('technologyJoint',{}).get('sourceRefs',[]))
    consumed.update(row['lessonId'] for row in actions if row['type']=='cancel_lesson')
    # Older versions could move an existing ID across dates. It must not be duplicated.
    consumed.update(outgoing_lessons(state,day))
    return [lesson for lesson in base_for_day(state,day) if lesson['id'] in available-consumed]


def release_old_pins(lessons,actions):
    pins={row['lessonId']:row['period'] for row in actions if row['type']=='pin_lesson'}
    for lesson in lessons:
        if lesson.get('assistantPinned') and pins.get(lesson.get('splitFrom',lesson['id']))!=lesson['period']:
            lesson['locked']=False
            lesson.pop('assistantPinned',None)


def teacher_window_allows(row,lesson,period):
    if lesson.get('classHour') or row['teacherId'] not in lesson['teacherIds']:return True
    assigned,selected=set(lesson['classIds']),set(row['classIds'])
    if row.get('cancelOtherClasses') and not assigned<=selected:return False
    return not (assigned & selected) or row['first']<=period<=row['last']


def problems(state,day,actions,after):
    from .model import student_groups,lessons_for_day
    errors=[];sources=None
    scheduled={lesson['id']:lesson for lesson in after}
    for row in actions:
        if row['type']=='replace_teacher' and not any(l['id']==row['lessonId'] and l['teacherIds']==[row['teacherId']] for l in after):
            errors.append('Не выполнена согласованная замена преподавателя.')
        if row['type']=='teacher_lesson_window' and any(not teacher_window_allows(row,l,l['period']) for l in after):
            errors.append('Не выполнено ограничение по классам или времени уроков учителя.')
        if row['type']=='consecutive_lessons':
            group=[scheduled.get(ident) for ident in row['lessonIds']]
            if not consecutive_lessons(group) or max(l['period'] for l in group)-min(l['period'] for l in group)!=len(group)-1:
                errors.append('Указанные уроки одного класса должны пройти подряд.')
        if row['type'] in ('class_day','group_day'):
            overridden={a['groupIndex'] for a in actions if a['type']=='group_day' and a['classId']==row['classId']}
            groups=[row['groupIndex']] if row['type']=='group_day' else [g for g in (0,1) if g not in overridden]
            for group in groups:
                periods=[l['period'] for l in after if row['classId'] in l['classIds'] and group in student_groups(l,row['classId'])]
                if not periods or min(periods)!=row['first'] or max(periods)>row['last']:
                    errors.append('Не выполнено время начала или окончания занятий класса.')
        if row['type'] in ('pin_lesson', 'place_lesson'):
            if sources is None:
                current=lessons_for_day(state,day)
                sources={l['id']:l for l in current+recover_requested_lessons(state,day,actions,current)}
            source=sources.get(row['lessonId'])
            parts=[l for l in after if l['id']==row['lessonId'] or l.get('splitFrom')==row['lessonId']]
            if source is None:errors.append('Закреплённый урок больше не найден. Снимите условия дня и задайте их заново.')
            elif not parts or any(l['period']!=row['period'] for l in parts) or {t for l in parts for t in l['teacherIds']}!=set(source['teacherIds']):
                errors.append('Не выполнено закрепление урока.')
            elif row['type']=='place_lesson' and row.get('roomIds') is not None:
                if len(parts)==1:
                    assigned=parts[0]['roomIds']
                else:
                    assigned=[r for t in source['teacherIds'] for l in parts if l['teacherIds']==[t] for r in l['roomIds']]
                if assigned!=row['roomIds']:
                    errors.append('Не выполнено назначение выбранного кабинета.')
        if row['type']=='cancel_lesson' and any(l['id']==row['lessonId'] or l.get('splitFrom')==row['lessonId'] for l in after):
            errors.append('Не выполнена отмена урока.')
    return list(dict.fromkeys(errors))
