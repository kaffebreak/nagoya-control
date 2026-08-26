"""共通のデータ型。

用語:
    管制船舶      個別に管制を取得する船。基準表の間隔規制を受ける。
    管制対象船舶  信号に従うのみで個別管制は取得しない船。
    先船/後船     自船より前/後に管制を取得している船。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from . import berths

# 航行の種類（入航予定表の「入出」列の値をそのまま使う）
ARRIVAL = "入港"
DEPARTURE = "出港"
MOVE = "移動"

# どの管制水路にも進入しない港内移動（同じふ頭の中、金城水域の中など）を表す航路。
# 東西北のいずれの文字も含まないので、Vessel.waterways は空リストになる。
ROUTE_NONE = "なし"

# 航行種別ごとに取りうる航路。画面の選択肢であると同時に入力検証にも使う。
#
# 移動は起点も終点も港内にあるため、入港・出港と違って両方向が要る
# （東北と北東、西北と北西）。配乗データ2026年上半期の港内移動112件では
# 北46 / 北西8 / 西北8 / 東北1 / 北東1 が出現した。「東」は規程上取りうるが
# 過去4年分でも実例が無い（東水路だけで完結する港内移動が稀なため）。
ROUTES_BY_KIND = {
    ARRIVAL: ["東", "東北", "東西", "西", "西北"],
    DEPARTURE: ["東", "北東", "西", "西東"],
    MOVE: [ROUTE_NONE, "北", "東", "東北", "北東", "西北", "北西"],
}

# TS岸壁に着離岸する船だけが取る航路（着岸が「東西」、離岸が「西東」）。
# 「西」の文字が入るが、これは西"航路"であって西水路には進入しない。
#   suiro.txt「西航路経由、ＴＳ２番バースから東水路に入航し、港外に向かいます」
#            （ONE MODERN 302m、出港/西東 TS2）
# 西水路は全長233mまでしか通れないので、それを超えるTS岸壁の船は港内を西航路で
# 回ってから東水路に出入りする。入航予定159件のTS岸壁14件はこの233mできれいに
# 割れており、233m以下は全て「西」、233m超（274/294/294/302m）は全て
# 「東西」「西東」だった。だから東西・西東は大型船にしか現れない。
TS_DETOUR_ROUTES = frozenset({"東西", "西東"})


def waterways_of(route: str) -> list[str]:
    """航路コードが進入する管制水路を、進入順に返す。

    管制がかかるのは航路ではなく水路への進入なので、航路コードの文字を
    そのまま水路として数えてはいけない。今のところ両者がずれるのは
    TS_DETOUR_ROUTES だけで、他は文字と水路が一致する
    （例 入港「東北」は東水路→北航路だが、北水路にも進入する。
    179mの ATLANTIC BUENAVISTA が管制船舶だったことがその裏付け）。
    """
    if route in TS_DETOUR_ROUTES:
        return ["東"]
    return [c for c in route if c in "東西北"]


# 基準表のグループ名（CSVのヘッダと一致させること）
G_ARRIVAL = "入港"
G_DEPARTURE = "出港"
G_MOVE = "港内移動"

# 長さ区分
SIZE_LARGE = "270m以上"
SIZE_MID = "175-270m未満"

# 管制は10分単位でしか取得できない
SLOT_MINUTES = 10

# 先船・後船との間隔がこれ以上あれば、種類に関わらず管制取得可能（基準表の利用にあたって 1）
FREE_GAP_MINUTES = 80


@dataclass(frozen=True)
class Vessel:
    """入航予定表の1行、またはユーザーが入力した仮想の船。"""

    name: str
    when: datetime
    kind: str                      # 入港 / 出港 / 移動
    route: str                     # 東 東北 東西 西 西北 北東 西東 北
    berth: str                     # 移動は "D57→I6" のように矢印区切り
    loa: float                     # 全長 m
    gross_tons: float = 0.0
    draft: Optional[float] = None
    flag: str = ""
    pilot: str = ""
    agent: str = ""
    meeting_len: str = ""
    is_tanker: Optional[bool] = None   # 油送船か。予定表からは判らないので None
    source: str = "schedule"           # schedule / user / signal

    # ------------------------------------------------------------------ 岸壁
    @property
    def berth_from(self) -> str:
        """出発側の岸壁。入港は港外なので空文字。"""
        if self.kind == MOVE:
            return self._split_berth()[0]
        if self.kind == DEPARTURE:
            return self.berth
        return ""

    @property
    def berth_to(self) -> str:
        """到着側の岸壁。出港は港外なので空文字。"""
        if self.kind == MOVE:
            return self._split_berth()[1]
        if self.kind == ARRIVAL:
            return self.berth
        return ""

    def _split_berth(self) -> tuple[str, str]:
        return berths.split_berth(self.berth)

    # ---------------------------------------------------------------- 使用水路
    @property
    def waterways(self) -> list[str]:
        """経路が使う管制水路を時系列で返す。例 '東北' -> ['東', '北']"""
        return waterways_of(self.route)

    @property
    def size_class(self) -> str:
        return SIZE_LARGE if self.loa >= 270 else SIZE_MID

    @property
    def slot(self) -> datetime:
        """10分スロットに丸めた時刻。"""
        return self.when.replace(
            minute=(self.when.minute // SLOT_MINUTES) * SLOT_MINUTES,
            second=0, microsecond=0,
        )

    @property
    def on_slot_boundary(self) -> bool:
        """管制時刻として妥当か（必ず10分単位のはず）。"""
        return self.when.minute % SLOT_MINUTES == 0 and self.when.second == 0

    def label(self) -> str:
        return f"{self.name} {self.when:%m/%d %H:%M} {self.kind}/{self.route} {self.berth}"


@dataclass(frozen=True)
class Category:
    """基準表の行または列を指す。"""

    group: str      # 入港 / 出港 / 港内移動
    label: str      # 東(TS岸壁) など。CSVヘッダの表記と完全一致させる

    def __str__(self) -> str:
        return f"{self.group}「{self.label}」"


@dataclass(frozen=True)
class Classified:
    """区分の結果。category が None なら間隔規制を受けない。"""

    category: Optional[Category]
    reason: str = ""
    unknown: bool = False

    @property
    def free(self) -> bool:
        return self.category is None and not self.unknown
