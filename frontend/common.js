"use strict";

// 各頁共用的小工具：找元素、改文字、數字格式與動畫。系統和公開網站都最先載入這個檔。

const byId = (id) => document.getElementById(id);
const formatLanding = (x, y) => "(" + x + ", " + y + ")";
const wholePercent = (share) => Math.round(share * 100) + "%";

// 建立一個元素；內容可以是文字或其他元素。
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
  // The midpoint of the grayscale ramp is where black text becomes more legible.
  cell.classList.toggle("is-light-cell", strength >= 0.5);
}

// 一行「說明＋數字＋長條」，用在模型和基準線的對照。
function setComparisonBar(id, text, width) {
  const row = byId(id);
  setText(row.querySelector(".validation-error-value"), text);
  row.querySelector(".axis-chart-bar").style.inlineSize = width;
}

// 選單裡的「正式模型」燈號。
function showModelState(state, message) {
  const indicator = byId("model-state");
  if (indicator.dataset.state !== state) indicator.dataset.state = state;
  setText(byId("model-state-text"), message);
}

// ---- 動畫 ----

const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
// Motion tokens. The CSS variables are the source of truth; these values are
// the fallback if the stylesheet has not been applied when an animation starts.
const motionTokens = {
  exit: ["--motion-exit", "--motion-ease-exit", 90, "cubic-bezier(0.3, 0, 1, 1)"],
  effects: ["--motion-effects-default", "--motion-ease-effects", 200, "cubic-bezier(0.34, 0.8, 0.34, 1)"],
  spatial: ["--motion-spatial-fast", "--motion-ease-spatial", 350, "cubic-bezier(0.27, 1.06, 0.18, 1)"],
};

// Read from the stylesheet once: asking for a style in the middle of a change makes the browser work out the
// whole page's styles there and then, and once more when the frame is drawn.
const readTokens = new Map();

function motionToken(name) {
  if (readTokens.has(name)) return readTokens.get(name);
  const [durationName, easingName, fallbackDuration, fallbackEasing] = motionTokens[name];
  const styles = getComputedStyle(document.documentElement);
  const duration = parseFloat(styles.getPropertyValue(durationName));
  const easing = styles.getPropertyValue(easingName).trim();
  if (!(duration >= 0) || !easing) return { duration: fallbackDuration, easing: fallbackEasing };
  readTokens.set(name, { duration, easing });
  return readTokens.get(name);
}
const runningAnimations = new Set();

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

// ---- 跟不上的手機 ----

// 毛玻璃的模糊最吃顯示晶片。記憶體很小的手機一開始就不用；其他的先看捲動和滑動換頁時每一格隔多久，
// 大半都太慢才換掉（樣式見 styles.css 的 .is-lite）。換掉後到關掉網頁前都不換回來，才不會忽明忽暗。
const slowFrame = 25;
const framesToJudge = 30;
let smoothRounds = 0;
let frameWatch = 0;
let lastFrame = 0;
let lastMovement = 0;
let frameTimes = [];

function useLiteEffects() {
  document.documentElement.classList.add("is-lite");
  window.removeEventListener("scroll", watchFrames);
}

// 連續四輪都跟得上就不再看，平常不多花力氣。
function judgeFrames() {
  const slow = frameTimes.filter((time) => time > slowFrame).length;
  frameTimes = [];
  if (slow > framesToJudge / 2) {
    useLiteEffects();
    return false;
  }
  smoothRounds = slow > framesToJudge / 4 ? 0 : smoothRounds + 1;
  if (smoothRounds < 4) return true;
  window.removeEventListener("scroll", watchFrames);
  return false;
}

function watchFrame(now) {
  frameWatch = 0;
  if (now - lastMovement > 100) return;
  if (lastFrame) frameTimes.push(now - lastFrame);
  lastFrame = now;
  if (frameTimes.length < framesToJudge || judgeFrames()) frameWatch = requestAnimationFrame(watchFrame);
}

// 畫面在動的時候呼叫；停下來 0.1 秒就不再算。
function watchFrames() {
  if (smoothRounds >= 4 || document.documentElement.classList.contains("is-lite")) return;
  lastMovement = performance.now();
  if (frameWatch) return;
  lastFrame = 0;
  frameWatch = requestAnimationFrame(watchFrame);
}

if (navigator.deviceMemory <= 2) useLiteEffects();
else window.addEventListener("scroll", watchFrames, { passive: true });

function reveal(element, { distance = 8, scale = 1 } = {}) {
  if (!canAnimate(element)) return;
  stopAnimations(element);
  animate(element, { opacity: [0, 1] }, "effects");
  const movement = {};
  if (distance) movement.translate = [`0 ${distance}px`, "0 0"];
  if (scale !== 1) movement.scale = [scale, 1];
  if (Object.keys(movement).length) animate(element, movement, "spatial");
}

// ---- 展開與收合 ----

// 展開的內容在畫面外時，畫面跟著往下捲；收起來就捲回去，讓按下的那一列回到當時的位置。
// 報表的「查看完整…」和「實測結果」都用這一套。
const pressedTop = new WeakMap();
let following = null;

const summaryBox = (details) => details.querySelector("summary").getBoundingClientRect();

function stopFollowing() {
  following?.control.abort();
  following = null;
}

// 要捲到哪裡才看得到 bottom；整段放不下時，先顧到 top 不捲出上緣。
function scrollToShow(top, bottom) {
  const { scrollPaddingTop, scrollPaddingBottom } = getComputedStyle(document.documentElement);
  return window.scrollY + Math.min(bottom - window.innerHeight + (parseFloat(scrollPaddingBottom) || 0),
    top - (parseFloat(scrollPaddingTop) || 0));
}

// 收起來要捲回哪裡：只往上捲，而且按下的那一列不能跑出畫面。
function scrollToRestore(details) {
  const { top, bottom } = summaryBox(details);
  return window.scrollY + Math.min(0, Math.max(top - (pressedTop.get(details) ?? top), bottom - window.innerHeight));
}

// height 是目前的高度，to 是動畫走完後的高度。捲多少直接照「目前展開了多少」換算，所以和展開動畫同步，
// 中途再按一次也會從當下折返。
function followExpansion(details, { height, to, target }) {
  stopFollowing();
  const start = window.scrollY;
  if (Math.abs(target - start) < 1) return;
  const from = height();
  const deadline = performance.now() + 1000;
  const control = new AbortController();
  following = { details, control };
  const step = () => {
    if (control.signal.aborted) return;
    // 還沒走完就換頁了：不能去捲另一頁。
    if (details.closest(".is-turning, [hidden]")) {
      stopFollowing();
      return;
    }
    const now = height();
    const arrived = Math.abs(to - now) < 1 || performance.now() > deadline;
    const share = arrived ? 1 : Math.min(Math.max((now - from) / (to - from), 0), 1);
    window.scrollTo(0, start + (target - start) * share);
    if (arrived) stopFollowing();
    else requestAnimationFrame(step);
  };
  // 使用者自己動手捲，就讓給使用者。
  for (const type of ["wheel", "touchmove"]) {
    window.addEventListener(type, stopFollowing, { passive: true, signal: control.signal });
  }
  step();
}

function followReport(details) {
  const { open } = details;
  const summary = summaryBox(details);
  const end = details.lastElementChild.getBoundingClientRect().bottom;
  followExpansion(details, {
    height: () => details.getBoundingClientRect().height,
    to: open ? end - summary.top : summary.height,
    target: open ? Math.max(window.scrollY, scrollToShow(summary.top, end)) : scrollToRestore(details),
  });
}

document.addEventListener("toggle", ({ target }) => {
  if (!target.matches(".report-details, .choice")) return;
  // 還在收就又打開時，畫面還沒回到原位，沿用上次記的位置。
  if (target.open && following?.details !== target) pressedTop.set(target, summaryBox(target).top);
  if (target.matches(".report-details")) followReport(target);
}, true);

// 在同一個位置連按時，畫面一捲，指標底下就換成別的東西：這不是要按它，當成再按一次剛才那一列。
let lastPress = null;

document.addEventListener("click", (event) => {
  if (!event.detail) return;
  const { timeStamp, clientX, clientY } = event;
  const summary = event.target.closest(":is(.report-details, .choice) > summary");
  const repeated = lastPress && timeStamp - lastPress.timeStamp < 600 &&
    Math.hypot(clientX - lastPress.clientX, clientY - lastPress.clientY) < 16;
  if (repeated && summary !== lastPress.summary) {
    event.preventDefault();
    event.stopPropagation();
    lastPress.summary.click();
  }
  const pressed = repeated ? lastPress.summary : summary;
  lastPress = pressed && { summary: pressed, timeStamp, clientX, clientY };
}, true);
