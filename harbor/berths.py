"""岸壁名 → エリアの分類。

対応表は data/berths.yaml にあり、ドメイン担当者が編集できる。
どのルールにもマッチしない岸壁は推測せず UNKNOWN を返す。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml

from .config import BERTHS_FILE as DATA

TS = "ts"
EAST_LK = "east_lk"
EAST = "east"
NORTH = "north"
KINJO = "kinjo"
TIMBER = "timber"
UGISHI = "ugishi"
WEST = "west"
UNKNOWN = "unknown"

# 基準表で「木材・U岸・金」としてひとまとめに扱われるエリア
TIMBER_U_KIN = frozenset({TIMBER, UGISHI, KINJO})
# 東水路側として扱うエリア
EASTSIDE = frozenset({EAST, EAST_LK})

JP = {
    TS: "TS岸壁", EAST_LK: "東(L,K岸壁)", EAST: "東", NORTH: "北エリア",
    KINJO: "金城水域", TIMBER: "木材", UGISHI: "U岸", WEST: "西側",
    UNKNOWN: "不明",
}


@dataclass(frozen=True)
class Rule:
    pattern: re.Pattern
    area: str
    note: str = ""


@lru_cache(maxsize=1)
def _rules() -> tuple[Rule, ...]:
    doc = yaml.safe_load(DATA.read_text(encoding="utf-8"))
    return tuple(
        Rule(re.compile(r["pattern"]), r["area"], r.get("note", ""))
        for r in doc["rules"]
    )


def normalize(berth: str) -> str:
    """全角・空白の揺れを吸収する。ハイフンの有無は意味を持つので触らない。"""
    if not berth:
        return ""
    s = berth.strip()
    # 全角英数を半角へ
    s = "".join(
        chr(ord(c) - 0xFEE0) if "Ａ" <= c <= "ｚ" or "０" <= c <= "９" else c
        for c in s
    )
    s = s.replace("－", "-").replace("ー", "-").replace(" ", "").replace("　", "")
    return s.upper()


def area_of(berth: str) -> str:
    """岸壁のエリアを返す。判らなければ UNKNOWN。"""
    s = normalize(berth)
    if not s:
        return UNKNOWN
    for rule in _rules():
        if rule.pattern.match(s):
            return rule.area
    return UNKNOWN


def area_jp(area: str) -> str:
    return JP.get(area, area)


def is_kinjo(berth: str) -> bool:
    return area_of(berth) == KINJO


def is_lk(berth: str) -> bool:
    return area_of(berth) == EAST_LK


def describe(berth: str) -> str:
    return f"{berth}({area_jp(area_of(berth))})"
