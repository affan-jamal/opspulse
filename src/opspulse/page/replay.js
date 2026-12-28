// Plays run.json, which `opspulse prove --record` wrote. Nothing in this part is simulated.
import { BERRY, LILAC, PLUM, WOOL, calm, knit, loop, needle, sheet, stamps, stretch } from "./knit.js";

const MINUTE = 60; // so long the whole recording plays
const DAY = 86400e3;
const $ = (id) => document.getElementById(id);
const canvas = $("tape");
const day = (text) => Math.floor(Date.parse(text.slice(0, 10)) / DAY);
const moment = (text) => Date.parse(text + "Z") / DAY;
const written = (number) => new Date(Math.floor(number) * DAY).toLocaleDateString("en-GB", { day: "numeric", month: "long", year: "numeric", timeZone: "UTC" });
const count = (number) => number.toLocaleString("en-GB");

const run = await fetch("run.json").then((answer) => answer.json()).catch((problem) => {
  $("now").textContent = "The recording could not be loaded. Please reload the page.";
  throw problem;
});
const first = day(run.days[0][0]);
const length = day(run.days.at(-1)[0]) - first + 1;
const changes = new Array(length).fill(0);
for (const [date, number] of run.days) changes[day(date) - first] = number;
const end = run.events.at(-1)[0];

const PROBLEM = {
  429: "The shop is too busy. It waits as long as the shop asks.",
  500: "The shop’s server had an error. It waits, then asks again.",
  503: "The shop is down. It waits, then asks again.",
  timeout: "No answer in time. It asks again.",
  "connection lost": "The line was cut in the middle of an answer. It asks again.",
};
const SAYS = {
  start: () => "The program starts and looks up its place.",
  page: (upTo) => (upTo ? `Copied up to ${written(moment(upTo))}.` : "The shop has nothing new."),
  retry: (problem) => PROBLEM[problem],
  aside: () => "A broken order was set aside. The others go on.",
  repair: ([date]) => `The comparison repaired ${written(day(date))}.`,
  audit: () => "Both lists were compared.",
  kill: () => "Killed. The finished rows stay.",
  failed: () => "The shop failed too often. It stops here and starts again.",
  done: () => "Everything is copied.",
};

function stateAt(time) {
  const state = { partner: day(run.first_day), copied: null, kills: [], repaired: [], says: "The copy is empty. The shop has nine months of orders." };
  for (const [at, kind, value] of run.events) {
    if (at > time) break;
    if (kind === "page" && value) state.copied = moment(value);
    if (kind === "repair" && time - at < 4) state.repaired.push(day(value[0]));
    if (kind === "clock") state.partner = moment(value);
    if (kind === "kill") [state.killed, state.kills[state.kills.length]] = [at, state.copied ?? first];
    // The clock moves in the same instant as a kill, and the kill is what matters then.
    if (SAYS[kind]) state.says = SAYS[kind](value) ?? state.says;
  }
  return state;
}

// The dark shape is as wide as the time was busy. The small diamonds in it are only for beauty.
function chooseYarns(rows, daysARow, stitches) {
  const sums = Array.from({ length: rows }, (_, row) => changes.slice(row * daysARow, (row + 1) * daysARow).reduce((a, b) => a + b, 0));
  const most = Math.max(...sums), middle = (stitches - 1) / 2;
  return sums.map((sum, row) => {
    const reach = (sum / most) * (middle - 2);
    return Array.from({ length: stitches }, (_, i) => {
      const away = Math.abs(i - middle);
      if (away > middle - 1) return PLUM;
      if (away > reach) return away <= reach + 1 ? BERRY : WOOL;
      return (row + away) % 8 === 0 || (row - away) % 8 === 0 ? LILAC : PLUM;
    });
  });
}

// The whole cloth and its whole pattern are drawn once. Playing only uncovers them.
let view;
function measure() {
  const { wide, high, pen, scale } = stretch(canvas);
  const daysARow = wide < 660 ? 14 : 7, rows = Math.ceil(length / daysARow), pitch = wide / rows, stitch = pitch * 1.22, top = high * 0.07;
  const stitches = Math.floor((high * 0.74) / stitch - 1) | 1;
  const yarns = chooseYarns(rows, daysARow, stitches), stamp = stamps(pitch, stitch, scale);
  const [cloth, wool] = sheet(wide, high, scale), [pattern, dots] = sheet(wide, high, scale);
  dots.fillStyle = PLUM;
  yarns.forEach((row, r) =>
    row.forEach((colour, i) => {
      const y = top + (i + 0.5) * stitch;
      stamp(wool, r * pitch, y, colour);
      dots.beginPath();
      dots.arc((r + 0.5) * pitch, y, pitch * { [WOOL]: 0.07, [LILAC]: 0.14, [BERRY]: 0.2, [PLUM]: 0.27 }[colour], 0, 7);
      dots.fill();
    }),
  );
  view = { wide, high, pen, scale, daysARow, rows, pitch, stitch, top, stitches, yarns, cloth, pattern };
}

function draw(state, time) {
  const { wide, high, pen, scale, daysARow, rows, pitch, stitch, top, stitches, yarns, cloth, pattern } = view;
  const floor = top + stitches * stitch;
  const show = (picture, x, y, w, h) => w > 0 && h > 0 && pen.drawImage(picture, x * scale, y * scale, w * scale, h * scale, x, y, w, h);
  const at = (date) => (date === null ? 0 : date >= first + length - 1 ? rows : (date - first) / daysARow);
  const done = at(state.copied), row = Math.floor(done), x = row * pitch;
  // The week that is being knitted is only finished as far as the copy has come.
  const part = top + Math.round((done - row) * stitches) * stitch;
  pen.clearRect(0, 0, wide, high);
  show(pattern, x, 0, at(state.partner + 1) * pitch - x, high);
  show(cloth, 0, 0, x, high);
  pen.clearRect(x, top, pitch, part - top);
  show(cloth, x, top, pitch, part - top);

  // Every kill leaves a ring. Several in one week hang on each other.
  const ring = Math.max(2.6, Math.min(pitch * 0.46, 8)), hanging = {};
  pen.strokeStyle = PLUM;
  pen.lineWidth = Math.max(1.2, ring * 0.34);
  for (const date of state.kills) {
    const here = Math.min(rows - 1, Math.floor((date - first) / daysARow));
    const depth = (hanging[here] = (hanging[here] ?? -1) + 1);
    pen.beginPath();
    pen.ellipse((here + 0.5) * pitch, floor + ring * (0.7 + depth * 1.55), ring * 0.8, ring, 0, 0, 7);
    pen.stroke();
  }
  // A dot over the week in which the comparison just put something right.
  pen.fillStyle = BERRY;
  for (const date of state.repaired) {
    pen.beginPath();
    pen.arc((Math.floor((date - first) / daysARow) + 0.5) * pitch, top * 0.5, Math.max(3, Math.min(pitch * 0.35, top * 0.3)), 0, 7);
    pen.fill();
  }
  if (row >= rows) return;

  // When the program is killed the needles slip out, the open stitches stay, and the next start
  // picks them up again.
  const since = state.kills.length ? (time - state.killed) / 1.2 : 1;
  const out = since < 1 ? Math.sin(since * Math.PI) * high : 0, w = Math.max(4, pitch * 0.62);
  needle(pen, x + pitch * 0.35, part - stitch * 0.6 + out, high * 0.97 - pitch + out, w);
  needle(pen, x + pitch * 1.35, part + stitch * 0.6 - out, -high - out, w);
  for (let i = 0; i < stitches; i++) {
    const y = top + (i + 0.5) * stitch, made = y < part;
    loop(pen, x + pitch * (made ? 1.35 : 0.35), y, pitch, stitch, yarns[made ? row : Math.max(0, row - 1)][i]);
  }
}

// One piece of knitting per ordinary way. Where orders were wrong at the end, stitches are missing.
const WAYS = {
  "place-first": ["Writes down its place first, then saves the orders", "If it dies in between, those orders never arrive."],
  "place-last": ["Saves the orders first, then writes down its place", "If it dies in between, it copies them again, so no kill does lasting harm. But a broken order stops it until the shop has repaired it, and it never learns of deleted or secretly changed ones."],
};
function drawWays() {
  for (const [way, piece] of Object.entries(pieces)) {
    const { wide, high, pen, scale } = stretch(piece);
    const daysARow = wide < 660 ? 14 : 7, rows = Math.ceil(length / daysARow), pitch = wide / rows, stitches = Math.floor(high / (pitch * 1.22)) | 1, stitch = high / stitches;
    const yarns = chooseYarns(rows, daysARow, stitches), stamp = stamps(pitch, stitch, scale), holes = new Array(rows).fill(0);
    for (const [date, wrong] of run.ordinary[way].wrong_days) holes[Math.floor((day(date) - first) / daysARow)] += wrong;
    const worth = run.copied.orders / (rows * stitches); // so many orders are one stitch
    yarns.forEach((row, r) => {
      const missing = Math.min(stitches, Math.ceil(holes[r] / worth));
      row.forEach((colour, i) => {
        // Spread over the row, always the same way.
        if ((i * 7 + r * 5) % stitches >= missing) stamp(pen, r * pitch, (i + 0.5) * stitch, colour);
      });
    });
  }
}

// The busiest weeks once more, at the foot of the page, near enough to see the wool.
function closeUp() {
  const { wide, high, pen } = stretch($("near"));
  const pitch = Math.max(34, wide / 34), stitch = pitch * 1.22, { yarns, rows } = view;
  const across = Math.ceil(wide / pitch) + 1, from = Math.max(0, Math.min(rows - across, Math.round(rows * 0.61 - across / 2)));
  pen.fillStyle = "#1c063a";
  pen.fillRect(0, 0, wide, high);
  for (let r = 0; r < across; r++) {
    for (let i = 0; i * stitch < high; i++) knit(pen, r * pitch, (i + 0.5) * stitch, pitch, stitch, yarns[from + r]?.[i] ?? WOOL);
  }
}

let time = calm ? end : 0, playing = false, before = null, touched = calm;
function show() {
  const state = stateAt(time);
  draw(state, time);
  $("now").textContent = time >= end ? `Everything is copied after ${state.kills.length} kills.` : `${state.says} Kills so far: ${state.kills.length}.`;
  $("seek").value = (time / end) * 1000;
  $("seek").setAttribute("aria-valuetext", `${state.kills.length} times killed`);
  $("play").textContent = playing ? "Pause" : time >= end ? "Play again" : "Play";
}
function tick(now) {
  if (!playing) return;
  time = Math.min(end, time + (before === null ? 0 : Math.min(0.1, (now - before) / 1000) * (end / MINUTE)));
  before = now;
  if (time >= end) playing = false;
  show();
  requestAnimationFrame(tick);
}
function start() {
  if (time >= end) time = 0;
  [playing, before] = [true, null];
  requestAnimationFrame(tick);
}
$("play").onclick = () => ((touched = true), playing ? ((playing = false), show()) : start());
$("seek").oninput = (event) => {
  [playing, touched] = [false, true];
  time = (event.target.value / 1000) * end;
  show();
};
// It starts by itself when somebody gets there, and rests when nobody looks.
new IntersectionObserver(([entry]) => {
  if (touched) return;
  if (entry.isIntersecting && !playing && time < end) start();
  else if (!entry.isIntersecting) playing = false;
}, { threshold: 0.4 }).observe(canvas);

for (const spot of document.querySelectorAll("[data-kills]")) spot.textContent = run.kills;
for (const spot of document.querySelectorAll("[data-orders]")) spot.textContent = count(run.copied.orders);
const wrongRows = Object.values(run.different).reduce((a, b) => a + b), allRows = Object.values(run.copied).reduce((a, b) => a + b);
const failures = Object.values(run.problems).reduce((a, b) => a + b);
$("result").textContent = `The shop failed ${count(failures)} times. On top of that it deleted, secretly changed and brought back orders, and ${count(run.repaired.removed + run.repaired.corrected + run.repaired.added)} repairs put that right. At the end all ${count(allRows)} rows were compared. Rows that differ: ${wrongRows}.`;

const pieces = {};
for (const [way, [title, why]] of Object.entries(WAYS)) {
  const { wrong_orders: wrong, kills_that_left_half_orders: half, kills } = run.ordinary[way], box = document.createElement("div");
  box.innerHTML = `<canvas role="img" aria-label="A piece of knitting with holes"></canvas><h3>${title}</h3><p>${count(wrong)} orders wrong at the end. ${why}${half ? ` After ${half} of its ${kills} kills, the copy held orders without their products.` : ""}</p>`;
  $("ways").append(box);
  pieces[way] = box.firstChild;
}

let width = 0;
new ResizeObserver(() => {
  if (width === innerWidth && view?.high === canvas.clientHeight) return;
  width = innerWidth;
  measure();
  show();
  drawWays();
  closeUp();
}).observe(canvas);
