"""ドメインロジックの検証。

外部アクセスはせず tests/fixtures/ の保存済みデータだけを使う。
"""
from __future__ import annotations

import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from harbor import (berths, categories, classify, judge, models, parse,  # noqa: E402
                    route_rules, table)
from harbor.models import Vessel  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"
REFERENCE = date(2026, 8, 15)


@pytest.fixture(scope="session")
def tbl():
    return table.load()


@pytest.fixture(scope="session")
def scheduled():
    html = (FIXTURES / "schedule_3.html").read_text(encoding="utf-8")
    return parse.parse_schedule(html, reference=REFERENCE)


@pytest.fixture(scope="session")
def suiro():
    return parse.parse_suiro((FIXTURES / "suiro.txt").read_text(encoding="utf-8"))


def _v(**kw) -> Vessel:
    base = dict(
        name="TEST", when=datetime(2026, 8, 15, 12, 0), kind="入港",
        route="東", berth="F11", loa=300.0, gross_tons=100000.0,
    )
    base.update(kw)
    return Vessel(**base)


# ------------------------------------------------------------------- 基準表
def test_table_shape(tbl):
    assert tbl.shape == (24, 21)
    assert len(tbl) == 504


def test_table_groups(tbl):
    from collections import Counter
    assert Counter(c.group for c in tbl.cols) == {"入港": 8, "出港": 7, "港内移動": 6}
    assert Counter(r.group for r in tbl.rows) == {"入港": 9, "出港": 8, "港内移動": 7}


def test_lk_is_row_only(tbl):
    """東(L,K岸壁) は行にだけ存在し、列には存在しない。"""
    labels_row = {r.label for r in tbl.rows}
    labels_col = {c.label for c in tbl.cols}
    assert "東(L,K岸壁)" in labels_row
    assert "東(L,K岸壁)" not in labels_col
    assert {"木材⇒北", "U岸・金⇒北"} <= labels_row
    assert "木材・U岸・金⇒北" in labels_col


def test_cell_notes(tbl):
    from harbor.models import Category
    # free※1 は通常フリー、先船後船とも金なら30分
    c = tbl.get(Category("入港", "東⇒金"), Category("港内移動", "木材・U岸・金⇒北"))
    assert c.raw == "free※1"
    assert c.required_minutes(both_kinjo=False) == 0
    assert c.required_minutes(both_kinjo=True) == 30

    # 10※3 は同時2隻可、L/K を含めば3隻可
    d = tbl.get(Category("出港", "東"), Category("出港", "東"))
    assert d.raw == "10※3"
    assert d.required_minutes() == 10
    assert d.simultaneous_limit(involves_lk=False) == 2
    assert d.simultaneous_limit(involves_lk=True) == 3


# ------------------------------------------------- PDF記載の利用例（実地検証）
def test_pdf_worked_example(tbl):
    """PDF「基準表の利用にあたって」の【例】をそのまま再現する。

    R1岸壁からの出港船が東水路出港管制を取得する場合:
      ① 先船が I5 東水路入港船 -> 40分必要
      ② 後船が I5 東水路経由入港船 -> 60分必要
         後船が W78 西水路経由入航船 -> 30分必要
    """
    from harbor.models import Category

    own = _v(kind="出港", route="東", berth="R1", loa=200.0)
    assert str(categories.row(own).category) == "出港「金⇒東」"

    arriving_i5 = _v(kind="入港", route="東北", berth="I5", loa=300.0)
    assert tbl.get(categories.row(arriving_i5).category,
                   categories.col(own).category).required_minutes() == 40

    assert tbl.get(categories.row(own).category,
                   categories.col(arriving_i5).category).required_minutes() == 60

    arriving_w78 = _v(kind="入港", route="西", berth="W78", loa=200.0)
    assert str(categories.col(arriving_w78).category) == "入港「西⇒金」"
    assert tbl.get(categories.row(own).category,
                   categories.col(arriving_w78).category).required_minutes() == 30


# ------------------------------------------------------------------ 岸壁分類
@pytest.mark.parametrize("berth,area", [
    ("TS1", berths.TS), ("TS2", berths.TS),
    ("K5", berths.EAST_LK), ("L2", berths.EAST_LK),
    ("F11", berths.EAST), ("F13", berths.EAST),
    ("F8", berths.NORTH), ("F14", berths.EAST),      # F14 は F11・F13 の並び
    ("D3", berths.NORTH),                             # ガーデンふ頭。弥冨ではない
    ("D4", berths.UNKNOWN), ("D9", berths.UNKNOWN),   # 所在を確かめていない1桁の D
    ("D1", berths.NORTH), ("D2", berths.NORTH),       # D3 と同じガーデンふ頭
    ("D7", berths.WEST),
    ("C5", berths.NORTH), ("I6", berths.NORTH), ("D57", berths.NORTH),
    ("D78", berths.KINJO), ("D94", berths.KINJO), ("R3", berths.KINJO),
    ("D99", berths.TIMBER), ("U2", berths.UGISHI),
    ("D6", berths.WEST), ("T2", berths.WEST), ("V2", berths.KINJO),
    # 配乗データ（港内移動）に現れる岸壁
    ("D52", berths.NORTH), ("D62", berths.NORTH),
    ("G1", berths.EAST), ("J5", berths.EAST),
    ("JT", berths.EAST), ("JS", berths.EAST),
    ("S5", berths.NORTH),
])
def test_berth_areas(berth, area):
    assert berths.area_of(berth) == area


def test_hyphenated_d_differs_from_two_digit():
    """D6（西側。旧W-6）と D56（北エリア。旧W56）は別岸壁。正規化しすぎない。"""
    assert berths.area_of("D6") == berths.WEST
    assert berths.area_of("D56") == berths.NORTH


def test_kinjo_north_face_covers_d52_to_d62():
    """金城ふ頭の北航路側は D52〜D62。D52 は配乗データの F13→D52 に現れる。

    基準表の「金」は金城水域に面する D70〜D85 側だけを指すので、ここは north。
    範囲外まで広げないこと（D63 は根拠が無いので推測しない）。
    """
    assert berths.area_of("D52") == berths.NORTH
    assert berths.area_of("D62") == berths.NORTH
    assert berths.area_of("D63") == berths.UNKNOWN


def test_kitahama_berths_are_east():
    """G1 J5 JT JS は北浜ふ頭で東水路側。

    根拠: 配乗データで JS→BH2(潮見ふ頭) が EN（東水路→北水路）、BH2→JS が NE。
    北浜どうしの移動（J5↔G1、JT→J5 等 8件）は全て管制なしで同一ふ頭。
    """
    for b in ("G1", "J5", "JT", "JS"):
        assert berths.area_of(b) == berths.EAST, b


def test_soramimi_s5_is_north_side():
    """S5 は空見ふ頭。潮見ふ頭とは北水路で隔てられている。

    根拠: BW(潮見)→S5 が N- で管制取得（CS BREEZE、油送船GT5273、LOA109.6m）。
    同じ潮見ふ頭内の BL→BW は管制なしなので、S5 は潮見の外。
    """
    assert berths.area_of("S5") == berths.NORTH


# ------------------------------------------------------ Wシリーズ→Dシリーズ読み替え
@pytest.mark.parametrize("legacy,canonical", [
    ("W78", "D78"), ("W94", "D94"), ("W57", "D57"),
    ("W-6", "D6"), ("W-7", "D7"), ("W99", "D99"),
])
def test_legacy_w_input_translates_to_d(legacy, canonical):
    """入航予定データは今も W 表記で届くが、内部表現は D に統一する。"""
    assert berths.normalize(legacy) == canonical
    assert berths.area_of(legacy) == berths.area_of(canonical)


def test_canonical_berth_translates_move_arrow():
    """港内移動の「移動元→移動先」は両側ともハイフンを落とす（Wは併せてDに読み替え）。"""
    assert berths.canonical_berth("W57→I-6") == "D57→I6"
    assert berths.canonical_berth("C-5→W77") == "C5→D77"
    assert berths.canonical_berth("T-2") == "T2"


def test_canonical_berth_converts_every_leg():
    """区切りが2つ以上あっても、先頭区間だけ変換して残りを素通しにしない。"""
    assert berths.canonical_berth("W1→W2→W3") == "D1→D2→D3"


def test_canonical_berth_tolerates_empty_like_normalize():
    """normalize が空文字を返す入力で、canonical_berth だけ落ちることがない。"""
    assert berths.canonical_berth("") == berths.normalize("") == ""
    assert berths.canonical_berth(None) == berths.normalize(None) == ""


def test_vessel_split_berth_shares_separators_with_canonical():
    """berth_from/berth_to と canonical_berth が同じ区切り定義を使う。"""
    for sep in berths.BERTH_SEPS:
        v = _v(kind="移動", route="北", berth=f"D53{sep}C5")
        assert (v.berth_from, v.berth_to) == ("D53", "C5"), sep


@pytest.mark.parametrize("legacy,canonical", [
    ("I-6", "I6"), ("C-5", "C5"), ("K-5", "K5"), ("L-2", "L2"),
    ("U-2", "U2"), ("T-2", "T2"), ("V-2", "V2"), ("B-W", "BW"),
])
def test_non_w_hyphens_are_dropped_too(legacy, canonical):
    """W以外の岸壁もハイフンは落とす。エリア判定はどちらの表記でも同じ結果になる。"""
    assert berths.normalize(legacy) == canonical
    assert berths.area_of(legacy) == berths.area_of(canonical)


# ------------------------------------------------ 水路に進入しない港内移動
@pytest.mark.parametrize("berth,expected", [
    # 同じ面どうし
    ("J5→G1", True),      # 北浜ふ頭の中
    ("F13→F11", True),    # 東海元浜ふ頭の中
    ("I6→C5", True),      # 新宝ふ頭の中
    ("D79→D78", True),    # 金城ふ頭の金城水域側の中
    ("I5→I5", True),      # 同じ岸壁への付け替え
    # 双方が金城水域に面する
    ("D77→D6", True),     # 金城水域側 → 弥冨ふ頭
    ("TS2→D83", True),    # 飛島ふ頭 → 金城水域側
    ("TS1→R3", True),     # 飛島ふ頭 → 飛島ふ頭の金城水域側
    # 面が違い、金城水域も共有しない
    ("D53→D77", False),   # 金城ふ頭の北航路側 → 金城水域側。ふ頭を回り込む
    ("C5→D53", False),
    ("I6→D6", False),
    ("BW→S5", False),     # 潮見ふ頭 → 空見ふ頭
    ("J5→D83", False),    # 北浜ふ頭 → 金城水域側。東水路を通る
    # V2 は空見ふ頭の西側で、金城水域の奥に面する
    ("V2→D77", True),     # 双方が金城水域に面する
    ("V2→C5", False),
    ("V2→S5", False),     # 同じ空見ふ頭でも S5 は東側。面が違うので水路に出る
    ("V2→V2", True),      # 同じ岸壁での付け替えは水路に出ない
    ("F14→F11", True),    # F14 は F11・F13 と同じ並び
    ("F14→C5", False),
    ("D77→D3", False),    # D3 はガーデンふ頭。弥冨（金城水域に面する）と混同しない
    ("D77→D1", False),    # D1, D2 も D3 と同じガーデンふ頭
    ("D1→D3", True),
    ("D77→D4", None),     # 所在を確かめていない岸壁は判定しない
    ("D53", None),        # 移動ではない
])
def test_move_waterway_free(berth, expected):
    assert berths.move_waterway_free(berth) is expected


def test_same_wharf_is_not_enough_for_a_free_move():
    """同じふ頭でも面が違えば水路に出る。逆に同じ水路に面していても離れれば通航する。

    D53→D77 は同じ金城ふ頭だが北航路側と金城水域側で面が違い、実績7件が全て
    管制あり（175m以上）。北浜ふ頭と潮見ふ頭はどちらも東水路に面するが、
    JS→BH2 の実績は東北。
    """
    assert berths.move_waterway_free("D53→D77") is False
    assert berths.move_waterway_free("JS→BH2") is False


def test_waterway_free_move_is_exempt():
    """水路に進入しない移動は、油送船5千t以上でも対象外。

    配乗データ 2026/01/16 BL→BW（潮見ふ頭の中、CS HANA、油送船 GT5,273t、
    全長109.6m）は管制を取っていない。同型のCS BREEZEは同じ諸元でも
    BW→S5（潮見→空見。北水路を通る）で管制を取っている。

    管制船舶・管制対象船舶はどちらも「〜水路を航行する船舶にあっては」と
    水路の航行を前提に定義されているので、水路に出ないならどちらでもない。
    """
    free = classify.classify(loa=109.6, gross_tons=5273, waterways=[], is_tanker=True)
    assert free.kind == classify.EXEMPT
    uses = classify.classify(loa=109.6, gross_tons=5273, waterways=["北"], is_tanker=True)
    assert uses.is_controlled


def test_waterway_free_is_exempt_regardless_of_size():
    """水路に出ない移動は寸法によらず対象外。管制対象船舶には落とさない。

    管制対象船舶は「全長50m以上270m未満（総トン数500t未満を除く）」なので、
    50m未満・500t未満が管制対象船舶になることはない。区分を取り違えると
    server が信号表で SMALL ではなく SUBJECT を引き、予告信号のとき
    通航可のところを不可と出してしまう。
    """
    for loa, gt in [(40, 180), (100, 400), (228.7, 30000)]:
        cls = classify.classify(loa=loa, gross_tons=gt, waterways=[])
        assert cls.kind == classify.EXEMPT, (loa, gt, cls)
        assert not cls.is_subject


def test_waterway_free_move_has_no_interval():
    v = _v(kind="移動", route=models.ROUTE_NONE, berth="D77→D6", loa=228.7)
    assert categories.row(v).free
    assert categories.col(v).free
    assert classify.classify_vessel(v).kind == classify.EXEMPT


def test_move_routes_include_none():
    """航路「なし」は移動の選択肢に入っている（画面の既定になる）。"""
    assert models.ROUTE_NONE in models.ROUTES_BY_KIND[models.MOVE]
    assert models.ROUTE_NONE not in models.ROUTES_BY_KIND[models.ARRIVAL]
    v = _v(kind="移動", route=models.ROUTE_NONE, berth="J5→G1", loa=228.9)
    assert v.waterways == []


def test_unknown_berth_is_not_guessed():
    assert berths.area_of("ZZ9") == berths.UNKNOWN
    v = _v(kind="入港", route="東", berth="ZZ9")
    assert categories.row(v).unknown


# ---------------------------------------------------------- 東西・西東（TS岸壁）
def test_ts_detour_route_does_not_enter_west_waterway():
    """「東西」「西東」の「西」は西航路で、西水路には進入しない。

    suiro.txt の ONE MODERN（出港/西東 TS2、302m）は
    「西航路経由、ＴＳ２番バースから東水路に入航し、港外に向かいます」。
    西水路は233mまでなので、それを超えるTS岸壁の船は港内を西航路で回って
    東水路へ出る。これが東西・西東が大型船にしか現れない理由。
    """
    assert models.waterways_of("西東") == ["東"]
    assert models.waterways_of("東西") == ["東"]
    # 他の航路は文字と水路が一致する
    assert models.waterways_of("東北") == ["東", "北"]
    assert models.waterways_of("西北") == ["西", "北"]
    assert models.waterways_of("北東") == ["北", "東"]


def test_ts_detour_route_is_not_capped_at_233m():
    """TS岸壁の東西・西東は西水路の233m制限を受けない。

    受けるとしたら実績の ONE MODERN 302m が入力エラーになってしまう。
    """
    for route, loa in [("西東", 302.0), ("西東", 294.0), ("東西", 294.0), ("東西", 274.0)]:
        assert route_rules.route_feasible(route, loa, "TS2") is None, (route, loa)
    # 素の「西」は233mで頭打ちのまま
    assert route_rules.route_feasible("西", 233.0, "TS1") is None
    assert route_rules.route_feasible("西", 234.0, "TS1") is not None


def test_ts_detour_route_classified_by_east_waterway():
    """理由文も東水路になる。西水路175mで判定してはいけない。"""
    v = _v(kind="出港", route="西東", berth="TS2", loa=302.0, gross_tons=78316)
    cls = classify.classify_vessel(v)
    assert cls.is_controlled
    assert "東水路" in cls.reason and "西水路" not in cls.reason
    # 基準表は入出港とも「東(TS岸壁)」（航路名に西が入っても変わらない）
    assert categories.row(v).category == models.Category("出港", "東(TS岸壁)")
    arr = _v(kind="入港", route="東西", berth="TS1", loa=294.0)
    assert categories.row(arr).category == models.Category("入港", "東(TS岸壁)")


def test_north_leg_still_counts_as_waterway():
    """「北航路経由」と書かれていても北水路の管制は取る。

    suiro.txt の ATLANTIC BUENAVISTA（入港/東北 F8、179m、ばら積み船）は
    「港外から東水路に入航し、北航路経由、Ｆ８番バース」と書かれているが、
    水路入航予定＝管制船舶の一覧に載っている。179mは東水路の270mに届かない
    ので、北が管制水路として効いていなければ管制船舶にならない。
    """
    v = _v(kind="入港", route="東北", berth="F8", loa=179.0, gross_tons=22669)
    assert v.waterways == ["東", "北"]
    assert classify.classify_vessel(v).is_controlled


# ------------------------------------------------------- V2（空見ふ頭のフェリー）
def test_v2_is_kinjo_via_kinjo_water_area():
    """V2 は金城水域経由で着離岸するので基準表は「金」。

    実績は太平洋フェリーの199.0m / 15,762・15,795t で入港西・出港西のみ。
    175m以上なので管制船舶として基準表を引く。
    """
    assert berths.area_of("V2") == berths.KINJO
    arr = _v(kind="入港", route="西", berth="V2", loa=199.0, gross_tons=15795)
    dep = _v(kind="出港", route="西", berth="V2", loa=199.0, gross_tons=15795)
    assert categories.row(arr).category == models.Category("入港", "西⇒金")
    assert categories.row(dep).category == models.Category("出港", "金⇒西")


def test_v2_reachable_from_both_routes():
    """V2 は東航路・西航路のどちらからでもアクセスできる（フェリーは199m）。"""
    for route in ("東", "西"):
        assert route_rules.route_feasible(route, 199.0, "V2") is None


def test_v2_faces_kinjo_water_on_the_west_side_of_sorami():
    """V2 は空見ふ頭の西側で、金城水域の奥に面する。同じふ頭の S5 は東側。

    利用者の実務知識（2026-12-24）。それまでは面が分からず、港内移動の判定を
    保留していた。金城水域に面する岸壁どうしは水路に出ず、S5 や北エリアとは
    面が違うので水路に出る。

    かつて area が west だったため、基準表で「木材」側に入っていた
    （TIMBER_SIDE に west が含まれる）。空見ふ頭は木材ふ頭より西ではない。
    """
    assert berths.face_of("V2") == "空見金城水域側" and berths.faces_kinjo("V2")
    assert berths.face_of("S5") == "空見" and not berths.faces_kinjo("S5")
    assert berths.move_waterway_free("V2→D78") is True
    assert berths.move_waterway_free("V2→S5") is False
    assert berths.area_of("V2") not in berths.TIMBER_SIDE


# ------------------------------------------------------------------ 航路制限
def test_west_route_loa_limit():
    assert route_rules.route_feasible("西", 233.0, "D78") is None
    assert route_rules.route_feasible("西", 234.0, "D78") is not None


def test_east_route_capped_at_233_for_restricted_berths():
    """弥冨・鍋田は東航路も使えるが、233m超では西航路のみになる。"""
    assert route_rules.route_feasible("東", 233.0, "D6") is None
    assert route_rules.route_feasible("東", 234.0, "D6") is not None
    assert route_rules.route_feasible("東", 233.0, "D7") is None
    assert route_rules.route_feasible("東", 234.0, "D7") is not None


def test_yatomi_roro_exception():
    assert route_rules.route_feasible("西", 265.0, "D6", is_roro=True) is None
    assert route_rules.route_feasible("西", 266.0, "D6", is_roro=True) is not None
    # RORO届けでも弥冨ふ頭以外は233m止まり
    assert route_rules.route_feasible("西", 250.0, "D78", is_roro=True) is not None
    # 弥冨ふ頭でもRORO届けが無ければ233m止まり
    assert route_rules.route_feasible("西", 250.0, "D6", is_roro=False) is not None


def test_nabeta_t1_t2_under_300():
    """西は300m未満（ちょうど300mは不可）。東は233m超で不可。"""
    assert route_rules.route_feasible("西", 299.0, "T1") is None
    assert route_rules.route_feasible("西", 300.0, "T2") is not None
    assert route_rules.route_feasible("東", 250.0, "T1") is not None


def test_nabeta_t3_up_to_240():
    """240mは以下なのでちょうど240mは可。"""
    assert route_rules.route_feasible("西", 240.0, "T3") is None
    assert route_rules.route_feasible("西", 241.0, "T3") is not None


def test_move_berths_are_split_before_matching():
    """港内移動の "D57→D7" は区間に割ってから特例岸壁と突き合わせる。

    矢印付きの文字列に normalize を掛けるとどの特例にも一致せず、
    弥冨・鍋田の制限が素通りしてしまう。
    """
    assert route_rules._target_berths("D57→D7") == ("D57", "D7")
    assert route_rules._target_berths("D78") == ("D78",)
    assert route_rules._target_berths("I5→I5") == ("I5",)   # 同一岸壁は1つに畳む
    # 弥冨が絡む移動では東航路233m超が弾かれる
    assert route_rules.route_feasible("東北", 300.0, "D7→C5") is not None
    assert route_rules.route_feasible("東北", 233.0, "D7→C5") is None


def test_move_west_limit_uses_the_permissive_end():
    """西航路の特例は岸壁に付くので、移動では緩いほうの端で判定する。

    I6→D6 のRORO250mは、西航路側にあるのが弥冨のD6（265mまで可）なので通す。
    北エリアのI6に一般制限233mを当てて弾いてはいけない。
    """
    assert route_rules.route_feasible("北西", 250.0, "I6→D6", is_roro=True) is None
    assert route_rules.route_feasible("北西", 266.0, "I6→D6", is_roro=True) is not None
    # RORO届けが無ければ弥冨でも233m止まり
    assert route_rules.route_feasible("北西", 250.0, "I6→D6") is not None


def test_w94_and_t1_examples_from_user():
    """ユーザー提供の具体例。D94（旧W94）は特例なしの「普通の岸壁」、T1は特例岸壁。"""
    # D94（金城・普通の岸壁）: 200mは東西とも可、270mは東のみ（西は233m超で不可）
    assert route_rules.route_feasible("東", 200.0, "D94") is None
    assert route_rules.route_feasible("西", 200.0, "D94") is None
    assert route_rules.route_feasible("東", 270.0, "D94") is None
    assert route_rules.route_feasible("西", 270.0, "D94") is not None

    # T1（鍋田・特例岸壁）: 200mは東西とも可、270mは西のみ（東は233m超で不可）
    assert route_rules.route_feasible("東", 200.0, "T1") is None
    assert route_rules.route_feasible("西", 200.0, "T1") is None
    assert route_rules.route_feasible("東", 270.0, "T1") is not None
    assert route_rules.route_feasible("西", 270.0, "T1") is None


# ------------------------------------------------------------------ 航路解読
def test_kinjo_comes_from_berth_not_route():
    """航路列は「西」でも、岸壁が金城なら基準表は「西⇒金」。"""
    v = _v(kind="入港", route="西", berth="D78", loa=199.0)
    assert str(categories.row(v).category) == "入港「西⇒金」"
    u = _v(kind="入港", route="西", berth="U2", loa=199.0)
    assert str(categories.row(u).category) == "入港「西」"


def test_ts_via_east_is_ts_category():
    """航路 東西/西東 は TS岸壁の大型船のみ。基準表は「東(TS岸壁)」。"""
    a = _v(kind="入港", route="東西", berth="TS1", loa=294.0)
    assert str(categories.row(a).category) == "入港「東(TS岸壁)」"
    d = _v(kind="出港", route="西東", berth="TS2", loa=302.0)
    assert str(categories.row(d).category) == "出港「東(TS岸壁)」"


def test_lk_collapses_on_column_axis():
    v = _v(kind="出港", route="東", berth="K5", loa=179.0)
    assert str(categories.row(v).category) == "出港「東(L,K岸壁)」"
    assert str(categories.col(v).category) == "出港「東」"


def test_north_internal_move_is_free():
    v = _v(kind="移動", route="北", berth="D53→C5", loa=199.0)
    assert categories.row(v).free
    assert categories.col(v).free


def test_move_to_kinjo():
    v = _v(kind="移動", route="北", berth="C5→D77", loa=199.0)
    assert str(categories.row(v).category) == "港内移動「北⇒木材・U岸・金」"


def test_timber_and_ugishi_merge_on_column_axis():
    t = _v(kind="移動", route="北", berth="D99→D57", loa=199.0)
    assert str(categories.row(t).category) == "港内移動「木材⇒北」"
    assert str(categories.col(t).category) == "港内移動「木材・U岸・金⇒北」"
    u = _v(kind="移動", route="北", berth="U2→D57", loa=199.0)
    assert str(categories.row(u).category) == "港内移動「U岸・金⇒北」"
    assert str(categories.col(u).category) == "港内移動「木材・U岸・金⇒北」"


def test_yatomi_counts_as_timber_for_moves():
    """弥冨ふ頭（D6/D7）は基準表の「木材」に含まれる。

    凡例の「木材 : D98,99以西の岸壁」は地理的な範囲なので、木材ふ頭より西の
    弥冨・鍋田も木材として扱う。配乗データでは弥冨↔北エリアが12件あり
    （D7→C5 西北、I6→D6 北西 など）全件が管制を取っている。
    ここが unknown だと /api/judge がこの12件に答えられない。
    """
    out = _v(kind="移動", route="西北", berth="D7→C5", loa=199.9)
    assert str(categories.row(out).category) == "港内移動「木材⇒北」"
    assert str(categories.col(out).category) == "港内移動「木材・U岸・金⇒北」"

    back = _v(kind="移動", route="北西", berth="I6→D6", loa=199.9)
    assert str(categories.row(back).category) == "港内移動「北⇒木材・U岸・金」"

    # 鍋田ふ頭も同じ west エリアなので同じ扱いになる
    nabeta = _v(kind="移動", route="西北", berth="T2→D57", loa=199.9)
    assert str(categories.row(nabeta).category) == "港内移動「木材⇒北」"


# ------------------------------------------------------------------ 船舶区分
def test_controlled_thresholds():
    # 東水路は270m以上
    assert classify.classify(loa=300, gross_tons=1e5, waterways="東").is_controlled
    assert not classify.classify(loa=200, gross_tons=5e4, waterways="東").is_controlled
    # 北・西水路は175m以上
    assert classify.classify(loa=200, gross_tons=5e4, waterways="西").is_controlled
    assert classify.classify(loa=180, gross_tons=3e4, waterways="北").is_controlled
    # 経路が複数水路にまたがる場合はいずれかを満たせば管制船舶
    assert classify.classify(loa=200, gross_tons=5e4, waterways="東北").is_controlled


def test_tanker_rule():
    """179m のタンカーが東水路に載るのは油送船5千t以上の規定による。"""
    c = classify.classify(loa=179, gross_tons=28823, waterways="東", is_tanker=True)
    assert c.is_controlled
    assert not classify.classify(
        loa=179, gross_tons=28823, waterways="東", is_tanker=False
    ).is_controlled


def test_subject_and_exempt():
    assert classify.classify(loa=100, gross_tons=3000, waterways="東").is_subject
    assert classify.classify(loa=40, gross_tons=3000, waterways="東").kind == classify.EXEMPT
    assert classify.classify(loa=100, gross_tons=400, waterways="東").kind == classify.EXEMPT


# ------------------------------------------------------- 実データ全件の整合性
def test_all_scheduled_vessels_classify(scheduled, tbl):
    """159件すべてが既知区分に落ち、基準表に実在すること。"""
    unknown = []
    for v in scheduled.vessels:
        for cl, axis in ((categories.row(v), "行"), (categories.col(v), "列")):
            if cl.unknown:
                unknown.append(f"{v.label()} [{axis}] {cl.reason}")
            elif cl.category is not None:
                exists = tbl.has_row(cl.category) if axis == "行" else tbl.has_col(cl.category)
                assert exists, f"基準表に存在しない区分: {cl.category} ({axis})"
    assert not unknown, "分類できない船があります:\n" + "\n".join(unknown)


def test_all_times_on_ten_minute_boundary(scheduled):
    """管制は10分単位。:X5 のような時刻は存在しない。"""
    bad = [v.label() for v in scheduled.vessels if not v.on_slot_boundary]
    assert not bad, "10分単位でない時刻:\n" + "\n".join(bad)


def test_pure_east_under_270_are_all_tanker_berths(scheduled):
    """純東水路の270m未満は全て L,K岸壁（油送船バース）のはず。"""
    offenders = [
        v.label() for v in scheduled.vessels
        if set(v.waterways) == {"東"} and v.loa < 270
        and berths.area_of(v.berth_from or v.berth_to) != berths.EAST_LK
    ]
    assert not offenders, "説明できない船:\n" + "\n".join(offenders)


# --------------------------------------------- suiro.txt をオラクルにした検証
def test_categories_match_suiro_prose(scheduled, suiro):
    """文章中の「金城水域」「北航路」の有無と分類結果が一致すること。

    航路コードの解読が正しいことを、独立した情報源で担保する。
    """
    checked = 0
    for e in suiro:
        cands = sorted(
            [v for v in scheduled.vessels if v.name == e.name], key=lambda v: v.when
        )
        if not cands:
            continue
        cat = categories.row(cands[0]).category
        label = cat.label if cat else ""
        assert ("金" in label) == e.via_kinjo, (
            f"{e.name}: 金城水域 suiro={e.via_kinjo} 分類={label}\n{e.raw}"
        )
        assert ("北" in label) == e.via_north, (
            f"{e.name}: 北航路 suiro={e.via_north} 分類={label}\n{e.raw}"
        )
        checked += 1
    assert checked >= 5, f"照合できた件数が少なすぎます: {checked}"


def test_arrival_clearance_equals_waterway_entry(scheduled, suiro):
    """入港は管制時刻と水路入航時刻が一致し、出港は後ろにずれる。

    出港の管制時刻は岸壁を離れる時刻なので、信号窓の予測には
    この所要時間を足した水路入航時刻を使わなければならない。
    """
    for e in suiro:
        cands = sorted(
            [v for v in scheduled.vessels if v.name == e.name], key=lambda v: v.when
        )
        if not cands:
            continue
        v = cands[0]
        hh, mm = (int(x) for x in e.time_text.split(":"))
        delta = (hh * 60 + mm) - (v.when.hour * 60 + v.when.minute)
        if v.kind == "入港":
            assert delta == 0, f"入港でずれています: {e.name} {delta}分"
        else:
            assert delta > 0, f"出港が前倒しになっています: {e.name} {delta}分"


# ------------------------------------------------------------------ 判定処理
def test_judge_blocks_on_insufficient_gap(tbl):
    own = _v(kind="出港", route="東", berth="R1", loa=200.0,
             when=datetime(2026, 8, 15, 12, 0))
    preceding = _v(name="先船", kind="入港", route="東北", berth="I5", loa=300.0,
                   when=datetime(2026, 8, 15, 11, 40))   # 20分前（40分必要）
    v = judge.judge_slot(own, [preceding], tbl)
    assert not v.allowed
    assert v.blocking[0].required == 40 and v.blocking[0].gap == 20
    assert v.blocking[0].role == judge.PRECEDING


def test_judge_allows_when_gap_sufficient(tbl):
    own = _v(kind="出港", route="東", berth="R1", loa=200.0,
             when=datetime(2026, 8, 15, 12, 0))
    preceding = _v(name="先船", kind="入港", route="東北", berth="I5", loa=300.0,
                   when=datetime(2026, 8, 15, 11, 20))   # 40分前
    assert judge.judge_slot(own, [preceding], tbl).allowed


def test_eighty_minutes_is_always_free(tbl):
    """先船・後船と80分以上あれば種別に関わらず取得可能。"""
    own = _v(kind="出港", route="東", berth="TS2", loa=302.0,
             when=datetime(2026, 8, 15, 12, 0))
    far = _v(name="遠い船", kind="入港", route="東", berth="F11", loa=300.0,
             when=datetime(2026, 8, 15, 10, 40))          # 80分前
    v = judge.judge_slot(own, [far], tbl)
    assert v.allowed and not v.checks      # 80分以上は評価対象にすら入らない


def test_simultaneous_allowed_by_note(tbl):
    """10※3 は同時刻2隻可（L/K を含めば3隻可）。"""
    a = _v(name="A", kind="出港", route="東", berth="F11", loa=300.0,
           when=datetime(2026, 8, 15, 12, 0))
    b = _v(name="B", kind="出港", route="東", berth="F13", loa=300.0,
           when=datetime(2026, 8, 15, 12, 0))
    assert judge.judge_slot(a, [b], tbl).allowed          # 2隻なので可

    c = _v(name="C", kind="出港", route="東", berth="F11", loa=300.0,
           when=datetime(2026, 8, 15, 12, 0))
    v = judge.judge_slot(a, [b, c], tbl)
    assert not v.allowed                                   # L/K なしで3隻は不可


def test_free_cell_allows_same_slot(tbl):
    """free は間隔規制が無いので同時刻でも可。隻数を絞るのは ※2/※3 だけ。"""
    from harbor.models import Category
    own = _v(kind="入港", route="東", berth="F11", loa=300.0,
             when=datetime(2026, 8, 15, 12, 0))
    other = _v(name="他船", kind="出港", route="西", berth="R3", loa=203.0,
               when=datetime(2026, 8, 15, 12, 0))
    # 出港「金⇒西」行 × 入港「東」列 は free
    assert tbl.get(categories.row(other).category,
                   categories.col(own).category).raw == "free"
    v = judge.judge_slot(own, [other], tbl)
    assert v.allowed, [c.detail for c in v.blocking]


def test_slots_are_ten_minutes():
    s = judge.slots(datetime(2026, 8, 15, 9, 3), datetime(2026, 8, 15, 10, 0))
    assert s[0] == datetime(2026, 8, 15, 9, 10)
    assert all(t.minute % 10 == 0 for t in s)
    assert s[1] - s[0] == timedelta(minutes=10)


def test_data_quality_warning_is_raised(scheduled):
    """NEW CENTURY 1 の二重登録を検出できていること。"""
    assert any("NEW CENTURY 1" in w for w in scheduled.warnings)


# ------------------------------------------------------------ 岸壁の一覧
def test_listed_berths_carry_pier_name():
    """所在を確かめた岸壁は一覧にあり、ふ頭名を持つ。"""
    assert berths.is_listed("D78") and berths.pier_of("D78") == "金城ふ頭（金城水域側）"
    assert berths.is_listed("W-78")            # 予定表の表記でも同じ岸壁
    assert berths.pier_of("D3") == "ガーデンふ頭"
    assert berths.unlisted_note("D78") is None


def test_pier_list_has_no_duplicates_and_matches_rules_area():
    """一覧の岸壁は重複せず、エリアは形からの規則と食い違わない（D3 を除く）。

    食い違うなら、一覧か規則のどちらかが間違っている。D3 は規則に個別の行がある。
    """
    codes = [b for p in berths.piers() for b in p.berths]
    assert len(codes) == len(set(codes)) == 58
    for p in berths.piers():
        for code in p.berths:
            by_rule = next((r for r in berths._rules() if r.pattern.match(code)), None)
            assert by_rule is not None, code
            assert (by_rule.area, by_rule.face or p.face) == (p.area, p.face), code


def test_unlisted_berth_is_guessed_and_says_so():
    """一覧にない岸壁は形から推測するが、黙って使わない。"""
    assert not berths.is_listed("D52")
    assert berths.area_of("D52") == berths.NORTH          # 規則 D50〜D62
    assert "岸壁一覧にありません" in berths.unlisted_note("D52")
    assert "北エリア" in berths.unlisted_note("D52")
    assert "エリアも分かりません" in berths.unlisted_note("D4")


def test_unlisted_notes_split_moves_and_dedupe():
    notes = berths.unlisted_notes(["D52", "D57→D52", "I6", "D4→C5", "W-52"])
    assert len(notes) == 2
    assert notes[0].startswith("D4 ") and notes[1].startswith("D52 ")
