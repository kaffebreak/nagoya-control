"""HTML/テキストのパース。

3つの源をそれぞれ扱う:
  schedule_3.html  入航予定（約2週間・10分単位）      -> list[Vessel]
  control.html     信号切替予定（6時間・5分刻み）      -> list[SignalSlot]
  suiro.txt        水路入航予定の文章（12時間）        -> list[SuiroEntry]
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Iterable, Optional

from . import berths
from .models import SLOT_MINUTES, Vessel

_TAG = re.compile(r"<[^>]+>")
_TR = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S | re.I)
_TD = re.compile(r"<t[dh][^>]*>(.*?)</t[dh]>", re.S | re.I)
_SCRIPT = re.compile(r"<(script|style)[^>]*>.*?</\1>", re.S | re.I)


def _cells(row_html: str) -> list[str]:
    out = []
    for c in _TD.findall(row_html):
        t = _TAG.sub("", c)
        t = t.replace("&nbsp;", " ").replace("&amp;", "&").replace("&gt;", ">")
        t = t.replace("&lt;", "<").replace("　", " ")
        out.append(t.strip())
    return out


def _rows(html: str) -> list[list[str]]:
    return [_cells(r) for r in _TR.findall(_SCRIPT.sub("", html))]


def _num(text: str) -> Optional[float]:
    m = re.search(r"\d+(?:\.\d+)?", text or "")
    return float(m.group()) if m else None


# ============================================================ 入航予定 (schedule_3)

@dataclass
class ScheduleParse:
    vessels: list[Vessel] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def parse_schedule(html: str, *, reference: Optional[date] = None) -> ScheduleParse:
    """入航予定表を Vessel のリストにする。

    月日欄に年が無いため、reference（通常は取得日）を起点に推定する。
    行は時系列に並んでいるので、日付が巻き戻ったら翌年とみなす。
    """
    ref = reference or date.today()
    result = ScheduleParse()
    prev: Optional[date] = None
    seen: dict[tuple, str] = {}

    for cells in _rows(html):
        if len(cells) < 14 or not re.fullmatch(r"\d{1,2}/\d{1,2}", cells[0]):
            continue
        mm, dd = (int(x) for x in cells[0].split("/"))
        try:
            day = date(ref.year, mm, dd)
        except ValueError:
            result.warnings.append(f"日付を解釈できません: {cells[0]}")
            continue
        # 起点より大きく過去なら翌年、以降は巻き戻りで加算
        if (day - ref).days < -180:
            day = day.replace(year=day.year + 1)
        while prev and day < prev:
            day = day.replace(year=day.year + 1)
        prev = day

        hm = re.fullmatch(r"(\d{1,2}):(\d{2})", cells[2])
        if not hm:
            result.warnings.append(f"時刻を解釈できません: {cells[2]!r}")
            continue
        when = datetime.combine(day, datetime.min.time()).replace(
            hour=int(hm.group(1)), minute=int(hm.group(2))
        )

        loa = _num(cells[8])
        if loa is None:
            result.warnings.append(f"長さを解釈できません: {cells[6]} {cells[8]!r}")
            continue

        v = Vessel(
            name=cells[6].strip(),
            when=when,
            kind=cells[3].strip(),
            route=cells[4].strip(),
            berth=berths.canonical_berth(cells[5].strip()),
            loa=loa,
            gross_tons=_num(cells[7]) or 0.0,
            draft=_num(cells[9]),
            flag=cells[10].strip(),
            pilot=cells[11].strip(),
            agent=cells[12].strip(),
            meeting_len=cells[13].strip(),
        )
        if not v.on_slot_boundary:
            result.warnings.append(
                f"管制は10分単位のはずですが {v.when:%m/%d %H:%M} です: {v.name}"
            )
        key = (v.name, v.when)
        if key in seen:
            result.warnings.append(
                f"同一船・同一時刻の重複登録: {v.name} {v.when:%m/%d %H:%M}"
            )
        seen[key] = v.berth
        result.vessels.append(v)

    # 同じ船が近接時刻で別種別に登録されている揺れを検出する
    by_name: dict[str, list[Vessel]] = {}
    for v in result.vessels:
        by_name.setdefault(v.name, []).append(v)
    for name, group in by_name.items():
        group.sort(key=lambda x: x.when)
        for a, b in zip(group, group[1:]):
            gap = (b.when - a.when).total_seconds() / 60
            if 0 < gap <= 30 and a.kind != b.kind:
                result.warnings.append(
                    f"元データの揺れ: {name} が {a.when:%m/%d %H:%M} {a.kind}({a.berth}) と "
                    f"{b.when:%H:%M} {b.kind}({b.berth}) に{int(gap)}分差で登録されています"
                )
    return result


# ======================================================= 信号切替予定 (control)

from . import signal_rules

STATIONS = [
    signal_rules.ST_TAKASHIO_WEST, signal_rules.ST_TAKASHIO_EAST,
    signal_rules.ST_KINJO_AREA, signal_rules.ST_KINJO_NORTH,
    signal_rules.ST_NAGOYA_NORTH,
]
SIGNAL_JP = signal_rules.SIGNAL_JP

# 信号欄として妥当な字面。未知のコードでも行は捨てず、警告して残す
# （I O F X E W T OE OW XI XO XF XE XW XT ... のような1〜2文字）
_CODE_SHAPE = re.compile(r"^[A-Z]{0,2}$")


@dataclass
class SignalSlot:
    when: datetime
    signals: dict[str, str]
    vessel_name: str = ""
    kind: str = ""
    route: str = ""

    @property
    def displaced(self) -> bool:
        """船名が押し出されて表示されている行か。

        管制は10分単位でしか取得できないため、:X5 に船名があれば
        それは同時刻取得の表示上のずれである（真の時刻は船名照合で解決する）。
        """
        return bool(self.vessel_name) and self.when.minute % SLOT_MINUTES != 0


@dataclass
class ControlParse:
    slots: list[SignalSlot] = field(default_factory=list)
    updated_at: Optional[datetime] = None
    warnings: list[str] = field(default_factory=list)

    @property
    def horizon(self) -> Optional[datetime]:
        return self.slots[-1].when if self.slots else None


def parse_control(html: str) -> ControlParse:
    out = ControlParse()
    text = _TAG.sub(" ", _SCRIPT.sub("", html))
    m = re.search(r"(\d{4})年\s*(\d{1,2})月\s*(\d{1,2})日\s*(\d{1,2})時\s*(\d{1,2})分", text)
    if m:
        y, mo, d, h, mi = (int(x) for x in m.groups())
        out.updated_at = datetime(y, mo, d, h, mi)

    for cells in _rows(html):
        if len(cells) < 6:
            continue
        stamp = re.fullmatch(r"(\d{4})/(\d{2})/(\d{2})\s+(\d{2}):(\d{2})", cells[0])
        if not stamp:
            continue
        codes = [c.strip().upper() for c in cells[1:6]]
        if not all(_CODE_SHAPE.match(c) for c in codes):
            continue        # 信号現況表など別の表の行
        for c in codes:
            if c and c not in signal_rules.ALL_CODES:
                out.warnings.append(
                    f"未知の信号コード {c!r}（{cells[0]}）。"
                    "signal_rules への追加が必要です"
                )
        y, mo, d, h, mi = (int(x) for x in stamp.groups())
        rest = cells[6:]
        out.slots.append(
            SignalSlot(
                when=datetime(y, mo, d, h, mi),
                signals=dict(zip(STATIONS, codes)),
                vessel_name=(rest[0].strip() if len(rest) > 0 else ""),
                kind=(rest[1].strip() if len(rest) > 1 else ""),
                route=(rest[2].strip() if len(rest) > 2 else ""),
            )
        )
    out.slots.sort(key=lambda s: s.when)
    return out


# ================================================================ suiro.txt

def name_key(name: str) -> str:
    """船名の照合キー。表どうしの表記の揺れ（全角・半角、Ⅲ と III、
    語の間の空白の数: 入航予定の「CANADIAN  HIGHWAY」）を吸収する。"""
    return " ".join(unicodedata.normalize("NFKC", name or "").split()).upper()


@dataclass
class SuiroEntry:
    """水路入航予定の1文。航路解読の検証オラクルとして使う。"""

    raw: str
    time_text: str
    ship_type: str
    name: str
    via_kinjo: bool          # 「金城水域」を含む
    via_north: bool          # 「北航路」を含む
    via_west_route: bool     # 「西航路」を含む
    waterway: str            # 東水路 / 西水路 / 北水路
    is_arrival: bool         # 港外から入る（入港）か

    @property
    def is_tanker(self) -> bool:
        return "タンカー" in self.ship_type or "油送" in self.ship_type


_SENT = re.compile(r"(\d{1,2})時(\d{1,2})分頃、(.+?)$")


def parse_suiro(text: str) -> list[SuiroEntry]:
    entries: list[SuiroEntry] = []
    for line in text.splitlines():
        s = line.strip().strip('"').strip()
        if not s or "頃、" not in s:
            continue
        m = _SENT.match(s)
        if not m:
            continue
        h, mi, body = m.group(1), m.group(2), m.group(3)
        # 船名は船種（〜船）の直後から「およそ」の直前まで。元データには語の間が
        # 全角空白の船（IRENES　SOUTHERN）、1文字の語で始まる船（A FLENSBURG）、
        # 半角カナの船（ﾌｪﾘｰ きそ。入航予定では全角）、英字でない語を含む船がある。
        # 英字の並びだけを拾うと、英字でない語の後ろ（「〇〇 III」の III）しか
        # 残らないので、船種で区切って間を丸ごと取り、NFKC で表記をそろえる
        norm = unicodedata.normalize("NFKC", body)
        split_m = re.match(r"(.{1,12}?船)(.+?)\s*およそ", norm)
        if split_m:
            ship_type, name = split_m.group(1), split_m.group(2)
        else:
            name_m = re.search(r"([A-Z][\x20-\x7e]*?)\s*およそ", norm)
            type_m = re.match(r"([^A-Z]+?)(?=[A-Z])", norm)
            ship_type = type_m.group(1).strip("、 ") if type_m else ""
            name = name_m.group(1) if name_m else ""
        wm = re.search(r"(東水路|西水路|北水路)", body)
        entries.append(
            SuiroEntry(
                raw=s,
                time_text=f"{int(h):02d}:{int(mi):02d}",
                ship_type=ship_type,
                name=" ".join(name.split()),
                via_kinjo="金城水域" in body,
                via_north="北航路" in body,
                via_west_route="西航路" in body,
                waterway=(wm.group(1) if wm else ""),
                is_arrival=bool(re.search(r"港外から", body)),
            )
        )
    return entries
