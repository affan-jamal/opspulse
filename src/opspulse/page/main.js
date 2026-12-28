import { live } from "./mode.js";
import { stage, WORDS } from "./stage.js";
import { calm } from "./knit.js";

const $ = (id) => document.getElementById(id);
const OLD = 9; // seconds after which the warehouse's list closes on this page
const orders = (count) => (count === 1 ? "1 order" : `${count.toLocaleString("en-GB")} orders`);
const TROUBLES = { 429: "The shop is too busy", 500: "The shop’s server had an error", 503: "The shop is down", timeout: "The shop did not answer in time", "connection lost": "The line was cut in the middle of an answer" };

let engine, seen = null, found = { removed: 0, added: 0, corrected: 0 }, detail = "", retry = null, hovered = null, state = null, toldAt = 0, pulled = 0, wrongSince = new Map();
const cloth = stage($("cloth"), (ids) => (act(() => engine.pull(ids)), $("hint").classList.add("done")), (order) => ((hovered = order), speak()));

// What just happened, in one plain sentence.
const TELL = {
  kill: () => "You killed it in the middle of its work.",
  start: () => (["kill", "failed", "way"].includes(earlier) ? (state.way === "opspulse" ? "Started again, exactly where it stopped." : "Started again, at the place it had written down.") : null),
  pull(said) {
    pulled = (Date.now() - toldAt < 1500 ? pulled : 0) + said.orders; // one drag arrives in several parts
    return `You pulled out ${pulled === 1 ? "a stitch" : `${pulled} stitches`}. Nobody told the program.`;
  },
  shop: (said) => ({
    delete: "The shop deleted 8 orders and told nobody.",
    correct: "The shop changed 8 prices and told nobody.",
    break: "The next order has a price below zero. That cannot be right.",
    repaired: "The shop repaired the broken order.",
    fail: "Two out of three answers of the shop now go wrong.",
    recover: "The shop works again.",
  })[said.what],
  "set aside": () => "The broken order was set aside, with a ring around it. The others go on.",
  repair(said) {
    for (const what in found) found[what] += said[what] ?? 0;
  },
  audit() {
    const parts = [found.added && `${orders(found.added)} put back`, found.removed && `${orders(found.removed)} taken out`, found.corrected && `${orders(found.corrected)} corrected`].filter(Boolean);
    found = { removed: 0, added: 0, corrected: 0 };
    return parts.length ? `Both lists were compared: ${parts.join(", ")}.` : null;
  },
  failed: (said) => (state.way === "opspulse" ? "It gave up for now. The place is saved." : said.error.includes("price") ? "It crashed on the broken order. The rest of that page is lost." : "It gave up."),
  way: (said) => (said.way === "opspulse" ? "OpsPulse took over. It starts by comparing both lists." : "This script writes down its place first and saves the orders afterwards. Now kill it a few times."),
};
let earlier = null;

function speak() {
  if (!state) return;
  // The ordinary script writes down its place first, so what is on its way looks wrong for a moment.
  const ordinary = state.way === "ordinary", wrong = [...wrongSince.values()].filter((since) => !ordinary || Date.now() - since > 1500).length;
  const say = (text, bad = false) => {
    if ($("say").textContent !== text) $("say").textContent = text;
    $("say").classList.toggle("bad", bad);
  };
  if (state.lost) say("The page has lost its server. It keeps trying.", true);
  else if (!state.running) say(ordinary ? "The program is dead." : "The program is dead. The finished stitches stay.", true);
  else if (retry && Date.now() < retry.until) say(`${TROUBLES[retry.problem] ?? "The shop failed"}. Asking again in a moment.`, true);
  else if (wrong) say(ordinary ? `${orders(wrong)} ${wrong === 1 ? "is" : "are"} wrong, and nobody will ever notice.` : `${orders(wrong)} ${wrong === 1 ? "is" : "are"} wrong. Watch.`, true);
  else if (!wrongSince.size) say(state.count_set_aside ? "Both lists are the same, except for one broken order." : "Both lists are the same.");
  const word = (status) => (status ? WORDS[status] ?? status : "not there");
  $("detail").textContent = hovered && Date.now() - toldAt > 2500
    ? `Order ${hovered.id.slice(0, 8)}, ${new Date(hovered.at + (hovered.at.endsWith("Z") ? "" : "Z")).toLocaleDateString("en-GB", { day: "numeric", month: "long", timeZone: "UTC" })}. Shop: ${word(hovered.shop)}. Warehouse: ${word(hovered.copy)}.`
    : detail || `${orders(state.count_orders ?? 0)} copied so far${state.kills ? `, ${state.kills === 1 ? "one kill" : `${state.kills} kills`} survived` : ""}.`;
}

function changed(next) {
  const fresh = seen === null ? [] : next.events.filter((event) => event.n > seen);
  seen = Math.max(seen ?? 0, ...next.events.map((event) => event.n));
  state = next;
  wrongSince = new Map(next.orders.filter((order) => order.wrong).map(({ id }) => [id, wrongSince.get(id) ?? Date.now()]));
  for (const said of fresh) {
    const text = TELL[said.event]?.(said);
    if (text) [detail, toldAt] = [text, Date.now()];
    retry = said.event === "retry" ? { ...said, until: Date.now() + Math.max(900, said.wait * 1000) } : ["page", "audit", "kill"].includes(said.event) ? null : retry;
    if (!["retry", "page", "audit", "repair"].includes(said.event)) earlier = said.event;
  }
  cloth.update(next, fresh);
  if (hovered) hovered = next.orders.find((order) => order.id === hovered.id) ?? null;
  speak();
  $("fail").setAttribute("aria-pressed", String(!!next.failing));
  $("fail").textContent = next.failing ? "Let the shop work again" : "Make the shop fail";
  for (const input of document.getElementsByName("way")) if (document.activeElement !== input) input.checked = input.value === next.way;

  const closed = next.age === null || next.age > OLD || !next.age && next.age !== 0;
  $("list").classList.toggle("closed", closed);
  $("fresh").textContent = next.age == null ? "Closed: the copy was never complete." : closed ? `Closed: the copy is ${Math.round(next.age)} seconds old.` : `Open: checked ${next.age < 1.5 ? "a second" : `${Math.round(next.age)} seconds`} ago.`;
  const rows = next.shipping.map((order) => [order.order_id.slice(0, 8), new Date(order.promised_for + "T00:00:00Z").toLocaleDateString("en-GB", { day: "numeric", month: "long", timeZone: "UTC" }), `R$ ${Number(order.value).toFixed(2)}`]);
  const html = rows.map((row) => `<tr>${row.map((cell) => `<td>${cell}</td>`).join("")}</tr>`).join("");
  if ($("shipping").innerHTML !== html) $("shipping").innerHTML = html;
}

async function act(what) {
  try {
    await what();
  } catch (problem) {
    detail = `That did not work: ${problem.message}`;
    speak();
  }
}
const press = (action) => act(() => engine.do(action === "fail" && state.failing ? "recover" : action));
for (const button of document.querySelectorAll("[data-do]")) button.onclick = () => press(button.dataset.do);
for (const button of document.querySelectorAll("[data-show]")) {
  button.onclick = () => {
    $("desk").scrollIntoView({ behavior: calm ? "auto" : "smooth" });
    setTimeout(() => press(button.dataset.show), calm ? 0 : 900);
  };
}
$("fail").onclick = () => press("fail");
$("pull").onclick = () => cloth.takeSome(20);
for (const input of document.getElementsByName("way")) input.onchange = () => (press(input.value), input.blur());
$("which").textContent = live
  ? "You are controlling the real program on this computer, with its real database."
  : "This is a small model in your browser, with real orders and the rules of the real program. The test further down is a recording of the real one.";

import("./replay.js"); // by itself, so that trouble with the recording does not stop the rest
const { open } = await import(live ? "./live.js" : "./model.js");
engine = await open(changed).catch((problem) => {
  $("say").textContent = "The orders could not be loaded. Please reload the page.";
  throw problem;
});
