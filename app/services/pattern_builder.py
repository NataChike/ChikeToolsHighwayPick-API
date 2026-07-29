"""手順4: 一覧化したICから、入口・出口の全組み合わせパターンを生成する"""
from itertools import combinations


def build_ic_pairs(interchanges: list[dict]) -> list[tuple[dict, dict]]:
    """
    ルート通過順(order昇順)のICリストから、entry.order < exit.order となる
    全ペアを生成する。
    例: A, B, C の場合 -> (A,B), (A,C), (B,C)
    """
    ordered = sorted(interchanges, key=lambda x: x["order"])
    return list(combinations(ordered, 2))
