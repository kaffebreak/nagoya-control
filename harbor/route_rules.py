"""航路の物理的な制約。

規程文書は無く、ユーザーの実務知識のみが出典。

- 西航路を航行できるのは全長233m以下の船舶まで
- 弥冨ふ頭（W-6/W-7）・鍋田ふ頭（T1/T2・T3）は全長233m以下なら東・西どちらの
  航路でも入出港できる。233mを超える場合は西航路のみ、かつ各岸壁ごとの上限まで
  （弥冨のRORO船は265m、鍋田T1/T2は300m未満、鍋田T3は240m以下）。
  鍋田ふ頭はコンテナ船しか入らないため船種は問わない。
"""
from __future__ import annotations

from typing import Optional

from . import berths

WEST_ROUTE_MAX_LOA = 233.0

YATOMI_BERTHS = frozenset({"W-6", "W-7"})
YATOMI_RORO_MAX_LOA = 265.0

NABETA_300_BERTHS = frozenset({"T1", "T-1", "T2", "T-2"})
NABETA_300_MAX_LOA = 300.0  # 未満
NABETA_240_BERTHS = frozenset({"T3", "T-3"})
NABETA_240_MAX_LOA = 240.0  # 以下

# 西航路に岸壁ごとの特例上限があり、東航路は233m超で使えなくなる岸壁
RESTRICTED_BERTHS = YATOMI_BERTHS | NABETA_300_BERTHS | NABETA_240_BERTHS


def _west_limit(berth: str, is_roro: bool) -> tuple[float, bool]:
    """西航路でこの岸壁に入れる上限を (上限m, 上限そのものを含むか) で返す。"""
    norm = berths.normalize(berth)
    if norm in YATOMI_BERTHS and is_roro:
        return YATOMI_RORO_MAX_LOA, True
    if norm in NABETA_300_BERTHS:
        return NABETA_300_MAX_LOA, False
    if norm in NABETA_240_BERTHS:
        return NABETA_240_MAX_LOA, True
    return WEST_ROUTE_MAX_LOA, True


def route_feasible(route: str, loa: float, berth: str, is_roro: bool = False) -> Optional[str]:
    """航路がLOA・岸壁に対して物理的に成立するか。不可なら理由文字列、可なら None。"""
    legs = [c for c in route if c in "東西北"]

    if "西" in legs:
        limit, inclusive = _west_limit(berth, is_roro)
        ok = loa <= limit if inclusive else loa < limit
        if not ok:
            cmp = "以下" if inclusive else "未満"
            return f"西航路は全長{limit:.0f}m{cmp}の船舶のみ航行できます（全長{loa:.0f}m）"

    if (berths.normalize(berth) in RESTRICTED_BERTHS and "東" in legs
            and loa > WEST_ROUTE_MAX_LOA):
        return (
            f"この岸壁への東航路は全長{WEST_ROUTE_MAX_LOA:.0f}m以下の船舶のみ"
            f"利用できます（全長{loa:.0f}m）。233mを超える場合は西航路を使ってください"
        )

    return None
