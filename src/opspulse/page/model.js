// The browser's own small shop, warehouse and copying program. The orders are real ones, the rules
// are those of sync.py: page and bookmark in one step, growing waits, and a comparison afterwards.
// It answers exactly like live.js, so the page does not know which of the two it is talking to.
const SHOWN = 2200, PAGE = 40, ORDERS_A_SECOND = 4;
const SECOND = 1000, KILLED = Symbol("killed");
const STAGES = ["created", "approved", "shipped", "delivered"];

export async function open(changed) {
  const { start, orders } = await (await fetch("orders.json")).json();
  const zero = Date.parse(start + "T00:00:00Z");
  const date = (minutes) => new Date(zero + minutes * 60 * SECOND).toISOString();
  const all = orders.map(([id, bought, paid, sent, arrived, promised, final, value]) => ({ id, times: [bought, paid, sent, arrived], promised, final, value }));

  let sold = 2100, now = all[sold - 1].times[0];
  let copy = new Map(), aside = new Set(), bookmark = [-1, -1], complete = 0, compared = 0;
  let way = "opspulse", failing = false, kills = 0, life = null, events = [], n = 0;
  const note = (event, more) => (events = [...events.slice(-59), { n: ++n, event, ...more }]);

  // What the shop says about an order right now, and when that last changed.
  function atShop(index) {
    const order = all[index];
    if (index >= sold || order.gone) return null;
    let stage = 0, since = order.times[0], more = false;
    order.times.forEach((time, i) => {
      if (time === null) return;
      if (time > now) more = true;
      else [stage, since] = [Math.max(stage, i), Math.max(since, time)];
    });
    return { index, id: order.id, status: more ? STAGES[stage] : order.final, since, value: order.value };
  }
  const same = (a, b) => a?.status === b?.status && a?.value === b?.value;
  const isNew = (shop) => shop && (shop.since > bookmark[0] || (shop.since === bookmark[0] && shop.index > bookmark[1]));

  const rest = (ms) => new Promise((go, stop) => {
    const timer = setTimeout(go, ms);
    life = { stop: () => (clearTimeout(timer), stop(KILLED)) };
  });
  async function ask(answer) {
    for (let attempt = 0; attempt < 8; attempt++) {
      await rest(160);
      if (!failing || Math.random() > 0.65) return answer();
      const wait = Math.random() * Math.min(8, 0.6 * 2 ** attempt);
      note("retry", { problem: ["429", "500", "503", "connection lost"][Math.floor(Math.random() * 4)], attempt: attempt + 1, wait });
      await rest(wait * SECOND);
    }
    note("failed", { error: "Gave up after 8 attempts" });
    throw new Error("gave up");
  }
  const nextPage = () => {
    const changes = all.slice(0, sold).map((_, i) => atShop(i)).filter(isNew).sort((a, b) => a.since - b.since || a.index - b.index);
    return { orders: changes.slice(0, PAGE), more: changes.length > PAGE };
  };
  const placeOf = (page) => (page.orders.length ? [page.orders.at(-1).since, page.orders.at(-1).index] : bookmark);
  function store(orders) {
    const bad = orders.filter((order) => all[order.index].broken);
    for (const order of orders) {
      if (bad.includes(order)) aside.add(order.index);
      else (copy.set(order.index, order), aside.delete(order.index));
    }
    return bad.map((order) => order.id);
  }
  function compare() {
    const found = { removed: 0, added: 0, corrected: 0 };
    for (let index = 0; index < sold; index++) {
      const [shop, ours] = [atShop(index), copy.get(index)];
      if (shop ? isNew(shop) || same(shop, ours) : !ours) continue;
      if (!shop) (copy.delete(index), found.removed++);
      else if (!store([shop]).length) found[ours ? "corrected" : "added"]++;
    }
    const sum = found.removed + found.added + found.corrected;
    if (sum) note("repair", found);
    note("audit", { different: sum });
  }

  async function program() {
    note("start");
    while (true) {
      const began = Date.now();
      for (let more = true; more; ) {
        const page = await ask(nextPage);
        more = page.more;
        if (way === "opspulse") {
          // One step: nothing can come between the orders and the bookmark.
          const bad = store(page.orders);
          bookmark = placeOf(page);
          if (bad.length) note("set aside", { orders: bad });
        } else {
          bookmark = placeOf(page);
          await rest(600);
          const bad = page.orders.findIndex((order) => all[order.index].broken);
          store(bad < 0 ? page.orders : page.orders.slice(0, bad));
          if (bad >= 0) {
            note("failed", { error: "price below zero" });
            throw new Error("the ordinary script has no answer to a broken order");
          }
        }
      }
      if (way === "opspulse" && Date.now() - compared > 5 * SECOND) {
        await ask(compare);
        compared = Date.now();
      }
      complete = began;
      await rest(700);
    }
  }
  let running = false;
  async function keepRunning() {
    while (true) {
      running = true;
      await program().catch((end) => end === KILLED || console.debug(end.message));
      running = false;
      await new Promise((go) => setTimeout(go, 2.4 * SECOND)); // what is dead is started again after a moment
    }
  }

  const some = (count) => {
    const chosen = [];
    for (let tries = 0; chosen.length < count && tries < 500; tries++) {
      const index = sold - 1 - Math.floor(Math.random() * 900);
      if (!all[index].gone && !chosen.includes(index)) chosen.push(index);
    }
    return chosen.map((index) => all[index]);
  };
  const actions = {
    kill: () => running && (life?.stop(), kills++, note("kill")),
    opspulse: () => ((way = "opspulse"), note("way", { way }), life?.stop()),
    ordinary: () => ((way = "ordinary"), note("way", { way }), life?.stop()),
    fail: () => ((failing = true), note("shop", { what: "fail" })),
    recover: () => ((failing = false), note("shop", { what: "recover" })),
    delete: () => (some(8).forEach((order) => (order.gone = true)), note("shop", { what: "delete", orders: 8 })),
    correct: () => (some(8).forEach((order) => (order.value += 1)), note("shop", { what: "correct", orders: 8 })),
    break() {
      const order = all[sold];
      if (!order) throw new Error("the shop has sold its last order. Reload the page to start again.");
      order.broken = true;
      note("shop", { what: "break", orders: 1 });
      setTimeout(() => ((order.broken = false), note("shop", { what: "repaired" })), 12 * SECOND);
    },
  };

  function tell() {
    const first = Math.max(0, sold - SHOWN), shown = [];
    for (let index = first; index < sold; index++) {
      const [shop, ours] = [atShop(index), copy.get(index)];
      shown.push({ id: all[index].id, at: date(all[index].times[0]), shop: shop?.status ?? null, copy: ours?.status ?? null, aside: aside.has(index), wrong: !same(shop, ours) && !isNew(shop) && !aside.has(index) });
    }
    const waiting = [...copy.values()].filter((order) => order.status === "approved");
    changed({
      total: sold, first, orders: shown, events, way, running, failing, kills, closed: sold >= all.length,
      age: complete ? (Date.now() - complete) / SECOND : null,
      count_orders: copy.size, count_to_ship: waiting.length, count_late: waiting.filter((order) => all[order.index].promised < now).length,
      shipping: waiting.map((order) => ({ order_id: order.id, promised: all[order.index].promised, value: order.value })).filter((order) => order.promised >= now)
        .sort((a, b) => a.promised - b.promised).slice(0, 6).map((order) => ({ ...order, promised_for: date(order.promised).slice(0, 10) })),
    });
  }

  // It begins with a copy that is already complete.
  store(nextPage.call().orders);
  for (let page = nextPage(); page.orders.length; page = nextPage()) (store(page.orders), (bookmark = placeOf(page)));
  keepRunning();
  setInterval(() => {
    if (document.hidden || sold >= all.length) return;
    now = all[sold++].times[0];
  }, SECOND / ORDERS_A_SECOND);
  setInterval(() => document.hidden || tell(), 200);
  tell();

  return {
    do: (action) => (actions[action](), tell()),
    pull(ids) {
      for (const [index, order] of copy) if (ids.includes(order.id)) copy.delete(index);
      note("pull", { orders: ids.length });
      tell();
    },
  };
}
