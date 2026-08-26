"""航路の物理的な制約。

規程文書は無く、ユーザーの実務知識のみが出典。

- 西水路を通れるのは全長233m以下の船舶まで
  （TS岸壁の大型船が「東西」「西東」で港内を西航路に回るのはこのため。
  入航予定159件のTS岸壁14件は233m以下が全て「西」、233m超が全て「東西」「西東」）
- 弥冨ふ頭（岸壁コード D6/D7。旧表記 W-6/W-7）・鍋田ふ頭（T1/T2・T3）は
  全長233m以下なら東・西どちらの航路でも入出港できる。233mを超える場合は
  西水路のみ、かつ各岸壁ごとの上限まで（弥冨のRORO船は265m、鍋田T1/T2は
  300m未満、鍋田T3は240m以下）。鍋田ふ頭はコンテナ船しか入らないため船種は問わない。
"""
from __future__ import annotations

from typing import Optional

from . import berths
from .models import waterways_of

WEST_ROUTE_MAX_LOA = 233.0

# 弥冨ふ頭。岸壁コードは旧 W-6/W-7 から D6/D7 に読み替え済み
# （berths.normalize() が変換するので、ここは変換後のD表記で持つ）
YATOMI_BERTHS = frozenset({"D6", "D7"})
YATOMI_RORO_MAX_LOA = 265.0

NABETA_300_BERTHS = frozenset({"T1", "T2"})
NABETA_300_MAX_LOA = 300.0  # 未満
NABETA_240_BERTHS = frozenset({"T3"})
NABETA_240_MAX_LOA = 240.0  # 以下

# 西水路に岸壁ごとの特例上限があり、東水路は233m超で使えなくなる岸壁
RESTRICTED_BERTHS = YATOMI_BERTHS | NABETA_300_BERTHS | NABETA_240_BERTHS


def _west_limit(norm: str, is_roro: bool) -> tuple[float, bool]:
    """西水路でこの岸壁に入れる上限を (上限m, 上限そのものを含むか) で返す。

    norm は berths.normalize() 済みの岸壁コード。
    """
    if norm in YATOMI_BERTHS and is_roro:
        return YATOMI_RORO_MAX_LOA, True
    if norm in NABETA_300_BERTHS:
        return NABETA_300_MAX_LOA, False
    if norm in NABETA_240_BERTHS:
        return NABETA_240_MAX_LOA, True
    return WEST_ROUTE_MAX_LOA, True


def _limit_clause(limit: float, inclusive: bool) -> str:
    """「全長233m以下の船舶のみ」の部分。inclusive は上限そのものを含むか。"""
    return f"全長{limit:.0f}m{'以下' if inclusive else '未満'}の船舶のみ"


def _target_berths(berth: str) -> tuple[str, ...]:
    """制限を当てる岸壁。港内移動は移動元・移動先の両方が対象になる。

    normalize() を "D57→D7" のような矢印付きの文字列にそのまま掛けると
    どの特例岸壁にも一致せず制限が素通りしてしまうので、必ず区間に割る。
    """
    src, dst = berths.split_berth(berth)
    out: list[str] = []
    for part in (src, dst):
        norm = berths.normalize(part)
        if norm and norm not in out:
            out.append(norm)
    return tuple(out)


def route_feasible(route: str, loa: float, berth: str, is_roro: bool = False) -> Optional[str]:
    """航路がLOA・岸壁に対して物理的に成立するか。不可なら理由文字列、可なら None。"""
    # 制限がかかるのは水路なので、航路コードの文字ではなく水路で見る。
    # 「西東」の TS2 302m を文字で見ると西航路の233m制限に引っかかるが、
    # この船はまさに233mを超えるから西水路を避けて東水路へ回っている。
    legs = waterways_of(route)

    targets = _target_berths(berth)

    # 西水路の特例（弥冨のRORO265m、鍋田の300m未満など）はその岸壁に付くので、
    # 港内移動では両端のうち一方でも通せるなら可とする。
    # 例 I6→D6 のRORO250mは、西水路側にあるのが弥冨のD6なので通す。
    if "西" in legs:
        limits = [_west_limit(n, is_roro) for n in targets]
        if not any(loa <= lim if inc else loa < lim for lim, inc in limits):
            lim, inc = max(limits, key=lambda li: (li[0], li[1]))
            return f"西水路は{_limit_clause(lim, inc)}航行できます（全長{loa:.0f}m）"

    for norm in targets:
        if "東" in legs and norm in RESTRICTED_BERTHS and loa > WEST_ROUTE_MAX_LOA:
            return (
                f"{norm} への東水路は{_limit_clause(WEST_ROUTE_MAX_LOA, True)}利用できます"
                f"（全長{loa:.0f}m）。これを超える場合は西水路を使ってください"
            )

    return None
