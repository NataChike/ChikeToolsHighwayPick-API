"""Nested IC candidate sets; tariff-boundary JCTs are kept by the caller."""
from typing import Literal

SearchLevel = Literal['fast', 'standard', 'detailed', 'all']
LEVEL_LABELS = {'fast': '速さ優先', 'standard': '標準', 'detailed': '詳しく', 'all': 'すべて比較'}

# ========================================
# 検索レベルを基に検索対象のICを絞る
# ========================================
def select_endpoint_indices(count, level, entrance_indices, exit_indices):
    if level not in LEVEL_LABELS:
        raise ValueError('未対応の検索の詳しさです。')
    if level == 'all':
        return list(range(count))
    # Keep both ends and the first/last usable directional access points.
    selected = set(range(min(2, count))) | set(range(max(0, count - 2), count))
    selected.update(list(entrance_indices)[:2])
    selected.update(list(exit_indices)[-2:])
    # More detail always includes every IC used at the preceding level.
    for step in {'fast': (4,), 'standard': (4, 3), 'detailed': (4, 3, 2)}[level]:
        selected.update(range(0, count, step))
    return sorted(selected)


def directional_pair_count(endpoints):
    entries = pairs = 0
    for _, points in endpoints:
        if points['exits']:
            pairs += entries
        if points['entrances']:
            entries += 1
    return pairs
