"""/api/judge の契約。

表示範囲の既定は「入航予定の最後まで」で、終端の決め方はこのエンドポイント
にしかない。判定そのもの（judge/classify/categories）は test_domain.py が
見ているので、ここは範囲の決定と応答の形だけを見る。

外部サイトは叩かない。fetch をフィクスチャに差し替えて動かす。
"""
from __future__ import annotations

import time
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from harbor import fetch, parse, server
from harbor.models import Vessel

FIXTURES = Path(__file__).parent / "fixtures"
# 予定表の月日欄には年が無く、取得日を起点に推定する。フィクスチャは
# 8/15 起点で作られているので、その日として読ませる
REFERENCE = date(2025, 8, 15)


def _page(name: str) -> fetch.Page:
    text = (FIXTURES / name).read_text(encoding="utf-8")
    return fetch.Page(url=f"file://{name}", text=text, fetched_at=time.time())


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(fetch, "schedule", lambda **kw: _page("schedule_3.html"))
    monkeypatch.setattr(fetch, "control", lambda **kw: _page("control.html"))
    monkeypatch.setattr(
        server, "_schedule",
        lambda: (parse.parse_schedule(_page("schedule_3.html").text,
                                      reference=REFERENCE), _page("schedule_3.html")),
    )
    return TestClient(server.api)


@pytest.fixture
def sched():
    return parse.parse_schedule(
        _page("schedule_3.html").text, reference=REFERENCE
    ).vessels


# 西水路は175m以上で管制船舶。基準表を引く interval 経路に入る
CONTROLLED = {
    "kind": "出港", "route": "西", "berth": "D78",
    "loa": 199, "grossTons": 40000, "isTanker": False,
    "start": "2025-08-15T04:00:00",
}
# 東水路は270m未満なので管制対象船舶。信号で判定する signal 経路に入る
# （画面の初期値がこちらであることに注意）
SUBJECT = {**CONTROLLED, "route": "東"}


def _judge(client, body=None, **over):
    res = client.post("/api/judge", json={**(body or CONTROLLED), **over})
    assert res.status_code == 200, res.text
    return res.json()


def test_fixtures_cover_both_judgment_paths(client):
    """以降の検証が想定どおりの経路を通っていることを先に固定する。"""
    assert _judge(client)["mode"] == "interval"
    assert _judge(client, SUBJECT)["mode"] == "signal"


# ------------------------------------------------------------------ 入力検証
def test_route_must_match_kind(client):
    """種別ごとに取りうる航路は決まっている。「東西」は入港専用。"""
    res = client.post(
        "/api/judge",
        json={**CONTROLLED, "kind": "移動", "route": "東西", "berth": "D6→D7", "loa": 200},
    )
    assert res.status_code == 400
    assert "航路が不正" in res.json()["detail"]


@pytest.mark.parametrize("route", ["北", "東", "東北", "北東", "西北", "北西"])
def test_all_move_routes_are_accepted(client, route):
    """港内移動は北だけではない。配乗データに 北・北西・西北・東北・北東 が出る。"""
    res = client.post(
        "/api/judge",
        json={**CONTROLLED, "kind": "移動", "route": route,
              "berth": "D53→C5", "loa": 199},
    )
    assert res.status_code == 200, res.text


# -------------------------------------------------- 水路に進入しない港内移動
@pytest.mark.parametrize("berth,free,route", [
    ("D77→D6", True, "なし"),      # 金城水域側 → 弥冨ふ頭。双方が金城水域に面する
    ("J5→G1", True, "なし"),       # 北浜ふ頭の中
    ("D53→D77", False, None),      # 同じ金城ふ頭でも面が違うので水路に出る
    ("V2→D77", True, "なし"),      # V2 は空見ふ頭の西側。双方が金城水域に面する
    ("V2→C5", False, None),
    ("D77→D4", None, None),        # D4 は所在を確かめていない
])
def test_move_route_endpoint(client, berth, free, route):
    res = client.get("/api/move-route", params={"berth": berth})
    assert res.status_code == 200
    body = res.json()
    assert body["waterwayFree"] is free
    assert body["route"] == route


def test_move_route_endpoint_normalizes_legacy_notation(client):
    """入航予定由来のW表記・ハイフン付きでも引ける。"""
    body = client.get("/api/move-route", params={"berth": "C-5→W77"}).json()
    assert body["berth"] == "C5→D77"


def test_waterway_free_move_is_judged_without_interval(client):
    """航路「なし」の移動は油送船5千t以上でも管制船舶にならず、信号側で判定する。"""
    res = client.post(
        "/api/judge",
        json={**CONTROLLED, "kind": "移動", "route": "なし", "berth": "BL→BW",
              "loa": 109.6, "grossTons": 5273, "isTanker": True},
    )
    assert res.status_code == 200
    assert res.json()["mode"] == "signal"


def test_move_loa_limit_applies_to_both_ends(client):
    """矢印付きの岸壁でも特例岸壁の制限が効く。

    route_feasible が "D6→D7" をそのまま normalize すると弥冨に一致せず、
    東水路233m超が素通りしてしまう。区間に割って判定していることの確認。
    """
    over = client.post(
        "/api/judge",
        json={**CONTROLLED, "kind": "移動", "route": "東", "berth": "D6→D7", "loa": 300},
    )
    assert over.status_code == 400
    assert "東水路" in over.json()["detail"]

    ok = client.post(
        "/api/judge",
        json={**CONTROLLED, "kind": "移動", "route": "東", "berth": "D6→D7", "loa": 233},
    )
    assert ok.status_code == 200


# ------------------------------------------------------------- 航路のLOA制限
def test_west_route_over_limit_rejected(client):
    res = client.post("/api/judge", json={**CONTROLLED, "loa": 234})
    assert res.status_code == 400


def test_yatomi_east_route_under_233_allowed(client):
    res = client.post(
        "/api/judge", json={**CONTROLLED, "route": "東", "berth": "D6", "loa": 100}
    )
    assert res.status_code == 200


def test_yatomi_east_route_over_233_rejected(client):
    res = client.post(
        "/api/judge", json={**CONTROLLED, "route": "東", "berth": "D6", "loa": 234}
    )
    assert res.status_code == 400


def test_yatomi_roro_exception_allowed(client):
    res = client.post(
        "/api/judge",
        json={**CONTROLLED, "berth": "D6", "loa": 265, "isRoro": True},
    )
    assert res.status_code == 200


def test_nabeta_t1_under_300_ok(client):
    res = client.post("/api/judge", json={**CONTROLLED, "berth": "T1", "loa": 299})
    assert res.status_code == 200


def test_nabeta_t1_exactly_300_rejected(client):
    """300mは「未満」なのでちょうど300mは不可。"""
    res = client.post("/api/judge", json={**CONTROLLED, "berth": "T1", "loa": 300})
    assert res.status_code == 400


def test_nabeta_t3_exactly_240_ok(client):
    """240mは「以下」なのでちょうど240mは可。"""
    res = client.post("/api/judge", json={**CONTROLLED, "berth": "T3", "loa": 240})
    assert res.status_code == 200


@pytest.mark.parametrize("route", ["東", "西"])
def test_w94_200m_both_routes_ok(client, route):
    """D94は特例なしの普通の岸壁。200mなら東西どちらでも入航できる。"""
    res = client.post("/api/judge", json={**CONTROLLED, "route": route, "berth": "D94", "loa": 200})
    assert res.status_code == 200


def test_w94_270m_east_only(client):
    """D94の270mは西の233m上限を超えるので東のみ。"""
    east = client.post("/api/judge", json={**CONTROLLED, "route": "東", "berth": "D94", "loa": 270})
    west = client.post("/api/judge", json={**CONTROLLED, "route": "西", "berth": "D94", "loa": 270})
    assert east.status_code == 200
    assert west.status_code == 400


@pytest.mark.parametrize("route", ["東", "西"])
def test_t1_200m_both_routes_ok(client, route):
    """T1（鍋田）も200mなら東西どちらでも入航できる。"""
    res = client.post("/api/judge", json={**CONTROLLED, "route": route, "berth": "T1", "loa": 200})
    assert res.status_code == 200


def test_face_crossing_move_rejects_route_none(client):
    """面をまたぐ移動を航路「なし」で送ったら400。

    D53→D77 は同じ金城ふ頭でも北航路側と金城水域側で面が違い、北水路に進入する
    （実績7件が全て管制あり）。これを素通しにすると管制船舶が対象外へ落ち、
    間隔規制を丸ごと飛ばしてしまう。画面は「なし」から外すが、debounce 中の
    送信では素通りするのでサーバでも弾く。
    """
    res = client.post("/api/judge", json={
        **CONTROLLED, "kind": "移動", "route": "なし", "berth": "D53→D77", "loa": 200,
    })
    assert res.status_code == 400
    assert "水路に進入" in res.json()["detail"]

    ok = client.post("/api/judge", json={
        **CONTROLLED, "kind": "移動", "route": "北", "berth": "D53→D77", "loa": 200,
    })
    assert ok.status_code == 200
    assert ok.json()["vesselClass"] == "管制船舶"


def test_waterway_free_move_accepts_route_none(client):
    """同じ面どうしなら「なし」で通り、対象外として信号で判定される。"""
    res = client.post("/api/judge", json={
        **CONTROLLED, "kind": "移動", "route": "なし", "berth": "BL→BW", "loa": 109.6,
    })
    assert res.status_code == 200
    out = res.json()
    assert out["vesselClass"] == "対象外"
    assert out["mode"] == "signal"


def test_unbacked_berth_pair_rejects_route_none(client):
    """面の裏付けが無い岸壁で「なし」は断定できないので400（推測しない）。"""
    res = client.post("/api/judge", json={
        **CONTROLLED, "kind": "移動", "route": "なし", "berth": "D77→D4", "loa": 200,
    })
    assert res.status_code == 400
    assert "言い切れません" in res.json()["detail"]


def test_t1_270m_west_only(client):
    """T1の270mは東の233m上限を超えるので西のみ（西は300m未満まで可）。"""
    east = client.post("/api/judge", json={**CONTROLLED, "route": "東", "berth": "T1", "loa": 270})
    west = client.post("/api/judge", json={**CONTROLLED, "route": "西", "berth": "T1", "loa": 270})
    assert east.status_code == 400
    assert west.status_code == 200


# ------------------------------------------------------------------ 表示範囲
@pytest.mark.parametrize("body", [CONTROLLED, SUBJECT], ids=["interval", "signal"])
def test_default_runs_to_last_scheduled_vessel(client, sched, body):
    """既定は入航予定の最後まで。24時間で切ると9割の予定が画面から消える。"""
    out = _judge(client, body)
    assert datetime.fromisoformat(out["end"]) == max(v.when for v in sched)
    assert len(out["slots"]) > 1000


def test_explicit_hours_is_unchanged(client):
    """時間指定は従来どおり。旧クライアントが送ってきても挙動が変わらない。"""
    out = _judge(client, hours=24)
    start = datetime.fromisoformat(out["start"])
    assert datetime.fromisoformat(out["end"]) == start + timedelta(hours=24)
    assert len(out["slots"]) == 145


def test_explicit_null_matches_omitted(client):
    assert _judge(client, hours=None)["end"] == _judge(client)["end"]


# ------------------------------------------------- 終端が壊れた予定表への防御
def _end_hours(sched, start, hours=None):
    end, warns = server._judge_end(hours, sched, start)
    return (end - start).total_seconds() / 3600, warns


def test_empty_schedule_still_has_a_window():
    start = datetime(2025, 8, 15, 4, 0)
    hours, warns = _end_hours([], start)
    assert hours == 24 and not warns


def test_all_past_schedule_still_has_a_window():
    start = datetime(2025, 8, 15, 4, 0)
    old = [Vessel(name="x", when=datetime(2020, 1, 1), kind="入港",
                  route="東", berth="D78", loa=100)]
    hours, warns = _end_hours(old, start)
    assert hours == 24 and not warns


def test_year_ratchet_is_clamped_and_reported(sched):
    """parse の年推定は片方向ラチェットで、1行の誤読で以降が1年先へずれる。

    24時間固定のときは上限がその影響を封じていた。予定表の最後を終端に
    する以上、ここで止めないと5万スロット・数十MBの応答になる。
    """
    start = datetime(2025, 8, 15, 4, 0)
    bad = list(sched) + [
        Vessel(name="BAD", when=start + timedelta(days=365), kind="入港",
               route="東", berth="D78", loa=100)
    ]
    hours, warns = _end_hours(bad, start)
    assert hours == server.MAX_HOURS
    assert warns and "打ち切りました" in warns[0]


# ------------------------------------------------------------------ 応答の形
def test_blockers_carry_only_what_the_timeline_reads(client):
    """制約一覧を消したので when/gap/cell/sub は誰も読まない。

    checks[].cell は別物で、根拠パネルが今も使う。
    """
    out = _judge(client, hours=24)
    blocked = [s for s in out["slots"] if s["blockers"]]
    assert blocked, "不可スロットが1つも無いとこの検証にならない"
    for s in blocked:
        for b in s["blockers"]:
            assert set(b) == {
                "kind", "key", "label", "role", "required", "estimated", "detail"
            }

    checked = [s for s in out["slots"] if s["checks"]]
    assert checked and all("cell" in c for s in checked for c in s["checks"])


def test_large_response_is_gzipped(client):
    res = client.post("/api/judge", json=CONTROLLED,
                      headers={"Accept-Encoding": "gzip"})
    assert res.status_code == 200
    assert res.headers.get("content-encoding") == "gzip"


# ------------------------------------------------- 予定表を読めないときは止める
def test_empty_schedule_is_an_error_not_all_clear(monkeypatch):
    """0隻のまま判定に進むと全スロットが「可」になる。失敗として返す。"""
    monkeypatch.setattr(
        fetch, "schedule",
        lambda **kw: fetch.Page("file://empty", "<html>layout changed</html>", time.time()),
    )
    res = TestClient(server.api).post("/api/judge", json=CONTROLLED)
    assert res.status_code == 502
    assert "読み取れません" in res.json()["detail"]


def test_fetch_failure_is_reported_as_502(monkeypatch):
    import httpx

    def boom(**kw):
        raise httpx.ConnectError("unreachable")

    monkeypatch.setattr(fetch, "schedule", boom)
    res = TestClient(server.api).get("/api/schedule")
    assert res.status_code == 502
    assert "取得できませんでした" in res.json()["detail"]


# ------------------------------------------------------------ 岸壁の一覧
def test_meta_lists_piers_for_the_berth_field(client):
    piers = client.get("/api/meta").json()["piers"]
    by_name = {p["name"]: p for p in piers}
    assert by_name["ガーデンふ頭"]["berths"] == ["D1", "D2", "D3"]
    assert by_name["弥冨ふ頭"]["berths"] == ["D6", "D7"]
    assert "F14" in by_name["東海元浜ふ頭（東航路側）"]["berths"]


@pytest.mark.parametrize("berth,listed,known,pier", [
    ("D78", True, True, "金城ふ頭（金城水域側）"),
    ("c-5", True, True, "新宝ふ頭"),          # 表記の揺れは吸収する
    ("D52", False, True, ""),                 # 一覧に無いが形から北エリア
    ("D4", False, False, ""),                 # 所在を確かめていない
])
def test_berth_info_endpoint(client, berth, listed, known, pier):
    out = client.get("/api/berth-info", params={"berth": berth}).json()
    assert (out["listed"], out["known"], out["pier"]) == (listed, known, pier)
    assert (out["note"] is None) == listed


def test_judge_warns_when_berth_is_not_listed(client):
    """一覧にない岸壁で判定したら、推測であることを結果にも出す。"""
    res = client.post("/api/judge", json={**CONTROLLED, "route": "北東", "berth": "D52"})
    assert res.status_code == 200
    assert any("D52 は岸壁一覧にありません" in w for w in res.json()["warnings"])
    listed = client.post("/api/judge", json={**CONTROLLED, "route": "北東", "berth": "D57"})
    assert not any("岸壁一覧" in w for w in listed.json()["warnings"])
