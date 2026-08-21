"""ドメインロジックの検証。

外部アクセスはせず tests/fixtures/ の保存済みデータだけを使う。
"""
from __future__ import annotations

import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from harbor import berths, categories, classify, judge, parse, route_rules, table  # noqa: E402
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

    own = _v(kind="出港", route="東", berth="R-1", loa=200.0)
    assert str(categories.row(own).category) == "出港「金⇒東」"

    arriving_i5 = _v(kind="入港", route="東北", berth="I-5", loa=300.0)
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
    ("K-5", berths.EAST_LK), ("L-2", berths.EAST_LK),
    ("F11", berths.EAST), ("F13", berths.EAST),
    ("F-8", berths.NORTH), ("F14", berths.NORTH),
    ("C-5", berths.NORTH), ("I-6", berths.NORTH), ("W57", berths.NORTH),
    ("W78", berths.KINJO), ("W94", berths.KINJO), ("R-3", berths.KINJO),
    ("W99", berths.TIMBER), ("U-2", berths.UGISHI),
    ("W-6", berths.WEST), ("T-2", berths.WEST), ("V-2", berths.WEST),
])
def test_berth_areas(berth, area):
    assert berths.area_of(berth) == area


def test_hyphenated_w_differs_from_two_digit():
    """W-6（西側）と W56（北エリア）は別岸壁。正規化しすぎない。"""
    assert berths.area_of("W-6") == berths.WEST
    assert berths.area_of("W56") == berths.NORTH


def test_unknown_berth_is_not_guessed():
    assert berths.area_of("ZZ9") == berths.UNKNOWN
    v = _v(kind="入港", route="東", berth="ZZ9")
    assert categories.row(v).unknown


# ------------------------------------------------------------------ 航路制限
def test_west_route_loa_limit():
    assert route_rules.route_feasible("西", 233.0, "W78") is None
    assert route_rules.route_feasible("西", 234.0, "W78") is not None


def test_east_route_capped_at_233_for_restricted_berths():
    """弥冨・鍋田は東航路も使えるが、233m超では西航路のみになる。"""
    assert route_rules.route_feasible("東", 233.0, "W-6") is None
    assert route_rules.route_feasible("東", 234.0, "W-6") is not None
    assert route_rules.route_feasible("東", 233.0, "W-7") is None
    assert route_rules.route_feasible("東", 234.0, "W-7") is not None


def test_yatomi_roro_exception():
    assert route_rules.route_feasible("西", 265.0, "W-6", is_roro=True) is None
    assert route_rules.route_feasible("西", 266.0, "W-6", is_roro=True) is not None
    # RORO届けでも弥冨ふ頭以外は233m止まり
    assert route_rules.route_feasible("西", 250.0, "W78", is_roro=True) is not None
    # 弥冨ふ頭でもRORO届けが無ければ233m止まり
    assert route_rules.route_feasible("西", 250.0, "W-6", is_roro=False) is not None


def test_nabeta_t1_t2_under_300():
    """西は300m未満（ちょうど300mは不可）。東は233m超で不可。"""
    assert route_rules.route_feasible("西", 299.0, "T1") is None
    assert route_rules.route_feasible("西", 300.0, "T-2") is not None
    assert route_rules.route_feasible("東", 250.0, "T1") is not None


def test_nabeta_t3_up_to_240():
    """240mは以下なのでちょうど240mは可。"""
    assert route_rules.route_feasible("西", 240.0, "T3") is None
    assert route_rules.route_feasible("西", 241.0, "T-3") is not None


def test_w94_and_t1_examples_from_user():
    """ユーザー提供の具体例。W94は特例なしの「普通の岸壁」、T1は特例岸壁。"""
    # W94（金城・普通の岸壁）: 200mは東西とも可、270mは東のみ（西は233m超で不可）
    assert route_rules.route_feasible("東", 200.0, "W94") is None
    assert route_rules.route_feasible("西", 200.0, "W94") is None
    assert route_rules.route_feasible("東", 270.0, "W94") is None
    assert route_rules.route_feasible("西", 270.0, "W94") is not None

    # T1（鍋田・特例岸壁）: 200mは東西とも可、270mは西のみ（東は233m超で不可）
    assert route_rules.route_feasible("東", 200.0, "T1") is None
    assert route_rules.route_feasible("西", 200.0, "T1") is None
    assert route_rules.route_feasible("東", 270.0, "T1") is not None
    assert route_rules.route_feasible("西", 270.0, "T1") is None


# ------------------------------------------------------------------ 航路解読
def test_kinjo_comes_from_berth_not_route():
    """航路列は「西」でも、岸壁が金城なら基準表は「西⇒金」。"""
    v = _v(kind="入港", route="西", berth="W78", loa=199.0)
    assert str(categories.row(v).category) == "入港「西⇒金」"
    u = _v(kind="入港", route="西", berth="U-2", loa=199.0)
    assert str(categories.row(u).category) == "入港「西」"


def test_ts_via_east_is_ts_category():
    """航路 東西/西東 は TS岸壁の大型船のみ。基準表は「東(TS岸壁)」。"""
    a = _v(kind="入港", route="東西", berth="TS1", loa=294.0)
    assert str(categories.row(a).category) == "入港「東(TS岸壁)」"
    d = _v(kind="出港", route="西東", berth="TS2", loa=302.0)
    assert str(categories.row(d).category) == "出港「東(TS岸壁)」"


def test_lk_collapses_on_column_axis():
    v = _v(kind="出港", route="東", berth="K-5", loa=179.0)
    assert str(categories.row(v).category) == "出港「東(L,K岸壁)」"
    assert str(categories.col(v).category) == "出港「東」"


def test_north_internal_move_is_free():
    v = _v(kind="移動", route="北", berth="W53→C-5", loa=199.0)
    assert categories.row(v).free
    assert categories.col(v).free


def test_move_to_kinjo():
    v = _v(kind="移動", route="北", berth="C-5→W77", loa=199.0)
    assert str(categories.row(v).category) == "港内移動「北⇒木材・U岸・金」"


def test_timber_and_ugishi_merge_on_column_axis():
    t = _v(kind="移動", route="北", berth="W99→W57", loa=199.0)
    assert str(categories.row(t).category) == "港内移動「木材⇒北」"
    assert str(categories.col(t).category) == "港内移動「木材・U岸・金⇒北」"
    u = _v(kind="移動", route="北", berth="U-2→W57", loa=199.0)
    assert str(categories.row(u).category) == "港内移動「U岸・金⇒北」"
    assert str(categories.col(u).category) == "港内移動「木材・U岸・金⇒北」"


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
    own = _v(kind="出港", route="東", berth="R-1", loa=200.0,
             when=datetime(2026, 8, 15, 12, 0))
    preceding = _v(name="先船", kind="入港", route="東北", berth="I-5", loa=300.0,
                   when=datetime(2026, 8, 15, 11, 40))   # 20分前（40分必要）
    v = judge.judge_slot(own, [preceding], tbl)
    assert not v.allowed
    assert v.blocking[0].required == 40 and v.blocking[0].gap == 20
    assert v.blocking[0].role == judge.PRECEDING


def test_judge_allows_when_gap_sufficient(tbl):
    own = _v(kind="出港", route="東", berth="R-1", loa=200.0,
             when=datetime(2026, 8, 15, 12, 0))
    preceding = _v(name="先船", kind="入港", route="東北", berth="I-5", loa=300.0,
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
    other = _v(name="他船", kind="出港", route="西", berth="R-3", loa=203.0,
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
