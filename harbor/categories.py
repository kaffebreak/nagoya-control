"""船の航行内容 → 管制間隔基準表の行/列区分。

基準表は 24行 × 21列 の非対称行列で、行（先船）と列（後船）で区分が異なる:

    行にのみ存在する区分        列での扱い
    ------------------------    ------------------------
    入港/出港「東(L,K岸壁)」    「東」に統合
    港内移動「木材⇒北」          「木材・U岸・金⇒北」に統合
    港内移動「U岸・金⇒北」       同上

そのため row() と col() の2つの関数を用意する。

航路列の解読（README「航路コードの解読」参照）:
  ・航路列には東/西/北の水路レグしか現れない。金城のレグは岸壁から導出する。
    例 入港/西/D78 は基準表の「西⇒金」（suiro.txt が「西水路→金城水域→78番」と明示）
  ・「東西」「西東」は TS岸壁の大型船のみに出現し、基準表の「東(TS岸壁)」に対応する。
"""
from __future__ import annotations

from . import berths
from .models import (
    ARRIVAL, DEPARTURE, MOVE, G_ARRIVAL, G_DEPARTURE, G_MOVE,
    Category, Classified, Vessel,
)

ROW = "row"
COL = "col"


def _sized(base: str, v: Vessel) -> str:
    return f"{base}({v.size_class})"


def _unknown(msg: str) -> Classified:
    return Classified(None, reason=msg, unknown=True)


def classify(v: Vessel, axis: str) -> Classified:
    """axis は ROW（先船として）または COL（後船として）。"""
    if v.kind == ARRIVAL:
        return _arrival(v, axis)
    if v.kind == DEPARTURE:
        return _departure(v, axis)
    if v.kind == MOVE:
        return _move(v, axis)
    return _unknown(f"未知の航行種別: {v.kind!r}")


def row(v: Vessel) -> Classified:
    return classify(v, ROW)


def col(v: Vessel) -> Classified:
    return classify(v, COL)


# --------------------------------------------------------------------- 入港
def _arrival(v: Vessel, axis: str) -> Classified:
    ways = v.waterways
    if not ways:
        return _unknown(f"航路を解釈できません: {v.route!r}")
    area = berths.area_of(v.berth_to)
    if area == berths.UNKNOWN:
        return _unknown(f"岸壁 {v.berth_to!r} のエリアが未登録です")

    entry = ways[0]

    # TS岸壁へ東水路経由で入る大型船（航路 "東西"）
    if area == berths.TS and "東" in ways:
        return Classified(Category(G_ARRIVAL, "東(TS岸壁)"))

    # 金城水域が終点なら「⇒金」を優先する。
    # 北水路を経由する場合でも、基準表は起終点が金城の交通を金の区分で扱う
    # （そうでなければ「東⇒金」の行に該当する船が存在しなくなる）。
    if area == berths.KINJO:
        if entry == "東":
            return Classified(Category(G_ARRIVAL, "東⇒金"))
        if entry == "西":
            return Classified(Category(G_ARRIVAL, "西⇒金"))

    if "北" in ways and entry in ("東", "西"):
        if entry == "東":
            return Classified(Category(G_ARRIVAL, _sized("東⇒北", v)))
        return Classified(Category(G_ARRIVAL, "西⇒北"))

    if entry == "東":
        if area == berths.EAST_LK and axis == ROW:
            return Classified(Category(G_ARRIVAL, "東(L,K岸壁)"))
        return Classified(Category(G_ARRIVAL, "東"))

    if entry == "西":
        return Classified(Category(G_ARRIVAL, "西"))

    return _unknown(f"入港の経路を分類できません: 航路={v.route} 岸壁={v.berth}")


# --------------------------------------------------------------------- 出港
def _departure(v: Vessel, axis: str) -> Classified:
    ways = v.waterways
    if not ways:
        return _unknown(f"航路を解釈できません: {v.route!r}")
    area = berths.area_of(v.berth_from)
    if area == berths.UNKNOWN:
        return _unknown(f"岸壁 {v.berth_from!r} のエリアが未登録です")

    exit_way = ways[-1]

    # TS岸壁から西航路を経て東水路へ出る大型船（航路 "西東"）
    if area == berths.TS and "東" in ways:
        return Classified(Category(G_DEPARTURE, "東(TS岸壁)"))

    # 金城水域が起点なら「金⇒」を優先する（入港側と同じ理由）。
    if area == berths.KINJO:
        if exit_way == "東":
            return Classified(Category(G_DEPARTURE, "金⇒東"))
        if exit_way == "西":
            return Classified(Category(G_DEPARTURE, "金⇒西"))

    if "北" in ways and exit_way == "東":
        return Classified(Category(G_DEPARTURE, _sized("北⇒東", v)))

    if exit_way == "東":
        if area == berths.EAST_LK and axis == ROW:
            return Classified(Category(G_DEPARTURE, "東(L,K岸壁)"))
        return Classified(Category(G_DEPARTURE, "東"))

    if exit_way == "西":
        return Classified(Category(G_DEPARTURE, "西"))

    return _unknown(f"出港の経路を分類できません: 航路={v.route} 岸壁={v.berth}")


# ----------------------------------------------------------------- 港内移動
def _move(v: Vessel, axis: str) -> Classified:
    src, dst = berths.area_of(v.berth_from), berths.area_of(v.berth_to)
    if src == berths.UNKNOWN or dst == berths.UNKNOWN:
        return _unknown(f"岸壁 {v.berth!r} のエリアが未登録です")

    # どの管制水路にも進入しない移動は間隔規制を受けない。
    # 同じふ頭の面どうし（北浜ふ頭の中、東海元浜ふ頭の中 など）と、
    # 双方が金城水域に面する場合（弥冨ふ頭↔金城ふ頭の金城水域側 など）。
    if berths.move_waterway_free(v.berth):
        return Classified(None, reason="どの管制水路にも進入しないため間隔規制なし")

    # 北エリア内の移動は間隔規制を受けない。
    # 根拠: 08/22 06:00 に D57→I6 の移動と入港東北 I6 が同時刻で成立、
    #       08/18 17:00 も C5→D77 と出港北東 D59 が同時刻で成立している。
    if src == berths.NORTH and dst == berths.NORTH:
        return Classified(None, reason="北エリア内の移動のため間隔規制なし")

    if dst == berths.NORTH and src in berths.TIMBER_U_KIN:
        if axis == COL:
            return Classified(Category(G_MOVE, "木材・U岸・金⇒北"))
        label = "木材⇒北" if src in berths.TIMBER_SIDE else "U岸・金⇒北"
        return Classified(Category(G_MOVE, label))

    if src == berths.NORTH and dst in berths.TIMBER_U_KIN:
        return Classified(Category(G_MOVE, "北⇒木材・U岸・金"))

    if src in berths.EASTSIDE and dst == berths.NORTH:
        return Classified(Category(G_MOVE, _sized("東⇒北", v)))

    if src == berths.NORTH and dst in berths.EASTSIDE:
        return Classified(Category(G_MOVE, _sized("北⇒東", v)))

    return _unknown(
        f"港内移動を分類できません: {v.berth} "
        f"({berths.area_jp(src)}→{berths.area_jp(dst)})"
    )
