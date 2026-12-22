"use strict";

// 報表畫面：訓練資料整理、模型成績，以及各頁共用的小工具。
// 依序載入 report.js、navigation.js（導覽與動畫）、app.js（操作流程），三個檔共用同一個全域範圍。

const byId = (id) => document.getElementById(id);
const number = new Intl.NumberFormat("zh-TW");
const foldLabels = [..."ABCDE"];
const algorithmNames = {
  RF: "Random Forest", ET: "Extra Trees", HGB: "梯度提升樹", GP: "高斯過程", MLP: "神經網路 MLP", ENS: "模型平均",
};
// X 是前後（1 靠網、5 離網最遠），Y 是左右（球員 A 視角）。
const axisNames = { X: "前後（X 軸）", Y: "左右（Y 軸）" };

const formatLanding = (x, y) => "(" + x + ", " + y + ")";
const percent = (count, total) => (100 * count / total).toFixed(1) + "%";
const wholePercent = (share) => Math.round(share * 100) + "%";

// 建立一個元素；內容可以是文字或其他元素。
function make(tag, className = "", ...content) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  element.append(...content);
  return element;
}

// 只給眼睛看的圖形，報讀軟體改讀旁邊的數字。
function makeDecoration(tag, className, ...content) {
  const element = make(tag, className, ...content);
  element.setAttribute("aria-hidden", "true");
  return element;
}

// 拿掉項目符號的清單，要另外標明它仍是清單。
function makeList(className, items) {
  const list = make("ul", className, ...items);
  list.setAttribute("role", "list");
  return list;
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

function renderTable(id, caption, columns, rows, renderCell = (cell, value) => { cell.textContent = value; }) {
  const heading = (label, scope) => {
    const cell = make("th", "", label);
    cell.scope = scope;
    return cell;
  };
  const table = make("table");
  table.createCaption().textContent = caption;
  table.createTHead().insertRow().append(...columns.map((label) => heading(label, "col")));
  const body = table.createTBody();
  for (const [label, ...values] of rows) {
    const row = body.insertRow();
    row.append(heading(label, "row"));
    for (const value of values) renderCell(row.insertCell(), value);
  }
  const wrapper = make("div", "table-wrap", table);
  wrapper.tabIndex = 0;
  wrapper.setAttribute("role", "region");
  wrapper.setAttribute("aria-label", caption);
  byId(id).replaceChildren(wrapper);
}

function formatCounts(counts) {
  const outcomes = "有效 " + number.format(counts.valid_balls) +
    " 球、無效 " + number.format(counts.invalid_balls) +
    " 球、缺測 " + number.format(counts.missing_balls) + " 球";
  const total = counts.total_balls === undefined ? "" : "共 " + number.format(counts.total_balls) + " 球位，";
  const training = counts.training_balls === undefined ? "" :
    "。納入迴歸 " + number.format(counts.training_balls) + " 球，涵蓋 " +
    number.format(counts.training_groups) + " 組四參數" +
    (counts.outlier_balls ? "，其中 " + number.format(counts.outlier_balls) + " 顆離群球不當教材" : "");
  return total + outcomes + training;
}

// ---- 訓練資料整理 ----

function renderDataCounts(data) {
  for (const value of byId("report-counts").querySelectorAll("[data-count]")) {
    const count = data[value.dataset.count];
    setText(value, count == null ? "—" : number.format(count));
  }
  setText(byId("fitted-balls"), number.format(data.training_balls - (data.outlier_balls ?? 0)));
}

function buildAxisChart(axis, counts, maximum) {
  const caption = make("figcaption", "", axisNames[axis] + "分布");
  const total = counts.reduce((sum, count) => sum + count, 0);
  if (total === 0) return make("figure", "axis-chart", caption, make("p", "report-meta", "無有效球資料"));

  const rows = counts.map((count, index) => {
    const bar = make("span", "axis-chart-bar");
    bar.style.inlineSize = `${(count / maximum) * 100}%`;
    return make("li", "axis-chart-row",
      make("span", "", `第 ${index + 1} 格`),
      makeDecoration("span", "axis-chart-track", bar),
      make("span", "axis-chart-value", `${number.format(count)} 球（${percent(count, total)}）`),
    );
  });
  const ticks = [0, maximum].map((tick) => make("span", "", number.format(tick)));
  return make("figure", "axis-chart", caption, makeList("axis-chart-rows", rows),
    makeDecoration("div", "axis-chart-scale", make("div", "axis-chart-ticks", ...ticks)));
}

function renderLandingHeatmap(grid) {
  const maximum = Math.max(0, ...grid.flat().map(({ balls }) => balls));
  const body = byId("landing-grid").tBodies[0];
  body.replaceChildren();

  // 報表的 grid 以 Y 為列、X 為欄；畫成 Player A 視角（X 往下、Y 往右），和預測熱圖及 docs 的落點位置圖一致。
  for (let x = 0; x < 5; x++) {
    const row = body.insertRow();
    const heading = make("th", "", String(x + 1));
    heading.scope = "row";
    heading.setAttribute("aria-label", `X 軸第 ${x + 1} 格`);
    row.append(heading);
    for (const { balls, groups } of grid.map((cells) => cells[x])) {
      const cell = row.insertCell();
      shadeHeatmapCell(cell, maximum ? balls / maximum : 0);
      cell.append(make("strong", "", number.format(balls)), make("span", "", `${number.format(groups)} 組`));
    }
  }
}

function renderDistribution(summary) {
  const { x_counts: xCounts, y_counts: yCounts } = summary;
  const maximum = Math.max(0, ...xCounts, ...yCounts);
  byId("axis-distribution").replaceChildren(
    buildAxisChart("X", xCounts, maximum),
    buildAxisChart("Y", yCounts, maximum),
  );
  renderLandingHeatmap(summary.grid);
  const totalCells = summary.grid.flat().length;
  const unobserved = summary.unobserved_cells;
  const observed = totalCells - unobserved.length;
  setText(byId("observed-coverage"), `${number.format(observed)}／${number.format(totalCells)} 格`);
  setText(byId("observed-minimum"), observed ? `${number.format(summary.min_observed_balls)} 球` : "—");
  setText(byId("unobserved-cells"), unobserved.length
    ? "未觀測格 " + unobserved.map(([x, y]) => formatLanding(x, y)).join("、") : "");
  setText(byId("coverage-warning"), summary.sparse_cells.length
    ? "少於五組參數、無法分到五折的格子：" + summary.sparse_cells
      .map(({ x, y, balls, groups }) => formatLanding(x, y) + " " +
        number.format(balls) + " 球／" + number.format(groups) + " 組").join("、")
    : "");
}

function buildPearsonChart(axis, parameters, values) {
  const rows = parameters.map((parameter, index) => {
    const value = values[index];
    const track = makeDecoration("span", "pearson-track");
    let coefficient = "—";
    if (value !== null) {
      const size = Math.abs(value).toFixed(2);
      const sign = Number(size) === 0 ? "" : value < 0 ? "−" : "+";
      coefficient = sign + size;
      const bar = make("span", value < 0 ? "pearson-bar is-negative" : "pearson-bar");
      bar.style.inlineSize = `${Math.min(Math.abs(value), 1) * 50}%`;
      track.append(bar);
    }
    return make("li", "pearson-chart-row",
      make("span", "", parameter), track, make("span", "pearson-coefficient", coefficient));
  });
  const ticks = ["−1", "0", "+1"].map((tick) => make("span", "", tick));
  const chart = make("figure", "pearson-chart", make("figcaption", "", axisNames[axis]),
    makeList("pearson-chart-rows", rows),
    makeDecoration("div", "pearson-scale", make("div", "pearson-ticks", ...ticks)));
  chart.setAttribute("aria-describedby", "pearson-legend");
  return chart;
}

function renderPearson({ labels, matrix }) {
  const parameters = labels.slice(0, -2);
  const [xValues, yValues] = matrix.slice(parameters.length);
  const strongest = (values) => parameters.reduce((best, name, index) =>
    values[index] !== null && Math.abs(values[index]) > best.size ? { name, size: Math.abs(values[index]) } : best,
  { name: null, size: 0 }).name;
  setText(byId("pearson-summary"), [["前後", xValues], ["左右", yValues]]
    .map(([side, values]) => [side, strongest(values)])
    .filter(([, name]) => name)
    .map(([side, name]) => `${side}落點和「${name}」關係最強`).join("，"));
  byId("pearson-charts").replaceChildren(
    buildPearsonChart("X", parameters, xValues),
    buildPearsonChart("Y", parameters, yValues),
  );
  renderTable("pearson", "Pearson 相關係數（底色越亮，相關程度越強）", ["欄位", ...labels],
    matrix.map((row, index) => [labels[index], ...row]), (cell, value) => {
      cell.className = value === null ? "correlation correlation-missing" : "correlation";
      cell.textContent = value === null ? "無法計算" : value.toFixed(3);
      if (value !== null) shadeHeatmapCell(cell, Math.abs(value));
    },
  );
}

// ---- 模型成績 ----

// 一行「說明＋數字＋長條」，用在模型和基準線的對照。
function setComparisonBar(id, text, width) {
  const row = byId(id);
  setText(row.querySelector(".validation-error-value"), text);
  row.querySelector(".axis-chart-bar").style.inlineSize = width;
}

function renderEvaluation(id, caption, batches) {
  const rows = [
    ["X 軸 MAE（格）", "x", "mae"],
    ["X 軸 MSE（格²）", "x", "mse"],
    ["X 軸 RMSE（格）", "x", "rmse"],
    ["Y 軸 MAE（格）", "y", "mae"],
    ["Y 軸 MSE（格²）", "y", "mse"],
    ["Y 軸 RMSE（格）", "y", "rmse"],
    ["雙軸平均歐氏距離（格）", "mean_distance"],
    ["雙軸 RMSE（格）", "rmse_distance"],
  ];
  renderTable(id, caption, ["指標", ...batches.map(([name]) => name)], rows.map(([label, key, metric]) => [
    label, ...batches.map(([, values]) => (metric ? values[key][metric] : values[key]).toFixed(4)),
  ]));
}

function renderHits(element, hits, balls) {
  element.hidden = !hits || balls === 0;
  setText(element, element.hidden ? "" :
    `${percent(hits.within_one, balls)} 的球差 1 格以內，${percent(hits.same_cell, balls)} 猜中同一格`);
}

function renderValidationErrors(evaluation, baseline, hits) {
  const balls = evaluation.balls;
  const maximum = Math.max(evaluation.mean_distance, baseline.mean_distance) || 1;
  for (const [id, { mean_distance: distance }] of [
    ["validation-model-error", evaluation], ["validation-baseline-error", baseline],
  ]) setComparisonBar(id, distance.toFixed(2), `${(distance / maximum) * 100}%`);
  renderHits(byId("validation-hits"), hits, balls);
  setText(byId("validation-count"), `五折驗證 · ${number.format(balls)} 顆有效球` + (hits
    ? ` · 差 1 格以內 ${number.format(hits.within_one)} 球 · 猜中同一格 ${number.format(hits.same_cell)} 球` : ""));
  renderEvaluation("metrics", "迴歸模型與基準線", [["兩軸勝出模型", evaluation], ["基準線", baseline]]);
}

function renderValidity(validity) {
  const available = Boolean(validity?.available);
  const unavailable = byId("validity-unavailable");
  unavailable.hidden = available;
  byId("validity-content").hidden = !available;
  setText(unavailable, available ? "" : validity?.reason ?? "這版正式模型沒有有效球機率，重新訓練後才會產生。");
  if (!available) return;

  // 畫面上只留一個重點：模型比「不用模型、全部猜同一種」多猜對多少；其餘收進完整指標。
  setText(byId("validity-baseline-label"), `不用模型、全部猜${validity.valid_rate < 0.5 ? "無效" : "有效"}，只對`);
  for (const [id, accuracy] of [["validity-model", validity.accuracy], ["validity-baseline", validity.baseline_accuracy]]) {
    setComparisonBar(id, percent(accuracy, 1), percent(accuracy, 1));
  }
  setText(byId("validity-count"), `五折驗證 · ${number.format(validity.balls)} 顆球（含無效球）· 機率 50% 以上算有效`);
  const optional = (value) => (value == null ? "—" : value.toFixed(4));
  renderTable("validity-metrics", "有效球機率模型與基準線", ["指標", "模型", "基準線"], [
    ["正確率（越高越好）", validity.accuracy.toFixed(4), validity.baseline_accuracy.toFixed(4)],
    ["Brier（越低越好）", validity.brier.toFixed(4), validity.baseline_brier.toFixed(4)],
    ["AUC（越高越好）", optional(validity.auc), "0.5000"],
  ]);
  renderTable("validity-bands", "模型說的機率可信嗎？（實際比例落在區間內就可信）", ["模型說的機率", "實際有效", "球數"],
    validity.bands.map(({ low, high, balls, valid_balls: valid }) => [
      `${Math.round(low * 100)}–${Math.round(high * 100)}%`,
      balls ? percent(valid, balls) : "無資料",
      number.format(balls),
    ]),
  );
}

function renderModelSelection({ winners, selection, run_id: runId }) {
  const names = { baseline_x: "X 軸基準線（僅供比較）", baseline_y: "Y 軸基準線（僅供比較）" };
  for (const card of byId("model-results").children) {
    const { axis } = card.dataset;
    const rows = [];
    for (const [algorithm, name] of Object.entries(algorithmNames)) {
      const model = algorithm + axis;
      names[model] = `${axis.toUpperCase()} 軸 ${name}`;
      // 各版本用過的模型不同，這份報表沒有的模型不列出。
      if (!(model in selection)) continue;
      const isWinner = model === winners[axis];
      if (isWinner) setText(card.querySelector(".model-result-winner"), name);
      rows.push(make("div", isWinner ? "is-winner" : "",
        make("dt", "", name), make("dd", "", selection[model].mean.toFixed(4))));
    }
    card.querySelector(".model-result-scores").replaceChildren(...rows);
  }
  setText(byId("selection-run"), "訓練批次 " + runId);
  renderTable("scores", "五折平均 MSE（格²，每折同權）", ["模型", ...foldLabels, "五折平均"],
    Object.entries(selection).map(([model, candidate]) => [
      names[model] ?? model, ...foldLabels.map((fold) => candidate.folds[fold].toFixed(4)),
      candidate.mean.toFixed(4),
    ]),
  );
}

function renderFoldGuide(split) {
  byId("fold-rotation").replaceChildren(...foldLabels.map((validationFold, index) => make("li", "",
    make("span", "fold-round", `第 ${index + 1} 輪`),
    ...foldLabels.map((fold) => {
      const isValidation = fold === validationFold;
      return make("span", isValidation ? "fold-cell is-validation" : "fold-cell",
        make("strong", "", fold), make("span", "", isValidation ? "驗證" : "訓練"));
    }),
  )));
  setText(byId("split-method"), "切分方法 " + split.method +
    (split.fallback_reason ? "。改用 GroupKFold 的原因為" + split.fallback_reason : ""));
  setText(byId("split-warning"), split.warnings.length ? "分層切分警告／" + split.warnings.join("／") : "");
  renderTable("fold-summary", "各折資料量",
    ["折別", "訓練球數", "實際當教材", "訓練組數", "驗證球數", "驗證組數"],
    Object.entries(split.folds).map(([fold, counts]) => [fold, ...[
      counts.training_balls, counts.fitted_balls ?? counts.training_balls, counts.training_groups,
      counts.validation_balls, counts.validation_groups,
    ].map(number.format)]),
  );
}

function renderReport(report) {
  renderDataCounts(report.data);
  renderDistribution(report.data_summary);
  renderPearson(report.data_summary.pearson);
  renderValidationErrors(report.evaluation, report.baseline_evaluation, report.validation_hits);
  renderValidity(report.validity);
  renderModelSelection(report);
  renderFoldGuide(report.split);
  byId("report-status").hidden = true;
  for (const section of [byId("training-data-summary"), byId("report")]) {
    const firstAppearance = section.hidden;
    section.hidden = false;
    if (firstAppearance) reveal(section);
  }
}
