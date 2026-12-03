"""Reassign permanent hours while keeping as many existing lesson times as possible."""

from collections import Counter, defaultdict
from copy import deepcopy
from uuid import uuid4

from . import model
from .commitments import occupancy
from .room_policy import assembly_hall
from .rotation import editing_week
from .schemas import integer


def assignment_rows(state, class_id, subject_id):
    rows = [row for row in state['plan'] if class_id in row['classIds'] and row['subjectId'] == subject_id]
    if any(row['classIds'] != [class_id] or len(row['teacherIds']) > 1
           or row.get('syncGroup') or 'groupIndex' in row for row in rows):
        raise ValueError('Этот предмет связан с подгруппами или общим уроком. Измените его в разделе «Поточные занятия».')
    return rows


def change_assignments(state, body, make_teacher):
    index = model.indexes(state)
    class_id, subject_id = body.get('classId'), body.get('subjectId')
    if (not isinstance(class_id, str) or class_id not in index['classes'] or index['classes'][class_id].get('archived')
            or not isinstance(subject_id, str) or subject_id not in index['subjects'] or index['subjects'][subject_id].get('archived')):
        raise ValueError('Выберите действующий класс и предмет.')
    old = assignment_rows(state, class_id, subject_id)
    rows = body.get('assignments')
    if not isinstance(rows, list) or len(rows) > 40 or any(not isinstance(row, dict) for row in rows):
        raise ValueError('Проверьте список преподавателей и часов.')
    teachers = []
    plans = []
    by_teacher = {row['teacherIds'][0]: row for row in old if row['teacherIds']}
    names = {' '.join(t['name'].casefold().replace('ё', 'е').split()) for t in state['teachers']}
    picked = set()
    before_hours = sum(row['hours'] for row in old)
    plan_hours = Counter()
    other_hours = Counter()
    for row in state['plan']:
        for teacher in row['teacherIds']:
            plan_hours[teacher] += row['hours']
            if row not in old:
                other_hours[teacher] += row['hours']
    for row in rows:
        hours = integer(row.get('hours'), 'Часы в неделю', minimum=1, maximum=40)
        teacher_id = row.get('teacherId')
        new = row.get('newTeacher')
        if new is not None:
            if teacher_id or not isinstance(new, dict) or not isinstance(new.get('name'), str):
                raise ValueError('Укажите фамилию и инициалы нового преподавателя.')
            name = ' '.join(new['name'].split())
            key = name.casefold().replace('ё', 'е')
            if not name or len(name) > 120:
                raise ValueError('Укажите фамилию и инициалы нового преподавателя, до 120 символов.')
            if key in names:
                raise ValueError(f'{name} уже есть в справочнике. Выберите преподавателя из списка.')
            names.add(key)
            norm = new.get('weeklyTarget')
            if norm is not None:
                norm = integer(norm, 'Недельная норма', minimum=0, maximum=60)
            teacher = make_teacher({'name': name, 'subjectIds': [subject_id], 'weeklyTarget': norm})
            teacher_id = teacher['id']
            teachers.append(teacher)
        else:
            teacher = index['teachers'].get(teacher_id) if isinstance(teacher_id, str) else None
            if (not teacher or teacher.get('archived')
                    or subject_id not in teacher.get('subjectIds', []) and teacher_id not in by_teacher):
                raise ValueError('Выберите преподавателя этого предмета или добавьте нового.')
        if teacher_id in picked:
            raise ValueError('Укажите для каждого преподавателя общее число его часов одной строкой.')
        picked.add(teacher_id)
        norm = teacher.get('weeklyTarget')
        load = other_hours[teacher_id] + hours
        if norm is not None and load > max(norm, plan_hours[teacher_id]):
            raise ValueError(f"{teacher['name']} получит {load} ч при норме {norm} ч. Измените норму в карточке учителя или распределите часы.")
        previous = by_teacher.get(teacher_id)
        plan = deepcopy(previous) if previous else {
            'id': uuid4().hex, 'classIds': [class_id], 'subjectId': subject_id, 'teacherIds': [teacher_id],
            'roomIds': deepcopy(old[0]['roomIds']) if old else [], 'confirmed': True,
            'maxPerDay': max((r.get('maxPerDay', 2) for r in old), default=2),
        }
        plans.append({**plan, 'hours': hours})

    hours = sum(row['hours'] for row in plans)
    if hours > 40:
        raise ValueError('Для одного предмета у класса можно указать до 40 занятий в неделю.')
    if hours != before_hours and body.get('confirmHours') is not True:
        raise ValueError(f'Часов было {before_hours}, станет {hours}. Подтвердите изменение общего числа часов.')
    paired = any(model.plan_is_paired(row, index['subjects']) for row in old + plans)
    if paired and any(row['hours'] % 2 for row in plans):
        raise ValueError('Для спаренного предмета укажите каждому преподавателю чётное число часов.')
    for row in plans:
        row['doubleLessons'] = paired
    return plans, teachers, paired


def subject_blocks(rows, paired):
    if not paired:
        return [[row] for row in rows], []
    by_day = defaultdict(list)
    for row in rows:
        by_day[row['day']].append(row)
    blocks, singles = [], []
    for daily in by_day.values():
        i = 0
        while i < len(daily):
            if i + 1 < len(daily) and daily[i + 1]['period'] == daily[i]['period'] + 1:
                blocks.append(daily[i:i + 2])
                i += 2
            else:
                singles.append(daily[i])
                i += 1
    return blocks, singles


def choose_rooms(state, index, lesson, preferred, busy, external):
    day, period = lesson['day'], lesson['period']
    for rooms in preferred:
        if any((day, period, room_id) in busy for room_id in rooms):
            continue
        candidate = {**lesson, 'roomIds': rooms}
        if lesson.get('roomExceptions'):
            candidate['roomExceptions'] = [rid for rid in lesson['roomExceptions'] if rid in rooms]
        if model.slot_feasible(state, candidate, day, period, index=index, external_slots=external):
            return candidate
    return None


def _assign_week(state, rows, class_id, subject_id, plans, paired):
    from ortools.sat.python import cp_model
    from .search_policy import configure

    target = lambda l: l['classIds'] == [class_id] and l['subjectId'] == subject_id
    previous = sorted((l for l in rows if target(l)), key=lambda row: (row['day'], row['period'], row['id']))
    if any(len(row['teacherIds']) != 1 or 'groupIndex' in row or row.get('syncGroup') for row in previous):
        raise ValueError('В сетке предмет уже разделён на подгруппы. Измените его через «Поточные занятия».')
    rest = [l for l in rows if not target(l)]
    blocks, singles = subject_blocks(previous, paired)
    blocked = lambda: ValueError('Одно из закреплённых занятий не помещается с выбранными преподавателями. Снимите закрепление в сетке или измените часы.')
    if any(row.get('locked') for row in singles):
        raise blocked()
    if not blocks:
        return rest, previous

    rooms_busy = {(l['day'], l['period'], r) for l in rest for r in l.get('roomIds', [])}
    teachers_busy = {(l['day'], l['period'], t) for l in rest for t in l['teacherIds']}
    teacher_days = Counter((day, tid) for day, _, tid in teachers_busy)
    external = {day: occupancy(state, day) for day in {l['day'] for l in previous}}
    index = model.indexes(state)
    normal_rooms = [[room['id']] for room in sorted(state['rooms'], key=lambda r: (assembly_hall(r), r['name'], r['id']))
                    if not room.get('archived') and room.get('usePolicy', 'general') == 'general']
    problem = cp_model.CpModel()
    choices, by_teacher, by_day = [], defaultdict(list), defaultdict(list)
    for block in blocks:
        day = block[0]['day']
        locked = any(l.get('locked') for l in block)
        options = []
        for plan in plans:
            tid = plan['teacherIds'][0]
            assigned = []
            for old in block:
                if (day, old['period'], tid) in teachers_busy:
                    break
                updated = {**old, 'teacherIds': [tid], 'planId': plan['id']}
                if old['teacherIds'] != [tid]:
                    updated.update(sourceText='', teacherTexts={})
                current = old['roomIds']
                preferred = [current]
                if not old.get('locked'):
                    preferred += ([plan['roomIds']] if plan['roomIds'] else []) + normal_rooms
                slot = choose_rooms(state, index, updated, preferred, rooms_busy, external[day])
                if slot is None:
                    break
                assigned.append(slot)
            if len(assigned) != len(block):
                continue
            option = problem.new_bool_var('reassign')
            options.append(option)
            by_teacher[tid].append(option * len(block))
            by_day[tid, day].append(option * len(block))
            # One more retained lesson outweighs any differences in room/teacher preferences.
            score = sum(1000 + (10 if a['teacherIds'] == b['teacherIds'] else 0)
                        + (1 if a['roomIds'] == b['roomIds'] else 0) for a, b in zip(block, assigned))
            choices.append((option, assigned, score))
        if not options and locked:
            raise blocked()
        if locked:
            problem.add_exactly_one(options)
        else:
            problem.add_at_most_one(options)
    for plan in plans:
        tid = plan['teacherIds'][0]
        teacher = index['teachers'][tid]
        problem.add(sum(by_teacher[tid]) <= plan['hours'])
        already_working = {day for day in range(5) if teacher_days[day, tid]}
        new_workdays = []
        original_days = {l['day'] for l in rows if tid in l['teacherIds']}
        for day in range(5):
            original_count = sum(l['day'] == day and tid in l['teacherIds'] for l in rows)
            room_left = max(teacher.get('maxDaily', 8), original_count) - teacher_days[day, tid]
            assigned = sum(by_day[tid, day])
            problem.add(assigned <= room_left)
            if day not in already_working and by_day[tid, day]:
                flag = problem.new_bool_var('new_workday')
                problem.add(assigned <= room_left * flag)
                new_workdays.append(flag)
        problem.add(sum(new_workdays) <= max(teacher.get('maxDays', 5), len(original_days)) - len(already_working))
    problem.maximize(sum(option * score for option, _, score in choices))
    solver = cp_model.CpSolver()
    configure(solver, .3)
    if solver.solve(problem) not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise blocked()
    placed = [lesson for option, assigned, _ in choices if solver.boolean_value(option) for lesson in assigned]
    return sorted(rest + placed, key=lambda l: (l['day'], l['period'], l['id'])), previous


def build_assignments(state, class_id, subject_id, plans, teachers, paired):
    state['teachers'].extend(teachers)
    old = assignment_rows(state, class_id, subject_id)
    state['plan'] = [row for row in state['plan'] if row not in old] + plans
    weeks = state.get('rotationWeeks') or {'1': state['baseLessons']}
    report = []
    for week, lessons in sorted(weeks.items()):
        token = editing_week.set(int(week))
        try:
            after, previous = _assign_week(state, lessons, class_id, subject_id, plans, paired)
        finally:
            editing_week.reset(token)
        weeks[week] = after
        changes = model.diff_lessons(lessons, after)
        counts = Counter(model.lesson_key(row) for row in after)
        missing = [{'teacherId': row['teacherIds'][0], 'hours': row['hours'] - counts[model.lesson_key(row)]}
                   for row in plans if counts[model.lesson_key(row)] < row['hours']]
        report.append({'week': int(week), 'retained': len(previous) - sum(c['after'] is None for c in changes),
                       'changes': changes, 'missing': missing})
    state['baseLessons'] = deepcopy(weeks['1'])
    return {'state': state, 'weeks': report}


def from_plan(plan, day, period):
    return {'id': uuid4().hex, 'planId': plan['id'], 'day': day, 'period': period, 'locked': False,
            **{key: deepcopy(plan[key]) for key in ('classIds', 'subjectId', 'teacherIds', 'roomIds', 'groupIndex')
               if key in plan}}


def free_slots(state, plan_id):
    rows = state['baseLessons']
    plan = next((p for p in state['plan'] if p['id'] == plan_id), None)
    if not plan or not plan['teacherIds'] or plan.get('syncGroup'):
        return []
    key = model.lesson_key(plan)
    planned_rows = [l for l in rows if model.lesson_key(l) == key]
    missing = plan['hours'] - len(planned_rows)
    pair = any((c, plan['subjectId']) in model.paired_subjects(state) for c in plan['classIds'])
    count = min(missing, 2 if pair else 1)
    if count <= 0:
        return []
    index = model.indexes(state)
    teacher_times = {tid: defaultdict(set) for tid in plan['teacherIds']}
    pupil_times = defaultdict(set)
    subjects = defaultdict(set)
    rooms_busy = set()
    for row in rows:
        day, period = row['day'], row['period']
        for tid in teacher_times.keys() & set(row['teacherIds']):
            teacher_times[tid][day].add(period)
        for cid in row['classIds']:
            for group in model.student_groups(row, cid):
                pupil_times[day, cid, group].add(period)
                if row['subjectId'] == plan['subjectId']:
                    subjects[day, cid, group].add(period)
        rooms_busy.update((day, period, ident) for ident in row['roomIds'])
    for tid, times in teacher_times.items():
        norm = index['teachers'][tid].get('weeklyTarget')
        if norm is not None and sum(map(len, times.values())) + count > norm:
            return []
    rooms = [plan['roomIds']] if plan['roomIds'] else []
    if len(plan['teacherIds']) == 1:
        rooms.extend([r['id']] for r in sorted(state['rooms'], key=lambda row: (assembly_hall(row), row['name']))
                     if not r.get('archived') and r.get('usePolicy', 'general') == 'general')
    if not plan['roomIds']:
        rooms.append([])
    result = []
    for day in range(5):
        external = occupancy(state, day)
        groups = [(day, cid, group) for cid in plan['classIds'] for group in model.student_groups(plan, cid)]
        if any(len(times[day]) + count > index['teachers'][tid].get('maxDaily', 8)
               or not times[day] and sum(bool(p) for p in times.values()) >= index['teachers'][tid].get('maxDays', 5)
               for tid, times in teacher_times.items()):
            continue
        if any(len(pupil_times[group]) + count > index['classes'][group[1]].get('maxDaily', 8)
               or len(subjects[group]) + count > plan.get('maxPerDay', 2) for group in groups):
            continue
        for period in range(1, min(8, len(state['school']['bells'])) - count + 2):
            times = set(range(period, period + count))
            if any(times & occupied[day] for occupied in teacher_times.values()) or any(
                    times & pupil_times[group] for group in groups):
                continue
            if pair and count == 1 and not any(l['day'] == day and abs(l['period'] - period) == 1
                                              for l in planned_rows):
                continue
            proposed = [from_plan(plan, day, p) for p in sorted(times)]
            for room_ids in rooms:
                if all(choose_rooms(state, index, lesson, [room_ids], rooms_busy, external)
                       for lesson in proposed):
                    gaps = sum(len(model.gap_slots(pupil_times[group] | times)) - len(model.gap_slots(pupil_times[group]))
                               for group in groups)
                    result.append((gaps, {'day': day, 'period': period, 'count': count, 'roomIds': room_ids}))
                    break
    result.sort(key=lambda row: (row[0], row[1]['day'], row[1]['period']))
    return [slot for _, slot in result]


def _placement_block(state, rows, lesson):
    pair = model.paired_subjects(state)
    if not any((c, lesson['subjectId']) in pair for c in lesson['classIds']):
        return [lesson]
    same = sorted((l for l in rows if l['day'] == lesson['day'] and model.lesson_key(l) == model.lesson_key(lesson)),
                  key=lambda l: (l['period'], l['id']))
    blocks, _ = subject_blocks(same, True)
    return next((block for block in blocks if lesson in block), [lesson])


def placement(state, body, day, period):
    """Apply a move, an exchange or a placement from the plan to one week."""
    rows = state['baseLessons']
    by_id = {l['id']: l for l in rows}
    room_ids = body.get('roomIds')
    if room_ids is not None and (not isinstance(room_ids, list) or any(not isinstance(r, str) for r in room_ids)
                                 or len(set(room_ids)) != len(room_ids) or set(room_ids) - {r['id'] for r in state['rooms']}):
        raise ValueError('Выберите кабинеты из справочника.')
    locked = body.get('locked')
    if locked is not None and type(locked) is not bool:
        raise ValueError('Укажите, нужно ли закрепить урок.')
    plan_id, lesson_id, target_id = (body.get(key) for key in ('planId', 'lessonId', 'targetId'))
    if any(value is not None and not isinstance(value, str) for value in (plan_id, lesson_id, target_id)):
        raise ValueError('Выберите занятие в сетке или из учебного плана.')
    remove = body.get('remove', False)
    if type(remove) is not bool or remove and (target_id or plan_id):
        raise ValueError('Выберите отдельное действие для занятия.')
    old_errors = {(r['code'], r['message'], tuple(sorted(r['lessonIds']))) for r in model.issues(state, rows)
                  if r['level'] == 'error'}
    if plan_id:
        if lesson_id or target_id:
            raise ValueError('Выберите свободную клетку для нового занятия.')
        plan = next((p for p in state['plan'] if p['id'] == plan_id), None)
        if not plan:
            raise ValueError('Назначение в учебном плане больше не найдено.')
        if not plan['teacherIds']:
            raise ValueError('Сначала назначьте преподавателя в учебном плане.')
        pair = any((c, plan['subjectId']) in model.paired_subjects(state) for c in plan['classIds'])
        needed = plan['hours'] - sum(model.lesson_key(row) == model.lesson_key(plan) for row in rows)
        count = min(needed, 2 if pair else 1)
        if count <= 0:
            raise ValueError('Все уроки по этому назначению уже расставлены.')
        changed = [from_plan(plan, day, period + i) for i in range(count)]
        if room_ids is not None:
            for lesson in changed:lesson['roomIds'] = room_ids
        if locked:
            for lesson in changed:lesson['locked'] = True
        after = rows + changed
    else:
        source = by_id.get(lesson_id)
        other = by_id.get(target_id)
        if not source or target_id and not other or other is source:
            raise ValueError('Урок для перестановки больше не найден. Обновите сетку.')
        block = _placement_block(state, rows, source)
        partner = _placement_block(state, rows, other) if other else []
        if partner and (len(partner) != len(block) or any(l in block for l in partner)
                        or (other['day'], other['period']) != (day, period)):
            raise ValueError('Пару можно переставить целиком на свободные уроки или обменять на другую пару.')
        moving = (day, period) != (source['day'], source['period']) or bool(partner)
        if (moving or remove or room_ids is not None and room_ids != source['roomIds']) and any(
                row.get('locked') for row in block + partner):
            raise ValueError('Сначала снимите закрепление с переносимого занятия.')
        changed = []
        if not remove:
            offset = period - source['period']
            changed = [{**row, 'day': day, 'period': row['period'] + offset} for row in block]
            if room_ids is not None:
                # The editor changes the room for the entire moved block.
                for row in changed:
                    old_exceptions = row.get('roomExceptions', [])
                    row.update(roomIds=room_ids, roomExceptions=[r for r in old_exceptions if r in room_ids])
            if locked is not None:
                for row in changed:row['locked'] = locked
            if other:
                offset = source['period'] - other['period']
                changed.extend({**row, 'day': source['day'], 'period': row['period'] + offset} for row in partner)
        ids = {l['id'] for l in block + partner}
        after = [l for l in rows if l['id'] not in ids] + changed

    bad = [row['message'] for row in model.issues(state, after) if row['level'] == 'error'
           and (row['code'], row['message'], tuple(sorted(row['lessonIds']))) not in old_errors]
    if bad:
        raise ValueError(' '.join(dict.fromkeys(bad[:4])))
    if any(not model.slot_feasible(state, row, row['day'], row['period']) for row in changed):
        raise ValueError('Выбранное место нарушает доступность учителя, класса, кабинета или правило предмета.')
    index = model.indexes(state)
    for tid in {t for lesson in changed for t in lesson['teacherIds']}:
        teacher = index['teachers'][tid]
        previous = [l for l in rows if tid in l['teacherIds']]
        current = [l for l in after if tid in l['teacherIds']]
        norm = teacher.get('weeklyTarget')
        if norm is not None and len(current) > max(norm, len(previous)):
            raise ValueError(f"{teacher['name']} превышает недельную норму.")
        if len({l['day'] for l in current}) > max(teacher.get('maxDays', 5), len({l['day'] for l in previous})):
            raise ValueError(f"{teacher['name']} превышает число рабочих дней.")
    state['baseLessons'] = sorted(after, key=lambda row: (row['day'], row['period'], row['id']))


def _counterpart(rows, original):
    family = model.lesson_key(original)
    matches = [row for row in rows if model.lesson_key(row) == family]
    same = next((row for row in matches if row['id'] == original['id']), None)
    if same:
        return same
    same_slot = [row for row in matches if (row['day'], row['period']) == (original['day'], original['period'])]
    if len(same_slot) == 1:
        return same_slot[0]
    if len(matches) == 1:
        return matches[0]
    raise ValueError('Не удалось однозначно найти этот урок в сетке. Перенесите его отдельно в этой неделе.')


def place_through_cycle(state, body, day, period):
    weeks = state.get('rotationWeeks')
    if not weeks:
        return placement(state, body, day, period)
    if body.get('planId') or body.get('remove'):
        raise ValueError('Для всех недель можно изменить положение уже расставленного урока.')
    selected = weeks[str(editing_week.get())]
    lesson_id, target_id = body.get('lessonId'), body.get('targetId')
    source = next((row for row in selected if row['id'] == lesson_id), None)
    target = next((row for row in selected if row['id'] == target_id), None)
    if not source or target_id and not target:
        raise ValueError('Урок для перестановки больше не найден.')
    moving = (day, period) != (source['day'], source['period']) or bool(target)
    for week, lessons in sorted(weeks.items()):
        token = editing_week.set(int(week))
        try:
            here = _counterpart(lessons, source)
            partner = _counterpart(lessons, target) if target else None
            location = (day, period) if moving else (here['day'], here['period'])
            work = {**state, 'baseLessons': lessons}
            placement(work, {**body, 'lessonId': here['id'], 'targetId': partner['id'] if partner else None}, *location)
            weeks[week] = work['baseLessons']
        except ValueError as exc:
            raise ValueError(f'Неделя {week}. {exc}') from None
        finally:
            editing_week.reset(token)
    state['baseLessons'] = deepcopy(weeks['1'])
