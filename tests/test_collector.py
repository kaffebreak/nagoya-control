"""スナップショットの照合と、所要時間の学習。"""
from __future__ import annotations

import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from harbor import collector, fetch, parse  # noqa: E402
from harbor.models import Vessel  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"
REFERENCE = date(2026, 8, 15)


@pytest.fixture(scope="module")
def scheduled():
    html = (FIXTURES / "schedule_3.html").read_text(encoding="utf-8")
    return parse.parse_schedule(html, reference=REFERENCE).vessels


class _FixedNow(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 8, 15, 0, 0)


@pytest.fixture
def offline(monkeypatch):
    def page(name):
        text = (FIXTURES / name).read_text(encoding="utf-8")
        return lambda **kw: fetch.Page(url=name, text=text, fetched_at=0.0)

    monkeypatch.setattr(fetch, "control", page("control.html"))
    monkeypatch.setattr(fetch, "suiro", page("suiro.txt"))
    monkeypatch.setattr(collector, "datetime", _FixedNow)


def _sample(name, when, control=None, waterway="", is_arrival=False):
    return collector.SuiroSample(name=name, when=when, control=control,
                                 waterway=waterway, is_arrival=is_arrival)


def _snap(*samples):
    return collector.Snapshot(fetched_at=None, control=parse.ControlParse(),
                              suiro=list(samples))


def _dep(name, when, berth="TS2", route="東"):
    return Vessel(name=name, when=when, kind="出港", route=route, berth=berth, loa=300)


def test_snapshot_records_control_time(tmp_path, offline, scheduled):
    """保存の時点で入航予定に照合し、管制時刻を書き込んでおく。"""
    collector.snapshot(directory=tmp_path, schedule=scheduled)
    snaps = collector.load_snapshots(tmp_path)
    one = next(e for e in snaps[0].suiro if e.name == "ONE MODERN")
    assert one.control is not None
    assert one.control.when == datetime(2026, 8, 15, 4, 0)
    assert one.control.kind == "出港"
    assert one.control.route == "西東"       # 区分の水路は航路コードから決める


def test_learn_uses_recorded_control_after_ship_left_schedule(tmp_path, offline, scheduled):
    """通過済みで今の予定表から消えた船も、保存時の照合で標本になる。"""
    collector.snapshot(directory=tmp_path, schedule=scheduled)
    res = collector.learn([], collector.load_snapshots(tmp_path))
    assert res.matched >= 1
    assert res.offsets["出港:ts:東"]["minutes"] == 55


def test_snapshot_without_schedule_still_saves(tmp_path, offline):
    collector.snapshot(directory=tmp_path, schedule=[])
    snaps = collector.load_snapshots(tmp_path)
    assert snaps[0].suiro and all(e.control is None for e in snaps[0].suiro)


def test_old_snapshots_fall_back_to_current_schedule():
    when = datetime(2026, 8, 15, 4, 0)
    res = collector.learn([_dep("ONE MODERN", when)],
                          [_snap(_sample("ONE MODERN", when + timedelta(minutes=55)))])
    assert res.matched == 1 and res.unmatched == 0


def test_missed_voyage_counted_once_and_listed_by_name():
    """同じ予定は5分ごとの保存に何十回も現れ、見込みの時刻も動く。取りこぼしは1航海と数える。"""
    when = datetime(2026, 8, 15, 4, 0)
    other = _sample("ONE MODERN", when + timedelta(minutes=55), _dep("ONE MODERN", when))
    snaps = [_snap(other, _sample("GHOST", when + timedelta(minutes=m), waterway="西水路"))
             for m in (0, 5, 10) for _ in range(30)]
    res = collector.learn([], snaps)
    assert (res.matched, res.unmatched, res.stale) == (1, 1, [])
    (m,) = res.missed
    assert (m.name, m.seen, m.entry_when) == ("GHOST", 90, when + timedelta(minutes=10))
    assert "取りこぼし: 1航海" in res.report()
    detail = res.detail()
    assert "[取りこぼし] 1航海" in detail and "GHOST" in detail and "西水路" in detail
    assert "見つからない" in detail
    # 区分で絞ったときは、その区分の標本だけを出す
    assert "取りこぼし" not in res.detail("出港:ts")


def test_snapshots_without_recorded_match_are_not_missed():
    """照合を記録していない古い保存分にしか無い船は、取りこぼしではなく対象外。"""
    old = [_snap(_sample("GHOST", datetime(2026, 8, d, 4, 0))) for d in (1, 1, 3)]
    res = collector.learn([], old)
    assert (res.matched, res.unmatched, len(res.stale)) == (0, 0, 2)
    text = res.report()
    assert "取りこぼし: 0航海" in text
    assert "対象外: 2航海" in text and "08/01〜08/03" in text
    assert "[取りこぼし] ありません" in res.detail()


def test_transient_mismatch_of_a_sampled_voyage_is_not_missed():
    """時刻変更が片方の表にだけ先に出た回は範囲外になるが、あとで標本になれば数えない。

    2026-12-20 の CMA CGM SPIRIT。管制 20:50 → 20:00 の変更で、水路入航予定だけが
    先に 20:00 になり −50分 と見えた。最終の標本は 20:00 → 20:00 で正しい。
    """
    def arr(when):
        return Vessel(name="CMA CGM SPIRIT", when=when, kind="入港", route="東",
                      berth="TS2", loa=300)

    late, early = datetime(2026, 12, 20, 20, 50), datetime(2026, 12, 20, 20, 0)
    snaps = [
        _snap(_sample("CMA CGM SPIRIT", late, arr(late), is_arrival=True)),
        _snap(_sample("CMA CGM SPIRIT", early, arr(late), is_arrival=True)),
        _snap(_sample("CMA CGM SPIRIT", early, arr(early), is_arrival=True)),
    ]
    res = collector.learn([], snaps)
    assert (res.matched, res.unmatched) == (1, 0)
    assert res.samples[0].minutes == 0
    assert not any("範囲外" in n for n in res.notes)


def test_out_of_range_voyage_that_never_matches_is_missed():
    when = datetime(2026, 8, 15, 4, 0)
    ctl = _dep("ODD", when)
    res = collector.learn([], [_snap(_sample("ODD", when - timedelta(minutes=50), ctl))] * 3)
    assert (res.matched, res.unmatched) == (0, 1)
    assert res.missed[0].reason.startswith("範囲外") and res.missed[0].seen == 3
    assert sum("範囲外のため除外 ODD" in n for n in res.notes) == 1


def test_missed_departure_is_kept_when_only_the_arrival_was_sampled():
    """同じ船の入港が標本になっていても、照合できなかった出港は取りこぼしに残す。"""
    when = datetime(2026, 8, 15, 4, 0)
    arr = Vessel(name="SHIP", when=when, kind="入港", route="東", berth="TS2", loa=300)
    snaps = [
        _snap(_sample("SHIP", when, arr, is_arrival=True)),
        _snap(_sample("ONE MODERN", when + timedelta(hours=6, minutes=55),
                      _dep("ONE MODERN", when + timedelta(hours=6))),
              _sample("SHIP", when + timedelta(hours=8))),
    ]
    res = collector.learn([], snaps)
    assert (res.matched, res.unmatched) == (2, 1)
    assert (res.missed[0].name, res.missed[0].is_arrival) == ("SHIP", False)


def test_report_marks_rows_not_learned_from_snapshots():
    """蓄積から求めていない行（あらかじめ入れてある値）は「初期値」と出す。"""
    when = datetime(2026, 8, 15, 4, 0)
    res = collector.learn([], [_snap(_sample("ONE MODERN", when + timedelta(minutes=55),
                                             _dep("ONE MODERN", when)))])
    rows = {ln.split()[0]: ln for ln in res.report().splitlines() if "分  (n=" in ln}
    assert "初期値" not in rows["出港:ts:東"]
    assert "初期値" in rows["出港:*"] and "初期値" in rows["入港:*"]
    assert "出港:ts:東" in res.learned and "出港:*" not in res.learned


def test_one_sample_per_voyage_even_if_entry_time_drifts():
    """水路入航の見込みが保存ごとに動いても、1航海は1標本。後の保存を採る。"""
    when = datetime(2026, 8, 15, 4, 0)
    ctl = _dep("ONE MODERN", when)
    snaps = [_snap(_sample("ONE MODERN", when + timedelta(minutes=m), ctl))
             for m in (50, 52, 55)]
    res = collector.learn([], snaps)
    assert res.matched == 1
    assert res.offsets["出港:ts:東"] == {"minutes": 55, "n": 1}


def test_detail_lists_samples_per_bucket():
    """learn --detail で区分ごとの標本を目で確かめられる。"""
    when = datetime(2026, 8, 15, 4, 0)
    ctl = _dep("ONE MODERN", when)
    snaps = [_snap(_sample("ONE MODERN", when + timedelta(minutes=m), ctl))
             for m in (50, 55)]
    res = collector.learn([], snaps)
    (smp,) = res.samples
    assert (smp.bucket, smp.minutes, smp.seen) == ("出港:ts:東", 55, 2)
    assert smp.first_entry_when == when + timedelta(minutes=50)
    text = res.detail()
    assert "[出港:ts:東] n=1" in text and "ONE MODERN" in text and "+55分" in text
    assert "標本はありません" in res.detail("入港:*")


def test_ts_samples_split_by_waterway():
    """TS 岸壁は東水路行き +55分と西水路行き +10分を別の区分にする。

    2026-12 の実データ。岸壁だけで区分すると中央値が 10分になり、
    東水路行きの信号窓の推定が45分早くずれる。
    """
    def voyage(name, when, minutes, waterway, route=""):
        # route="" は航路を記録していなかった頃の保存分。suiro.txt の水路で区分する
        return _snap(_sample(name, when + timedelta(minutes=minutes),
                             _dep(name, when, route=route), waterway=waterway))

    d = datetime(2026, 12, 15, 23, 0)
    res = collector.learn([], [
        voyage("CORNEILLE", d, 55, "東水路"),
        voyage("CMA CGM CALLISTO", d + timedelta(days=1), 55, "東水路"),
        voyage("ONE MISSION", d + timedelta(days=3), 55, "東水路", route="西東"),
        voyage("ERASMUS NINJA", d + timedelta(hours=10), 10, "西水路"),
        voyage("IRENES RALLY", d + timedelta(days=2), 10, "西水路"),
        voyage("NYK ISABEL", d + timedelta(days=3), 10, "西水路", route="西"),
    ])
    assert res.offsets["出港:ts:東"] == {"minutes": 55, "n": 3}
    assert res.offsets["出港:ts:西"] == {"minutes": 10, "n": 3}
    assert not any("食い違い" in n for n in res.notes)


def test_rescheduled_voyage_is_one_sample():
    """管制時刻が 09:00 → 09:50 → 10:10 と変更されても1航海。最後の時刻を採る。"""
    day = datetime(2026, 12, 16)
    snaps = []
    for hh, mm, times in ((9, 0, 5), (9, 50, 3), (10, 10, 2)):
        ctl = day.replace(hour=hh, minute=mm)
        snaps += [_snap(_sample("ERASMUS NINJA", ctl + timedelta(minutes=10),
                                _dep("ERASMUS NINJA", ctl, route="西"),
                                waterway="西水路"))
                  for _ in range(times)]
    res = collector.learn([], snaps)
    (smp,) = res.samples
    assert smp.control_when == day.replace(hour=10, minute=10)
    assert smp.original_control_when == day.replace(hour=9)
    assert (smp.minutes, smp.seen) == (10, 10)
    assert res.offsets["出港:ts:西"]["n"] == 1
    assert "12/16 09:00 から変更" in res.detail()


def test_separate_voyages_of_same_ship_stay_separate():
    """別の日の航海や別の岸壁からの出港は、時刻変更とみなさない。"""
    d = datetime(2026, 12, 16, 9, 0)

    def one(when, berth="TS2"):
        return _snap(_sample("X", when + timedelta(minutes=10),
                             _dep("X", when, berth=berth, route="西"),
                             waterway="西水路"))

    res = collector.learn([], [one(d), one(d + timedelta(days=7)),
                               one(d + timedelta(hours=2), berth="TS1")])
    assert res.matched == 3


def test_waterway_mismatch_is_noted():
    """航路コードから決めた水路と suiro.txt の水路が食い違えば備考に出す。"""
    when = datetime(2026, 12, 16, 9, 0)
    res = collector.learn([], [_snap(_sample(
        "X", when + timedelta(minutes=10), _dep("X", when, route="西"),
        waterway="東水路"))])
    assert res.samples[0].bucket == "出港:ts:西"
    assert any("水路の食い違い X" in n for n in res.notes)


def _north_departures():
    """2026-12-15〜18 に北エリアから北水路へ出た9航海（岸壁, 所要分）。"""
    rows = [("D57", 10), ("D56", 10), ("I5", 20), ("I6", 20), ("F6", 20),
            ("D57", 10), ("C5", 20), ("D53", 10), ("BW", 15)]
    d = datetime(2026, 12, 15, 13, 0)
    return [
        _snap(_sample(f"N{i}", d + timedelta(hours=7 * i, minutes=m),
                      _dep(f"N{i}", d + timedelta(hours=7 * i), berth=b, route="北東"),
                      waterway="北水路"))
        for i, (b, m) in enumerate(rows)
    ]


def test_north_departure_enters_north_waterway_first():
    """出港「北東」は北水路が先。suiro.txt も北水路と述べるので食い違わない。"""
    res = collector.learn([], _north_departures())
    assert res.offsets["出港:north:北"]["n"] == 9
    assert not any("食い違い" in n for n in res.notes)


def test_area_with_two_faces_is_split_by_face():
    """同じ北エリアでも、金城ふ頭の北航路側は +10分、新宝ふ頭は +20分。"""
    res = collector.learn([], _north_departures())
    assert res.offsets["出港:north/金城北航路側:北"] == {"minutes": 10, "n": 4}
    assert res.offsets["出港:north/新宝:北"] == {"minutes": 20, "n": 3}
    assert res.offsets["出港:north/潮見:北"] == {"minutes": 15, "n": 1}
    assert res.offsets["出港:north:北"] == {"minutes": 15, "n": 9}   # 面が未観測のときの代用
    assert "[出港:north/新宝:北] n=3" in res.detail("出港:north")
    assert "[出港:north/新宝:北] n=3" in res.detail("出港:north:北")


def test_area_with_one_face_is_not_listed_twice():
    """面が1つしか観測されていなければ、エリアの区分だけを出す。"""
    when = datetime(2026, 12, 16, 9, 0)
    res = collector.learn([], [_snap(_sample(
        "X", when + timedelta(minutes=10), _dep("X", when, route="西"),
        waterway="西水路"))])
    assert "出港:ts:西" in res.offsets
    assert not any("/" in k for k in res.offsets)
    assert res.samples[0].bucket == "出港:ts:西"


def test_suiro_name_with_fullwidth_space_matches_schedule():
    """語の間が全角空白の船名も、入航予定と同じ表記で読む。

    2026-12-16 の実データで「SOUTHERN」という船が照合できずに取りこぼしに残った。
    元データの船名は「IRENES　SOUTHERN」（全角空白）で、最後の語だけを船名に取っていた。
    """
    text = (
        '"5時15分頃、コンテナ船IRENES\u3000SOUTHERNおよそ4万トンは、金城水域、'
        '９４番バースから西水路に入航し、港外に向かいます。"\n'
        '"6時0分頃、コンテナ船A FLENSBURGおよそ3万トンは、港外から西水路に入航し、'
        'Ｔ３番バースに向かいます。"\n'
        '"7時0分頃、LNG船ＥＮＥＲＧＹ\u3000ＰＲＯＧＲＥＳＳおよそ12万トンは、'
        '港外から東水路に入航します。"\n'
    )
    entries = parse.parse_suiro(text)
    assert [e.name for e in entries] == ["IRENES SOUTHERN", "A FLENSBURG", "ENERGY PROGRESS"]
    assert entries[0].ship_type == "コンテナ船" and entries[0].waterway == "西水路"

    html = (FIXTURES / "schedule_3.html").read_text(encoding="utf-8")
    names = {v.name for v in parse.parse_schedule(html, reference=REFERENCE).vessels}
    assert {"IRENES SOUTHERN", "A FLENSBURG"} <= names


def test_suiro_name_with_non_latin_word_is_read_whole():
    """英字でない語を含む船名も丸ごと読む。

    2026-12-22 の実データで「III」という船が2航海、照合できずに取りこぼしに残った。
    英字の並びだけを船名に取っていたので、英字でない語の後ろの III しか残らなかった
    （元の文は残っていないので、どの文字だったかは推定）。半角カナの船名
    （ﾌｪﾘｰ きそ）は船名そのものが取れず、黙って捨てられていた。
    """
    text = (
        '"7時10分頃、貨物船第三しんせい丸\u3000Ⅲおよそ5千トンは、港外から東水路に入航し、'
        '北航路経由、Ｆ７番バースに向かいます。"\n'
        '"19時0分頃、客船ﾌｪﾘｰ きそおよそ1万5千トンは、金城水域、Ｖ２番バースから'
        '西水路に入航し、港外に向かいます。"\n'
        '"20時0分頃、タンカー船WOODSIDE BILANGARAおよそ10万トンは、港外から東水路に入航します。"\n'
    )
    entries = parse.parse_suiro(text)
    assert [e.name for e in entries] == ["第三しんせい丸 III", "フェリー きそ", "WOODSIDE BILANGARA"]
    assert [e.ship_type for e in entries] == ["貨物船", "客船", "タンカー船"]
    assert entries[2].is_tanker


def test_name_key_absorbs_spacing_and_width():
    """入航予定は「CANADIAN  HIGHWAY」（空白2つ）、水路入航予定は空白1つで書く。"""
    assert parse.name_key("CANADIAN  HIGHWAY") == parse.name_key("CANADIAN HIGHWAY")
    assert parse.name_key("ﾌｪﾘｰ きそ") == parse.name_key("フェリー\u3000きそ")
    assert parse.name_key("Sunny Ⅲ") == "SUNNY III"


def test_match_name_with_double_space_and_halfwidth_kana():
    """入航予定の船名の空白が2つでも、保存時の照合で管制側の船が引ける。"""
    when = datetime(2026, 12, 24, 18, 20)
    schedule = [Vessel(name="CANADIAN  HIGHWAY", when=when, kind="出港",
                       route="西", berth="D77", loa=200.0),
                Vessel(name="フェリー きそ", when=when.replace(hour=19, minute=0),
                       kind="出港", route="西", berth="V2", loa=190.0)]
    suiro = (
        '"18時45分頃、自動車運搬船CANADIAN  HIGHWAYおよそ3万7千トンは、金城水域、'
        '77番バースから西水路に入航し、港外に向かいます。"\n'
        '"19時0分頃、客船ﾌｪﾘｰ きそおよそ1万5千トンは、金城水域、Ｖ２番バースから'
        '西水路に入航し、港外に向かいます。"\n'
    )
    by_name = collector._index_by_name(schedule)
    for e in parse.parse_suiro(suiro):
        entry_when = collector._suiro_datetime(when.replace(hour=11), e.time_text)
        v = collector._match(by_name, e.name, entry_when)
        assert v is not None and v.kind == "出港", e.name
