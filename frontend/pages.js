/*
   系統和公開網站共用：三個頁面的內容

   目錄
      1. 報表：表格和圖
      2. 報表：訓練資料整理
      3. 報表：模型成績
      4. 球桌圖
      5. 落點預測
      6. 落點預測：和實測比對
      7. 落點預測：結果
      8. 落點預測：輸入和送出
      9. 查答案表
     10. 滑桿和圓環
     11. 指定落點
     12. 指定落點：查表和挑選
     13. 指定落點：畫面
     14. 指定落點：捲到看得見
     15. 指定落點：選格子
     16. 指定落點：選球種
     17. 指定落點：開始使用
*/

"use strict";

// ==================================================
// 報表：表格和圖
// ==================================================

const foldLabels = [..."ABCDE"];

const algorithmNames = {
  ET: "Extra Trees",
  HGB: "梯度提升樹",
  GP: "高斯過程",
  SIM: "球路模擬",
  ENS: "模型平均",
};

const axisNames = { X: "前後（X 軸）", Y: "左右（Y 軸）" };

const percent = (count, total) => (100 * count / total).toFixed(1) + "%";

function makeDecoration(tag, className, ...content) {
  const element = make(tag, className, ...content);
  element.setAttribute("aria-hidden", "true");
  return element;
}

function makeList(className, items) {
  const list = make("ul", className, ...items);
  list.setAttribute("role", "list");
  return list;
}

function buildTable(
  caption,
  columns,
  rows,
  renderCell = (cell, value) => {
    cell.textContent = value;
  },
) {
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
  return wrapper;
}

function renderTable(id, ...table) {
  byId(id).replaceChildren(buildTable(...table));
}

// ==================================================
// 報表：訓練資料整理
// ==================================================

function renderDataCounts(data) {
  for (const value of byId("report-counts").querySelectorAll("[data-count]")) {
    setText(value, formatNumber(data[value.dataset.count]));
  }
  setText(byId("fitted-balls"), formatNumber(data.training_balls - data.outlier_balls));
}

function buildAxisChart(axis, counts, maximum) {
  const caption = make("figcaption", "", axisNames[axis] + "分布");
  const total = counts.reduce((sum, count) => sum + count, 0);
  if (total === 0) {
    return make("figure", "axis-chart", caption, make("p", "report-meta", "無有效球資料"));
  }

  const rows = counts.map((count, index) => {
    const bar = make("span", "axis-chart-bar");
    bar.style.inlineSize = `${(count / maximum) * 100}%`;
    return make(
      "li",
      "axis-chart-row",
      make("span", "", `第 ${index + 1} 格`),
      makeDecoration("span", "axis-chart-track", bar),
      make("span", "axis-chart-value", `${formatNumber(count)} 球（${percent(count, total)}）`),
    );
  });
  const ticks = [0, maximum].map((tick) => make("span", "", formatNumber(tick)));
  return make(
    "figure",
    "axis-chart",
    caption,
    makeList("axis-chart-rows", rows),
    makeDecoration("div", "axis-chart-scale", make("div", "axis-chart-ticks", ...ticks)),
  );
}

function renderLandingHeatmap(grid) {
  const maximum = Math.max(0, ...grid.flat().map(({ balls }) => balls));
  const body = byId("landing-grid").tBodies[0];
  body.replaceChildren();

  for (let x = 0; x < 5; x++) {
    const row = body.insertRow();
    const heading = make("th", "", String(x + 1));
    heading.scope = "row";
    heading.setAttribute("aria-label", `X 軸第 ${x + 1} 格`);
    row.append(heading);
    for (const { balls, groups } of grid.map((cells) => cells[x])) {
      const cell = row.insertCell();
      shadeHeatmapCell(cell, maximum ? balls / maximum : 0);
      cell.append(
        make("strong", "", formatNumber(balls)),
        make("span", "", `${formatNumber(groups)} 組`),
      );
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
  setText(
    byId("observed-coverage"),
    `${formatNumber(observed)}／${formatNumber(totalCells)}\u00A0格`,
  );
  setText(
    byId("observed-minimum"),
    observed ? `${formatNumber(summary.min_observed_balls)} 球` : "—",
  );
  setText(
    byId("unobserved-cells"),
    unobserved.length
      ? "未觀測格 " + unobserved.map(([x, y]) => formatLanding(x, y)).join("、")
      : "",
  );
  setText(
    byId("coverage-warning"),
    summary.sparse_cells.length
      ? "少於五組參數、無法分到五折的格子：" +
        summary.sparse_cells
          .map(({ x, y, balls, groups }) =>
            formatLanding(x, y) +
            " " +
            formatNumber(balls) +
            " 球／" +
            formatNumber(groups) +
            " 組")
          .join("、")
      : "",
  );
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
    return make(
      "li",
      "pearson-chart-row",
      make("span", "", parameter),
      track,
      make("span", "pearson-coefficient", coefficient),
    );
  });
  const ticks = ["−1", "0", "+1"].map((tick) => make("span", "", tick));
  const chart = make(
    "figure",
    "pearson-chart",
    make("figcaption", "", axisNames[axis]),
    makeList("pearson-chart-rows", rows),
    makeDecoration("div", "pearson-scale", make("div", "pearson-ticks", ...ticks)),
  );
  chart.setAttribute("aria-describedby", "pearson-legend");
  return chart;
}

function renderPearson({ labels, matrix }) {
  const parameters = labels.slice(0, -2);
  const [xValues, yValues] = matrix.slice(parameters.length);
  const strongest = (values) =>
    parameters.reduce(
      (best, name, index) =>
        values[index] !== null && Math.abs(values[index]) > best.size
          ? { name, size: Math.abs(values[index]) }
          : best,
      { name: null, size: 0 },
    ).name;
  setText(
    byId("pearson-summary"),
    [["前後", strongest(xValues)], ["左右", strongest(yValues)]]
      .filter(([, name]) => name)
      .map(([side, name]) => `${side}落點和「${name}」關係最強`)
      .join("，"),
  );
  byId("pearson-charts").replaceChildren(
    buildPearsonChart("X", parameters, xValues),
    buildPearsonChart("Y", parameters, yValues),
  );
  renderTable(
    "pearson",
    "Pearson 相關係數（底色越亮，相關程度越強）",
    ["欄位", ...labels],
    matrix.map((row, index) => [labels[index], ...row]),
    (cell, value) => {
      cell.className = value === null ? "correlation correlation-missing" : "correlation";
      cell.textContent = value === null ? "無法計算" : value.toFixed(3);
      if (value !== null) shadeHeatmapCell(cell, Math.abs(value));
    },
  );
}

// ==================================================
// 報表：模型成績
// ==================================================

function renderValidationErrors(evaluation, baseline, hits) {
  const balls = evaluation.balls;
  const maximum = Math.max(evaluation.mean_distance, baseline.mean_distance) || 1;
  for (const [id, { mean_distance: distance }] of [
    ["validation-model-error", evaluation],
    ["validation-baseline-error", baseline],
  ]) {
    setComparisonBar(id, distance.toFixed(2), `${(distance / maximum) * 100}%`);
  }

  const { within_one: near, same_cell: same } = hits;
  setText(
    byId("validation-hits"),
    `${percent(near, balls)} 的球差 1\u00A0格以內，${percent(same, balls)} 猜中同一格`,
  );
  setText(
    byId("validation-count"),
    [
      "五折驗證",
      `${formatNumber(balls)}\u00A0顆有效球`,
      `差 1\u00A0格以內 ${formatNumber(near)}\u00A0球`,
      `猜中同一格 ${formatNumber(same)}\u00A0球`,
    ].join(" · "),
  );

  const rows = [
    ["X 軸 MAE（格）", ({ x }) => x.mae],
    ["X 軸 MSE（格²）", ({ x }) => x.mse],
    ["X 軸 RMSE（格）", ({ x }) => x.rmse],
    ["Y 軸 MAE（格）", ({ y }) => y.mae],
    ["Y 軸 MSE（格²）", ({ y }) => y.mse],
    ["Y 軸 RMSE（格）", ({ y }) => y.rmse],
    ["雙軸平均歐氏距離（格）", (scores) => scores.mean_distance],
    ["雙軸 RMSE（格）", (scores) => scores.rmse_distance],
  ];
  renderTable(
    "metrics",
    "迴歸模型與基準線",
    ["指標", "兩軸勝出模型", "基準線"],
    rows.map(([name, read]) => [name, read(evaluation).toFixed(4), read(baseline).toFixed(4)]),
  );
}

function renderValidity(validity) {
  const { available, reason = "" } = validity;
  const unavailable = byId("validity-unavailable");
  unavailable.hidden = available;
  byId("validity-content").hidden = !available;
  setText(unavailable, reason);
  if (!available) return;

  setText(
    byId("validity-baseline-label"),
    `不用模型、全部猜${validity.valid_rate < 0.5 ? "無效" : "有效"}，只對`,
  );
  for (const [id, accuracy] of [
    ["validity-model", validity.accuracy],
    ["validity-baseline", validity.baseline_accuracy],
  ]) {
    setComparisonBar(id, percent(accuracy, 1), percent(accuracy, 1));
  }
  setText(
    byId("validity-count"),
    `五折驗證 · ${formatNumber(validity.balls)}\u00A0顆球（含無效球）` +
    "· 機率 50%\u00A0以上算有效",
  );
  const optional = (value) => (value == null ? "—" : value.toFixed(4));
  renderTable(
    "validity-metrics",
    "有效球機率模型與基準線",
    ["指標", "模型", "基準線"],
    [
      ["正確率（越高越好）", validity.accuracy.toFixed(4), validity.baseline_accuracy.toFixed(4)],
      ["Brier（越低越好）", validity.brier.toFixed(4), validity.baseline_brier.toFixed(4)],
      ["AUC（越高越好）", optional(validity.auc), "0.5000"],
    ],
  );
  renderTable(
    "validity-bands",
    "模型說的機率可信嗎？（實際比例落在區間內就可信）",
    ["模型說的機率", "實際有效", "球數"],
    validity.bands.map(({ low, high, balls, valid_balls: valid }) => [
      `${Math.round(low * 100)}–${Math.round(high * 100)}%`,
      balls ? percent(valid, balls) : "無資料",
      formatNumber(balls),
    ]),
  );
}

function renderModelSelection({ winners, selection, run_id: runId }) {
  const names = {
    baseline_x: "X 軸基準線（僅供比較）",
    baseline_y: "Y 軸基準線（僅供比較）",
  };
  for (const card of byId("model-results").children) {
    const { axis } = card.dataset;
    const rows = [];
    for (const [algorithm, name] of Object.entries(algorithmNames)) {
      const model = algorithm + axis;
      names[model] = `${axis.toUpperCase()} 軸 ${name}`;

      const isWinner = model === winners[axis];
      if (isWinner) setText(card.querySelector(".model-result-winner"), name);
      rows.push(
        make(
          "div",
          isWinner ? "is-winner" : "",
          make("dt", "", name),
          make("dd", "", selection[model].mean.toFixed(4)),
        ),
      );
    }
    card.querySelector(".model-result-scores").replaceChildren(...rows);
  }
  setText(byId("selection-run"), "訓練批次 " + runId);
  renderTable(
    "scores",
    "五折平均 MSE（格²，每折同權）",
    ["模型", ...foldLabels, "五折平均"],
    Object.entries(selection).map(([model, candidate]) => [
      names[model],
      ...foldLabels.map((fold) => candidate.folds[fold].toFixed(4)),
      candidate.mean.toFixed(4),
    ]),
  );
}

function renderFoldGuide(split) {
  byId("fold-rotation").replaceChildren(
    ...foldLabels.map((validationFold, index) =>
      make(
        "li",
        "",
        make("span", "fold-round", `第 ${index + 1} 輪`),
        ...foldLabels.map((fold) => {
          const isValidation = fold === validationFold;
          return make(
            "span",
            isValidation ? "fold-cell is-validation" : "fold-cell",
            make("strong", "", fold),
            make("span", "", isValidation ? "驗證" : "訓練"),
          );
        }),
      )),
  );
  setText(
    byId("split-method"),
    "切分方法 " +
    split.method +
    (split.fallback_reason ? "。改用 GroupKFold 的原因為" + split.fallback_reason : ""),
  );
  setText(
    byId("split-warning"),
    split.warnings.length ? "分層切分警告／" + split.warnings.join("／") : "",
  );
  renderTable(
    "fold-summary",
    "各折資料量",
    ["折別", "訓練球數", "實際當教材", "訓練組數", "驗證球數", "驗證組數"],
    Object.entries(split.folds).map(([fold, counts]) => [
      fold,
      ...[
        counts.training_balls,
        counts.fitted_balls,
        counts.training_groups,
        counts.validation_balls,
        counts.validation_groups,
      ].map(formatNumber),
    ]),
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

// ==================================================
// 球桌圖
// ==================================================

const SMALLEST_SHOWN_CHANCE = 0.05;
const COURT_SEEN = 0.4;

function predictedCell({ x, y }) {
  const cell = (value) => Math.min(5, Math.max(1, Math.floor(value + 0.5)));
  return { x: cell(x), y: cell(y) };
}

function createCourt(root, makeCell) {
  const board = root.querySelector(".court-cells");
  const ball = root.querySelector(".court-marker");
  const axes = { x: [], y: [] };
  const cells = [];
  let shown = null;
  let waiting = null;
  let painted = [];

  for (const axis of ["x", "y"]) {
    for (let index = 1; index <= 5; index++) axes[axis].push(make("span", "", String(index)));
    root.querySelector(".court-axis--" + axis).append(...axes[axis]);
  }
  for (let x = 1; x <= 5; x++) {
    for (let y = 1; y <= 5; y++) cells.push({ x, y, cell: makeCell(x, y) });
  }
  board.prepend(...cells.map(({ cell }) => cell));

  function draw(look) {
    if (!look && !shown) return;
    shown = look;
    const { target, chances, place } = look ?? {};
    const highest = chances ? Math.max(...chances.flat()) : 1;
    for (const axis of ["x", "y"]) {
      axes[axis].forEach((label, index) =>
        label.classList.toggle("is-active", target?.[axis] === index + 1));
    }

    painted = cells.map(({ x, y, cell }, index) => {
      const value = chances?.[x - 1][y - 1] ?? 0;
      const strength = Math.round(value / highest * 100) / 100;
      const predicted = target?.x === x && target.y === y;
      const now = predicted || strength > 0;
      if (now || painted[index]) {
        cell.classList.toggle("is-lit", Boolean(place));
        cell.classList.toggle("is-predicted", predicted);
        setText(cell, value >= SMALLEST_SHOWN_CHANCE ? wholePercent(value) : "");
        if (strength) {
          shadeHeatmapCell(cell, strength);
        } else {
          cell.style.removeProperty("--heatmap-strength");
          cell.classList.remove("is-light-cell");
        }
      }
      return now;
    });
    ball.hidden = !place;
    if (place) {
      ball.style.left = (place.y - 0.5) / 5 * 100 + "%";
      ball.style.top = (place.x - 0.5) / 5 * 100 + "%";
    }
  }

  function dropBall() {
    if (!canAnimate(ball)) return;
    stopAnimations(ball);
    const fall = "cubic-bezier(0.333, 0, 0.667, 0.333)";
    const rise = "cubic-bezier(0.333, 0.667, 0.667, 1)";

    const height = (balls) => ({ translate: `-50% ${-50 - balls * 100}%`, scale: 1 + balls / 12 });
    animate(
      ball,
      [
        { ...height(6), opacity: 0, easing: fall },
        { opacity: 1, offset: 0.2 },
        { ...height(0), offset: 0.434, easing: rise },
        { ...height(1.215), offset: 0.629, easing: fall },
        { ...height(0), offset: 0.824, easing: rise },
        { ...height(0.246), offset: 0.912, easing: fall },
        { ...height(0), opacity: 1 },
      ],
      "effects",
      { duration: 668, easing: "linear" },
    );
    animate(ball, { scale: [0.6, 3.4], opacity: [0.9, 0] }, "effects", {
      pseudoElement: "::after",
      delay: 290,
      duration: 520,
    });
  }

  function land() {
    if (!waiting) return;
    draw(waiting);
    waiting = null;
    watcher.disconnect();
    dropBall();
  }

  const watcher = new IntersectionObserver(
    (entries) => {
      if (entries.at(-1).intersectionRatio >= COURT_SEEN) land();
    },
    { threshold: COURT_SEEN },
  );

  function set(look) {
    waiting = null;
    watcher.disconnect();
    draw(look);
  }

  function show(look, scroll = window.scrollY) {
    waiting = look;
    watcher.disconnect();
    const { top, bottom } = settledBox(board);
    const seen = Math.min(bottom, scroll + window.innerHeight) - Math.max(top, scroll);
    if (seen >= (bottom - top) * COURT_SEEN) {
      requestAnimationFrame(land);
    } else {
      whenSettled(() => watcher.observe(board));
    }
  }

  return { cells, set, show };
}

// ==================================================
// 落點預測
// ==================================================

const predictionForm = byId("prediction-form");
const predictionResult = byId("prediction-result");
const predictionCourt = createCourt(byId("prediction-court"), () => make("span", "court-cell"));
const measuredStatus = byId("measured-status");
const measuredCoordinates = byId("measured-coordinates");
const measuredX = measuredCoordinates.querySelector('[name="x"]');
const measuredY = measuredCoordinates.querySelector('[name="y"]');

const UNLIKELY_VALID = 0.2;
const UNCERTAIN_VALID = 0.5;
const DEPTH_NAMES = ["靠網", "偏靠網", "中段", "偏底線", "底線"];
const SIDE_NAMES = ["最左", "偏左", "中間", "偏右", "最右"];

let predictionReady = false;
let lastPrediction = null;
let predictionRevision = 0;

function enablePrediction() {
  if (!predictionReady) showStatus("prediction-status", "等待輸入參數");
  predictionReady = true;
  byId("predict-button").disabled = false;
}

// ==================================================
// 落點預測：和實測比對
// ==================================================

const measuredChoice = () => measuredStatus.querySelector("input:checked");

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
  return [
    sameCell ? "猜中同一格" : "沒猜中同一格",
    "差 " +
    Math.hypot(dx, dy).toFixed(2) +
    " 格（前後 " +
    Math.abs(dx).toFixed(2) +
    "、左右 " +
    Math.abs(dy).toFixed(2) +
    "）",
    true,
  ];
}

function renderComparison() {
  const comparison = byId("comparison");
  const [verdict, detail, compared = false] = compareWithMeasured();
  setText(comparison.firstElementChild, verdict);
  setText(comparison.lastElementChild, detail);
  comparison.classList.toggle("is-compared", compared);
}

function updateMeasuredFields(animated = false) {
  const choice = measuredChoice();
  setText(byId("measured-value"), choice.parentElement.textContent);

  const wanted = choice.value === "valid";
  if (measuredCoordinates.disabled === wanted) {
    measuredCoordinates.disabled = !wanted;
    if (animated) fold(measuredCoordinates, wanted, { aim: aimMeasured });
  }
  renderComparison();
}

const measuredField = measuredStatus.parentElement;
const measuredChoices = measuredStatus.querySelector(".choice-list");
const comparisonBox = byId("comparison").parentElement;

function aimMeasured(seen) {
  const choosing = isOpening(measuredStatus);
  const rest = choosing ? seen : scrollToRestore(measuredStatus, seen);
  if (!choosing && measuredCoordinates.disabled) return rest;

  const { bottom } = settledBox(choosing ? measuredChoices : comparisonBox);
  return Math.max(rest, scrollToShow(settledBox(measuredField).top, bottom));
}

foldAims.set(measuredStatus, (details, seen) => aimMeasured(seen));

measuredStatus.addEventListener("change", () => updateMeasuredFields(true));

measuredCoordinates.addEventListener("input", renderComparison);

window.addEventListener("pageshow", () => updateMeasuredFields());

// ==================================================
// 落點預測：結果
// ==================================================

function validityLevel(probability) {
  if (probability == null) return null;
  if (probability < UNLIKELY_VALID) return "unlikely";
  return probability < UNCERTAIN_VALID ? "uncertain" : "likely";
}

function renderPredictionAnswer(result) {
  const cell = predictedCell(result);
  const landing = formatLanding(cell.x, cell.y);
  const unlikely = validityLevel(result.valid_probability) === "unlikely";
  showStatus("prediction-status", unlikely ? "極可能無效" : landing);
  byId("prediction-place").classList.toggle("is-named", !unlikely);
  byId("prediction-place").replaceChildren(
    ...(
      unlikely
        ? ["萬一落在桌上，大約在 " + landing]
        : [
            make("span", "", make("small", "", "前後"), " " + DEPTH_NAMES[cell.x - 1]),
            make("span", "", make("small", "", "左右"), " " + SIDE_NAMES[cell.y - 1]),
          ]
    ),
  );
}

function renderPredictionMeters(result) {
  const level = validityLevel(result?.valid_probability);
  if (level) {
    predictionResult.dataset.validity = level;
  } else {
    delete predictionResult.dataset.validity;
  }
  byId("prediction-court").classList.toggle("is-unlikely", level === "unlikely");
  setText(
    byId("prediction-validity-label"),
    level === "uncertain" ? "有效球機率（可能無效）" : "有效球機率",
  );

  const cell = result && predictedCell(result);
  const meters = {
    "prediction-validity": result?.valid_probability,
    "prediction-chance": result?.cell_probabilities[cell.x - 1][cell.y - 1],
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

function renderPredictionMeasured(cells = []) {
  const line = byId("prediction-measured");
  const total = cells.reduce((sum, { balls }) => sum + balls, 0);
  setText(
    line,
    total
      ? "實測過 " +
        total +
        " 球：" +
        cells.map(({ x, y, balls }) => formatLanding(x, y) + " ×" + balls).join("、")
      : "",
  );
  line.hidden = !total;
}

const predictionDetails = byId("prediction-details");
const heatmapPanel = byId("prediction-heatmap");
const heatmapFrame = heatmapPanel.querySelector(".court-frame");

function holdHeights(...boxes) {
  const heights = boxes.map((box) => boxOf(box).height);
  boxes.forEach((box, index) => {
    box.style.minBlockSize = heights[index] + "px";
  });
}

onWidthChange(() => {
  for (const box of [predictionResult, heatmapFrame]) box.style.minBlockSize = "";
});

function markDetails() {
  heatmapPanel.classList.toggle("is-beside-details", predictionDetails.open);
  predictionDetails.inert = !lastPrediction && !predictionDetails.open;
}

predictionDetails.querySelector("summary").addEventListener("click", () => {
  if (predictionDetails.open) return;
  holdHeights(predictionResult, heatmapFrame);
  heatmapPanel.classList.add("is-beside-details");
});

predictionDetails.addEventListener("toggle", markDetails);

function renderPredictionDetails(result) {
  if (!result) {
    for (const value of predictionDetails.querySelectorAll("dd")) setText(value, "—");
    return;
  }

  const cell = predictedCell(result);
  const [second] = predictionCourt.cells
    .filter(({ x, y }) => x !== cell.x || y !== cell.y)
    .map(({ x, y }) => ({ x, y, chance: result.cell_probabilities[x - 1][y - 1] }))
    .sort((left, right) => right.chance - left.chance);
  const facts = [
    ["精確落點", formatLanding(result.x.toFixed(2), result.y.toFixed(2))],
    ["第二可能的格子", formatLanding(second.x, second.y) + " " + wholePercent(second.chance)],
  ];
  const rate = result.reliability;
  if (rate) {
    facts.push(
      ["過去平均差", rate.mean_distance.toFixed(2) + " 格"],
      ["過去差 1 格以內", wholePercent(rate.within_one)],
      ["過去猜中同一格", wholePercent(rate.same_cell)],
    );
  }
  byId("prediction-facts").replaceChildren(
    ...facts.map(([name, value]) => make("div", "", make("dt", "", name), make("dd", "", value))),
  );

  let note = "";
  if (rate) {
    note = result.measured.length
      ? "「過去」是同一次連發的球；改天重測同一組參數，通常會差更多"
      : "「過去」是模型猜沒測過的參數時的成績";
  }
  setText(byId("prediction-reliability"), note);
}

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

  predictionResult.style.minBlockSize = beside ? before + "px" : "";
  const change = boxOf(predictionResult).height - before;
  const aim = (seen) => {
    const { top, bottom } = settledBox(predictionResult);
    return Math.max(seen, scrollToShow(top, bottom));
  };
  predictionCourt.show(
    { target: predictedCell(result), chances: result.cell_probabilities, place: result },
    aim(window.scrollY),
  );
  if (Math.abs(change) < 1) {
    glide(predictionResult, aim);
  } else {
    if (change < 0) predictionResult.style.minBlockSize = before + "px";
    const stretched = beside && !predictionDetails.open;
    fold(predictionResult, change > 0, {
      aim,
      space: toPixel(Math.abs(change)),
      close: () => {
        predictionResult.style.minBlockSize = "";
      },
      beside: stretched ? [heatmapPanel, heatmapFrame] : [],
    });

    if (stretched) figure.forEach((part, index) => slideFrom(part, tops[index] - boxOf(part).top));
  }

  for (const part of predictionResult.querySelectorAll(":scope > :not(.result-label, [hidden])")) {
    reveal(part, { distance: 0, from: again ? 0.3 : 0 });
  }
  growMeters();
}

function showPredictionMessage(state, message) {
  if (lastPrediction) {
    holdHeights(predictionResult);
    lastPrediction = null;
    setText(byId("prediction-place"), "");
    renderPredictionMeters(null);
    renderPredictionMeasured();
    renderPredictionDetails(null);
    predictionCourt.set(null);
    renderComparison();
    markDetails();
  }
  if (state) {
    predictionResult.dataset.state = state;
  } else {
    delete predictionResult.dataset.state;
  }
  showStatus("prediction-status", message, state === "error");
}

// ==================================================
// 落點預測：輸入和送出
// ==================================================

predictionForm.addEventListener("input", ({ target }) => {
  target.setCustomValidity("");
  predictionRevision++;
  if (predictionResult.dataset.state) {
    showPredictionMessage(null, "請按「預測落點」更新結果。");
  }
});

document.addEventListener(
  "wheel",
  ({ target }) => {
    if (target === document.activeElement && target.type === "number") target.blur();
  },
  { passive: true, capture: true },
);

predictionForm.addEventListener("keydown", (event) => {
  if (event.key !== "Enter" || event.isComposing || !(event.target instanceof HTMLInputElement)) {
    return;
  }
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
  if (!button.disabled) {
    button.focus();
  } else {
    inputs[0].focus();
    inputs[0].select();
  }
});

predictionForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!predictionReady) return;

  if (document.activeElement instanceof HTMLInputElement) document.activeElement.blur();
  const revision = ++predictionRevision;
  const isLatest = () => revision === predictionRevision;

  const waiting = setTimeout(() => {
    if (isLatest()) showPredictionMessage("pending", "正在預測…");
  }, 150);
  try {
    const result = await requestPrediction(Object.fromEntries(new FormData(predictionForm)));
    if (isLatest()) showPrediction(result);
  } catch (error) {
    if (isLatest()) showPredictionMessage("error", error.message);
  } finally {
    clearTimeout(waiting);
  }
});

updateMeasuredFields();

// ==================================================
// 查答案表
// ==================================================

const ANSWER_BYTES = 3;
const AXIS_STEPS = 401;
const NO_PROBABILITY = 101;

let table = null;
let tableFolder = "";
const tableParts = new Map();

async function fetchFile(path, options) {
  const response = await fetch(path, options);
  if (!response.ok) throw new Error("HTTP " + response.status);
  return response;
}

async function openTable(address, options) {
  const opened = await (await fetchFile(address, options)).json();
  tableFolder = new URL(".", new URL(address, window.location.href)).href;
  tableParts.clear();
  table = opened;
}

async function fetchPart(name, fingerprint, size, index) {
  const start = index * size;
  const response = await fetchFile(tableFolder + name + "?v=" + fingerprint.slice(0, 12), {
    headers: { Range: `bytes=${start}-${start + size - 1}` },
    cache: "no-store",
    signal: AbortSignal.timeout?.(20000),
  });
  const bytes = new Uint8Array(await response.arrayBuffer());

  const part = response.status === 206 ? bytes : bytes.subarray(start, start + size);
  if (part.length !== size) throw new Error("表的大小不符");
  return part;
}

function loadPart(name, fingerprint, size, index) {
  const key = name + index;
  if (!tableParts.has(key)) {
    const part = fetchPart(name, fingerprint, size, index);
    part.catch(() => tableParts.delete(key));
    tableParts.set(key, part);
  }
  return tableParts.get(key);
}

function readAnswer(bytes, start) {
  const number = bytes[start] * 65536 + bytes[start + 1] * 256 + bytes[start + 2];

  const x = number % AXIS_STEPS;
  const y = Math.floor(number / AXIS_STEPS) % AXIS_STEPS;
  const valid = Math.floor(number / AXIS_STEPS ** 2);
  return {
    x: (100 + x) / 100,
    y: (100 + y) / 100,
    valid: valid === NO_PROBABILITY ? null : valid / 100,
    along: table.chances.x[x],
    across: table.chances.y[y],
  };
}

// ==================================================
// 滑桿和圓環
// ==================================================

const ballPace = { held: 0.18, released: 0.3 };
const coastFrom = 0.3;
const coastTime = 100;
const coastWindow = 50;
const dragSlop = { mouse: 2, touch: 10 };

function createKnob(
  root,
  area,
  {
    measure,
    still,
    placeOf,
    numberAt,
    draw,
    apart = (to, from) => to - from,
    limit = (place) => place,
    rest = limit,
    loops = false,
    scrolls = false,
  },
) {
  const knob = root.querySelector("input");
  const ball = root.querySelector(".knob-ball");
  const spring = createSpring(placeOf(knob.valueAsNumber), ballPace.released, 1, still);
  let frame = 0;
  let last = 0;

  let drag = null;

  function step(now) {
    Object.assign(spring, springAt(spring, Math.min(Math.max(now - last, 0), 64) / 1000));
    last = Math.max(now, last);
    const arrived = springResting(spring, spring);
    if (arrived) Object.assign(spring, { value: spring.target, velocity: 0 });
    draw(spring.value);
    frame = arrived ? 0 : requestAnimationFrame(step);

    if (arrived && !drag) root.classList.remove("is-rolling");
  }

  function go(place, pace, moved = 0) {
    Object.assign(spring, {
      value: limit(spring.value + moved),
      target: place,
      omega: 2 * Math.PI / pace,
    });
    if (!canAnimate(area)) {
      Object.assign(spring, { value: place, velocity: 0 });
      draw(place);
    } else if (!frame) {
      root.classList.add("is-rolling");
      last = performance.now();
      frame = requestAnimationFrame(step);
    }
  }

  const near = (place, from) => limit(from + apart(place, from));

  function setNumber(number) {
    if (number === knob.valueAsNumber) return;
    knob.value = number;
    knob.dispatchEvent(new Event("input", { bubbles: true }));
  }

  knob.addEventListener("input", () => {
    if (!drag) go(near(placeOf(knob.valueAsNumber), spring.target), ballPace.released);
  });

  function follow(event) {
    drag.live = true;
    const at = drag.locate(event.pageX - drag.left, event.pageY - drag.top);
    if (at === null) {
      Object.assign(drag, { hand: null, trail: [] });
      return;
    }
    const hand = near(at - drag.grip, spring.target);
    const place = rest(hand);

    const free = place === hand;
    go(place, ballPace.held, free && drag.hand !== null ? hand - drag.hand : 0);
    drag.hand = free ? hand : null;
    drag.trail.push({ time: event.timeStamp, hand });
    while (drag.trail.length > 2 && event.timeStamp - drag.trail[1].time >= coastWindow) {
      drag.trail.shift();
    }
    setNumber(numberAt(place));
  }

  function letGoSpeed(trail, time) {
    const [first, latest] = [trail[0], trail.at(-1)];
    if (time === undefined || trail.length < 2 || time - latest.time > coastWindow) return 0;
    return (latest.hand - first.hand) / Math.max(latest.time - first.time, 1);
  }

  function letGo(time) {
    if (!drag) return;
    const speed = letGoSpeed(drag.trail, time);
    const coast =
      Math.sign(speed) * Math.max(Math.abs(speed) - coastFrom * drag.pixel, 0) * coastTime;
    const { live } = drag;
    drag = null;
    area.classList.remove("is-held");
    const goal = limit(spring.target + coast);
    if (live) setNumber(numberAt(rest(goal)));
    const place = near(placeOf(knob.valueAsNumber), goal);
    go(place, ballPace.released);

    const left = place - spring.value;
    if (!coast || left * speed <= 0) return;
    spring.omega = Math.min(speed * 1000 / left, 2 * Math.PI / ballPace.held);
    spring.velocity = spring.omega * left;
  }

  area.addEventListener("pointerdown", (event) => {
    if (!event.isPrimary || event.button !== 0) return;
    const { left, top, width } = boxOf(area);
    const { locate, pixel } = measure(width, ball.offsetWidth);
    const at = locate(event.clientX - left, event.clientY - top);
    if (at === null) return;
    const byFinger = event.pointerType === "touch";
    const gap = apart(at, spring.value);
    const onBall = Math.abs(gap) < (ball.offsetWidth / 2 + (byFinger ? 8 : 0)) * pixel;
    area.setPointerCapture(event.pointerId);
    area.classList.add("is-held");
    drag = {
      x: event.clientX,
      y: event.clientY,
      slop: byFinger ? dragSlop.touch : dragSlop.mouse,
      byFinger,
      left: left + window.scrollX,
      top: top + window.scrollY,
      locate,
      pixel,
      onBall,
      grip: onBall ? gap : 0,
      live: false,
      hand: null,
      trail: [],
    };
    if (onBall) {
      spring.velocity = 0;
      go(spring.value, ballPace.held);
    } else if (!byFinger || !scrolls) {
      follow(event);
    }
  });

  area.addEventListener("pointermove", (event) => {
    if (!drag || !area.hasPointerCapture(event.pointerId)) return;
    const across = Math.abs(event.clientX - drag.x);
    const down = Math.abs(event.clientY - drag.y);
    const scrolling = drag.byFinger && scrolls && across <= down;
    if (drag.live || (Math.hypot(across, down) >= drag.slop && !scrolling)) follow(event);
  });

  area.addEventListener("pointerup", (event) => {
    if (!drag) return;
    const tapped =
      !drag.live &&
      !drag.onBall &&
      Math.hypot(event.clientX - drag.x, event.clientY - drag.y) < drag.slop;
    if (tapped) follow(event);
    letGo(event.timeStamp);
  });
  area.addEventListener("lostpointercapture", () => letGo());

  function stepBy(step) {
    const count = Number(knob.max);
    const next = knob.valueAsNumber + step;
    setNumber(loops ? (next + count - 1) % count + 1 : Math.min(Math.max(next, 1), count));
  }

  for (const button of root.querySelectorAll(".step")) {
    let repeating = 0;
    let stepped = false;
    const press = (wait) => {
      if (button.closest("[hidden]")) return;
      stepped = true;
      stepBy(Number(button.value));
      repeating = setTimeout(press, wait, 70);
    };
    button.addEventListener("pointerdown", (event) => {
      if (!event.isPrimary || event.button !== 0) return;
      button.setPointerCapture(event.pointerId);
      stepped = false;

      if (event.pointerType === "touch") {
        repeating = setTimeout(press, 400, 70);
      } else {
        press(400);
      }
    });
    button.addEventListener("lostpointercapture", () => clearTimeout(repeating));

    button.addEventListener("click", ({ detail }) => {
      if (!detail || !stepped) stepBy(Number(button.value));
    });
  }

  draw(spring.value);
}

function createSlider(root) {
  const lane = root.querySelector(".slider-lane");
  const knob = lane.querySelector("input");
  const ball = lane.querySelector(".knob-ball");

  const arms = [ball.parentElement, lane.querySelector(".slider-rail > .slider-arm")];
  const steps = knob.max - 1;
  const placeOf = (number) => (number - 1) / steps;
  const shift = (place) => (place * 100).toFixed(3) + "%";
  createKnob(root, lane, {
    placeOf,
    numberAt: (place) => Math.round(place * steps) + 1,
    limit: (place) => Math.min(Math.max(place, 0), 1),
    measure(width, size) {
      const pixel = 1 / (width - size);
      return { pixel, locate: (x) => (x - size / 2) * pixel };
    },
    still: 0.0003,
    draw(place) {
      for (const arm of arms) arm.style.translate = shift(place);
    },
    scrolls: true,
  });
  return { at: (number) => shift(placeOf(number)) };
}

function createDial(root, { degrees, snap }) {
  const rim = root.querySelector(".dial-rim");
  const count = Number(root.querySelector("input").max);
  const arm = root.querySelector(".knob-ball").parentElement;
  const placeOf = (number) => (number - 1) * degrees;
  const turn = (place) => place.toFixed(2) + "deg";
  createKnob(root, rim, {
    placeOf,
    numberAt: (place) =>
      Math.min(Math.round((place % 360 + 360) % 360 / degrees) % (360 / degrees) + 1, count),
    apart: (to, from) => ((to - from) % 360 + 540) % 360 - 180,
    rest(place) {
      const straight = Math.round(place / 90) * 90;
      return Math.abs(place - straight) < snap ? straight : place;
    },
    measure(width) {
      const locate = (x, y) => {
        const across = x - width / 2;
        const down = y - width / 2;

        return Math.hypot(across, down) < width / 8
          ? null
          : Math.atan2(across, -down) * 180 / Math.PI;
      };
      return { locate, pixel: 360 / (Math.PI * arm.offsetWidth) };
    },
    still: 0.05,
    draw(place) {
      arm.style.rotate = turn(place);
    },
    loops: true,
  });
  return { at: (number) => turn(placeOf(number)) };
}

// ==================================================
// 指定落點
// ==================================================

const TARGET_BYTES = 5;

const SPEEDS = [
  ["慢球", 1, 20],
  ["中速", 21, 40],
  ["快球", 41, 99],
];

const SPINS = [
  ["上旋", 1, 1],
  ["左側上旋", 2, 15],
  ["左側旋", 16, 16],
  ["左側下旋", 17, 30],
  ["下旋", 31, 31],
  ["右側下旋", 32, 45],
  ["右側旋", 46, 46],
  ["右側上旋", 47, 59],
];

const SPIN_DEGREES = 6;
const DIAL_SNAP = 8;
const SPEED_STEP = 20;
const SPIN_STEP = 45 / SPIN_DEGREES;

const targetView = byId("target-view");
const targetPanel = byId("target-cell");
const targetBoard = targetPanel.querySelector(".court-cells");
const ballStage = byId("ball-stage");
const ballMode = byId("ball-mode");
const ballPanes = { random: byId("random-ball"), manual: byId("manual-ball") };
const strengthKnob = byId("ball-strength");
const spinKnob = byId("ball-spin");
const targetAnswer = byId("target-answer");
const targetResult = byId("target-result");
const targetBar = targetResult.querySelector(".axis-chart-bar");
const targetStatus = byId("target-status");
const filterSteps = byId("filter-steps").children;
const redrawButton = byId("redraw-ball");
const confirmButton = byId("confirm-ball");
const givenTexts = targetResult.querySelectorAll("[data-given]");
const stackedPanels = window.matchMedia("(width < 77rem)");

let targetNotice = { message: targetStatus.textContent, error: false };
let chosenCell = null;
let cellTable = null;
let drawnKind = null;
let confirmedBall = null;
let targetRevision = 0;
let shownAnswer = null;
let shownTarget = [];

// ==================================================
// 指定落點：查表和挑選
// ==================================================

const ballNumber = (spin, strength) => (spin - 1) * table.sizes[3] + strength - 1;
const kindOf = (kinds, value) => kinds.findIndex(([, , last]) => value <= last);
const speedName = (strength) => SPEEDS[kindOf(SPEEDS, strength)][0];
const spinName = (spin) => SPINS[kindOf(SPINS, spin)][0];

const spinGap = (one, other) =>
  Math.min(Math.abs(one - other), 360 / SPIN_DEGREES - Math.abs(one - other));

function loadCell({ x, y }) {
  const [, , spins, strengths] = table.sizes;
  return loadPart(
    "targets.bin",
    table.targets_sha256,
    TARGET_BYTES * spins * strengths,
    (x - 1) * 5 + y - 1,
  );
}

function readCell(part, { x, y }) {
  const chances = new Float64Array(part.length / TARGET_BYTES);
  const hits = new Uint8Array(chances.length);
  for (let ball = 0; ball < chances.length; ball++) {
    const start = TARGET_BYTES * ball;
    const { valid, along, across } = readAnswer(part, start + 1);
    chances[ball] = (valid ?? 1) * along[x - 1] * across[y - 1];
    hits[ball] = part[start + TARGET_BYTES - 1];
  }
  const cell = { part, chances, hits, total: hits.reduce((sum, count) => sum + count, 0) };
  return { ...cell, kinds: findKinds(cell) };
}

function findKinds({ chances, hits }) {
  const kinds = [];
  SPEEDS.forEach(([, slowest, fastest], speed) =>
    SPINS.forEach(([, first, last], spin) => {
      let total = 0;
      let best = -1;
      for (let turn = first; turn <= last; turn++) {
        for (let ball = ballNumber(turn, slowest); ball <= ballNumber(turn, fastest); ball++) {
          if (!hits[ball]) continue;
          total += hits[ball];
          if (best < 0 || chances[ball] > chances[best]) best = ball;
        }
      }
      if (total) kinds.push({ speed, spin, hits: total, best });
    }));
  return kinds;
}

function drawKind(kinds) {
  const others = kinds.filter(({ speed, spin }) =>
    speed !== drawnKind?.speed || spin !== drawnKind.spin);
  const pool = others.length ? others : kinds;
  return pool[Math.floor(Math.random() * pool.length)];
}

function nearestBall({ chances, hits }, spin, strength) {
  const strengths = table.sizes[3];
  let nearest = -1;
  let shortest = Infinity;
  for (let ball = 0; ball < hits.length; ball++) {
    if (!hits[ball]) continue;
    const turn = spinGap(Math.floor(ball / strengths) + 1, spin);

    const distance =
      ((ball % strengths + 1 - strength) * SPIN_STEP) ** 2 + (turn * SPEED_STEP) ** 2;
    if (distance > shortest || (distance === shortest && chances[ball] <= chances[nearest])) {
      continue;
    }
    nearest = ball;
    shortest = distance;
  }
  return nearest;
}

function pickBall() {
  if (!cellTable?.total) return null;
  if (ballStage.dataset.mode === "random") {
    return { hits: drawnKind.hits, ball: drawnKind.best, nearest: false };
  }
  if (!confirmedBall) return null;
  const { spin, strength } = confirmedBall;
  const chosen = ballNumber(spin, strength);
  const hits = cellTable.hits[chosen];
  return { hits, ball: hits ? chosen : nearestBall(cellTable, spin, strength), nearest: !hits };
}

function readBall({ ball, nearest }) {
  const [, positions, , strengths] = table.sizes;
  const start = TARGET_BYTES * ball;
  const aim = cellTable.part[start];
  const { x, y, valid, along, across } = readAnswer(cellTable.part, start + 1);
  return {
    strength: ball % strengths + 1,
    spin: Math.floor(ball / strengths) + 1,
    angle: Math.floor(aim / positions) + 1,
    position: aim % positions + 1,
    chance: cellTable.chances[ball],
    nearest,
    place: { x, y },
    chances: along.map((front) => across.map((side) => (valid ?? 1) * front * side)),
  };
}

// ==================================================
// 指定落點：畫面
// ==================================================

const targetCourt = createCourt(byId("target-court"), (x, y) => {
  const cell = make("button", "court-cell target-cell");

  Object.assign(cell, { type: "button", disabled: true, tabIndex: x === 1 && y === 1 ? 0 : -1 });
  cell.setAttribute("aria-label", `前後 ${x}、左右 ${y}`);
  cell.setAttribute("aria-pressed", "false");
  return cell;
});

function swapText(element, text) {
  const empty = !element.textContent;
  setText(element, text);
  if (empty && text) reveal(element, { distance: 0 });
}

const strengthSlider = createSlider(ballStage.querySelector(".strength"));

const spinDial = createDial(ballStage.querySelector(".spin"), {
  degrees: SPIN_DEGREES,
  snap: DIAL_SNAP,
});

function renderKnobs() {
  const spin = spinKnob.valueAsNumber;
  const strength = strengthKnob.valueAsNumber;
  setText(byId("strength-number"), String(strength));
  setText(byId("strength-name"), speedName(strength));
  strengthKnob.setAttribute("aria-valuetext", `${strength}，${speedName(strength)}`);
  setText(byId("spin-number"), String(spin));
  setText(byId("spin-name"), spinName(spin));
  spinKnob.setAttribute("aria-valuetext", `${spin}，${spinName(spin)}`);
  renderConfirm();
}

const isConfirmed = () =>
  confirmedBall?.strength === strengthKnob.valueAsNumber &&
  confirmedBall.spin === spinKnob.valueAsNumber;

function renderConfirm() {
  const confirmed = isConfirmed();
  setText(confirmButton, confirmed ? "已確認" : "確認球種");
  confirmButton.classList.toggle("action-button--secondary", confirmed);
  const stale = Boolean(shownAnswer) && !confirmed && ballStage.dataset.mode === "manual";
  targetView.classList.toggle("is-stale", stale);
  const nearest = !stale && shownAnswer?.nearest;
  let note = "";
  if (stale) {
    note = "球種改了，還沒確認";
  } else if (shownAnswer) {
    note = nearest ? "打不到，改給最接近的" : "仰角、左右由電腦配";
  }
  setText(byId("answer-note"), note);

  byId("nearest-strength").hidden =
    !nearest || Math.abs(shownAnswer.strength - confirmedBall.strength) < 2;
  byId("nearest-spin").hidden = !nearest || spinGap(shownAnswer.spin, confirmedBall.spin) < 2;
}

function renderFilter(pick) {
  const all = table?.sizes.reduce((product, size) => product * size);
  const left = [
    all && `約 ${Math.round(all / 10000)} 萬`,
    cellTable?.total,
    pick?.hits,
    pick && 1,
  ];
  left.forEach((count, index) => {
    const reached = count != null;
    filterSteps[index].classList.toggle("is-reached", reached);
    swapText(filterSteps[index].lastElementChild, reached ? formatNumber(count) : "");
  });
  setText(byId("filter-result"), pick?.nearest ? "最接近的" : "最準的");
}

function renderGiven() {
  targetResult.classList.toggle("is-empty", !shownAnswer);
  targetBar.style.scale = `${shownAnswer?.chance ?? 0} 1`;
  if (!shownAnswer) {
    showStatus("target-status", missingPart(), Boolean(targetNotice?.error));
    return;
  }
  const { strength, spin, chance, nearest } = shownAnswer;
  targetAnswer.classList.toggle("is-nearest", nearest);
  const texts = { ...shownAnswer, chance: "約 " + wholePercent(chance) };
  for (const element of givenTexts) {
    const name = element.dataset.given;
    swapText(element, String(texts[name]));
    element.classList.toggle(
      "is-changed",
      nearest && name in confirmedBall && confirmedBall[name] !== shownAnswer[name],
    );
  }
  byId("nearest-strength").style.translate = strengthSlider.at(strength);
  byId("nearest-spin").style.rotate = spinDial.at(spin);
}

function missingPart() {
  if (targetNotice) return targetNotice.message;
  if (!chosenCell) return "先選一格";
  if (cellTable?.total === 0) return "這一格目前打不到";
  return "調好後按「確認球種」";
}

function renderDrawnBall() {
  byId("drawn-ball").classList.toggle("is-drawn", Boolean(shownAnswer));
  swapText(byId("drawn-speed"), shownAnswer ? speedName(shownAnswer.strength) : "隨機");
  swapText(byId("drawn-spin"), shownAnswer ? spinName(shownAnswer.spin) : "隨機");
  redrawButton.disabled = !shownAnswer;
}

function renderTarget(aim) {
  const { mode } = ballStage.dataset;
  targetView.classList.remove("is-waiting");
  if (mode === "random" && cellTable?.total) {
    drawnKind =
      cellTable.kinds.find(({ speed, spin }) =>
        speed === drawnKind?.speed && spin === drawnKind.spin) ??
      drawKind(cellTable.kinds);
  }
  const pick = pickBall();
  shownAnswer = pick && readBall(pick);
  renderFilter(pick);
  renderGiven();
  renderConfirm();
  if (mode === "random") renderDrawnBall();
  let note = "";
  if (shownAnswer) {
    note = "數字是落在那一格的機會";
  } else if (!chosenCell && !targetNotice) {
    note = "點想打的那一格";
  }
  setText(byId("cell-note"), note);
  const now = [cellTable, shownAnswer?.strength, shownAnswer?.spin];
  const changed = now.some((part, index) => part !== shownTarget[index]);
  shownTarget = now;
  if (changed) {
    const look =
      chosenCell &&
      {
        target: chosenCell,
        chances: shownAnswer?.chances,
        place: shownAnswer?.place ?? (cellTable && chosenCell),
      };
    if (look?.place) {
      targetCourt.show(look, aim?.(window.scrollY));
    } else {
      targetCourt.set(look);
    }
  }
  if (aim) glide(targetAnswer, aim);
}

// ==================================================
// 指定落點：捲到看得見
// ==================================================

function aimAnswer(seen) {
  const { top, bottom } = settledBox(targetResult);
  if (bottom <= seen + window.innerHeight - 16) return seen;
  const numbers = settledBox(targetResult.querySelector(".given")).bottom - window.innerHeight + 16;
  return Math.max(
    seen,
    Math.min(scrollToShow(top, bottom), settledBox(targetBoard).top - 8),
    numbers,
  );
}

function aimBetween(first, last, seen) {
  const { scrollPaddingBottom } = getComputedStyle(document.documentElement);
  const lowest =
    settledBox(last).bottom + 12 + (parseFloat(scrollPaddingBottom) || 0) - window.innerHeight;
  const highest = settledBox(first).top - parseFloat(getComputedStyle(first).scrollMarginTop);
  return Math.max(0, Math.min(Math.max(seen, lowest), highest));
}

function aimNext(seen) {
  if (!stackedPanels.matches) return shownAnswer ? aimAnswer(seen) : seen;
  const { mode } = ballStage.dataset;
  return mode === "random" && !chosenCell
    ? aimBetween(targetPanel, targetPanel, seen)
    : aimBetween(ballStage, ballPanes[mode], seen);
}

function aimCell(seen) {
  return stackedPanels.matches && shownAnswer
    ? aimBetween(targetPanel, targetPanel, seen)
    : aimNext(seen);
}

function aimConfirmed(seen) {
  if (!stackedPanels.matches) return aimNext(seen);
  return chosenCell
    ? aimBetween(targetAnswer, targetAnswer, seen)
    : aimBetween(targetPanel, targetPanel, seen);
}

// ==================================================
// 指定落點：選格子
// ==================================================

const cellOf = (button) => targetCourt.cells.find(({ cell }) => cell === button);

async function chooseCell({ x, y }, aim) {
  const revision = ++targetRevision;
  const isLatest = () => revision === targetRevision;
  const again = chosenCell?.x === x && chosenCell.y === y;
  chosenCell = { x, y };
  cellTable = null;
  targetNotice = null;
  if (!again) {
    if (!isConfirmed()) confirmedBall = null;
    for (const item of targetCourt.cells) {
      item.cell.setAttribute("aria-pressed", String(item.x === x && item.y === y));
    }

    targetCourt.set({ target: chosenCell });
  }

  const waiting = setTimeout(() => {
    targetView.classList.add("is-waiting");
    if (!shownAnswer) showStatus("target-status", "載入中…");
  }, 150);
  try {
    const part = await loadCell(chosenCell);
    if (!isLatest()) return;
    cellTable = readCell(part, chosenCell);
  } catch (error) {
    console.error(error);
    if (!isLatest()) return;
    targetNotice = { message: "載入失敗，請確認網路後再點一次", error: true };
  } finally {
    clearTimeout(waiting);
  }
  renderTarget(aim);
}

targetBoard.addEventListener("click", ({ target }) => {
  const chosen = cellOf(target);
  if (!chosen) return;

  const same = chosen.x === chosenCell?.x && chosen.y === chosenCell.y;
  if (!same || !cellTable) chooseCell(chosen, aimCell);
});

for (const type of ["pointerover", "focusin"]) {
  targetBoard.addEventListener(type, ({ target }) => {
    const near = cellOf(target);
    if (near && !target.disabled) loadCell(near).catch(() => {});
  });
}

const arrowSteps = { ArrowUp: [-1, 0], ArrowDown: [1, 0], ArrowLeft: [0, -1], ArrowRight: [0, 1] };

targetBoard.addEventListener("keydown", (event) => {
  const step = arrowSteps[event.key];
  const from = step && cellOf(event.target);
  if (!from) return;
  event.preventDefault();
  targetCourt.cells
    .find(({ x, y }) => x === from.x + step[0] && y === from.y + step[1])
    ?.cell.focus();
});

targetBoard.addEventListener("focusin", ({ target }) => {
  for (const { cell } of targetCourt.cells) cell.tabIndex = cell === target ? 0 : -1;
});

// ==================================================
// 指定落點：選球種
// ==================================================

foldAims.set(ballMode, (details, seen, opening) =>
  opening && stackedPanels.matches
    ? aimBetween(ballStage, ballMode, seen)
    : aimDetails(details, seen, opening));

ballMode.addEventListener("change", ({ target }) => {
  const before = ballPanes[ballStage.dataset.mode];
  ballStage.dataset.mode = target.value;
  setText(byId("ball-mode-name"), target.parentElement.textContent);
  if (stackedPanels.matches) {
    fold(before, false, { aim: aimNext });
    fold(ballPanes[target.value], true, { aim: aimNext });
  }
  renderTarget(aimNext);
});

redrawButton.addEventListener("click", () => {
  if (!cellTable?.total) return;
  drawnKind = drawKind(cellTable.kinds);
  renderTarget(stackedPanels.matches ? undefined : aimNext);
});

confirmButton.addEventListener("click", () => {
  confirmedBall = { strength: strengthKnob.valueAsNumber, spin: spinKnob.valueAsNumber };
  renderTarget(aimConfirmed);
});

for (const knob of [strengthKnob, spinKnob]) knob.addEventListener("input", renderKnobs);
renderKnobs();

// ==================================================
// 指定落點：開始使用
// ==================================================

function enableTargets() {
  targetNotice = null;
  confirmButton.disabled = false;
  for (const { cell } of targetCourt.cells) cell.disabled = false;
  if (chosenCell) {
    chooseCell(chosenCell);
  } else {
    renderTarget();
  }
}

function disableTargets(message, error = false) {
  if (targetNotice?.message === message && !cellTable) return;
  targetRevision++;
  targetNotice = { message, error };
  cellTable = null;
  confirmButton.disabled = true;
  for (const { cell } of targetCourt.cells) cell.disabled = true;
  renderTarget();
}
