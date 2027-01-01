/*
   只有公開網站用：查答案表來預測

   目錄
      1. 讀答案表
      2. 預測落點
      3. 打開網站
*/

"use strict";

// ==================================================
// 讀答案表
// ==================================================

const ANSWER_BYTES = 3;
const AXIS_STEPS = 401;
const NO_PROBABILITY = 101;

const reportAddress = byId("site-data").href;
const sections = new Map();

async function fetchSection(section) {
  const [, , spins, strengths] = table.sizes;
  const size = ANSWER_BYTES * spins * strengths;
  const start = section * size;
  const version = table.table_sha256.slice(0, 12);
  const response = await fetchFile(new URL("predictions.bin?v=" + version, reportAddress), {
    headers: { Range: `bytes=${start}-${start + size - 1}` },
    cache: "no-store",
    signal: AbortSignal.timeout?.(20000),
  });
  const bytes = new Uint8Array(await response.arrayBuffer());

  const part = response.status === 206 ? bytes : bytes.subarray(start, start + size);
  if (part.length !== size) throw new Error("表的大小不符");
  return part;
}

function loadSection(section) {
  if (!sections.has(section)) {
    const loading = fetchSection(section);
    loading.catch(() => sections.delete(section));
    sections.set(section, loading);
  }
  return sections.get(section);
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
// 預測落點
// ==================================================

const PARAMETER_NAMES = ["angle", "position", "spin", "strength"];

function combination(parameters, first, last) {
  let index = 0;
  for (let order = first; order <= last; order++) {
    const value = Number(parameters[PARAMETER_NAMES[order]]);
    const maximum = table.sizes[order];
    const valid = Number.isInteger(value) && value >= 1 && value <= maximum;
    index = valid ? index * maximum + value - 1 : NaN;
  }
  return index;
}

async function requestPrediction(parameters) {
  const section = combination(parameters, 0, 1);
  const place = combination(parameters, 2, 3);
  if (Number.isNaN(section + place)) throw new Error("請輸入範圍內的整數");
  try {
    const { x, y, valid, along, across } = readAnswer(
      await loadSection(section),
      ANSWER_BYTES * place,
    );
    return {
      x,
      y,
      valid_probability: valid,
      cell_probabilities: along.map((front) => across.map((side) => front * side)),
      measured: [],
      reliability: table.accuracy,
    };
  } catch (error) {
    console.error(error);
    throw new Error("答案載入失敗，請確認網路後再按一次");
  }
}

function prepareAnswers() {
  if (!table) return;
  const section = combination(Object.fromEntries(new FormData(predictionForm)), 0, 1);
  if (!Number.isNaN(section)) loadSection(section);
}

predictionForm.addEventListener("input", prepareAnswers);

// ==================================================
// 打開網站
// ==================================================

(async () => {
  try {
    await openTable(reportAddress);
    showModelState("ready", "已就緒");
    enablePrediction();
    enableTargets();
    prepareAnswers();

    whenIdle(() => {
      renderReport(table.report);
      prepareHiddenPage();
    });
  } catch (error) {
    console.error(error);
    showModelState("unavailable", "載入失敗");
    showStatus("prediction-status", "資料載入失敗，請重新整理網頁", true);
    disableTargets("資料載入失敗，請重新整理網頁", true);
  }
})();
