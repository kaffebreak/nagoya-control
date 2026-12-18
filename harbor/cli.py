"""コマンドライン確認用。

    python -m harbor.cli table                    基準表を整形表示（PDFとの照合用）
    python -m harbor.cli schedule                 入航予定を取得して一覧
    python -m harbor.cli check                    実データ全件の分類整合性を確認
    python -m harbor.cli signals                  信号切替予定と窓を表示
    python -m harbor.cli judge --kind 出港 --route 東 --berth R1 --loa 200 --gt 30000
    python -m harbor.cli snapshot                 切替予定表を保存（定期実行用）
    python -m harbor.cli learn                    蓄積から所要時間を再推定
    python -m harbor.cli learn --bucket 出港:ts   その区分の標本を一覧
"""
from __future__ import annotations

import argparse
import io
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

from . import (berths, categories, classify, collector, fetch, judge, parse,
               route_rules, signals, table)
from .models import ROUTE_NONE, ROUTES_BY_KIND, Vessel

FIXTURES = Path(__file__).resolve().parent.parent / "tests" / "fixtures"


def _utf8_stdout() -> None:
    if hasattr(sys.stdout, "buffer"):
        sys.stdout = io.TextIOWrapper(
            sys.stdout.buffer, encoding="utf-8", errors="replace", line_buffering=True
        )


def _load_schedule(offline: bool):
    if offline:
        html = (FIXTURES / "schedule_3.html").read_text(encoding="utf-8")
        ref = date(2026, 8, 15)
    else:
        page = fetch.schedule()
        html = page.text
        ref = date.today()
    return parse.parse_schedule(html, reference=ref)


def _load_control(offline: bool):
    text = ((FIXTURES / "control.html").read_text(encoding="utf-8")
            if offline else fetch.control().text)
    return parse.parse_control(text)


# --------------------------------------------------------------------------
def cmd_table(args) -> int:
    print(table.load().render())
    return 0


def cmd_schedule(args) -> int:
    res = _load_schedule(args.offline)
    print(f"{len(res.vessels)}件\n")
    for v in res.vessels[: args.limit]:
        cat = categories.row(v).category
        cls = classify.classify_vessel(v)
        print(
            f"{v.when:%m/%d %H:%M}  {v.kind:<3}{v.route:<3} {v.berth:<10} "
            f"{v.loa:>5.0f}m {v.gross_tons:>8,.0f}t  "
            f"{str(cat) if cat else '(規制なし)':<28} {cls.kind}  {v.name}"
        )
    for w in res.warnings:
        print(f"\n[警告] {w}")
    return 0


def cmd_check(args) -> int:
    res = _load_schedule(args.offline)
    tbl = table.load()
    unknown, offgrid = [], []
    for v in res.vessels:
        for cl, axis in ((categories.row(v), "行"), (categories.col(v), "列")):
            if cl.unknown:
                unknown.append(f"  {v.label()} [{axis}] {cl.reason}")
        if not v.on_slot_boundary:
            offgrid.append(f"  {v.label()}")
    print(f"取得件数            : {len(res.vessels)}")
    print(f"基準表              : {tbl.shape[0]}行 × {tbl.shape[1]}列 ({len(tbl)}セル)")
    print(f"分類できない船      : {len(unknown)}")
    print(*unknown, sep="\n") if unknown else None
    print(f"10分単位でない時刻  : {len(offgrid)}")
    print(*offgrid, sep="\n") if offgrid else None
    print(f"データ品質の警告    : {len(res.warnings)}")
    for w in res.warnings:
        print(f"  {w}")
    # 形から推測した岸壁。所在を確かめて data/berths.yaml の piers に足す
    unlisted = berths.unlisted_notes(v.berth for v in res.vessels)
    print(f"岸壁一覧にない岸壁  : {len(unlisted)}")
    for w in unlisted:
        print(f"  {w}")
    return 1 if unknown or offgrid else 0


def cmd_signals(args) -> int:
    ctrl = _load_control(args.offline)
    sched = _load_schedule(args.offline).vessels
    print(f"更新: {ctrl.updated_at}   スロット {len(ctrl.slots)}件 "
          f"(〜{ctrl.horizon:%m/%d %H:%M})" if ctrl.horizon else "")
    wins = signals.windows_from_slots(ctrl.slots)
    notes = signals.attach_vessels(wins, ctrl.slots, sched)
    print(f"\n信号窓 {len(wins)}件")
    for w in wins:
        ships = "／".join(w.vessels) or "―"
        print(f"  {w.station:<14} {w.code} {w.start:%m/%d %H:%M}〜{w.end:%H:%M}  {ships}")
    if notes:
        print("\n押し出し検出:")
        for n in notes:
            print(f"  {n}")
    return 0


def cmd_judge(args) -> int:
    # 航路は種別ごとに取りうる値が決まっている（server.py の /api/judge と同じ検証）
    if args.route not in ROUTES_BY_KIND[args.kind]:
        allowed = "／".join(ROUTES_BY_KIND[args.kind])
        print(f"入力が不正です: {args.kind}の航路は {allowed} のいずれかです（{args.route}）")
        return 1

    # 岸壁は先に読み替える。表示と判定で綴りが食い違わないよう、以降は必ずこれを使う
    berth = berths.canonical_berth(args.berth)
    infeasible = route_rules.route_feasible(args.route, args.loa, berth, args.roro)
    if infeasible:
        print(f"入力が不正です: {infeasible}")
        return 1

    res = _load_schedule(args.offline)
    sched = res.vessels
    start = (datetime.fromisoformat(args.start) if args.start
             else min((v.when for v in sched), default=datetime.now()))
    end = start + timedelta(hours=args.hours)

    cand = Vessel(
        name=args.name, when=start, kind=args.kind, route=args.route,
        berth=berth, loa=args.loa, gross_tons=args.gt,
        is_tanker=args.tanker, source="user",
    )
    # 岸壁ペアだけで水路の要否が決まる港内移動がある。画面は航路を「なし」に
    # 寄せるが、CLIは指定をそのまま使うので食い違いだけ知らせる
    free = berths.move_waterway_free(berth)
    if free and any(c in "東西北" for c in args.route):
        print(f"注意: {berth} はどの管制水路にも進入しません。"
              f"航路は {ROUTE_NONE} が妥当です")
    elif free is False and args.route == ROUTE_NONE:
        print(f"注意: {berth} は面をまたぐため水路に進入します。航路を選び直してください")

    cls = classify.classify_vessel(cand)
    print(f"対象船: {args.kind}/{args.route} {berth} {args.loa:.0f}m "
          f"{args.gt:,.0f}t{' 油送船' if args.tanker else ''}")
    print(f"区分  : {cls}")
    cat = categories.row(cand)
    print(f"基準表: {cat.category if cat.category else cat.reason}")
    if cat.unknown:
        print("\n分類できないため判定しません。")
        return 1

    if not cls.is_controlled:
        print("\n管制船舶ではないため、基準表ではなく信号で判定します "
              "(`signals` コマンド / Web UI を参照)。")
        return 0

    print(f"\n{start:%m/%d %H:%M} 〜 {end:%m/%d %H:%M} の10分スロット\n")
    ok = 0
    for verdict in judge.find_slots(cand, sched, start, end):
        mark = "○" if verdict.allowed else "×"
        ok += verdict.allowed
        line = f"  {verdict.when:%m/%d %H:%M} {mark}"
        if not verdict.allowed:
            reason = verdict.blocking[0].describe() if verdict.blocking else \
                " / ".join(verdict.warnings)
            line += f"  {reason}"
        elif verdict.tightest:
            t = verdict.tightest
            line += f"  (最も余裕なし: {t.role} {t.other.name} {t.gap}分/必要{t.required}分)"
        print(line)
    print(f"\n取得可能 {ok} スロット")
    return 0


def cmd_snapshot(args) -> int:
    path = collector.snapshot()
    print(f"保存: {path}")
    return 0


def cmd_learn(args) -> int:
    sched = _load_schedule(args.offline).vessels
    result = collector.learn(sched)
    print(result.report())
    if args.detail or args.bucket:
        print("\n" + result.detail(args.bucket))
    if args.save and result.matched:
        print(f"\n保存: {collector.save_offsets(result)}")
    elif args.save:
        print("\n標本が無いため保存しません。")
    return 0


def main(argv=None) -> int:
    _utf8_stdout()
    p = argparse.ArgumentParser(prog="harbor.cli", description="名古屋港 管制判定")
    p.add_argument("--offline", action="store_true",
                   help="tests/fixtures の保存済みデータを使う")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("table").set_defaults(func=cmd_table)

    s = sub.add_parser("schedule"); s.set_defaults(func=cmd_schedule)
    s.add_argument("--limit", type=int, default=200)

    sub.add_parser("check").set_defaults(func=cmd_check)
    sub.add_parser("signals").set_defaults(func=cmd_signals)
    sub.add_parser("snapshot").set_defaults(func=cmd_snapshot)

    s = sub.add_parser("learn"); s.set_defaults(func=cmd_learn)
    s.add_argument("--save", action="store_true")
    s.add_argument("--detail", action="store_true",
                   help="区分ごとの標本一覧（船名・管制時刻・水路入航・差）を出す")
    s.add_argument("--bucket", help="--detail を1区分に絞る（例: 出港:ts、出港:ts:東）")

    s = sub.add_parser("judge"); s.set_defaults(func=cmd_judge)
    s.add_argument("--kind", required=True, choices=["入港", "出港", "移動"])
    s.add_argument("--route", required=True,
                   help="種別ごとに " + "／".join(
                       f"{k}: {'・'.join(v)}" for k, v in ROUTES_BY_KIND.items()))
    s.add_argument("--berth", required=True, help="移動は D57→I6 の形式")
    s.add_argument("--loa", type=float, required=True, help="全長 m")
    s.add_argument("--gt", type=float, default=0.0, help="総トン数")
    s.add_argument("--tanker", action="store_true", help="油送船")
    s.add_argument("--roro", action="store_true", help="RORO船（弥冨ふ頭の全長例外に使う）")
    s.add_argument("--name", default="(入力船)")
    s.add_argument("--start", help="ISO形式。既定は予定表の先頭")
    s.add_argument("--hours", type=float, default=12.0)

    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
