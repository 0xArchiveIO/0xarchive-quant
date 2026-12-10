"""Target selection, level projection and trace for the verified full replay."""
from collections import Counter, defaultdict
from hashlib import sha256
import json

from replay import Book, GapError, ZERO, dec, event_key, level_of, millis, ordered_blocks, utc

FIELDS = ('timestamp', 'block_number', 'seq', 'oid', 'coin', 'side', 'price', 'diff_type',
          'new_size', 'insert_before')
AHEAD = {'add_ahead_alo', 'cancel_ahead', 'fill_ahead', 'partial_fill_ahead', 'size_change_ahead'}
RULE = ('Fresh NEW in the first half, still resting at its side’s touch at the end of its join block; '
        'fully filled as maker in a later block without a target reprice or unaccounted size change; '
        'native level order exact at all checkpoints. Among candidates showing an ALO insert, a cancel and a maker fill '
        'ahead, most ahead-changing events wins, then earliest (join block, seq, oid).')


def snapshot_rows(level, queue):
    side, price = level
    return [{'oid': oid, 'side': side, 'price': str(price), 'size': str(qty)} for oid, qty in queue.items()]


class Capture:
    def __init__(self, halfway, side):
        self.halfway, self.side = halfway, side
        self.events = defaultdict(list)
        self.reductions = []
        self.fresh = []
        self.joins = {}
        self.block_times = {}
        self.raw_blocks = []
        self.api_checkpoints = {}

    def initialize(self, block, book):
        self.start_block = block
        self.initial = {level: dict(queue) for level, queue in book.levels.items()}

    def record(self, row, old_level, old_size, new_size, was_seen):
        level = level_of(row)
        kind = row['diff_type']
        if kind == 'new':
            if old_level is not None and old_level != level:
                self.events[old_level].append(dict(row, side=old_level[0], price=str(old_level[1]),
                                                   diff_type='remove', new_size=None, insert_before=None,
                                                   projected_reprice_out=True))
            self.events[level].append(row)
            if not was_seen and millis(row['timestamp']) < self.halfway and (not self.side or level[0] == self.side):
                self.fresh.append(row)
            return
        if old_level is not None and old_level != level:
            level = old_level
            row = dict(row, side=level[0], price=str(level[1]))
        self.events[level].append(row)
        if old_size > new_size:
            self.reductions.append((row, old_size - new_size))

    def after_block(self, block, rows, book):
        self.raw_blocks.append((block, rows))
        self.block_times[block] = max(millis(row['timestamp']) for row in rows)
        if self.fresh:
            touch = {side: book.touch(side) for side in {row['side'] for row in self.fresh}}
            for row in self.fresh:
                level = level_of(row)
                if book.locations.get(row['oid']) == level and level[1] == touch[level[0]]:
                    self.joins[row['oid']] = row
            self.fresh.clear()


def level_stats(queue, oid):
    sizes = []
    for resting, quantity in queue.items():
        if resting == oid:
            return len(sizes), sum(sizes, ZERO), quantity
        sizes.append(quantity)
    return 0, ZERO, ZERO


def relation(queue, oid, target):
    for resting in queue:
        if resting == oid:
            return 'ahead'
        if resting == target:
            return 'behind'
    raise GapError(f'both oid {oid} and target {target} missing while classifying queue')


def follow(capture, join, fill, matched):
    """Per-sequence queue accounting; published depth samples are block closes only."""
    level, target = level_of(join), join['oid']
    initial = snapshot_rows(level, capture.initial.get(level, {}))
    book = Book.from_snapshot(initial)
    trace, frames, used = [], [], []
    for block, group in ordered_blocks(capture.events[level]):
        if block > fill['block_number']:
            break
        for row in group:
            oid, key = row['oid'], event_key(row)
            queue = book.levels.get(level, {})
            old = queue.get(oid, ZERO)
            active = event_key(join) < key <= event_key(fill)
            prior = relation(queue, oid, target) if active and oid != target and old else None
            book.apply(row)
            queue = book.levels.get(level, {})
            new = queue.get(oid, ZERO)
            used.append(row)
            maker = matched.get(key, ZERO)
            kind = None
            if key == event_key(join):
                kind = 'join'
            elif active and oid == target:
                if row['diff_type'] == 'new' or old - new != maker:
                    return None  # target was modified, canceled or repriced
                if maker:
                    kind = 'target_partial_fill' if new else 'target_fill'
            elif active and (old or new):
                after = relation(queue, oid, target) if new else None
                where = prior or after
                if row.get('projected_reprice_out'):
                    kind = f'reprice_out_{where}'
                elif row['diff_type'] == 'new' and old:
                    kind = f'reprice_{prior}_to_{after}'
                elif not old:
                    kind = 'add_ahead_alo' if after == 'ahead' else 'add_behind'
                elif maker and maker == old - new:
                    kind = f'partial_fill_{where}' if new else f'fill_{where}'
                elif maker:
                    kind = f'mixed_reduction_{where}'
                elif not new:
                    kind = f'cancel_{where}'
                elif old != new:
                    kind = f'size_change_{where}'
            if kind:
                n, ahead, _ = level_stats(queue, target)
                trace.append({'block_number': block, 'seq': row['seq'], 'timestamp': utc(millis(row['timestamp'])),
                              'event_kind': kind, 'oid': oid, 'size': str(new), 'prior_size': str(old),
                              'maker_size': str(maker), 'orders_ahead': n, 'size_ahead': str(ahead),
                              'level_total_size': str(sum(queue.values(), ZERO))})
        if block >= join['block_number']:
            _, ahead, own = level_stats(book.levels.get(level, {}), target)
            frames.append((block, capture.block_times[block], ahead, own, sum(book.levels.get(level, {}).values(), ZERO)))
    if not trace or trace[-1]['event_kind'] != 'target_fill':
        return None
    score = sum(r['event_kind'] in AHEAD or ('ahead' in r['event_kind'] and 'reprice' in r['event_kind'])
                or r['event_kind'] == 'mixed_reduction_ahead' for r in trace)
    return {'join': join, 'fill': fill, 'trace': trace, 'frames': frames, 'events': used,
            'initial': initial, 'end_queue': book.levels.get(level, {}), 'score': score}


def candidates(capture, matched, bad_levels):
    result = []
    eligible = 0
    projection_gaps = 0
    for fill, delta in capture.reductions:
        oid, key = fill['oid'], event_key(fill)
        join = capture.joins.get(oid)
        if (join is None or key[0] <= join['block_number'] or level_of(fill) != level_of(join)
                or fill['diff_type'] == 'update' and dec(fill['new_size']) > 0 or matched.get(key) != delta):
            continue
        eligible += 1
        if level_of(join) in bad_levels:
            continue
        try:
            candidate = follow(capture, join, fill, matched)
        except GapError:
            # The full book has already validated these IDs; the level-only
            # fixture can't independently carry their off-level history.
            projection_gaps += 1
            continue
        if candidate is not None:
            result.append(candidate)
    informative = [c for c in result if {'add_ahead_alo', 'cancel_ahead'} <= event_counts(c).keys()
                   and {'fill_ahead', 'partial_fill_ahead'} & event_counts(c).keys()]
    informative.sort(key=lambda c: (-c['score'], event_key(c['join']), c['join']['oid']))
    return informative, {'touch_joins': len(capture.joins), 'maker_final_removals_at_join_level': eligible,
                         'excluded_for_nonlocal_fixture_context': projection_gaps,
                         'candidates_after_periodic_level_verification': len(result),
                         'ranked_candidates': len(informative)}


def digest(events):
    return sha256(json.dumps(events, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def make_fixture(capture, winner, end_queue, symbol, start, end):
    level = level_of(winner['join'])
    events = [{k: v for k, v in row.items() if k in FIELDS or k == 'projected_reprice_out'} for row in winner['events']]
    return {'symbol': symbol, 'side': level[0], 'price': str(level[1]), 'target_oid': winner['join']['oid'],
            'start_timestamp': utc(start), 'start_block': capture.start_block, 'start_queue': winner['initial'],
            'end_timestamp': utc(end), 'end_block': winner['fill']['block_number'],
            'event_count': len(events), 'event_sha256': digest(events), 'events': events,
            'expected_end_queue': snapshot_rows(level, end_queue)}


def verify_fixture(fixture):
    events = fixture['events']
    if len(events) != fixture['event_count'] or digest(events) != fixture['event_sha256']:
        raise GapError('fixture event count or digest mismatch')
    book = Book.from_snapshot(fixture['start_queue'])
    for block, group in ordered_blocks(events):
        if not fixture['start_block'] < block <= fixture['end_block']:
            raise GapError('fixture event outside its checkpoint blocks')
        for row in group:
            book.apply(row)
    level = fixture['side'], dec(fixture['price'])
    actual = snapshot_rows(level, book.levels.get(level, {}))
    if list((r['oid'], dec(r['size'])) for r in actual) != [
            (r['oid'], dec(r['size'])) for r in fixture['expected_end_queue']]:
        raise GapError('fixture target-level checkpoint mismatch (membership, size or order)')
    return actual


def event_counts(winner):
    return dict(sorted(Counter(r['event_kind'] for r in winner['trace']).items()))
