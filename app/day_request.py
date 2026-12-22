"""Resolve explicit parts of a daily request against the current timetable."""
import re
from copy import deepcopy

from .joint_lessons import sources_for
from .model import lessons_for_day, parse_date
from .rules import is_rov, surname_stem

_ROV = re.compile(r'разговор\w*\s+о\s+важн|\bров\b')
_PE = re.compile(r'\bфиз\s*-?\s*(?:ическ\w*\s+культур\w*|культур\w*|р(?:а|у|ы|ой)?)(?!\w)')
_JOINT = re.compile(r'совмест|вместе|объедин|общ\w*\s+урок')
_CANCEL = re.compile(r'\b(?:снять|сними|снима\w*|сняти\w*|отмен\w*|убра\w*|убер\w*|пропуст\w*|не\s+став\w*)\b')
_ORDINALS = ('перв', 'втор', 'трет', 'четверт', 'пят', 'шест', 'седьм', 'восьм')
_NUMBER = r'[1-8](?:\s*-?\s*(?:[йм]|му|го|ом|ым))?'
_LESSON_NUMBER = _NUMBER+'|'+'|'.join(stem+r'\w*' for stem in _ORDINALS)
_PERIOD = re.compile(r'(?<!\w)(' + _LESSON_NUMBER + r')\s+урок\w*')
_RANGE = re.compile(r'(?<!\w)(' + _LESSON_NUMBER + r')\s*([-–—]|\bи\b|\bпо\b)\s*(' + _LESSON_NUMBER + r')(?!\w)')
_FLEXIBLE = re.compile(r'позже|не\s+(?:только\s+|обязательно\s+)?перв\w*|на\s+люб\w*\s+урок')
_INDIVIDUAL = re.compile(r'\b(?:индивидуальн\w*|инд[1-9]?(?=\s|\.|$))')
_GRADE = re.compile(r'\b(1[01]|[1-9])(?:\s*-\s?(?:х|е|ых|й))?\s+класс\w*|\b(пят\w*|шест\w*|седьм\w*|восьм\w*|девят\w*|десят\w*)\s+класс\w*')
_AFTER = re.compile(r'\bпосле\s+(' + _LESSON_NUMBER + r')\s+урок\w*')
_SEQUENCE = re.compile(r'\bподряд\b|\bдруг\s+за\s+друг\w*\b|\bбез\s+перерыва\b')
_PLACE = re.compile(r'\b(?:постав\w*|перенес\w*|перенест\w*|перестав\w*|сдвин\w*|закреп\w*|провес\w*|провед\w*)\b')
_ARRIVAL = re.compile(r'\b(?:ко?\s+(' + _LESSON_NUMBER + r')\s+урок\w*|(?:начать|начина\w*|со?\s+)'
                      r'\s*(' + _LESSON_NUMBER + r')\s+урок\w*)')
_COUNT = {'два':2,'две':2,'три':3,'четыре':4}
_NEGATE_SEQUENCE = re.compile(r'\b(?:убрат\w*|убер\w*|сня\w*|отмен\w*|не\s+(?:став\w*|надо|нужно))\b')
TEACHING = re.compile(r'\b(?:будет\s+вест[иь]|будет\s+проводить|ведет|поведет|проведет|возьмет)\b')


def _normalize(text):
    return text.lower().replace('ё', 'е')


def mentioned_entities(state, request_text):
    def normalized(value):
        return ' '.join(re.findall(r'\w+', _normalize(value)))

    text = normalized(request_text)

    def mentioned(value):
        return bool(value and re.search(r'(?<!\w)'+re.escape(value)+r'(?!\w)', text))

    def class_mentioned(name):
        value = normalized(name)
        match = re.fullmatch(r'(\d+)\s*([а-яa-z])', value)
        if not match:return mentioned(value)
        grade, letter = match.groups()
        latin = {'а':'a','в':'b','г':'g','д':'d','е':'e','к':'k','м':'m','н':'h','о':'o','р':'p','с':'c','т':'t','у':'y','х':'x'}
        letters = letter+latin.get(letter, letter)
        return bool(re.search(r'(?<!\w)'+grade+r'\s*['+re.escape(letters)+r'](?!\w)', text))

    def room_mentioned(name):
        value = normalized(name)
        return (mentioned(value) or value=='актовый зал'
                and bool(re.search(r'\bактов\w*\s+зал\w*\b', text)))

    exact = set()
    for row in state['teachers']:
        parts=normalized(row['name']).split()
        initials=' '.join(part[0] for part in parts[1:])
        if mentioned(' '.join(parts)) or (len(parts)>=3 and re.search(
                r'(?<!\w)'+re.escape(surname_stem(parts[0]))+r'[а-я]*\s+'+r'\s*'.join(initials.split())+r'(?!\w)',text)):
            exact.add(row['id'])
    surnames = {}
    for row in state['teachers']:
        surnames.setdefault(normalized(row['name']).split()[0], []).append(row['id'])
    teachers = set(exact)
    for surname, ids in surnames.items():
        if exact.intersection(ids):continue
        stem = surname_stem(surname)
        if len(stem)>=3 and re.search(r'(?<!\w)'+re.escape(stem)+r'[а-я]*(?!\w)', text):
            teachers.update(ids)
    return {'classes':{r['id'] for r in state['classes'] if class_mentioned(r['name'])},
            'teachers':teachers,
            'subjects':{r['id'] for r in state['subjects'] if mentioned(normalized(r['name']))},
            'rooms':{r['id'] for r in state['rooms'] if room_mentioned(r['name'])}}


def _clauses(text):
    # A full stop after the second initial can also end a sentence.
    text = re.sub(r'(\b[А-ЯЁ]\.\s*[А-ЯЁ])\.(?=\s+[А-ЯЁ])',r'\1;',text)
    divider = (r'[\n;!?]+|(?<!\b[а-яa-z])\.(?=\s|$)|,\s*(?:а\s+)?(?=(?:снять\b|отмен\w*|убра\w*|'
               r'не\s+будет\b|\d+\s*[а-яa-z]\s+(?:физ|разговор|ко?\s|со?\s)))')
    return [part.strip() for part in re.split(divider, _normalize(text)) if part.strip()]


def _lesson_number(word):
    if word[0].isdigit():return int(word[0])
    return next(i for i, stem in enumerate(_ORDINALS, 1) if word.startswith(stem))


def _periods(text):
    return {_lesson_number(word) for word in _PERIOD.findall(text)}


def specified_sequence_times(state,messages,scopes):
    times={}
    if not scopes:return times
    for message in messages:
        for clause in _clauses(message):
            periods=_periods(clause)
            for match in _RANGE.finditer(clause):
                if match[2]=='и' and re.match(r'\s+урок',clause[match.end():]):
                    periods.update((_lesson_number(match[1]),_lesson_number(match[3])))
            if not periods:continue
            refs=mentioned_entities(state,clause)
            for class_id,teacher_id in scopes:
                if class_id in refs['classes'] and (not refs['teachers'] or teacher_id in refs['teachers']):
                    times.setdefault((class_id,teacher_id),set()).update(periods)
    return times


def _subject_mentions(state,clause):
    names={row['id']:re.findall(r'[а-я]+',_normalize(row['name'])) for row in state['subjects']}
    words=' '.join(re.findall(r'\w+',clause))
    mentions=set()
    for row in state['subjects']:
        abbreviation=' '.join(re.findall(r'\w+',_normalize(row.get('short') or '')))
        if len(abbreviation.replace(' ',''))>=3 and re.search(r'(?<!\w)'+re.escape(abbreviation)+r'(?!\w)',words):
            mentions.add(row['id'])
    for second in ('литератур','язык'):
        full_name=rf'\bродн\w*\s+{second}\w*'
        if re.search(full_name,clause):
            mentions.update(ident for ident,words in names.items() if len(words)>1 and words[0].startswith('родн')
                            and words[1].startswith(second))
            clause=re.sub(full_name,' ',clause)
    clause=re.sub(r'\bвероятнос[ьи]?\b','вероятность',clause)
    if re.search(r'\bхими[яюи]\b',clause) and not re.search(r'задач|упражнен',clause):
        mentions.update(ident for ident,words in names.items() if words==['химия'])
        clause=re.sub(r'\bхими[яюи]\b',' ',clause)
    stems={ident:re.sub(r'(?:ый|ий|ая|ой|[аеёиоуыьэюя])$','',words[0]) for ident,words in names.items() if words}
    for ident,stem in stems.items():
        if len(stem)<4 or not re.search(r'\b'+stem+r'[а-я]*\b',clause):continue
        if sum(other==stem for other in stems.values())==1 or all(word in clause for word in names[ident][1:]):
            mentions.add(ident)
    return mentions


def teaching_scopes(state, message):
    """Resolve class, subject and new teacher when all three are named."""
    for segment in _clauses(message):
        pieces = re.split(r',\s+|\s+а\s+', segment)
        for clause in pieces:
            if not TEACHING.search(clause) or re.search(r'\b(?:не\s+(?:будет|ведет|поведет|проведет|возьмет)|или)\b', clause):
                continue
            if _JOINT.search(clause) or _INDIVIDUAL.search(clause):
                continue
            references = mentioned_entities(state, clause)
            classes, teachers = references['classes'], references['teachers']
            subjects = _subject_mentions(state, clause) or references['subjects']
            if len(classes) == len(subjects) == len(teachers) == 1:
                yield next(iter(classes)), next(iter(subjects)), next(iter(teachers)), _periods(clause)


def _teacher_replacements(state, day, lessons, messages):
    from .day_conditions import recover_requested_lessons, requirements_for
    from .model import base_for_day
    from .substitutions import validate

    scopes = []
    actions = {}
    questions = []
    classes = {row['id']: row['name'] for row in state['classes']}
    subjects = {row['id']: row['name'] for row in state['subjects']}
    teachers = {row['id']: row['name'] for row in state['teachers']}
    for message in messages:
        for cid, sid, tid, periods in teaching_scopes(state, message):
            scopes.append((cid, sid, tid, periods))
    if not scopes:
        return actions, questions, set()
    references = [{'type':'replace_teacher','lessonId':l['id']} for l in base_for_day(state,day)
                  if any(l['classIds']==[cid] and l['subjectId']==sid and (not periods or l['period'] in periods)
                         for cid,sid,_,periods in scopes)]
    cancellations = [row for row in requirements_for(state,day) if row['type']=='cancel_lesson']
    available = lessons + recover_requested_lessons(state,day,references+cancellations,lessons)
    missing = {}
    for cid, sid, tid, periods in scopes:
        matching = [l for l in available if l['classIds'] == [cid] and l['subjectId'] == sid
                    and (not periods or l['period'] in periods)]
        if not matching:
            missing[cid,tid] = f"{classes[cid]} · {subjects[sid]}: в выбранный день нет подходящих уроков."
        else:
            missing.pop((cid,tid),None)
        for lesson in matching:
            ident = lesson['id']
            actions[ident] = None
            if lesson['teacherIds'] == [tid]:
                continue
            action = {'type':'replace_teacher', 'lessonId':ident,
                      'originalTeacherId':lesson['teacherIds'][0], 'teacherId':tid}
            try:
                validate(state, lesson, action)
            except ValueError as exc:
                question = f"{classes[cid]} · {subjects[sid]} · {teachers[tid].rstrip('.')}. {exc}"
                if 'не указан в справочнике' in str(exc):
                    question+=' Проверьте предметы в карточке учителя.'
                if question not in questions:
                    questions.append(question)
                continue
            actions[ident] = action
    return actions, [*questions,*missing.values()], {(cid,sid) for cid,sid,_,_ in scopes}


def lesson_requests(state,day,messages,*,retired_pins=None):
    """Resolve exact lesson pins and consecutive lessons from the local day."""
    from .day_conditions import consecutive_lessons,recover_requested_lessons
    from .model import base_for_day

    current=lessons_for_day(state,day)
    recoverable=[]
    if day in state.get('days',{}):
        recoverable=recover_requested_lessons(state,day,[{'type':'pin_lesson','lessonId':l['id']}
                          for l in base_for_day(state,day)],current)
    teacher_names={row['id']:row['name'] for row in state['teachers']}
    class_names={row['id']:row['name'] for row in state['classes']}
    subject_names={row['id']:row['name'] for row in state['subjects']}
    pins,sequences,questions={},{},{}
    grade_requests={}
    for message in messages:
        previous_teacher=None
        for clause in _clauses(message):
            refs=mentioned_entities(state,clause)
            for lesson,period in _ordered_pins(state,current,clause,refs,day,messages):
                pins[lesson['id']]={'type':'pin_lesson','lessonId':lesson['id'],'period':period}
            parallel=_parallel_pins(state,current,clause,refs)
            if parallel:
                # A subsequent explicit list can narrow an entire grade.
                sid=parallel[0][0]['subjectId']
                period=parallel[0][1]
                group={lesson['id'] for lesson,_ in parallel}
                key=(sid,period)
                if not refs['classes']:
                    grade_requests[key]=group
                elif group < grade_requests.get(key,set()) and not re.search(r'\b(?:также|еще|тоже)\b',clause):
                    for ident in grade_requests.pop(key)-group:
                        if pins.get(ident,{}).get('period')==period:
                            pins.pop(ident)
                            if retired_pins is not None:retired_pins.add((ident,period))
            for lesson,period in parallel:
                pins[lesson['id']]={'type':'pin_lesson','lessonId':lesson['id'],'period':period}
            if refs['teachers']:
                previous_teacher=next(iter(refs['teachers'])) if len(refs['teachers'])==1 else None
            sequence=bool(_SEQUENCE.search(clause))
            if (re.search(r'\b(?:если|можно\s+ли|по\s+возможности|либо|или|вместо)\b',clause)
                    or _INDIVIDUAL.search(clause) or _JOINT.search(clause)
                    or re.search(r'классн\w*\s+час|кл\s*/\s*ч',clause) or len(refs['classes'])!=1):continue
            if not sequence and (_CANCEL.search(clause) or re.search(r'\bне\s+(?:перенос\w*|надо|нужно|провод\w*)\b',clause)):continue
            if not sequence and not _PLACE.search(clause):continue
            cid=next(iter(refs['classes']))
            pronoun=re.search(r'\b(?:ей|ему|у\s+нее|у\s+него)\b',clause)
            teacher=previous_teacher if refs['teachers'] or pronoun else None
            subjects=_subject_mentions(state,clause) or refs['subjects']
            candidates=[l for l in current if l['classIds']==[cid] and len(l['teacherIds'])==1
                        and (l['teacherIds'][0]==teacher if teacher else not refs['teachers'] or l['teacherIds'][0] in refs['teachers'])]
            candidates.extend(l for l in recoverable if l['classIds']==[cid] and len(l['teacherIds'])==1
                              and (l['teacherIds'][0]==teacher if teacher else not refs['teachers'] or l['teacherIds'][0] in refs['teachers'])
                              and (l['subjectId'] in subjects or sequence and teacher is not None))
            chosen=[l for l in candidates if not subjects or l['subjectId'] in subjects]
            if sequence:
                if not teacher and len({l['teacherIds'][0] for l in chosen})==1:
                    teacher=chosen[0]['teacherIds'][0]
                if not teacher:continue
                key=(cid,teacher)
                if _NEGATE_SEQUENCE.search(clause):
                    sequences.pop(key,None)
                    questions.pop(key,None)
                    continue
                count=re.search(r'\b([2-8]|два|две|три|четыре)\s+(?:урок|заняти)\w*',clause)
                expected=(_COUNT.get(count[1]) or int(count[1])) if count else len(chosen)
                if (2<=len(chosen)<=8 and len(chosen)==expected
                        and subjects<={l['subjectId'] for l in chosen} and consecutive_lessons(chosen)):
                    sequences[key]={'type':'consecutive_lessons','lessonIds':sorted(l['id'] for l in chosen)}
                    questions.pop(key,None)
                else:
                    sequences.pop(key,None)
                    available=', '.join(f"{subject_names[l['subjectId']]} ({l['period']}-й урок)" for l in candidates)
                    label=f"{class_names[cid]} · {teacher_names[teacher].rstrip('.')}."
                    if len(candidates)<2:
                        reason=f"В выбранный день есть только {available}." if available else "В выбранный день нет подходящих уроков."
                        questions[key]=f"{label} {reason} Проверьте дату или класс."
                    else:
                        questions[key]=f"{label} В выбранный день есть {available}. Какие уроки поставить подряд?"
            elif (subjects or teacher) and len(chosen)==1 and len(periods:=_periods(clause))==1 and not re.search(
                    r'\b(?:к|ко)\s+(?:[1-8]|перв|втор|трет|четверт|пят|шест|седьм|восьм)',clause):
                lesson=chosen[0]
                pins[lesson['id']]={'type':'pin_lesson','lessonId':lesson['id'],'period':next(iter(periods))}
    return [*pins.values(),*sequences.values()],questions,set(sequences)|set(questions)


def _grade_classes(state,clause):
    grade=_GRADE.search(clause)
    if not grade:return set()
    number=grade[1] or str(next(i for i,stem in enumerate((*_ORDINALS,'девят','десят'),1) if grade[2].startswith(stem)))
    return {c['id'] for c in state['classes'] if re.match(r'^'+number+r'(?!\d)',c['name']) and not c.get('archived')}


def _parallel_pins(state,lessons,clause,refs):
    if (refs['teachers'] or not _PLACE.search(clause) or _CANCEL.search(clause)
            or re.search(r'\b(?:не|совместно|если|или|кроме|подряд|по возможности)\b',clause)):
        return []
    classes=refs['classes'] or _grade_classes(state,clause)
    periods=_periods(clause)
    if len(classes)<2 or len(periods)!=1 or _RANGE.search(clause):return []
    subjects=_subject_mentions(state,clause)
    if len(subjects)!=1:return []
    found=[]
    for cid in sorted(classes):
        rows=[l for l in lessons if l['classIds']==[cid] and l['subjectId'] in subjects]
        if len(rows)!=1:return []
        found.append((rows[0],next(iter(periods))))
    return found


def _ordered_pins(state,lessons,clause,refs,day,messages):
    """Two ordered classes and two slots. Keep an existing duplicate in place."""
    from .day_cancellations import _CLASS
    bounds = _RANGE.search(clause)
    if (not bounds or bounds[2]!='и' or len(refs['classes'])!=2 or refs['teachers']
            or not re.search(r'\b(?:постав|перестав|перенес|сдвин)\w*\b',clause)
            or re.search(r'\b(?:не|если|или|кроме|подряд|по возможности)\b',clause)):
        return []
    subjects = _subject_mentions(state,clause)
    if len(subjects)!=1:return []
    classes = [cid for token in _CLASS.findall(clause) for cid in mentioned_entities(state,token)['classes']]
    if len(classes)!=2 or set(classes)!=refs['classes']:return []
    periods = (_lesson_number(bounds[1]),_lesson_number(bounds[3]))
    if periods[0]==periods[1] or max(periods)>7:return []
    from .model import absence_periods
    absent={}
    for message in messages:
        for part in _clauses(message):
            for a in _named_absences(state,day,part,mentioned_entities(state,part)):
                absent[a['teacherId']]=set(range(a['first'],a['last']+1))
    pairs=[]
    for cid,period in zip(classes,periods):
        options=[l for l in lessons if l['classIds']==[cid] and l['subjectId'] in subjects and len(l['teacherIds'])==1]
        if not options or len({l['teacherIds'][0] for l in options})!=1:return []
        # Prefer the displaced lesson whose teacher cannot keep its old slot.
        teacher=options[0]['teacherIds'][0]
        unavailable=set(absence_periods(state,teacher,day)) | absent.get(teacher,set())
        pairs.append((min(options,key=lambda l:(l['period']!=period,l['period'] not in unavailable,
                                                abs(l['period']-period),l['id'])),period))
    return pairs


def requests_rov_time(state, text, class_ids, period):
    """A different lesson's number does not authorize moving this subject."""
    for clause in reversed(_clauses(text)):
        if not _ROV.search(clause) and not _JOINT.search(clause):continue
        classes = mentioned_entities(state, clause)['classes']
        if classes and not classes.intersection(class_ids):continue
        periods = _periods(clause)
        if periods or _FLEXIBLE.search(clause):
            if re.search(r'\bне\s+(?:перенос|став|провод)\w*',clause):return False
            return periods == {period} or not periods and bool(_FLEXIBLE.search(clause))
    return False


def _joint(clause, refs, sources, subjects):
    if not (_ROV.search(clause) and _JOINT.search(clause) and len(refs['classes']) >= 2):return None
    if re.search(r'\bне\s+(?:\w+\s+){0,2}(?:совмест|объедин|вместе|провест|провед|взя)', clause):return None
    if _CANCEL.search(clause) or re.search(r'\b(?:если|или|кроме)\b',clause):return None
    rows = [l for l in sources.values() if set(l['classIds']) <= refs['classes'] and len(l['teacherIds'])==1
            and 'groupIndex' not in l and is_rov(subjects[l['subjectId']])]
    classes = [c for l in rows for c in l['classIds']]
    if len(rows)<2 or len(classes)!=len(set(classes)) or set(classes)!=refs['classes']:
        return None
    if len({l['subjectId'] for l in rows}) != 1:return None
    hosts = [l for l in rows if l['teacherIds'][0] in refs['teachers']]
    if len(hosts)!=1 or len(refs['teachers'])!=1 or len(refs['rooms'])>1:return None
    if not refs['rooms'] and re.search(r'\bактов\w*\s+зал\w*|\bкабинет\w*\s+\d', clause):return None
    periods = _periods(clause)
    if len(periods)>1 or not periods and _FLEXIBLE.search(clause):return None
    return {'type':'join_lessons','lessonIds':sorted(l['id'] for l in rows),
            'teacherId':hosts[0]['teacherIds'][0],'period':next(iter(periods), hosts[0]['period']),
            'roomId':next(iter(refs['rooms']), None)}


def _cancel(state, clause, refs, current, subjects, subject_ids=()):
    matches = [(subject,mention) for subject in (_ROV,_PE) if (mention:=subject.search(clause))]
    if not refs['classes'] or len(matches)>1:return []
    if re.search(r'\b(?:завтра|вчера|на\s+\d{1,2}[./]\d{1,2}|на\s+\d{1,2}\s+(?:января|февраля|марта|'
                 r'апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря))',clause):return []
    if re.search(r'\b(?:если|кроме|или|либо|кабинет\w*|вместо|замен\w*|можно\s+ли|по\s+возможности|'
                 r'не\s+(?:отмен|сним|убир|убра|пропус|надо|нужно|требуется|просил))', clause):
        return []
    if matches:
        subject,mention = matches[0]
        if not _CANCEL.search(clause) and not re.search(r'\bбез\s*«?$',clause[:mention.start()]):return []
        targets = {sid for sid,row in subjects.items() if subject.search(_normalize(row['name']))}
    elif len(subject_ids)==1 and _CANCEL.search(clause) and not _INDIVIDUAL.search(clause):
        from .day_cancellations import _CLASS
        if any(len(mentioned_entities(state,token)['classes'])!=1 for token in _CLASS.findall(clause)):
            return []
        targets = subject_ids
    else:
        return []
    if len(refs['teachers'])>1:return []
    periods = _periods(clause)
    if bounds := _RANGE.search(clause):
        first,last=_lesson_number(bounds[1]),_lesson_number(bounds[3])
        if first>last:return []
        periods=set(range(first,last+1)) if bounds[2]!='и' else {first,last}
    return [{'type':'cancel_lesson','lessonId':l['id']} for l in current
            if set(l['classIds']) <= refs['classes'] and l['subjectId'] in targets
            and (not refs['teachers'] or set(l['teacherIds'])==refs['teachers'])
            and (not periods or l['period'] in periods)]


def _class_start(state, clause, refs, current):
    if not refs['classes'] or refs['teachers'] or _subject_mentions(state,clause):
        return []
    if re.search(r'\b(?:если|не|или|кроме|позже|раньше|после|индивидуальн\w*|подгрупп\w*|отмен\w*|снять|кабинет\w*)\b',clause):
        return []
    match = _ARRIVAL.search(clause)
    if not match or len(_periods(clause))!=1 or _RANGE.search(clause):
        return []
    first = _lesson_number(match[1] or match[2])
    if first>7 or not re.search(r'\b(?:ко?|с|со|начать|начина\w*)\s+',match[0]):
        return []
    # A bare arrival request has no predicate besides coming or starting.
    remainder = clause[:match.start()]+' '+clause[match.end():]
    for row in state['classes']:
        if row['id'] not in refs['classes']:continue
        token = re.fullmatch(r'(\d+)\s*([а-яa-z])',_normalize(row['name']))
        if token:
            remainder = re.sub(rf'(?<!\w){token[1]}\s*[а-яa-z](?!\w)',
                               lambda m: ' ' if mentioned_entities(state,m[0])['classes'] == {row['id']} else m[0],
                               remainder)
        else:
            remainder = re.sub(r'(?<!\w)'+re.escape(_normalize(row['name']))+r'(?!\w)',' ',remainder)
    permitted = r'\b(?:и|в|классы?|классам|классу|пусть|надо|нужно|долж\w*|прийти|приход\w*|прид\w*|уроки|начать|начина\w*|занятия|пожалуйста|поставить)\b'
    if re.sub(permitted+r'|[\s,.]','',remainder):return []
    if not refs['classes'] <= {cid for l in current for cid in l['classIds']}:return []
    return [{'type':'class_day','classId':cid,'first':first,'last':8} for cid in sorted(refs['classes'])]


def _absence(clause, refs):
    if refs['classes'] or len(refs['teachers'])!=1:return None
    bounds = _RANGE.search(clause)
    unavailable = re.search(r'\b(?:отсутств\w*|не\s+буд(?:ет|ут)|не\s+смож\w*)\b', clause)
    if re.search(r'\b(?:если|не\s+(?:будет\s+)?отсутств\w*|может\s+быть)\b', clause):return None
    if bounds and (unavailable or re.search(r'\bснять\b.+урок', clause)):
        first, last = _lesson_number(bounds[1]), _lesson_number(bounds[3])
        if first>=last or bounds[2]=='и' and last!=first+1:return None
    elif unavailable and re.search(r'\b(?:весь|целый)\s+день\b', clause):
        first, last = 1, 8
    else:return None
    return {'type':'teacher_absence','teacherId':next(iter(refs['teachers'])),'first':first,'last':last}


def _named_absences(state,day,clause,refs):
    from .absence_request import parse_absence_request
    if refs['classes'] or not refs['teachers']:return []
    parsed=parse_absence_request(state,day,re.sub(r'^нет\b','не будет',clause))
    if parsed:return [r for r in parsed['actions'] if r['type']=='teacher_absence']
    if len(refs['teachers'])!=1:return []
    if absence:=_absence(clause,refs):return [absence]
    if (re.search(r'\b(?:не\s+будет|отсутствует)\b',clause) and not _RANGE.search(clause)
            and not re.search(r'\b(?:если|может|после|кроме|до|со?|или|не\s+(?:будет\s+)?отсутств\w*)\b',clause)
            and len(periods:=_periods(clause))==1):
        period=next(iter(periods))
        return [{'type':'teacher_absence','teacherId':next(iter(refs['teachers'])),'first':period,'last':period}]
    return []


def school_day_actions(state,day,messages,scope=None):
    """Resolve the common explicit formulations against local records."""
    from .day_cancellations import resolve
    scope = scope or resolve(state,day,messages)
    lessons=lessons_for_day(state,day)
    teacher_actions,teacher_windows,departures={},{},{}
    for message in messages:
        referenced_teacher=None
        for clause in _clauses(message):
            if re.search(r'\b(?:если|можно\s+ли|по\s+возможности)\b',clause):continue
            refs=mentioned_entities(state,clause)
            if _INDIVIDUAL.search(clause):continue
            if len(refs['teachers'])==1:referenced_teacher=next(iter(refs['teachers']))
            elif refs['teachers'] or not re.search(r'\b(?:ей|ему|у\s+нее|у\s+него)\b',clause):continue
            if referenced_teacher is None:continue
            teacher=referenced_teacher
            grade_matches=_GRADE.findall(clause)
            grade_stems=('пят','шест','седьм','восьм','девят','десят')
            grades={int(number) if number else next(g for g,stem in enumerate(grade_stems,5) if word.startswith(stem))
                    for number,word in grade_matches}
            classes=refs['classes'] | {r['id'] for r in state['classes']
                if (match:=re.match(r'\d+',r['name'])) and int(match[0]) in grades}
            bounds=_RANGE.search(clause)
            keeping=re.search(r'постав|остав|перенес|перенос|провод',clause)
            only_classes=bool(re.search(r'\bтолько\s+(?:\d+\s*[а-яa-z](?!\w)|\d+\s+класс|пят\w*\s+класс|шест\w*\s+класс|седьм\w*\s+класс|восьм\w*\s+класс|девят\w*\s+класс|десят\w*\s+класс)',clause))
            cancel_others=only_classes or ('остальн' in clause and bool(_CANCEL.search(clause)))
            negated=re.search(r'\bне\s+(?:отмен|сним|убир)\w*',clause)
            if (classes and bounds and (keeping or only_classes)
                    and (not _CANCEL.search(clause) or keeping and 'остальн' in clause)):
                first,last=_lesson_number(bounds[1]),_lesson_number(bounds[3])
                if first<=last and (bounds[2]!='и' or last==first+1):
                    teacher_windows[teacher]={'type':'teacher_lesson_window','teacherId':teacher,
                                              'classIds':sorted(classes),'first':first,'last':last,
                                              'cancelOtherClasses':cancel_others}
                    if cancel_others:teacher_actions.pop(teacher,None)
            elif not classes and 'остальн' in clause and _CANCEL.search(clause) and teacher in teacher_windows:
                teacher_windows[teacher]['cancelOtherClasses']=not bool(negated)
            elif classes and _CANCEL.search(clause) and not negated:
                # Interpret grade-wide cancellation only when the request says
                # which grade to remove, rather than which grade to keep.
                if grades and not bounds and not keeping:
                    if teacher in teacher_windows:teacher_windows[teacher]['cancelOtherClasses']=False
                    teacher_actions[teacher]=[{'type':'cancel_lesson','lessonId':l['id']} for l in lessons
                        if l['teacherIds']==[teacher] and set(l['classIds'])<=classes and not l.get('classHour')]
            after=_AFTER.search(clause)
            if after and re.search(r'уход\w*|уйд\w*|не\s+(?:будет|сможет|работа\w*)',clause):
                period=_lesson_number(after[1])
                if period<8:
                    departures[teacher]={'type':'teacher_absence','teacherId':teacher,'first':period+1,'last':8}
            if re.search(r'\b(?:отмен\w*\s+отсутствие|будет\s+(?:работать|весь\s+день))\b',clause) and not _AFTER.search(clause):
                departures.pop(teacher,None)
    return (scope.actions()+[r for rows in teacher_actions.values() for r in rows]
            +list(teacher_windows.values())+list(departures.values()),
            list(scope.questions.values()),set(teacher_actions)|teacher_windows.keys(),scope.pupil_scope)


def verified_actions(state, day, messages, *, school_actions=None, placements=None):
    current = lessons_for_day(state, day)
    sources = sources_for(current)
    subjects = {s['id']:s for s in state['subjects']}
    joins, retired, cancels, absences = [], [], {}, {}
    starts = {}
    for message in messages:
        new_joins, new_cancels = [], {}
        previous = ''
        for clause in _clauses(message):
            refs = mentioned_entities(state, clause)
            for action in _class_start(state,clause,refs,current):
                starts[action['classId']]=action
            if re.search(r'\b(?:верн\w*|остав\w*|не\s+(?:отмен|сним|убир)\w*)\b',clause):
                for lesson in current:
                    name=_normalize(subjects[lesson['subjectId']]['name'])
                    if set(lesson['classIds']) <= refs['classes'] and any(p.search(clause) and p.search(name) for p in (_ROV,_PE)):
                        cancels.pop(lesson['id'],None)
            if re.search(r'\b(?:не\s+(?:будет\s+)?отсутств\w*|будет\s+(?:работать|весь\s+день)|отмен\w*\s+отсутствие)\b',clause):
                if not re.search(r'\bне\s+будет\s+(?:работать|весь\s+день)\b',clause):
                    for teacher in refs['teachers']:absences.pop(teacher,None)
            joint_clause = clause
            if _ROV.search(previous) and _JOINT.search(clause) and 'этот урок' in clause:
                joint_clause = previous+'. '+clause
            joint_refs = refs if joint_clause==clause else mentioned_entities(state, joint_clause)
            join = _joint(joint_clause, joint_refs, sources, subjects)
            if join is None and len(joins)==1 and _JOINT.search(clause) and not _CANCEL.search(clause):
                # A follow-up may only correct the agreed time.
                periods = _periods(clause)
                if (len(periods)==1 and not any(refs[key] for key in ('classes','teachers','rooms'))
                        and not re.search(r'\bне\s+|\bесли\b', clause)):
                    join = {**joins[0],'period':next(iter(periods))}
            if join:new_joins.append(join)
            new_cancels.update((r['lessonId'],r) for r in _cancel(state,clause,refs,current,subjects,_subject_mentions(state,clause)))
            part=clause.split(', поэтому')[0]
            for absence in _named_absences(state,day,part,refs if part==clause else mentioned_entities(state,part)):
                absences[absence['teacherId']] = absence
            previous=clause
        for join in new_joins:
            included = set(join['lessonIds'])
            if included.intersection(new_cancels):continue
            retired.extend(old for old in joins if included.intersection(old['lessonIds']))
            joins = [old for old in joins if not included.intersection(old['lessonIds'])]+[join]
            for ident in included:cancels.pop(ident, None)
        completed = [old for old in joins if new_cancels.keys() & set(old['lessonIds'])]
        retired.extend(completed)
        joins = [old for old in joins if old not in completed]
        cancels.update(new_cancels)
    if school_actions is None:school_actions=school_day_actions(state,day,messages)[0]
    if placements is None:placements=lesson_requests(state,day,messages)[0]
    return [*joins, *cancels.values(), *absences.values(), *starts.values(), *school_actions, *placements], retired


def local_request(state,day,message,thread=None):
    """Skip the provider only if every clause belongs to a supported pattern."""
    from .day_cancellations import resolve
    previous = next((t['response'] for t in reversed(thread['turns']) if t.get('response')
                     and not t['response'].get('program')),None) if thread else None
    if previous and previous.get('mode')=='annual':return None
    raw = {'date':day, 'reply':'Проверьте условия перед подбором вариантов.',
           'actions':[], 'questions':[], 'unsupported':[]}
    if previous:
        for key in ('actions','questions','unsupported'):
            raw[key] = previous.get(key,[])
        if raw['actions'] and re.fullmatch(r'(?:условия\s+)?(?:в[сc][её]\s+)?(?:верно|верны|подтверждаю|правильно)[.! ]*',message.strip(),re.I):
            return raw
    clauses=_clauses(message)
    if not clauses or '?' in message:return None
    current=lessons_for_day(state,day)
    subjects={s['id']:s for s in state['subjects']}
    for clause in clauses:
        if resolve(state,day,[clause]).complete:continue
        refs=mentioned_entities(state,clause)
        if re.search(r'\b(?:если|может|завтра|вчера|или|кроме|вместо|возможно|на неделю|кажд\w*)\b',clause):
            return None
        if (_named_absences(state,day,clause,refs) and not re.search(
                r'постав|перенес|замен|сдвин|снять|отмен|кабинет|закры|исключ|разреш|окн|закреп|совмест|подряд|классн',clause)):
            continue
        if _class_start(state,clause,refs,current):continue
        if (_cancel(state,clause,refs,current,subjects,_subject_mentions(state,clause))
                and not re.search(r'\b(?:постав|перенес|добав|закреп|подряд|затем|потом|и\s+еще|классн)\w*',clause)):
            continue
        if (_ordered_pins(state,current,clause,refs,day,[message]) or _parallel_pins(state,current,clause,refs)):continue
        if (len(refs['classes'])==1 and not re.search(
                r'\b(?:и|затем|потом|кабинет\w*|после|до|не|нов\w*|восьм\w*)\b|(?<!\d)8\s*(?:-[йм]\s*)?урок',clause)
                and not refs['rooms'] and (moves:=lesson_requests(state,day,[clause])[0])
                and len(moves)==1 and moves[0]['type']=='pin_lesson'):continue
        if (all(list(teaching_scopes(state,part)) for part in re.split(r',\s+|\s+а\s+',clause))
                and not re.search(r'отмен|снять|перенес|кабинет|отсутств|постав|не будет',clause)):
            continue
        return None
    return raw


def ground_reply(raw, state, day, messages):
    if not isinstance(raw, dict) or raw.get('date')!=day:return raw
    if any(not isinstance(raw.get(key), list) for key in ('actions','questions','unsupported')):return raw
    from .day_cancellations import resolve
    cancellations=resolve(state,day,messages)
    explicit,cancel_questions,teacher_scopes,pupil_scopes=school_day_actions(state,day,messages,cancellations)
    pupil_questions=[v for key,v in cancellations.questions.items() if isinstance(key,frozenset) or key in ('number','who')]
    retired_pins=set()
    placements,sequence_questions,sequence_scopes=lesson_requests(state,day,messages,retired_pins=retired_pins)
    actions, retired = verified_actions(state, day, messages,school_actions=explicit,placements=placements)
    lessons = lessons_for_day(state, day)
    replacements, replacement_questions, replacement_scopes = _teacher_replacements(state, day, lessons, messages)
    actions.extend(row for row in replacements.values() if row is not None)
    if not (actions or cancellations.classes or cancel_questions or pupil_scopes or teacher_scopes or sequence_questions or replacement_scopes):return raw
    sources = sources_for(lessons)
    subjects = {row['id']:row for row in state['subjects']}
    joins = [row for row in actions if row['type']=='join_lessons']
    joined_ids = {ident for row in joins for ident in row['lessonIds']}
    cancelled_ids = {row['lessonId'] for row in actions if row['type']=='cancel_lesson'}
    absence_ids = {row['teacherId'] for row in actions if row['type']=='teacher_absence'}
    starts = {row['classId']:row for row in actions if row['type']=='class_day'}
    learners = {row['learnerId'] for row in actions if row['type']=='cancel_individual'}
    windows = {row['teacherId']:row for row in actions if row['type']=='teacher_lesson_window'}
    pinned_ids={row['lessonId'] for row in placements if row['type']=='pin_lesson'}
    pinned_lessons=[l for l in lessons if l['id'] in pinned_ids]
    sequence_ids={i for row in placements if row['type']=='consecutive_lessons' for i in row['lessonIds']}
    sequence_times=specified_sequence_times(state,messages,sequence_scopes)
    joint_classes = [{c for ident in row['lessonIds'] for c in sources[ident]['classIds']} for row in joins+retired]
    cancel_classes = {
        pattern:{c for l in lessons if l['id'] in cancelled_ids and pattern.search(_normalize(subjects[l['subjectId']]['name']))
                 for c in l['classIds']}
        for pattern in (_ROV, _PE)
    }

    def replaced(row):
        if not isinstance(row, dict):return False
        kind = row.get('type')
        if kind == 'replace_teacher' and isinstance(row.get('lessonId'), str):
            if row['lessonId'] in replacements:return True
            # A class/subject substitution cannot authorize the same teacher
            # for a different class guessed by the model.
            return any(row.get('teacherId')==teacher for message in messages
                       for _,_,teacher,_ in teaching_scopes(state,message))
        if kind=='join_lessons' and isinstance(row.get('lessonIds'), list):
            return any(ident in joined_ids or ident in cancelled_ids for ident in row['lessonIds'] if isinstance(ident, str))
        if kind in ('pin_lesson', 'cancel_lesson') and isinstance(row.get('lessonId'), str):
            lesson=sources.get(row['lessonId'])
            if kind=='cancel_lesson' and (cancellations.classes or pupil_scopes):
                if not cancellations.other_cancel or lesson and cancellations.classes.intersection(lesson['classIds']):
                    return True
            redundant=kind=='cancel_lesson' and lesson and any(
                t in windows and windows[t]['cancelOtherClasses'] and not set(lesson['classIds']).intersection(windows[t]['classIds'])
                for t in lesson['teacherIds'])
            mistaken_group=kind=='cancel_lesson' and lesson and (pupil_scopes or pupil_questions) and any(
                l['classId'] in lesson['classIds'] for l in state.get('individualLearners',[])
                if l['id'] in pupil_scopes or pupil_questions)
            if mistaken_group:
                mistaken_group=not any(
                    not _INDIVIDUAL.search(clause) and _CANCEL.search(clause)
                    and (set(lesson['classIds'])<=refs['classes'] or lesson['subjectId'] in refs['subjects'] and not refs['classes'])
                    for message in messages for clause in _clauses(message)
                    if (refs:=mentioned_entities(state,clause)))
            rewritten_pin=kind=='pin_lesson' and (row['lessonId'] in pinned_ids or
                isinstance(row.get('period'),int) and (row['lessonId'],row['period']) in retired_pins or
                row['lessonId'] in sequence_ids and lesson and
                row.get('period') not in sequence_times.get((lesson['classIds'][0],lesson['teacherIds'][0]),set()))
            return row['lessonId'] in joined_ids or row['lessonId'] in cancelled_ids or redundant or mistaken_group or rewritten_pin
        if kind=='consecutive_lessons':
            if not isinstance(row.get('lessonIds'),list):return False
            return any((cid,tid) in sequence_scopes for ident in row['lessonIds'] if isinstance(ident,str)
                       for l in [sources.get(ident) or {}] for cid in l.get('classIds',[]) for tid in l.get('teacherIds',[]))
        if kind=='cancel_individual':return bool(pupil_scopes or pupil_questions)
        if kind=='class_day':return isinstance(row.get('classId'),str) and row['classId'] in starts
        if kind=='teacher_lesson_window':return row.get('teacherId') in teacher_scopes
        return kind=='teacher_absence' and isinstance(row.get('teacherId'), str) and row['teacherId'] in absence_ids

    def superseded(value):
        if not isinstance(value, str):return False
        text = _normalize(value)
        entities = mentioned_entities(state,text)
        refs = entities['classes']
        if (refs and refs <= starts.keys() and re.search(r'к какому уроку|со скольки|время начала|с какого урока',text)
                and not re.search(r'закончи|окончани|до какого|предмет|учител|кабинет',text)):
            return True
        if (entities['teachers'] and entities['teachers'] <= absence_ids and not refs
                and re.search(r'каких уроках|в какое время|весь день или|период отсутствия',text)
                and not re.search(r'замен|перенос|кабинет|совмест',text)):
            return True
        if (not refs and (grade:=_grade_classes(state,text)) and len(periods:=_periods(text))==1
                and re.search(r'какой.*предмет|новый предмет|какой урок.*закрепить',text)
                and not re.search(r'кабинет|замен|учител|совмест',text)):
            covered={c for lesson in pinned_lessons for c in lesson['classIds'] if any(
                row['type']=='pin_lesson' and row['lessonId']==lesson['id'] and row['period'] in periods
                for row in placements)}
            if grade <= covered:return True
        if refs and any(c in refs and s in _subject_mentions(state,text) for c,s in replacement_scopes):
            if re.search(r'нет подходящих|нет урока|какой урок должен|нет такого урока',text):
                return True
        if replacement_questions and 'у выбранного преподавателя этот предмет не указан' in text:
            return True
        if refs and 'нет подходящих уроков' in text and 'литература' in text:
            if any(c in refs and 'родная литератур' in _normalize(subjects[s]['name']) for c,s in replacement_scopes):
                return True
        if refs and 'новый урок' in text and refs <= {c for l in pinned_lessons
                if l['subjectId'] in _subject_mentions(state,text) for c in l['classIds']}:
            return True
        if refs and re.search(r'какой|или|котор|уточн',text) and not re.search(r'кабинет|замен|учител',text):
            if refs <= {c for l in pinned_lessons if l['subjectId'] in _subject_mentions(state,text) for c in l['classIds']}:
                return True
        if refs and refs <= cancellations.classes and re.search(r'отмен|снят|сним|освобод',text) and not re.search(r'совмест|закреп|кабинет|замен',text):
            return True
        if learners and ('уточните, кого не будет' in text or 'укажите фамилию или класс индивидуального' in text):
            return True
        if replacement_scopes and re.search(r'явн\w*\s+просьб|назовите\s+уроки\s+и\s+преподавател|уточн\w*[^.]{0,80}(?:номер|какие|конкретн\w*)[^.]{0,25}урок', text):
            mentioned_subjects = _subject_mentions(state, text)
            if any((not refs or c in refs) and (not mentioned_subjects or s in mentioned_subjects)
                   for c, s in replacement_scopes):
                return True
        relevant_joint = any(refs <= classes for classes in joint_classes) if refs else bool(joint_classes) and _ROV.search(text)
        if re.search(r'вместим|вмеща|кабинет\w*\s+занят|нов\w*\s+групп|учебн\w*\s+план',text):return False
        if (learners or pupil_questions) and _INDIVIDUAL.search(text) and (pupil_questions or re.search(r'отмен|нет|не\s+поддерж|не\s+найд|нельзя',text)):
            return True
        if windows.keys() & mentioned_entities(state,text)['teachers'] and re.search(r'правил|услови|класс',text) and _RANGE.search(text):
            return True
        if sequence_scopes and (_SEQUENCE.search(text) or 'нагрузк' in text or 'спарен' in text):
            teachers=mentioned_entities(state,text)['teachers']
            if any((not refs or c in refs) and (not teachers or t in teachers) for c,t in sequence_scopes):return True
        if relevant_joint:
            if re.search(r'только\s+перв|перв\w*\s+урок\w*\s+(?:уже\s+)?занят|не\s+преподавател|не\s+ведет|протокол\w*\s+не|двух\s+класс|тр[её]х\s+класс|произвольн\w*\s+замен', text):
                return True
            if (_JOINT.search(text) and 'или' in text and mentioned_entities(state, text)['teachers']
                    and not re.search(r'кабинет|зал|врем|групп|возраст', text)):
                return True
        return bool(refs and any(refs <= classes and pattern.search(text) for pattern, classes in cancel_classes.items())
                    and _CANCEL.search(text))

    result = deepcopy(raw)
    result['actions'] = [row for row in raw['actions'] if row in actions or not replaced(row)]
    result['actions'].extend(row for row in actions if row not in result['actions'])
    for key in ('questions','unsupported'):
        result[key] = list(dict.fromkeys(text for text in raw[key] if isinstance(text,str) and not superseded(text)))
    result['questions'].extend(q for q in [*cancel_questions,*sequence_questions.values(),*replacement_questions] if q not in result['questions'])
    if not result['actions'] and not result['questions'] and not result['unsupported'] and cancellations.complete:
        result['reply']='На эту дату нет подходящих занятий для отмены. Расписание осталось прежним.'
        return result
    if (result['questions']!=raw['questions'] or result['unsupported']!=raw['unsupported']
            or result['actions']!=raw['actions']):
        teachers={t['id']:t['name'] for t in state['teachers']}
        classes={c['id']:c['name'] for c in state['classes']}
        rooms={r['id']:r['name'] for r in state['rooms']}
        details = [', '.join(classes[c] for c in sorted({c for ident in row['lessonIds'] for c in sources[ident]['classIds']}))
                   + f" совместно у {teachers[row['teacherId']]} на {row['period']}-м уроке"
                   + (f" ({rooms[row['roomId']]})" if row['roomId'] else '')+'.' for row in joins]
        result['reply'] = ' '.join([*details,'Проверьте условия перед подбором вариантов.'])
    return result
