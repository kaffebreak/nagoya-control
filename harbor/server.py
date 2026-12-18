"""FastAPI サーバ。

    uvicorn harbor.server:app --reload
    または  python -m harbor.server

環境変数:
    APP_MOUNT_PATH     パス配下に置く場合の接頭辞（例 /nagoya-control）。既定は空
    APP_HOST/APP_PORT  python -m harbor.server で使う待受
    COLLECT_SNAPSHOTS  1 なら信号切替予定表を5分ごとに保存して蓄積する

外部サイトは CORS を許可していないため、取得は必ずサーバ側で行う。
"""
from __future__ import annotations

import asyncio
import logging
import os
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import (berths, categories, classify, collector, fetch, judge, parse,
               route_rules, signal_rules, signals, table as table_mod)
from .models import FREE_GAP_MINUTES, ROUTE_NONE, ROUTES_BY_KIND, Vessel

WEB = Path(__file__).resolve().parent.parent / "web"
log = logging.getLogger("harbor")

SNAPSHOT_INTERVAL = 300      # 先方の更新間隔に合わせる


async def _collect_loop() -> None:
    """信号切替予定表は6時間先までしか無く過去も残らないので定期的に保存する。

    蓄積した実データから `harbor.cli learn` で所要時間を推定し直せる。
    """
    while True:
        try:
            await asyncio.to_thread(collector.snapshot)
        except Exception as exc:                      # 収集の失敗で本体を止めない
            log.warning("信号スナップショットの取得に失敗しました: %s", exc)
        await asyncio.sleep(SNAPSHOT_INTERVAL)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    task = None
    if os.environ.get("COLLECT_SNAPSHOTS", "").lower() in ("1", "true", "yes"):
        task = asyncio.create_task(_collect_loop())
        log.info("信号スナップショットの収集を開始しました（%d秒間隔）", SNAPSHOT_INTERVAL)
    try:
        yield
    finally:
        if task:
            task.cancel()


api = FastAPI(title="名古屋港 管制判定", version="0.1.0", lifespan=lifespan)

# 表示範囲の既定が「入航予定の最後まで」なので、判定結果の生JSONは1MBを超える
# （実測 1237スロットで約1.1MB）。同じ船名と理由文が延々と並ぶため gzip が
# よく効き、3%まで落ちる。api は APP_MOUNT_PATH 配下でも ASGI アプリとして
# 呼ばれるので、ここに付ければマウントの有無を問わず効く（/static も同様）。
# add_middleware は起動後には呼べないため、必ずこの位置で。
api.add_middleware(GZipMiddleware, minimum_size=1000)


# ------------------------------------------------------------------ 取得と整形
def _schedule():
    """入航予定を取得して解析する。読めなければ 502 で止める。

    予定表が空のまま判定に進むと、先船・後船が1隻もいないことになり
    全スロットが「可」になる。取得失敗やレイアウト変更を「予定船なし」と
    区別できず危険側に倒れるので、0隻は失敗として扱う。約2週間分を載せる
    予定表が本当に空になることは実運用上ない。
    """
    try:
        page = fetch.schedule()
    except httpx.HTTPError as exc:
        raise HTTPException(
            502, f"入航予定を取得できませんでした（{exc}）。判定できません"
        ) from exc
    res = parse.parse_schedule(page.text, reference=date.today())
    if not res.vessels:
        raise HTTPException(
            502,
            "入航予定を1隻も読み取れませんでした（元サイトの構成が変わった"
            "可能性があります）。判定できません",
        )
    return res, page


def _vessel_json(v: Vessel) -> dict:
    cat = categories.row(v)
    cls = classify.classify_vessel(v)
    return {
        "name": v.name,
        "when": v.when.isoformat(),
        "kind": v.kind,
        "route": v.route,
        "berth": v.berth,
        "loa": v.loa,
        "grossTons": v.gross_tons,
        "area": berths.area_jp(berths.area_of(v.berth_from or v.berth_to)),
        "pier": berths.pier_of(v.berth_from or v.berth_to),
        "category": str(cat.category) if cat.category else None,
        "categoryNote": cat.reason,
        "vesselClass": cls.kind,
        "waterwayEntry": signals.waterway_entry(v).isoformat(),
        "onSlotBoundary": v.on_slot_boundary,
    }


@api.get("/api/meta")
def meta() -> dict:
    tbl = table_mod.load()
    return {
        "routesByKind": ROUTES_BY_KIND,
        # 所在を確かめた岸壁。画面の岸壁欄はここから選ぶ
        "piers": [
            {"name": p.name, "area": berths.area_jp(p.area), "berths": list(p.berths)}
            for p in berths.piers()
        ],
        "table": {"rows": tbl.shape[0], "cols": tbl.shape[1], "cells": len(tbl)},
        "rowCategories": [f"{c.group}/{c.label}" for c in tbl.rows],
        "colCategories": [f"{c.group}/{c.label}" for c in tbl.cols],
        "vesselClasses": [classify.CONTROLLED, classify.SUBJECT, classify.EXEMPT],
        "signalCodes": signal_rules.ALL_CODES,
        "signalNames": signal_rules.SIGNAL_JP,
        "stations": list(signals.STATION_WATERWAY),
    }


@api.get("/api/berth-info")
def berth_info(berth: str = "") -> dict:
    """岸壁がどのふ頭・エリアとして扱われるか。対象船フォームが入力のたびに引く。

    一覧にない岸壁は形からの推測になるので、note でそのことを伝える。
    """
    code = berths.normalize(berth)
    area = berths.area_of(code)
    return {
        "berth": code,
        "listed": berths.is_listed(code),
        "known": area != berths.UNKNOWN,
        "pier": berths.pier_of(code),
        "area": berths.area_jp(area),
        "note": berths.unlisted_note(code),
    }


@api.get("/api/move-route")
def move_route(berth: str = "") -> dict:
    """港内移動の岸壁ペアが管制水路に進入するかを返す。対象船フォームが引く。

    waterwayFree が true なら航路は「なし」で確定するので、画面はそれを既定に選ぶ。
    null は面の裏付けが無い岸壁で、推測せず利用者に選ばせる。
    """
    free = berths.move_waterway_free(berth)
    src, dst = berths.split_berth(berth)
    return {
        "berth": berths.canonical_berth(berth),
        "waterwayFree": free,
        "route": ROUTE_NONE if free else None,
        "faces": [berths.face_of(src), berths.face_of(dst)],
        "reason": (
            "同じふ頭の面どうし、または双方が金城水域に面するため水路に進入しません"
            if free else
            "面の裏付けが無いため判定できません" if free is None else
            "面をまたぐため水路に進入します"
        ),
    }


@api.get("/api/table")
def interval_table() -> dict:
    """管制間隔基準表そのもの。画面の「管制間隔表」タブが引く。"""
    tbl = table_mod.load()
    return {
        "rows": [{"group": c.group, "label": c.label} for c in tbl.rows],
        "cols": [{"group": c.group, "label": c.label} for c in tbl.cols],
        "cells": [
            [
                {
                    "raw": (cell := tbl.get(r, c)).raw,
                    "minutes": cell.minutes,
                    "note": cell.note,
                }
                for c in tbl.cols
            ]
            for r in tbl.rows
        ],
        "noteText": {str(k): v for k, v in table_mod.NOTE_TEXT.items()},
        "freeGapMinutes": FREE_GAP_MINUTES,
        "bothKinjoMinutes": table_mod.BOTH_KINJO_MINUTES,
    }


@api.get("/api/schedule")
def schedule() -> dict:
    res, page = _schedule()
    return {
        "fetchedAt": datetime.fromtimestamp(page.fetched_at).isoformat(),
        "fromCache": page.from_cache,
        "count": len(res.vessels),
        "warnings": res.warnings + berths.unlisted_notes(v.berth for v in res.vessels),
        "vessels": [_vessel_json(v) for v in res.vessels],
    }


@api.get("/api/signals")
def signal_state(hours: float = 24.0) -> dict:
    res, _ = _schedule()
    ctrl = parse.parse_control(fetch.control().text)
    actual = signals.windows_from_slots(ctrl.slots)
    notes = signals.attach_vessels(actual, ctrl.slots, res.vessels)

    horizon = ctrl.horizon or datetime.now()
    predicted = signals.predicted_windows(
        res.vessels, after=horizon, until=datetime.now() + timedelta(hours=hours)
    )

    def dump(w: signals.Window) -> dict:
        return {
            "station": w.station,
            "code": w.code,
            "start": w.start.isoformat(),
            "end": w.end.isoformat(),
            "vessels": w.vessels,
            "estimated": w.estimated,
            "uncertain": w.uncertain,
            "basis": w.basis,
        }

    return {
        "updatedAt": ctrl.updated_at.isoformat() if ctrl.updated_at else None,
        "actualHorizon": horizon.isoformat(),
        "displacementNotes": notes,
        "actual": [dump(w) for w in actual],
        "predicted": [dump(w) for w in predicted],
    }


# -------------------------------------------------------------------- 判定要求
class JudgeRequest(BaseModel):
    kind: str = Field(description="入港 / 出港 / 移動")
    route: str
    berth: str
    loa: float
    grossTons: float = 0.0
    isTanker: bool = False
    isRoro: bool = False
    name: str = "(入力船)"
    start: Optional[str] = None
    hours: Optional[float] = Field(
        default=None,
        description="表示範囲（時間）。省略または null なら入航予定の最後まで",
    )


MAX_HOURS = 336.0        # 14日。入力欄の max と揃える


def _judge_end(
    hours: Optional[float], sched: list[Vessel], start: datetime
) -> tuple[datetime, list[str]]:
    """表示範囲の終端を決める。戻り値は (終端, 警告)。

    既定（hours=None）は入航予定の最後の船まで。24時間で切ると、その先に
    並んでいる予定が「判定できない」のではなく ただ表示されない ことになり、
    実データでは予定表にある船の9割が画面から消えていた。
    """
    if hours is not None:
        end = start + timedelta(hours=hours)
        return (end if end > start else start + timedelta(hours=24)), []

    # 予定表の月日欄には年が無く、parse は「日付が巻き戻ったら翌年」で補う。
    # これは片方向のラチェットなので（parse.py の while prev and day < prev）、
    # 1行でも誤読すると prev ごと翌年に上がり、以降の全行が1年先へずれる。
    # 24時間固定のときは上限がその影響を封じていたが、予定表の最後を終端に
    # すると封じが外れて5万スロット・数十MBになる。打ち切りは黙って行わない
    # ――クランプが効くこと自体が予定表を読めていない徴候だから。
    warnings: list[str] = []
    end = max((v.when for v in sched), default=start)
    cap = start + timedelta(hours=MAX_HOURS)
    if end > cap:
        warnings.append(
            f"入航予定の最終船が{(end - start).days}日先です。"
            f"予定表の日付を正しく読めていない可能性があるため"
            f"{int(MAX_HOURS / 24)}日で打ち切りました。"
        )
        end = cap
    # 予定表が空、または全部過去でも end > start を必ず満たす
    return (end if end > start else start + timedelta(hours=24)), warnings


@api.post("/api/judge")
def do_judge(req: JudgeRequest) -> dict:
    if req.kind not in ROUTES_BY_KIND:
        raise HTTPException(400, f"航行種別が不正です: {req.kind}")
    # 航路は種別ごとに取りうる値が決まっている。ここを素通しにすると
    # 「移動なのに東航路」のような組み合わせが判定へ流れ、航路の制限が
    # どちらにも当てはまらないまま通ってしまう
    if req.route not in ROUTES_BY_KIND[req.kind]:
        raise HTTPException(
            400,
            f"{req.kind}の航路が不正です: {req.route}"
            f"（{'／'.join(ROUTES_BY_KIND[req.kind])} のいずれか）",
        )
    berth = berths.canonical_berth(req.berth)
    infeasible = route_rules.route_feasible(req.route, req.loa, berth, req.isRoro)
    if infeasible:
        raise HTTPException(400, infeasible)

    # 港内移動は岸壁ペアだけで水路の要否が決まることがある。面をまたぐのに
    # 航路「なし」で来たものを通すと、管制船舶が対象外へ落ちて間隔規制を丸ごと
    # 飛ばしてしまう。画面は syncMoveRoute が「なし」から外すが、debounce 中に
    # 送信されると素通りするので、航路のLOA制限と同じくここでも400で弾く。
    # 裏付けが無い岸壁（None）も「進入しない」と断定はできないので通さない。
    if req.route == ROUTE_NONE:
        free = berths.move_waterway_free(berth)
        if free is False:
            raise HTTPException(
                400,
                f"{berth} は面をまたぐため管制水路に進入します。"
                f"「{ROUTE_NONE}」ではなく実際の航路を選んでください",
            )
        if free is None:
            raise HTTPException(
                400,
                f"{berth} は管制水路に進入しないと言い切れません（面の裏付けが"
                f"無い岸壁、または「移動元→移動先」の形式ではありません）。"
                f"実際の航路を選んでください",
            )

    res, _ = _schedule()
    sched = res.vessels
    if req.start:
        start = datetime.fromisoformat(req.start)
    else:
        # 起点は必ず現在時刻。入航予定の次の船に合わせると、その船までの
        # 数十分〜数時間が画面から丸ごと消える（判定できないのではなく、
        # ただ表示されない）。しかも消える長さが他船の都合で決まるため、
        # 空いている時間帯ほど手前が長く欠けるという逆の挙動になる。
        # 10分単位への丸め上げは judge.slots() が行う。
        start = datetime.now()
    end, range_warnings = _judge_end(req.hours, sched, start)

    cand = Vessel(
        name=req.name, when=start, kind=req.kind, route=req.route,
        berth=berth, loa=req.loa, gross_tons=req.grossTons,
        is_tanker=req.isTanker, source="user",
    )
    cls = classify.classify_vessel(cand)
    cat = categories.row(cand)

    out: dict = {
        "vesselClass": cls.kind,
        "vesselClassReason": cls.reason,
        "category": str(cat.category) if cat.category else None,
        "categoryNote": cat.reason,
        "unknown": cat.unknown,
        "start": start.isoformat(),
        "end": end.isoformat(),
        # 一覧にない岸壁は形からの推測で判定している。対象船の岸壁を先に出す
        "warnings": list(res.warnings) + range_warnings + berths.unlisted_notes(
            [berth] + [v.berth for v in sched]),
        "slots": [],
        "mode": None,
        # 切替予定表の「船名が次の5分行へ押し出された」ことによる表示ずれ。
        # 判定は真の管制時刻で行っているが、元表と読み比べる人には食い違って
        # 見えるので根拠として出す。
        "displacementNotes": [],
    }
    # ---- 管制船舶: 基準表で空きスロットを探索
    if cls.is_controlled:
        # 区分が付かなければ推測せず判定を止める。基準表を引けないのは
        # 管制船舶だけの問題なので、この判断は必ずこの分岐の中で行う
        # （外に出すと、基準表を使わない非管制船まで巻き添えで止まる）。
        if cat.unknown:
            out["warnings"].append(cat.reason)
            return out
        out["mode"] = "interval"
        for v in judge.find_slots(cand, sched, start, end):
            out["slots"].append({
                "when": v.when.isoformat(),
                "allowed": v.allowed,
                "estimated": False,
                "reasons": [c.describe() for c in v.blocking] + v.warnings,
                "blockers": [
                    {
                        "kind": "vessel",
                        "key": f"{c.other.name}@{c.other.when.isoformat()}",
                        "label": c.other.name,
                        "role": c.role,
                        "required": c.required,
                        "estimated": False,
                        "detail": c.describe(),
                    } for c in v.blocking
                ],
                "checks": [
                    {
                        "role": c.role, "other": c.other.name,
                        "otherWhen": c.other.when.isoformat(),
                        "gap": c.gap, "required": c.required,
                        "cell": c.cell, "ok": c.ok, "detail": c.detail,
                        "row": c.row_label, "col": c.col_label,
                    } for c in v.checks
                ],
            })
        return out

    # ---- 管制対象船舶・対象外: 信号で通航可否
    # 対象外（全長50m未満、総トン数500t未満、又はどの管制水路にも進入しない移動）も
    # 禁止信号Xでは港長の指示が要るため、「無制限」とはせず信号表を引く。
    # 水路に出ない移動は本来その信号すら関係ないが、安全側に倒してここでは引く。
    # ここで岸壁に要るのは「金城水域からの出航か」だけで、基準表の区分は要らない。
    # 未登録の岸壁は from_kinjo が False に倒れるが、金城水域にある岸壁は
    # data/berths.yaml に網羅されている（水域内にそれらの岸壁しか無い）ので、
    # 未登録＝金城ではない。したがってこの既定で正しい。
    out["mode"] = "signal"
    out["signalClass"] = (
        signal_rules.SUBJECT if cls.is_subject else signal_rules.SMALL
    )
    ctrl = parse.parse_control(fetch.control().text)
    out["warnings"] += ctrl.warnings
    actual = signals.windows_from_slots(ctrl.slots)
    out["displacementNotes"] = signals.attach_vessels(actual, ctrl.slots, sched)
    horizon = ctrl.horizon or datetime.now()
    windows = actual + signals.predicted_windows(sched, after=horizon, until=end)
    from_kinjo = berths.area_of(cand.berth_from or cand.berth) == berths.KINJO
    out["actualHorizon"] = horizon.isoformat()

    seen_warnings: set[str] = set()
    for t in judge.slots(start, end):
        tv = signals.judge_transit(
            t, kind=req.kind, waterways=cand.waterways,
            vessel_class=out["signalClass"], windows=windows, from_kinjo=from_kinjo,
        )
        for w in tv.warnings:
            if w not in seen_warnings:
                seen_warnings.add(w)
                out["warnings"].append(w)
        out["slots"].append({
            "when": t.isoformat(),
            "allowed": tv.allowed,
            "estimated": tv.estimated or t > horizon,
            "reasons": tv.reasons,
            "blockers": tv.blockers,
            "checks": [],
        })
    return out


# ------------------------------------------------------------------ 静的ファイル
@api.get("/")
def index():
    return FileResponse(WEB / "index.html")


if WEB.exists():
    api.mount("/static", StaticFiles(directory=WEB), name="static")


# ------------------------------------------------------------ マウント位置
# APP_MOUNT_PATH でパス配下に置ける（例 /nagoya-control）。
# 画面側は相対パスで API と静的ファイルを引くので、ここを変えるだけで移動できる。
def _mount_path() -> str:
    """APP_MOUNT_PATH を正規化する。

    先頭スラッシュの有無は問わない（"nagoya-control" でも可）。
    シェルによっては環境変数のパスが書き換わるため、最後の要素だけを採る。
    """
    raw = os.environ.get("APP_MOUNT_PATH", "").strip().strip("/")
    if not raw:
        return ""
    return "/" + raw.rsplit("/", 1)[-1]


MOUNT_PATH = _mount_path()

if MOUNT_PATH:
    app = FastAPI(title=api.title, version=api.version, lifespan=lifespan)

    @app.get(MOUNT_PATH, include_in_schema=False)
    def _add_trailing_slash():
        # 相対パスを正しく解決させるため、必ず末尾スラッシュ付きに寄せる
        return RedirectResponse(MOUNT_PATH + "/")

    @app.get("/", include_in_schema=False)
    def _to_app():
        return RedirectResponse(MOUNT_PATH + "/")

    app.mount(MOUNT_PATH, api)
else:
    app = api


def main() -> None:
    import uvicorn
    uvicorn.run(
        app,
        host=os.environ.get("APP_HOST", "127.0.0.1"),
        port=int(os.environ.get("APP_PORT", "8000")),
    )


if __name__ == "__main__":
    main()
