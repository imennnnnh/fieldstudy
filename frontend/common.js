"use strict";

// 各頁共用的小工具：找元素、改文字、數字格式。系統和公開網站都最先載入這個檔；動畫在 motion.js。

const byId = (id) => document.getElementById(id);
const formatLanding = (x, y) => "(" + x + ", " + y + ")";
const wholePercent = (share) => Math.round(share * 100) + "%";
// 整數每三位加逗號。瀏覽器內建的 Intl 也會加，但第一次用要載入各國語言的資料，慢的手機會停頓一下。
const formatNumber = (value) => String(value).replace(/\B(?=(\d{3})+$)/g, ",");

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

// 等瀏覽器沒事做的時候才做，不擋住畫面和手指。
const whenIdle = window.requestIdleCallback ?? ((work) => setTimeout(work, 200));

// 版面的寬度變了才做。手機往下捲時網址列會縮起來，瀏覽器也會說視窗大小變了，但那時只有高度變，版面沒變。
function onWidthChange(work) {
  let width = 0;
  whenIdle(() => { width = window.innerWidth; });
  window.addEventListener("resize", () => {
    if (window.innerWidth === width) return;
    width = window.innerWidth;
    work();
  });
}
