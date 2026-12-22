"use strict";

// 導覽與動畫：頁面切換、導覽列的玻璃選取框、手機頁首收合。

const siteHeader = document.querySelector(".site-header");
const brand = byId("home-link");
const navigation = byId("site-navigation");
const bottomNavigation = byId("bottom-navigation");
const wideLayout = window.matchMedia("(min-width: 46rem)");
const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
// Motion tokens. The CSS variables are the source of truth; these values are
// the fallback if the stylesheet has not been applied when an animation starts.
const motionTokens = {
  exit: ["--motion-exit", "--motion-ease-exit", 90, "cubic-bezier(0.3, 0, 1, 1)"],
  effects: ["--motion-effects-default", "--motion-ease-effects", 200, "cubic-bezier(0.34, 0.8, 0.34, 1)"],
  spatial: ["--motion-spatial-fast", "--motion-ease-spatial", 350, "cubic-bezier(0.27, 1.06, 0.18, 1)"],
};

function motionToken(name) {
  const [durationName, easingName, fallbackDuration, fallbackEasing] = motionTokens[name];
  const styles = getComputedStyle(document.documentElement);
  const duration = parseFloat(styles.getPropertyValue(durationName));
  const easing = styles.getPropertyValue(easingName).trim();
  return {
    duration: Number.isFinite(duration) && duration >= 0 ? duration : fallbackDuration,
    easing: easing || fallbackEasing,
  };
}
const runningAnimations = new Set();
let activeView = null;
let viewExit = null;
const views = [
  {
    id: "training-view", link: byId("training-link"), mobileLink: byId("mobile-training-link"),
    heading: byId("training-heading"),
  },
  {
    id: "prediction-view", link: byId("prediction-link"), mobileLink: byId("mobile-prediction-link"),
    heading: byId("prediction-heading"),
  },
];

function canAnimate(element) {
  return !reduceMotion.matches && !document.hidden && !element.closest("[hidden]") &&
    typeof element.animate === "function";
}

// Only opacity, translate and scale are animated, so the compositor can run them off the main thread.
// Animation is decoration: if the browser rejects one, skip it and let the page keep working.
function animate(element, keyframes, tokenName, options) {
  let animation;
  try {
    animation = element.animate(keyframes, { ...motionToken(tokenName), ...options });
  } catch (error) {
    console.warn("略過動畫：", error);
    return null;
  }
  runningAnimations.add(animation);
  const forget = () => runningAnimations.delete(animation);
  animation.addEventListener("finish", forget);
  animation.addEventListener("cancel", forget);
  return animation;
}

function stopAnimations(element) {
  for (const animation of runningAnimations) {
    if (animation.effect.target === element) animation.cancel();
  }
}

function reveal(element, { distance = 8, scale = 1 } = {}) {
  if (!canAnimate(element)) return;
  stopAnimations(element);
  animate(element, { opacity: [0, 1] }, "effects");
  const movement = {};
  if (distance) movement.translate = [`0 ${distance}px`, "0 0"];
  if (scale !== 1) movement.scale = [scale, 1];
  if (Object.keys(movement).length) animate(element, movement, "spatial");
}

function markCurrentLinks(view) {
  for (const item of views) {
    for (const link of [item.link, item.mobileLink]) {
      if (item === view) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    }
  }
  for (const state of lensNavs) restLens(state);
}

function showView(view, moveFocus = false) {
  const changed = activeView !== view;
  if (changed && activeView?.id === "prediction-view") {
    byId(activeView.id).style.removeProperty("padding-block-end");
  }
  activeView = view;
  for (const item of views) byId(item.id).hidden = item !== view;
  markCurrentLinks(view);
  if (moveFocus) {
    window.scrollTo(0, 0);
    view.heading.focus({ preventScroll: true });
    if (changed) reveal(byId(view.id), { distance: 0, scale: 0.98 });
  }
}

// "Fade through" between top-level destinations: the old page fades out quickly, then the
// new page fades in. The navigation indicator moves immediately. Changing your mind halfway
// carries on from the opacity on screen instead of jumping to the start.
function goToView(view) {
  const outgoing = byId(activeView.id);
  const opacity = canAnimate(outgoing) ? Number(getComputedStyle(outgoing).opacity) : 1;
  if (viewExit) {
    clearTimeout(viewExit.timer);
    viewExit.animation.cancel();
    viewExit = null;
  }
  if (view === activeView || !canAnimate(outgoing)) {
    showView(view, true);
    if (opacity < 1) animate(outgoing, { opacity: [opacity, 1] }, "effects");
    return;
  }
  markCurrentLinks(view);
  const animation = animate(outgoing, { opacity: [opacity, 0] }, "exit", { fill: "forwards" });
  if (!animation) {
    showView(view, true);
    return;
  }
  // A timer, not the animation's finish event, so the page still switches if frames are throttled.
  const timer = setTimeout(() => {
    viewExit = null;
    animation.cancel();
    showView(view, true);
  }, motionToken("exit").duration);
  viewExit = { animation, timer };
}

function viewFromLocation() {
  return views.find((view) => window.location.hash === "#" + view.id) ?? views[0];
}

function openView(view) {
  const hash = "#" + view.id;
  if (window.location.hash !== hash) window.history.pushState(null, "", hash);
  goToView(view);
}

function navigate(event, view) {
  if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  openView(view);
}

for (const view of views) {
  view.link.addEventListener("click", (event) => navigate(event, view));
  view.mobileLink.addEventListener("click", (event) => navigate(event, view));
}
brand.addEventListener("click", (event) => navigate(event, views[0]));
window.addEventListener("hashchange", () => goToView(viewFromLocation()));

// Liquid glass selection for both navigation bars. Press anywhere on a bar and the selection lifts
// into a clear lens under the finger or pointer, follows it, and on release snaps to the nearest page,
// which then opens; taps go through the same path. A cutout copy of the labels has a lens-shaped hole
// and the lens shows its own copy through an SVG filter that magnifies and frosts them at its rim.
// The technique follows Glisse (MIT, github.com/0kzh/glisse), rewritten without React.
//
// Motion works the way Apple describes fluid interfaces: springs set by response and damping, the lens
// tracks the finger exactly, and a new gesture or a release picks up the current position and speed.
// Every frame changes only transform and opacity on a few small layers, so nothing is laid out or
// repainted. While held, the springs are stepped once per frame; on release the rest of the motion is
// handed to the compositor as keyframes, so it stays smooth while the next page is being laid out.
const svgNamespace = "http://www.w3.org/2000/svg";
const lensDefs = document.createElementNS(svgNamespace, "svg");
lensDefs.setAttribute("class", "lens-defs");
lensDefs.setAttribute("aria-hidden", "true");
lensDefs.setAttribute("focusable", "false");
document.body.append(lensDefs);
const lensNavs = [];
// How far a held lens grows, in px, along and across its bar.
// The same on both, so a held lens stands out of its bar by the same amount on every side.
const lensGrow = { x: [24, 24], y: [20, 20] };
const lensMaxStretch = 0.18;
let lensClickGuardUntil = 0;

// response: roughly how long the spring takes, in seconds; damping: 1 stops without overshooting;
// rest: how close to the target counts as arrived.
function createSpring(value, response, damping, rest) {
  return { value, velocity: 0, target: value, omega: 2 * Math.PI / response, damping, rest };
}

// Where a spring is after some seconds, and how fast it moves, worked out exactly rather than step by step.
function springAt({ value, velocity, target, omega, damping }, seconds) {
  const offset = value - target;
  const decay = omega * damping;
  const fall = Math.exp(-decay * seconds);
  if (damping >= 1) {
    const slope = velocity + omega * offset;
    const now = (offset + slope * seconds) * fall;
    return { value: target + now, velocity: slope * fall - omega * now };
  }
  const swing = omega * Math.sqrt(1 - damping * damping);
  const side = (velocity + decay * offset) / swing;
  const cos = Math.cos(swing * seconds);
  const sin = Math.sin(swing * seconds);
  return {
    value: target + fall * (offset * cos + side * sin),
    velocity: fall * ((side * swing - decay * offset) * cos - (offset * swing + decay * side) * sin),
  };
}

function springResting({ target, rest }, { value, velocity }) {
  return Math.abs(value - target) < rest && Math.abs(velocity) < rest * 20;
}

function advanceSprings(state, seconds) {
  for (const spring of Object.values(state.springs)) Object.assign(spring, springAt(spring, seconds));
}

function finishSprings(state) {
  for (const spring of Object.values(state.springs)) {
    spring.value = spring.target;
    spring.velocity = 0;
  }
}

// The scale a held lens reaches on each axis, before any stretch from moving it.
function liftScale(axis, width, height) {
  const [along, across] = lensGrow[axis];
  return axis === "x" ? [1 + along / width, 1 + across / height] : [1 + across / width, 1 + along / height];
}

// A displacement field for the held lens: zero in the middle and, along a convex rim, pulling inward,
// most at the very edge, so what lies under the rim is magnified toward it. Red holds the x shift and
// green the y shift, around mid-grey; blue holds how far into the rim a point is, which the filter
// uses to frost it. The field covers a margin around the lens for the frosting to reach.
function lensField(w, h) {
  const r = Math.min(w, h) / 2;
  const short = Math.min(w, h);
  const bezel = short * 0.44;
  const bend = short * 0.26;
  const margin = Math.ceil(bend) + 6;
  const fieldW = Math.ceil(w) + margin * 2;
  const fieldH = Math.ceil(h) + margin * 2;
  const shift = new Float32Array(fieldW * fieldH * 2);
  const rim = new Float32Array(fieldW * fieldH);
  let largest = 0;
  for (let y = 0; y < fieldH; y += 1) {
    for (let x = 0; x < fieldW; x += 1) {
      const px = x + 0.5 - fieldW / 2;
      const py = y + 0.5 - fieldH / 2;
      const qx = Math.abs(px) - (w / 2 - r);
      const qy = Math.abs(py) - (h / 2 - r);
      const depth = r - Math.hypot(Math.max(qx, 0), Math.max(qy, 0)) - Math.min(Math.max(qx, qy), 0);
      if (depth <= 0 || depth >= bezel) continue;
      let nx = 0;
      let ny = 0;
      if (qx > 0 && qy > 0) {
        const length = Math.hypot(qx, qy);
        nx = Math.sign(px) * qx / length;
        ny = Math.sign(py) * qy / length;
      } else if (qx > qy) {
        nx = Math.sign(px);
      } else {
        ny = Math.sign(py);
      }
      const fall = Math.exp(-((depth / (bezel * 0.5)) ** 2));
      const index = y * fieldW + x;
      shift[index * 2] = -nx * bend * fall;
      shift[index * 2 + 1] = -ny * bend * fall;
      rim[index] = fall;
      largest = Math.max(largest, Math.abs(shift[index * 2]), Math.abs(shift[index * 2 + 1]));
    }
  }
  const scale = Math.max(largest * 2, 1);
  const canvas = document.createElement("canvas");
  canvas.width = fieldW;
  canvas.height = fieldH;
  const context = canvas.getContext("2d");
  const image = context.createImageData(fieldW, fieldH);
  for (let index = 0; index < fieldW * fieldH; index += 1) {
    image.data[index * 4] = Math.round((0.5 + shift[index * 2] / scale) * 255);
    image.data[index * 4 + 1] = Math.round((0.5 + shift[index * 2 + 1] / scale) * 255);
    image.data[index * 4 + 2] = Math.round(rim[index] * 255);
    image.data[index * 4 + 3] = 255;
  }
  context.putImageData(image, 0, 0);
  return {
    href: canvas.toDataURL(),
    scale,
    box: { x: (w - fieldW) / 2, y: (h - fieldH) / 2, width: fieldW, height: fieldH },
    blur: 1.6,
  };
}

function svgElement(name, attributes) {
  const element = document.createElementNS(svgNamespace, name);
  for (const [key, value] of Object.entries(attributes)) element.setAttribute(key, String(value));
  return element;
}

// The labels are bent by the field, then the rim is frosted with a blur that fades out inward.
function setLensFilter(filter, field) {
  const { box } = field;
  for (const [key, value] of Object.entries({
    ...box, filterUnits: "userSpaceOnUse", primitiveUnits: "userSpaceOnUse", "color-interpolation-filters": "sRGB",
  })) filter.setAttribute(key, String(value));
  const image = svgElement("feImage", { ...box, preserveAspectRatio: "none", result: "field", href: field.href });
  image.setAttributeNS("http://www.w3.org/1999/xlink", "xlink:href", field.href);
  filter.replaceChildren(
    image,
    svgElement("feDisplacementMap", {
      in: "SourceGraphic", in2: "field", scale: field.scale,
      xChannelSelector: "R", yChannelSelector: "G", result: "bent",
    }),
    svgElement("feColorMatrix", {
      in: "field", type: "matrix", values: "0 0 0 0 0  0 0 0 0 0  0 0 0 0 0  0 0 1 0 0", result: "rim",
    }),
    svgElement("feGaussianBlur", { in: "bent", stdDeviation: field.blur, result: "soft" }),
    svgElement("feComposite", { in: "soft", in2: "rim", operator: "in", result: "frosted" }),
    svgElement("feComposite", { in: "bent", in2: "rim", operator: "out", result: "sharp" }),
    svgElement("feComposite", { in: "frosted", in2: "sharp", operator: "arithmetic", k2: 1, k3: 1 }),
  );
}

// The field is the one heavy step, so it is only drawn again once the bar has stopped changing size.
function updateLensField(state) {
  clearTimeout(state.fieldTimer);
  const { w, h } = state.held;
  const key = Math.round(w) + "," + Math.round(h);
  if (key === state.fieldKey) return;
  state.fieldKey = key;
  setLensFilter(state.filter, lensField(w, h));
}

function measureLens(state) {
  const { nav, links } = state;
  const box = nav.getBoundingClientRect();
  if (!box.width || !box.height) {
    state.rects = null;
    state.placed = false;
    return false;
  }
  // Everything below is in the bar's own pixels, so a scaled or zoomed bar still lines up.
  const scale = box.width / nav.offsetWidth || 1;
  state.scale = scale;
  state.left = box.left + nav.clientLeft * scale;
  state.top = box.top + nav.clientTop * scale;
  state.rects = links.map((link) => {
    const rect = link.getBoundingClientRect();
    return {
      x: (rect.left - state.left) / scale, y: (rect.top - state.top) / scale,
      w: rect.width / scale, h: rect.height / scale,
    };
  });
  const layoutKey = state.rects.flatMap(({ x, y, w, h }) => [x, y, w, h].map((value) => value.toFixed(2))).join();
  if (layoutKey === state.layoutKey) return true;
  state.layoutKey = layoutKey;

  const [first, second] = state.rects;
  state.axis = Math.abs(second.y - first.y) > Math.abs(second.x - first.x) ? "y" : "x";
  const [liftX, liftY] = liftScale(state.axis, first.w, first.h);
  const held = { w: first.w * liftX, h: first.h * liftY };
  state.lift = [liftX, liftY];
  state.held = held;
  // The cutout has to reach every label from either end of the bar, also while it is scaled down.
  const span = state.rects.at(-1)[state.axis] - first[state.axis];
  const reach = (size, travel, lift) => ((travel + size / 2 + 6) * lift * (1 + lensMaxStretch)).toFixed(2) + "px";
  const properties = {
    "--lens-x": first.x + first.w / 2 + "px", "--lens-y": first.y + first.h / 2 + "px",
    "--lens-w": first.w + "px", "--lens-h": first.h + "px",
    "--lift-x": liftX, "--lift-y": liftY,
    "--lens-round": Math.min(held.w, held.h) / 2 + "px",
    "--lens-glare": Math.hypot(first.w, first.h) * 0.3 + "px",
    "--cutout-x": reach(first.w, state.axis === "x" ? span : 0, liftX),
    "--cutout-y": reach(first.h, state.axis === "y" ? span : 0, liftY),
  };
  // The hole is the pill the held lens makes on screen.
  const [width, height, round] = [held.w, held.h, Math.min(held.w, held.h) / 2].map((value) => value.toFixed(2));
  const hole = "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 " + width + " " + height + "' preserveAspectRatio='none'>" +
    "<rect width='" + width + "' height='" + height + "' rx='" + round + "'/></svg>";
  properties["--lens-hole"] = "url(\"data:image/svg+xml," + encodeURIComponent(hole) + "\")";
  for (const [name, value] of Object.entries(properties)) nav.style.setProperty(name, value);
  state.rects.forEach((rect, index) => {
    // Copies are placed from the middle of the lens, the point both copies' layers move and scale around.
    for (const copies of state.copies) {
      Object.assign(copies[index].style, {
        left: rect.x - first.x - first.w / 2 + "px", top: rect.y - first.y - first.h / 2 + "px",
        width: rect.w + "px", height: rect.h + "px",
      });
    }
  });
  clearTimeout(state.fieldTimer);
  state.fieldTimer = setTimeout(() => updateLensField(state), 150);
  return true;
}

// What every layer looks like for one set of spring values, in the order of state.layers. The copies
// undo the movement and scale of the layer around them, so they stay lined up with the real labels.
function lensLooks(state, { position, size, fade, stretch }) {
  const [liftX, liftY] = state.lift;
  const [x, y] = state.axis === "x" ? [position, 0] : [0, position];
  const thin = 1 / Math.sqrt(stretch);
  const [along, across] = state.axis === "x" ? [stretch, thin] : [thin, stretch];
  const sx = (1 + (liftX - 1) * size) / liftX * along;
  const sy = (1 + (liftY - 1) * size) / liftY * across;
  const lift = Math.min(Math.max(fade, 0), 1);
  const move = `translate(${x.toFixed(3)}px, ${y.toFixed(3)}px)`;
  const lens = `${move} scale(${sx.toFixed(5)}, ${sy.toFixed(5)})`;
  const undo = `scale(${(1 / sx).toFixed(5)}, ${(1 / sy).toFixed(5)}) translate(${(-x).toFixed(3)}px, ${(-y).toFixed(3)}px)`;
  const label = { opacity: (1 - lift).toFixed(4) };
  return [
    { transform: move, opacity: (1 - lift).toFixed(4) },
    { transform: lens, opacity: lift.toFixed(4) },
    { transform: undo },
    // In place early and gone late, so the labels outside the lens never dim while the real ones fade.
    { transform: lens, opacity: Math.min(lift * 4, 1).toFixed(4) },
    { transform: undo },
    ...state.links.map(() => label),
  ];
}

const springValues = (springs, seconds) => Object.fromEntries(
  Object.entries(springs).map(([name, spring]) => [name, springAt(spring, seconds).value]));

function drawLens(state) {
  const looks = lensLooks(state, springValues(state.springs, 0));
  state.layers.forEach((layer, index) => Object.assign(layer.style, looks[index]));
}

// Stops whatever is moving the lens and leaves the springs at the position and speed it had.
function catchLens(state) {
  cancelAnimationFrame(state.frame);
  state.frame = 0;
  if (!state.playing) return;
  advanceSprings(state, (state.playing[0].currentTime ?? 0) / 1000);
  for (const animation of state.playing) animation.cancel();
  state.playing = null;
}

// Straight to where the springs are heading, without motion.
function placeLens(state) {
  catchLens(state);
  finishSprings(state);
  drawLens(state);
  if (!state.drag) state.nav.classList.remove("is-lensing");
}

// While held: one step per frame, and no frames at all once everything has come to rest.
function followSprings(state) {
  if (reduceMotion.matches) {
    placeLens(state);
    return;
  }
  if (state.frame) return;
  let last = performance.now();
  const step = (now) => {
    advanceSprings(state, Math.min(Math.max(now - last, 0), 64) / 1000);
    last = Math.max(now, last);
    const moving = Object.values(state.springs).some((spring) => !springResting(spring, spring));
    if (!moving) finishSprings(state);
    drawLens(state);
    state.frame = moving ? requestAnimationFrame(step) : 0;
  };
  state.frame = requestAnimationFrame(step);
}

// Released: the whole way back is worked out now and played by the compositor.
function playLens(state) {
  const { nav, springs } = state;
  const looks = [];
  const list = Object.values(springs);
  const animated = canAnimate(nav);
  for (let frame = 0; animated && frame < 90; frame += 1) {
    const seconds = frame / 60;
    if (list.every((spring) => springResting(spring, springAt(spring, seconds)))) break;
    looks.push(lensLooks(state, springValues(springs, seconds)));
  }
  if (!looks.length) {
    placeLens(state);
    return;
  }
  looks.push(lensLooks(state, Object.fromEntries(Object.entries(springs).map(([name, { target }]) => [name, target]))));
  // With no lens on show, only the well has to slide.
  const layers = nav.classList.contains("is-lensing") ? state.layers : state.layers.slice(0, 1);
  const duration = (looks.length - 1) * 1000 / 60;
  // The layers already carry their final look underneath, so nothing jumps when the animations end.
  state.layers.forEach((layer, index) => Object.assign(layer.style, looks.at(-1)[index]));
  try {
    state.playing = layers.map((layer, index) => layer.animate(looks.map((look) => look[index]), { duration }));
  } catch (error) {
    console.warn("略過動畫：", error);
    placeLens(state);
    return;
  }
  state.playing[0].addEventListener("finish", () => placeLens(state));
}

function restLens(state) {
  if (state.drag || (!state.rects && !measureLens(state))) return;
  const index = Math.max(0, state.links.findIndex((link) => link.hasAttribute("aria-current")));
  const target = state.rects[index][state.axis] - state.rects[0][state.axis];
  const { position, size, fade, stretch } = state.springs;
  if (state.playing && position.target === target && size.target === 0) return;
  catchLens(state);
  position.target = target;
  size.target = 0;
  fade.target = 0;
  stretch.target = 1;
  // A bar that has just appeared starts on its page instead of sliding in from the corner.
  if (!state.placed) placeLens(state);
  else playLens(state);
  state.placed = true;
}

function followLens(state, event) {
  const { rects, axis, drag, springs } = state;
  const size = axis === "x" ? rects[0].w : rects[0].h;
  const pointerX = (event.clientX - state.left) / state.scale;
  const pointerY = (event.clientY - state.top) / state.scale;
  const pointer = axis === "x" ? pointerX : pointerY;
  const position = Math.min(Math.max(pointer - size / 2, rects[0][axis]), rects.at(-1)[axis]);
  let target = 0;
  rects.forEach((rect, index) => {
    if (Math.abs(rect[axis] - position) < Math.abs(rects[target][axis] - position)) target = index;
  });
  drag.target = target;
  const along = position - rects[0][axis];
  if (drag.time === undefined) {
    // The press: spring over to the pointer from wherever the lens is.
    springs.position.target = along;
  } else {
    // From then on the lens moves exactly as far as the pointer does; only what is left of the
    // way over is still sprung.
    springs.position.value += along - springs.position.target;
    springs.position.target = along;
    const speed = (position - drag.position) / Math.max(event.timeStamp - drag.time, 1);
    drag.speed = drag.speed * 0.5 + speed * 0.5;
  }
  drag.time = event.timeStamp;
  drag.position = position;
  const [x, y] = axis === "x" ? [position, rects[0].y] : [rects[0].x, position];
  const glareX = (pointerX - x - rects[0].w / 2) * state.lift[0];
  const glareY = (pointerY - y - rects[0].h / 2) * state.lift[1];
  state.glare.style.transform = `translate(${glareX.toFixed(1)}px, ${glareY.toFixed(1)}px)`;
  // Moving fast pulls the lens longer along the bar.
  if (!reduceMotion.matches) springs.stretch.target = 1 + Math.min(Math.abs(drag.speed) * 0.25, lensMaxStretch);
  followSprings(state);
  clearTimeout(state.relax);
  state.relax = setTimeout(() => {
    if (!state.drag) return;
    state.drag.speed = 0;
    springs.stretch.target = 1;
    followSprings(state);
  }, 100);
}

function endLens(state, commit) {
  const { nav, drag } = state;
  if (!drag) return;
  state.drag = null;
  clearTimeout(state.relax);
  if (nav.hasPointerCapture(drag.pointerId)) nav.releasePointerCapture(drag.pointerId);
  nav.classList.remove("is-pressed");
  const view = views[drag.target];
  // The lens leaves the finger at the finger's speed, but not so fast that it would shoot past its page.
  const { position } = state.springs;
  const landing = commit && state.rects ? state.rects[drag.target][state.axis] - state.rects[0][state.axis] : position.value;
  const limit = position.omega * Math.abs(landing - position.value);
  position.velocity = Math.min(Math.max(position.velocity + drag.speed * 1000, -limit), limit);
  if (commit) {
    // The browser may still send a click for this press; it would open a page a second time.
    lensClickGuardUntil = performance.now() + 600;
    // Sliding away and back onto the open page leaves it as it was; a plain tap on it still returns to the top.
    if (!(drag.moved && view === activeView)) {
      openView(view);
      return;
    }
  }
  restLens(state);
}

function createLens(nav, links) {
  const make = (className, ...children) => {
    const element = document.createElement("span");
    element.className = className;
    element.append(...children);
    return element;
  };
  const makeCopies = () => links.map((link) => {
    const copy = make("nav-lens-copy");
    copy.textContent = link.textContent;
    return copy;
  });
  const copies = [makeCopies(), makeCopies()];
  const well = make("nav-well");
  const lensRow = make("nav-lens-row", ...copies[0]);
  const glare = make("nav-lens-glare");
  const lens = make("nav-lens", make("nav-lens-view", lensRow), glare);
  const cutoutRow = make("nav-lens-row", ...copies[1]);
  const cutout = make("nav-cutout", cutoutRow);
  for (const element of [well, lens, cutout]) element.setAttribute("aria-hidden", "true");
  nav.prepend(well, cutout, lens);
  const filter = svgElement("filter", { id: "nav-lens-" + lensNavs.length });
  lensDefs.append(filter);
  nav.style.setProperty("--lens-filter", "url(#" + filter.id + ")");
  nav.classList.add("has-lens");
  const state = {
    nav, links, glare, copies, filter, layers: [well, lens, lensRow, cutout, cutoutRow, ...links],
    springs: {
      position: createSpring(0, 0.34, 0.9, 0.1),
      size: createSpring(0, 0.34, 0.82, 0.003),
      fade: createSpring(0, 0.22, 1, 0.003),
      stretch: createSpring(1, 0.3, 1, 0.001),
    },
    rects: null, axis: "x", layoutKey: "", fieldKey: "", fieldTimer: 0, placed: false,
    drag: null, relax: 0, frame: 0, playing: null,
  };

  nav.addEventListener("pointerdown", (event) => {
    if (state.drag || !event.isPrimary || event.button !== 0) return;
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    if (!measureLens(state)) return;
    updateLensField(state);
    const start = state.axis === "x" ? event.clientX : event.clientY;
    state.drag = { pointerId: event.pointerId, start, moved: false, target: 0, speed: 0 };
    try {
      nav.setPointerCapture(event.pointerId);
    } catch {
      // A pointer that is already gone can't be captured; the press still has to start and end cleanly.
    }
    catchLens(state);
    state.placed = true;
    nav.classList.add("is-pressed", "is-lensing");
    state.springs.size.target = 1;
    state.springs.fade.target = 1;
    followLens(state, event);
  });
  nav.addEventListener("pointermove", (event) => {
    const { drag } = state;
    if (!drag || event.pointerId !== drag.pointerId) return;
    const coordinate = state.axis === "x" ? event.clientX : event.clientY;
    if (Math.abs(coordinate - drag.start) > 3) drag.moved = true;
    followLens(state, event);
  });
  nav.addEventListener("pointerup", (event) => {
    if (state.drag && event.pointerId === state.drag.pointerId) endLens(state, true);
  });
  nav.addEventListener("pointercancel", () => endLens(state, false));
  nav.addEventListener("lostpointercapture", () => endLens(state, false));
  nav.addEventListener("dragstart", (event) => event.preventDefault());
  // A long press would otherwise open the link menu in the middle of a slide.
  nav.addEventListener("contextmenu", (event) => {
    if (state.drag) event.preventDefault();
  });
  // Keyboard activation sends a click with detail 0, which always goes through.
  nav.addEventListener("click", (event) => {
    if (event.detail === 0 || performance.now() > lensClickGuardUntil) return;
    lensClickGuardUntil = 0;
    event.preventDefault();
    event.stopPropagation();
  }, true);
  // A bar that changes size keeps its selection in place rather than sliding it there.
  new ResizeObserver(() => {
    const { layoutKey } = state;
    if (!measureLens(state) || state.drag || (state.placed && layoutKey === state.layoutKey)) return;
    state.placed = false;
    restLens(state);
  }).observe(nav);
  lensNavs.push(state);
}

createLens(navigation, views.map((view) => view.link));
createLens(bottomNavigation, views.map((view) => view.mobileLink));

wideLayout.addEventListener("change", () => {
  for (const state of lensNavs) endLens(state, false);
  const previousNavigation = wideLayout.matches ? bottomNavigation : navigation;
  if (previousNavigation.contains(document.activeElement)) {
    const link = wideLayout.matches ? activeView.link : activeView.mobileLink;
    link.focus({ preventScroll: true });
  }
});
reduceMotion.addEventListener("change", () => {
  if (!reduceMotion.matches) return;
  for (const animation of runningAnimations) animation.cancel();
  for (const state of lensNavs) if (state.rects) placeLens(state);
});
showView(viewFromLocation());

// 手機頁首收合：版面一次換到定位，再從原來的位置滑過去。文字只平移；玻璃底板由舊的縮放淡出、
// 新的縮放淡入接手。全程只動位移、縮放和透明度，不重排也不重畫，捲動時不會卡。
const headerPlate = byId("header-plate");
const oldHeaderPlate = siteHeader.querySelector(".header-plate--old");
const headerParts = [headerPlate, brand, byId("model-state")];

function setHeaderCompact(compact) {
  if (siteHeader.classList.contains("is-compact") === compact) return;
  if (wideLayout.matches || !canAnimate(siteHeader)) {
    siteHeader.classList.toggle("is-compact", compact);
    return;
  }
  const measure = () => headerParts.map((part) => part.getBoundingClientRect());
  const before = measure();
  [oldHeaderPlate, ...headerParts].forEach(stopAnimations);
  siteHeader.classList.toggle("is-compact", compact);
  const after = measure();
  const [from, to] = [before[0], after[0]];
  const [scaleX, scaleY] = [to.width / from.width, to.height / from.height];
  Object.assign(oldHeaderPlate.style, {
    width: from.width + "px", height: from.height + "px", left: `calc(50% - ${from.width / 2}px)`,
  });
  oldHeaderPlate.hidden = false;
  // 新底板先蓋上來，舊的再退場，玻璃才不會中途變淡。
  animate(headerPlate, { opacity: [0, 1] }, "effects");
  animate(oldHeaderPlate, { opacity: [1, 0] }, "effects", { delay: motionToken("exit").duration, fill: "backwards" });
  animate(headerPlate, { transform: [`scale(${1 / scaleX}, ${1 / scaleY})`, "scale(1)"] }, "spatial");
  animate(oldHeaderPlate, { transform: ["scale(1)", `scale(${scaleX}, ${scaleY})`] }, "spatial")
    ?.addEventListener("finish", () => { oldHeaderPlate.hidden = true; });
  headerParts.slice(1).forEach((part, index) => {
    const [start, end] = [before[index + 1], after[index + 1]];
    animate(part, { translate: [`${start.left - end.left}px ${start.top - end.top}px`, "0 0"] }, "spatial");
  });
}

const pageStart = byId("page-start");
const headerCollapseThreshold = byId("header-collapse-threshold");
const pageEnd = byId("page-end");
const pageEdges = new IntersectionObserver((entries) => {
  for (const entry of entries) {
    if (entry.target === pageStart) {
      siteHeader.classList.toggle("is-scrolled", !entry.isIntersecting);
      if (entry.isIntersecting) setHeaderCompact(false);
    } else if (entry.target === headerCollapseThreshold) {
      if (!entry.isIntersecting) setHeaderCompact(true);
    } else {
      document.body.classList.toggle("can-scroll-down", !entry.isIntersecting);
    }
  }
});
pageEdges.observe(pageStart);
pageEdges.observe(headerCollapseThreshold);
pageEdges.observe(pageEnd);
