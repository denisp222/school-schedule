"""Rearrange permanent lessons around an explicitly chosen place."""

from collections import Counter, defaultdict
from itertools import product

from . import model
from .annual_edit import proposed_placement, subject_blocks, verify_placement
from .commitments import occupancy
from .room_policy import assembly_hall
from .rotation import editing_week
from .search_policy import configure


def resources(row):
    yield from (('teachers', t, 0) for t in row['teacherIds'])
    yield from (('rooms', r, 0) for r in row['roomIds'])
    yield from (('classes', c, g) for c in row['classIds'] for g in model.student_groups(row, c))


def pupil_gaps(rows):
    times = defaultdict(set)
    for row in rows:
        for cid in row['classIds']:
            for group in model.student_groups(row, cid):
                times[cid, group, row['day']].add(row['period'])
    return {key: len(model.gap_slots(periods)) for key, periods in times.items()}


def new_gaps(before, after):
    initial = pupil_gaps(before)
    return sum(max(0, count - initial.get(key, 0)) for key, count in pupil_gaps(after).items())


def _blocks(state, rows, requested_blocks):
    fixed = {row['id'] for block in requested_blocks for row in block}
    pairs = model.paired_subjects(state)
    by_day = defaultdict(list)
    for row in rows:
        if row['id'] not in fixed:
            by_day[row['day'], model.lesson_key(row)].append(row)
    for lessons in by_day.values():
        sample = lessons[0]
        pair = any((c, sample['subjectId']) in pairs for c in sample['classIds'])
        blocks, singles = subject_blocks(sorted(lessons, key=lambda row: row['period']), pair)
        yield from blocks
        yield from ([row] for row in singles)
    yield from requested_blocks


def _room_options(state, index, block, allow_changes):
    original = [row['roomIds'] for row in block]
    yield original
    if not allow_changes or any(len(row['teacherIds']) != 1 or len(row['roomIds']) != 1 for row in block):
        return
    teacher_id = block[0]['teacherIds'][0]
    home = index['teachers'][teacher_id].get('homeroomRoomId')
    rooms = sorted(state['rooms'], key=lambda r: (assembly_hall(r), r['id'] != home, r['name'], r['id']))
    for room in rooms:
        if not room.get('archived') and room.get('usePolicy', 'general') == 'general':
            alternative = [[room['id']] for _ in block]
            if alternative != original:
                yield alternative


def _solve(state, requested_blocks, days, *, flexible, strict, limit, required_rooms):
    from ortools.sat.python import cp_model
    from .academic import effective_plan

    before = state['baseLessons']
    ix = model.indexes(state)
    external = {day: occupancy(state, day) for day in days}
    requested = [row for block in requested_blocks for row in block]
    requested_ids = {row['id'] for row in requested}
    previous = {row['id']: row for row in before}
    periods = min(8, len(state['school']['bells']))
    blocks = _blocks(state, before, requested_blocks)
    active = [block for block in blocks if block[0]['id'] in requested_ids or
              block[0]['day'] in days and not any(l.get('locked') for l in block)]
    moving_ids = {row['id'] for block in active for row in block}
    fixed = [row for row in before if row['id'] not in moving_ids]
    fixed_slots = {(kind, ident, group, row['day'], row['period'])
                   for row in fixed for kind, ident, group in resources(row)}
    original_slots = {(kind, ident, group, row['day'], row['period'])
                      for row in before for kind, ident, group in resources(row)}
    plan = effective_plan(state, None)
    by_key = {model.lesson_key(row): row for row in plan}
    sync = defaultdict(lambda: defaultdict(list))
    positions = {row['id']: row['day'] * 12 + row['period'] for row in fixed}
    options = []
    slots, subject_slots = defaultdict(list), defaultdict(list)
    cp = cp_model.CpModel()
    move_cost, room_cost, hall_cost, distance = [], [], [], []

    for block in active:
        first = block[0]
        pinned = first['id'] in requested_ids
        times = [(first['day'], first['period'])] if pinned else product(sorted(days), range(1, periods - len(block) + 2))
        rooms = list(_room_options(state, ix, block, flexible and first['id'] not in required_rooms))
        candidates = []
        for weekday, first_period in times:
            # Screen teacher/class availability once before trying the rooms.
            if not all(model.slot_feasible(state, row, weekday, first_period + offset, index=ix,
                                           external_slots=external[weekday], check_rooms=False)
                       for offset, row in enumerate(block)):
                continue
            for room_ids in rooms:
                updated = [{**row, 'day': weekday, 'period': first_period + offset,
                            'roomIds': ids} for offset, (row, ids) in enumerate(zip(block, room_ids))]
                for row in updated:
                    if row.get('roomExceptions'):
                        row['roomExceptions'] = [r for r in row['roomExceptions'] if r in row['roomIds']]
                keys = [(kind, ident, group, weekday, row['period'])
                        for row in updated for kind, ident, group in resources(row)]
                if fixed_slots.intersection(keys) or not all(
                        model.slot_feasible(state, row, weekday, row['period'], index=ix, external_slots=external[weekday])
                        for row in updated):
                    continue
                variable = cp.new_bool_var('place')
                for key in keys:
                    slots[key].append(variable)
                for row in updated:
                    old = previous.get(row['id'])
                    if old:
                        displacement = abs(row['day'] - old['day']) * 8 + abs(row['period'] - old['period'])
                        changed_room = row['roomIds'] != old['roomIds']
                        move_cost.append(variable * bool(displacement or changed_room))
                        room_cost.append(variable * changed_room)
                        distance.append(variable * displacement)
                        if changed_room:
                            hall_cost.extend(variable for rid in row['roomIds'] if assembly_hall(ix['rooms'][rid]))
                    for cid in row['classIds']:
                        for grp in model.student_groups(row,cid):
                            subject_slots[cid, grp, weekday, row['subjectId']].append(variable)
                candidates.append((variable, updated))
                cp.add_hint(variable, int(all(model.signature(previous.get(row['id'])) == model.signature(row)
                                              for row in updated)))
        if not candidates:
            return []
        cp.add_exactly_one(v for v, _ in candidates)
        for i, row in enumerate(block):
            positions[row['id']] = sum(v * (ls[i]['day'] * 12 + ls[i]['period']) for v, ls in candidates)
        options.append(candidates)

    for row in [*before, *(l for l in requested if l['id'] not in previous)]:
        line = ix['plan'].get(row.get('planId')) or by_key.get(model.lesson_key(row), {})
        if line.get('syncGroup'):
            sync[line['syncGroup']][line['id']].append(row)
    for plans in sync.values():
        ordered = [sorted(rows, key=lambda l: (l['day'], l['period'])) for rows in plans.values()]
        for simultaneous in zip(*ordered):
            for a, b in zip(simultaneous, simultaneous[1:]):
                cp.add(positions[a['id']] == positions[b['id']])

    for variables in slots.values():
        if len(variables) > 1:
            cp.add_at_most_one(variables)

    initial_gaps = pupil_gaps(before)
    holes = []
    participants = {key[:3] for key in slots.keys() | fixed_slots if key[0] != 'rooms'}
    for kind, ident, group in sorted(participants):
        record = ix[kind][ident]
        working = []
        for day in range(5):
            used = []
            occupied = []
            for period in range(1, periods + 1):
                key = kind, ident, group, day, period
                expr = 1 if key in fixed_slots else sum(slots.get(key, ()))
                used.append(expr)
                if not slots.get(key):
                    occupied.append(expr)
                else:
                    present = cp.new_bool_var('busy')
                    cp.add(present == expr)
                    occupied.append(present)
            old_count = sum((kind, ident, group, day, p) in original_slots for p in range(1, periods + 1))
            cp.add(sum(used) <= max(record.get('maxDaily', 8), old_count))
            if kind == 'teachers':
                flag = cp.new_bool_var('workday')
                cp.add_max_equality(flag, occupied)
                working.append(flag)
            elif day in days:
                gapvars = []
                for i in range(1, periods - 1):
                    left = cp.new_bool_var('earlier')
                    right = cp.new_bool_var('later')
                    hole = cp.new_bool_var('window')
                    cp.add_max_equality(left, occupied[:i])
                    cp.add_max_equality(right, occupied[i+1:])
                    cp.add_max_equality(hole, [0, left + right - occupied[i] - 1])
                    gapvars.append(hole)
                if strict:
                    cp.add(sum(gapvars) <= initial_gaps.get((ident, group, day), 0))
                holes.extend(gapvars)
        if working:
            original_days = {key[3] for key in original_slots if key[:3] == (kind, ident, group)}
            cp.add(sum(working) <= max(record.get('maxDays', 5), len(original_days)))

    def counts(rows):
        return Counter((c, g, row['day'], row['subjectId']) for row in rows
                       for c in row['classIds'] for g in model.student_groups(row, c))
    old_counts, fixed_counts = counts(before), counts(fixed)
    subject_limits = defaultdict(lambda: 2)
    for row in plan:
        for cid in row['classIds']:
            key = cid, row['subjectId']
            subject_limits[key] = max(subject_limits.get(key, 0), row.get('maxPerDay', 2))
    for (cid, group, day, sid), variables in subject_slots.items():
        key = cid, group, day, sid
        cp.add(sum(variables) + fixed_counts[key] <= max(subject_limits[cid, sid], old_counts[key]))

    bound = (len(before) + len(requested) + 1) * 55
    cp.minimize((sum(holes) * (len(before) + 1) + sum(move_cost)) * bound
                + sum(room_cost) * 5 + sum(hall_cost) * 7 + sum(distance))
    solver = cp_model.CpSolver()
    results = []
    for _ in range(limit):
        configure(solver, .35 if flexible else .22)
        if solver.solve(cp) not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            break
        chosen = [next((v, ls) for v, ls in candidates if solver.boolean_value(v)) for candidates in options]
        after = sorted([*fixed, *(row for _, rows in chosen for row in rows)],
                       key=lambda l: (l['day'], l['period'], l['id']))
        changed = [row for row in after if model.signature(previous.get(row['id'])) != model.signature(row)]
        try:
            verify_placement(state, before, after, changed)
        except ValueError:
            pass
        else:
            results.append(after)
        # Alternate times, instead of repeating the same timetable in another room.
        same_time = [v for candidates, (_, picked) in zip(options, chosen)
                     for v, ls in candidates if (ls[0]['day'], ls[0]['period']) == (picked[0]['day'], picked[0]['period'])]
        cp.add(sum(same_time) < len(chosen))
    return results


def rearrangements(state, body, day, period, week=1, limit=3):
    return batch_rearrangements(state, [(body, day, period)], week=week, limit=limit)


def batch_rearrangements(state, requests, week=1, limit=3):
    token = editing_week.set(week)
    try:
        before = state['baseLessons']
        previous = {row['id']: row for row in before}
        requested = []
        pinned = {}
        rooms = set()
        days = set()
        for body, day, period in requests:
            _, block = proposed_placement(state, {**body, 'targetId': None}, day, period)
            for row in block:
                ident = row['id']
                if ident in pinned:
                    raise ValueError('Один урок указан в двух переносах. Оставьте для него одно место.')
                pinned[ident] = row
                if body.get('roomIds') is not None or row.get('locked'):
                    rooms.add(ident)
                days.add(row['day'])
                if ident in previous:
                    days.add(previous[ident]['day'])
            if block:
                requested.append(block)
        if not pinned:
            return []
        if len(requests)>1:
            direct = [row for row in before if row['id'] not in pinned] + list(pinned.values())
            try:
                verify_placement(state,before,direct,pinned.values())
            except ValueError:
                pass
            else:
                if not new_gaps(before,direct):
                    return [sorted(direct,key=lambda row:(row['day'],row['period'],row['id']))]
        found = []
        for flexible, strict in ((False, True), (True, True), (False, False), (True, False)):
            if found and not strict:
                break
            options = _solve(state, requested, days, flexible=flexible, strict=strict, limit=limit,
                             required_rooms=rooms)
            for option in options:
                signature = tuple((row['id'],row['day'],row['period']) for row in option)
                if all(signature != tuple((row['id'],row['day'],row['period']) for row in saved) for saved in found):
                    found.append(option)
            if len(found) >= limit or found and not strict:
                break
        return sorted(found,key=lambda after:(new_gaps(before,after),len(model.diff_lessons(before,after))))[:limit]
    finally:
        editing_week.reset(token)
