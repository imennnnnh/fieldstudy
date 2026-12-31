"use strict";

// 公開網站：不連伺服器，答案都查 site/data/ 裡的表（見 table.js）。
// 畫面都和系統共用，這裡只負責載入成績和答案，並提供 requestPrediction()。

const PARAMETER_NAMES = ["angle", "position", "spin", "strength"];

// 同一個仰角、同一個左右位置的答案放在一起，一段 17 KB。
function loadSection(section) {
  const [, , spins, strengths] = table.sizes;
  return loadPart("predictions.bin", table.table_sha256, ANSWER_BYTES * spins * strengths, section);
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
async function requestPrediction(parameters) {
  const section = combination(parameters, 0, 1);
  const place = combination(parameters, 2, 3);
  if (Number.isNaN(section + place)) throw new Error("請輸入範圍內的整數");
  try {
    const { x, y, valid, along, across } = readAnswer(await loadSection(section), ANSWER_BYTES * place);
    return {
      x,
      y,
      valid_probability: valid,
      cell_probabilities: along ? along.map((front) => across.map((side) => front * side)) : null,
      measured: [],
      reliability: table.accuracy,
    };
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
    await openTable(byId("site-data").href);
    showModelState("ready", "已就緒");
    enablePrediction();
    enableTargets();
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
    disableTargets("資料載入失敗，請重新整理網頁", true);
  }
})();
