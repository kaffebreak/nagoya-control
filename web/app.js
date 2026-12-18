"use strict";

const $ = (id) => document.getElementById(id);
const WD = ["日", "月", "火", "水", "木", "金", "土"];
const SLOTS_PER_DAY = 144;          // 10分 × 144 = 24時間

// 帯の色。制約ごとに固定で割り当てる。
// 緑・赤・桃は入れない。帯は不可の行（薄い赤）の上に載るので赤系は地に沈み、
// 緑は「可」に読めてしまう。並びは、続けて使う色どうし（隣と2つ隣）が
// いちばん離れる順にしてある。帯には必ず名前を書くので、色は隣の帯と
// 見分けるためだけに使う
const PALETTE = [
  "#c1deff", "#fee4a5", "#e4cfb7", "#dccbf9", "#b6eceb",
  "#fecca7", "#c1cbf9", "#c4ecfe", "#e1e2b4", "#eecdec",
];
// 帯1行ぶんの高さと文字の行高（style.css の .vtl / .vband と合わせる）
const ROW_PX = 30;
const BAND_LINE_PX = 18;
const BAND_PAD_PX = 12;             // 上下の margin 2+2・padding 3+3・border 1+1

let META = null;
let LAST = null;
let COLORS = new Map();             // blocker key -> color
let IVTABLE = null;                 // 管制間隔基準表（初回タブ表示時に取得して保持）
let TLFILTER = "all";               // 縦タイムラインの絞り込み: all | ok
let WORD = null;                    // 船種で変わる文言。render() で決める
let HL = new Map();                 // 制約キー -> ハイライト対象要素。描画のたびに作り直す
let JUDGED = null;                  // 今の結果を出したときの入力。今の入力と違えば結果は古い

/* 管制船舶は管制を「取得」するが、管制対象船舶・対象外は管制を取得できる船
   ではないので「通航」。判定の中身は同じでも使える動詞が違うため、
   画面に出す語はここ一箇所で船種から決める。 */
function wordingFor(data) {
  const take = data.mode === "interval";
  return {
    can:    take ? "取得可"   : "通航可",
    cannot: take ? "取得不可" : "通航不可",
    unit:   "枠",
    empty:  take ? "取得できる枠がありません。" : "通航できる枠がありません。",
  };
}

const pad = (n) => String(n).padStart(2, "0");
const dayKey = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
const dayLabel = (d) => `${pad(d.getMonth() + 1)}/${pad(d.getDate())} (${WD[d.getDay()]})`;
const hhmm = (d) => `${pad(d.getHours())}:${pad(d.getMinutes())}`;
const slotIndex = (d) => d.getHours() * 6 + Math.floor(d.getMinutes() / 10);

// ---------------------------------------------------------------- 初期化
async function init() {
  try {
    META = await (await fetch("api/meta")).json();
  } catch (err) {
    $("meta").textContent = "サーバに接続できません。";
    $("meta").classList.add("error");
    return;
  }
  fillBerthList();
  syncRoutes();
  $("kind").addEventListener("change", syncRoutes);
  for (const id of ["berth", "berthTo"]) {
    $(id).addEventListener("input", debounceMoveRoute);
    $(id).addEventListener("input", debounceBerthNote);
  }
  $("form").addEventListener("submit", onSubmit);
  $("spanAll").addEventListener("change", syncSpan);
  $("spanHours").addEventListener("change", syncSpan);
  $("hours").addEventListener("input", () => syncSpan());
  syncSpan();
  wireTip();
  wireWheelGuard();
  wireTabs();
  // 入力を書き換えたら、出ている結果が古いことを示す（判定は押したときだけ）
  $("form").addEventListener("input", syncStale);
  $("form").addEventListener("change", syncStale);

  const t = META.table;
  $("meta").textContent =
    `管制間隔基準表 ${t.rows}行 × ${t.cols}列（${t.cells}セル）を使用。` +
    `管制は10分単位でのみ取得できます。`;
}

function syncRoutes() {
  const kind = $("kind").value;
  const routes = ((META && META.routesByKind) || {})[kind] || [];
  $("route").innerHTML = routes.map((r) => `<option>${r}</option>`).join("");

  // 項目ごとの可視ラベルを畳んだので、移動のときの「移動元→移動先」書式は
  // 前置きラベルで伝える。placeholder には置けない（下で必ず値を入れるため
  // 空にならず、placeholder は一度も表示されない）
  // 移動は移動元と移動先を別の欄で選ぶ。1つの欄に「D57→I6」と打つ形だと
  // 候補から選べず、矢印の打ち間違いも起きる
  const move = kind === "移動";
  const berth = $("berth");
  $("berthFix").textContent = move ? "移動元" : "岸壁";
  berth.title = move ? "移動元の岸壁" : "岸壁";
  berth.setAttribute("aria-label", berth.title);
  $("berthToWrap").hidden = !move;
  $("berthTo").required = move;
  syncMoveRoute();
  syncBerthNote();
}

/* 岸壁欄の候補。所在を確かめた岸壁だけを、ふ頭名を添えて出す */
function fillBerthList() {
  $("berthList").innerHTML = ((META && META.piers) || []).map((p) =>
    p.berths.map((b) =>
      `<option value="${escapeHtml(b)}" label="${escapeHtml(p.name)}"></option>`
    ).join("")).join("");
}

/* サーバへ送る岸壁。移動は「移動元→移動先」にまとめる */
function berthValue() {
  const src = $("berth").value.trim();
  if ($("kind").value !== "移動") return src;
  const dst = $("berthTo").value.trim();
  return dst ? `${src}→${dst}` : src;
}

/* 打った岸壁がどのふ頭として扱われるかを欄の下に出す。一覧にない岸壁は
   岸壁名の形からの推測になるので、そのことを判定の前に見せる */
let BERTH_NOTE_SEQ = 0;
let BERTH_NOTE_TIMER = 0;

function debounceBerthNote() {
  clearTimeout(BERTH_NOTE_TIMER);
  BERTH_NOTE_TIMER = setTimeout(syncBerthNote, 250);
}

async function syncBerthNote() {
  const note = $("berthNote");
  const move = $("kind").value === "移動";
  const codes = [$("berth").value.trim()].concat(move ? [$("berthTo").value.trim()] : [])
    .filter(Boolean);
  const seq = ++BERTH_NOTE_SEQ;
  let infos;
  try {
    infos = await Promise.all(codes.map(async (c) =>
      (await fetch(`api/berth-info?berth=${encodeURIComponent(c)}`)).json()));
  } catch (err) {
    note.hidden = true;
    return;
  }
  if (seq !== BERTH_NOTE_SEQ) return;   // 打ち返しが前後した古い応答は捨てる
  if (!infos.length) { note.hidden = true; return; }

  const guess = infos.some((i) => !i.listed);
  note.textContent = guess
    ? infos.filter((i) => !i.listed).map((i) => i.note).join("　")
    : infos.map((i) => `${i.berth}：${i.pier}`).join(" → ");
  note.classList.toggle("is-guess", guess);
  note.hidden = false;
}

/* 港内移動は岸壁ペアだけで「どの管制水路にも進入しない」と決まることがある
   （同じふ頭の面どうし、または双方が金城水域に面する場合）。そのときは航路を
   「なし」に寄せる。面の裏付けが無い岸壁では触らず、利用者の選択を残す */
let MOVE_ROUTE_SEQ = 0;
let MOVE_ROUTE_TIMER = 0;

function debounceMoveRoute() {
  clearTimeout(MOVE_ROUTE_TIMER);
  MOVE_ROUTE_TIMER = setTimeout(syncMoveRoute, 250);
}

async function syncMoveRoute() {
  const note = $("routeNote");
  const berth = berthValue();
  if ($("kind").value !== "移動" || !berth.includes("→")) {
    note.hidden = true;
    return;
  }

  const seq = ++MOVE_ROUTE_SEQ;
  let info;
  try {
    info = await (await fetch(
      `api/move-route?berth=${encodeURIComponent(berth)}`)).json();
  } catch (err) {
    note.hidden = true;
    return;
  }
  if (seq !== MOVE_ROUTE_SEQ) return;   // 打ち返しが前後した古い応答は捨てる

  const sel = $("route");
  // 航路を書き換えたら結果が古いかどうかも見直す
  setTimeout(syncStale);
  if (info.waterwayFree) {
    sel.value = info.route;
    const [a, b] = info.faces;
    note.textContent = `${a}→${b}：${info.reason}`;
  } else {
    // 水路に出る、または判定できないのに「なし」のままだと管制を取り損ねる
    if (sel.value === "なし") sel.selectedIndex = Math.min(1, sel.options.length - 1);
    if (info.waterwayFree === null) note.textContent = info.reason;
    else { note.hidden = true; return; }
  }
  note.hidden = false;
}

/* 表示範囲。既定は「入航予定の最後まで」で、そのとき hours は null を送る
   （終端はサーバが予定表から決める）。時間指定はオプション扱い */
function spanHours() {
  if (!$("spanHours").checked) return null;
  const h = Number($("hours").value);
  return Number.isFinite(h) && h > 0 ? h : null;
}

/* 畳んだままでも今の設定が判るよう summary に出す。既定側を無印にすると
   「なぜ8日ぶん出ているのか」が画面のどこにも書かれていないことになる。
   ev があるのは利用者がラジオを操作したときだけなので、初期化では奪わない */
function syncSpan(ev) {
  const on = $("spanHours").checked;
  $("hours").disabled = !on;
  $("optsSummary").textContent =
    `表示オプション（${on ? `${Number($("hours").value) || 24}時間` : "全時間"}）`;
  if (on && ev) $("hours").focus();
}

// ---------------------------------------------------------------- 判定要求
/* サーバの 400 は {"detail": "..."} で返る。航路のLOA制限は利用者が普通に
   踏む400なので、生のJSONではなく理由の文だけを出す */
async function errorMessage(res) {
  const raw = await res.text();
  try {
    const body = JSON.parse(raw);
    if (typeof body.detail === "string") return body.detail;
  } catch (e) {
    /* JSON でなければ本文をそのまま見せる */
  }
  return raw;
}

function requestBody() {
  return {
    kind: $("kind").value,
    route: $("route").value,
    berth: berthValue(),
    loa: Number($("loa").value),
    grossTons: Number($("gt").value),
    isTanker: $("tanker").checked,
    isRoro: $("roro").checked,
    hours: spanHours(),
  };
}

function syncStale() {
  const stale = JUDGED !== null && !$("result").hidden &&
    JSON.stringify(requestBody()) !== JUDGED;
  $("staleNote").hidden = !stale;
  $("result").classList.toggle("is-stale", stale);
  $("detail").classList.toggle("is-stale", stale);
}

async function onSubmit(ev) {
  ev.preventDefault();
  const btn = $("go");
  btn.disabled = true;
  btn.textContent = "判定中…";
  $("detail").hidden = true;
  $("intro").hidden = true;

  const body = requestBody();
  JUDGED = null;

  try {
    const res = await fetch("api/judge", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (!res.ok) throw new Error(await errorMessage(res));
    LAST = await res.json();
    JUDGED = JSON.stringify(body);
    assignColors(LAST);
    render(LAST);
  } catch (err) {
    $("result").hidden = false;
    // 前回の区分・注意・絞り込み・凡例を残すと、今回の入力の結果に見えてしまう
    for (const id of ["badges", "warnings", "tlfilter", "legend"]) $(id).innerHTML = "";
    $("timeline").innerHTML =
      `<p class="error" role="alert">判定に失敗しました: ` +
      `${escapeHtml(err && err.message ? err.message : String(err))}</p>`;
  } finally {
    btn.disabled = false;
    btn.textContent = "判定";
    syncStale();
  }
}

/* 油送船の補足。規程原文なので引用したい場面があり、ホバーだけだと
   選択もコピーもできない。クリックで固定し、そのあいだは触れるようにする
   （タッチ端末でも読めるようになる） */
function wireTip() {
  const wrap = $("tankerHelp");
  const close = () => wrap.classList.remove("pinned");
  $("tankerHelpBtn").addEventListener("click", (ev) => {
    ev.stopPropagation();
    wrap.classList.toggle("pinned");
  });
  document.addEventListener("click", (ev) => {
    if (!wrap.contains(ev.target)) close();
  });
  document.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape") close();
  });
}

/* type=number はフォーカス中にホイールを回すと値が変わる。既定の表示範囲だと
   縦に数万px 流すことになるので、諸元が黙って書き換わる事故が起きる */
function wireWheelGuard() {
  for (const id of ["loa", "gt", "hours"]) {
    $(id).addEventListener("wheel", () => $(id).blur(), { passive: true });
  }
}

/* 帯の色。入航予定の最後まで出すと相異なる制約が80件を超え、全体で通し番号を
   振ると10色では1色あたり8件が重なって別の船が同色になる。帯は暦日ごとに
   切れるので（bandsFor が日単位）、色も日ごとに振り直す。
   混雑日は1日で10本を超えることがあるが、時刻順に振るので色が一巡する頃には
   最初の帯はとうに過ぎており、同色どうしが横に並ぶことはない（実データ10日で
   「同色かつ時間が重なる組」は0件）。よって10色で足りる。
   キーは 日付|制約 だが、data-key 属性は生の制約キーのまま（ハイライトの
   連動は日をまたいで効かせる必要がある） */
function colorKey(date, key) {
  return `${dayKey(date)}|${key}`;
}

function assignColors(data) {
  COLORS = new Map();
  for (const { date, lookup } of byDayOf(data)) {
    let i = 0;
    for (const s of [...lookup.keys()].sort((a, b) => a - b).map((k) => lookup.get(k))) {
      for (const b of s.blockers || []) {
        const ck = colorKey(date, b.key);
        if (!COLORS.has(ck)) COLORS.set(ck, PALETTE[i++ % PALETTE.length]);
      }
    }
  }
}

// ---------------------------------------------------------------- 描画
function render(data) {
  $("result").hidden = false;

  const cls = data.vesselClass;
  const klass = cls === "管制船舶" ? "controlled"
              : cls === "管制対象船舶" ? "subject" : "exempt";
  // 基準表の区分は基準表で判定したときだけ出す。信号で判定した船に出すと、
  // 引いてもいない表で判定したように読める（非管制船は基準表を引かない）
  const useTable = data.mode === "interval";
  $("badges").innerHTML = [
    `<span class="badge ${klass}">${cls}</span>`,
    useTable && data.category
      ? `<span class="badge">基準表 ${escapeHtml(data.category)}</span>` : "",
    data.mode === "signal" ? `<span class="badge">信号による判定</span>` : "",
    useTable ? `<span class="badge">基準表による判定</span>` : "",
    rangeBadge(data),
  ].filter(Boolean).join("");

  // 区分の根拠は注意ではなく説明なので、注意（黄色）とは別の見た目で出す
  const basis = data.vesselClassReason
    ? `<div class="basis">区分の根拠: ${escapeHtml(data.vesselClassReason)}</div>` : "";
  const warn = [];
  if (useTable && data.categoryNote && !data.category) warn.push(data.categoryNote);
  (data.warnings || []).forEach((w) => warn.push(w));
  $("warnings").innerHTML = basis +
    warn.map((w) => `<div class="warn">${escapeHtml(w)}</div>`).join("") +
    // 切替予定表と読み比べる人向け。判定自体は真の管制時刻で行っている
    ((data.displacementNotes || []).length
      ? `<p class="note">切替予定表の表示ずれ（同時刻取得が次の5分行へ押し出されたもの）：` +
        data.displacementNotes.map(escapeHtml).join(" ／ ") + `</p>`
      : "");

  if (!data.slots || !data.slots.length) {
    for (const id of ["tlfilter", "legend"]) $(id).innerHTML = "";
    $("timeline").innerHTML = `<p class="empty">判定できるスロットがありません。</p>`;
    return;
  }

  // 絞り込みは判定をまたいで保つ。既定が1000行を超えるので、絞ってから
  // 諸元を変えるたびにフルリストへ戻されると探し直しになる
  WORD = wordingFor(data);
  drawFilter(data);
  drawTimeline(data);
  drawLegend(data);
  wireHighlighting();
}

/* スロットを暦日ごとに束ねる。lookup は スロット番号(0..143) -> スロット */
function byDayOf(data) {
  const byDay = new Map();
  data.slots.forEach((s, i) => {
    const d = new Date(s.when);
    const k = dayKey(d);
    if (!byDay.has(k)) byDay.set(k, { date: d, lookup: new Map() });
    byDay.get(k).lookup.set(slotIndex(d), { ...s, date: d, index: i });
  });
  return [...byDay.values()];
}

/* 絞り込みと日付ジャンプ。入航予定の最後まで出すと3万px を超え、
   70vh の枠だと50画面ぶん流すことになる。全部を読ませる想定ではなく、
   上端で直近を見て、絞り込みで窓を探し、日付で飛ぶ、という使い方をする */
function drawFilter(data) {
  const filters = [["all", "すべて"], ["ok", `${WORD.can}のみ`]]
    .map(([v, t]) => `<button type="button" class="chipbtn` +
      `${TLFILTER === v ? " active" : ""}" data-f="${v}">${t}</button>`).join("");

  // 絞り込みで1枠も残らない日は drawTimeline が丸ごと飛ばすので、
  // 飛べない日のチップは出さない
  const onlyOk = TLFILTER === "ok";
  const days = byDayOf(data).filter(({ lookup }) =>
    !onlyOk || [...lookup.values()].some((s) => s.allowed));
  const jumps = days.length < 2 ? "" :
    `<span class="chipgap"></span>` + days.map(({ date }) =>
      `<button type="button" class="chipbtn day" data-day="${dayKey(date)}">` +
      `${dayLabel(date)}</button>`).join("");

  $("tlfilter").innerHTML = filters + jumps;
  $("tlfilter").querySelectorAll(".chipbtn[data-f]").forEach((el) => {
    el.addEventListener("click", () => {
      if (TLFILTER === el.dataset.f) return;
      TLFILTER = el.dataset.f;
      drawFilter(data);
      drawTimeline(data);
      wireHighlighting();
    });
  });
  $("tlfilter").querySelectorAll(".chipbtn[data-day]").forEach((el) => {
    el.addEventListener("click", () => {
      const head = $("timeline").querySelector(`[data-day="${cssEscape(el.dataset.day)}"]`);
      const scroller = $("timeline").querySelector(".vscroll");
      if (!head || !scroller) return;
      // .vday-head は position:sticky なので scrollIntoView に任せると、
      // stuck状態を経由した見出しへ戻る（過去日へジャンプする）ときだけ
      // 距離0と誤判定されて動かないことがある。差分を自分で計算して
      // scrollTo するとどちら向きでも正しく動く
      const delta = head.getBoundingClientRect().top - scroller.getBoundingClientRect().top;
      scroller.scrollTo({ top: scroller.scrollTop + delta, behavior: "smooth" });
    });
  });
}

/* 連続する同一制約をまとめて帯にする */
function bandsFor(lookup) {
  const runs = [];
  const active = new Map();
  for (let i = 0; i <= SLOTS_PER_DAY; i++) {
    const s = i < SLOTS_PER_DAY ? lookup.get(i) : null;
    const list = s && !s.allowed ? (s.blockers || []) : [];
    const keys = new Set(list.map((b) => b.key));

    for (const [k, run] of [...active]) {
      if (!keys.has(k)) { run.end = i; runs.push(run); active.delete(k); }
    }
    for (const b of list) {
      if (!active.has(b.key)) {
        active.set(b.key, { key: b.key, blocker: b, start: i, end: i + 1 });
      }
    }
  }
  // 重ならないようレーンに割り振る
  runs.sort((a, b) => a.start - b.start || a.end - b.end);
  const laneEnd = [];
  for (const r of runs) {
    let lane = laneEnd.findIndex((e) => e <= r.start);
    if (lane < 0) { lane = laneEnd.length; laneEnd.push(0); }
    laneEnd[lane] = r.end;
    r.lane = lane;
  }
  return runs;
}

/* 帯は run 先頭の制約を持つが、run の途中で先船／後船が入れ替わることがある。
   judge の役割は自船の時刻が相手の前か後かで決まり（judge.py の gap の符号）、
   相手の管制時刻をまたぐ不可区間はひと続きの run になる。キーは 船名@時刻 で
   両側とも同じなので bandsFor は1本にまとめる。基準表は非対称だから必要間隔は
   途中で変わりうる。先頭の値だけ出すと嘘になるので run 全体から集める */
function runFacts(lookup, r) {
  const req = new Set(), role = new Set();
  for (let i = r.start; i < r.end; i++) {
    for (const b of (lookup.get(i) || {}).blockers || []) {
      if (b.key !== r.key) continue;
      if (b.required) req.add(b.required);
      if (b.role) role.add(b.role);
    }
  }
  return { req: [...req].sort((a, b) => a - b), role: [...role] };
}

function slotRow(s, row) {
  const cl = [s.allowed ? "ok" : "ng", s.estimated ? "est" : ""].join(" ");
  const label = (s.allowed ? WORD.can : WORD.cannot) + (s.estimated ? "（推定）" : "");
  const tip = `${hhmm(s.date)} ${label}` +
    (s.reasons && s.reasons.length ? `\n${s.reasons.join("\n")}` : "");
  return `<div class="vrow ${cl}" style="grid-row:${row}" data-i="${s.index}" ` +
    keysAttr(s) + `title="${escapeAttr(tip)}">` +
    `<span class="vtime">${hhmm(s.date)}</span>` +
    `<span class="vstat"><i class="vdot"></i>${label}</span></div>`;
}

/* ハイライトの索引は data-keys を持つ要素から作るので、制約の無い枠には付けない。
   入航予定の最後まで出すと1000行を超え、可の行まで拾うと索引が無駄に膨らむ */
function keysAttr(s) {
  const keys = (s.blockers || []).map((b) => b.key).join("|");
  return keys ? `data-keys="${escapeAttr(keys)}" ` : "";
}

/* 絞り込みで消した不可枠。空白期間そのものが見えなくなるのを防ぐ */
function gapRow(row, n) {
  return `<div class="vgap" style="grid-row:${row}">` +
    `⋯ ${n * 10}分（${n}${WORD.unit}）${WORD.cannot}</div>`;
}

/* 実データと推定の境界。CSSのcontentではなくJSから出すので文言を変えられる */
function hzRow(row) {
  return `<div class="vhz" style="grid-row:${row}"><span>実データここまで</span></div>`;
}

/* 縦タイムライン（メイン）。列＝時刻/状態/制約レーン、行＝スロット。
   「何時に取れる→その後どうなる→なんで取れない」を上から順に読み下せる */
function drawTimeline(data) {
  const horizon = data.actualHorizon ? new Date(data.actualHorizon) : null;
  const onlyOk = TLFILTER === "ok";
  let hzDone = false;
  let emitted = 0;
  let html = "";

  for (const { date, lookup } of byDayOf(data)) {
    // 取得可のみ表示のときは帯も出ない（帯は不可枠にしか付かない）
    const runs = onlyOk ? [] : bandsFor(lookup);
    const lanes = runs.length ? Math.max(...runs.map((r) => r.lane)) + 1 : 0;

    // スロット番号と grid の行番号は一致しない。存在しない枠を詰めるうえ、
    // 区切り行が割り込む。先に行を確定させてから帯を載せる
    const rowOf = new Map();
    let parts = "";
    let row = 0;
    let skipped = 0;

    for (const i of [...lookup.keys()].sort((a, b) => a - b)) {
      const s = lookup.get(i);
      if (onlyOk && !s.allowed) { skipped++; continue; }
      if (skipped) { parts += gapRow(++row, skipped); skipped = 0; }
      if (horizon && !hzDone && s.date > horizon) {
        hzDone = true;
        if (emitted) parts += hzRow(++row);   // 先頭に来るなら引く意味がない
      }
      rowOf.set(i, ++row);
      parts += slotRow(s, row);
      emitted++;
    }
    if (skipped) parts += gapRow(++row, skipped);
    if (!row) continue;

    for (const r of runs) {
      const from = rowOf.get(r.start);
      const to = rowOf.get(r.end - 1);
      if (!from || !to) continue;
      const b = r.blocker;
      const color = COLORS.get(colorKey(date, b.key)) || "#e2e8f0";
      // 必要間隔は基準表による判定（vessel）にしかない。信号側は label のみ
      const f = runFacts(lookup, r);
      const label = b.kind === "vessel"
        ? `${b.label}${f.req.length ? ` 必要間隔 ${f.req.join("〜")}分` : ""}`
        : b.label;
      const tip = [
        b.detail || label,
        f.role.length > 1 ? `この区間で ${f.role.join("→")} が入れ替わります` : "",
      ].filter(Boolean).join("\n");
      // 帯が細いと名前が折り返すので、帯の高さに収まる行数までを出す。
      // 行は最低 ROW_PX あるので、この見積もりより多く入ることはあっても
      // 途中の行が半分だけ見えることはない
      const lines = Math.max(1, Math.floor(
        ((to - from + 1) * ROW_PX - BAND_PAD_PX) / BAND_LINE_PX));
      // 色は background-color で入れる。background でまとめて書くと
      // .vband.est の網掛け (background-image) まで消してしまう
      parts += `<div class="vband ${b.estimated ? "est" : ""}" ` +
        `style="grid-row:${from}/${to + 1};grid-column:${3 + r.lane};` +
        `background-color:${color}" data-key="${escapeAttr(b.key)}" ` +
        `title="${escapeAttr(tip)}">` +
        `<span style="-webkit-line-clamp:${lines}">${escapeHtml(label)}</span></div>`;
    }

    // 帯が無い日でも最後に伸びる列を置く。これが無いとグリッドが
    // 時刻＋状態ぶんの幅しか持たず、行が左端に固まって見える
    const cols = `var(--w-time) var(--w-stat) ` +
      (lanes ? `repeat(${lanes}, minmax(var(--w-lane), 1fr))` : `1fr`);
    // data-day は日付チップの飛び先
    html += `<div class="vday-head" data-day="${dayKey(date)}">${dayLabel(date)}</div>` +
      `<div class="vtl" style="grid-template-columns:${cols}">${parts}</div>`;
  }

  $("timeline").innerHTML = html
    ? `<div class="vscroll">${html}</div>`
    : `<p class="empty">${WORD.empty}「すべて」に戻すと理由を確認できます。</p>`;
}

/* 表示範囲は既定で入航予定の最後までとなり長さが可変なので、実際に何時から
   何時までを描いたのかを出す。data.start/end は要求した範囲で、10分境界への
   丸めぶん実際の行とずれるため、描いた行そのものから取る */
function rangeBadge(data) {
  const s = data.slots || [];
  if (!s.length) return "";
  const from = new Date(s[0].when);
  const to = new Date(s[s.length - 1].when);
  const hours = Math.round((to - from) / 36e5);
  const span = hours >= 48 ? `${Math.floor(hours / 24)}日間` : `${hours}時間`;
  return `<span class="badge range">${dayLabel(from)} ${hhmm(from)} 〜 ` +
    `${dayLabel(to)} ${hhmm(to)}（${span}）</span>`;
}

function drawLegend(data) {
  const items = [
    ["ok", "可"],
    ["ng", "不可"],
    ["eok", "推定で可"],
    ["eng", "推定で不可"],
  ];
  let html = items
    .map(([c, t]) => `<span><i class="swatch ${c}"></i>${t}</span>`)
    .join("");
  if (data.actualHorizon) {
    const h = new Date(data.actualHorizon);
    html += `<span>「実データここまで」より下（${dayLabel(h)} ${hhmm(h)} 以降）は` +
      `信号切替予定表の範囲外のため推定</span>`;
  }
  $("legend").innerHTML = html;
}

/* 帯と縦の行を相互にハイライトする。
   セレクタを属性だけに緩めてあるので、描画側が data-key/data-keys を
   付けてさえいれば結線のコードを足さなくてよい。
   要素ごとに結線すると、入航予定の最後まで出したとき1000本を超える
   リスナーになり、ホバーのたびに全文書を走査することになる。
   #timeline へ一度だけ委譲し、key から要素を引く索引を描画後に作る
   （mouseenter/mouseleave はバブルしないので mouseover/mouseout を使う）。 */
function indexHighlights() {
  HL = new Map();
  const add = (k, el) => {
    if (!HL.has(k)) HL.set(k, []);
    HL.get(k).push(el);
  };
  const root = $("timeline");
  root.querySelectorAll("[data-key]").forEach((el) => add(el.dataset.key, el));
  root.querySelectorAll("[data-keys]").forEach((el) => {
    (el.dataset.keys || "").split("|").filter(Boolean).forEach((k) => add(k, el));
  });
}

function setHi(key, on) {
  (HL.get(key) || []).forEach((n) => n.classList.toggle("hi", on));
}

function keysOf(el) {
  if (!el) return [];
  if (el.dataset.key) return [el.dataset.key];
  return (el.dataset.keys || "").split("|").filter(Boolean);
}

function wireHighlighting() {
  indexHighlights();
  const root = $("timeline");
  if (root.dataset.wired) return;              // 委譲なので一度張れば足りる
  root.dataset.wired = "1";
  const pick = (ev) => ev.target.closest("[data-key],[data-keys]");
  root.addEventListener("mouseover", (ev) => {
    const el = pick(ev);
    if (el && !el.contains(ev.relatedTarget)) keysOf(el).forEach((k) => setHi(k, true));
  });
  root.addEventListener("mouseout", (ev) => {
    const el = pick(ev);
    if (el && !el.contains(ev.relatedTarget)) keysOf(el).forEach((k) => setHi(k, false));
  });
  root.addEventListener("click", (ev) => {
    // 帯は行の上に重なっている。スマホ幅では行の半分近くを帯が覆うので、
    // 帯を押したときはその下にある行を選ぶ（日付見出しの下に隠れた行まで
    // 拾わないよう、帯を押したときに限る）
    const row = ev.target.closest(".vrow[data-i]") ||
      (ev.target.closest(".vband")
        ? document.elementsFromPoint(ev.clientX, ev.clientY)
          .find((n) => n.matches(".vrow[data-i]"))
        : null);
    if (row) showDetail(Number(row.dataset.i), row);
  });
}

// ------------------------------------------------------------------ タブ切替
function wireTabs() {
  const tabs = [...document.querySelectorAll("#tabs .tab")];
  tabs.forEach((btn) => {
    btn.addEventListener("click", () => {
      tabs.forEach((b) => {
        b.classList.toggle("active", b === btn);
        if (b === btn) b.setAttribute("aria-current", "page");
        else b.removeAttribute("aria-current");
      });
      for (const b of tabs) $(`tab-${b.dataset.tab}`).hidden = b !== btn;
      if (btn.dataset.tab === "table") loadIntervalTable();
    });
  });
}

// -------------------------------------------------------------- 管制間隔基準表
async function loadIntervalTable() {
  if (IVTABLE) return;                       // 同梱データなので取り直さない
  try {
    IVTABLE = await (await fetch("api/table")).json();
  } catch (err) {
    $("ivTable").innerHTML =
      `<p class="error" role="alert">基準表を取得できませんでした: ${escapeHtml(String(err))}</p>`;
    return;
  }
  drawIntervalTable(IVTABLE);
}

/* セルの色分け。必要な間隔が長いほど濃くする */
function ivClass(cell) {
  if (cell.minutes === null) return "iv-free";
  if (cell.minutes <= 10) return "iv-m10";
  if (cell.minutes <= 30) return "iv-m30";
  if (cell.minutes <= 40) return "iv-m40";
  if (cell.minutes <= 50) return "iv-m50";
  if (cell.minutes <= 60) return "iv-m60";
  return "iv-m80";
}

/* group が同じ連続区間をまとめる（見出しの結合に使う） */
function runsOfGroup(items) {
  const runs = [];
  items.forEach((it, i) => {
    const last = runs[runs.length - 1];
    if (last && last.group === it.group) last.span++;
    else runs.push({ group: it.group, span: 1, start: i });
  });
  return runs;
}

function drawIntervalTable(t) {
  $("ivFreeGap").textContent = t.freeGapMinutes;

  const colRuns = runsOfGroup(t.cols);
  let html = `<table class="iv"><thead><tr>` +
    `<th class="iv-corner" colspan="2" rowspan="2">先船 ＼ 後船</th>` +
    colRuns.map((r) => `<th class="iv-group" colspan="${r.span}">${escapeHtml(r.group)}</th>`)
      .join("") + `</tr><tr>` +
    t.cols.map((c, i) =>
      `<th class="iv-collabel" data-c="${i}"><span>${escapeHtml(c.label)}</span></th>`)
      .join("") + `</tr></thead><tbody>`;

  const rowRuns = runsOfGroup(t.rows);
  const groupAt = new Map(rowRuns.map((r) => [r.start, r]));

  t.rows.forEach((r, ri) => {
    const run = groupAt.get(ri);
    html += `<tr data-r="${ri}">`;
    if (run) {
      html += `<th class="iv-group iv-rowgroup" rowspan="${run.span}">` +
        `<span>${escapeHtml(run.group)}</span></th>`;
    }
    html += `<th class="iv-rowlabel" data-r="${ri}">${escapeHtml(r.label)}</th>`;
    t.cells[ri].forEach((cell, ci) => {
      const need = cell.minutes === null ? "間隔規制なし" : `${cell.minutes}分以上`;
      const note = cell.note ? `\n※${cell.note} ${t.noteText[String(cell.note)]}` : "";
      const tip = `先船 ${r.group}「${r.label}」\n後船 ${t.cols[ci].group}「${t.cols[ci].label}」\n${need}${note}`;
      html += `<td class="iv-cell ${ivClass(cell)}" data-r="${ri}" data-c="${ci}" ` +
        `title="${escapeAttr(tip)}">` +
        `${escapeHtml(cell.minutes === null ? "free" : String(cell.minutes))}` +
        (cell.note ? `<sup>※${cell.note}</sup>` : "") + `</td>`;
    });
    html += `</tr>`;
  });
  html += `</tbody></table>`;
  $("ivTable").innerHTML = html;

  $("ivLegend").innerHTML = [
    ["iv-free", "規制なし"],
    ["iv-m10", "10分"],
    ["iv-m30", "30分"],
    ["iv-m40", "40分"],
    ["iv-m50", "50分"],
    ["iv-m60", "60分"],
    ["iv-m80", "80分"],
  ].map(([c, label]) =>
    `<span><i class="swatch ${c}"></i>${label}</span>`).join("");

  $("ivNotes").innerHTML = Object.keys(t.noteText).sort()
    .map((k) => `<p class="note">※${k}　${escapeHtml(t.noteText[k])}</p>`).join("");

  wireIvCrosshair();
}

/* 24行×21列は目で追いにくいので、行と列を十字に光らせる */
function wireIvCrosshair() {
  const tbl = $("ivTable").querySelector("table.iv");
  if (!tbl) return;
  const clear = () => tbl.querySelectorAll(".xr, .xc")
    .forEach((n) => n.classList.remove("xr", "xc"));

  tbl.addEventListener("mouseover", (ev) => {
    const td = ev.target.closest(".iv-cell");
    clear();
    if (!td) return;
    const { r, c } = td.dataset;
    tbl.querySelectorAll(`[data-r="${r}"]`).forEach((n) => n.classList.add("xr"));
    tbl.querySelectorAll(`[data-c="${c}"]`).forEach((n) => n.classList.add("xc"));
  });
  tbl.addEventListener("mouseleave", clear);
}

// ---------------------------------------------------------------- 根拠表示
function showDetail(index, el) {
  const s = LAST.slots[index];
  document.querySelectorAll(".selected").forEach((n) => n.classList.remove("selected"));
  el.classList.add("selected");

  const when = new Date(s.when);
  let html = `<p class="note"><strong>${dayLabel(when)} ${hhmm(when)}</strong> — ` +
    `${s.allowed ? WORD.can : WORD.cannot}${s.estimated ? "（推定）" : ""}</p>`;

  if (s.reasons && s.reasons.length) {
    html += `<ul>` + s.reasons.map((r) => `<li>${escapeHtml(r)}</li>`).join("") + `</ul>`;
  }

  if (s.checks && s.checks.length) {
    html += `<table><thead><tr>
        <th>関係</th><th>相手船</th><th>時刻</th><th>間隔</th>
        <th>必要</th><th>基準表</th><th>判定</th></tr></thead><tbody>`;
    const sorted = [...s.checks].sort((a, b) => Number(a.ok) - Number(b.ok));
    for (const c of sorted) {
      html += `<tr class="${c.ok ? "" : "bad"}">
        <td>${escapeHtml(c.role)}</td>
        <td>${escapeHtml(c.other)}</td>
        <td>${hhmm(new Date(c.otherWhen))}</td>
        <td>${c.gap}分</td>
        <td>${c.required ? c.required + "分" : "―"}</td>
        <td>${escapeHtml(c.cell || "―")}</td>
        <td>${c.ok ? "○" : "×"}</td></tr>`;
    }
    html += `</tbody></table>`;
    html += `<p class="note">「基準表」欄は 表[先船の行][後船の列] のセル値です。` +
      `free※1 は先船後船とも金の場合30分、10※2・10※3 は同時刻に複数隻可を表します。</p>`;
  } else if (!s.reasons || !s.reasons.length) {
    html += `<p class="empty">前後80分以内に関係する船がありません。</p>`;
  }

  $("detailBody").innerHTML = html;
  $("detail").hidden = false;
  // タイムラインは70vhの枠で数万px 流れるので、下まで送った状態で行を押すと
  // このパネルは画面の外にある。nearest なら既に見えているときは動かない
  $("detail").scrollIntoView({ block: "nearest", behavior: "smooth" });
}

// ---------------------------------------------------------------- ユーティリティ
function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
const escapeAttr = escapeHtml;
function cssEscape(s) {
  return String(s).replace(/["\\]/g, "\\$&");
}

init();
