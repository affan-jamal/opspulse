// The large piece of knitting: every stitch is one order. It can be pulled apart by hand.
import { BERRY, LILAC, MOSS, PLUM, WOOL, calm, loop, needle, stamps, stretch } from "./knit.js";

const ROWS = 18;
const YARN = { created: WOOL, approved: LILAC, invoiced: LILAC, processing: LILAC, shipped: BERRY, delivered: PLUM, canceled: MOSS, unavailable: MOSS };
export const WORDS = { created: "bought", approved: "paid", invoiced: "paid", processing: "paid", shipped: "on the way", delivered: "delivered", canceled: "cancelled", unavailable: "cancelled" };

export function stage(canvas, pull, look) {
  let wide, high, pen, scale, pitch, stitch, top, columns, stamp;
  let state = null, left = null, out = 0, sweep = 9, before = 0;
  const born = new Map(), falling = [], rings = [], taken = new Map();
  let queue = [], over = null;

  function measure() {
    ({ wide, high, pen, scale } = stretch(canvas));
    pitch = Math.max(9.5, wide / 84);
    stitch = Math.min(pitch * 1.22, (high * 0.86) / (ROWS + 2));
    pitch = Math.min(pitch, stitch * 1.1);
    top = high * 0.04 + stitch;
    columns = wide / pitch;
    stamp = stamps(pitch, stitch, scale);
  }

  // `copy` as the page should show it: what was just pulled out is gone before the program says so.
  const copyOf = (order) => (taken.has(order.id) ? null : order.copy);

  function update(next, happened) {
    const old = new Map((state?.orders ?? []).map((order) => [order.id, copyOf(order)]));
    for (const order of next.orders) {
      if (taken.has(order.id) && (!order.copy || performance.now() - taken.get(order.id) > 2500)) taken.delete(order.id);
      if (state && old.has(order.id) && old.get(order.id) !== copyOf(order) && copyOf(order)) born.set(order.id, performance.now());
    }
    state = next;
    for (const { event } of happened) {
      if (event === "kill") rings.push(front().column);
      if (event === "audit" || event === "repair") if (sweep > 1) sweep = 0;
    }
  }

  // The place behind the last order that was copied.
  function front() {
    for (let i = state.orders.length - 1; i >= 0; i--) {
      if (!copyOf(state.orders[i])) continue;
      const index = state.first + i + 1;
      return { index, column: Math.floor(index / ROWS), row: index % ROWS };
    }
    return { index: state.first, column: Math.floor(state.first / ROWS), row: 0 };
  }

  function draw(time) {
    requestAnimationFrame(draw);
    if (!state || !onScreen) return;
    const step = Math.min(0.1, (time - before) / 1000);
    before = time;
    const goal = state.total / ROWS + Math.max(3, columns * 0.07) - columns;
    left = left === null || Math.abs(goal - left) > columns ? goal : left + (goal - left) * (1 - Math.exp(-step * 3));
    out += ((state.running ? 0 : 1) - out) * (calm ? 1 : 1 - Math.exp(-step * 9));
    sweep += step / 0.9;
    pen.clearRect(0, 0, wide, high);
    const at = front(), x = (column) => (column - left) * pitch, y = (row) => top + (row + 0.5) * stitch;

    // The edge that holds the cloth together.
    for (let column = Math.floor(left); column < at.column + (at.row ? 1 : 0); column++) {
      for (const row of [-1, ROWS]) if (row < 0 || column < at.column) stamp(pen, x(column), y(row), PLUM);
    }
    state.orders.forEach((order, i) => {
      const index = state.first + i, column = Math.floor(index / ROWS), row = index % ROWS;
      if (column < left - 2) return;
      const [px, py, copy] = [x(column), y(row), copyOf(order)];
      if (!copy) {
        if (!order.shop) return void (index < at.index && stamp(pen, px, py, MOSS));
        pen.globalAlpha = state.failing && !calm ? 0.35 + 0.35 * Math.sin(time / 90 + row) : 1;
        pen.fillStyle = PLUM;
        pen.beginPath();
        pen.arc(px + pitch / 2, py, pitch * 0.2, 0, 7);
        pen.fill();
        pen.globalAlpha = 1;
        if (order.aside) {
          pen.strokeStyle = BERRY;
          pen.lineWidth = Math.max(2, pitch * 0.16);
          pen.beginPath();
          pen.arc(px + pitch / 2, py, pitch * 0.55, 0, 7);
          pen.stroke();
        }
        return;
      }
      const colour = YARN[copy] ?? LILAC;
      if (order.wrong) {
        // Still there, but not what the shop has: a loose stitch.
        const shake = calm ? 0 : Math.sin(time / 60 + index) * pitch * 0.09;
        loop(pen, px + pitch * 0.35 + shake, py, pitch, stitch, colour, 0.17);
        return;
      }
      const age = (time - (born.get(order.id) ?? -9999)) / 320;
      if (age >= 1) born.delete(order.id);
      stamp(pen, px, py, colour, age < 1 && !calm ? 0.4 + 0.6 * Math.sin((Math.max(0, age) * Math.PI) / 1.6) / Math.sin(Math.PI / 1.6) : 1);
    });

    if (sweep < 1 && !calm) {
      const from = sweep * (x(at.column) + pitch * 8) - pitch * 8, light = pen.createLinearGradient(from, 0, from + pitch * 8, 0);
      light.addColorStop(0, "#ffffff00");
      light.addColorStop(0.8, "#ffffff8c");
      light.addColorStop(1, "#ffffff00");
      pen.fillStyle = light;
      pen.fillRect(from, top, pitch * 8, ROWS * stitch);
    }

    // A ring for every kill, on the edge where it happened.
    const size = Math.min(pitch * 0.5, 8), hanging = {};
    pen.strokeStyle = PLUM;
    pen.lineWidth = Math.max(1.4, size * 0.34);
    for (const column of rings) {
      const depth = (hanging[column] = (hanging[column] ?? -1) + 1);
      pen.beginPath();
      pen.ellipse(x(column) + pitch / 2, y(ROWS) + stitch / 2 + size * (0.7 + depth * 1.55), size * 0.8, size, 0, 0, 7);
      pen.stroke();
    }

    // Two needles that meet at the stitch being made. Killed, they slip out and the open stitches stay.
    const w = Math.max(4, pitch * 0.5), part = top + at.row * stitch, nx = x(at.column);
    const play = calm || !state.running ? 0 : Math.sin(time / 170) * stitch * 0.16;
    needle(pen, nx + pitch * 0.3, part - stitch * 0.5 + play + out * high, high + w * 3 + out * high, w);
    needle(pen, nx + pitch * 1.3, part + stitch * 0.5 - play - out * high, -w * 3 - out * high, w);
    for (let row = 0; row < ROWS; row++) {
      const made = row < at.row, order = state.orders[(at.column - (made ? 0 : 1)) * ROWS + row - state.first];
      if (order && copyOf(order)) loop(pen, nx + pitch * (made ? 1.3 : 0.3), y(row), pitch, stitch, YARN[copyOf(order)] ?? LILAC);
    }

    for (let i = falling.length - 1; i >= 0; i--) {
      const piece = falling[i];
      piece.speed += step * 1500;
      piece.y += piece.speed * step;
      piece.x += piece.drift * step;
      if (piece.y > high + stitch) falling.splice(i, 1);
      else {
        pen.save();
        pen.translate(piece.x, piece.y);
        pen.rotate((piece.y - piece.from) * piece.drift * 0.0002);
        stamp(pen, -pitch * 0.6, 0, piece.colour, 1, false);
        pen.restore();
      }
    }
  }

  const orderAt = (event) => {
    const box = canvas.getBoundingClientRect();
    const column = Math.floor((event.clientX - box.left) / pitch + left), row = Math.floor((event.clientY - box.top - top) / stitch);
    return row >= 0 && row < ROWS ? state?.orders[column * ROWS + row - state.first] : undefined;
  };
  function take(order) {
    if (!order || !copyOf(order)) return;
    const index = state.first + state.orders.indexOf(order);
    if (!calm) falling.push({ x: (Math.floor(index / ROWS) - left + 0.5) * pitch, y: top + ((index % ROWS) + 0.5) * stitch, from: top + ((index % ROWS) + 0.5) * stitch, speed: -140 * Math.random(), drift: (Math.random() - 0.5) * 160, colour: YARN[copyOf(order)] ?? LILAC });
    taken.set(order.id, performance.now());
    queue.push(order.id);
  }
  let pressed = null, onScreen = true;
  canvas.addEventListener("pointerdown", (event) => ((pressed = event), take(orderAt(event))));
  // A quick hand skips many stitches between two reports: tear along the whole way.
  function tear(event) {
    const steps = Math.ceil(Math.hypot(event.clientX - pressed.clientX, event.clientY - pressed.clientY) / (pitch / 2)) || 1;
    for (let i = 1; i <= steps; i++) {
      take(orderAt({ clientX: pressed.clientX + ((event.clientX - pressed.clientX) * i) / steps, clientY: pressed.clientY + ((event.clientY - pressed.clientY) * i) / steps }));
    }
    pressed = event;
  }
  addEventListener("pointerup", () => (pressed = null));
  addEventListener("pointercancel", () => (pressed = null));
  canvas.addEventListener("pointermove", (event) => {
    if (pressed) tear(event);
    const order = orderAt(event);
    if (order !== over && event.pointerType === "mouse") look((over = order));
  });
  canvas.addEventListener("pointerleave", () => look((over = undefined)));
  setInterval(() => queue.length && pull(queue.splice(0)), 150);

  new IntersectionObserver(([entry]) => (onScreen = entry.isIntersecting)).observe(canvas);
  new ResizeObserver(measure).observe(canvas);
  measure();
  requestAnimationFrame(draw);
  return {
    update,
    // For people who cannot drag: a handful from the part that is on the screen.
    takeSome(count) {
      const whole = state.orders.filter((order, i) => copyOf(order) && (state.first + i) / ROWS > left + 1);
      for (let i = 0; i < count && whole.length; i++) take(whole.splice(Math.floor(Math.random() * whole.length), 1)[0]);
    },
  };
}
