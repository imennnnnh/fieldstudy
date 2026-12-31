"use strict";

// 操作流程：和伺服器溝通、訓練資料。單球預測的畫面在 prediction.js。

// ---- 畫面元素與狀態 ----

const files = byId("files");
const clearTraining = byId("clear-training-files");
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
  site_table: "答案表",
};

let trainingActive = false;
let lastJobStatus = null;
let submitting = false;
let clearingTraining = false;
let savedTrainingCount = 0;
let canRetrain = false;
let submittedRun = null;
let displayedRun = null;
let latestRun = null;
let reviewedRun = null;
// 哪一個模型的答案表已經載入過，就不再重抓。
let tableRun = null;
let polling = null;
let pollTimer;
// 伺服器沒有回應：電腦上的程式關掉了，或是手機連不到電腦。
let offline = false;

// ---- 和伺服器溝通 ----

const activeJob = (job) => job.status === "uploading" || job.status === "running";

async function api(path, options) {
  const response = await fetch(path, options).catch((error) => {
    console.error(error);
    offline = true;
    updateButtons();
    throw new Error("連不到系統，請確認電腦上的程式還開著");
  });
  offline = false;
  const isJson = response.headers.get("content-type")?.includes("application/json");
  const payload = isJson ? await response.json() : null;
  if (!response.ok || !payload) {
    throw new Error(payload?.error ?? ("請求失敗（HTTP " + response.status + "）"));
  }
  return payload;
}

function requestPrediction(parameters) {
  return api("/api/predict", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(parameters),
  });
}

function excelSelectionError(input) {
  if (!input.files.length) return "請至少選擇一份訓練用 .xlsx 檔案。";
  const invalidFile = Array.from(input.files).find((file) => !/\.xlsx$/i.test(file.name));
  return invalidFile ? "「" + invalidFile.name + "」須為 .xlsx 檔案。" : "";
}

// ---- 按鈕與正式模型狀態 ----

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

  if (offline) showModelState("unavailable", "連不到系統");
  else if (latestRun && latestRun === displayedRun) showModelState("ready", "已就緒");
  else if (latestRun) showModelState("checking", "載入中…");
  else if (lastJobStatus === "completed") showModelState("unavailable", "尚未就緒");
  else if (trainingActive || submitting) showModelState("training", "訓練中");
  else if (lastJobStatus === null) showModelState("checking", "確認中…");
  else showModelState("unavailable", lastJobStatus === "idle" ? "等待訓練" : "尚未就緒");
}

function renderFileList(list, filenames) {
  if (list.children.length === filenames.length &&
      filenames.every((name, index) => list.children[index].textContent === name)) return;
  // 檔名太長時，在底線後面換行。
  list.replaceChildren(...filenames.map((name) => make("li", "", ...name.split("_").flatMap((part, index) => index ? ["_", make("wbr"), part] : part))));
}

// ---- 訓練進度 ----

function renderJob(job) {
  lastJobStatus = job.status;
  trainingActive = activeJob(job);
  if (submittedRun && submittedRun === job.run_id && !trainingActive) {
    submittedRun = null;
    if (job.status !== "failed") {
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
  // 順利完成只寫在標題旁邊；進度、失敗的原因和要再按一次的提醒，才寫在按鈕下面。
  const done = job.status === "completed" && job.message === "訓練完成";
  setText(byId("train-done"), done ? message : "");
  showStatus("train-status", done ? "" : message, job.status === "failed" || job.status === "rejected");
  const counts = job.status === "completed" ? null : job.counts;
  setText(byId("data-counts"), counts ? formatCounts(counts) : "");
  renderReview(job);
}

// ---- 訓練完的檢查：和上一版比、要核對的列 ----

const verdicts = {
  better: "新模型比較準，已換上",
  same: "兩版差不多，已換上新模型",
  worse: "新模型比較差，沒有換上",
};

function renderModelComparison(comparison) {
  byId("review-comparison").hidden = !comparison;
  if (!comparison) return;
  const { verdict, before, after } = comparison;
  // 分出高下了，每 100 顆猜中的顆數卻一樣時，改用 1,000 顆來說。
  const balls = verdict !== "same" && Math.round(100 * after) === Math.round(100 * before) ? 1000 : 100;
  setText(byId("review-verdict"), verdicts[verdict]);
  // 用不換行的空格（\u00A0），手機上才會從逗號後面換行，不會把數字和前後的字拆開。
  setText(byId("review-hits"), `${formatNumber(balls)} 顆沒學過的球，` +
    `猜中 ${Math.round(balls * after)} 顆（上一版 ${Math.round(balls * before)} 顆）`.replaceAll(" ", "\u00A0"));
  byId("review-advice").hidden = verdict !== "worse";
}

// 一列五球的結果，相同的合起來寫，例如「(3, 4) ×4、未過網」。
function summarizeLandings(landings) {
  const counts = new Map();
  for (const landing of landings) counts.set(landing, (counts.get(landing) ?? 0) + 1);
  return [...counts].map(([landing, count]) => landing.replace(/\s*,\s*/, ", ") + (count > 1 ? ` ×${count}` : "")).join("、");
}

function expectedResult({ reason, predicted }) {
  if (reason === "landing") return formatLanding(...predicted.map(Math.round));
  return reason === "invalid" ? "有效球" : "無效球";
}

// 被挑出來不一定是記錯，也可能是當時機台不穩或模型猜錯，所以只說「差很多」。
function renderSuspects({ new_only: newOnly, rows }) {
  setText(byId("suspect-count"), (newOnly ? "這次上傳的資料，" : "") +
    (rows.length ? `有\u00A0${formatNumber(rows.length)}\u00A0列` : "沒有一列") + "和模型猜的差很多");
  for (const id of ["review-fix", "suspect-advice", "suspect-details"]) byId(id).hidden = !rows.length;

  const sheets = new Map();
  for (const row of rows) {
    const name = `${row.filename}／${row.sheet}`;
    sheets.set(name, [...(sheets.get(name) ?? []), row]);
  }
  const withDetail = (text, detail) => make("span", "", text, make("small", "", detail));
  byId("suspect-tables").replaceChildren(...[...sheets].map(([name, found]) => buildTable(
    name, [withDetail("Excel 列", "四參數"), "模型猜", "實測"],
    found.map((row) => [
      withDetail(`第 ${row.row} 列`, row.parameters.join("、")), expectedResult(row),
      withDetail(summarizeLandings(row.landings), row.like_row ? `像第 ${row.like_row} 列的結果` : ""),
    ]),
    (cell, content) => cell.append(content),
  )));
}

// 這次上傳換掉了哪些舊資料：改正過的檔案整份換，重測檔只換它寫明的那幾列。
function describeReplacements({ replaced, retested }) {
  const messages = replaced.map(({ old, new: current }) =>
    old === current ? `「${old}」已換成這次上傳的版本` : `「${old}」已換成「${current}」`);
  if (retested?.found) messages.push(`${formatNumber(retested.found)} 列已換成重測的結果`);
  if (retested?.missing) messages.push(`${formatNumber(retested.missing)} 列找不到原本的紀錄，當成新資料加入`);
  return messages.join("，");
}

function renderReview(job) {
  // 新模型上線（或確定不換）之後才有結論；沒有換過訓練就不必重畫。
  const review = ["site_table", "completed", "rejected"].includes(job.phase) ? job.review : null;
  const run = review ? job.run_id : null;
  if (run === reviewedRun) return;
  reviewedRun = run;
  const panel = byId("training-review");
  panel.hidden = !review;
  if (!review) return;
  setText(byId("replaced-files"), job.status === "rejected" ? "" : describeReplacements(review));
  renderModelComparison(review.comparison);
  renderSuspects(review.suspects);
  reveal(panel);
}

// ---- 定時更新訓練狀態與報表 ----

function showReport(report) {
  displayedRun = report.run_id;
  enablePrediction();
  updateButtons();
  renderReport(report);
  prepareHiddenPage();
}

// 「指定落點」查的是答案表，不是問伺服器：訓練完會接著算那張表，要幾分鐘，算好了才載入。
async function refreshTargets(job) {
  if (!latestRun || tableRun === latestRun) return;
  if (job.phase === "site_table") {
    disableTargets("新模型的答案還在算，好了就能用");
    return;
  }
  try {
    await openTable("/site/data/predictions.json", { cache: "no-cache" });
  } catch (error) {
    // 下一次更新訓練狀態時會再試。
    console.error(error);
    disableTargets("答案暫時載入不了，正在重試", true);
    return;
  }
  tableRun = latestRun;
  if (table.run_id === latestRun) enableTargets();
  else disableTargets("答案表和正式模型不是同一版，請重新訓練一次");
}

function scheduleJobRefresh() {
  clearTimeout(pollTimer);
  if (document.hidden || clearingTraining || submitting) return;
  pollTimer = setTimeout(refreshJob, offline ? 3000 : trainingActive ? 1500 : 8000);
}

async function refreshJob() {
  if (clearingTraining) return;
  if (polling !== null) return polling;
  clearTimeout(pollTimer);
  polling = (async () => {
    try {
      const job = await api("/api/training/status");
      latestRun = job.latest_success_run_id;
      renderJob(job);
      if (latestRun && latestRun !== displayedRun) {
        const report = await api("/api/reports/latest");
        latestRun = report.run_id;
        showReport(report);
      }
      await refreshTargets(job);
    } catch (error) {
      if (!offline && (!displayedRun || latestRun !== displayedRun)) showModelState("unavailable", "暫時無法確認");
      setText(byId("train-done"), "");
      showStatus("train-status", offline ? error.message : "無法更新訓練狀態，將重新連線。 " + error.message, true);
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
  setText(byId("train-done"), "");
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

// ---- 啟動 ----

updateButtons();
if (!document.hidden) refreshJob();
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) {
    if (!submitting) refreshJob();
    return;
  }
  clearTimeout(pollTimer);
});
