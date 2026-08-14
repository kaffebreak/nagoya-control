"""信号の種類と船舶区分ごとの可否。名古屋港の信号表からの転記。

出典（水路・信号所ごとに1表）:
    higashi1  東水路（高潮防波堤東信号所）
    higashi2  東水路（金城信号所【北西向きの信号板】）※金城水域から出航する船舶を対象
    kita      北水路（名古屋北信号所、金城信号所【北西向きの信号板を除く】）
    nishi1    西水路（高潮防波堤西信号所）
    nishi2    西水路（金城信号所【北西向きの信号板】）※金城水域から出航する船舶を対象

読み取りの要点:

  ・自由信号 F は管制船舶にとって「入出航不可」である。
    管制船舶は自船に対する I / O が出ているときにのみ航行できる。

  ・北水路の E / W は閉鎖ではなく、管制対象船舶に対して
    「北水路は入出航可。ただし先の水路は東だけ（E）／西だけ（W）」を示す信号。

  ・金城信号所【北西向き】は金城水域からの出航のみを規律し、
    向かう水路（東 / 西）によって別の表を引く。OE は東、OW は西が出航可。

  ・予告信号（XI XO XF XE XW XT、および X 点滅）は、これから航行を
    始める船にとっては不可。「水路内航行中の船舶は可」の但し書きは、
    すでに水路内にいる船に対するものなので、計画用途では不可として扱う。

  ・「港長の指示を受けた船舶は可」の但し書きは自動判定に含めず、
    note に残して不可側に倒す（保守的に扱う）。

  ・X は点灯（禁止信号）と点滅（予告）で小型船の扱いが異なるが、
    ページ上はどちらも "X" としか出ないため、禁止信号として扱う。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

# 船舶区分
CONTROLLED = "管制船舶"
SUBJECT = "管制対象船舶"
SMALL = "小型"          # 全長50m未満又は総トン数500トン未満

# 方向（呼び出し側の 入港/出港 と対応。入港=入航、出港=出航）
IN = "入港"
OUT = "出港"

# 信号所 -> 表
ST_TAKASHIO_WEST = "①高潮西"
ST_TAKASHIO_EAST = "②高潮東"
ST_KINJO_AREA = "③金城(金城向)"      # 北西向きの信号板。金城水域からの出航を規律
ST_KINJO_NORTH = "④金城(北向)"
ST_NAGOYA_NORTH = "⑤名古屋北"

HARBORMASTER = "港長の指示を受けた船舶は可"
IN_TRANSIT = "水路内航行中の船舶は可"


@dataclass(frozen=True)
class Permission:
    inbound: bool = False
    outbound: bool = False
    note: str = ""
    conditional: bool = False          # 条件付き（西水路のT線など）
    #  先の水路別の出航可否。北水路のE/W、金城のOE/OW/E/W で使う
    outbound_via: Optional[dict] = None

    def allows(self, direction: str, onward: Optional[str] = None) -> bool:
        if direction == IN:
            return self.inbound
        if self.outbound_via is not None and onward in self.outbound_via:
            return self.outbound_via[onward]
        return self.outbound


def _both(note: str = "", **kw) -> Permission:
    return Permission(inbound=True, outbound=True, note=note, **kw)


def _none(note: str = "", **kw) -> Permission:
    return Permission(inbound=False, outbound=False, note=note, **kw)


def _in_only(note: str = "", **kw) -> Permission:
    return Permission(inbound=True, outbound=False, note=note, **kw)


def _out_only(note: str = "", **kw) -> Permission:
    return Permission(inbound=False, outbound=True, note=note, **kw)


# 予告信号（航行開始しようとする船にとっては不可）
_FORECAST = {
    CONTROLLED: _none(IN_TRANSIT),
    SUBJECT: _none(IN_TRANSIT),
    SMALL: _both(),
}
# 禁止信号 X（点灯）
_PROHIBIT = {
    CONTROLLED: _none(),
    SUBJECT: _none(),
    SMALL: _none("港長の指示する船舶のみ入出航可"),
}


# ===================================================== 東水路（高潮防波堤東信号所）
EAST = {
    "I": {CONTROLLED: _in_only(), SUBJECT: _in_only(HARBORMASTER + "（出航）"), SMALL: _both()},
    "O": {CONTROLLED: _out_only(), SUBJECT: _out_only(HARBORMASTER + "（入航）"), SMALL: _both()},
    "F": {CONTROLLED: _none(), SUBJECT: _both(), SMALL: _both()},
    "X": _PROHIBIT,
    "XI": _FORECAST, "XO": _FORECAST, "XF": _FORECAST,
}

# ===================================================== 西水路（高潮防波堤西信号所）
WEST = {
    "I": {CONTROLLED: _in_only(), SUBJECT: _in_only(), SMALL: _both()},
    "O": {CONTROLLED: _out_only(), SUBJECT: _out_only(), SMALL: _both()},
    "F": {CONTROLLED: _none(), SUBJECT: _both(), SMALL: _both()},
    # T: 管制船舶はT線以西にかぎり入航可。範囲判定はしないので条件付きとして扱う
    "T": {
        CONTROLLED: Permission(inbound=True, outbound=False, conditional=True,
                               note="T線（飛島ふ頭南東端〜ポートアイランド北東端）以西にかぎり入航可"),
        SUBJECT: _both(),
        SMALL: _both(),
    },
    "X": _PROHIBIT,
    "XI": _FORECAST, "XO": _FORECAST, "XF": _FORECAST, "XT": _FORECAST,
}

# ============================ 北水路（名古屋北信号所、金城信号所【北西向き除く】）
NORTH = {
    "I": {CONTROLLED: _in_only(), SUBJECT: _in_only(), SMALL: _both()},
    "O": {CONTROLLED: _out_only(), SUBJECT: _out_only(), SMALL: _both()},
    "F": {CONTROLLED: _none(), SUBJECT: _both(), SMALL: _both()},
    # E / W は閉鎖ではない。北水路は通れるが、先の水路が限定される
    "E": {
        CONTROLLED: _none(),
        SUBJECT: Permission(inbound=True, outbound=True,
                            outbound_via={"東": True, "西": False},
                            note="北水路入出航可。東水路向け出航可、西水路向け出航不可"),
        SMALL: _both(),
    },
    "W": {
        CONTROLLED: _none(),
        SUBJECT: Permission(inbound=True, outbound=True,
                            outbound_via={"東": False, "西": True},
                            note="北水路入出航可。西水路向け出航可、"
                                 "東水路向け出航不可（" + HARBORMASTER + "）"),
        SMALL: _both(),
    },
    "X": _PROHIBIT,
    "XI": _FORECAST, "XO": _FORECAST, "XF": _FORECAST, "XE": _FORECAST,
    "XW": {
        CONTROLLED: _none(IN_TRANSIT),
        SUBJECT: _none(IN_TRANSIT + "、" + HARBORMASTER + "（出航）"),
        SMALL: _both(),
    },
}

# ======================= 金城信号所【北西向き】: 金城水域からの出航のみを規律
# 向かう水路によって表が変わる。入航の概念は無い。
KINJO_TO_EAST = {
    "I": {CONTROLLED: _none(), SUBJECT: _none(HARBORMASTER), SMALL: _out_only()},
    "O": {CONTROLLED: _out_only(), SUBJECT: _out_only(), SMALL: _out_only()},
    "F": {CONTROLLED: _none(), SUBJECT: _out_only(), SMALL: _out_only()},
    "OE": {CONTROLLED: _out_only(), SUBJECT: _out_only(), SMALL: _out_only()},
    "OW": {CONTROLLED: _none(), SUBJECT: _none(HARBORMASTER), SMALL: _out_only()},
    "E": {CONTROLLED: _none(), SUBJECT: _out_only(), SMALL: _out_only()},
    "W": {CONTROLLED: _none(), SUBJECT: _none(HARBORMASTER), SMALL: _out_only()},
    "X": {CONTROLLED: _none(), SUBJECT: _none(),
          SMALL: _none("港長の指示する船舶のみ出航可")},
    "XI": {CONTROLLED: _none(), SUBJECT: _none(HARBORMASTER), SMALL: _out_only()},
    "XO": {CONTROLLED: _none(), SUBJECT: _none(HARBORMASTER), SMALL: _out_only()},
    "XF": {CONTROLLED: _none(), SUBJECT: _none(HARBORMASTER), SMALL: _out_only()},
    "XE": {CONTROLLED: _none(), SUBJECT: _none(HARBORMASTER), SMALL: _out_only()},
    "XW": {CONTROLLED: _none(), SUBJECT: _none(HARBORMASTER), SMALL: _out_only()},
}

KINJO_TO_WEST = {
    "I": {CONTROLLED: _none(), SUBJECT: _none(), SMALL: _out_only()},
    "O": {CONTROLLED: _out_only(), SUBJECT: _out_only(), SMALL: _out_only()},
    "F": {CONTROLLED: _none(), SUBJECT: _out_only(), SMALL: _out_only()},
    "OE": {CONTROLLED: _none(), SUBJECT: _none(), SMALL: _out_only()},
    "OW": {CONTROLLED: _out_only(), SUBJECT: _out_only(), SMALL: _out_only()},
    "E": {CONTROLLED: _none(), SUBJECT: _none(), SMALL: _out_only()},
    "W": {CONTROLLED: _none(), SUBJECT: _out_only(), SMALL: _out_only()},
    "X": {CONTROLLED: _none(), SUBJECT: _none(),
          SMALL: _none("港長の指示する船舶のみ出航可")},
    "XI": {CONTROLLED: _none(), SUBJECT: _none(), SMALL: _out_only()},
    "XO": {CONTROLLED: _none(), SUBJECT: _none(), SMALL: _out_only()},
    "XF": {CONTROLLED: _none(), SUBJECT: _none(), SMALL: _out_only()},
    "XE": {CONTROLLED: _none(), SUBJECT: _none(), SMALL: _out_only()},
    "XW": {CONTROLLED: _none(), SUBJECT: _none(), SMALL: _out_only()},
}

# ページ上に現れうる信号コードの全体
ALL_CODES = sorted(
    set(EAST) | set(WEST) | set(NORTH) | set(KINJO_TO_EAST) | set(KINJO_TO_WEST)
)

SIGNAL_JP = {
    "I": "入航信号", "O": "出航信号", "F": "自由信号", "X": "禁止信号",
    "E": "特殊信号(東)", "W": "特殊信号(西)", "T": "特殊信号(T線)",
    "OE": "特殊信号(東出航)", "OW": "特殊信号(西出航)",
    "XI": "予告(→I)", "XO": "予告(→O)", "XF": "予告(→F)",
    "XE": "予告(→E)", "XW": "予告(→W)", "XT": "予告(→T)",
    "": "―",
}


def table_for(station: str, onward: Optional[str] = None) -> Optional[dict]:
    """信号所（と金城の場合は向かう水路）に対応する表を返す。"""
    if station == ST_TAKASHIO_EAST:
        return EAST
    if station == ST_TAKASHIO_WEST:
        return WEST
    if station in (ST_KINJO_NORTH, ST_NAGOYA_NORTH):
        return NORTH
    if station == ST_KINJO_AREA:
        if onward == "西":
            return KINJO_TO_WEST
        return KINJO_TO_EAST      # 既定は東水路向け
    return None


def lookup(
    station: str, code: str, vessel_class: str, onward: Optional[str] = None
) -> Optional[Permission]:
    """該当する Permission。表に無いコードなら None（呼び出し側で警告する）。"""
    tbl = table_for(station, onward)
    if tbl is None:
        return None
    row = tbl.get(code.strip().upper())
    if row is None:
        return None
    return row.get(vessel_class)


def governs_departure_only(station: str) -> bool:
    """金城信号所【北西向き】は出航のみを規律する。"""
    return station == ST_KINJO_AREA
