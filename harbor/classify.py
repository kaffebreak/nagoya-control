"""船舶区分の判定。

（１）管制船舶
      東水路を航行する船舶にあっては、全長270m以上
      北水路または西水路を航行する船舶にあっては、全長175m以上
      油送船にあっては、各水路とも、総トン数5千t以上

（２）管制対象船舶
      東水路を航行する船舶にあっては、全長50m以上270m未満（総トン数500t未満を除く）
      北水路または西水路を航行する船舶にあっては、全長50m以上175m未満（総トン数500t未満を除く）

（１）（２）はどちらも「〜水路を航行する船舶にあっては」と水路の航行を前提にしている。
このためどの管制水路にも進入しない港内移動（同じふ頭の面どうし、金城水域の中）は
どちらにも当たらず、対象外とする。

経路が複数の水路にまたがる場合、いずれか1つでも管制船舶の条件を満たせば管制船舶とする。
これが基準表に「東⇒北」系だけ 270m以上 / 175-270m未満 の区分がある理由であり、
実データでも純東水路の270m未満は全て K5（油送船バース）である。

「油送船」の規程上の定義（原文）:
  原油、液化石油ガスもしくは密閉式引火点測定器により測定した引火点摂氏23度未満の
  液体を積載している船舶または、引火性もしくは爆発性の蒸気を発する物質を荷卸し後、
  ガス検定を行い火災もしくは爆発のおそれがないことを船長が確認していない船舶をいう。

LPG（液化石油ガス）を積載する船舶は明示的に含まれる。K5の実データが
LILAC PROMENADE・KODAIJISAN・PYXIS ALFA 等のVLGC（LPG運搬船）ばかりなのはこのため。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Optional

# 区分
CONTROLLED = "管制船舶"          # 個別に管制を取得する。基準表の間隔規制を受ける
SUBJECT = "管制対象船舶"          # 信号に従うのみ
EXEMPT = "対象外"                # 管制も信号規制も受けない

LOA_EAST = 270.0
LOA_NORTH_WEST = 175.0
LOA_MIN = 50.0
GT_TANKER = 5000.0
GT_MIN = 500.0

_THRESHOLD = {"東": LOA_EAST, "北": LOA_NORTH_WEST, "西": LOA_NORTH_WEST}


@dataclass(frozen=True)
class VesselClass:
    kind: str          # CONTROLLED / SUBJECT / EXEMPT
    reason: str

    @property
    def is_controlled(self) -> bool:
        return self.kind == CONTROLLED

    @property
    def is_subject(self) -> bool:
        return self.kind == SUBJECT

    def __str__(self) -> str:
        return f"{self.kind}（{self.reason}）"


def classify(
    *,
    loa: float,
    gross_tons: float,
    waterways: Iterable[str],
    is_tanker: Optional[bool] = None,
) -> VesselClass:
    ways = [w for w in waterways if w in _THRESHOLD]

    # どの管制水路にも進入しない移動（同じふ頭の中、金城水域の中など）。
    # 管制船舶・管制対象船舶はどちらも「〜水路を航行する船舶にあっては」と
    # 水路の航行を前提に定義されているので、水路に出ないならどちらにも当たらない。
    # 油送船5千t以上の規定も「各水路とも」なので同じく効かない。
    # 根拠: 配乗データ 2026/01/16 BL→BW（潮見ふ頭内、CS HANA、油送船 GT5,273t、
    # 全長109.6m）は管制を取っていない。同型のCS BREEZEは同じ油送船・同じ全長でも
    # BW→S5（潮見ふ頭→空見ふ頭。北水路を通る）で管制を取っており、
    # 水路に出るかどうかで割れている。
    if not ways:
        return VesselClass(EXEMPT, "管制水路に進入しない")

    if is_tanker and gross_tons >= GT_TANKER:
        return VesselClass(
            CONTROLLED, f"油送船で総トン数{gross_tons:,.0f}t（5千t以上）"
        )

    for w in ways:
        if loa >= _THRESHOLD[w]:
            return VesselClass(
                CONTROLLED,
                f"{w}水路を全長{loa:.0f}m で航行（{_THRESHOLD[w]:.0f}m以上）",
            )

    if loa < LOA_MIN:
        return VesselClass(EXEMPT, f"全長{loa:.0f}m は50m未満")
    if gross_tons and gross_tons < GT_MIN:
        return VesselClass(EXEMPT, f"総トン数{gross_tons:,.0f}t は500t未満")

    limits = "・".join(
        f"{w}水路{_THRESHOLD[w]:.0f}m" for w in dict.fromkeys(ways)
    ) or "該当水路なし"
    return VesselClass(
        SUBJECT, f"全長{loa:.0f}m は管制船舶の基準（{limits}）に達しない"
    )


def classify_vessel(v) -> VesselClass:
    """Vessel から区分を求める。"""
    return classify(
        loa=v.loa,
        gross_tons=v.gross_tons,
        waterways=v.waterways,
        is_tanker=v.is_tanker,
    )
