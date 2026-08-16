"""信号切替予定表・水路入航予定のスナップショット収集と、所要時間の学習。

切替予定表は6時間先までしか無く、過去分も残らない。定期的に保存して蓄積する。

【所要時間をどこから学ぶか】
学習したいのは「管制時刻 → 実際に水路へ入る時刻」の所要時間である。
これは suiro.txt（水路入航予定）からしか測れない:

  ・切替予定表（control.html）の船名行の時刻は、管制時刻そのものである。
    実測でも ONE MODERN 04:00 / FOREST HARMONY 05:50 と入航予定に一致し、
    ずれるのは同時刻取得が次の5分行へ押し出される分だけ（signals.attach_vessels）。
    ここから差を取っても常に 0〜5分にしかならず、所要時間にはならない。
  ・suiro.txt は「04時55分頃、…東水路…」のように水路へ入る時刻を述べる。
    ONE MODERN は管制04:00・水路入航04:55 で +55分、これが 出港:ts の根拠である。

学習時の注意:
  ・船名は必ず入航予定に照合して真の管制時刻に直してから対応付ける
  ・照合できなかった標本は学習から除外し、件数を記録する
  ・同時刻に複数船がいる区間は1つの窓に複数船が対応する。窓を船数で割らない
"""
from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Iterable, Optional

from . import berths, fetch, parse, signals
from .models import ARRIVAL, Vessel

from .config import SNAPSHOT_DIR

# 水路入航が管制時刻より前になることはない。表示の丸め分だけ手前を許容する。
MIN_OFFSET_MINUTES = -15
MAX_OFFSET_MINUTES = 180
# 船名で入航予定を引くときに、同名船の別航海を拾わないための窓
MATCH_WINDOW = timedelta(hours=3)


def _suiro_datetime(fetched_at: datetime, time_text: str) -> datetime:
    """suiro.txt は時刻しか持たないので、取得時刻を起点に日付を決める。

    12時間先までの予定なので、取得時刻以降に来る次の HH:MM を採る
    （表示が少し過去に残ることがあるため1時間だけ手前も許容する）。
    """
    h, m = (int(x) for x in time_text.split(":"))
    when = fetched_at.replace(hour=h, minute=m, second=0, microsecond=0)
    if when < fetched_at - timedelta(hours=1):
        when += timedelta(days=1)
    return when


def snapshot(*, directory: Path = SNAPSHOT_DIR, force: bool = True) -> Path:
    """現在の切替予定表と水路入航予定を1行JSONとして追記する。"""
    directory.mkdir(parents=True, exist_ok=True)
    fetched_at = datetime.now()
    page = fetch.control(force=force)
    parsed = parse.parse_control(page.text)

    # suiro.txt の取得に失敗しても切替予定表の蓄積は続ける
    suiro: list[dict] = []
    try:
        for e in parse.parse_suiro(fetch.suiro(force=force).text):
            if not e.name or not e.time_text:
                continue
            suiro.append({
                "name": e.name,
                "when": _suiro_datetime(fetched_at, e.time_text).isoformat(),
                "waterway": e.waterway,
                "is_arrival": e.is_arrival,
            })
    except Exception:                                 # noqa: BLE001 収集の失敗は致命的でない
        pass

    record = {
        "fetched_at": fetched_at.isoformat(timespec="seconds"),
        "updated_at": parsed.updated_at.isoformat() if parsed.updated_at else None,
        "slots": [
            {
                "when": s.when.isoformat(),
                "signals": s.signals,
                "vessel": s.vessel_name,
                "kind": s.kind,
                "route": s.route,
            }
            for s in parsed.slots
        ],
        "suiro": suiro,
    }
    target = directory / f"control-{date.today():%Y%m%d}.jsonl"
    with target.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    return target


@dataclass
class SuiroSample:
    """suiro.txt の1文（水路へ入る時刻）。"""

    name: str
    when: datetime
    waterway: str = ""
    is_arrival: bool = False


@dataclass
class Snapshot:
    fetched_at: Optional[datetime]
    control: parse.ControlParse
    suiro: list[SuiroSample] = field(default_factory=list)


def load_snapshots(directory: Path = SNAPSHOT_DIR) -> list[Snapshot]:
    out: list[Snapshot] = []
    if not directory.exists():
        return out
    for path in sorted(directory.glob("control-*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            cp = parse.ControlParse()
            if rec.get("updated_at"):
                cp.updated_at = datetime.fromisoformat(rec["updated_at"])
            for s in rec.get("slots", []):
                cp.slots.append(
                    parse.SignalSlot(
                        when=datetime.fromisoformat(s["when"]),
                        signals=s.get("signals", {}),
                        vessel_name=s.get("vessel", ""),
                        kind=s.get("kind", ""),
                        route=s.get("route", ""),
                    )
                )
            # suiro が無いのは、この機能より前に採った古いスナップショット
            samples = [
                SuiroSample(
                    name=e["name"],
                    when=datetime.fromisoformat(e["when"]),
                    waterway=e.get("waterway", ""),
                    is_arrival=bool(e.get("is_arrival")),
                )
                for e in rec.get("suiro", [])
                if e.get("name") and e.get("when")
            ]
            out.append(
                Snapshot(
                    fetched_at=(
                        datetime.fromisoformat(rec["fetched_at"])
                        if rec.get("fetched_at") else None
                    ),
                    control=cp,
                    suiro=samples,
                )
            )
    return out


@dataclass
class LearnResult:
    offsets: dict[str, dict] = field(default_factory=dict)
    matched: int = 0
    unmatched: int = 0
    notes: list[str] = field(default_factory=list)

    def report(self) -> str:
        lines = [
            f"照合できた標本: {self.matched}   除外: {self.unmatched}",
            "",
            "管制時刻 → 水路入航 の所要時間:",
        ]
        for key, val in sorted(self.offsets.items()):
            lines.append(f"  {key:<18} {val['minutes']:>4}分  (n={val['n']})")
        if self.notes:
            lines += ["", "備考:", *(f"  {n}" for n in self.notes[:20])]
        return "\n".join(lines)


def _bucket(v: Vessel) -> str:
    if v.kind == ARRIVAL:
        return "入港:*"
    return f"{v.kind}:{berths.area_of(v.berth_from or v.berth)}"


def learn(
    schedule: Iterable[Vessel],
    snapshots: Optional[Iterable[Snapshot]] = None,
) -> LearnResult:
    """蓄積したスナップショットから所要時間を推定し直す。

    標本は suiro.txt（水路入航予定）から採る。切替予定表の船名行は管制時刻
    そのものなので所要時間の標本にはならない（モジュール冒頭の説明を参照）。
    """
    snaps = list(snapshots if snapshots is not None else load_snapshots())
    by_name: dict[str, list[Vessel]] = defaultdict(list)
    for v in schedule:
        by_name[v.name.strip().upper()].append(v)

    samples: dict[str, list[int]] = defaultdict(list)
    res = LearnResult()
    seen: set[tuple] = set()

    for snap in snaps:
        for entry in snap.suiro:
            key = entry.name.strip().upper()
            cands = by_name.get(key)
            if not cands:
                res.unmatched += 1
                continue
            v = min(cands, key=lambda x: abs((x.when - entry.when).total_seconds()))
            if abs(v.when - entry.when) > MATCH_WINDOW:
                res.unmatched += 1
                continue

            delta = int((entry.when - v.when).total_seconds() // 60)
            if not (MIN_OFFSET_MINUTES <= delta <= MAX_OFFSET_MINUTES):
                res.unmatched += 1
                res.notes.append(
                    f"範囲外のため除外 {entry.name}: 管制 {v.when:%m/%d %H:%M} → "
                    f"水路入航 {entry.when:%H:%M}（{delta}分）"
                )
                continue

            dedupe = (key, v.when, entry.when)
            if dedupe in seen:
                continue
            seen.add(dedupe)
            samples[_bucket(v)].append(delta)
            res.matched += 1

    # 押し出し（同時刻取得が次の5分行へずれる現象）は切替予定表側でしか判らない
    for snap in snaps:
        for slot in snap.control.slots:
            if not slot.displaced:
                continue
            cands = by_name.get(slot.vessel_name.strip().upper())
            if not cands:
                continue
            v = min(cands, key=lambda x: abs((x.when - slot.when).total_seconds()))
            if abs(v.when - slot.when) <= MATCH_WINDOW:
                note = (
                    f"押し出し検出 {slot.vessel_name}: 表示 {slot.when:%m/%d %H:%M} "
                    f"→ 管制 {v.when:%H:%M}"
                )
                if note not in res.notes:
                    res.notes.append(note)

    merged = dict(signals.DEFAULT_OFFSETS)
    for bucket, values in samples.items():
        values.sort()
        median = values[len(values) // 2]
        merged[bucket] = {"minutes": int(median), "n": len(values)}
    res.offsets = merged
    return res


def save_offsets(result: LearnResult, path: Path = signals.OFFSETS_FILE) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(result.offsets, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return path
