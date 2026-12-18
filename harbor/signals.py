"""信号切替予定の読み取りと、6時間より先の推定。

信号切替予定表は6時間先までしか無い。それより先は入航予定に載っている
管制船舶から信号窓を推定するしかないため、推定値には必ず根拠と標本数を添える。

【重要1】出港の管制時刻は岸壁を離れる時刻であり、水路に入るのはその後。
suiro.txt と入航予定の突き合わせで実測した所要時間:
    入港                    +0分（4件とも一致）
    出港 TS岸壁 → 東水路   +55分（西航路を回る大型船）
    出港 TS岸壁 → 西水路   +10分
    出港 L,K岸壁            +20分
    出港 金城水域           +25分
信号窓の推定にはこの所要時間を足した水路入航時刻を使う。
所要時間は「岸壁のエリア × 入る水路」で決まる。同じ TS 岸壁でも東水路へ
回る船と西水路へ出る船で45分違うので、岸壁だけで区分してはいけない。

【重要2】窓が無い時刻は「規制なし」ではなく「自由信号 F」である。
F は管制対象船舶にとっては入出航可だが、管制船舶にとっては入出航不可。
したがって可否は必ず signal_rules を引いて判定する（前提を置かない）。

信号の意味そのものは signal_rules.py（規程からの転記）に分離してある。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterable, Optional

from . import berths, signal_rules
from .models import ARRIVAL, DEPARTURE, MOVE, Vessel, waterways_of
from .parse import SignalSlot

from .config import OFFSETS_FILE

STATION_WATERWAY = {
    signal_rules.ST_TAKASHIO_WEST: "西",
    signal_rules.ST_TAKASHIO_EAST: "東",
    signal_rules.ST_KINJO_AREA: "金城",
    signal_rules.ST_KINJO_NORTH: "北",
    signal_rules.ST_NAGOYA_NORTH: "北",
}
WATERWAY_STATIONS = {
    "西": [signal_rules.ST_TAKASHIO_WEST],
    "東": [signal_rules.ST_TAKASHIO_EAST],
    "北": [signal_rules.ST_KINJO_NORTH, signal_rules.ST_NAGOYA_NORTH],
    "金城": [signal_rules.ST_KINJO_AREA],
}

# 実測に基づく「管制時刻 → 水路入航」の所要時間（分）。標本数が少ないため推定。
# キーは「種別:エリア:水路」。水路の無いキーは、その水路が未観測のときの代用。
# learn は面まで分けた「種別:エリア/面:水路」も書き出す（offset_keys を参照）。
DEFAULT_OFFSETS = {
    "入港:*": {"minutes": 0, "n": 4},
    # 2026-12-15〜18 の蓄積で各3航海。東水路行きは 2026-08 の ONE MODERN と合わせて4
    "出港:ts:東": {"minutes": 55, "n": 4},
    "出港:ts:西": {"minutes": 10, "n": 3},
    "出港:ts": {"minutes": 55, "n": 1},
    "出港:east_lk": {"minutes": 20, "n": 2},
    "出港:kinjo": {"minutes": 25, "n": 1},
    "出港:*": {"minutes": 25, "n": 0},     # 未観測の岸壁向けの暫定値
}


@dataclass
class Offset:
    minutes: int
    n: int

    @property
    def estimated(self) -> bool:
        return self.n < 3


def _offsets() -> dict[str, Offset]:
    data = dict(DEFAULT_OFFSETS)
    if OFFSETS_FILE.exists():
        try:
            data.update(json.loads(OFFSETS_FILE.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError):
            pass
    return {k: Offset(v["minutes"], v["n"]) for k, v in data.items()}


def entry_waterway(route: str) -> str:
    """所要時間の区分に使う水路（東 / 西 / 北、無ければ空文字）。

    suiro.txt が「○水路に入航し」と時刻を述べるのは、その船が最初に入る水路。
      入港「東北」  「港外から東水路に入航し、北航路経由」      → 東
      出港「北東」  北の岸壁から出る船は「北水路に入航し」      → 北
    2026-12 の蓄積で、北エリアからの出港9航海はすべて北水路だった。
    """
    ways = waterways_of(route)
    return ways[0] if ways else ""


def offset_keys(v: Vessel, way: Optional[str] = None) -> list[str]:
    """所要時間を引く区分を、細かい順に返す。way を省くと航路コードから決める。

        出港:north/新宝:北    エリア/ふ頭の面 × 水路
        出港:north:北         エリア × 水路
        出港:north            エリアだけ（その水路が未観測のときの代用）
        出港:*                種別だけ

    同じエリアでも面で所要時間が違う（北エリアの北水路行きは、金城ふ頭の
    北航路側が +10分、新宝ふ頭が +20分）。面の標本があればそれを使う。
    """
    if v.kind == ARRIVAL:
        return ["入港:*"]
    berth = v.berth_from or v.berth
    area, face = berths.area_of(berth), berths.face_of(berth)
    if way is None:
        way = entry_waterway(v.route)
    keys: list[str] = []
    if way:
        if face:
            keys.append(f"{v.kind}:{area}/{face}:{way}")
        keys.append(f"{v.kind}:{area}:{way}")
    return keys + [f"{v.kind}:{area}", f"{v.kind}:*"]


def learn_keys(v: Vessel, way: str) -> list[str]:
    """標本を数える区分（細かい順）。

    水路が判っているなら、水路を問わない粗い区分には数えない。行き先の水路で
    値が割れるので（TS 岸壁は東 +55分・西 +10分）、混ぜた中央値は意味を持たない。
    """
    keys = offset_keys(v, way)
    if v.kind == ARRIVAL or not way:
        return keys[:1]
    return keys[:-2]


def transit_offset(v: Vessel) -> Offset:
    """管制時刻から水路に入るまでの所要時間。未観測なら粗い区分で代用する。"""
    table = _offsets()
    for key in offset_keys(v):
        if key in table:
            return table[key]
    return Offset(0, 0) if v.kind == ARRIVAL else Offset(25, 0)


def waterway_entry(v: Vessel) -> datetime:
    """その船が水路に入る時刻（推定）。"""
    return v.when + timedelta(minutes=transit_offset(v).minutes)


# ============================================================ 実データ側の読取

@dataclass
class Window:
    """ある信号所が F 以外を示している連続区間。"""

    station: str
    code: str
    start: datetime
    end: datetime                     # この時刻の直前まで
    vessels: list[str] = field(default_factory=list)
    estimated: bool = False
    basis: str = "信号切替予定表（実データ）"

    def covers(self, t: datetime) -> bool:
        return self.start <= t < self.end

    @property
    def uncertain(self) -> bool:
        return self.estimated


def windows_from_slots(slots: Iterable[SignalSlot]) -> list[Window]:
    """5分刻みの信号列を、F以外の連続区間にまとめる。

    区間の境界は行の時刻のまま正しい。ずれるのは船名の割り当てだけ。
    """
    slots = sorted(slots, key=lambda s: s.when)
    out: list[Window] = []
    for station in STATION_WATERWAY:
        current: Optional[Window] = None
        for s in slots:
            code = s.signals.get(station, "")
            if code and code != "F":
                if current and current.code == code:
                    current.end = s.when + timedelta(minutes=5)
                else:
                    current = Window(station, code, s.when, s.when + timedelta(minutes=5))
                    out.append(current)
            else:
                current = None
    return out


def signal_at(when: datetime, station: str, windows: Iterable[Window]) -> tuple[str, Optional[Window]]:
    """その時刻にその信号所が示している信号。

    窓が無い＝自由信号 F。F は「規制なし」ではないので必ずコードとして返す。
    """
    for w in windows:
        if w.station == station and w.covers(when):
            return w.code, w
    return "F", None


def attach_vessels(
    windows: list[Window], slots: Iterable[SignalSlot], schedule: Iterable[Vessel]
) -> list[str]:
    """信号窓に船名を結びつける。

    切替予定表は同時刻取得でも同じ行に複数船名を入れず、次の5分行へ押し出す。
    管制は10分単位なので :X5 に出た船名は確実に押し出されたものである。
    真の時刻は船名で入航予定を引いて解決し、固定オフセットでの補正はしない。
    """
    by_name: dict[str, list[Vessel]] = {}
    for v in schedule:
        by_name.setdefault(v.name.strip().upper(), []).append(v)

    notes: list[str] = []
    for s in slots:
        if not s.vessel_name:
            continue
        key = s.vessel_name.strip().upper()
        matches = by_name.get(key, [])
        true_time: Optional[datetime] = None
        if matches:
            true_time = min(
                matches, key=lambda v: abs((v.when - s.when).total_seconds())
            ).when
            if s.displaced and true_time != s.when:
                notes.append(
                    f"{s.vessel_name}: 表示 {s.when:%H:%M} → 実際の管制 {true_time:%H:%M}"
                )
        elif s.displaced:
            notes.append(
                f"{s.vessel_name}: 表示 {s.when:%H:%M} は10分単位でないが"
                "入航予定に照合できず、真の時刻を解決できません"
            )
        anchor = true_time or s.when
        for w in windows:
            if w.covers(s.when) or w.covers(anchor):
                if s.vessel_name not in w.vessels:
                    w.vessels.append(s.vessel_name)
    return notes


# ============================================================ 6時間より先の推定

def predicted_windows(
    schedule: Iterable[Vessel], after: datetime, until: datetime
) -> list[Window]:
    """入航予定から信号窓を推定する。

    実測 n が少ないため、窓は保守的に広めに取り、必ず estimated を立てる。

    窓は after より前へはみ出させない。after までは切替予定表という実データが
    あり、そこが F（規制なし）なら実際に規制は無い。推定窓は entry の -60分から
    始まるので、entry が after の直後にあると実データの領域を50分以上さかのぼって
    塗り潰し、実データが F と言っている時刻を推定で不可にしてしまう。
    """
    lead, trail = 60, 20      # ONE MODERN の実測（水路入航の -60分〜+20分）に合わせる
    out: list[Window] = []
    for v in schedule:
        entry = waterway_entry(v)
        if not (after <= entry <= until + timedelta(hours=2)):
            continue
        start = max(entry - timedelta(minutes=lead), after)
        end = entry + timedelta(minutes=trail)
        if start >= end:
            continue
        code = "I" if v.kind == ARRIVAL else "O"
        for way in v.waterways:
            for station in WATERWAY_STATIONS.get(way, []):
                out.append(
                    Window(
                        station=station,
                        code=code,
                        start=start,
                        end=end,
                        vessels=[v.name],
                        estimated=True,
                        basis=(
                            f"入航予定からの推定（{v.name} の水路入航 "
                            f"{entry:%m/%d %H:%M} を中心に -{lead}分〜+{trail}分、"
                            f"標本 n={transit_offset(v).n}）"
                        ),
                    )
                )
    return out


# ================================================================ 通航可否判定

def stations_for(
    kind: str, waterways: list[str], *, from_kinjo: bool = False
) -> list[tuple[str, Optional[str]]]:
    """その航行が従うべき (信号所, 先の水路) の並び。

    先の水路は北水路の E/W と金城信号所の OE/OW/E/W の判定に要る。
    金城水域から出航する船は、まず金城信号所【北西向き】に従う。
    """
    out: list[tuple[str, Optional[str]]] = []
    if kind == DEPARTURE and from_kinjo and waterways:
        out.append((signal_rules.ST_KINJO_AREA, waterways[-1]))
    for i, way in enumerate(waterways):
        onward = waterways[i + 1] if i + 1 < len(waterways) else None
        for station in WATERWAY_STATIONS.get(way, []):
            out.append((station, onward))
    return out


@dataclass
class TransitVerdict:
    when: datetime
    allowed: bool
    estimated: bool
    reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    #  何が塞いでいるかを構造化して持つ（タイムラインの帯表示に使う）
    blockers: list[dict] = field(default_factory=list)

    def summary(self) -> str:
        head = "通航可" if self.allowed else "通航不可"
        if self.estimated:
            head += "（推定）"
        return head + ("： " + " / ".join(self.reasons) if self.reasons else "")


def judge_transit(
    when: datetime,
    *,
    kind: str,
    waterways: list[str],
    vessel_class: str,
    windows: Iterable[Window],
    from_kinjo: bool = False,
) -> TransitVerdict:
    """指定時刻に、その船が経路上の全信号所を通過できるか。

    vessel_class は signal_rules.CONTROLLED / SUBJECT / SMALL。
    港内移動は入航・出航の別が定まらないため、いずれかが可なら可とし警告を残す。
    """
    windows = list(windows)
    verdict = TransitVerdict(when, True, False)

    if kind == MOVE:
        directions = [signal_rules.IN, signal_rules.OUT]
        verdict.warnings.append(
            "港内移動は入航・出航の別が定まらないため、"
            "いずれかが可なら可としています"
        )
    else:
        directions = [signal_rules.IN if kind == ARRIVAL else signal_rules.OUT]

    for station, onward in stations_for(kind, waterways, from_kinjo=from_kinjo):
        code, win = signal_at(when, station, windows)
        perm = signal_rules.lookup(station, code, vessel_class, onward)
        if perm is None:
            verdict.warnings.append(
                f"{station} の信号 {code!r} に対する規定が未登録です"
            )
            verdict.allowed = False
            continue

        ok = any(perm.allows(d, onward) for d in directions)
        if win and win.estimated:
            verdict.estimated = True

        label = signal_rules.SIGNAL_JP.get(code, code)
        ships = ("／".join(win.vessels) if win and win.vessels else "")
        detail = f"{station} {label}({code})"
        if win:
            detail += f" {win.start:%H:%M}〜{win.end:%H:%M}"
            if ships:
                detail += f" [{ships}]"
            if win.estimated:
                detail += "（推定）"
        if perm.note:
            detail += f" ※{perm.note}"
        if perm.conditional:
            detail += "（条件付き・要確認）"
            verdict.warnings.append(f"{station}: {perm.note}")

        verdict.reasons.append(("○ " if ok else "× ") + detail)
        if not ok:
            # win がある場合は開始時刻も含める。推定窓は船ごとに毎回コードが
            # I/O 固定になるため、station:code だけだと別船の窓まで同じキーで
            # 束ねられ、ホバー時に無関係な帯まで一斉に光ってしまう。
            win_key = f":{win.start.isoformat()}" if win else ""
            verdict.blockers.append({
                "kind": "signal",
                "key": f"{station}:{code}{win_key}",
                "label": f"{station} {label}({code})",
                "station": station,
                "code": code,
                "vessels": list(win.vessels) if win else [],
                "estimated": bool(win and win.estimated),
                "start": win.start.isoformat() if win else None,
                "end": win.end.isoformat() if win else None,
                "detail": detail,
            })
        verdict.allowed &= ok

    return verdict
