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

function reveal(element, { distance = 8, scale = 1 } = {}) {
  if (!canAnimate(element)) return;
  stopAnimations(element);
  animate(element, { opacity: [0, 1] }, "effects");
  const movement = {};
  if (distance) movement.translate = [`0 ${distance}px`, "0 0"];
  if (scale !== 1) movement.scale = [scale, 1];
  if (Object.keys(movement).length) animate(element, movement, "spatial");
}
