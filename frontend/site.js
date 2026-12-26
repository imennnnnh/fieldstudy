"use strict";

// 公開網站：不連伺服器，答案都查 site/data/ 裡的表（由 backend/site_table.py 從正式模型算好）。
// 畫面都和系統共用，這裡只負責載入成績和答案，並提供 requestPrediction()。

const PARAMETER_NAMES = ["angle", "position", "spin", "strength"];
// 每組參數佔三個位元組，是三個答案合成的一個數字，算法見 site_table.py 的 encode()。
const ANSWER_BYTES = 3;
const AXIS_STEPS = 401;
const NO_PROBABILITY = 101;

let table = null;
const sections = new Map();

async function fetchFile(path, options) {
  const response = await fetch(path, options);
  if (!response.ok) throw new Error("HTTP " + response.status);
  return response;
}

// 整張表超過 4 MB，但同一個仰角、同一個左右位置的答案放在一起，只有 17 KB：用到哪一段才下載哪一段。
async function fetchSection(section) {
  const size = ANSWER_BYTES * table.sizes[2] * table.sizes[3];
  const start = section * size;
  const response = await fetchFile("data/predictions.bin?v=" + table.table_sha256.slice(0, 12), {
    headers: { Range: `bytes=${start}-${start + size - 1}` },
    // 不經過瀏覽器的暫存：同一個檔案的好幾段會在那裡排隊，一段一段來。
    cache: "no-store",
    signal: AbortSignal.timeout?.(20000),
  });
  const bytes = new Uint8Array(await response.arrayBuffer());
  // 206 代表只給這一段；不支援的伺服器會給整份，就自己切。
  const answers = response.status === 206 ? bytes : bytes.subarray(start, start + size);
  if (answers.length !== size) throw new Error("表的大小不符");
  return answers;
}

// 下載過的留著；沒成功的不留，下次才會重抓。
function loadSection(section) {
  if (!sections.has(section)) {
    const answers = fetchSection(section);
    answers.catch(() => sections.delete(section));
    sections.set(section, answers);
  }
  return sections.get(section);
}

// 從 first 到 last 這幾個參數，是所有組合裡的第幾種（從 0 開始）；有一個不在範圍內就是 NaN。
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

// 回傳的內容和系統的 /api/predict 相同；網站不附實測紀錄。
function readAnswer(answers, place) {
  const [high, middle, low] = answers.subarray(ANSWER_BYTES * place);
  const number = high * 65536 + middle * 256 + low;
  // 拆回三個答案。座標從 1.00 格起算，每 0.01 格一種。
  const x = number % AXIS_STEPS;
  const y = Math.floor(number / AXIS_STEPS) % AXIS_STEPS;
  const valid = Math.floor(number / AXIS_STEPS ** 2);
  const { chances } = table;
  return {
    x: (100 + x) / 100,
    y: (100 + y) / 100,
    valid_probability: valid === NO_PROBABILITY ? null : valid / 100,
    // 前後、左右分開算，兩個機率相乘就是落在那一格的機率。
    cell_probabilities: chances && chances.x[x].map((along) => chances.y[y].map((across) => along * across)),
    measured: [],
    reliability: table.accuracy,
  };
}

async function requestPrediction(parameters) {
  const section = combination(parameters, 0, 1);
  const place = combination(parameters, 2, 3);
  if (Number.isNaN(section + place)) throw new Error("請輸入範圍內的整數");
  try {
    return readAnswer(await loadSection(section), place);
  } catch (error) {
    console.error(error);
    throw new Error("答案載入失敗，請確認網路後再按一次");
  }
}

// 填好仰角和左右位置就先下載那一段，按下按鈕時通常已經到了。
function prepareAnswers() {
  if (!table) return;
  const section = combination(Object.fromEntries(new FormData(predictionForm)), 0, 1);
  if (!Number.isNaN(section)) loadSection(section);
}
predictionForm.addEventListener("input", prepareAnswers);

(async () => {
  try {
    table = await (await fetchFile(byId("site-data").href)).json();
    showModelState("ready", "已就緒");
    enablePrediction();
    prepareAnswers();
    // 成績在另一頁，等瀏覽器有空再畫。
    whenIdle(() => {
      renderReport(table.report);
      prepareHiddenPage();
    });
  } catch (error) {
    console.error(error);
    showModelState("unavailable", "載入失敗");
    showStatus("prediction-status", "資料載入失敗，請重新整理網頁", true);
  }
})();
