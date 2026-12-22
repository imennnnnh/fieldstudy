"use strict";

// 公開網站：不連伺服器，答案都查 site/data/ 裡的表（由 backend/site_table.py 從正式模型算好）。
// 畫面都和系統共用，這裡只負責載入表和成績，並提供 requestPrediction()。

const PARAMETER_NAMES = ["angle", "position", "spin", "strength"];
const NO_PROBABILITY = 255;

let table = null;

async function fetchFile(path, options) {
  const response = await fetch(path, options);
  if (!response.ok) throw new Error("HTTP " + response.status);
  return response;
}

async function loadTable() {
  // 先問有沒有新的表；表本身以模型編號區分，沒換過就用瀏覽器存著的。
  const info = await (await fetchFile("data/predictions.json", { cache: "no-cache" })).json();
  const file = await fetchFile("data/predictions.bin?v=" + info.run_id);
  const unpacked = file.body.pipeThrough(new DecompressionStream("gzip"));
  const bytes = new Uint8Array(await new Response(unpacked).arrayBuffer());
  const count = info.sizes.reduce((product, size) => product * size, 1);
  if (bytes.length !== 6 * count) throw new Error("表的大小不符");
  // 格式見 site_table.py 的 encode()：每列先放全部低位、再放全部高位。
  const read = (row, position) => bytes[2 * row * count + position] + 256 * bytes[(2 * row + 1) * count + position];
  return { ...info, read };
}

// 查一組參數，回傳的內容和系統的 /api/predict 相同；網站不附實測紀錄。
function lookUp(parameters) {
  const position = PARAMETER_NAMES.reduce((index, name, order) => {
    const value = Number(parameters[name]);
    const maximum = table.sizes[order];
    if (!Number.isInteger(value) || value < 1 || value > maximum) throw new Error("請輸入範圍內的整數");
    return index * maximum + value - 1;
  }, 0);
  const [x, y, valid] = [0, 1, 2].map((row) => table.read(row, position));
  const { chances } = table;
  return {
    x: x / 100,
    y: y / 100,
    valid_probability: valid === NO_PROBABILITY ? null : valid / 100,
    // 前後、左右分開算，兩個機率相乘就是落在那一格的機率。
    cell_probabilities: chances && chances.x[x - 100].map((along) => chances.y[y - 100].map((across) => along * across)),
    measured: [],
    reliability: table.accuracy,
  };
}

async function requestPrediction(parameters) {
  return lookUp(parameters);
}

(async () => {
  try {
    table = await loadTable();
    renderReport(table.report);
    showModelState("ready", "已就緒");
    enablePrediction();
    prepareHiddenPage();
  } catch (error) {
    console.error(error);
    showModelState("unavailable", "載入失敗");
    showStatus("prediction-status", "資料載入失敗，請重新整理網頁", true);
  }
})();
