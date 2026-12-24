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
  ・照合は保存のその場で行い、管制時刻・種別・岸壁をスナップショットに書き込む。
    入航予定表（schedule_3.html）は「今から先」しか載せず、通過した船は消える。
    学習時にあらためて引くと、過去のスナップショットはほぼ照合できない
  ・区分は「岸壁のエリア × 入る水路」。TS 岸壁は東水路行きが +55分、西水路行きが
    +10分で、岸壁だけで区分すると2つの山が混ざって中央値が意味を失う
  ・同じエリアでもふ頭の面で値が違う（北エリア → 北水路は、金城ふ頭の北航路側が
    +10分、新宝ふ頭が +20分）。面が2つ以上観測されたエリアは面ごとにも区分する
  ・管制時刻は出港前に何度も変更される（09:00 → 09:50 → 10:10 など）。
    同じ船・種別・岸壁で時刻の近い標本は同じ航海なので、最後の時刻だけを採る
  ・標本にできなかった船は「取りこぼし」として航海単位で数え、船名を一覧に出す。
    同じ予定は5分ごとの保存に何十回も現れ、水路入航の見込みも動くので、
    保存の回数や時刻の数ではなく航海の数で数える
  ・時刻変更の途中だけ食い違って、あとで標本になった航海は取りこぼしに数えない
    （管制 20:50 → 20:00 の変更が片方の表にだけ先に出て −50分 に見える、など）
  ・照合を記録していない古い保存分にしか現れない航海は、もう照合のしようがない。
    取りこぼしとは分けて「対象外」として数える
  ・同時刻に複数船がいる区間は1つの窓に複数船が対応する。窓を船数で割らない
"""
from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Iterable, Optional

from . import fetch, parse, signals
from .models import Vessel

from .config import SNAPSHOT_DIR

# 水路入航が管制時刻より前になることはない。表示の丸め分だけ手前を許容する。
MIN_OFFSET_MINUTES = -15
MAX_OFFSET_MINUTES = 180
# 船名で入航予定を引くときに、同名船の別航海を拾わないための窓
MATCH_WINDOW = timedelta(hours=3)
# 同じ船・種別・岸壁でこの幅に収まる管制時刻は、同じ航海の時刻変更とみなす。
# 同じ岸壁から同じ種別でもう一度動くには間に入港か移動が要るので、12時間では起きない
RESCHEDULE_WINDOW = timedelta(hours=12)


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


def _index_by_name(schedule: Iterable[Vessel]) -> dict[str, list[Vessel]]:
    by_name: dict[str, list[Vessel]] = defaultdict(list)
    for v in schedule:
        by_name[parse.name_key(v.name)].append(v)
    return by_name


def _match(by_name: dict[str, list[Vessel]], name: str,
           when: datetime) -> Optional[Vessel]:
    """船名と時刻から入航予定の1行を引く。同名船の別航海は MATCH_WINDOW で弾く。"""
    cands = by_name.get(parse.name_key(name))
    if not cands:
        return None
    v = min(cands, key=lambda x: abs((x.when - when).total_seconds()))
    if abs(v.when - when) > MATCH_WINDOW:
        return None
    return v


def _current_schedule() -> list[Vessel]:
    """保存時点の入航予定。取れなければ空（照合は学習時の照合に任せる）。"""
    try:
        return parse.parse_schedule(fetch.schedule().text,
                                    reference=date.today()).vessels
    except Exception:                                 # noqa: BLE001 収集の失敗は致命的でない
        return []


def snapshot(*, directory: Path = SNAPSHOT_DIR, force: bool = True,
             schedule: Optional[Iterable[Vessel]] = None) -> Path:
    """現在の切替予定表と水路入航予定を1行JSONとして追記する。

    水路入航予定の各船は、その場で入航予定に照合して管制時刻・種別・岸壁を
    添えておく（後から引くと、通過済みの船は予定表から消えている）。
    """
    directory.mkdir(parents=True, exist_ok=True)
    fetched_at = datetime.now()
    page = fetch.control(force=force)
    parsed = parse.parse_control(page.text)
    by_name = _index_by_name(
        schedule if schedule is not None else _current_schedule()
    )

    # suiro.txt の取得に失敗しても切替予定表の蓄積は続ける
    suiro: list[dict] = []
    try:
        for e in parse.parse_suiro(fetch.suiro(force=force).text):
            if not e.name or not e.time_text:
                continue
            when = _suiro_datetime(fetched_at, e.time_text)
            rec = {
                "name": e.name,
                "when": when.isoformat(),
                "waterway": e.waterway,
                "is_arrival": e.is_arrival,
            }
            v = _match(by_name, e.name, when)
            if v is not None:
                rec["control"] = {
                    "when": v.when.isoformat(),
                    "kind": v.kind,
                    "berth": v.berth,
                    "route": v.route,
                }
            suiro.append(rec)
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
    # 保存時に入航予定から引いた管制側の船。古いスナップショットには無い
    control: Optional[Vessel] = None


@dataclass
class Snapshot:
    fetched_at: Optional[datetime]
    control: parse.ControlParse
    suiro: list[SuiroSample] = field(default_factory=list)


def _control_vessel(e: dict) -> Optional[Vessel]:
    c = e.get("control")
    if not isinstance(c, dict):
        return None
    try:
        return Vessel(name=e["name"], when=datetime.fromisoformat(c["when"]),
                      kind=c["kind"], route=c.get("route", ""),
                      berth=c.get("berth", ""), loa=0.0)
    except (KeyError, TypeError, ValueError):
        return None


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
                    control=_control_vessel(e),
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
class Sample:
    """学習に使った1航海分の標本（learn --detail で一覧する）。"""

    bucket: str                     # 一覧に出す区分（buckets のうち最も細かい有効なもの）
    name: str
    kind: str
    berth: str
    control_when: datetime          # 入航予定の管制時刻
    entry_when: datetime            # 水路入航（最後に見えた見込み）
    first_entry_when: datetime      # 水路入航（最初に見えた見込み）
    waterway: str = ""
    seen: int = 1                   # この航海が現れたスナップショット数
    # 管制時刻が変更された航海の、最初に見えた管制時刻（変更が無ければ None）
    original_control_when: Optional[datetime] = None
    # 標本を数える区分すべて（細かい順）。例 出港:north/新宝:北, 出港:north:北
    buckets: tuple[str, ...] = ()

    @property
    def minutes(self) -> int:
        return int((self.entry_when - self.control_when).total_seconds() // 60)


@dataclass
class Missed:
    """水路入航予定にあるのに標本にできなかった1航海。"""

    name: str
    entry_when: datetime            # 水路入航（最後に見えた見込み）
    is_arrival: bool
    reason: str
    waterway: str = ""
    seen: int = 1                   # 現れたスナップショット数
    # 照合を記録した保存分に現れたか。False は古い保存分（または入航予定を
    # 取れなかった回）にしか無い航海で、いまからは照合できない
    recorded: bool = False
    first_entry_when: Optional[datetime] = None


@dataclass
class LearnResult:
    offsets: dict[str, dict] = field(default_factory=dict)
    matched: int = 0
    unmatched: int = 0              # 取りこぼした航海の数（len(missed)）
    notes: list[str] = field(default_factory=list)
    samples: list[Sample] = field(default_factory=list)
    missed: list[Missed] = field(default_factory=list)
    # 照合を記録していない保存分にしか無く、数えようのない航海
    stale: list[Missed] = field(default_factory=list)
    # この蓄積から求めた区分。offsets の残りは初期値のまま
    learned: set[str] = field(default_factory=set)

    def missed_detail(self) -> str:
        """取りこぼした航海の一覧。船名の表記ゆれなど、照合の漏れを見つけるため。"""
        if not self.missed:
            return "[取りこぼし] ありません。"
        lines = [
            f"[取りこぼし] {len(self.missed)}航海"
            "（水路入航予定にあるのに標本にできなかった船）",
            "  水路入航(最終)  向き      水路    回数  船名  …理由",
        ]
        for m in sorted(self.missed, key=lambda x: x.entry_when):
            lines.append(
                f"  {m.entry_when:%m/%d %H:%M}     "
                f"{'港外から' if m.is_arrival else '岸壁から'}  {m.waterway or '-':<6}"
                f"{m.seen:>4}  {m.name}  …{m.reason}"
            )
        return "\n".join(lines)

    def detail(self, bucket: Optional[str] = None) -> str:
        """区分ごとの標本一覧。外れ値や区分の誤りを目で確かめるため。"""
        lines: list[str] = []
        by_bucket: dict[str, list[Sample]] = defaultdict(list)
        for smp in self.samples:
            # 「出港:north」は「出港:north:北」「出港:north/新宝:北」もまとめて出す
            if bucket is None or any(
                b == bucket or b.startswith((bucket + ":", bucket + "/"))
                for b in (smp.buckets or (smp.bucket,))
            ):
                by_bucket[smp.bucket].append(smp)
        if not by_bucket:
            if bucket:
                return f"区分 {bucket} の標本はありません。"
            return "標本はありません。\n\n" + self.missed_detail()
        for key in sorted(by_bucket):
            rows = sorted(by_bucket[key], key=lambda x: x.control_when)
            mins = sorted(r.minutes for r in rows)
            lines.append(
                f"[{key}] n={len(rows)}  中央値 {mins[len(mins) // 2]}分  "
                f"最小 {mins[0]}分  最大 {mins[-1]}分"
            )
            lines.append(
                "  管制時刻      水路入航(最終) 差     最初の見込み  岸壁        水路  回数  船名"
            )
            for r in rows:
                lines.append(
                    f"  {r.control_when:%m/%d %H:%M}  {r.entry_when:%m/%d %H:%M}  "
                    f"{r.minutes:>+4}分  {r.first_entry_when:%m/%d %H:%M}   "
                    f"{r.berth:<10}  {r.waterway or '-':<4}  {r.seen:>4}  {r.name}"
                    + (f"  （管制時刻 {r.original_control_when:%m/%d %H:%M} から変更）"
                       if r.original_control_when else "")
                )
            lines.append("")
        if bucket is None:
            lines.append(self.missed_detail())
        return "\n".join(lines).rstrip()

    def report(self) -> str:
        lines = [f"照合できた標本: {self.matched}航海"]
        lines.append(
            f"取りこぼし: {self.unmatched}航海"
            + ("（learn --detail で船名を一覧）" if self.unmatched else "")
        )
        if self.stale:
            days = sorted(m.entry_when for m in self.stale)
            span = f"{days[0]:%m/%d}"
            if days[-1].date() != days[0].date():
                span += f"〜{days[-1]:%m/%d}"
            lines.append(
                f"対象外: {len(self.stale)}航海"
                f"（照合を記録していない古い保存分にしか無い船。{span}）"
            )
        lines += ["", "管制時刻 → 水路入航 の所要時間:"]
        defaults = False
        for key, val in sorted(self.offsets.items()):
            line = f"  {key:<18} {val['minutes']:>4}分  (n={val['n']})"
            if key not in self.learned:
                line += "  初期値"
                defaults = True
            lines.append(line)
        if defaults:
            lines.append("  ※「初期値」は蓄積から求めた値ではなく、あらかじめ入れてある値")
        if self.notes:
            lines += ["", "備考:", *(f"  {n}" for n in self.notes[:20])]
        return "\n".join(lines)


def _suiro_way(waterway: str) -> str:
    """suiro.txt の「東水路」を区分の「東」に直す。"""
    return waterway.replace("水路", "").strip()


def learn(
    schedule: Iterable[Vessel],
    snapshots: Optional[Iterable[Snapshot]] = None,
) -> LearnResult:
    """蓄積したスナップショットから所要時間を推定し直す。

    標本は suiro.txt（水路入航予定）から採る。切替予定表の船名行は管制時刻
    そのものなので所要時間の標本にはならない（モジュール冒頭の説明を参照）。
    """
    snaps = list(snapshots if snapshots is not None else load_snapshots())
    by_name = _index_by_name(schedule)

    samples: dict[str, list[int]] = defaultdict(list)
    res = LearnResult()
    # (船名, 種別, 岸壁) → その船の航海ごとの標本
    voyages: dict[tuple, list[Sample]] = defaultdict(list)
    mismatched: set[tuple] = set()
    # (船名, 入港か) → 標本にできなかった航海。同じ予定は5分ごとの保存に何十回も
    # 現れ、見込みの時刻も動くので、時刻の近いものは1航海にまとめる
    rejected: dict[tuple, list[Missed]] = defaultdict(list)

    def reject(entry: SuiroSample, reason: str, recorded: bool) -> None:
        group = rejected[(parse.name_key(entry.name), entry.is_arrival)]
        m = next(
            (x for x in group
             if abs(x.entry_when - entry.when) <= RESCHEDULE_WINDOW), None
        )
        if m is None:
            group.append(Missed(
                name=entry.name, entry_when=entry.when, is_arrival=entry.is_arrival,
                reason=reason, waterway=entry.waterway, recorded=recorded,
                first_entry_when=entry.when,
            ))
            return
        m.entry_when, m.reason = entry.when, reason
        m.waterway = entry.waterway or m.waterway
        m.recorded = m.recorded or recorded
        m.seen += 1

    for snap in snaps:
        # 保存時の照合が1隻も無い回は、照合を記録する前の古い保存分か、
        # 入航予定を取れなかった回。そこで引けなかった船は取りこぼしとは言えない
        recorded = any(e.control is not None for e in snap.suiro)
        for entry in snap.suiro:
            key = parse.name_key(entry.name)
            # 保存時に照合済みならそれを使う。無ければ今の予定表で引く（古い保存分）
            v = entry.control or _match(by_name, key, entry.when)
            if v is None:
                reject(entry, "入航予定に同じ船名が見つからない", recorded)
                continue

            delta = int((entry.when - v.when).total_seconds() // 60)
            if not (MIN_OFFSET_MINUTES <= delta <= MAX_OFFSET_MINUTES):
                reject(
                    entry,
                    f"範囲外: 管制 {v.when:%m/%d %H:%M} → "
                    f"水路入航 {entry.when:%H:%M}（{delta}分）",
                    recorded,
                )
                continue

            # 区分の水路。予測側（signals.transit_offset）は航路コードから決めるので、
            # 航路が記録されていればそれを使い、無い古い保存分は suiro.txt の水路を使う
            said = _suiro_way(entry.waterway)
            way = signals.entry_waterway(v.route) if v.route else said
            if v.route and said and said != way and (key, v.when) not in mismatched:
                mismatched.add((key, v.when))
                res.notes.append(
                    f"水路の食い違い {entry.name}: 航路 {v.route} からは {way}、"
                    f"水路入航予定は {said}（区分は航路に従う）"
                )
            buckets = tuple(signals.learn_keys(v, way))

            # 1航海につき1標本。水路入航の見込みも管制時刻も保存ごとに動くので、
            # 後の保存（スナップショットは古い順）で上書きする
            group = voyages[(key, v.kind, v.berth)]
            smp = next(
                (x for x in group
                 if abs(x.control_when - v.when) <= RESCHEDULE_WINDOW), None
            )
            if smp is None:
                group.append(Sample(
                    bucket=buckets[-1], buckets=buckets,
                    name=entry.name, kind=v.kind, berth=v.berth,
                    control_when=v.when, entry_when=entry.when,
                    first_entry_when=entry.when, waterway=entry.waterway,
                ))
                continue
            if smp.control_when != v.when:
                first = smp.original_control_when or smp.control_when
                smp.original_control_when = None if first == v.when else first
                smp.control_when = v.when
            smp.bucket, smp.buckets, smp.entry_when = buckets[-1], buckets, entry.when
            smp.waterway = entry.waterway or smp.waterway
            smp.seen += 1

    res.samples = [smp for group in voyages.values() for smp in group]
    for smp in res.samples:
        for b in smp.buckets:
            samples[b].append(smp.minutes)
    # 面まで分けた区分は、そのエリア×水路で面が2つ以上観測されたときだけ残す。
    # 面が1つなら粗い区分と同じ標本なので、同じ行が2つ並ぶだけになる
    for smp in res.samples:
        fine, coarse = smp.buckets[0], smp.buckets[-1]
        if fine != coarse and len(samples.get(fine, ())) == len(samples[coarse]):
            samples.pop(fine, None)
    for smp in res.samples:
        smp.bucket = next(b for b in smp.buckets if b in samples)
    res.matched = len(res.samples)

    # 標本になった航海の途中の食い違いは取りこぼしではない（時刻変更が片方の表に
    # だけ先に出た、など）。同じ船・同じ向きで時刻の近い標本があれば落とす
    sampled: dict[tuple, list[Sample]] = defaultdict(list)
    for smp in res.samples:
        sampled[(parse.name_key(smp.name), smp.kind == "入港")].append(smp)
    for key, group in rejected.items():
        for m in group:
            if any(
                abs(smp.entry_when - m.entry_when) <= RESCHEDULE_WINDOW
                or abs(smp.entry_when - m.first_entry_when) <= RESCHEDULE_WINDOW
                for smp in sampled.get(key, ())
            ):
                continue
            (res.missed if m.recorded else res.stale).append(m)
    res.missed.sort(key=lambda m: m.entry_when)
    res.unmatched = len(res.missed)
    for m in res.missed:
        if m.reason.startswith("範囲外"):
            res.notes.append(f"範囲外のため除外 {m.name}: {m.reason[5:]}")

    # 押し出し（同時刻取得が次の5分行へずれる現象）は切替予定表側でしか判らない
    for snap in snaps:
        for slot in snap.control.slots:
            if not slot.displaced:
                continue
            cands = by_name.get(parse.name_key(slot.vessel_name))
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
    res.learned = set(samples)
    return res


def save_offsets(result: LearnResult, path: Path = signals.OFFSETS_FILE) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(result.offsets, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return path
