"""信号切替予定表のスナップショット収集と、所要時間の学習。

切替予定表は6時間先までしか無く、過去分も残らない。定期的に保存して
「管制時刻 → 実際の信号窓」の対応を蓄積し、推定式の精度を上げる。

学習時の注意:
  ・船名は必ず入航予定に照合して真の管制時刻に直してから窓と対応付ける
    （切替予定表は同時刻取得を次の5分行へ押し出すため）
  ・照合できなかった標本は学習から除外し、件数を記録する
  ・同時刻に複数船がいる区間は1つの窓に複数船が対応する。窓を船数で割らない
"""
from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Iterable, Optional

from . import berths, fetch, parse, signals
from .models import ARRIVAL, Vessel

from .config import SNAPSHOT_DIR


def snapshot(*, directory: Path = SNAPSHOT_DIR, force: bool = True) -> Path:
    """現在の切替予定表を1行JSONとして追記する。"""
    directory.mkdir(parents=True, exist_ok=True)
    page = fetch.control(force=force)
    parsed = parse.parse_control(page.text)
    record = {
        "fetched_at": datetime.now().isoformat(timespec="seconds"),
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
    }
    target = directory / f"control-{date.today():%Y%m%d}.jsonl"
    with target.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    return target


def load_snapshots(directory: Path = SNAPSHOT_DIR) -> list[parse.ControlParse]:
    out: list[parse.ControlParse] = []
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
            out.append(cp)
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


def learn(
    schedule: Iterable[Vessel],
    snapshots: Optional[Iterable[parse.ControlParse]] = None,
) -> LearnResult:
    """蓄積したスナップショットから所要時間を推定し直す。

    信号窓の開始時刻ではなく、船名の付いた行の時刻を手掛かりにする。
    :X5 の行は押し出しなので、名前で入航予定を引いて真の管制時刻を得る。
    """
    snaps = list(snapshots if snapshots is not None else load_snapshots())
    by_name: dict[str, list[Vessel]] = defaultdict(list)
    for v in schedule:
        by_name[v.name.strip().upper()].append(v)

    samples: dict[str, list[int]] = defaultdict(list)
    res = LearnResult()
    seen: set[tuple] = set()

    for cp in snaps:
        for slot in cp.slots:
            if not slot.vessel_name:
                continue
            key = slot.vessel_name.strip().upper()
            cands = by_name.get(key)
            if not cands:
                res.unmatched += 1
                continue
            v = min(cands, key=lambda x: abs((x.when - slot.when).total_seconds()))
            if abs((v.when - slot.when).total_seconds()) > 3 * 3600:
                res.unmatched += 1
                continue
            dedupe = (key, v.when, slot.when)
            if dedupe in seen:
                continue
            seen.add(dedupe)

            # 信号所が示す水路に船が現れた時刻 - 真の管制時刻
            delta = int((slot.when - v.when).total_seconds() // 60)
            area = berths.area_of(v.berth_from or v.berth)
            bucket = "入港:*" if v.kind == ARRIVAL else f"{v.kind}:{area}"
            samples[bucket].append(delta)
            res.matched += 1
            if slot.displaced:
                res.notes.append(
                    f"押し出し検出 {slot.vessel_name}: 表示 {slot.when:%m/%d %H:%M} "
                    f"→ 管制 {v.when:%H:%M}"
                )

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
