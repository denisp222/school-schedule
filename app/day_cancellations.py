"""Resolve the scope of explicit cancellations before trusting any proposed IDs."""
from dataclasses import dataclass, field
import re

from .display_labels import individual_labels
from .model import lessons_for_day
from .rules import surname_stem

_CLASS = re.compile(r'\b(?:1[01]|[1-9])\s*[а-яa-z]\b')
_KEEP = re.compile(r'\b(?:не\s+(?:отмен|сним|убир|убра|трог|снят)\w*|остав\w*|будет\s+присутств\w*)\b')
_UNCERTAIN = re.compile(r'\b(?:если|можно\s+ли|возможно|по\s+возможности|либо|или|кроме|когда|вместо|только\s+не)\b')
_DAY = re.compile(r'\b(?:на\s+)?(?:весь|целый)\s+(?:этот\s+)?день\b')
_LESSONS = re.compile(r'\b(?:все\s+)?(?:уроки|занятия)\b')
_PERIODS = re.compile(r'\b(?:с\s+)?([1-8])(?:-?(?:го|й))?\s*(?:по|[-–—])\s*([1-8])(?:-?й)?\b')
_SINGLE = re.compile(r'\b([1-8])(?:-?й)?\s+урок\b|\bурок\s+([1-8])\b')
_CANCEL = re.compile(r'\b(?:отмени(?:те|ть|ли|л|м)?|отменены|снять|сними(?:те)?|убрать|убери(?:те)?)\b')
_PUPIL = re.compile(r'\b(?:индивидуальн\w*|инд[1-9]?(?=\s|\.|$))')


def surname_pattern(name):
    """Russian case endings only. A shared prefix is not an identity."""
    surname = name.casefold().replace('ё','е').split()[0]
    stem = surname[:-2] if surname.endswith('ой') else surname_stem(name)
    if len(stem) < 3:
        return None
    return re.compile(r'(?<!\w)' + re.escape(stem).replace('е','[её]') +
                      r'(?:а|у|е|ом|ым|ой|ою|ы|и|я|ю|ем|ий|ая|ую|ого|ому|ый|их)?(?!\w)', re.I)


@dataclass
class Cancellations:
    lessons: dict = field(default_factory=dict)
    pupils: dict = field(default_factory=dict)
    classes: set = field(default_factory=set)
    pupil_scope: set = field(default_factory=set)
    questions: dict = field(default_factory=dict)
    complete: bool = True
    other_cancel: bool = False

    def actions(self):
        return [*self.lessons.values(), *self.pupils.values()]


def _individual(scope, state, clause, refs, aliases):
    learners = state.get('individualLearners', [])
    named = {}
    for row in learners:
        pattern = surname_pattern(row['name'])
        if pattern and (match := pattern.search(clause)):
            named.setdefault(match[0], []).append(row)
    marker = _PUPIL.search(clause)
    if not marker and (not named or refs['teachers'] or refs['classes']):
        return False
    if not marker and not (_LESSONS.search(clause) or _DAY.search(clause)
                           or re.search(r'\b(?:не\s+будет|отсутств\w*|остав\w*)\b',clause)):
        return False
    cancel = _CANCEL.search(clause) or re.search(r'\b(?:не\s+буд(?:ет|ут)|нет|отсутств\w*)\b', clause)
    keep = _KEEP.search(clause)
    if not (cancel or keep) or re.search(r'\b(?:не\s+будет\s+отсутствовать|не\s+отсутств\w*)\b',clause):
        return False
    # Never turn one subject, a period range or a conditional into a whole day.
    remainder = clause
    for token in named:
        remainder = re.sub(r'\b'+re.escape(token)+r'\b',' ',remainder)
    remainder = _CLASS.sub(' ',remainder)
    remainder = re.sub(r'\b(?:инд|индивидуальн\w*)\s*№?\s*[1-9]?(?!\w)', ' ',remainder)
    for pattern in (_KEEP, _DAY, _LESSONS, _CANCEL):
        remainder = pattern.sub(' ',remainder)
    if re.sub(r'\b(?:не|будет|будут|отсутств\w*|нет|у|и|в|всех|всем|все|оба|обоих|для|класс\w*|пожалуйста|ничего|учеников|ученикам)\b|[\s,.]', '', remainder):
        return False
    classes = refs['classes']
    number = re.search(r'\b(?:инд|индивидуальн\w*)\s*№?\s*([1-9])(?!\w)',clause)
    all_pupils = marker and re.search(r'\b(?:всех|всем|обоих|все)\s+индивидуальн(?:ик\w*|ы[хме]?\s+(?:учеников|ученикам|занятия|уроки))\b',clause)
    eligible = [r for r in learners if not classes or r['classId'] in classes]
    if all_pupils and not named and 'обоих' in clause and len(eligible)!=2:
        scope.questions['who']='Укажите двух учеников по фамилии или классу.'
        return True
    if number and not classes:
        scope.questions['number']='Укажите класс вместе с номером индивидуального ученика.'
        return True
    if number:
        eligible = [r for r in eligible if aliases[r['id']].startswith('инд'+number[1]+' ')]
    if named:
        groups = [[r for r in rows if r in eligible] for rows in named.values()]
    elif all_pupils:
        groups = [[r] for r in eligible]
    elif classes:
        groups = [[r for r in eligible if r['classId']==cid] for cid in sorted(classes)]
    else:
        scope.questions['who']='Укажите фамилию или класс индивидуального ученика.'
        return True
    for group in groups:
        ids = frozenset(r['id'] for r in group)
        scope.pupil_scope.update(ids)
        if len(group) != 1:
            scope.questions[ids] = ('Уточните, кого не будет. '+', '.join(aliases[r['id']] for r in group)+'.'
                                    if group else 'Проверьте класс и номер индивидуального ученика.')
            continue
        ident = group[0]['id']
        scope.questions.pop('who',None)
        scope.questions.pop('number',None)
        for key in list(scope.questions):
            if isinstance(key, frozenset) and ident in key:
                scope.questions.pop(key)
        if keep:
            scope.pupils.pop(ident, None)
        else:
            scope.pupils[ident] = {'type':'cancel_individual','learnerId':ident}
    return True


def _class(scope, state, clause, refs, lessons):
    classes = refs['classes']
    if not classes or refs['teachers'] or _PUPIL.search(clause):
        return False
    keep = _KEEP.search(clause)
    if not (keep or _CANCEL.search(clause)):
        return False
    if not (_LESSONS.search(clause) or _DAY.search(clause) or _SINGLE.search(clause)):
        return False
    # Reject unparsed qualifiers instead of widening the scope.
    text = _CLASS.sub(' ',clause)
    periods = set(range(1,9))
    if bounds := _PERIODS.search(text):
        if int(bounds[1])>int(bounds[2]):
            return False
        periods = set(range(int(bounds[1]), int(bounds[2])+1))
        text = text[:bounds.start()]+' '+text[bounds.end():]
    elif single := _SINGLE.search(text):
        periods = {int(single[1] or single[2])}
        text = text[:single.start()]+' '+text[single.end():]
    for pattern in (_KEEP, _DAY, _LESSONS, _CANCEL):
        text = pattern.sub(' ',text)
    if re.sub(r'\b(?:у|и|в|для|класс\w*|пожалуйста|по-прежнему|надо|нужно|только)\b|[\s,.]','',text):
        return False
    scope.classes.update(classes)
    for lesson in lessons:
        assigned = set(lesson['classIds'])
        if not (classes & assigned) or lesson['period'] not in periods:
            continue
        ident = lesson['id']
        if keep:
            scope.lessons.pop(ident,None)
            scope.questions.pop(ident,None)
        elif not assigned <= classes or lesson.get('locked'):
            name = ', '.join(c['name'] for c in state['classes'] if c['id'] in assigned)
            reason = 'закреплён' if lesson.get('locked') else 'общий с другим классом'
            scope.questions[ident] = f"{name} · {lesson['period']}-й урок {reason}. Проверьте его отдельно."
        else:
            scope.lessons[ident] = {'type':'cancel_lesson','lessonId':ident}
    return True


def resolve(state, day, messages):
    from .day_request import _clauses, mentioned_entities, _CANCEL as any_cancel
    from .model import parse_date
    scope = Cancellations()
    lessons = lessons_for_day(state,day)
    aliases = individual_labels(state)
    date = parse_date(day)
    month = 'января февраля марта апреля мая июня июля августа сентября октября ноября декабря'.split()[date.month-1]
    same_date = re.compile(rf'\bна\s+0?{date.day}(?:\s+{month}(?:\s+{date.year})?|\.0?{date.month}(?:\.{date.year})?)\b(?!\.\d)')
    for message in messages:
        for clause in _clauses(message):
            clause = same_date.sub(' ',clause)
            refs = mentioned_entities(state,clause)
            known = all(len(mentioned_entities(state,t)['classes'])==1 for t in _CLASS.findall(clause))
            if known and not _UNCERTAIN.search(clause) and (
                    _individual(scope,state,clause,refs,aliases) or _class(scope,state,clause,refs,lessons)):
                continue
            scope.complete = False
            if any_cancel.search(clause):
                scope.other_cancel = True
    return scope
