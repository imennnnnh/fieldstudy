/*
   系統和公開網站共用：小工具、動畫、換頁

   目錄
      1. 小工具
      2. 動畫
      3. 彈簧
      4. 展開和收合
      5. 按「查看…」那一列
      6. 滑鼠滾輪
      7. 畫面跟不上時關掉模糊
      8. 換頁
      9. 網址和上一頁
     10. 選單的選取框
     11. 手機頁首收合
*/

"use strict";

// ==================================================
// 小工具
// ==================================================

const byId = (id) => document.getElementById(id);
const formatLanding = (x, y) => "(" + x + ", " + y + ")";
const wholePercent = (share) => Math.round(share * 100) + "%";

const formatNumber = (value) => String(value).replace(/\B(?=(\d{3})+$)/g, ",");

function make(tag, className = "", ...content) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  element.append(...content);
  return element;
}

function setText(element, message) {
  if (element.textContent !== message) element.textContent = message;
}

function showStatus(id, message, error = false) {
  const element = byId(id);
  setText(element, message);
  element.classList.toggle("error", error);
}

function shadeHeatmapCell(cell, strength) {
  cell.style.setProperty("--heatmap-strength", strength);
  cell.classList.toggle("is-light-cell", strength >= 0.5);
}

function setComparisonBar(id, text, width) {
  const row = byId(id);
  setText(row.querySelector(".validation-error-value"), text);
  row.querySelector(".axis-chart-bar").style.inlineSize = width;
}

function showModelState(state, message) {
  const indicator = byId("model-state");
  if (indicator.dataset.state !== state) indicator.dataset.state = state;
  setText(byId("model-state-text"), message);
}

const whenIdle = window.requestIdleCallback ?? ((work) => setTimeout(work, 200));

function onWidthChange(work) {
  let width = 0;
  whenIdle(() => {
    width = window.innerWidth;
  });
  window.addEventListener("resize", () => {
    if (window.innerWidth === width) return;
    width = window.innerWidth;
    work();
  });
}

// ==================================================
// 動畫
// ==================================================

const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)");

const motionTokens = {
  effects: ["--motion-effects-default", "--motion-ease-effects"],
  spatial: ["--motion-spatial-fast", "--motion-ease-spatial"],
};

const readTokens = new Map();

function motionToken(name) {
  if (!readTokens.has(name)) {
    const styles = getComputedStyle(document.documentElement);
    const [duration, easing] = motionTokens[name].map((token) => styles.getPropertyValue(token));
    readTokens.set(name, { duration: parseFloat(duration), easing: easing.trim() });
  }
  return readTokens.get(name);
}

const runningAnimations = new Set();

function canAnimate(element) {
  return !reduceMotion.matches && !document.hidden && !element.closest("[hidden]");
}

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

function reveal(element, { distance = 8, from = 0 } = {}) {
  if (!canAnimate(element)) return;
  stopAnimations(element);
  animate(element, { opacity: [from, 1] }, "effects");
  if (distance) animate(element, { translate: [`0 ${distance}px`, "0 0"] }, "spatial");
}

function slideFrom(element, distance) {
  if (Math.abs(distance) >= 1 && canAnimate(element)) {
    animate(element, { translate: [`0 ${distance}px`, "0 0"] }, "spatial");
  }
}

// ==================================================
// 彈簧
// ==================================================

function createSpring(value, response, damping, rest) {
  return { value, velocity: 0, target: value, omega: 2 * Math.PI / response, damping, rest };
}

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
    velocity:
      fall * ((side * swing - decay * offset) * cos - (offset * swing + decay * side) * sin),
  };
}

function springResting({ target, rest }, { value, velocity }) {
  return Math.abs(value - target) < rest && Math.abs(velocity) < rest * 20;
}

const mapSprings = (springs, read) =>
  Object.fromEntries(Object.entries(springs).map(([name, spring]) => [name, read(spring)]));

const springTargets = (springs) => mapSprings(springs, ({ target }) => target);

function advanceSprings(springs, seconds) {
  for (const spring of Object.values(springs)) Object.assign(spring, springAt(spring, seconds));
}

function restSprings(springs) {
  for (const spring of Object.values(springs)) {
    Object.assign(spring, { value: spring.target, velocity: 0 });
  }
}

function keyFrames(frames, tolerance) {
  const names = Object.keys(tolerance);
  const fits = (from, to) => {
    for (let index = from + 1; index < to; index += 1) {
      const share = (index - from) / (to - from);
      for (const name of names) {
        const line = frames[from][name] + (frames[to][name] - frames[from][name]) * share;
        if (Math.abs(frames[index][name] - line) > tolerance[name]) return false;
      }
    }
    return true;
  };
  const kept = [0];
  for (let to = 2; to < frames.length; to += 1) {
    if (!fits(kept.at(-1), to)) kept.push(to - 1);
  }
  kept.push(frames.length - 1);
  return kept;
}

function playSprings(springs, tolerance, elements, draw, startTime = null) {
  const every = [];
  const list = Object.values(springs);
  for (let frame = 0; frame < 90; frame += 1) {
    const seconds = frame / 60;
    if (list.every((spring) => springResting(spring, springAt(spring, seconds)))) break;
    every.push(mapSprings(springs, (spring) => springAt(spring, seconds).value));
  }
  if (!every.length) return null;
  every.push(springTargets(springs));
  const last = every.length - 1;
  const kept = keyFrames(every, tolerance);
  const looks = kept.map((frame) => draw(every[frame]));

  elements.forEach((element, index) => Object.assign(element.style, looks.at(-1)[index]));
  watchFrames(last * 1000 / 60);
  try {
    return elements.map((element, index) => {
      const keyframes = looks.map((look, frame) => ({
        ...look[index],
        offset: kept[frame] / last,
      }));
      const animation = element.animate(keyframes, { duration: last * 1000 / 60 });
      if (startTime !== null) animation.startTime = startTime;
      return animation;
    });
  } catch (error) {
    console.warn("略過動畫：", error);
    return null;
  }
}

function catchSprings(springs, playing) {
  const now = Math.max(document.timeline.currentTime, performance.now() - 30);
  advanceSprings(springs, Math.max(now - (playing[0].startTime ?? now), 0) / 1000);
  for (const animation of playing) animation.cancel();
  return now;
}

// ==================================================
// 展開和收合
// ==================================================

const foldResponse = 0.37;
const foldDamping = 0.9;
const foldMargin = 40;
const foldFrames = ".panel, .report-block, #prediction-result";
const folds = new Map();

const folding = {
  page: null,
  aim: null,
  frame: 0,
  playing: null,
  scroll: createSpring(0, foldResponse, foldDamping, 0.25),
  dressed: [],
  covers: [],
  waiting: [],
};

const boxOf = (element) => element.getBoundingClientRect();
const toPixel = (value) => Math.round(value * window.devicePixelRatio) / window.devicePixelRatio;
const isBelow = (element, { node }) => boxOf(element).top > boxOf(node).bottom - 1;

function foldSprings() {
  const moving = [...folds.values()]
    .map(({ hidden }, index) => ["fold" + index, hidden])
    .filter(([, hidden]) => hidden);
  return { scroll: folding.scroll, ...Object.fromEntries(moving) };
}

function undressFolds() {
  for (const cover of folding.covers) cover.remove();
  for (const element of folding.dressed) {
    for (const name of element.matches(".workspace") ? ["translate"] : ["transform", "opacity"]) {
      element.style.removeProperty(name);
    }
  }
  Object.assign(folding, { dressed: [], covers: [] });
}

function finishFolds() {
  if (!folding.page) return;
  cancelAnimationFrame(folding.frame);
  for (const animation of folding.playing ?? []) animation.cancel();
  undressFolds();
  for (const { node, opening, close } of folds.values()) {
    node.classList.remove("is-closing");
    if (opening) continue;
    close();
    node.style.removeProperty("padding-block-end");
  }
  folds.clear();

  void folding.page.offsetHeight;
  folding.page.classList.remove("is-folding");
  Object.assign(folding.scroll, { value: 0, velocity: 0 });
  Object.assign(folding, { page: null, aim: null, frame: 0, playing: null });
  for (const work of folding.waiting.splice(0)) work();
}

function whenSettled(work) {
  requestAnimationFrame(() => {
    if (folding.page) {
      folding.waiting.push(work);
    } else {
      work();
    }
  });
}

onWidthChange(() => {
  finishFolds();
  for (const frame of document.querySelectorAll('[style*="--rim-end"]')) {
    frame.style.removeProperty("--rim-end");
  }
});

function foldOn(page) {
  if (folding.page !== page) finishFolds();
  folding.page = page;
}

function fold(node, opening, { aim = (seen) => seen, close = () => {}, beside = [], space } = {}) {
  const page = node.closest(".workspace");
  if (!canAnimate(node)) {
    finishFolds();
    if (!opening) close();
    if (isStaying(page)) window.scrollTo(0, aim(window.scrollY, opening));
    return;
  }
  foldOn(page);
  folding.aim = (seen) => isStaying(page) ? aim(seen, opening) : seen;
  node.classList.toggle("is-closing", !opening);
  folds.set(node, {
    node,
    hidden: null,
    wasOpen: !opening,
    ...folds.get(node),
    opening,
    close,
    beside,
    fixedSpace: space,
  });

  folding.frame ||= requestAnimationFrame(playFolds);
}

function glide(node, aim) {
  const page = node.closest(".workspace");
  if (!isStaying(page)) return;
  if (!canAnimate(node)) {
    window.scrollTo(0, aim(window.scrollY));
    return;
  }
  foldOn(page);
  folding.aim = aim;
  folding.frame ||= requestAnimationFrame(playFolds);
}

function settledBox(element) {
  const { top, bottom } = boxOf(element);
  const gone = [...folds.values()].reduce(
    (sum, item) => sum + (!item.opening && isBelow(element, item) ? item.space : 0),
    0,
  );
  return { top: top + window.scrollY - gone, bottom: bottom + window.scrollY - gone };
}

function measureFold(node) {
  const closed = node.matches("details") ? boxOf(node.firstElementChild).height : 0;
  const space = boxOf(node).height - closed;
  const whole = Math.ceil(space * window.devicePixelRatio - 0.1) / window.devicePixelRatio;
  if (whole > space) {
    node.style.paddingBlockEnd =
      (parseFloat(node.style.paddingBlockEnd) || 0) + whole - space + "px";
  }
  return whole;
}

function playFolds() {
  const { page, scroll } = folding;
  folding.frame = 0;
  const startTime = folding.playing && catchSprings(foldSprings(), folding.playing);
  folding.playing = null;
  undressFolds();
  page.classList.add("is-folding");
  const items = [...folds.values()];
  for (const item of items) item.space = item.fixedSpace ?? measureFold(item.node);

  const seen = window.scrollY - scroll.value;
  const gone = items.reduce((sum, { opening, space }) => sum + (opening ? 0 : space), 0);
  const end = document.documentElement.scrollHeight - gone - window.innerHeight;
  window.scrollTo(0, Math.max(Math.min(folding.aim(seen), end), 0));
  scroll.value = window.scrollY - seen;

  const above = (element) =>
    items.filter((item) => item.node !== element && isBelow(element, item));
  const outside = (edge) => Math.max(0, edge - window.innerHeight - foldMargin);
  for (const item of items) {
    const { node, opening, wasOpen, space } = item;
    const edge = boxOf(node).bottom;
    const others = above(node);
    const shown = Math.min(
      space,
      outside(
        edge - others.reduce((sum, { opening: stays, space: all }) => sum + (stays ? 0 : all), 0),
      ),
    );
    if (!item.hidden) {
      const now = outside(
        edge + scroll.value - others.reduce((sum, { hidden }) => sum + (hidden?.value ?? 0), 0),
      );
      item.hidden = createSpring(
        wasOpen ? Math.min(space, now) : space,
        foldResponse,
        foldDamping,
        0.25,
      );
      item.range = Math.max(space - (opening ? shown : item.hidden.value), 1);
    }
    item.hidden.target = opening ? shown : space;
  }
  const springs = foldSprings();

  for (const spring of Object.values(springs)) spring.value = toPixel(spring.value);

  const moves = new Map();
  const frames = new Map();
  const bare = [];
  const add = (map, key, item) => map.set(key, [...(map.get(key) ?? []), item]);
  for (const item of items) {
    let framed = false;
    for (let at = item.node; at !== page; at = at.parentElement) {
      if (at.matches(foldFrames)) {
        framed = true;
        add(frames, at, item);
      }
      for (let next = at.nextElementSibling; next; next = next.nextElementSibling) {
        if (!next.offsetHeight || !isBelow(next, item)) continue;
        add(moves, next, item);
        if (!framed && !bare.includes(item)) bare.push(item);
      }
    }
    for (const frame of item.beside) add(frames, frame, item);
  }

  const covers = [];
  const rims = [];
  const outer = (element) => {
    const room = element.parentElement.closest(".panel, .workspace");
    const { left, top } = boxOf(room);
    return { left: left + room.clientLeft, top: top + room.clientTop };
  };
  const total = (list) => list.reduce((sum, { space }) => sum + space, 0);

  for (const item of bare) {
    const box = boxOf(item.node);
    const list = [...(moves.get(item.node) ?? []), item];
    covers.push({
      after: item.node,
      list,
      origin: outer(item.node),
      left: box.left - 2,
      width: box.width + 4,
      top: box.bottom + 1,
      strip: 0,
      height: item.space,
    });
  }
  for (const [frame, inside] of frames) {
    const box = boxOf(frame);
    const { paddingBottom, backgroundColor } = getComputedStyle(frame);

    const strip = parseFloat(paddingBottom) + frame.clientTop - 1;
    const spread = frame.matches(".panel") ? 14 : 2;
    const height = box.height - total(inside);

    if (!frame.style.getPropertyValue("--rim-end")) rims.push([frame, height + "px"]);
    covers.push({
      after: frame,
      list: [...(moves.get(frame) ?? []), ...inside],
      origin: outer(frame),
      left: box.left - spread,
      width: box.width + 2 * spread,
      top: box.bottom - strip,
      strip,
      height: strip + total(inside) + foldMargin,
      look: {
        frame,
        className: frame.classList[0],
        left: spread,
        width: box.width,
        height,
        backgroundColor,
      },
    });
  }

  const dressed = [];
  const lift = (list, name) => list.reduce((sum, { hidden }) => sum + hidden[name], 0);
  const seenAt = (top, list) =>
    Math.min(top + scroll.value - lift(list, "value"), top - lift(list, "target"));
  const dress = (element, look) => dressed.push({ element, ...look });
  for (const [element, list] of moves) {
    const { top } = boxOf(element);
    if (seenAt(top, above(element)) < window.innerHeight + foldMargin) dress(element, { list });
  }
  for (const { node } of items) {
    if (!node.matches("details, fieldset")) continue;
    const content = node.matches("details") ? node.lastElementChild : node;
    const existing = dressed.find(({ element }) => element === content);
    if (existing) {
      existing.fade = folds.get(node);
    } else {
      dress(content, { fade: folds.get(node) });
    }
  }
  for (const [frame, end] of rims) frame.style.setProperty("--rim-end", end);
  for (const { after, list, origin, left, width, top, strip, height, look } of covers) {
    const travel = total(list);
    const curtain = make("div");
    const cover = make("div", "fold-cover", curtain);
    cover.setAttribute("aria-hidden", "true");
    Object.assign(cover.style, {
      left: left - origin.left + "px",
      top: top - origin.top - travel + "px",
      width: width + "px",
      height: travel + height + "px",
    });
    Object.assign(curtain.style, { top: travel + "px", height: height + "px" });
    if (look) {
      const rim = make("div", look.className);
      Object.assign(rim.style, {
        left: look.left + "px",
        top: strip - look.height + "px",
        width: look.width + "px",
        height: look.height + "px",
        backgroundColor: look.backgroundColor,
      });
      rim.style.setProperty("--rim-end", look.frame.style.getPropertyValue("--rim-end"));
      curtain.append(rim);
    }
    after.after(cover);
    folding.covers.push(cover);
    dress(curtain, { list });
  }

  if (scroll.value || scroll.velocity) {
    for (const shown of document.querySelectorAll(".workspace:not([hidden])")) {
      dress(shown, { page: true });
    }
  }

  folding.dressed = dressed.map(({ element }) => element);
  const names = new Map(items.map((item, index) => [item, "fold" + index]));
  const draw = (values) =>
    dressed.map(({ list, fade, page: whole }) => {
      const look = {};
      if (whole) look.translate = `0 ${values.scroll.toFixed(2)}px`;
      if (list) {
        const up = list.reduce((sum, item) => sum + values[names.get(item)], 0);
        look.transform = `translateY(${(-up).toFixed(2)}px)`;
      }
      if (fade) {
        look.opacity = Math.min(
          Math.max((fade.space - values[names.get(fade)]) / fade.range, 0),
          1,
        ).toFixed(4);
      }
      return look;
    });
  const tolerance = Object.fromEntries(Object.keys(springs).map((name) => [name, 0.25]));
  folding.playing = playSprings(springs, tolerance, folding.dressed, draw, startTime);

  if (!folding.playing?.length) {
    finishFolds();
    return;
  }

  const [first] = folding.playing;
  first.addEventListener("finish", () => {
    if (first === folding.playing?.[0] && !folding.frame) finishFolds();
  });
}

// ==================================================
// 按「查看…」那一列
// ==================================================

const pressedTop = new WeakMap();
const foldAims = new WeakMap();

function scrollToShow(top, bottom) {
  const { scrollPaddingTop, scrollPaddingBottom } = getComputedStyle(document.documentElement);
  return Math.min(
    bottom - window.innerHeight + (parseFloat(scrollPaddingBottom) || 0),
    top - (parseFloat(scrollPaddingTop) || 0),
  );
}

function scrollToRestore(details, seen) {
  const { top, bottom } = settledBox(details.firstElementChild);
  const wanted = pressedTop.get(details) ?? top - seen;
  return seen + Math.min(0, Math.max(top - seen - wanted, bottom - seen - window.innerHeight));
}

function aimDetails(details, seen, opening) {
  if (!opening) return scrollToRestore(details, seen);
  const { top } = settledBox(details.firstElementChild);
  return Math.max(seen, scrollToShow(top, settledBox(details.lastElementChild).bottom));
}

const isOpening = (details) => details.open && !details.classList.contains("is-closing");

function setDetailsOpen(details, opening) {
  if (opening === isOpening(details)) return;

  if (opening && !details.open) pressedTop.set(details, boxOf(details.firstElementChild).top);
  if (opening) details.open = true;
  const aim = foldAims.get(details) ?? aimDetails;
  const play = isLayered(details) ? slideBelow : fold;
  play(details, opening, {
    aim: (seen, stays) => aim(details, seen, stays),
    close: () => {
      details.open = false;
    },
  });
}

const isLayered = (details) => getComputedStyle(details.lastElementChild).position === "absolute";

function slideBelow(details, opening, { aim, close }) {
  details.classList.toggle("is-closing", !opening);
  glide(details, (seen) => aim(seen, opening));
  if (opening) return;
  const sliding = details.parentElement
    .getAnimations({ subtree: true })
    .filter(({ transitionProperty }) => transitionProperty === "translate");
  Promise.allSettled(sliding.map(({ finished }) => finished)).then(() => {
    if (!details.classList.contains("is-closing")) return;
    details.classList.remove("is-closing");
    close();
  });
}

let unprepared = [];

function prepareFolds() {
  const waiting = unprepared.length;
  unprepared = [...document.querySelectorAll("details:not([open])")];
  if (!waiting) whenIdle(prepareNextFold);
}

function prepareNextFold() {
  const details = unprepared.shift();
  if (!details) {
    frameWatch.on ??= true;
    return;
  }

  void details.lastElementChild.offsetHeight;
  whenIdle(prepareNextFold);
}

const foldRow = ":is(.report-details, .choice) > summary";

document.addEventListener("click", (event) => {
  const summary = event.target.closest(foldRow);
  if (!summary || event.defaultPrevented) return;
  event.preventDefault();
  const details = summary.parentElement;
  setDetailsOpen(details, !isOpening(details));
});

for (const choice of document.querySelectorAll(".choice")) {
  choice.addEventListener("click", ({ detail, target }) => {
    if (detail && target.closest("label")) setDetailsOpen(choice, false);
  });
  choice.addEventListener("keydown", (event) => {
    const choosing = event.target instanceof HTMLInputElement && ["Enter", " "].includes(event.key);
    if (!choice.open || !(choosing || event.key === "Escape")) return;
    event.preventDefault();
    if (choosing && !event.target.checked) event.target.click();
    setDetailsOpen(choice, false);
  });
  choice.addEventListener("toggle", () => {
    if (!choice.open && choice.contains(document.activeElement)) {
      choice.firstElementChild.focus({ preventScroll: true });
    }
  });

  const leave = (target) => {
    if (choice.open && target && !choice.contains(target) && isLayered(choice)) {
      setDetailsOpen(choice, false);
    }
  };
  choice.addEventListener("focusout", ({ relatedTarget }) => leave(relatedTarget));
  document.addEventListener("pointerdown", ({ target }) => leave(target));
}

document.addEventListener("touchstart", () => {}, { passive: true });

let lastPress = null;

document.addEventListener(
  "click",
  (event) => {
    if (!event.detail) return;
    const { timeStamp, clientX, clientY } = event;
    const summary = event.target.closest(foldRow);
    const repeated =
      lastPress &&
      timeStamp - lastPress.timeStamp < 600 &&
      Math.hypot(clientX - lastPress.clientX, clientY - lastPress.clientY) < 16;
    if (repeated && summary !== lastPress.summary) {
      event.preventDefault();
      event.stopPropagation();
      lastPress.summary.click();
    }
    const pressed = repeated ? lastPress.summary : summary;
    lastPress = pressed && { summary: pressed, timeStamp, clientX, clientY };
  },
  true,
);

// ==================================================
// 滑鼠滾輪
// ==================================================

const wheelResponse = 0.4;
const innerScrolls = ".file-list, .table-wrap";

const wheel = {
  roll: createSpring(0, wheelResponse, 1, 0.5),
  frame: 0,
  last: 0,
  seen: 0,
  innerAt: -Infinity,
  late: 0,
};

const rollsInside = (box, step) =>
  box &&
  box.scrollHeight > box.clientHeight &&
  (step < 0 ? box.scrollTop > 0 : box.scrollTop + box.clientHeight < box.scrollHeight - 1);

function stopRolling() {
  cancelAnimationFrame(wheel.frame);
  wheel.frame = 0;
}

function rollStep(now) {
  const { roll } = wheel;
  wheel.frame = 0;

  if (Math.abs(window.scrollY - wheel.seen) > 1) return;
  const took = now - wheel.last;
  wheel.late = took > slowFrame ? wheel.late + 1 : Math.max(0, wheel.late - 0.2);
  if (wheel.late > 6) {
    window.removeEventListener("wheel", rollPage);
    window.scrollTo({ top: roll.target, behavior: "smooth" });
    return;
  }
  wheel.last = now;
  Object.assign(roll, springAt(roll, Math.min(Math.max(took, 0), 64) / 1000));
  const arrived = springResting(roll, roll);
  window.scrollTo(0, arrived ? roll.target : roll.value);
  wheel.seen = window.scrollY;
  if (!arrived) wheel.frame = requestAnimationFrame(rollStep);
}

function rollPage(event) {
  const { deltaX, deltaY, wheelDeltaY } = event;

  const notched =
    event.deltaMode === 0 &&
    wheelDeltaY &&
    wheelDeltaY % 120 === 0 &&
    wheelDeltaY !== -3 * deltaY &&
    !deltaX;

  if (
    !notched ||
    !event.cancelable ||
    event.defaultPrevented ||
    event.ctrlKey ||
    event.shiftKey ||
    reduceMotion.matches
  ) {
    return;
  }
  if (rollsInside(event.target.closest?.(innerScrolls), deltaY)) wheel.innerAt = event.timeStamp;

  if (event.timeStamp - wheel.innerAt < 300) return;
  event.preventDefault();
  const { roll } = wheel;
  if (!wheel.frame) {
    window.scrollTo(0, window.scrollY);
    Object.assign(roll, { value: window.scrollY, velocity: 0, target: window.scrollY });
    Object.assign(wheel, {
      seen: window.scrollY,
      last: performance.now(),
      frame: requestAnimationFrame(rollStep),
    });
  }
  const end = document.documentElement.scrollHeight - window.innerHeight;
  roll.target = Math.min(Math.max(roll.target + deltaY, 0), end);
}

if (
  window.matchMedia("(hover: hover) and (pointer: fine)").matches && !/Mac/.test(navigator.platform)
) {
  window.addEventListener("wheel", rollPage, { passive: false });
}

// ==================================================
// 畫面跟不上時關掉模糊
// ==================================================

const slowFrame = 25;

const frameWatch = {
  on: null,
  until: 0,
  request: 0,
  last: 0,
  time: 0,
  slowTime: 0,
  rounds: 0,
  smooth: 0,
};

function useLiteEffects() {
  frameWatch.on = false;
  document.documentElement.classList.add("is-lite");
  window.removeEventListener("wheel", rollPage);
}

function judgeFrames() {
  const share = frameWatch.slowTime / frameWatch.time;
  const { rounds, smooth } = frameWatch;
  Object.assign(frameWatch, {
    time: 0,
    slowTime: 0,
    rounds: rounds + 1,
    smooth: share > 0.25 ? 0 : smooth + 1,
  });
  if (share > 0.5) {
    useLiteEffects();
  } else if (frameWatch.smooth === 4 || frameWatch.rounds === 12) {
    frameWatch.on = false;
  }
}

function watchFrame(now) {
  frameWatch.request = 0;
  if (!frameWatch.on) return;
  if (frameWatch.last) {
    const took = Math.min(now - frameWatch.last, 100);
    frameWatch.time += took;
    if (took > slowFrame) frameWatch.slowTime += took;
    if (frameWatch.time > 500) judgeFrames();
  }
  if (now > frameWatch.until) return;
  frameWatch.last = now;
  frameWatch.request = requestAnimationFrame(watchFrame);
}

function watchFrames(lasting = 100) {
  frameWatch.until = Math.max(frameWatch.until, performance.now() + lasting);
  if (!frameWatch.on || frameWatch.request) return;
  frameWatch.last = 0;
  frameWatch.request = requestAnimationFrame(watchFrame);
}

const isMoving = () => performance.now() < frameWatch.until + 400;

window.addEventListener("scroll", () => watchFrames(), { passive: true });
if (navigator.deviceMemory <= 2) useLiteEffects();

// ==================================================
// 換頁
// ==================================================

const siteHeader = document.querySelector(".site-header");
const brand = byId("home-link");
const pageArea = byId("top");
const navigation = byId("site-navigation");
const bottomNavigation = byId("bottom-navigation");
const wideLayout = window.matchMedia("(min-width: 46rem)");
let activeView = null;
let pageTurn = null;

const views = ["training", "prediction", "target"].map((name) => ({
  id: name + "-view",
  page: byId(name + "-view"),
  link: byId(name + "-link"),
  mobileLink: byId("mobile-" + name + "-link"),
  heading: byId(name + "-heading") ?? byId("training-data-summary-heading"),
}));

function markCurrentLinks(view) {
  for (const item of views) {
    for (const link of [item.link, item.mobileLink]) {
      if (item === view) {
        link.setAttribute("aria-current", "page");
      } else {
        link.removeAttribute("aria-current");
      }
    }
  }
  for (const state of lensNavs) restLens(state);
}

function showView(view, moveFocus = false) {
  activeView = view;

  for (const block of view.page.querySelectorAll(".is-in-line")) {
    block.classList.remove("is-in-line");
  }
  for (const item of views) item.page.hidden = item !== view && !pageTurn;
  markCurrentLinks(view);
  if (!moveFocus) return;
  window.scrollTo(0, 0);
  view.heading.focus({ preventScroll: true });
}

const pageResponse = { held: 0.2, released: 0.46 };
const pageLandingDelay = 200;
const pageEdge = 80;
let turnedBefore = false;

function startPageTurn(lens) {
  turnedBefore = true;
  pageArea.classList.add("is-turning");

  const scrolled = activeView === views[0] ? 0 : window.scrollY;
  const shift = lens.axis === "x" ? pageArea.clientWidth : window.innerHeight + pageEdge + scrolled;
  pageTurn = { lens, start: activeView.page.offsetTop, shift, landing: null };

  lens.springs.page.rest = 0.1 * lens.span / Math.max(shift * (views.length - 1), lens.span);

  stackPages(activeView, () => window.scrollY);
  followPageTurn(lens);
}

function stackPages(inFlow, offsetOf) {
  for (const view of views) {
    const { page } = view;
    const beside = view !== inFlow;
    page.hidden = false;
    page.classList.toggle("is-beside", beside);
    page.style.top = beside ? pageTurn.start + offsetOf(view) + "px" : "";
  }
}

function pageLook({ axis, span }, index, position) {
  const away = Math.min(Math.max(position / span, 0), 1) * (views.length - 1) - index;
  const slide = (-away * pageTurn.shift).toFixed(2) + "px";
  if (axis === "x") {
    return { transform: `translate(${slide}, 0)`, opacity: (1 - 0.3 * Math.abs(away)).toFixed(4) };
  }

  return { transform: `translate(0, ${slide})`, opacity: 1 };
}

function followPageTurn(lens) {
  if (pageTurn?.lens !== lens) return;
  const position = lens.springs.page.value;
  views.forEach(({ page }, index) => Object.assign(page.style, pageLook(lens, index, position)));
  watchFrames();
}

function landPageTurn(view) {
  const header = requestAnimationFrame(() => fitHeader({ top: true }));
  pageTurn.landing = { view, header, timer: setTimeout(finishPageLanding, pageLandingDelay) };
  markCurrentLinks(view);
}

function finishPageLanding() {
  if (!pageTurn?.landing) return;
  const { view, timer } = pageTurn.landing;
  pageTurn.landing = null;
  clearTimeout(timer);
  updateAddress(view);

  const scrolled = window.scrollY;
  stackPages(view, (other) => other === activeView ? -scrolled : 0);
  showView(view, true);
}

function cancelPageLanding() {
  if (!pageTurn?.landing) return false;
  const { header, timer } = pageTurn.landing;
  pageTurn.landing = null;
  clearTimeout(timer);
  cancelAnimationFrame(header);
  fitHeader(scrolledTo);
  markCurrentLinks(activeView);
  return true;
}

function finishPageTurn() {
  finishPageLanding();
  if (!pageTurn) return;
  pageTurn = null;
  pageArea.classList.remove("is-turning");
  for (const view of views) {
    const { page } = view;
    page.hidden = view !== activeView;
    page.classList.remove("is-beside");
    for (const name of ["top", "transform", "opacity"]) page.style.removeProperty(name);
  }
  prepareHiddenPage();
}

for (const view of views) {
  if (view === viewFromLocation()) continue;
  for (const block of view.page.querySelectorAll(".panel, .report-block")) {
    if (!block.querySelector(".report-block")) block.classList.add("is-in-line");
  }
}

let preparing = 0;
let unpreparedViews = [];

function prepareHiddenPage() {
  unpreparedViews = views.filter((view) => view !== activeView);
  preparing ||= whenIdle(prepareNextBlock);
}

function prepareNextBlock() {
  preparing = 0;
  const { page, heading } = unpreparedViews[0];

  void heading.offsetHeight;
  const next = page.querySelector(".is-in-line");
  if (next) {
    next.classList.remove("is-in-line");
  } else {
    unpreparedViews.shift();
  }
  if (unpreparedViews.length) {
    preparing = whenIdle(prepareNextBlock);
  } else if (!rehearsePageTurn()) {
    prepareFolds();
  }
}

onWidthChange(prepareHiddenPage);

function rehearsePageTurn() {
  if (turnedBefore || reduceMotion.matches) return false;
  const lens = lensNavs.find(isShown);
  if (isMoving() || !canAnimate(lens.nav) || !measureLens(lens)) {
    setTimeout(prepareHiddenPage, 500);
    return false;
  }
  updateLensField(lens);

  lens.nav.classList.add("is-lensing", "is-rehearsing");
  startPageTurn(lens);
  for (const view of views) {
    if (view !== activeView) view.page.style.opacity = 0.01;
  }
  const rehearsal = pageTurn;
  setTimeout(() => {
    lens.nav.classList.remove("is-rehearsing");

    if (!lens.drag && !lens.playing && (!pageTurn || pageTurn === rehearsal)) placeLens(lens);
  }, 250);
  return true;
}

const isStaying = (page) => page === (pageTurn?.landing?.view ?? activeView)?.page;

// ==================================================
// 網址和上一頁
// ==================================================

function viewFromLocation() {
  return views.find((view) => window.location.hash === "#" + view.id) ?? views[0];
}

function updateAddress(view) {
  const hash = "#" + view.id;
  if (window.location.hash !== hash) window.history.pushState(null, "", hash);
}

function restoreAddress() {
  if (viewFromLocation() !== activeView) updateAddress(activeView);
}

function openView(view) {
  if (pageTurn?.landing?.view === view) return;

  const back = cancelPageLanding();
  if (view === activeView) {
    restoreAddress();
    if (!back) returnToTop();
    return;
  }
  const lens = lensNavs.find(isShown);
  if (canAnimate(lens.nav) && (lens.rects || measureLens(lens))) {
    catchLens(lens);
    startPageTurn(lens);
    landPageTurn(view);
    return;
  }
  finishPageTurn();
  updateAddress(view);
  showView(view, true);
}

function returnToTop() {
  stopRolling();
  window.scrollTo({ top: 0, behavior: reduceMotion.matches ? "instant" : "smooth" });
  activeView.heading.focus({ preventScroll: true });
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

brand.addEventListener("click", (event) => navigate(event, pageTurn?.landing?.view ?? activeView));

window.addEventListener("popstate", (event) => {
  const view = viewFromLocation();
  if (view === activeView && !pageTurn?.landing) return;
  if (!event.hasUAVisualTransition) {
    openView(view);
    return;
  }

  cancelPageLanding();
  finishPageTurn();
  showView(view, true);
});

window.history.scrollRestoration = "manual";

window.addEventListener("pagehide", () => {
  window.history.scrollRestoration = "auto";
});

window.addEventListener("pageshow", () => {
  window.history.scrollRestoration = "manual";
});

// ==================================================
// 選單的選取框
// ==================================================

const svgNamespace = "http://www.w3.org/2000/svg";
const lensDefs = svgElement("svg", { class: "lens-defs", "aria-hidden": true, focusable: false });
document.body.append(lensDefs);
const lensNavs = [];

const lensGrow = 8;
const lensMaxStretch = 0.05;
const lensSlop = 6;
const lensTaps = [[-1, -3], [3, -1], [-3, 1], [1, 3]];
const flickSpeed = 0.2;
const flickWindow = 50;
const flickReach = 0.995 / (1 - 0.995);
let lensClickGuardUntil = 0;

function liftScale(width, height) {
  return [1 + lensGrow / width, 1 + lensGrow / height];
}

function lensField(w, h) {
  const r = Math.min(w, h) / 2;
  const short = Math.min(w, h);
  const bezel = short * 0.44;

  const bend = short * 0.09;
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
      const depth =
        r - Math.hypot(Math.max(qx, 0), Math.max(qy, 0)) - Math.min(Math.max(qx, qy), 0);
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
    blur: 1.8,
  };
}

function setAttributes(element, attributes) {
  for (const [name, value] of Object.entries(attributes)) element.setAttribute(name, value);
  return element;
}

function svgElement(name, attributes) {
  return setAttributes(document.createElementNS(svgNamespace, name), attributes);
}

function bendLens(scale) {
  const step = 0.125 / (devicePixelRatio * scale);
  return lensTaps.flatMap(([x, y], index) => [
    svgElement("feColorMatrix", {
      in: "field",
      type: "matrix",
      values: `1 0 0 0 ${x * step}  0 1 0 0 ${y * step}  0 0 1 0 0  0 0 0 1 0`,
      result: "field" + index,
    }),
    svgElement("feDisplacementMap", {
      in: "SourceGraphic",
      in2: "field" + index,
      scale,
      xChannelSelector: "R",
      yChannelSelector: "G",
      result: "bent" + index,
    }),
  ]);
}

function mixLayers(first, second, share, result) {
  return svgElement("feComposite", {
    in: first,
    in2: second,
    operator: "arithmetic",
    k2: share,
    k3: share,
    result,
  });
}

function setLensFilter(filter, field) {
  const { box } = field;
  setAttributes(filter, {
    ...box,
    filterUnits: "userSpaceOnUse",
    primitiveUnits: "userSpaceOnUse",
    "color-interpolation-filters": "sRGB",
  });
  filter.replaceChildren(
    svgElement("feImage", {
      ...box,
      preserveAspectRatio: "none",
      result: "field",
      href: field.href,
    }),
    ...bendLens(field.scale),
    mixLayers("bent0", "bent1", 0.5, "upper"),
    mixLayers("bent2", "bent3", 0.5, "lower"),
    mixLayers("upper", "lower", 0.5, "bent"),
    svgElement("feColorMatrix", {
      in: "field",
      type: "matrix",
      values: "0 0 0 0 0  0 0 0 0 0  0 0 0 0 0  0 0 1 0 0",
      result: "rim",
    }),
    svgElement("feGaussianBlur", { in: "bent", stdDeviation: field.blur, result: "soft" }),
    svgElement("feComposite", { in: "soft", in2: "rim", operator: "in", result: "frosted" }),
    svgElement("feComposite", { in: "bent", in2: "rim", operator: "out", result: "sharp" }),
    mixLayers("frosted", "sharp", 1, "glass"),
  );
}

function updateLensField(state) {
  clearTimeout(state.fieldTimer);
  const { w, h } = state.held;
  const key = [Math.round(w), Math.round(h), devicePixelRatio].join();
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

  const scale = box.width / nav.offsetWidth || 1;
  state.scale = scale;
  state.left = box.left + nav.clientLeft * scale;
  state.top = box.top + nav.clientTop * scale;
  state.rects = links.map((link) => {
    const rect = link.getBoundingClientRect();
    return {
      x: (rect.left - state.left) / scale,
      y: (rect.top - state.top) / scale,
      w: rect.width / scale,
      h: rect.height / scale,
    };
  });
  const layoutKey = state.rects
    .flatMap(({ x, y, w, h }) => [x, y, w, h].map((value) => value.toFixed(2)))
    .join();
  if (layoutKey === state.layoutKey) return true;
  state.layoutKey = layoutKey;

  const [first, second] = state.rects;
  state.axis = Math.abs(second.y - first.y) > Math.abs(second.x - first.x) ? "y" : "x";
  const [liftX, liftY] = liftScale(first.w, first.h);
  const held = { w: first.w * liftX, h: first.h * liftY };
  state.lift = [liftX, liftY];
  state.held = held;

  const span = state.rects.at(-1)[state.axis] - first[state.axis];
  state.span = span;
  state.length = state.axis === "x" ? first.w : first.h;
  const reach = (size, travel, lift) =>
    ((travel + size / 2 + 6) * lift * (1 + lensMaxStretch)).toFixed(2) + "px";
  const properties = {
    "--lens-x": first.x + first.w / 2 + "px",
    "--lens-y": first.y + first.h / 2 + "px",
    "--lens-w": first.w + "px",
    "--lens-h": first.h + "px",
    "--lift-x": liftX,
    "--lift-y": liftY,
    "--lens-round": Math.min(held.w, held.h) / 2 + "px",
    "--lens-glare": Math.hypot(first.w, first.h) * 0.3 + "px",
    "--cutout-x": reach(first.w, state.axis === "x" ? span : 0, liftX),
    "--cutout-y": reach(first.h, state.axis === "y" ? span : 0, liftY),
  };

  const sides = [held.w, held.h, Math.min(held.w, held.h) / 2];
  const [width, height, round] = sides.map((value) => value.toFixed(2));
  const hole =
    `<svg xmlns='${svgNamespace}' viewBox='0 0 ${width} ${height}' preserveAspectRatio='none'>` +
    `<rect width='${width}' height='${height}' rx='${round}'/></svg>`;
  properties["--lens-hole"] = `url("data:image/svg+xml,${encodeURIComponent(hole)}")`;
  for (const [name, value] of Object.entries(properties)) nav.style.setProperty(name, value);
  state.rects.forEach((rect, index) => {
    for (const copies of state.copies) {
      Object.assign(copies[index].style, {
        left: rect.x - first.x - first.w / 2 + "px",
        top: rect.y - first.y - first.h / 2 + "px",
        width: rect.w + "px",
        height: rect.h + "px",
      });
    }
  });
  clearTimeout(state.fieldTimer);
  state.fieldTimer = setTimeout(() => whenIdle(() => updateLensField(state)), 150);
  return true;
}

function lensLooks(state, { position, size, stretch }) {
  const [liftX, liftY] = state.lift;

  const extra = (state.length + lensGrow * size) * Math.max(stretch - 1, 0) / 2;
  const place = Math.min(Math.max(position, extra), state.span - extra);
  const [x, y] = state.axis === "x" ? [place, 0] : [0, place];
  const thin = 1 / Math.sqrt(stretch);
  const [along, across] = state.axis === "x" ? [stretch, thin] : [thin, stretch];
  const sx = (1 + (liftX - 1) * size) / liftX * along;
  const sy = (1 + (liftY - 1) * size) / liftY * across;
  const lift = Math.min(Math.max(size, 0), 1);

  const glass = Math.min(lift * 2, 1).toFixed(4);
  const solid = Math.min((1 - lift) * 2, 1).toFixed(4);
  const move = `translate(${x.toFixed(3)}px, ${y.toFixed(3)}px)`;
  const well = `${move} scale(${(sx * liftX).toFixed(5)}, ${(sy * liftY).toFixed(5)})`;
  const lens = `${move} scale(${sx.toFixed(5)}, ${sy.toFixed(5)})`;
  const undo =
    `scale(${(1 / sx).toFixed(5)}, ${(1 / sy).toFixed(5)}) ` +
    `translate(${(-x).toFixed(3)}px, ${(-y).toFixed(3)}px)`;
  return [
    { transform: well, opacity: solid },
    { transform: lens },
    { transform: undo },
    { transform: lens },
    { transform: undo },
    { transform: lens, opacity: glass },
  ];
}

function drawLens(state) {
  const looks = lensLooks(state, mapSprings(state.springs, ({ value }) => value));
  state.layers.forEach((layer, index) => Object.assign(layer.style, looks[index]));
}

function catchLens(state) {
  cancelAnimationFrame(state.frame);
  if (state.frame) state.caught = state.time;
  state.frame = 0;
  if (!state.playing) return;
  state.caught = catchSprings(state.springs, state.playing);
  state.playing = null;
}

function renewLayers(state) {
  state.layers = state.layers.map((layer) => {
    const copy = layer.cloneNode(false);
    copy.append(...layer.childNodes);
    layer.replaceWith(copy);
    return copy;
  });
  state.animated = false;
}

function placeLens(state) {
  catchLens(state);
  state.caught = null;
  restSprings(state.springs);
  drawLens(state);
  if (state.drag) return;
  state.nav.classList.remove("is-lensing");
  if (pageTurn?.lens === state) finishPageTurn();
}

function followSprings(state) {
  if (reduceMotion.matches) {
    placeLens(state);
    return;
  }
  if (state.frame) return;
  if (state.animated) renewLayers(state);
  let last = performance.now();
  state.time = null;
  state.caught = null;
  const step = (now) => {
    state.time = now;
    advanceSprings(state.springs, Math.min(Math.max(now - last, 0), 64) / 1000);
    last = Math.max(now, last);
    const moving = Object.values(state.springs).some((spring) => !springResting(spring, spring));
    if (!moving) restSprings(state.springs);
    drawLens(state);
    followPageTurn(state);
    state.frame = moving ? requestAnimationFrame(step) : 0;
  };
  state.frame = requestAnimationFrame(step);
}

function lensTolerance({ span, length }) {
  const travel = (pageTurn?.shift ?? 0) * (views.length - 1);
  return {
    position: 0.1,
    page: 0.25 * span / Math.max(travel, span),
    size: 0.1 / lensGrow,
    stretch: 0.1 / length,
  };
}

function playLens(state) {
  const { nav, springs } = state;
  const startTime =
    state.caught !== null && document.timeline.currentTime - state.caught < 100
      ? state.caught
      : null;
  state.caught = null;
  if (!canAnimate(nav)) {
    placeLens(state);
    return;
  }

  const layers = nav.classList.contains("is-lensing") ? state.layers : state.layers.slice(0, 1);
  const turning = pageTurn?.lens === state;
  const target = lensLooks(state, springTargets(springs));
  state.layers.forEach((layer, index) => Object.assign(layer.style, target[index]));
  state.animated = true;
  state.playing = playSprings(
    springs,
    lensTolerance(state),
    [...layers, ...(turning ? views.map(({ page }) => page) : [])],
    (values) => [
      ...lensLooks(state, values).slice(0, layers.length),
      ...(turning ? views.map((_, index) => pageLook(state, index, values.page)) : []),
    ],
    startTime,
  );
  if (!state.playing) {
    placeLens(state);
    return;
  }

  const [first] = state.playing;
  first.addEventListener("finish", () => {
    if (first === state.playing?.[0]) placeLens(state);
  });
}

function noteTurn({ rhythm, span }, along, time) {
  const step = along - rhythm.furthest;
  if (step * rhythm.direction > 0) {
    rhythm.furthest = along;
  } else if (Math.abs(step) > span / (views.length - 1) / 4) {
    Object.assign(rhythm, {
      furthest: along,
      direction: Math.sign(step),
      time,
      took: time - rhythm.time,
    });
  }
}

function sendPage({ rhythm, springs: { page } }, along, response) {
  const turn = Math.max(rhythm.took, performance.now() - rhythm.time) / 1000;
  page.target = along;
  page.omega = 2 * Math.PI / Math.min(response, Math.max(turn * 1.3, 0.1));
}

const isShown = ({ nav }) => (nav === navigation) === wideLayout.matches;

function restLens(state) {
  if (state.drag || !isShown(state) || (!state.rects && !measureLens(state))) return;
  const index = Math.max(0, state.links.findIndex((link) => link.hasAttribute("aria-current")));
  const target = state.rects[index][state.axis] - state.rects[0][state.axis];
  const { position, page, size, stretch } = state.springs;
  if (state.playing && position.target === target && size.target === 0) return;
  catchLens(state);
  position.target = target;

  Object.assign(state.rhythm, { furthest: target, direction: 0 });
  sendPage(state, target, pageResponse.released);

  const left = target - page.value;
  const pace = page.velocity * Math.sign(left) / Math.max(Math.abs(left), 1);
  page.omega = Math.max(page.omega, pace);
  size.target = 0;
  stretch.target = 1;

  if (!state.placed) {
    placeLens(state);
  } else {
    playLens(state);
  }
  state.placed = true;
}

function nearestPage({ rects, axis }, place) {
  const distances = rects.map((rect) => Math.abs(rect[axis] - place));
  return distances.indexOf(Math.min(...distances));
}

function markTarget(state, target) {
  state.drag.target = target;
  state.copies[1].forEach((copy, index) => copy.classList.toggle("is-target", index === target));
}

function followLens(state, event) {
  const { rects, axis, drag, springs } = state;
  const size = axis === "x" ? rects[0].w : rects[0].h;
  const pointerX = (event.clientX - state.left) / state.scale;
  const pointerY = (event.clientY - state.top) / state.scale;
  const pointer = axis === "x" ? pointerX : pointerY;
  const under = Math.min(Math.max(pointer - size / 2, rects[0][axis]), rects.at(-1)[axis]);
  const target = nearestPage(state, under);
  const glareAt = (position) => {
    const [x, y] = axis === "x" ? [position, rects[0].y] : [rects[0].x, position];
    const glareX = (pointerX - x - rects[0].w / 2) * state.lift[0];
    const glareY = (pointerY - y - rects[0].h / 2) * state.lift[1];
    state.glare.style.transform = `translate(${glareX.toFixed(1)}px, ${glareY.toFixed(1)}px)`;
  };
  if (state.playing) {
    if (!drag.moved && drag.target === target) {
      glareAt(rects[target][axis]);
      return;
    }
    catchLens(state);
  }
  markTarget(state, target);

  const position = drag.moved ? under : rects[target][axis];
  const along = position - rects[0][axis];
  if (!drag.following) {
    springs.position.target = along;
    drag.following = drag.moved;
  } else {
    const moved = springs.position.value + along - springs.position.target;
    springs.position.value = Math.min(Math.max(moved, 0), state.span);
    springs.position.target = along;
  }

  const { trail } = drag;
  trail.push({ time: event.timeStamp, pointer });
  while (trail.length > 2 && event.timeStamp - trail[1].time >= flickWindow) trail.shift();
  drag.speed = (pointer - trail[0].pointer) / Math.max(event.timeStamp - trail[0].time, 1);
  drag.position = position;
  noteTurn(state, along, event.timeStamp);
  sendPage(state, along, drag.moved ? pageResponse.held : pageResponse.released);
  glareAt(position);
  if (!drag.moved) {
    playLens(state);
    return;
  }

  if (!reduceMotion.matches) {
    springs.stretch.target = 1 + Math.min(Math.abs(drag.speed) * 0.25, lensMaxStretch);
  }
  followSprings(state);
  clearTimeout(state.relax);
  state.relax = setTimeout(() => {
    if (!state.drag) return;
    state.drag.speed = 0;
    springs.stretch.target = 1;
    followSprings(state);
  }, 100);
}

function endLens(state, time = null) {
  const { nav, drag } = state;
  if (!drag) return;
  const commit = time !== null && Boolean(state.rects);

  if (commit && drag.moved) {
    if (time - drag.trail.at(-1).time > flickWindow) drag.speed = 0;
    const flick = Math.abs(drag.speed) < flickSpeed ? 0 : drag.speed * flickReach;
    const passed = (drag.position - state.rects[0][state.axis]) / state.span * (views.length - 1);
    const target = nearestPage(state, drag.position + flick);
    markTarget(state, Math.min(Math.max(target, Math.floor(passed)), Math.ceil(passed)));
  }
  state.drag = null;
  clearTimeout(state.relax);
  catchLens(state);
  if (nav.hasPointerCapture(drag.pointerId)) nav.releasePointerCapture(drag.pointerId);
  nav.classList.remove("is-pressed");
  const view = views[drag.target];

  const { position } = state.springs;
  const landing = commit
    ? state.rects[drag.target][state.axis] - state.rects[0][state.axis]
    : position.value;
  const limit = position.omega * Math.abs(landing - position.value);
  position.velocity = Math.min(Math.max(position.velocity + drag.speed * 1000, -limit), limit);
  if (commit) {
    lensClickGuardUntil = performance.now() + 600;
    if (view !== activeView) {
      if (pageTurn) {
        landPageTurn(view);
      } else {
        openView(view);
      }
      return;
    }
  }
  restLens(state);
  restoreAddress();

  if (commit && !drag.moved && !drag.back) returnToTop();
}

function createLens(nav, links) {
  const makeCopies = () => links.map((link) => make("span", "nav-lens-copy", link.textContent));
  const copies = [makeCopies(), makeCopies()];
  const well = make("span", "nav-well");
  const lensRow = make("span", "nav-lens-row", ...copies[0]);
  const glare = make("span", "nav-lens-glare");
  const lens = make("span", "nav-lens", make("span", "nav-lens-view", lensRow));
  const glass = make("span", "nav-glass", glare);
  const cutoutRow = make("span", "nav-lens-row", ...copies[1]);
  const cutout = make("span", "nav-cutout", cutoutRow);
  for (const element of [well, cutout, lens, glass]) element.setAttribute("aria-hidden", "true");
  nav.prepend(well, cutout, lens, glass);
  const filter = svgElement("filter", { id: "nav-lens-" + lensNavs.length });
  lensDefs.append(filter);
  nav.style.setProperty("--lens-filter", "url(#" + filter.id + ")");
  nav.classList.add("has-lens");
  const state = {
    nav,
    links,
    glare,
    copies,
    filter,
    layers: [well, lens, lensRow, cutout, cutoutRow, glass],
    springs: {
      position: createSpring(0, 0.34, 0.9, 0.1),
      page: createSpring(0, pageResponse.released, 1, 0.1),
      size: createSpring(0, 0.32, 1, 0.003),
      stretch: createSpring(1, 0.3, 1, 0.001),
    },
    rects: null,
    axis: "x",
    span: 0,
    length: 0,
    layoutKey: "",
    fieldKey: "",
    fieldTimer: 0,
    placed: false,
    drag: null,
    relax: 0,
    frame: 0,
    time: null,
    caught: null,
    playing: null,
    animated: false,
    rhythm: { furthest: 0, direction: 0, time: -Infinity, took: Infinity },
  };

  nav.addEventListener("pointerdown", (event) => {
    if (state.drag || !event.isPrimary || event.button !== 0) return;
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    if (!measureLens(state)) return;
    updateLensField(state);
    const start = state.axis === "x" ? event.clientX : event.clientY;
    state.drag = {
      pointerId: event.pointerId,
      start,
      moved: false,
      following: false,
      back: false,
      target: 0,
      speed: 0,
      trail: [],
    };
    try {
      nav.setPointerCapture(event.pointerId);
    } catch {}
    catchLens(state);

    if (canAnimate(nav)) {
      state.drag.back = cancelPageLanding();
      startPageTurn(state);
    }
    state.placed = true;
    nav.classList.remove("is-rehearsing");
    nav.classList.add("is-pressed", "is-lensing");
    state.springs.size.target = 1;
    followLens(state, event);
  });
  nav.addEventListener("pointermove", (event) => {
    const { drag } = state;
    if (!drag || event.pointerId !== drag.pointerId) return;
    const coordinate = state.axis === "x" ? event.clientX : event.clientY;
    if (Math.abs(coordinate - drag.start) > lensSlop) drag.moved = true;
    followLens(state, event);
  });
  nav.addEventListener("pointerup", (event) => {
    if (state.drag && event.pointerId === state.drag.pointerId) endLens(state, event.timeStamp);
  });
  nav.addEventListener("pointercancel", () => endLens(state));
  nav.addEventListener("lostpointercapture", () => endLens(state));
  nav.addEventListener("dragstart", (event) => event.preventDefault());

  nav.addEventListener("contextmenu", (event) => {
    if (state.drag) event.preventDefault();
  });

  nav.addEventListener(
    "click",
    (event) => {
      if (event.detail === 0 || performance.now() > lensClickGuardUntil) return;
      lensClickGuardUntil = 0;
      event.preventDefault();
      event.stopPropagation();
    },
    true,
  );

  new ResizeObserver(() => {
    const { layoutKey } = state;
    if (!measureLens(state) || state.drag || (state.placed && layoutKey === state.layoutKey)) {
      return;
    }
    state.placed = false;
    restLens(state);
  }).observe(nav);
  lensNavs.push(state);
}

createLens(navigation, views.map((view) => view.link));
createLens(bottomNavigation, views.map((view) => view.mobileLink));

wideLayout.addEventListener("change", () => {
  for (const state of lensNavs) endLens(state);
  finishPageTurn();
  const previousNavigation = wideLayout.matches ? bottomNavigation : navigation;
  if (previousNavigation.contains(document.activeElement)) {
    const link = wideLayout.matches ? activeView.link : activeView.mobileLink;
    link.focus({ preventScroll: true });
  }
});

reduceMotion.addEventListener("change", () => {
  if (!reduceMotion.matches) return;
  for (const animation of runningAnimations) animation.cancel();
  for (const state of lensNavs) {
    if (state.rects) placeLens(state);
  }
});

showView(viewFromLocation());

// ==================================================
// 手機頁首收合
// ==================================================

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
    width: from.width + "px",
    height: from.height + "px",
    left: `calc(50% - ${from.width / 2}px)`,
  });
  oldHeaderPlate.hidden = false;

  animate(headerPlate, { opacity: [0, 1] }, "effects");
  animate(oldHeaderPlate, { opacity: [1, 0] }, "effects", { delay: 90, fill: "backwards" });
  animate(
    headerPlate,
    { transform: [`scale(${1 / scaleX}, ${1 / scaleY})`, "scale(1)"] },
    "spatial",
  );
  animate(
    oldHeaderPlate,
    { transform: ["scale(1)", `scale(${scaleX}, ${scaleY})`] },
    "spatial",
  )?.addEventListener("finish", () => {
    oldHeaderPlate.hidden = true;
  });
  headerParts.slice(1).forEach((part, index) => {
    const [start, end] = [before[index + 1], after[index + 1]];
    animate(
      part,
      { translate: [`${start.left - end.left}px ${start.top - end.top}px`, "0 0"] },
      "spatial",
    );
  });
}

const scrolledTo = { top: true, passed: false };

function fitHeader({ top, passed }) {
  for (const bar of [siteHeader, bottomNavigation]) bar.classList.toggle("is-scrolled", !top);
  if (top) {
    setHeaderCompact(false);
  } else if (passed) {
    setHeaderCompact(true);
  }
}

const pageStart = byId("page-start");
const headerCollapseThreshold = byId("header-collapse-threshold");
const pageEnd = byId("page-end");

const pageEdges = new IntersectionObserver((entries) => {
  for (const { target, isIntersecting } of entries) {
    if (target === pageStart) {
      scrolledTo.top = isIntersecting;
    } else if (target === headerCollapseThreshold) {
      scrolledTo.passed = !isIntersecting;
    } else {
      document.body.classList.toggle("can-scroll-down", !isIntersecting);
    }
  }

  if (!pageTurn?.landing) fitHeader(scrolledTo);
});

pageEdges.observe(pageStart);
pageEdges.observe(headerCollapseThreshold);
pageEdges.observe(pageEnd);
