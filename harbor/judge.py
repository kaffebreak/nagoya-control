"""管制取得可否の判定。

基準表の利用手順（PDF「基準表の利用にあたって」）:

  1 先船及び後船との時間間隔が80分以上ある場合、種別に関わらず取得可能。
  2 80分未満の場合
    (1) 自船の列を選び、縦方向に先船の行を見て必要な間隔を確認する
        -> 表[先船の行][自船の列]
    (2) 自船の行を選び、横方向に後船の列を見て必要な間隔を確認する
        -> 表[自船の行][後船の列]
    (3) 双方の間隔が確保できれば取得可能

判定結果は可否だけでなく、どの船のどの制約に抵触したかを根拠として返す。
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Iterable, Optional

from . import categories, table as table_mod
from .models import FREE_GAP_MINUTES, SLOT_MINUTES, Vessel

PRECEDING = "先船"
FOLLOWING = "後船"


@dataclass
class PairCheck:
    other: Vessel
    role: str                       # 先船 / 後船
    gap: int                        # 自船との間隔（分・絶対値）
    required: int                   # 必要な間隔（分）
    limit: int                      # 同一時刻に並べられる隻数
    ok: bool
    detail: str
    cell: str = ""                  # 基準表のセル表記（60, free※1 など）
    row_label: str = ""
    col_label: str = ""

    def describe(self) -> str:
        return (
            f"{self.role} {self.other.name}（{self.other.when:%m/%d %H:%M} "
            f"{self.other.kind}/{self.other.route} {self.other.berth}）: {self.detail}"
        )


@dataclass
class SlotVerdict:
    when: datetime
    allowed: bool
    checks: list[PairCheck] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def blocking(self) -> list[PairCheck]:
        return [c for c in self.checks if not c.ok]

    @property
    def tightest(self) -> Optional[PairCheck]:
        """最も余裕のない制約（可のときの参考表示用）。"""
        rel = [c for c in self.checks if c.required > 0]
        return min(rel, key=lambda c: c.gap - c.required) if rel else None

    def summary(self) -> str:
        if self.warnings and not self.allowed:
            return "判定不可: " + " / ".join(self.warnings)
        if self.allowed:
            return "取得可能"
        return "取得不可: " + " / ".join(c.describe() for c in self.blocking)


def _minutes(a: datetime, b: datetime) -> int:
    return int((a - b).total_seconds() // 60)


def _evaluate(prev: Vessel, nxt: Vessel, tbl) -> tuple[Optional[object], int, int, str, str, str]:
    """prev.when <= nxt.when の1組について (制約, 必要分, 同時可能隻数, セル表記, 行, 列)。

    制約が None なら間隔規制の対象外。
    """
    r = categories.row(prev)
    c = categories.col(nxt)
    if r.unknown or c.unknown:
        raise ValueError(r.reason or c.reason)
    if r.category is None or c.category is None:
        why = r.reason or c.reason or "間隔規制の対象外"
        return None, 0, 1, "", "", why

    con = tbl.get(r.category, c.category)
    both_kinjo = table_mod.involves_kinjo(prev) and table_mod.involves_kinjo(nxt)
    lk = table_mod.involves_lk(prev) or table_mod.involves_lk(nxt)
    return (
        con,
        con.required_minutes(both_kinjo=both_kinjo),
        con.simultaneous_limit(involves_lk=lk),
        con.raw,
        str(r.category),
        str(c.category),
    )


def judge_slot(candidate: Vessel, others: Iterable[Vessel], tbl=None) -> SlotVerdict:
    """candidate.when に管制を取得できるか判定する。"""
    tbl = tbl or table_mod.load()
    others = list(others)
    verdict = SlotVerdict(candidate.when, True)

    # 自船が分類できなければ判定しない（推測しない）
    for cl in (categories.row(candidate), categories.col(candidate)):
        if cl.unknown:
            verdict.allowed = False
            verdict.warnings.append(cl.reason)
            return verdict

    # ※2 / ※3 の「同時に N隻可」は、間隔規制を受ける船どうしの隻数上限である。
    # 同時刻の船を無条件に数えると、直前に「間隔規制の対象外」「フリー」と判定した
    # 相手まで枠を食い、実際には成立する組み合わせを不可にしてしまう。
    def _shares_limit(o: Vessel) -> bool:
        try:
            con, need, _, _, _, _ = _evaluate(o, candidate, tbl)
        except ValueError:
            return False
        return con is not None and need > 0

    same_slot = [
        o for o in others if o.when == candidate.when and _shares_limit(o)
    ]

    for o in others:
        gap = _minutes(candidate.when, o.when)
        if abs(gap) >= FREE_GAP_MINUTES:
            continue

        if gap >= 0:
            prev, nxt, role = o, candidate, PRECEDING
        else:
            prev, nxt, role = candidate, o, FOLLOWING

        try:
            con, need, limit, cell, rlab, clab = _evaluate(prev, nxt, tbl)
        except ValueError as exc:
            verdict.warnings.append(f"{o.name}: {exc}")
            continue

        if con is None:
            verdict.checks.append(
                PairCheck(o, role, abs(gap), 0, 1, True, clab or "間隔規制の対象外")
            )
            continue

        if need == 0:
            # free は間隔規制そのものが無い。同時刻の隻数も制限しない
            # （隻数を絞るのは ※2 / ※3 の付いたセルだけ）
            ok = True
            detail = f"フリー（基準表 {cell}）"
        elif gap == 0:
            total = len(same_slot) + 1
            ok = total <= limit
            if ok:
                detail = f"同時刻 {total}隻（基準表 {cell} は{limit}隻まで可）"
            elif limit <= 1:
                detail = f"同時刻は不可（基準表 {cell} は{need}分の間隔が必要）"
            else:
                detail = f"同時刻 {total}隻は不可（基準表 {cell} は{limit}隻まで）"
        else:
            ok = abs(gap) >= need
            detail = (
                f"必要{need}分 / 実際{abs(gap)}分（基準表 {cell}）"
                if ok else
                f"必要{need}分に対し{abs(gap)}分しかない（基準表 {cell}）"
            )

        verdict.checks.append(
            PairCheck(o, role, abs(gap), need, limit, ok, detail, cell, rlab, clab)
        )

    verdict.allowed = not verdict.blocking and not verdict.warnings
    return verdict


def slots(start: datetime, end: datetime) -> list[datetime]:
    """10分刻みのスロットを生成する。管制は10分単位でしか取得できない。"""
    t = start.replace(
        minute=(start.minute // SLOT_MINUTES) * SLOT_MINUTES, second=0, microsecond=0
    )
    if t < start:
        t += timedelta(minutes=SLOT_MINUTES)
    out = []
    while t <= end:
        out.append(t)
        t += timedelta(minutes=SLOT_MINUTES)
    return out


def find_slots(
    candidate: Vessel,
    schedule: Iterable[Vessel],
    start: datetime,
    end: datetime,
    tbl=None,
) -> list[SlotVerdict]:
    """start〜end の各10分スロットについて判定する。

    candidate.when は無視され、各スロットに差し替えて評価される。
    """
    tbl = tbl or table_mod.load()
    schedule = list(schedule)
    out = []
    for t in slots(start, end):
        cand = replace(candidate, when=t)
        # 予定表に載っている自船自身は相手から除外する
        others = [
            s for s in schedule
            if not (s.name == cand.name and s.kind == cand.kind)
        ]
        out.append(judge_slot(cand, others, tbl))
    return out
