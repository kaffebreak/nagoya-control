"use strict";

const $ = (id) => document.getElementById(id);
const WD = ["日", "月", "火", "水", "木", "金", "土"];
const SLOTS_PER_DAY = 144;          // 10分 × 144 = 24時間

// 帯の色。制約ごとに固定で割り当てる
const PALETTE = [
  "#f3c7c2", "#cfe0f5", "#f7e0b0", "#d4e8cf", "#e2d3ef",
  "#f9d5e5", "#cfe9e7", "#e8dfc8", "#dcd6f0", "#f0dcc8",
];

let META = null;
let LAST = null;
let COLORS = new Map();             // blocker key -> color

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
    return;
  }
  syncRoutes();
  $("kind").addEventListener("change", syncRoutes);
  $("form").addEventListener("submit", onSubmit);

  const t = META.table;
  $("meta").textContent =
    `管制間隔基準表 ${t.rows}行 × ${t.cols}列（${t.cells}セル）を使用。` +
    `管制は10分単位でのみ取得できます。`;
}

function syncRoutes() {
  const kind = $("kind").value;
  const routes = ((META && META.routesByKind) || {})[kind] || [];
  $("route").innerHTML = routes.map((r) => `<option>${r}</option>`).join("");
  $("berthHint").textContent = kind === "移動" ? "（例 W57→I-6）" : "";
  if (kind === "移動" && !$("berth").value.includes("→")) $("berth").value = "W57→I-6";
  if (kind !== "移動" && $("berth").value.includes("→")) $("berth").value = "W78";
}

// ---------------------------------------------------------------- 判定要求
async function onSubmit(ev) {
  ev.preventDefault();
  const btn = $("go");
  btn.disabled = true;
  btn.textContent = "判定中…";
  $("detail").hidden = true;

  const body = {
    kind: $("kind").value,
    route: $("route").value,
    berth: $("berth").value.trim(),
    loa: Number($("loa").value),
    grossTons: Number($("gt").value),
    isTanker: $("tanker").checked,
    hours: Number($("hours").value),
  };

  try {
    const res = await fetch("api/judge", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (!res.ok) throw new Error(await res.text());
    LAST = await res.json();
    assignColors(LAST);
    render(LAST);
  } catch (err) {
    $("result").hidden = false;
    $("timeline").innerHTML =
      `<p class="empty">判定に失敗しました: ${escapeHtml(String(err))}</p>`;
  } finally {
    btn.disabled = false;
    btn.textContent = "判定する";
  }
}

function assignColors(data) {
  COLORS = new Map();
  let i = 0;
  for (const s of data.slots || []) {
    for (const b of s.blockers || []) {
      if (!COLORS.has(b.key)) COLORS.set(b.key, PALETTE[i++ % PALETTE.length]);
    }
  }
}

// ---------------------------------------------------------------- 描画
function render(data) {
  $("result").hidden = false;

  const cls = data.vesselClass;
  const klass = cls === "管制船舶" ? "controlled"
              : cls === "管制対象船舶" ? "subject" : "exempt";
  $("badges").innerHTML = [
    `<span class="badge ${klass}">${cls}</span>`,
    data.category ? `<span class="badge">基準表 ${escapeHtml(data.category)}</span>` : "",
    data.mode === "signal" ? `<span class="badge">信号による判定</span>` : "",
    data.mode === "interval" ? `<span class="badge">基準表による判定</span>` : "",
  ].filter(Boolean).join("");

  const warn = [];
  if (data.vesselClassReason) warn.push(`区分の根拠: ${data.vesselClassReason}`);
  if (data.categoryNote && !data.category) warn.push(data.categoryNote);
  (data.warnings || []).forEach((w) => warn.push(w));
  $("warnings").innerHTML =
    warn.map((w) => `<div class="warn">${escapeHtml(w)}</div>`).join("");

  if (!data.slots || !data.slots.length) {
    $("timeline").innerHTML = `<p class="empty">判定できるスロットがありません。</p>`;
    $("legend").innerHTML = "";
    $("blockers").hidden = true;
    return;
  }

  drawTimeline(data);
  drawLegend(data);
  drawBlockerList(data);
  wireHighlighting();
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

function drawTimeline(data) {
  const byDay = new Map();
  data.slots.forEach((s, i) => {
    const d = new Date(s.when);
    const k = dayKey(d);
    if (!byDay.has(k)) byDay.set(k, { date: d, lookup: new Map() });
    byDay.get(k).lookup.set(slotIndex(d), { ...s, date: d, index: i });
  });

  const total = data.slots.length;
  const ok = data.slots.filter((s) => s.allowed).length;
  const estOk = data.slots.filter((s) => s.allowed && s.estimated).length;
  let html = `<p class="note">${total} スロット中 <strong>${ok}</strong> スロットが可` +
    (estOk ? `（うち ${estOk} は推定）` : "") + `</p>`;

  const horizon = data.actualHorizon ? new Date(data.actualHorizon) : null;

  for (const { date, lookup } of byDay.values()) {
    const runs = bandsFor(lookup);
    const lanes = runs.length ? Math.max(...runs.map((r) => r.lane)) + 1 : 0;

    let parts = "";
    for (let h = 0; h < 24; h++) {
      parts += `<div class="hl" style="grid-column:${h * 6 + 1}/span 6">${pad(h)}</div>`;
    }
    for (let i = 0; i < SLOTS_PER_DAY; i++) {
      const s = lookup.get(i);
      if (!s) { parts += `<div class="cell none" style="grid-column:${i + 1}"></div>`; continue; }
      const cl = [s.allowed ? "ok" : "ng", s.estimated ? "est" : ""].join(" ");
      const keys = (s.blockers || []).map((b) => b.key).join("|");
      const tip = `${hhmm(s.date)} ${s.allowed ? "可" : "不可"}` +
        (s.estimated ? "（推定）" : "") +
        (s.reasons && s.reasons.length ? `\n${s.reasons.join("\n")}` : "");
      parts += `<button class="cell ${cl}" style="grid-column:${i + 1}" ` +
        `data-i="${s.index}" data-keys="${escapeAttr(keys)}" ` +
        `title="${escapeAttr(tip)}"></button>`;
    }
    for (const r of runs) {
      const b = r.blocker;
      const color = COLORS.get(b.key) || "#e5e7eb";
      const label = b.kind === "vessel"
        ? `${b.label}${b.required ? ` ${b.required}分` : ""}`
        : b.label;
      parts += `<div class="band ${b.estimated ? "est" : ""}" ` +
        `style="grid-column:${r.start + 1}/span ${r.end - r.start};` +
        `grid-row:${3 + r.lane};background:${color}" ` +
        `data-key="${escapeAttr(b.key)}" title="${escapeAttr(b.detail || label)}">` +
        `${escapeHtml(label)}</div>`;
    }
    // 実データと推定の境界
    if (horizon && dayKey(horizon) === dayKey(date)) {
      const col = Math.min(SLOTS_PER_DAY, slotIndex(horizon) + 1);
      parts += `<div class="horizon" style="grid-column:${col + 1};` +
        `grid-row:1/${3 + Math.max(lanes, 1)}"></div>`;
    }

    html += `<div class="day">
      <div class="day-head">${dayLabel(date)}</div>
      <div class="scroller"><div class="tl">${parts}</div></div>
    </div>`;
  }

  $("timeline").innerHTML = html;
  $("timeline").querySelectorAll(".cell[data-i]").forEach((el) => {
    el.addEventListener("click", () => showDetail(Number(el.dataset.i), el));
  });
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
    html += `<span>破線より右（${dayLabel(h)} ${hhmm(h)} 以降）は` +
      `信号切替予定表の範囲外のため推定</span>`;
  }
  $("legend").innerHTML = html;
}

/* 何がどれだけ塞いでいるかの一覧 */
function drawBlockerList(data) {
  const agg = new Map();
  for (const s of data.slots) {
    if (s.allowed) continue;
    for (const b of s.blockers || []) {
      if (!agg.has(b.key)) agg.set(b.key, { b, count: 0, first: s.when, last: s.when });
      const e = agg.get(b.key);
      e.count++;
      e.last = s.when;
    }
  }
  if (!agg.size) {
    $("blockers").hidden = false;
    $("blockersBody").innerHTML =
      `<p class="empty">この期間に判定を妨げる制約はありません。</p>`;
    return;
  }
  const rows = [...agg.values()].sort((a, b) => b.count - a.count);
  let html = `<table><thead><tr>
      <th>制約</th><th>内容</th><th>影響区間</th><th>不可スロット</th></tr></thead><tbody>`;
  for (const { b, count, first, last } of rows) {
    const color = COLORS.get(b.key) || "#e5e7eb";
    const what = b.kind === "vessel"
      ? `${escapeHtml(b.role)} ${escapeHtml(b.sub || "")}　${hhmm(new Date(b.when))}` +
        (b.required ? `　必要${b.required}分（基準表 ${escapeHtml(b.cell || "")}）` : "")
      : escapeHtml(b.detail || "");
    html += `<tr data-key="${escapeAttr(b.key)}">
      <td><i class="chip" style="background:${color}"></i>${escapeHtml(b.label)}` +
      (b.estimated ? "（推定）" : "") + `</td>
      <td>${what}</td>
      <td>${hhmm(new Date(first))}〜${hhmm(new Date(last))}</td>
      <td>${count}</td></tr>`;
  }
  html += `</tbody></table>`;
  $("blockersBody").innerHTML = html;
  $("blockers").hidden = false;
}

/* 帯・一覧・セルを相互にハイライトする */
function wireHighlighting() {
  const setHi = (key, on) => {
    document.querySelectorAll(`.band[data-key="${cssEscape(key)}"]`)
      .forEach((n) => n.classList.toggle("hi", on));
    document.querySelectorAll(`#blockers tr[data-key="${cssEscape(key)}"]`)
      .forEach((n) => n.classList.toggle("hi", on));
    document.querySelectorAll(".cell[data-keys]").forEach((n) => {
      if ((n.dataset.keys || "").split("|").includes(key)) n.classList.toggle("hi", on);
    });
  };

  document.querySelectorAll(".band[data-key], #blockers tr[data-key]").forEach((el) => {
    const key = el.dataset.key;
    el.addEventListener("mouseenter", () => setHi(key, true));
    el.addEventListener("mouseleave", () => setHi(key, false));
  });

  document.querySelectorAll(".cell[data-keys]").forEach((el) => {
    const keys = (el.dataset.keys || "").split("|").filter(Boolean);
    if (!keys.length) return;
    el.addEventListener("mouseenter", () => keys.forEach((k) => setHi(k, true)));
    el.addEventListener("mouseleave", () => keys.forEach((k) => setHi(k, false)));
  });
}

// ---------------------------------------------------------------- 根拠表示
function showDetail(index, el) {
  const s = LAST.slots[index];
  document.querySelectorAll(".cell.selected").forEach((n) => n.classList.remove("selected"));
  el.classList.add("selected");

  const when = new Date(s.when);
  let html = `<p class="note"><strong>${dayLabel(when)} ${hhmm(when)}</strong> — ` +
    `${s.allowed ? "取得可能" : "取得不可"}${s.estimated ? "（推定）" : ""}</p>`;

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
