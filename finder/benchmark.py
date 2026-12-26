"""Validate historical routes against the independently published benchmark metadata."""


# The benchmark's original simulator names these vanilla ending triggers.
# FinderBridge reports actual chapter completion instead of the trigger name.
_NATIVE_ENDINGS = {
    ('2A', 'end_6'): 'end_oldsite_awake',
    ('3A', 'roof07'): 'CS03_Ending',
    ('7A', 'g-03'): 'ch7_summit',
}


def reference_end(chapter, end, replay):
    if (end == ['cutscene', 'Celeste.Level.Complete'] and replay.get('terminal') is True
            and (chapter, replay.get('room')) in _NATIVE_ENDINGS):
        return ['cutscene', _NATIVE_ENDINGS[chapter, replay['room']]]
    return end


def replay_mismatches(clock, end, death, expected_clock, expected_end):
    errors = []
    if clock != expected_clock:
        errors.append(f'计时 (clock) 应为 {expected_clock}，实际 {clock}')
    if end != expected_end:
        errors.append(f'终点 (end) 应为 {expected_end!r}，实际 {end!r}')
    if death is not None:
        errors.append(f'应当无死亡，实际死在第 {death} 帧')
    return errors


def baseline_mismatches(problem, clock, end, death, rooms):
    errors = replay_mismatches(clock, end, death, problem['clock'], problem['end'])
    first, last = problem['room_index']
    if not 0 <= first <= last < len(rooms):
        errors.append(f'房间范围 (room_index) 应为 {first}–{last}，实际只记录了 {len(rooms)} 间')
    elif rooms[first:last + 1] != problem['rooms']:
        errors.append(f"房间 (rooms) {first}–{last} 应为 {problem['rooms']!r}，实际 {rooms[first:last + 1]!r}")
    return errors
