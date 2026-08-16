"""管制間隔基準表（24行 × 21列）の読み込みと、セルの意味の解釈。

セルは単なる分数ではなく4種類の意味を持つ:

    free      間隔規制なし
    N         N分以上の間隔が必要
    free※1    フリー。但し先船後船とも金の場合30分
    10※2      10分。但し同時刻に2隻可
    10※3      10分。但し同時に2隻可（L又はKを含む場合3隻可）

そのため Constraint は「必要な間隔」と「同一スロットに何隻まで並べるか」の
2つを文脈依存で返す。
"""
from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Optional

from . import berths
from .models import Category, Vessel

from .config import INTERVAL_TABLE as DATA

_CELL = re.compile(r"^(free|\d+)(?:※(\d))?$")

# ※1 の但し書き
BOTH_KINJO_MINUTES = 30

# 但し書きの原文（画面の凡例に出す）
NOTE_TEXT = {
    1: f"フリー。但し先船・後船とも金城水域の場合は{BOTH_KINJO_MINUTES}分",
    2: "10分。但し同時刻に2隻可",
    3: "10分。但し同時刻に2隻可（L又はK岸壁を含む場合は3隻可）",
}


@dataclass(frozen=True)
class Constraint:
    raw: str
    minutes: Optional[int]      # None は free
    note: Optional[int]         # 1 / 2 / 3

    @classmethod
    def parse(cls, text: str) -> "Constraint":
        s = text.strip()
        m = _CELL.match(s)
        if not m:
            raise ValueError(f"基準表のセルを解釈できません: {text!r}")
        body, note = m.group(1), m.group(2)
        return cls(
            raw=s,
            minutes=None if body == "free" else int(body),
            note=int(note) if note else None,
        )

    # ------------------------------------------------------------------
    def required_minutes(self, *, both_kinjo: bool = False) -> int:
        """必要な間隔（分）。0 なら実質フリー。"""
        if self.note == 1:
            # free※1 = フリー、但し先船後船とも金の場合30分
            return BOTH_KINJO_MINUTES if both_kinjo else 0
        return 0 if self.minutes is None else self.minutes

    def simultaneous_limit(self, *, involves_lk: bool = False) -> int:
        """同一時刻に並べられる隻数（自船を含む）。1 は同時不可。"""
        if self.note == 2:
            return 2
        if self.note == 3:
            return 3 if involves_lk else 2
        return 1

    def describe(self, *, both_kinjo: bool = False, involves_lk: bool = False) -> str:
        need = self.required_minutes(both_kinjo=both_kinjo)
        limit = self.simultaneous_limit(involves_lk=involves_lk)
        if need == 0 and limit <= 1:
            return "フリー"
        parts = []
        if need:
            parts.append(f"{need}分以上")
        if limit > 1:
            parts.append(f"同時刻{limit}隻まで可")
        return " / ".join(parts) if parts else "フリー"


def involves_kinjo(v: Vessel) -> bool:
    """※1 の「金」判定。発着いずれかが金城水域なら真。"""
    return any(
        berths.area_of(b) == berths.KINJO
        for b in (v.berth_from, v.berth_to, v.berth)
        if b
    )


def involves_lk(v: Vessel) -> bool:
    """※3 の「L又はKを含む場合」判定。"""
    return any(
        berths.area_of(b) == berths.EAST_LK
        for b in (v.berth_from, v.berth_to, v.berth)
        if b
    )


class IntervalTable:
    def __init__(self, path: Path = DATA) -> None:
        with path.open(encoding="utf-8") as fh:
            data = [r for r in csv.reader(fh) if r and any(c.strip() for c in r)]
        groups, labels = data[0][2:], data[1][2:]
        if len(groups) != len(labels):
            raise ValueError("基準表のヘッダ行の列数が一致しません")
        self.cols: list[Category] = [
            Category(g.strip(), l.strip()) for g, l in zip(groups, labels)
        ]
        self.rows: list[Category] = []
        self._cells: dict[tuple[Category, Category], Constraint] = {}
        for line in data[2:]:
            rc = Category(line[0].strip(), line[1].strip())
            values = line[2:]
            if len(values) != len(self.cols):
                raise ValueError(
                    f"{rc} の列数が {len(values)}、ヘッダは {len(self.cols)}"
                )
            self.rows.append(rc)
            for cc, cell in zip(self.cols, values):
                self._cells[(rc, cc)] = Constraint.parse(cell)

    def __len__(self) -> int:
        return len(self._cells)

    @property
    def shape(self) -> tuple[int, int]:
        return len(self.rows), len(self.cols)

    def get(self, row: Category, col: Category) -> Constraint:
        try:
            return self._cells[(row, col)]
        except KeyError:
            raise KeyError(f"基準表に該当セルがありません: 行={row} 列={col}") from None

    def has_row(self, c: Category) -> bool:
        return c in self.rows

    def has_col(self, c: Category) -> bool:
        return c in self.cols

    def render(self) -> str:
        """PDFと目視照合するための整形出力。"""
        w = max(len(f"{c.group}/{c.label}") for c in self.rows) + 2
        head = "".join(f"{i:>8}" for i in range(1, len(self.cols) + 1))
        out = [
            "列番号の対応:",
            *(
                f"  {i:>2}. {c.group}「{c.label}」"
                for i, c in enumerate(self.cols, 1)
            ),
            "",
            " " * w + head,
        ]
        for r in self.rows:
            cells = "".join(
                f"{self._cells[(r, c)].raw:>8}" for c in self.cols
            )
            out.append(f"{r.group + '/' + r.label:<{w}}{cells}")
        return "\n".join(out)


@lru_cache(maxsize=1)
def load() -> IntervalTable:
    return IntervalTable()
