"""Queue-position estimators.

Each one tracks the size ahead of a resting order from three signals at its price and side:
size that traded, size that was canceled, and size that was added. The Oracle classes also
need L4 data and are used only to measure how much each unknown matters.
"""
from collections import deque
from math import log1p

JUMP_MS = 400  # the ALO priority window in Hyperliquid's docs (for-developers/api/priority-fees)


def by_position(weight):
    """Chance that a cancel was ahead, from where the order sits: f(ahead) / (f(ahead) + f(behind))."""
    def chance(ahead, behind):
        a, b = weight(ahead), weight(behind)
        return a / (a + b) if a + b > 0 else 0.0
    return chance


POWER_2 = by_position(lambda x: x * x)
RULES = {
    'cancels_behind': lambda ahead, behind: 0.0,
    'proportional': by_position(lambda x: x),
    'power_2': POWER_2,
    'power_3': by_position(lambda x: x ** 3),
    'log': by_position(log1p),
    'cancels_ahead': lambda ahead, behind: 1.0,
}


class RecentAdds:
    """Up to 32 add sizes seen since tracking began and not yet matched by a cancel of the same size."""
    def __init__(self):
        self.sizes = deque(maxlen=32)

    def add(self, size):
        self.sizes.append(round(size, 6))  # order sizes have at most 5 decimals

    def take(self, size):
        size = round(size, 6)
        if size in self.sizes:
            self.sizes.remove(size)
            return True
        return False


class Estimator:
    """`chance` is a rule from RULES. `matched` and `unmatched` replace it for cancels that do or
    do not match a recent add. `jump` is the share of new size counted as ahead in the first 400 ms."""
    def __init__(self, ahead, own, chance=None, matched=None, unmatched=None, jump=0.0):
        self.ahead, self.own = ahead, own
        self.chance, self.matched, self.unmatched, self.jump = chance, matched, unmatched, jump

    def clamp(self, total):
        self.ahead = min(max(self.ahead, 0.0), max(0.0, total - self.own))

    def trade(self, size, total):
        self.ahead -= size
        self.clamp(total)

    def cancel(self, size, total_before, total, is_match, was_ahead=None):
        if is_match and self.matched is not None:
            p = self.matched
        elif self.unmatched is not None:
            p = self.unmatched
        else:
            p = self.chance(self.ahead, max(0.0, total_before - self.own - self.ahead))
        self.ahead -= p * size
        self.clamp(total)

    def add(self, size, total, age_ms, was_ahead=None):
        if self.jump and age_ms < JUMP_MS:
            self.ahead += self.jump * size
            self.clamp(total)


class Oracle(Estimator):
    """Told where every cancel was, where every add landed, or both. Uses power 2 for cancels it is not told about."""
    def __init__(self, ahead, own, cancels=False, adds=False):
        super().__init__(ahead, own, POWER_2)
        self.cancels, self.adds = cancels, adds

    def cancel(self, size, total_before, total, is_match, was_ahead=None):
        if not self.cancels:
            return super().cancel(size, total_before, total, False)
        self.ahead -= size * was_ahead
        self.clamp(total)

    def add(self, size, total, age_ms, was_ahead=None):
        if self.adds:
            self.ahead += size * was_ahead
            self.clamp(total)


def build(ahead, own, fit, oracles):
    """Every estimator for one order, starting from its true size ahead."""
    made = {name: Estimator(ahead, own, rule) for name, rule in RULES.items()}
    made['size_match'] = Estimator(ahead, own, None, fit['matched'], fit['unmatched'])
    made['size_match_power_2'] = Estimator(ahead, own, POWER_2, fit['matched'])
    made['power_2_jump'] = Estimator(ahead, own, POWER_2, jump=fit['jump'])
    if oracles:
        made['true_adds'] = Oracle(ahead, own, adds=True)
        made['true_cancels'] = Oracle(ahead, own, cancels=True)
        made['true_cancels_and_adds'] = Oracle(ahead, own, cancels=True, adds=True)
    return made
