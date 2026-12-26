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
let lastPrediction = null;
// 改了參數或又按一次就加一：還沒回來的舊答案就不算數。
let predictionRevision = 0;

function enablePrediction() {
  if (!predictionReady) showStatus("prediction-status", "等待輸入參數");
  predictionReady = true;
  byId("predict-button").disabled = false;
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

// animated：使用者自己選的才用滑的；剛打開網頁時直接擺好。
function updateMeasuredFields(animated = false) {
  const choice = measuredChoice();
  setText(byId("measured-value"), choice.parentElement.textContent);
  // 座標欄停用時就收起來。
  const wanted = choice.value === "valid";
  if (measuredCoordinates.disabled === wanted) {
    measuredCoordinates.disabled = !wanted;
    if (animated) fold(measuredCoordinates, wanted, { aim: aimMeasured });
  }
  renderComparison();
}

// 展開與收合和報表共用（motion.js）；這裡只決定滑完後要露出哪一段。
const measuredField = measuredStatus.parentElement;
const measuredSummary = measuredStatus.querySelector("summary");
const measuredChoices = measuredStatus.querySelector(".choice-list");
const comparisonBox = byId("comparison").parentElement;

function aimMeasured(seen) {
  const choosing = folds.get(measuredStatus)?.opening ?? measuredStatus.open;
  const rest = choosing ? seen : scrollToRestore(measuredStatus, seen);
  if (!choosing && measuredCoordinates.disabled) return rest;
  // 選項打開時露出選項就好；填座標時連底下的比對結果一起露出來。欄位名稱不能捲出上緣。
  const { bottom } = settledBox(choosing ? measuredChoices : comparisonBox);
  return Math.max(rest, scrollToShow(settledBox(measuredField).top, bottom));
}
foldAims.set(measuredStatus, (details, seen) => aimMeasured(seen));

measuredStatus.addEventListener("change", () => updateMeasuredFields(true));

// 用滑鼠或手指選好就收起來；用方向鍵挑的時候先開著，按 Enter、空白鍵或 Esc 才收。
measuredStatus.addEventListener("click", (event) => {
  if (!event.detail) return;
  if (event.target.closest("label")) setDetailsOpen(measuredStatus, false);
});
measuredStatus.addEventListener("keydown", (event) => {
  const choosing = event.target instanceof HTMLInputElement && ["Enter", " "].includes(event.key);
  if (!measuredStatus.open || !(choosing || event.key === "Escape")) return;
  event.preventDefault();
  setDetailsOpen(measuredStatus, false);
});
measuredStatus.addEventListener("toggle", () => {
  // 收起來後，選項已經看不見，鍵盤的位置回到框上。
  if (!measuredStatus.open && measuredStatus.contains(document.activeElement)) measuredSummary.focus({ preventScroll: true });
});
measuredCoordinates.addEventListener("input", renderComparison);
// 按「上一頁」回來時，瀏覽器會自己還原選項，畫面要跟著更新。
window.addEventListener("pageshow", () => updateMeasuredFields());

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
  court.prepend(...heatmapCells.map(({ cell }) => cell));
}

function renderPredictionHeatmap(prediction) {
  if (!prediction && predictionMarker.hidden) return;
  const target = prediction && predictedCell(prediction);
  const chances = prediction?.cell_probabilities;
  const highest = chances ? Math.max(...chances.flat()) : 1;
  court.classList.toggle("is-lit", Boolean(prediction));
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

// 手機上落點圖常在畫面下面：等捲到看得見，格子才亮、球才落下，才不會錯過。
const court = byId("prediction-court");
const courtSeen = 0.4;
let waitingLanding = null;

function land() {
  if (!waitingLanding) return;
  renderPredictionHeatmap(waitingLanding);
  waitingLanding = null;
  courtWatcher.disconnect();
  dropBall();
}
const courtWatcher = new IntersectionObserver((entries) => {
  if (entries.at(-1).intersectionRatio >= courtSeen) land();
}, { threshold: courtSeen });

// scroll 是畫面等一下會捲到哪裡。看得到的話也等下一格才落：按下去的那一格少做一點事，慢的裝置才不會頓。
function showLanding(prediction, scroll) {
  waitingLanding = prediction;
  courtWatcher.disconnect();
  const { top, bottom } = settledBox(court);
  const seen = Math.min(bottom, scroll + window.innerHeight) - Math.max(top, scroll);
  if (seen >= (bottom - top) * courtSeen) requestAnimationFrame(land);
  else whenSettled(() => courtWatcher.observe(court));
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

// 兩個框先固定在現在的高度，旁邊或裡面的東西變多變少時才不會跟著縮放。
const predictionDetails = byId("prediction-details");
const heatmapPanel = byId("prediction-heatmap");
const heatmapFrame = heatmapPanel.querySelector(".prediction-heatmap");

function holdHeights(...boxes) {
  const heights = boxes.map((box) => boxOf(box).height);
  boxes.forEach((box, index) => { box.style.minBlockSize = heights[index] + "px"; });
}
onWidthChange(() => {
  for (const box of [predictionResult, heatmapFrame]) box.style.minBlockSize = "";
});

// 球桌旁邊的詳細數字是不是展開的。由這裡標記，不在 CSS 用 :has() 判斷：那樣頁面上每次有小變動，
// 瀏覽器都要重算整張落點圖的樣式。
function markDetails() {
  heatmapPanel.classList.toggle("is-beside-details", predictionDetails.open);
  // 沒有答案時這一列變淡、不能按；已經打開的還是可以收。
  predictionDetails.inert = !lastPrediction && !predictionDetails.open;
}

// 展開詳細數字時只有左邊往下長，剛按的那一列和球桌都不會移動。收起來時等滑完才標記；
// 其他方式開合的（例如在網頁中搜尋文字）也由 toggle 補上。
predictionDetails.querySelector("summary").addEventListener("click", () => {
  if (predictionDetails.open) return;
  holdHeights(predictionResult, heatmapFrame);
  heatmapPanel.classList.add("is-beside-details");
});
predictionDetails.addEventListener("toggle", markDetails);

// 收在「查看詳細數字」裡；可信度取同類預測（測過／沒測過）在訓練資料上的命中率。
function renderPredictionDetails(result) {
  if (!result) {
    for (const value of predictionDetails.querySelectorAll("dd")) setText(value, "—");
    return;
  }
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

// 換上新答案。框的高度真的變了，才用滑的換過去；答案在畫面外時，只捲到剛好看得見。
function showPrediction(result) {
  const again = Boolean(lastPrediction);
  const beside = boxOf(heatmapPanel).top === boxOf(predictionResult.parentElement).top;
  const before = boxOf(predictionResult).height;
  const figure = [...heatmapFrame.children];
  const tops = figure.map((part) => boxOf(part).top);
  lastPrediction = result;
  predictionResult.dataset.state = "ready";
  renderPredictionAnswer(result);
  renderPredictionMeters(result);
  renderPredictionMeasured(result.measured);
  renderPredictionDetails(result);
  renderComparison();
  markDetails();
  // 球桌在旁邊時只會變高、不變矮，球桌才不會跟著縮放；上下排時照內容的高度。
  predictionResult.style.minBlockSize = beside ? before + "px" : "";
  const change = boxOf(predictionResult).height - before;
  const aim = (seen) => {
    const { top, bottom } = settledBox(predictionResult);
    return Math.max(seen, scrollToShow(top, bottom));
  };
  showLanding(result, aim(window.scrollY));
  if (Math.abs(change) < 1) {
    glide(predictionResult, aim);
  } else {
    // 變矮時先留著原本的高度，滑完才放掉。
    if (change < 0) predictionResult.style.minBlockSize = before + "px";
    const stretched = beside && !predictionDetails.open;
    fold(predictionResult, change > 0, {
      aim, space: toPixel(Math.abs(change)), close: () => { predictionResult.style.minBlockSize = ""; },
      beside: stretched ? [heatmapPanel, heatmapFrame] : [],
    });
    // 旁邊的框變高，球桌要重新置中：也用滑的。
    if (stretched) figure.forEach((part, index) => slideFrom(part, tops[index] - boxOf(part).top));
  }
  // 原本就有答案的只閃淡一下，不會整個消失再出現。
  for (const part of predictionResult.querySelectorAll(":scope > :not(.result-label, [hidden])")) {
    reveal(part, { distance: 0, from: again ? 0.3 : 0 });
  }
  growMeters();
}

// 沒有答案可看的時候：框保持原本的高度，只換成一句話，底下的東西不會跟著跳。
function showPredictionMessage(state, message) {
  if (lastPrediction) {
    holdHeights(predictionResult);
    lastPrediction = null;
    waitingLanding = null;
    setText(byId("prediction-place"), "");
    renderPredictionMeters(null);
    renderPredictionMeasured();
    renderPredictionDetails(null);
    renderPredictionHeatmap(null);
    renderComparison();
    markDetails();
  }
  if (state) predictionResult.dataset.state = state;
  else delete predictionResult.dataset.state;
  showStatus("prediction-status", message, state === "error");
}

// ---- 輸入與送出 ----

predictionForm.addEventListener("input", () => {
  predictionRevision++;
  if (predictionResult.dataset.state) showPredictionMessage(null, "請按「預測落點」更新結果。");
});

// 滑鼠停在正在填的那一格上滾滾輪，瀏覽器會改掉數字：先離開那一格，就只會捲動畫面。
document.addEventListener("wheel", ({ target }) => {
  if (target === document.activeElement && target.type === "number") target.blur();
}, { passive: true, capture: true });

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
  if (!predictionReady) return;
  // 手機的鍵盤先收起來，才看得到結果。
  if (document.activeElement instanceof HTMLInputElement) document.activeElement.blur();
  const revision = ++predictionRevision;
  const isLatest = () => revision === predictionRevision;
  // 通常一瞬間就有答案，超過 0.15 秒才說「正在預測」，畫面才不會閃一下。
  const waiting = setTimeout(() => { if (isLatest()) showPredictionMessage("pending", "正在預測…"); }, 150);
  try {
    const result = await requestPrediction(Object.fromEntries(new FormData(predictionForm)));
    if (isLatest()) showPrediction(result);
  } catch (error) {
    if (isLatest()) showPredictionMessage("error", error.message);
  } finally {
    clearTimeout(waiting);
  }
});

buildPredictionHeatmap();
updateMeasuredFields();
