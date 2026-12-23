"use strict";

// 單球預測：輸入參數、結果、落點圖，以及和實測比對。系統和公開網站共用。
// 答案從哪裡來由各頁自己定義：requestPrediction(參數) 回傳預測結果，app.js 問伺服器，site.js 查表。
// 可以開始預測時呼叫 enablePrediction()。

const predictionForm = byId("prediction-form");
const predictionResult = byId("prediction-result");
const predictionHeatmap = byId("prediction-heatmap-grid");
const predictionMarker = byId("prediction-heatmap-marker");
const measuredStatus = byId("measured-status");
const measuredCoordinates = byId("measured-coordinates");
const measuredX = measuredCoordinates.querySelector('[name="x"]');
const measuredY = measuredCoordinates.querySelector('[name="y"]');
const heatmapCells = [];
const heatmapAxes = { x: [], y: [] };
// 有效球機率低於 UNLIKELY_VALID 時視為「極可能無效」，落點只當參考；介於兩者之間只提醒。
const UNLIKELY_VALID = 0.2;
const UNCERTAIN_VALID = 0.5;
// 熱圖上低於此值的機率不寫數字，畫面才看得出重點。
const SMALLEST_SHOWN_CHANCE = 0.05;
// 第 1～5 格的白話說法（球員 A 視角）。
const DEPTH_NAMES = ["靠網", "偏靠網", "中段", "偏底線", "底線"];
const SIDE_NAMES = ["最左", "偏左", "中間", "偏右", "最右"];

let predictionReady = false;
let predicting = false;
let lastPrediction = null;
let predictionRevision = 0;

function updatePredictButton() {
  byId("predict-button").disabled = predicting || !predictionReady;
}

function enablePrediction() {
  if (!predictionReady) showStatus("prediction-status", "等待輸入參數");
  predictionReady = true;
  updatePredictButton();
}

// 小數落點四捨五入後所屬的格子，和報表「猜中同一格」的算法相同。
function predictedCell({ x, y }) {
  const cell = (value) => Math.min(5, Math.max(1, Math.floor(value + 0.5)));
  return { x: cell(x), y: cell(y) };
}

// ---- 和實測比對 ----

const measuredChoice = () => measuredStatus.querySelector("input:checked");

// 每種情況都是「一句結論＋一行說明」，結論用大字，一眼就看得出有沒有猜中。
function compareWithMeasured() {
  if (!lastPrediction) return ["尚未比對", "預測後即可比對"];
  const outcome = measuredChoice().value;
  if (outcome === "unfilled") return ["尚未比對", "選擇實測結果後比對"];
  if (outcome === "invalid") return ["無法比對", "無效球沒有座標可比對"];
  if (!measuredX.validity.valid || !measuredY.validity.valid) {
    return ["尚未比對", "請輸入 1–5 的整數座標"];
  }
  const x = measuredX.valueAsNumber;
  const y = measuredY.valueAsNumber;
  const dx = lastPrediction.x - x;
  const dy = lastPrediction.y - y;
  const cell = predictedCell(lastPrediction);
  const sameCell = cell.x === x && cell.y === y;
  return [sameCell ? "猜中同一格" : "沒猜中同一格", "差 " + Math.hypot(dx, dy).toFixed(2) +
    " 格（前後 " + Math.abs(dx).toFixed(2) + "、左右 " + Math.abs(dy).toFixed(2) + "）", true];
}

function renderComparison() {
  const comparison = byId("comparison");
  const [verdict, detail, compared = false] = compareWithMeasured();
  setText(comparison.firstElementChild, verdict);
  setText(comparison.lastElementChild, detail);
  comparison.classList.toggle("is-compared", compared);
}

function updateMeasuredFields() {
  const choice = measuredChoice();
  setText(byId("measured-value"), choice.parentElement.textContent);
  // 座標欄停用時就收起來，展開與收合的動畫寫在 styles.css。
  measuredCoordinates.disabled = choice.value !== "valid";
  renderComparison();
}

// 展開的內容在畫面外時，畫面跟著往下捲；收起來就捲回按下前的位置。
// 捲多少直接照「目前展開了多少」換算，所以和展開動畫同步，中途再按一次也會從當下折返。
const measuredField = measuredStatus.parentElement;
const measuredSummary = measuredStatus.querySelector("summary");
const measuredChoices = measuredStatus.querySelector(".choice-list");
const comparisonBox = byId("comparison").parentElement;
let scrollBeforeOpening = 0;
let following = null;

const expandedHeight = () =>
  measuredStatus.getBoundingClientRect().height + measuredCoordinates.getBoundingClientRect().height;

function stopFollowing() {
  following?.abort();
  following = null;
}

function followExpansion() {
  stopFollowing();
  const start = window.scrollY;
  const { scrollPaddingTop, scrollPaddingBottom } = getComputedStyle(document.documentElement);
  const { open } = measuredStatus;
  const summary = measuredSummary.getBoundingClientRect();
  const choicesEnd = measuredChoices.getBoundingClientRect().bottom;
  // 現在的高度，和動畫走完後的高度。
  const from = expandedHeight();
  const to = summary.height + (open ? choicesEnd - summary.bottom : 0) +
    (measuredCoordinates.disabled ? 0 : measuredCoordinates.scrollHeight);
  // 選項打開時露出選項就好；填座標時連底下的比對結果一起露出來。欄位名稱不能捲出上緣。
  const end = open ? choicesEnd : comparisonBox.getBoundingClientRect().bottom + to - from;
  const reveal = start + Math.min(end - window.innerHeight + (parseFloat(scrollPaddingBottom) || 0),
    measuredField.getBoundingClientRect().top - (parseFloat(scrollPaddingTop) || 0));
  // 收起來時只往上回到原位；使用者自己往上捲過就不再動。
  const rest = open ? start : Math.min(start, scrollBeforeOpening);
  const target = open || !measuredCoordinates.disabled ? Math.max(rest, reveal) : rest;
  if (Math.abs(target - start) < 1) return;

  const deadline = performance.now() + 1000;
  const control = following = new AbortController();
  const step = () => {
    if (control.signal.aborted) return;
    const height = expandedHeight();
    const arrived = Math.abs(to - height) < 1 || performance.now() > deadline;
    const share = arrived ? 1 : Math.min(Math.max((height - from) / (to - from), 0), 1);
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

measuredStatus.addEventListener("change", () => {
  updateMeasuredFields();
  followExpansion();
});

// 在同一個位置連按時，畫面一捲，選項就跑到指標底下：這不是要選它，當成再按一次框。
let lastPress = null;

function isRepeatedPress(event) {
  return lastPress && event.timeStamp - lastPress.timeStamp < 600 &&
    Math.hypot(event.clientX - lastPress.clientX, event.clientY - lastPress.clientY) < 16;
}

// 用滑鼠或手指選好就收起來；用方向鍵挑的時候先開著，按 Enter、空白鍵或 Esc 才收。
measuredStatus.addEventListener("click", (event) => {
  if (!event.detail) return;
  if (measuredSummary.contains(event.target)) {
    lastPress = event;
  } else if (isRepeatedPress(event)) {
    lastPress = event;
    event.preventDefault();
    measuredStatus.open = !measuredStatus.open;
  } else if (event.target.closest("label")) {
    lastPress = null;
    measuredStatus.open = false;
  }
});
measuredStatus.addEventListener("keydown", (event) => {
  const choosing = event.target instanceof HTMLInputElement && ["Enter", " "].includes(event.key);
  if (!measuredStatus.open || !(choosing || event.key === "Escape")) return;
  event.preventDefault();
  measuredStatus.open = false;
});
measuredStatus.addEventListener("toggle", () => {
  if (measuredStatus.open && !following) scrollBeforeOpening = window.scrollY;
  followExpansion();
  // 收起來後，選項已經看不見，鍵盤的位置回到框上。
  if (!measuredStatus.open && measuredStatus.contains(document.activeElement)) measuredSummary.focus({ preventScroll: true });
});
measuredCoordinates.addEventListener("input", renderComparison);
// 按「上一頁」回來時，瀏覽器會自己還原選項，畫面要跟著更新。
window.addEventListener("pageshow", updateMeasuredFields);

// ---- 熱圖與結果 ----

function buildPredictionHeatmap() {
  // 球員 A 視角：X 往下增加，Y 往右增加；座標寫在球桌邊上，格子裡只放機率。
  for (const axis of ["x", "y"]) {
    for (let index = 1; index <= 5; index++) heatmapAxes[axis].push(make("span", "", String(index)));
    byId("prediction-axis-" + axis).append(...heatmapAxes[axis]);
  }
  for (let x = 1; x <= 5; x++) {
    for (let y = 1; y <= 5; y++) heatmapCells.push({ x, y, cell: make("span", "prediction-heatmap-cell") });
  }
  byId("prediction-court").prepend(...heatmapCells.map(({ cell }) => cell));
}

function renderPredictionHeatmap(prediction) {
  if (!prediction && predictionMarker.hidden) return;
  const target = prediction && predictedCell(prediction);
  const chances = prediction?.cell_probabilities;
  const highest = chances ? Math.max(...chances.flat()) : 1;
  byId("prediction-court").classList.toggle("is-lit", Boolean(prediction));
  for (const axis of ["x", "y"]) {
    heatmapAxes[axis].forEach((label, index) => label.classList.toggle("is-active", target?.[axis] === index + 1));
  }
  for (const { x, y, cell } of heatmapCells) {
    const value = chances?.[x - 1][y - 1] ?? 0;
    cell.classList.toggle("is-predicted", target?.x === x && target.y === y);
    setText(cell, value >= SMALLEST_SHOWN_CHANCE ? wholePercent(value) : "");
    if (prediction) {
      shadeHeatmapCell(cell, chances ? value / highest : 0);
    } else {
      cell.style.removeProperty("--heatmap-strength");
      cell.classList.remove("is-light-cell");
    }
  }
  predictionMarker.hidden = !prediction;
  if (prediction) {
    predictionMarker.style.left = (prediction.y - 0.5) / 5 * 100 + "%";
    predictionMarker.style.top = (prediction.x - 0.5) / 5 * 100 + "%";
  }
}

// 球從球網那側落下、彈兩下停住；碰到桌面時擴散一圈，格子同時亮起來（延遲寫在 CSS）。
function dropBall() {
  if (!canAnimate(predictionMarker)) return;
  stopAnimations(predictionMarker);
  const fall = "cubic-bezier(0.5, 0, 0.9, 0.6)";
  const rise = "cubic-bezier(0.1, 0.4, 0.5, 1)";
  // 百分比以球自己的大小為準，不必先量球有多大。
  const height = (balls) => `-50% ${-50 - balls * 100}%`;
  animate(predictionMarker, [
    { translate: height(6), scale: 1.5, opacity: 0, easing: fall },
    { opacity: 1, offset: 0.2 },
    { translate: height(0), scale: 1, offset: 0.42, easing: rise },
    { translate: height(1.1), scale: 1.12, offset: 0.62, easing: fall },
    { translate: height(0), scale: 1, offset: 0.8, easing: rise },
    { translate: height(0.25), scale: 1.03, offset: 0.9, easing: fall },
    { translate: height(0), scale: 1, opacity: 1 },
  ], "effects", { duration: 700, easing: "linear" });
  animate(predictionMarker, { scale: [0.6, 3.4], opacity: [0.9, 0] }, "effects",
    { pseudoElement: "::after", delay: 290, duration: 520 });
}

function validityLevel(probability) {
  if (probability == null) return null;
  if (probability < UNLIKELY_VALID) return "unlikely";
  return probability < UNCERTAIN_VALID ? "uncertain" : "likely";
}

// 一眼要看到的答案：平常是落在哪一格，極可能無效時改成先講無效。
function renderPredictionAnswer(result) {
  const cell = predictedCell(result);
  const landing = formatLanding(cell.x, cell.y);
  const unlikely = validityLevel(result.valid_probability) === "unlikely";
  showStatus("prediction-status", unlikely ? "極可能無效" : landing);
  byId("prediction-place").classList.toggle("is-named", !unlikely);
  byId("prediction-place").replaceChildren(...(unlikely ? ["萬一落在桌上，大約在 " + landing] : [
    make("span", "", make("small", "", "前後"), " " + DEPTH_NAMES[cell.x - 1]),
    make("span", "", make("small", "", "左右"), " " + SIDE_NAMES[cell.y - 1]),
  ]));
}

function renderPredictionMeters(result) {
  const level = validityLevel(result?.valid_probability);
  if (level) predictionResult.dataset.validity = level;
  else delete predictionResult.dataset.validity;
  predictionHeatmap.classList.toggle("is-unlikely", level === "unlikely");
  setText(byId("prediction-validity-label"), level === "uncertain" ? "有效球機率（可能無效）" : "有效球機率");

  const cell = result && predictedCell(result);
  const meters = {
    "prediction-validity": result?.valid_probability,
    "prediction-chance": result?.cell_probabilities?.[cell.x - 1][cell.y - 1],
  };
  for (const [id, share] of Object.entries(meters)) {
    byId(id).hidden = share == null;
    if (share == null) continue;
    setComparisonBar(id, wholePercent(share), share * 100 + "%");
  }
  byId("prediction-meters").hidden = Object.values(meters).every((share) => share == null);
}

function growMeters() {
  for (const bar of byId("prediction-meters").querySelectorAll(".axis-chart-bar")) {
    if (canAnimate(bar)) animate(bar, { translate: ["-100% 0", "0 0"] }, "spatial");
  }
}

// 這組參數實測過就列出實測落點。
function renderPredictionMeasured(cells = []) {
  const line = byId("prediction-measured");
  const total = cells.reduce((sum, { balls }) => sum + balls, 0);
  setText(line, total
    ? "實測過 " + total + " 球：" + cells.map(({ x, y, balls }) => formatLanding(x, y) + " ×" + balls).join("、")
    : "");
  line.hidden = !total;
}

// 展開詳細數字前先固定兩個框現在的高度：只有左邊往下長，剛按的那一列和球桌都不會移動。
const predictionDetails = byId("prediction-details");
const balancedBoxes = [predictionResult, document.querySelector(".prediction-heatmap")];

function releaseBoxHeights() {
  for (const box of balancedBoxes) box.style.minBlockSize = "";
}

// 球桌旁邊的詳細數字是不是展開的。由這裡標記，不在 CSS 用 :has() 判斷：那樣頁面上每次有小變動，
// 瀏覽器都要重算整張落點圖的樣式。
function markDetailsBeside(open) {
  byId("prediction-heatmap").classList.toggle("is-beside-details", open && !predictionDetails.hidden);
}

// 按下的時候還沒開合，所以要的是相反的狀態；其他方式開合的（例如在網頁中搜尋文字）由 toggle 補上。
predictionDetails.querySelector("summary").addEventListener("click", () => {
  const opening = !predictionDetails.open;
  if (opening) {
    const heights = balancedBoxes.map((box) => box.offsetHeight);
    balancedBoxes.forEach((box, index) => { box.style.minBlockSize = heights[index] + "px"; });
  }
  markDetailsBeside(opening);
});
predictionDetails.addEventListener("toggle", () => markDetailsBeside(predictionDetails.open));
window.addEventListener("resize", releaseBoxHeights);

// 收在「查看詳細數字」裡；可信度取同類預測（測過／沒測過）在訓練資料上的命中率。
function renderPredictionDetails(result) {
  predictionDetails.hidden = !result;
  markDetailsBeside(predictionDetails.open);
  releaseBoxHeights();
  if (!result) return;
  const facts = [["精確落點", formatLanding(result.x.toFixed(2), result.y.toFixed(2))]];
  const chances = result.cell_probabilities;
  if (chances) {
    const cell = predictedCell(result);
    const [second] = heatmapCells
      .filter(({ x, y }) => x !== cell.x || y !== cell.y)
      .map(({ x, y }) => ({ x, y, chance: chances[x - 1][y - 1] }))
      .sort((left, right) => right.chance - left.chance);
    facts.push(["第二可能的格子", formatLanding(second.x, second.y) + " " + wholePercent(second.chance)]);
  }
  const rate = result.reliability;
  if (rate) {
    facts.push(
      ["過去平均差", rate.mean_distance.toFixed(2) + " 格"],
      ["過去差 1 格以內", wholePercent(rate.within_one)],
      ["過去猜中同一格", wholePercent(rate.same_cell)],
    );
  }
  byId("prediction-facts").replaceChildren(...facts.map(([name, value]) =>
    make("div", "", make("dt", "", name), make("dd", "", value))));
  // 已實測的命中率量的是同一次連發的重現性；改天重測同一組參數，實測資料顯示會明顯較低。
  setText(byId("prediction-reliability"), !rate ? "" : result.measured.length
    ? "「過去」是同一次連發的球；改天重測同一組參數，通常會差更多"
    : "「過去」是模型猜沒測過的參數時的成績");
}

function renderPrediction(result) {
  renderPredictionMeters(result);
  renderPredictionMeasured(result?.measured);
  renderPredictionDetails(result);
  renderPredictionHeatmap(result);
  renderComparison();
  if (!result) return;
  // 動畫一開始，瀏覽器就得先把版面排好；所以內容全部改完才開始，只排一次。
  dropBall();
  growMeters();
}

function clearPrediction() {
  lastPrediction = null;
  setText(byId("prediction-place"), "");
  renderPrediction(null);
}

// ---- 輸入與送出 ----

predictionForm.addEventListener("input", () => {
  predictionRevision++;
  if (!predictionResult.dataset.state) return;
  delete predictionResult.dataset.state;
  clearPrediction();
  showStatus("prediction-status", "請按「預測落點」更新結果。");
});

// 改了數字就清掉先前的範圍錯誤提示
predictionForm.addEventListener("input", (event) => {
  if (event.target instanceof HTMLInputElement) event.target.setCustomValidity("");
});

// 在參數欄按 Enter 只跳到下一格（Shift+Enter 回上一格），最後一格再按 Enter 才移到「預測落點」按鈕；
// 數字不在範圍內（或空白、非整數）時卡在原格，提示正確範圍，填對才能往下
predictionForm.addEventListener("keydown", (event) => {
  if (event.key !== "Enter" || event.isComposing || !(event.target instanceof HTMLInputElement)) return;
  const inputs = [...predictionForm.querySelectorAll("input")];
  const index = inputs.indexOf(event.target);
  if (index < 0) return;
  event.preventDefault();
  const current = event.target;
  current.setCustomValidity("");
  if (!event.shiftKey && !current.checkValidity()) {
    current.setCustomValidity(`請輸入 ${current.min}–${current.max} 的整數`);
    current.reportValidity();
    current.select();
    return;
  }
  const next = inputs[index + (event.shiftKey ? -1 : 1)];
  if (next) {
    next.focus();
    next.select();
    return;
  }
  if (event.shiftKey) return;
  const button = byId("predict-button");
  if (!button.disabled) button.focus();
  else {
    inputs[0].focus();
    inputs[0].select();
  }
});

predictionForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!predictionReady || predicting) return;
  const payload = Object.fromEntries(new FormData(predictionForm));
  const revision = predictionRevision;
  predicting = true;
  clearPrediction();
  updatePredictButton();
  predictionResult.dataset.state = "pending";
  showStatus("prediction-status", "正在預測…");
  try {
    const result = await requestPrediction(payload);
    if (revision !== predictionRevision) return;
    lastPrediction = result;
    predictionResult.dataset.state = "ready";
    renderPredictionAnswer(result);
    renderPrediction(result);
  } catch (error) {
    if (revision !== predictionRevision) return;
    predictionResult.dataset.state = "error";
    showStatus("prediction-status", error.message, true);
  } finally {
    predicting = false;
    updatePredictButton();
  }
});

buildPredictionHeatmap();
updateMeasuredFields();
