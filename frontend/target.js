"use strict";

// 指定落點：選一格、選一種球，從全部的參數組合裡挑出最容易打中那一格的一組。系統和公開網站共用。
// 每一格的答案都先算好放在表裡（見 site_table.py 的 encode_targets()），點到哪一格才下載那一格的。
// 可以開始用時呼叫 enableTargets()，還不能用時呼叫 disableTargets(原因)。

// 表裡每一種球（一個旋球加一個強度）佔幾個位元組。
const TARGET_BYTES = 5;
// 每一種球速和旋球的名稱、從幾號、到幾號。旋球在圓環上從正上方開始順時針排，每一號差 6 度。
const SPEEDS = [["慢球", 1, 20], ["中速", 21, 40], ["快球", 41, 99]];
const SPINS = [
  ["上旋", 1, 1], ["左側上旋", 2, 15], ["左側旋", 16, 16], ["左側下旋", 17, 30],
  ["下旋", 31, 31], ["右側下旋", 32, 45], ["右側旋", 46, 46], ["右側上旋", 47, 59],
];
const SPIN_DEGREES = 6;
// 手轉圓環時，離正上、正左、正下、正右幾度以內就吸過去。
const DIAL_SNAP = 8;
// 找最接近的球種時怎麼算遠近：差一種球速（強度 20）和差一種旋球（圓環上 45 度）算一樣遠。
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
// 面板是不是上下排（手機、窄視窗）。
const stackedPanels = window.matchMedia("(width < 77rem)");

// 現在給不出答案的原因（還在載入、載入失敗…），一開始寫在網頁裡；沒有問題時是 null。
let targetNotice = { message: targetStatus.textContent, error: false };
// 選好的格子，和那一格的表；表還沒下載好時是 null。
let chosenCell = null;
let cellTable = null;
// 電腦抽到的球種，是 cellTable.kinds 的其中一個。按「再抽一次」才換；換了格子還是同一種，除非那一格打不到。
let drawnKind = null;
// 自己調整時，上一次按「確認球種」的強度和旋球；還沒按過是 null。
let confirmedBall = null;
// 又點了別格就加一：還沒回來的舊資料就不算數。
let targetRevision = 0;
// 畫面上的答案：四個參數、命中機會，和是不是改給最接近的；還給不出來就是 null。
let shownAnswer = null;
// 球桌上畫的是哪一張表、哪一種球：沒有變就不必再落一次球。
let shownTarget = [];

// ---- 查表和挑選 ----

const ballNumber = (spin, strength) => (spin - 1) * table.sizes[3] + strength - 1;
const kindOf = (kinds, value) => kinds.findIndex(([, , last]) => value <= last);
const speedName = (strength) => SPEEDS[kindOf(SPEEDS, strength)][0];
const spinName = (spin) => SPINS[kindOf(SPINS, spin)][0];
// 圓環上兩個旋球差幾號，走比較近的那一邊。
const spinGap = (one, other) => Math.min(Math.abs(one - other), 360 / SPIN_DEGREES - Math.abs(one - other));

function loadCell({ x, y }) {
  const [, , spins, strengths] = table.sizes;
  return loadPart("targets.bin", table.targets_sha256, TARGET_BYTES * spins * strengths, (x - 1) * 5 + y - 1);
}

// 一格的表拆成：每一種球最高的命中機會（是有效球、又落在這一格），和有幾種仰角、左右位置打得中。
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

// 球速和旋球的每一種搭配：有幾組參數打得中、最準的是哪一種球。打不中的不列進來。
function findKinds({ chances, hits }) {
  const kinds = [];
  SPEEDS.forEach(([, slowest, fastest], speed) => SPINS.forEach(([, first, last], spin) => {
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

// 電腦隨機：打得中這一格的搭配，每一種機會都一樣；不會連續抽到同一種。
function drawKind(kinds) {
  const others = kinds.filter(({ speed, spin }) => speed !== drawnKind?.speed || spin !== drawnKind.spin);
  const pool = others.length ? others : kinds;
  return pool[Math.floor(Math.random() * pool.length)];
}

// 自己調的球種打不中這一格時，改找打得中的裡面最接近的；一樣近就選比較準的。
function nearestBall({ chances, hits }, spin, strength) {
  const strengths = table.sizes[3];
  let nearest = -1;
  let shortest = Infinity;
  for (let ball = 0; ball < hits.length; ball++) {
    if (!hits[ball]) continue;
    const turn = spinGap(Math.floor(ball / strengths) + 1, spin);
    // 等於 (強度差 ÷ SPEED_STEP)² ＋ (旋球差 ÷ SPIN_STEP)²，只是不用除的：除出來的小數不精確，一樣遠的會比成不一樣。
    const distance = ((ball % strengths + 1 - strength) * SPIN_STEP) ** 2 + (turn * SPEED_STEP) ** 2;
    if (distance > shortest || (distance === shortest && chances[ball] <= chances[nearest])) continue;
    nearest = ball;
    shortest = distance;
  }
  return nearest;
}

// 照現在的格子和球種，要給哪一種球：hits 是符合的有幾組，nearest 是不是改給最接近的。還沒選好就是 null。
function pickBall() {
  if (!cellTable?.total) return null;
  if (ballStage.dataset.mode === "random") return { hits: drawnKind.hits, ball: drawnKind.best, nearest: false };
  if (!confirmedBall) return null;
  const { spin, strength } = confirmedBall;
  const chosen = ballNumber(spin, strength);
  const hits = cellTable.hits[chosen];
  return { hits, ball: hits ? chosen : nearestBall(cellTable, spin, strength), nearest: !hits };
}

// 那一組的四個參數，和球會落在哪裡。每一格的機率都乘上有效球機率，選好的那一格就等於命中機會。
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

// ---- 畫面 ----

const targetCourt = createCourt(byId("target-court"), (x, y) => {
  const cell = make("button", "court-cell target-cell");
  // 整張球桌只佔一個 Tab 位置，裡面用方向鍵走。
  Object.assign(cell, { type: "button", disabled: true, tabIndex: x === 1 && y === 1 ? 0 : -1 });
  cell.setAttribute("aria-label", `前後 ${x}、左右 ${y}`);
  cell.setAttribute("aria-pressed", "false");
  return cell;
});

// 換掉一段字：本來空著的淡入，本來就有字的直接換，連按「再抽一次」時才不會一直閃。
function swapText(element, text) {
  const empty = !element.textContent;
  setText(element, text);
  if (empty && text) reveal(element, { distance: 0 });
}

// 滑桿和圓環怎麼動寫在 knob.js；這裡只管選了幾號、那是什麼球。
const strengthSlider = createSlider(ballStage.querySelector(".strength"));
const spinDial = createDial(ballStage.querySelector(".spin"), { degrees: SPIN_DEGREES, snap: DIAL_SNAP });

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

// 滑桿和圓環現在的樣子，是不是上一次確認的那一種球。
const isConfirmed = () =>
  confirmedBall?.strength === strengthKnob.valueAsNumber && confirmedBall.spin === spinKnob.valueAsNumber;

// 確認鍵，和答案是不是現在這一種球的。確認過之後又調了滑桿：先把舊的答案退淡，等再按一次確認才換。
function renderConfirm() {
  const confirmed = isConfirmed();
  setText(confirmButton, confirmed ? "已確認" : "確認球種");
  confirmButton.classList.toggle("action-button--secondary", confirmed);
  const stale = Boolean(shownAnswer) && !confirmed && ballStage.dataset.mode === "manual";
  targetView.classList.toggle("is-stale", stale);
  const nearest = !stale && shownAnswer?.nearest;
  setText(byId("answer-note"), !shownAnswer ? "" : stale ? "球種改了，還沒確認" : nearest ? "打不到，改給最接近的" : "仰角、左右由電腦配");
  // 改給最接近的那一種球時，在滑桿和圓環上標出它在哪裡；只差一號會躲在球的後面，就不標。
  byId("nearest-strength").hidden = !nearest || Math.abs(shownAnswer.strength - confirmedBall.strength) < 2;
  byId("nearest-spin").hidden = !nearest || spinGap(shownAnswer.spin, confirmedBall.spin) < 2;
}

// 從全部組合一路篩到剩下一組；還沒選到的那幾關先空著。
function renderFilter(pick) {
  const all = table?.sizes.reduce((product, size) => product * size);
  const left = [all && `約 ${Math.round(all / 10000)} 萬`, cellTable?.total, pick?.hits, pick && 1];
  left.forEach((count, index) => {
    const reached = count != null;
    filterSteps[index].classList.toggle("is-reached", reached);
    swapText(filterSteps[index].lastElementChild, reached ? formatNumber(count) : "");
  });
  setText(byId("filter-result"), pick?.nearest ? "最接近的" : "最準的");
}

// 四個參數和命中機會。還沒有答案時只寫還缺什麼；改給最接近的那一種球時，被改掉的數字換顏色。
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
    element.classList.toggle("is-changed", nearest && name in confirmedBall && confirmedBall[name] !== shownAnswer[name]);
  }
  byId("nearest-strength").style.translate = strengthSlider.at(strength);
  byId("nearest-spin").style.rotate = spinDial.at(spin);
}

// 還給不出答案的原因。
function missingPart() {
  if (targetNotice) return targetNotice.message;
  if (!chosenCell) return "先選一格";
  if (cellTable?.total === 0) return "這一格目前打不到";
  return "調好後按「確認球種」";
}

// 電腦這次給的是什麼球。
function renderDrawnBall() {
  byId("drawn-ball").classList.toggle("is-drawn", Boolean(shownAnswer));
  swapText(byId("drawn-speed"), shownAnswer ? speedName(shownAnswer.strength) : "隨機");
  swapText(byId("drawn-spin"), shownAnswer ? spinName(shownAnswer.spin) : "隨機");
  redrawButton.disabled = !shownAnswer;
}

// 整個換成現在的格子和球種，球落到桌上。aim 算出畫面要捲到哪裡，不給就不捲。
function renderTarget(aim) {
  const { mode } = ballStage.dataset;
  targetView.classList.remove("is-waiting");
  if (mode === "random" && cellTable?.total) {
    drawnKind = cellTable.kinds.find(({ speed, spin }) => speed === drawnKind?.speed && spin === drawnKind.spin) ?? drawKind(cellTable.kinds);
  }
  const pick = pickBall();
  shownAnswer = pick && readBall(pick);
  renderFilter(pick);
  renderGiven();
  renderConfirm();
  if (mode === "random") renderDrawnBall();
  setText(byId("cell-note"), shownAnswer ? "數字是落在那一格的機會" : chosenCell || targetNotice ? "" : "點想打的那一格");
  const now = [cellTable, shownAnswer?.strength, shownAnswer?.spin];
  const changed = now.some((part, index) => part !== shownTarget[index]);
  shownTarget = now;
  if (changed) {
    // 有答案之前，球先停在選好的那一格中間。
    const look = chosenCell && { target: chosenCell, chances: shownAnswer?.chances, place: shownAnswer?.place ?? (cellTable && chosenCell) };
    if (look?.place) targetCourt.show(look, aim?.(window.scrollY));
    else targetCourt.set(look);
  }
  if (aim) glide(targetAnswer, aim);
}

// ---- 捲到看得見 ----

// 左右排：看得到四個數字，但不把球桌的格子捲出畫面；本來就看得到的話，畫面一點都不動。
function aimAnswer(seen) {
  const { top, bottom } = settledBox(targetResult);
  if (bottom <= seen + window.innerHeight - 16) return seen;
  const numbers = settledBox(targetResult.querySelector(".given")).bottom - window.innerHeight + 16;
  return Math.max(seen, Math.min(scrollToShow(top, bottom), settledBox(targetBoard).top - 8), numbers);
}

// 上下排：從 first 到 last 都露在上面的標題和底下的選單之間；已經看得到就不動，放不下就先顧上緣。
function aimBetween(first, last, seen) {
  const { scrollPaddingBottom } = getComputedStyle(document.documentElement);
  const lowest = settledBox(last).bottom + 12 + (parseFloat(scrollPaddingBottom) || 0) - window.innerHeight;
  const highest = settledBox(first).top - parseFloat(getComputedStyle(first).scrollMarginTop);
  return Math.max(0, Math.min(Math.max(seen, lowest), highest));
}

// 下一步要按的地方：電腦隨機要先有格子，其他時候都是球種這一塊（再抽一次，或是調滑桿、按確認）。
function aimNext(seen) {
  if (!stackedPanels.matches) return shownAnswer ? aimAnswer(seen) : seen;
  const { mode } = ballStage.dataset;
  return mode === "random" && !chosenCell ? aimBetween(targetPanel, targetPanel, seen) : aimBetween(ballStage, ballPanes[mode], seen);
}

// 剛點了格子：有答案就把球桌留在畫面裡，看得到球落下；還沒有就捲到下一步。
function aimCell(seen) {
  return stackedPanels.matches && shownAnswer ? aimBetween(targetPanel, targetPanel, seen) : aimNext(seen);
}

// 按了確認：看得到整塊答案，滑桿也盡量留在畫面裡，方便再調。還沒選格子就回到球桌。
function aimConfirmed(seen) {
  if (!stackedPanels.matches) return aimNext(seen);
  return chosenCell ? aimBetween(targetAnswer, targetAnswer, seen) : aimBetween(targetPanel, targetPanel, seen);
}

// ---- 選格子 ----

const cellOf = (button) => targetCourt.cells.find(({ cell }) => cell === button);

async function chooseCell({ x, y }, aim) {
  const revision = ++targetRevision;
  const isLatest = () => revision === targetRevision;
  const again = chosenCell?.x === x && chosenCell.y === y;
  chosenCell = { x, y };
  cellTable = null;
  targetNotice = null;
  if (!again) {
    // 滑桿動過還沒確認的，換了格子就等確認；確認過的，新的格子馬上有答案。
    if (!isConfirmed()) confirmedBall = null;
    for (const item of targetCourt.cells) item.cell.setAttribute("aria-pressed", String(item.x === x && item.y === y));
    // 那一格馬上變白，不等答案。
    targetCourt.set({ target: chosenCell });
  }
  // 通常一瞬間就好；超過 0.15 秒，原本的數字才先退淡，畫面才不會閃一下。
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
  // 同一格再點一次，答案不變；上次沒載入成功的才重來。
  const same = chosen.x === chosenCell?.x && chosen.y === chosenCell.y;
  if (!same || !cellTable) chooseCell(chosen, aimCell);
});

// 滑鼠移過、手指碰到、鍵盤走到哪一格，就先下載那一格的答案，真的選了通常已經到了。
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
  targetCourt.cells.find(({ x, y }) => x === from.x + step[0] && y === from.y + step[1])?.cell.focus();
});
targetBoard.addEventListener("focusin", ({ target }) => {
  for (const { cell } of targetCourt.cells) cell.tabIndex = cell === target ? 0 : -1;
});

// ---- 選球種：二選一 ----

// 選了哪一種，下面才出現那一種的內容；兩種各記各的，換來換去都還在。
// 上下排時沒選到的那一種不佔位置，和「實測結果」一樣用滑的展開、收起；左右排時兩種疊在一起，淡出淡入（見 styles.css）。
// 點開時選項要整個看得到。
foldAims.set(ballMode, (details, seen, opening) =>
  opening && stackedPanels.matches ? aimBetween(ballStage, ballMode, seen) : aimDetails(details, seen, opening));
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

// ---- 電腦隨機 ----

// 格子不變，換一種球。上下排時畫面不動，手指不用移開就能一直抽。
redrawButton.addEventListener("click", () => {
  if (!cellTable?.total) return;
  drawnKind = drawKind(cellTable.kinds);
  renderTarget(stackedPanels.matches ? undefined : aimNext);
});

// ---- 自己調整 ----

// 拖動時只有滑桿和圓環自己的數字跟著變；按了確認，才去找那一種球的參數。
confirmButton.addEventListener("click", () => {
  confirmedBall = { strength: strengthKnob.valueAsNumber, spin: spinKnob.valueAsNumber };
  renderTarget(aimConfirmed);
});

for (const knob of [strengthKnob, spinKnob]) knob.addEventListener("input", renderKnobs);
renderKnobs();

// ---- 開始使用 ----

// 換了新的答案表也會再呼叫一次：選好的格子照新的重來，畫面不動。
function enableTargets() {
  if (!table.chances || !table.targets_sha256) {
    disableTargets("重新訓練一次，才有答案可以查");
    return;
  }
  targetNotice = null;
  confirmButton.disabled = false;
  for (const { cell } of targetCourt.cells) cell.disabled = false;
  if (chosenCell) chooseCell(chosenCell);
  else renderTarget();
}

// 暫時給不出答案。選好的格子和球種都留著，等一下照新的答案重來。
function disableTargets(message, error = false) {
  if (targetNotice?.message === message && !cellTable) return;
  targetRevision++;
  targetNotice = { message, error };
  cellTable = null;
  confirmButton.disabled = true;
  for (const { cell } of targetCourt.cells) cell.disabled = true;
  renderTarget();
}
