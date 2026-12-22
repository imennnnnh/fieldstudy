"use strict";

// 操作流程：和伺服器溝通、訓練資料、獨立測試、單球預測。

// ---- 畫面元素與狀態 ----

const files = byId("files");
const clearTraining = byId("clear-training-files");
const testFile = byId("test-file");
const clearTestFile = byId("clear-test-file");
const measuredStatus = byId("measured-status");
const measuredCoordinates = byId("measured-coordinates");
const measuredX = measuredCoordinates.querySelector('[name="x"]');
const measuredY = measuredCoordinates.querySelector('[name="y"]');
const predictionForm = byId("prediction-form");
const predictionResult = byId("prediction-result");
const predictionHeatmap = byId("prediction-heatmap-grid");
const predictionMarker = byId("prediction-heatmap-marker");
const heatmapCells = [];
const heatmapAxes = { x: [], y: [] };
const phases = {
  uploading: "上傳資料",
  reading: "讀取、驗證與展開",
  analyzing: "篩選有效球",
  splitting: "五折切分",
  physics: "球路模擬",
  cross_validation: "五折訓練與驗證",
  seen_validation: "已實測參數命中率",
  refitting: "正式模型重訓",
  validity: "有效球機率模型",
  publishing: "保存與發布",
};
// 有效球機率低於 UNLIKELY_VALID 時視為「極可能無效」，落點只當參考；介於兩者之間只提醒。
const UNLIKELY_VALID = 0.2;
const UNCERTAIN_VALID = 0.5;
// 熱圖上低於此值的機率不寫數字，畫面才看得出重點。
const SMALLEST_SHOWN_CHANCE = 0.05;
// 第 1～5 格的白話說法（球員 A 視角）。
const DEPTH_NAMES = ["靠網", "偏靠網", "中段", "偏底線", "底線"];
const SIDE_NAMES = ["最左", "偏左", "中間", "偏右", "最右"];

let trainingActive = false;
let lastJobStatus = null;
let submitting = false;
let clearingTraining = false;
let savedTrainingCount = 0;
let canRetrain = false;
let submittedRun = null;
let predicting = false;
let lastPrediction = null;
let predictionRevision = 0;
let testing = false;
let displayedRun = null;
let latestRun = null;
let testedRun = null;
let polling = null;
let pollTimer;

// ---- 和伺服器溝通 ----

const activeJob = (job) => job.status === "uploading" || job.status === "running";

async function api(path, options) {
  const response = await fetch(path, options);
  const isJson = response.headers.get("content-type")?.includes("application/json");
  const payload = isJson ? await response.json() : null;
  if (!response.ok || !payload) {
    const error = new Error(payload?.error ?? ("請求失敗（HTTP " + response.status + "）"));
    error.status = response.status;
    error.counts = payload?.counts;
    throw error;
  }
  return payload;
}

function excelSelectionError(input, single = false) {
  if (!input.files.length) {
    return single ? "請選擇一份測試用 .xlsx 檔案。" : "請至少選擇一份訓練用 .xlsx 檔案。";
  }
  if (single && input.files.length !== 1) {
    return "每次只能上傳一份測試用 .xlsx 檔案。";
  }
  const invalidFile = Array.from(input.files).find((file) => !/\.xlsx$/i.test(file.name));
  return invalidFile ? "「" + invalidFile.name + "」須為 .xlsx 檔案。" : "";
}

// ---- 按鈕與正式模型狀態 ----

function showModelState(state, message) {
  const indicator = byId("model-state");
  if (indicator.dataset.state !== state) indicator.dataset.state = state;
  setText(byId("model-state-text"), message);
}

// 沒選新檔案時，可以直接用已保存的檔案重新訓練（例如程式更新之後）。
function trainingSelectionError() {
  return !files.files.length && canRetrain ? "" : excelSelectionError(files);
}

function updateButtons() {
  const trainButton = byId("train-button");
  files.disabled = trainingActive || submitting || clearingTraining;
  trainButton.disabled = files.disabled || Boolean(trainingSelectionError());
  setText(trainButton, !files.files.length && canRetrain ? "用已保存的檔案重新訓練" : "啟動訓練");
  clearTraining.disabled = files.disabled || lastJobStatus === null || !(savedTrainingCount || files.files.length);
  byId("predict-button").disabled = predicting || !displayedRun;

  const modelReady = Boolean(latestRun) && latestRun === displayedRun;
  const testHint = byId("test-model-hint");
  if (modelReady) {
    showModelState("ready", "已就緒");
    setText(testHint, "");
  } else if (latestRun) {
    showModelState("checking", "載入中…");
    setText(testHint, "正在載入正式模型報表…");
  } else if (lastJobStatus === "completed") {
    showModelState("unavailable", "尚未就緒");
    setText(testHint, "訓練已完成，但目前無法載入正式模型。請查看後端終端機訊息。");
  } else {
    if (trainingActive || submitting) showModelState("training", "訓練中");
    else if (lastJobStatus === null) showModelState("checking", "確認中…");
    else showModelState("unavailable", lastJobStatus === "idle" ? "等待訓練" : "尚未就緒");
    setText(testHint, lastJobStatus === null ? "正在確認正式模型…" : "等待訓練迴歸模型");
  }

  testFile.disabled = testing;
  byId("evaluate-button").disabled = testing || !modelReady || Boolean(excelSelectionError(testFile, true));
  clearTestFile.disabled = testing || !(testFile.files.length || testedRun);
}

function renderFileList(list, filenames) {
  if (list.children.length === filenames.length &&
      filenames.every((name, index) => list.children[index].textContent === name)) return;
  list.replaceChildren(...filenames.map((name) => make("li", "", name)));
}

// ---- 訓練進度 ----

function renderJob(job) {
  lastJobStatus = job.status;
  trainingActive = activeJob(job);
  if (submittedRun && submittedRun === job.run_id && !trainingActive) {
    submittedRun = null;
    if (job.status === "completed") {
      files.value = "";
      renderSelectedTrainingFiles();
    }
  }
  const savedFiles = job.saved_training_files ?? [];
  const missingFiles = job.missing_training_files ?? [];
  savedTrainingCount = savedFiles.length + missingFiles.length;
  canRetrain = savedFiles.length > 0;
  setText(byId("uploaded-files-heading"), "已保存的訓練檔案" + (savedFiles.length ? `（${savedFiles.length} 份）` : ""));
  const savedList = byId("uploaded-files");
  renderFileList(savedList, savedFiles);
  savedList.hidden = !savedFiles.length;
  byId("saved-files-empty").hidden = Boolean(savedTrainingCount || job.training_files_error);
  const savedError = job.training_files_error || (missingFiles.length
    ? "以下來源檔案缺失，將不納入訓練：" + missingFiles.join("、") : "");
  setText(byId("saved-files-error"), savedError);
  updateButtons();
  const progress = byId("train-progress");
  const progressWasHidden = progress.hidden;
  progress.hidden = !trainingActive || !job.total;
  if (!progress.hidden) {
    if (progress.max !== job.total) progress.max = job.total;
    if (progress.value !== job.completed) progress.value = job.completed;
    if (progressWasHidden) reveal(progress, { distance: 0 });
  }
  const stage = phases[job.phase];
  let message = job.message;
  if (stage) message = stage + " · " + message;
  if (!progress.hidden) message += "（已完成 " + Math.round(100 * job.completed / job.total) + "%）";
  if (job.status === "failed") message = "訓練失敗｜" + message;
  showStatus("train-status", message, job.status === "failed");
  const counts = job.status === "completed" ? null : job.counts;
  setText(byId("data-counts"), counts ? formatCounts(counts) : "");
}

// ---- 獨立測試的結果 ----

function clearTestResult() {
  testedRun = null;
  byId("test-result").hidden = true;
  setText(byId("test-source"), "");
  setText(byId("test-count"), "");
  setText(byId("test-overlap"), "");
  byId("test-metrics").replaceChildren();
}

function renderTestReport(result) {
  byId("test-source").textContent =
    "測試檔案 " + result.filename;
  byId("test-count").textContent = formatCounts(result.counts);
  const balls = result.evaluation.balls;
  setText(byId("test-distance"), result.evaluation.mean_distance.toFixed(2));
  renderHits(byId("test-hits"), result.hits, balls);
  renderTestOverlap(result, balls);
  renderEvaluation("test-metrics", "獨立測試誤差", [["正式模型", result.evaluation]]);
  testedRun = result.run_id;
  const report = byId("test-result");
  report.hidden = false;
  reveal(report);
}

function renderTestOverlap(result, balls) {
  const seen = result.seen_balls;
  const unseen = result.unseen;
  let message = "這 " + number.format(balls) + " 顆球的參數都沒訓練過，這就是模型遇到新資料的表現";
  if (seen === balls) {
    message = "這些參數全都訓練過，分數會偏高，請改用沒訓練過的新資料";
  } else if (unseen) {
    message = number.format(seen) + " 顆球的參數訓練過，分數偏高。只看沒訓練過的 " +
      number.format(unseen.balls) + " 顆：" +
      percent(unseen.within_one, unseen.balls) + " 差 1 格以內，" + percent(unseen.same_cell, unseen.balls) + " 猜中同一格";
  }
  const element = byId("test-overlap");
  setText(element, message);
  element.classList.toggle("note", seen > 0);
  element.classList.toggle("report-meta", seen === 0);
}

// ---- 定時更新訓練狀態與報表 ----

function showReport(report) {
  if (!displayedRun) showStatus("prediction-status", "等待輸入參數");
  displayedRun = report.run_id;
  updateButtons();
  renderReport(report);
}

function observePublishedRun(runId) {
  latestRun = runId;
  if (testedRun && testedRun !== latestRun) {
    clearTestResult();
    showStatus("test-status", "正式模型已更新，請重新執行獨立測試。");
  }
}

function scheduleJobRefresh() {
  clearTimeout(pollTimer);
  if (document.hidden || clearingTraining || submitting) return;
  pollTimer = setTimeout(refreshJob, trainingActive ? 1500 : 8000);
}

async function refreshJob() {
  if (clearingTraining) return;
  if (polling !== null) return polling;
  clearTimeout(pollTimer);
  polling = (async () => {
    try {
      const job = await api("/api/training/status");
      observePublishedRun(job.latest_success_run_id);
      renderJob(job);
      if (latestRun && latestRun !== displayedRun) {
        const report = await api("/api/reports/latest");
        observePublishedRun(report.run_id);
        showReport(report);
      }
    } catch (error) {
      if (!displayedRun || latestRun !== displayedRun) showModelState("unavailable", "暫時無法確認");
      showStatus("train-status", "無法更新訓練狀態，將重新連線。 " + error.message, true);
    } finally {
      polling = null;
      scheduleJobRefresh();
    }
  })();
  return polling;
}

// ---- 訓練資料：選檔、啟動、清除 ----

function renderSelectedTrainingFiles() {
  renderFileList(byId("selected-files"), Array.from(files.files, (file) => file.name));
  const list = byId("selected-training");
  const wasHidden = list.hidden;
  list.hidden = !files.files.length;
  if (wasHidden && !list.hidden) reveal(list);
  const error = files.files.length ? excelSelectionError(files) : "";
  files.setCustomValidity(error);
  showStatus("train-file-error", error, Boolean(error));
  updateButtons();
}

files.addEventListener("change", () => {
  submittedRun = null;
  renderSelectedTrainingFiles();
});

byId("training-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (files.disabled || trainingSelectionError()) return;
  const body = files.files.length ? new FormData(event.currentTarget) : new FormData();
  submitting = true;
  updateButtons();
  showStatus("train-file-error", "");
  showStatus("train-status", files.files.length ? "正在上傳 Excel…" : "正在準備已保存的檔案…");
  try {
    const job = await api("/api/training", { method: "POST", body });
    submittedRun = job.run_id;
    renderJob(job);
  } catch (error) {
    showStatus("train-file-error", error.message, true);
  } finally {
    submitting = false;
    updateButtons();
  }
  await refreshJob();
});

clearTraining.addEventListener("click", async () => {
  if (clearTraining.disabled || !window.confirm(
    "清除後，下次將只使用新上傳的檔案訓練。上一版訓練完成的模型仍可使用。",
  )) return;
  clearingTraining = true;
  updateButtons();
  try {
    await polling;
    const job = await api("/api/training/files", { method: "DELETE" });
    submittedRun = null;
    files.value = "";
    renderSelectedTrainingFiles();
    renderJob(job);
    showStatus("train-file-error", "已清除全部訓練資料。");
  } catch (error) {
    showStatus("train-file-error", error.message, true);
  } finally {
    clearingTraining = false;
    updateButtons();
    scheduleJobRefresh();
  }
});

// ---- 獨立測試：選檔、評估、清除 ----

function updateTestSelection(message = "") {
  clearTestResult();
  setText(byId("test-filename"), testFile.files[0]?.name ?? "");
  const error = testFile.files.length ? excelSelectionError(testFile, true) : "";
  showStatus("test-status", error || message, Boolean(error));
  updateButtons();
}

testFile.addEventListener("change", () => updateTestSelection());

clearTestFile.addEventListener("click", () => {
  if (clearTestFile.disabled) return;
  testFile.value = "";
  updateTestSelection("已清除測試資料與結果。");
  testFile.focus({ preventScroll: true });
});

byId("test-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (testing || excelSelectionError(testFile, true)) return;
  if (!latestRun) {
    showStatus("test-status", "請先完成訓練", true);
    return;
  }
  if (latestRun !== displayedRun) {
    showStatus("test-status", "正在載入最新正式模型的報表，載入後請重新評估。", true);
    return;
  }

  const requestedRun = latestRun;
  const body = new FormData(event.currentTarget);
  clearTestResult();
  testing = true;
  updateButtons();
  showStatus("test-status", "正在讀取測試 Excel 並評估…");
  try {
    const result = await api("/api/evaluation", { method: "POST", body });
    await refreshJob();
    if (result.run_id !== requestedRun || result.run_id !== latestRun || result.run_id !== displayedRun) {
      throw new Error("正式模型已更新，請重新執行獨立測試。");
    }
    renderTestReport(result);
    showStatus("test-status", "評估完成");
  } catch (error) {
    clearTestResult();
    const counts = error.status === 422 && error.counts ? "（" + formatCounts(error.counts) + "）" : "";
    showStatus("test-status", "評估失敗｜" + error.message + counts, true);
  } finally {
    testing = false;
    updateButtons();
  }
});

// ---- 單球預測：和實測比對 ----

// 小數落點四捨五入後所屬的格子，和報表「猜中同一格」的算法相同。
function predictedCell({ x, y }) {
  const cell = (value) => Math.min(5, Math.max(1, Math.floor(value + 0.5)));
  return { x: cell(x), y: cell(y) };
}

function comparisonMessage() {
  if (!lastPrediction) return "預測後即可比對";
  if (measuredStatus.value === "unfilled") return "選擇實測結果後比對";

  if (measuredStatus.value === "invalid") return "無效球沒有座標可比對";
  if (!measuredX.validity.valid || !measuredY.validity.valid) {
    return "請輸入 1–5 的整數座標";
  }
  const x = measuredX.valueAsNumber;
  const y = measuredY.valueAsNumber;
  const dx = lastPrediction.x - x;
  const dy = lastPrediction.y - y;
  const cell = predictedCell(lastPrediction);
  const sameCell = cell.x === x && cell.y === y;
  return (sameCell ? "猜中同一格" : "沒猜中同一格") + "，差 " + Math.hypot(dx, dy).toFixed(2) +
    " 格（前後 " + Math.abs(dx).toFixed(2) + "、左右 " + Math.abs(dy).toFixed(2) + "）";
}

function renderComparison() {
  const comparison = byId("comparison");
  const message = comparisonMessage();
  if (comparison.textContent !== message) comparison.textContent = message;
}

function updateMeasuredFields() {
  const enabled = measuredStatus.value === "valid";
  const wasHidden = measuredCoordinates.hidden;
  measuredCoordinates.hidden = !enabled;
  measuredCoordinates.disabled = !enabled;
  if (enabled && wasHidden) reveal(measuredCoordinates);
  renderComparison();
}

measuredStatus.addEventListener("change", updateMeasuredFields);
measuredCoordinates.addEventListener("input", renderComparison);

if (CSS.supports("appearance", "base-select") && CSS.supports("selector(::picker(select))")) {
  let pickerFrame = 0;

  function makeRoomForMeasuredPicker(event) {
    if (event.target !== measuredStatus || pickerFrame) return;
    pickerFrame = requestAnimationFrame(() => {
      pickerFrame = 0;
      if (!measuredStatus.matches(":open") || matchMedia("(forced-colors: active)").matches) return;

      const root = document.documentElement;
      const viewportHeight = root.clientHeight;
      const rem = parseFloat(getComputedStyle(root).fontSize);
      // Allow for the picker's capped height and the margins around it.
      const pickerHeight = Math.min(9.5 * rem, 0.58 * viewportHeight) + 0.75 * rem;
      const contentEdge = wideLayout.matches ? viewportHeight : bottomNavigation.getBoundingClientRect().top;
      const needed = Math.ceil(measuredStatus.getBoundingClientRect().bottom + pickerHeight - contentEdge);
      if (needed <= 0) return;

      const available = root.scrollHeight - viewportHeight - window.scrollY;
      if (needed > available) {
        const view = byId("prediction-view");
        const padding = parseFloat(view.style.paddingBlockEnd) || 0;
        view.style.paddingBlockEnd = `${padding + Math.ceil(needed - available)}px`;
      }
      window.scrollBy({ top: needed, behavior: reduceMotion.matches ? "instant" : "smooth" });
    });
  }

  measuredStatus.addEventListener("pointerdown", makeRoomForMeasuredPicker, { passive: true });
  measuredStatus.addEventListener("click", makeRoomForMeasuredPicker);
  measuredStatus.addEventListener("keydown", (event) => {
    if (["Enter", " ", "ArrowDown", "ArrowUp", "F4"].includes(event.key)) makeRoomForMeasuredPicker(event);
  });
}

// ---- 單球預測：熱圖與結果 ----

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
    dropBall();
  }
}

// 球從球網那側落下、彈兩下停住；碰到桌面時擴散一圈，格子同時亮起來（延遲寫在 CSS）。
function dropBall() {
  if (!canAnimate(predictionMarker)) return;
  stopAnimations(predictionMarker);
  const fall = "cubic-bezier(0.5, 0, 0.9, 0.6)";
  const rise = "cubic-bezier(0.1, 0.4, 0.5, 1)";
  const height = (balls) => `-50% calc(-50% - ${balls * predictionMarker.offsetHeight}px)`;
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
    const bar = byId(id).querySelector(".axis-chart-bar");
    if (canAnimate(bar)) animate(bar, { translate: ["-100% 0", "0 0"] }, "spatial");
  }
  byId("prediction-meters").hidden = Object.values(meters).every((share) => share == null);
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
const balancedBoxes = [predictionResult, document.querySelector(".prediction-heatmap")];

function releaseBoxHeights() {
  for (const box of balancedBoxes) box.style.minBlockSize = "";
}

byId("prediction-details").querySelector("summary").addEventListener("click", () => {
  if (byId("prediction-details").open) return;
  const heights = balancedBoxes.map((box) => box.offsetHeight);
  balancedBoxes.forEach((box, index) => { box.style.minBlockSize = heights[index] + "px"; });
});
window.addEventListener("resize", releaseBoxHeights);

// 收在「查看詳細數字」裡；可信度取同類預測（測過／沒測過）在訓練資料上的命中率。
function renderPredictionDetails(result) {
  byId("prediction-details").hidden = !result;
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
}

function clearPrediction() {
  lastPrediction = null;
  setText(byId("prediction-place"), "");
  renderPrediction(null);
}

// ---- 單球預測：輸入與送出 ----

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
  if (!displayedRun || predicting) return;
  const payload = Object.fromEntries(new FormData(predictionForm));
  const revision = predictionRevision;
  predicting = true;
  clearPrediction();
  updateButtons();
  predictionResult.dataset.state = "pending";
  showStatus("prediction-status", "正在預測…");
  try {
    const result = await api("/api/predict", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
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
    updateButtons();
  }
});

// ---- 啟動 ----

buildPredictionHeatmap();
updateMeasuredFields();
updateButtons();
if (!document.hidden) refreshJob();
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) {
    if (!submitting) refreshJob();
    return;
  }
  clearTimeout(pollTimer);
});
