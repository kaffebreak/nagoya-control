"""岸壁名 → エリアの分類。

対応表は data/berths.yaml にあり、ドメイン担当者が編集できる。
所在を確かめた岸壁の一覧（piers）を先に引き、一覧にない岸壁だけを岸壁名の形の
規則（rules）で推測する。どちらにも当たらない岸壁は UNKNOWN を返す。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Optional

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

# 基準表の凡例「木材 : D98,99以西の岸壁」に当たるエリア。
# これは地理的な範囲なので、木材ふ頭そのもの（D98,99）だけでなく、
# さらに西の弥冨ふ頭（D6/D7）・鍋田ふ頭（T1〜T3）も「木材」として扱う。
TIMBER_SIDE = frozenset({TIMBER, WEST})
# 基準表で「木材・U岸・金」としてひとまとめに扱われるエリア
TIMBER_U_KIN = TIMBER_SIDE | {UGISHI, KINJO}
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
    face: str = ""            # ふ頭のどの面（水域に面する側）か。空なら不明
    faces_kinjo: bool = False  # 金城水域に面しているか
    note: str = ""
    pier: str = ""            # 画面に出すふ頭名。一覧（piers）にある岸壁だけが持つ
    listed: bool = False      # 所在を確かめた岸壁か。False は形からの推測


@dataclass(frozen=True)
class Pier:
    """所在を確かめた岸壁のまとまり（ふ頭の面ごと）。"""

    name: str
    area: str
    face: str
    berths: tuple[str, ...]


@lru_cache(maxsize=1)
def _rules() -> tuple[Rule, ...]:
    doc = yaml.safe_load(DATA.read_text(encoding="utf-8"))
    return tuple(
        Rule(
            re.compile(r["pattern"]), r["area"],
            r.get("face", ""), bool(r.get("faces_kinjo", False)),
            r.get("note", ""),
        )
        for r in doc["rules"]
    )


@lru_cache(maxsize=1)
def piers() -> tuple[Pier, ...]:
    """所在を確かめた岸壁の一覧。画面の岸壁欄の選択肢になる。"""
    doc = yaml.safe_load(DATA.read_text(encoding="utf-8"))
    return tuple(
        Pier(p["name"], p["area"], p.get("face", ""),
             tuple(str(b) for b in p["berths"]))
        for p in doc.get("piers", [])
    )


@lru_cache(maxsize=1)
def _listed() -> dict[str, Rule]:
    doc = yaml.safe_load(DATA.read_text(encoding="utf-8"))
    out: dict[str, Rule] = {}
    for p in doc.get("piers", []):
        for code in p["berths"]:
            code = str(code)
            if code in out:
                raise ValueError(f"岸壁 {code} が piers に2回あります")
            out[code] = Rule(
                re.compile(re.escape(code) + "$"), p["area"],
                p.get("face", ""), bool(p.get("faces_kinjo", False)),
                p.get("note", ""), pier=p["name"], listed=True,
            )
    return out


def _match(berth: str) -> Optional[Rule]:
    s = normalize(berth)
    if not s:
        return None
    hit = _listed().get(s)
    if hit:
        return hit
    for rule in _rules():
        if rule.pattern.match(s):
            return rule
    return None


# 入航予定データは今も "W" 表記で届くが、社内表記は "D" に統一した
# （例 W94→D94, W-6→D6）。ハイフンは岸壁コード全般で意味を持たないため
# （例 K-5とK5は同じ岸壁）、Wシリーズに限らずすべて落とす。
_W_BERTH = re.compile(r"^W(\d+)$")  # ハイフン除去後の文字列に対して判定する

# ハイフンの類と空白は落とす。全角ハイフン・長音符は半角へ寄せずに直接消す
# （どのみち消すので、いったん "-" に変換してから消す往復は意味がない）
_STRIP = re.compile(r"[-－ー\s　]")

# 港内移動の「移動元→移動先」の区切り。split と canonical_berth の両方が使う
BERTH_SEPS = ("→", "⇒", "->")
_SEP_SPLIT = re.compile("(" + "|".join(re.escape(s) for s in BERTH_SEPS) + ")")


def normalize(berth: str) -> str:
    """全角・空白の揺れとハイフンの有無を吸収し、Wシリーズの岸壁コードを
    Dシリーズへ読み替える。"""
    if not berth:
        return ""
    # 全角英数を半角へ
    s = "".join(
        chr(ord(c) - 0xFEE0) if "Ａ" <= c <= "ｚ" or "０" <= c <= "９" else c
        for c in berth
    )
    s = _STRIP.sub("", s).upper()
    m = _W_BERTH.match(s)
    return f"D{m.group(1)}" if m else s


def split_berth(raw: str) -> tuple[str, str]:
    """「移動元→移動先」を分ける。区切りが無ければ (全体, "")。

    区切りの定義を canonical_berth と一箇所に揃えるための共通処理で、
    Vessel.berth_from / berth_to もこれを使う。
    """
    if not raw:
        return "", ""
    for sep in BERTH_SEPS:
        if sep in raw:
            a, b = raw.split(sep, 1)
            return a.strip(), b.strip()
    return raw.strip(), ""


def canonical_berth(raw: str) -> str:
    """表示用の岸壁コード。港内移動の「移動元→移動先」は各区間を読み替える。"""
    if not raw:
        return ""
    # 区切りを捨てずに分けるので、3区間以上あっても全区間が変換される
    return "".join(
        part if part in BERTH_SEPS else normalize(part)
        for part in _SEP_SPLIT.split(raw)
    )


def area_of(berth: str) -> str:
    """岸壁のエリアを返す。判らなければ UNKNOWN。"""
    rule = _match(berth)
    return rule.area if rule else UNKNOWN


def face_of(berth: str) -> str:
    """岸壁が面している側（ふ頭の面）。裏付けが無ければ空文字。"""
    rule = _match(berth)
    return rule.face if rule else ""


def faces_kinjo(berth: str) -> bool:
    """金城水域に面しているか。"""
    rule = _match(berth)
    return bool(rule and rule.faces_kinjo)


def move_waterway_free(berth: str) -> Optional[bool]:
    """港内移動が管制水路（東・西・北水路）に進入しないと言い切れるか。

    True  … 進入しない。同じ面どうし、または双方が金城水域に面する場合
    False … 進入する
    None  … 面の裏付けが無いので判定しない（推測せず利用者に選ばせる）

    東・西・北の水路は細長いので、同じ水路に面していても離れていれば通航する
    （北浜ふ頭→潮見ふ頭 はどちらも東水路に面するが実績は東北）。
    一方で金城水域は閉じた水域なので、面していれば水路を通らず行き来できる
    （弥冨ふ頭↔金城ふ頭の金城水域側 8件が全て管制なし）。
    """
    src, dst = split_berth(berth)
    if not dst:
        return None
    if normalize(src) == normalize(dst):
        return True   # 同じ岸壁での付け替え（着岸舷の変更など）
    a, b = _match(src), _match(dst)
    if a is None or b is None:
        return None
    if not a.face or not b.face:
        return None
    if a.face == b.face:
        return True
    if a.faces_kinjo and b.faces_kinjo:
        return True
    return False


def area_jp(area: str) -> str:
    return JP.get(area, area)


def is_kinjo(berth: str) -> bool:
    return area_of(berth) == KINJO


def is_lk(berth: str) -> bool:
    return area_of(berth) == EAST_LK


def describe(berth: str) -> str:
    return f"{berth}({area_jp(area_of(berth))})"


def is_listed(berth: str) -> bool:
    """所在を確かめた岸壁の一覧にあるか。"""
    rule = _match(berth)
    return bool(rule and rule.listed)


def pier_of(berth: str) -> str:
    """ふ頭名。一覧にない岸壁は空文字。"""
    rule = _match(berth)
    return rule.pier if rule else ""


def unlisted_note(berth: str) -> Optional[str]:
    """一覧にない岸壁なら、どう扱ったかを述べる文。一覧にあれば None。

    規則からの推測は形の似た別の岸壁を取り違えることがあるので、黙って使わない。
    """
    code = normalize(berth)
    if not code or is_listed(code):
        return None
    area = area_of(code)
    if area == UNKNOWN:
        return f"{code} は岸壁一覧になく、エリアも分かりません"
    return (f"{code} は岸壁一覧にありません。岸壁名の形から"
            f"「{area_jp(area)}」と推測しています")


def unlisted_notes(berth_texts) -> list[str]:
    """岸壁の並び（移動は「移動元→移動先」）から、一覧にない岸壁の文を重複なく返す。"""
    seen: dict[str, str] = {}
    for text in berth_texts:
        for part in split_berth(text):
            code = normalize(part)
            if code and code not in seen:
                note = unlisted_note(code)
                if note:
                    seen[code] = note
    return [seen[c] for c in sorted(seen)]
