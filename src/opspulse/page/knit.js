// The wool: everything both pieces of knitting on the page share.
export const PLUM = "#35165c", LILAC = "#b99be6", BERRY = "#c9276f", WOOL = "#f7f2fb", MOSS = "#7f9a4a";
const GAP = { [PLUM]: "#1c063a", [LILAC]: "#5d4390", [BERRY]: "#4d0a35", [WOOL]: "#8d78ab", [MOSS]: "#4c6124" }; // the shadow between the stitches

export const sheet = (width, height, scale) => {
  const paper = Object.assign(document.createElement("canvas"), { width: Math.ceil(width * scale), height: Math.ceil(height * scale) });
  const ink = paper.getContext("2d");
  ink.scale(scale, scale);
  return [paper, ink];
};

// Makes a canvas as sharp as the screen. Returns its width, height and pen.
export function stretch(canvas) {
  const scale = Math.min(devicePixelRatio, 2), pen = canvas.getContext("2d");
  const [wide, high] = [canvas.clientWidth, canvas.clientHeight];
  [canvas.width, canvas.height] = [Math.round(wide * scale), Math.round(high * scale)];
  pen.setTransform(scale, 0, 0, scale, 0, 0);
  return { wide, high, pen, scale };
}

// One stitch, lying on its side: two strands of twisted wool that meet on the left.
export function knit(ink, x, y, pitch, stitch, colour) {
  const long = pitch * 0.92, thick = stitch * 0.285;
  for (const side of [-1, 1]) {
    ink.save();
    ink.translate(x + pitch * 0.62, y + side * stitch * 0.245);
    ink.rotate(side * 0.3);
    ink.beginPath();
    ink.ellipse(0, 0, long, thick, 0, 0, 7);
    ink.fillStyle = colour;
    ink.fill();
    ink.clip();
    const round = ink.createLinearGradient(0, side * thick, 0, -side * thick); // from the outer edge to the inner one
    round.addColorStop(0, "#1c063a59");
    round.addColorStop(0.35, "#ffffff2e");
    round.addColorStop(0.62, "#ffffff00");
    round.addColorStop(1, "#1c063ab3");
    ink.fillStyle = round;
    ink.fillRect(-long, -thick, long * 2, thick * 2);
    ink.lineWidth = Math.max(0.5, pitch * 0.07);
    ink.strokeStyle = "#1c063a3d";
    ink.beginPath();
    for (let at = -long; at < long * 1.4; at += pitch * 0.34) {
      ink.moveTo(at, -thick * side);
      ink.quadraticCurveTo(at - pitch * 0.1, 0, at - pitch * 0.42, thick * side);
    }
    ink.stroke();
    ink.restore();
  }
}

// Draws every colour once and returns a function that stamps it, which is far quicker.
export function stamps(pitch, stitch, scale) {
  const pictures = {};
  for (const colour of [PLUM, LILAC, BERRY, WOOL, MOSS]) {
    const [picture, ink] = sheet(pitch * 2, stitch * 1.5, scale);
    knit(ink, pitch * 0.4, stitch * 0.75, pitch, stitch, colour);
    pictures[colour] = picture;
  }
  // Around the middle of the stitch, so that `size` lets it grow into its place.
  return (ink, x, y, colour, size = 1, shadow = true) => {
    if (shadow && size === 1) {
      ink.fillStyle = GAP[colour];
      ink.fillRect(x, y - stitch / 2, pitch + 0.5, stitch + 0.5);
    }
    const w = pitch * 2 * size, h = stitch * 1.5 * size;
    ink.drawImage(pictures[colour], x + pitch * 0.6 - w / 2, y - h / 2, w, h);
  };
}

export function needle(pen, x, tip, from, w) {
  const way = Math.sign(tip - from), metal = pen.createLinearGradient(x - w / 2, 0, x + w / 2, 0);
  metal.addColorStop(0, "#9a86bd");
  metal.addColorStop(0.35, "#ffffff");
  metal.addColorStop(1, "#4b2b78");
  pen.fillStyle = metal;
  pen.beginPath();
  pen.moveTo(x - w / 2, from);
  pen.lineTo(x + w / 2, from);
  pen.lineTo(x + w / 2, tip - way * w * 2.5);
  pen.quadraticCurveTo(x + w * 0.35, tip, x, tip);
  pen.quadraticCurveTo(x - w * 0.35, tip, x - w / 2, tip - way * w * 2.5);
  pen.fill();
  pen.fillStyle = PLUM;
  pen.beginPath();
  pen.arc(x, from, w, 0, 7);
  pen.fill();
}

export function loop(pen, x, y, pitch, stitch, colour, thick = 0.26) {
  pen.lineWidth = stitch * thick;
  pen.strokeStyle = colour;
  pen.beginPath();
  pen.ellipse(x, y, pitch * 0.5, stitch * 0.24, 0, -2.2, 2.2);
  pen.stroke();
}

export const calm = matchMedia("(prefers-reduced-motion: reduce)").matches;
