"use strict";

// 查答案表：正式模型對每一種參數組合的答案，先由 backend/site_table.py 算好放在 site/data/，網頁只下載要用的那一段。
// 系統和公開網站共用。「指定落點」兩邊都查表；「落點預測」只有公開網站查表，系統是直接問伺服器。

// 每組參數的答案佔三個位元組，是三個答案合成的一個數字，算法見 site_table.py 的 encode()。
const ANSWER_BYTES = 3;
const AXIS_STEPS = 401;
const NO_PROBABILITY = 101;

// predictions.json 的內容：表的大小和指紋、每種座標落在五格的機率、這個模型的成績。還沒載入時是 null。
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

// 整張表很大，但一次要用的答案都放在一起：用到第幾段（index）才下載那一段。
async function fetchPart(name, fingerprint, size, index) {
  const start = index * size;
  const response = await fetchFile(tableFolder + name + "?v=" + fingerprint.slice(0, 12), {
    headers: { Range: `bytes=${start}-${start + size - 1}` },
    // 不經過瀏覽器的暫存：同一個檔案的好幾段會在那裡排隊，一段一段來。
    cache: "no-store",
    signal: AbortSignal.timeout?.(20000),
  });
  const bytes = new Uint8Array(await response.arrayBuffer());
  // 206 代表只給這一段；不支援的伺服器會給整份，就自己切。
  const part = response.status === 206 ? bytes : bytes.subarray(start, start + size);
  if (part.length !== size) throw new Error("表的大小不符");
  return part;
}

// 下載過的留著；沒成功的不留，下次才會重抓。
function loadPart(name, fingerprint, size, index) {
  const key = name + index;
  if (!tableParts.has(key)) {
    const part = fetchPart(name, fingerprint, size, index);
    part.catch(() => tableParts.delete(key));
    tableParts.set(key, part);
  }
  return tableParts.get(key);
}

// 把 start 開始的三個位元組拆回三個答案。落點另外附上前後、左右各落在五格的機率：兩邊相乘就是落在那一格的機率。
function readAnswer(bytes, start) {
  const number = bytes[start] * 65536 + bytes[start + 1] * 256 + bytes[start + 2];
  // 座標從 1.00 格起算，每 0.01 格一種。
  const x = number % AXIS_STEPS;
  const y = Math.floor(number / AXIS_STEPS) % AXIS_STEPS;
  const valid = Math.floor(number / AXIS_STEPS ** 2);
  return {
    x: (100 + x) / 100,
    y: (100 + y) / 100,
    valid: valid === NO_PROBABILITY ? null : valid / 100,
    along: table.chances?.x[x],
    across: table.chances?.y[y],
  };
}
