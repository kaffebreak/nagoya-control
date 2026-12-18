"""信号窓の組み立て、船名の押し出し解決、6時間より先の推定。"""
from __future__ import annotations

import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from harbor import parse, signal_rules as R, signals  # noqa: E402
from harbor.models import Vessel  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"
REFERENCE = date(2026, 8, 15)


@pytest.fixture(scope="session")
def control():
    return parse.parse_control((FIXTURES / "control.html").read_text(encoding="utf-8"))


@pytest.fixture(scope="session")
def scheduled():
    html = (FIXTURES / "schedule_3.html").read_text(encoding="utf-8")
    return parse.parse_schedule(html, reference=REFERENCE).vessels


def _slot(when, **codes):
    base = {s: "F" for s in parse.STATIONS}
    base.update(codes)
    return parse.SignalSlot(when=when, signals=base)


# ------------------------------------------------------------------ パース
def test_control_parses(control):
    assert control.slots, "切替予定表の行が取れていません"
    assert control.updated_at is not None
    assert all(set(s.signals) == set(parse.STATIONS) for s in control.slots)
    # 5分刻みで並んでいること
    diffs = {
        (b.when - a.when).total_seconds() / 60
        for a, b in zip(control.slots, control.slots[1:])
    }
    assert diffs <= {5.0}


def test_control_has_vessels(control):
    named = [s for s in control.slots if s.vessel_name]
    assert named, "船名の付いた行がありません"
    assert {"ONE MODERN", "FOREST HARMONY"} <= {s.vessel_name for s in named}


# ------------------------------------------------------ 押し出しの検出と解決
def test_displaced_detection():
    """管制は10分単位。:X5 に船名があれば押し出された表示である。"""
    on = parse.SignalSlot(datetime(2026, 8, 15, 18, 0), {}, vessel_name="A")
    off = parse.SignalSlot(datetime(2026, 8, 15, 18, 5), {}, vessel_name="B")
    empty = parse.SignalSlot(datetime(2026, 8, 15, 18, 5), {})
    assert not on.displaced
    assert off.displaced
    assert not empty.displaced        # 船名が無い行は押し出しではない


def test_attach_resolves_displaced_name():
    """18:00 に2隻取得 -> 2隻目は18:05行に表示される。真の時刻を名前で解決する。"""
    t = datetime(2026, 8, 15, 18, 0)
    slots = [
        _slot(t, **{"②高潮東": "O"}),
        _slot(t + timedelta(minutes=5), **{"②高潮東": "O"}),
    ]
    slots[0].vessel_name = "SHIP ONE"
    slots[1].vessel_name = "SHIP TWO"      # 押し出された表示

    sched = [
        Vessel(name="SHIP ONE", when=t, kind="出港", route="東", berth="F11", loa=300),
        Vessel(name="SHIP TWO", when=t, kind="移動", route="北", berth="D53→C5", loa=199),
    ]
    windows = signals.windows_from_slots(slots)
    notes = signals.attach_vessels(windows, slots, sched)

    assert any("SHIP TWO" in n and "18:00" in n for n in notes), notes
    east = [w for w in windows if w.station == "②高潮東"]
    assert len(east) == 1                       # 連続する O は1つの窓にまとまる
    assert set(east[0].vessels) == {"SHIP ONE", "SHIP TWO"}   # 多対1で保持


def test_unresolvable_displaced_name_is_reported():
    t = datetime(2026, 8, 15, 18, 5)
    slots = [_slot(t, **{"②高潮東": "O"})]
    slots[0].vessel_name = "GHOST"
    windows = signals.windows_from_slots(slots)
    notes = signals.attach_vessels(windows, slots, [])
    assert any("GHOST" in n and "解決できません" in n for n in notes), notes


# ------------------------------------------------------------------ 信号窓
def test_windows_merge_consecutive(control):
    wins = signals.windows_from_slots(control.slots)
    assert wins
    for w in wins:
        assert w.code != "F" and w.end > w.start
    # 同じ信号所の窓は重ならない
    for station in parse.STATIONS:
        s = sorted([w for w in wins if w.station == station], key=lambda w: w.start)
        for a, b in zip(s, s[1:]):
            assert a.end <= b.start


def test_window_covers_is_half_open():
    w = signals.Window("②高潮東", "O", datetime(2026, 8, 15, 4, 0),
                       datetime(2026, 8, 15, 5, 0))
    assert w.covers(datetime(2026, 8, 15, 4, 0))
    assert w.covers(datetime(2026, 8, 15, 4, 59))
    assert not w.covers(datetime(2026, 8, 15, 5, 0))


# ---------------------------------------------------- 管制時刻→水路入航
def test_arrival_offset_is_zero():
    v = Vessel(name="A", when=datetime(2026, 8, 15, 9, 0), kind="入港",
               route="西", berth="D78", loa=199)
    assert signals.transit_offset(v).minutes == 0
    assert signals.waterway_entry(v) == v.when


def test_departure_offset_depends_on_berth():
    def dep(berth):
        return signals.transit_offset(
            Vessel(name="A", when=datetime(2026, 8, 15, 9, 0), kind="出港",
                   route="東", berth=berth, loa=300)
        ).minutes

    assert dep("TS2") == 55        # 実測 ONE MODERN
    assert dep("K5") == 20         # 実測 CHALLENGE PRELUDE / WOODSIDE BILANGARA
    assert dep("R3") == 25         # 実測 WAN HAI 357
    assert dep("TS2") > dep("K5")


def test_ts_departure_offset_depends_on_waterway():
    """同じ TS 岸壁でも、東水路へ回る船は +55分、西水路へ出る船は +10分。

    2026-12 の蓄積で各3航海がこの2値にきれいに分かれた。岸壁だけで区分すると
    中央値が件数の多い側に寄り、もう一方の信号窓の推定が45分ずれる。
    """
    def dep(route):
        return signals.transit_offset(
            Vessel(name="A", when=datetime(2026, 8, 15, 9, 0), kind="出港",
                   route=route, berth="TS2", loa=300)
        ).minutes

    assert dep("西東") == 55       # 西航路を回って東水路へ（大型船）
    assert dep("東西") == 55
    assert dep("西") == 10


@pytest.mark.parametrize("route, way", [
    ("東", "東"), ("西", "西"), ("北", "北"), ("", ""),
    ("東北", "東"), ("西北", "西"),                    # 入港は港外から東西の水路へ
    ("北東", "北"),                                    # 北の岸壁からの出港は北水路が先
    ("西東", "東"), ("東西", "東"),                    # TS の大回り
])
def test_entry_waterway(route, way):
    assert signals.entry_waterway(route) == way


def test_unseen_waterway_falls_back_to_area():
    v = Vessel(name="A", when=datetime(2026, 8, 15, 9, 0), kind="出港",
               route="西", berth="K5", loa=300)
    assert signals.offset_keys(v) == [
        "出港:east_lk/LK岸壁:西", "出港:east_lk:西", "出港:east_lk", "出港:*"]
    assert signals.transit_offset(v).minutes == 20


def test_face_level_offset_wins_over_area(tmp_path, monkeypatch):
    """面の標本があれば、エリアをまとめた値より優先する。"""
    path = tmp_path / "transit_offsets.json"
    path.write_text(json.dumps({
        "出港:north:北": {"minutes": 15, "n": 9},
        "出港:north/新宝:北": {"minutes": 20, "n": 4},
    }, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(signals, "OFFSETS_FILE", path)

    def dep(berth):
        return signals.transit_offset(
            Vessel(name="A", when=datetime(2026, 8, 15, 9, 0), kind="出港",
                   route="北東", berth=berth, loa=200)
        ).minutes

    assert dep("I5") == 20         # 新宝ふ頭
    assert dep("BW") == 15         # 潮見ふ頭は面の標本が無いのでエリアの値


def test_offsets_are_flagged_as_estimated():
    """標本が少ないうちは推定であることを保持する。"""
    v = Vessel(name="A", when=datetime(2026, 8, 15, 9, 0), kind="出港",
               route="西", berth="R3", loa=300)
    assert signals.transit_offset(v).estimated


# ------------------------------------------------------------------ 推定窓
def test_predicted_windows_are_marked(scheduled):
    after = datetime(2026, 8, 16, 0, 0)
    wins = signals.predicted_windows(scheduled, after=after,
                                     until=after + timedelta(hours=24))
    assert wins
    assert all(w.estimated and w.uncertain for w in wins)
    assert all("推定" in w.basis for w in wins)


def test_predicted_window_centres_on_waterway_entry(scheduled):
    """出港の推定窓は管制時刻ではなく水路入航時刻を中心に置く。"""
    dep = next(v for v in scheduled if v.kind == "出港" and v.berth.startswith("TS"))
    wins = signals.predicted_windows(
        [dep], after=dep.when - timedelta(hours=3), until=dep.when + timedelta(hours=3)
    )
    entry = signals.waterway_entry(dep)
    assert entry > dep.when
    assert all(w.start < entry < w.end for w in wins)


# ------------------------------------------------------------------ 通航可否
T = datetime(2026, 8, 15, 4, 30)


def _judge(kind, ways, cls, windows, **kw):
    return signals.judge_transit(T, kind=kind, waterways=ways,
                                 vessel_class=cls, windows=windows, **kw)


def test_no_window_means_free_signal_not_unrestricted():
    """窓が無い時刻は自由信号F。Fは管制船舶にとって入出航不可である。"""
    assert signals.signal_at(T, "②高潮東", [])[0] == "F"
    assert _judge("入港", ["東"], R.SUBJECT, []).allowed
    assert _judge("入港", ["東"], R.SMALL, []).allowed
    assert not _judge("入港", ["東"], R.CONTROLLED, []).allowed


def test_transit_blocked_by_direction():
    w = signals.Window("②高潮東", "O", datetime(2026, 8, 15, 4, 0),
                       datetime(2026, 8, 15, 5, 0))
    assert not _judge("入港", ["東"], R.CONTROLLED, [w]).allowed
    assert _judge("出港", ["東"], R.CONTROLLED, [w]).allowed
    # 管制対象船舶も O では入航不可（港長の指示は自動判定に含めない）
    assert not _judge("入港", ["東"], R.SUBJECT, [w]).allowed


def test_north_E_is_not_closure():
    """北水路の E は閉鎖ではなく、先の水路が東に限られることを示す。"""
    ws = [signals.Window(s, "E", datetime(2026, 8, 15, 4, 0),
                         datetime(2026, 8, 15, 5, 0))
          for s in signals.WATERWAY_STATIONS["北"]]
    # 北水路→東水路の出航は可
    assert _judge("出港", ["北", "東"], R.SUBJECT, ws).allowed
    # 北水路→西水路の出航は不可
    assert not _judge("出港", ["北", "西"], R.SUBJECT, ws).allowed
    # 管制船舶は E では入出航不可
    assert not _judge("出港", ["北", "東"], R.CONTROLLED, ws).allowed


def test_north_W_is_mirror_of_E():
    ws = [signals.Window(s, "W", datetime(2026, 8, 15, 4, 0),
                         datetime(2026, 8, 15, 5, 0))
          for s in signals.WATERWAY_STATIONS["北"]]
    assert _judge("出港", ["北", "西"], R.SUBJECT, ws).allowed
    assert not _judge("出港", ["北", "東"], R.SUBJECT, ws).allowed


def test_kinjo_board_selects_table_by_onward_waterway():
    """金城信号所【北西向き】は向かう水路で表が変わる。OE=東可、OW=西可。"""
    kinjo = "③金城(金城向)"
    assert R.lookup(kinjo, "OE", R.CONTROLLED, "東").allows(R.OUT)
    assert not R.lookup(kinjo, "OE", R.CONTROLLED, "西").allows(R.OUT)
    assert R.lookup(kinjo, "OW", R.CONTROLLED, "西").allows(R.OUT)
    assert not R.lookup(kinjo, "OW", R.CONTROLLED, "東").allows(R.OUT)


def test_kinjo_departure_needs_every_station_on_the_route():
    """金城→東水路の出港は、金城の信号板と高潮防波堤東の両方を満たす必要がある。"""
    span = (datetime(2026, 8, 15, 4, 0), datetime(2026, 8, 15, 5, 0))
    kinjo_oe = signals.Window("③金城(金城向)", "OE", *span)
    east_o = signals.Window("②高潮東", "O", *span)

    # 金城がOEでも、高潮東がF（管制船舶は入出航不可）なら通れない
    assert not _judge("出港", ["東"], R.CONTROLLED, [kinjo_oe], from_kinjo=True).allowed
    # 両方揃って初めて可
    assert _judge("出港", ["東"], R.CONTROLLED, [kinjo_oe, east_o],
                  from_kinjo=True).allowed
    # 金城がOW（西向け）なら東へは出られない
    kinjo_ow = signals.Window("③金城(金城向)", "OW", *span)
    assert not _judge("出港", ["東"], R.CONTROLLED, [kinjo_ow, east_o],
                      from_kinjo=True).allowed


def test_kinjo_F_allows_subject_only():
    w = [signals.Window("③金城(金城向)", "F", datetime(2026, 8, 15, 4, 0),
                        datetime(2026, 8, 15, 5, 0))]
    assert _judge("出港", ["西"], R.SUBJECT, w, from_kinjo=True).allowed
    assert not _judge("出港", ["西"], R.CONTROLLED, w, from_kinjo=True).allowed


def test_prohibit_signal_blocks_even_small_vessels():
    w = [signals.Window("②高潮東", "X", datetime(2026, 8, 15, 4, 0),
                        datetime(2026, 8, 15, 5, 0))]
    for cls in (R.CONTROLLED, R.SUBJECT, R.SMALL):
        assert not _judge("入港", ["東"], cls, w).allowed, cls


def test_forecast_signal_blocks_new_transits():
    """予告信号は、これから航行を始める船にとっては不可。"""
    for code in ("XI", "XO", "XF"):
        w = [signals.Window("②高潮東", code, datetime(2026, 8, 15, 4, 0),
                            datetime(2026, 8, 15, 5, 0))]
        assert not _judge("入港", ["東"], R.SUBJECT, w).allowed, code
        assert _judge("入港", ["東"], R.SMALL, w).allowed, code


def test_west_T_signal_is_conditional():
    w = [signals.Window("①高潮西", "T", datetime(2026, 8, 15, 4, 0),
                        datetime(2026, 8, 15, 5, 0))]
    v = _judge("入港", ["西"], R.CONTROLLED, w)
    assert v.allowed and v.warnings and "T線" in v.warnings[0]


def test_move_direction_is_flagged():
    v = _judge("移動", ["北"], R.SUBJECT, [])
    assert any("港内移動" in w for w in v.warnings)


def test_estimated_window_marks_verdict_estimated():
    w = signals.Window("②高潮東", "O", datetime(2026, 8, 15, 4, 0),
                       datetime(2026, 8, 15, 5, 0), estimated=True)
    v = _judge("出港", ["東"], R.CONTROLLED, [w])
    assert v.allowed and v.estimated


def test_stations_for_departure_from_kinjo():
    got = signals.stations_for("出港", ["西"], from_kinjo=True)
    assert got[0] == ("③金城(金城向)", "西")
    assert ("①高潮西", None) in got


def test_north_waterway_uses_both_stations():
    assert set(signals.WATERWAY_STATIONS["北"]) == {"④金城(北向)", "⑤名古屋北"}


# ------------------------------------------------------- 信号コードの取りこぼし
def test_all_documented_codes_are_known():
    """規程に出る信号がすべて登録されていること（パーサが行を捨てないため）。"""
    documented = {"I", "O", "F", "X", "E", "W", "T", "OE", "OW",
                  "XI", "XO", "XF", "XE", "XW", "XT"}
    assert documented <= set(R.ALL_CODES)


def test_unknown_signal_code_warns_but_keeps_row():
    html = """<table><tr><td>2026/08/15 04:00</td><td>ZZ</td><td>F</td>
              <td>F</td><td>F</td><td>F</td><td></td><td></td><td></td></tr></table>"""
    res = parse.parse_control(html)
    assert len(res.slots) == 1, "未知コードでも行を捨ててはいけない"
    assert any("ZZ" in w for w in res.warnings)


def test_real_page_has_no_unknown_codes(control):
    assert not control.warnings, control.warnings
