"use strict";

const PARAMETER_NAMES = ["angle", "position", "spin", "strength"];

function loadSection(section) {
  const [, , spins, strengths] = table.sizes;
  return loadPart("predictions.bin", table.table_sha256, ANSWER_BYTES * spins * strengths, section);
}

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

(async () => {
  try {
    await openTable(byId("site-data").href);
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
