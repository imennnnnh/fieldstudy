"use strict";

// 全站的動畫：淡入、彈簧、展開與收合、滑鼠滾輪，以及跟不上的裝置怎麼辦。系統和公開網站共用。
// 動的時候只改位移、縮放和透明度，而且整段先算好交給瀏覽器的合成器播放：不必每一格重新排版、重畫，
// 所以處理器再慢、程式正忙，畫面也照樣順。

const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
// 時間和曲線寫在 styles.css；這裡的數字只在樣式還沒載入時頂替。
const motionTokens = {
  effects: ["--motion-effects-default", "--motion-ease-effects", 200, "cubic-bezier(0.34, 0.8, 0.34, 1)"],
  spatial: ["--motion-spatial-fast", "--motion-ease-spatial", 350, "cubic-bezier(0.27, 1.06, 0.18, 1)"],
};

// 只讀一次：在改畫面的途中問樣式，瀏覽器就得當場把整頁的樣式算完。
const readTokens = new Map();

function motionToken(name) {
  if (readTokens.has(name)) return readTokens.get(name);
  const [durationName, easingName, fallbackDuration, fallbackEasing] = motionTokens[name];
  const styles = getComputedStyle(document.documentElement);
  const duration = parseFloat(styles.getPropertyValue(durationName));
  const easing = styles.getPropertyValue(easingName).trim();
  if (!(duration >= 0) || !easing) return { duration: fallbackDuration, easing: fallbackEasing };
  readTokens.set(name, { duration, easing });
  return readTokens.get(name);
}

const runningAnimations = new Set();

function canAnimate(element) {
  return !reduceMotion.matches && !document.hidden && !element.closest("[hidden]") &&
    typeof element.animate === "function";
}

// 動畫只是裝飾：瀏覽器不接受就略過，頁面照常使用。
function animate(element, keyframes, tokenName, options) {
  let animation;
  try {
    animation = element.animate(keyframes, { ...motionToken(tokenName), ...options });
  } catch (error) {
    console.warn("略過動畫：", error);
    return null;
  }
  runningAnimations.add(animation);
  const forget = () => runningAnimations.delete(animation);
  animation.addEventListener("finish", forget);
  animation.addEventListener("cancel", forget);
  return animation;
}

function stopAnimations(element) {
  for (const animation of runningAnimations) {
    if (animation.effect.target === element) animation.cancel();
  }
}

function reveal(element, { distance = 8, from = 0 } = {}) {
  if (!canAnimate(element)) return;
  stopAnimations(element);
  animate(element, { opacity: [from, 1] }, "effects");
  if (distance) animate(element, { translate: [`0 ${distance}px`, "0 0"] }, "spatial");
}

// 版面已經換好，從原本的位置滑過去。
function slideFrom(element, distance) {
  if (Math.abs(distance) >= 1 && canAnimate(element)) animate(element, { translate: [`0 ${distance}px`, "0 0"] }, "spatial");
}

// ---- 彈簧 ----

// 照 Apple 的做法，用兩個數字描述動作：response 是大約花幾秒，damping 是阻尼（1 剛好停住，不回彈）。
// 途中換目標時，從當下的位置和速度接著走，所以不會頓一下。rest 是離目標多近就算到了。
function createSpring(value, response, damping, rest) {
  return { value, velocity: 0, target: value, omega: 2 * Math.PI / response, damping, rest };
}

// 過了幾秒走到哪裡、速度多快；直接用公式算，不必一格一格累加。
function springAt({ value, velocity, target, omega, damping }, seconds) {
  const offset = value - target;
  const decay = omega * damping;
  const fall = Math.exp(-decay * seconds);
  if (damping >= 1) {
    const slope = velocity + omega * offset;
    const now = (offset + slope * seconds) * fall;
    return { value: target + now, velocity: slope * fall - omega * now };
  }
  const swing = omega * Math.sqrt(1 - damping * damping);
  const side = (velocity + decay * offset) / swing;
  const cos = Math.cos(swing * seconds);
  const sin = Math.sin(swing * seconds);
  return {
    value: target + fall * (offset * cos + side * sin),
    velocity: fall * ((side * swing - decay * offset) * cos - (offset * swing + decay * side) * sin),
  };
}

function springResting({ target, rest }, { value, velocity }) {
  return Math.abs(value - target) < rest && Math.abs(velocity) < rest * 20;
}

const springValues = (springs, seconds) => Object.fromEntries(
  Object.entries(springs).map(([name, spring]) => [name, springAt(spring, seconds).value]));

function advanceSprings(springs, seconds) {
  for (const spring of Object.values(springs)) Object.assign(spring, springAt(spring, seconds));
}

function restSprings(springs) {
  for (const spring of Object.values(springs)) Object.assign(spring, { value: spring.target, velocity: 0 });
}

// 挑出少不了的影格：其餘的都落在前後兩格的連線上。彈簧快停的那一段幾乎都能省，
// 慢的手機在放手的那一刻就少做很多事。tolerance 是每個數字差多少還看不出來。
function keyFrames(frames, tolerance) {
  const names = Object.keys(tolerance);
  const fits = (from, to) => {
    for (let index = from + 1; index < to; index += 1) {
      const share = (index - from) / (to - from);
      for (const name of names) {
        const line = frames[from][name] + (frames[to][name] - frames[from][name]) * share;
        if (Math.abs(frames[index][name] - line) > tolerance[name]) return false;
      }
    }
    return true;
  };
  const kept = [0];
  for (let to = 2; to < frames.length; to += 1) if (!fits(kept.at(-1), to)) kept.push(to - 1);
  kept.push(frames.length - 1);
  return kept;
}

// 把彈簧接下來的整段動作算好，交給合成器播放。draw 把彈簧的數字換成 elements 各自的樣子。
// startTime 是剛被打斷的時刻：從那一刻接著播，才不會停住一兩格。已經到了、或瀏覽器不接受就回傳 null。
function playSprings(springs, tolerance, elements, draw, startTime = null) {
  const every = [];
  const list = Object.values(springs);
  for (let frame = 0; frame < 90; frame += 1) {
    const seconds = frame / 60;
    if (list.every((spring) => springResting(spring, springAt(spring, seconds)))) break;
    every.push(springValues(springs, seconds));
  }
  if (!every.length) return null;
  every.push(Object.fromEntries(Object.entries(springs).map(([name, { target }]) => [name, target])));
  const last = every.length - 1;
  const kept = keyFrames(every, tolerance);
  const looks = kept.map((frame) => draw(every[frame]));
  // 底下先放好最後的樣子，動畫播完才不會跳一下。
  elements.forEach((element, index) => Object.assign(element.style, looks.at(-1)[index]));
  watchFrames(last * 1000 / 60);
  try {
    return elements.map((element, index) => {
      const keyframes = looks.map((look, frame) => ({ ...look[index], offset: kept[frame] / last }));
      const animation = element.animate(keyframes, { duration: last * 1000 / 60 });
      if (startTime !== null) animation.startTime = startTime;
      return animation;
    });
  } catch (error) {
    console.warn("略過動畫：", error);
    return null;
  }
}

// 停下正在播的動作，彈簧留在那一刻的位置和速度。回傳那是什麼時刻。
function catchSprings(springs, playing) {
  // 裝置剛卡過一下時，這一格記的還是卡住之前的時刻，但畫面上的動作一直在走，所以最多只能差 30 毫秒。
  const now = Math.max(document.timeline.currentTime, performance.now() - 30);
  advanceSprings(springs, Math.max(now - (playing[0].startTime ?? now), 0) / 1000);
  for (const animation of playing) animation.cancel();
  return now;
}

// ---- 展開與收合 ----

// 報表的「查看完整…」、「實測結果」和預測結果變高，全站都用這一套。
// 版面一次就排成打開的樣子，接著只移動畫好的圖層：外框的下緣和下面的東西一起往下滑，內容就從上到下露出來。
// 收合是倒著走，滑完才真的收起來。途中再按一次，會從當下的位置折返。
const foldResponse = 0.37;
const foldDamping = 0.9;
// 滑到畫面外這麼遠就不必再滑；也用來涵蓋外框的陰影。單位 px。
const foldMargin = 40;
// 看得到邊框、會跟著變高的框。
const foldFrames = ".panel, .report-block, #prediction-result";

// 正在開合的每一段：元素 → { node, opening, close, beside 並排而一起變高的框, wasOpen 原本看起來是開著的,
// space 這一段多高, hidden 還有多少沒露出來 }
const folds = new Map();
// scroll 是畫面捲動還差多少；aim 算出滑完後要捲到哪裡；dressed 是動到的元素；covers 是蓋子；waiting 是滑完才要做的事。
const folding = {
  page: null, aim: null, frame: 0, playing: null, scroll: createSpring(0, foldResponse, foldDamping, 0.25), dressed: [], covers: [], waiting: [],
};

const boxOf = (element) => element.getBoundingClientRect();
const toPixel = (value) => Math.round(value * window.devicePixelRatio) / window.devicePixelRatio;
const isBelow = (element, { node }) => boxOf(element).top > boxOf(node).bottom - 1;

// 名字是第幾段；剛加進來、還沒量好的先不算。
function foldSprings() {
  const moving = [...folds.values()].map(({ hidden }, index) => ["fold" + index, hidden]).filter(([, hidden]) => hidden);
  return { scroll: folding.scroll, ...Object.fromEntries(moving) };
}

// 拿掉動畫、蓋子和暫時的位移，回到真正的版面。
function undressFolds() {
  for (const cover of folding.covers) cover.remove();
  for (const element of folding.dressed) {
    for (const name of element.matches(".workspace") ? ["translate"] : ["transform", "opacity"]) element.style.removeProperty(name);
  }
  Object.assign(folding, { dressed: [], covers: [] });
}

// 全部滑完（或中途換頁、視窗變寬變窄）：版面換成最後的樣子。
function finishFolds() {
  if (!folding.page) return;
  cancelAnimationFrame(folding.frame);
  for (const animation of folding.playing ?? []) animation.cancel();
  undressFolds();
  for (const { node, opening, close } of folds.values()) {
    node.classList.remove("is-closing");
    if (opening) continue;
    close();
    node.style.removeProperty("padding-block-end");
  }
  folds.clear();
  // 先排好版才放開：不然瀏覽器會以為內容被推走，自己再捲一次。
  void folding.page.offsetHeight;
  folding.page.classList.remove("is-folding");
  Object.assign(folding.scroll, { value: 0, velocity: 0 });
  Object.assign(folding, { page: null, aim: null, frame: 0, playing: null });
  for (const work of folding.waiting.splice(0)) work();
}

// 等版面停好才做；沒有東西在滑就馬上做。這一刻才剛要開始滑的也算。
function whenSettled(work) {
  requestAnimationFrame(() => {
    if (folding.page) folding.waiting.push(work);
    else work();
  });
}
onWidthChange(() => {
  finishFolds();
  for (const frame of document.querySelectorAll('[style*="--rim-end"]')) frame.style.removeProperty("--rim-end");
});

// 一次只有一頁在開合：換到另一頁又開了別的，前一頁還沒滑完的就直接收尾。
function foldOn(page) {
  if (folding.page !== page) finishFolds();
  folding.page = page;
}

// 打開或收起一段。打開時，呼叫前版面就要排成打開的樣子；收起來則由 close 在滑完之後才真的收。
// aim(現在看到的捲動位置, 是否要打開) 回傳滑完後要捲到哪裡。space 是多出來的高度，不給就自己量。
function fold(node, opening, { aim = (seen) => seen, close = () => {}, beside = [], space } = {}) {
  const page = node.closest(".workspace");
  if (!canAnimate(node)) {
    finishFolds();
    if (!opening) close();
    if (isStaying(page)) window.scrollTo(0, aim(window.scrollY, opening));
    return;
  }
  foldOn(page);
  folding.aim = (seen) => isStaying(page) ? aim(seen, opening) : seen;
  node.classList.toggle("is-closing", !opening);
  folds.set(node, { node, hidden: null, wasOpen: !opening, ...folds.get(node), opening, close, beside, fixedSpace: space });
  // 同一格裡可能有好幾段要動（例如選好「有效球」：選項收起、座標欄打開），等這一格的都到齊再一起算。
  folding.frame ||= requestAnimationFrame(playFolds);
}

// 只捲動畫面，不開合任何東西。
function glide(node, aim) {
  const page = node.closest(".workspace");
  if (!isStaying(page)) return;
  if (!canAnimate(node)) {
    window.scrollTo(0, aim(window.scrollY));
    return;
  }
  foldOn(page);
  folding.aim = aim;
  folding.frame ||= requestAnimationFrame(playFolds);
}

// 全部滑完之後，元素在整頁的哪裡：上面要收起來的高度先扣掉。
function settledBox(element) {
  const { top, bottom } = boxOf(element);
  const gone = [...folds.values()].reduce((sum, item) =>
    sum + (!item.opening && isBelow(element, item) ? item.space : 0), 0);
  return { top: top + window.scrollY - gone, bottom: bottom + window.scrollY - gone };
}

// 這一段多高。湊成整數個螢幕像素（最多補 1px 留白）：打開前後，下面的字才會落在一樣的位置，不會在最後一刻抖一下。
function measureFold(node) {
  const closed = node.matches("details") ? boxOf(node.firstElementChild).height : 0;
  const space = boxOf(node).height - closed;
  const whole = Math.ceil(space * window.devicePixelRatio - 0.1) / window.devicePixelRatio;
  if (whole > space) node.style.paddingBlockEnd = (parseFloat(node.style.paddingBlockEnd) || 0) + whole - space + "px";
  return whole;
}

function playFolds() {
  const { page, scroll } = folding;
  folding.frame = 0;
  const startTime = folding.playing && catchSprings(foldSprings(), folding.playing);
  folding.playing = null;
  undressFolds();
  page.classList.add("is-folding");
  const items = [...folds.values()];
  for (const item of items) item.space = item.fixedSpace ?? measureFold(item.node);

  // 真正的捲動位置一次到定位，再把整頁推回原來看到的地方，和開合一起滑過去。
  // 途中使用者自己捲也沒關係：捲動照常，兩個動作會加在一起。
  const seen = window.scrollY - scroll.value;
  const gone = items.reduce((sum, { opening, space }) => sum + (opening ? 0 : space), 0);
  const end = document.documentElement.scrollHeight - gone - window.innerHeight;
  window.scrollTo(0, Math.max(Math.min(folding.aim(seen), end), 0));
  scroll.value = window.scrollY - seen;

  // 每一段從哪裡滑到哪裡。內容比畫面長時，下面的東西一離開畫面就算到了，才不會一下子衝過去。
  const above = (element) => items.filter((item) => item.node !== element && isBelow(element, item));
  const outside = (edge) => Math.max(0, edge - window.innerHeight - foldMargin);
  for (const item of items) {
    const { node, opening, wasOpen, space } = item;
    const edge = boxOf(node).bottom;
    const others = above(node);
    const shown = Math.min(space, outside(edge - others.reduce((sum, { opening: stays, space: all }) => sum + (stays ? 0 : all), 0)));
    if (!item.hidden) {
      const now = outside(edge + scroll.value - others.reduce((sum, { hidden }) => sum + (hidden?.value ?? 0), 0));
      item.hidden = createSpring(wasOpen ? Math.min(space, now) : space, foldResponse, foldDamping, 0.25);
      item.range = Math.max(space - (opening ? shown : item.hidden.value), 1);
    }
    item.hidden.target = opening ? shown : space;
  }
  const springs = foldSprings();
  // 從整數個像素的地方開始滑：瀏覽器照開始時的位置把字畫好，停下來才會一樣清楚。
  for (const spring of Object.values(springs)) spring.value = toPixel(spring.value);

  // 誰要跟著動：每一層裡排在後面、位置在下面的東西，以及包住這一段的每一個外框的下緣。
  const moves = new Map();
  const frames = new Map();
  const bare = [];
  const add = (map, key, item) => map.set(key, [...(map.get(key) ?? []), item]);
  for (const item of items) {
    let framed = false;
    for (let at = item.node; at !== page; at = at.parentElement) {
      if (at.matches(foldFrames)) {
        framed = true;
        add(frames, at, item);
      }
      for (let next = at.nextElementSibling; next; next = next.nextElementSibling) {
        if (!next.offsetHeight || !isBelow(next, item)) continue;
        add(moves, next, item);
        if (!framed && !bare.includes(item)) bare.push(item);
      }
    }
    for (const frame of item.beside) add(frames, frame, item);
  }

  // 蓋子要先量好位置才放進頁面，免得邊放邊量。
  const covers = [];
  const rims = [];
  const outer = (element) => {
    const room = element.parentElement.closest(".panel, .workspace");
    const { left, top } = boxOf(room);
    return { left: left + room.clientLeft, top: top + room.clientTop };
  };
  const total = (list) => list.reduce((sum, { space }) => sum + space, 0);
  // 沒有外框隔開時，用一片同底色的遮住還沒露出來的內容。
  for (const item of bare) {
    const box = boxOf(item.node);
    const list = [...(moves.get(item.node) ?? []), item];
    covers.push({ after: item.node, list, origin: outer(item.node), left: box.left - 2, width: box.width + 4, top: box.bottom + 1, strip: 0, height: item.space });
  }
  for (const [frame, inside] of frames) {
    const box = boxOf(frame);
    const { paddingBottom, backgroundColor } = getComputedStyle(frame);
    // 少蓋 1px，才不會切到框裡最後一條線。
    const strip = parseFloat(paddingBottom) + frame.clientTop - 1;
    const spread = frame.matches(".panel") ? 14 : 2;
    const height = box.height - total(inside);
    // 兩側的亮邊停在收起來時的樣子（見 styles.css 的 --rim-end），開合前後才不會變色。
    if (!frame.style.getPropertyValue("--rim-end")) rims.push([frame, height + "px"]);
    covers.push({
      after: frame, list: [...(moves.get(frame) ?? []), ...inside], origin: outer(frame), left: box.left - spread, width: box.width + 2 * spread,
      top: box.bottom - strip, strip, height: strip + total(inside) + foldMargin,
      look: { frame, className: frame.classList[0], left: spread, width: box.width, height, backgroundColor },
    });
  }

  // 開始和結束都在畫面下面的就不用動。
  const dressed = [];
  const lift = (list, name) => list.reduce((sum, { hidden }) => sum + hidden[name], 0);
  const seenAt = (top, list) => Math.min(top + scroll.value - lift(list, "value"), top - lift(list, "target"));
  const dress = (element, look) => dressed.push({ element, ...look });
  for (const [element, list] of moves) {
    const { top } = boxOf(element);
    if (seenAt(top, above(element)) < window.innerHeight + foldMargin) dress(element, { list });
  }
  for (const { node } of items) {
    if (!node.matches("details, fieldset")) continue;
    const content = node.matches("details") ? node.lastElementChild : node;
    const existing = dressed.find(({ element }) => element === content);
    if (existing) existing.fade = folds.get(node);
    else dress(content, { fade: folds.get(node) });
  }
  for (const [frame, end] of rims) frame.style.setProperty("--rim-end", end);
  for (const { after, list, origin, left, width, top, strip, height, look } of covers) {
    const travel = total(list);
    const curtain = make("div");
    const cover = make("div", "fold-cover", curtain);
    cover.setAttribute("aria-hidden", "true");
    Object.assign(cover.style, {
      left: left - origin.left + "px", top: top - origin.top - travel + "px", width: width + "px", height: travel + height + "px",
    });
    Object.assign(curtain.style, { top: travel + "px", height: height + "px" });
    if (look) {
      const rim = make("div", look.className);
      Object.assign(rim.style, {
        left: look.left + "px", top: strip - look.height + "px", width: look.width + "px", height: look.height + "px",
        backgroundColor: look.backgroundColor,
      });
      rim.style.setProperty("--rim-end", look.frame.style.getPropertyValue("--rim-end"));
      curtain.append(rim);
    }
    after.after(cover);
    folding.covers.push(cover);
    dress(curtain, { list });
  }
  // 正在換頁的話兩頁都看得到，都要推回去。
  if (scroll.value || scroll.velocity) for (const shown of document.querySelectorAll(".workspace:not([hidden])")) dress(shown, { page: true });

  folding.dressed = dressed.map(({ element }) => element);
  const names = new Map(items.map((item, index) => [item, "fold" + index]));
  const draw = (values) => dressed.map(({ list, fade, page: whole }) => {
    const look = {};
    // 整頁用 translate，換頁用 transform：兩個動作可以同時進行，展開到一半就換頁也不會跳。
    if (whole) look.translate = `0 ${values.scroll.toFixed(2)}px`;
    if (list) look.transform = `translateY(${(-list.reduce((sum, item) => sum + values[names.get(item)], 0)).toFixed(2)}px)`;
    if (fade) look.opacity = Math.min(Math.max((fade.space - values[names.get(fade)]) / fade.range, 0), 1).toFixed(4);
    return look;
  });
  const tolerance = Object.fromEntries(Object.keys(springs).map((name) => [name, 0.25]));
  folding.playing = playSprings(springs, tolerance, folding.dressed, draw, startTime);
  // 沒有東西要動的話（例如捲動剛好經過原位），也直接收尾。
  if (!folding.playing?.length) {
    finishFolds();
    return;
  }
  // 裝置卡住一下的時候，這一段可能剛播完就又按了一次：留給新的那一段接著滑，不能先收掉。
  const [first] = folding.playing;
  first.addEventListener("finish", () => { if (first === folding.playing?.[0] && !folding.frame) finishFolds(); });
}

// ---- 按「查看…」那一列 ----

// 打開的內容在畫面外時，畫面跟著往下捲；收起來就捲回去，讓按下的那一列回到當時的位置。
const pressedTop = new WeakMap();
// 要露出的範圍和平常不同的，自己登記怎麼捲（「實測結果」見 prediction.js）。
const foldAims = new WeakMap();

// 要捲到哪裡才看得到 bottom；整段放不下時，先顧到 top 不捲出上緣。
function scrollToShow(top, bottom) {
  const { scrollPaddingTop, scrollPaddingBottom } = getComputedStyle(document.documentElement);
  return Math.min(bottom - window.innerHeight + (parseFloat(scrollPaddingBottom) || 0),
    top - (parseFloat(scrollPaddingTop) || 0));
}

// 收起來要捲回哪裡：只往上捲，而且按下的那一列不能跑出畫面。
function scrollToRestore(details, seen) {
  const { top, bottom } = settledBox(details.firstElementChild);
  const wanted = pressedTop.get(details) ?? top - seen;
  return seen + Math.min(0, Math.max(top - seen - wanted, bottom - seen - window.innerHeight));
}

function aimDetails(details, seen, opening) {
  if (!opening) return scrollToRestore(details, seen);
  const { top } = settledBox(details.firstElementChild);
  return Math.max(seen, scrollToShow(top, settledBox(details.lastElementChild).bottom));
}

// 正在收的時候還開著，但算是收了。
const isOpening = (details) => details.open && !details.classList.contains("is-closing");

function setDetailsOpen(details, opening) {
  if (opening === isOpening(details)) return;
  // 還在收就又打開時，畫面還沒回到原位，沿用上次記的位置。
  if (opening && !details.open) pressedTop.set(details, boxOf(details.firstElementChild).top);
  if (opening) details.open = true;
  const aim = foldAims.get(details) ?? aimDetails;
  const play = isLayered(details) ? slideBelow : fold;
  play(details, opening, { aim: (seen, stays) => aim(details, seen, stays), close: () => { details.open = false; } });
}

// 面板不能變高的地方（左右排時的「選球種」）：下面那一塊往下讓一列，內容放在空出來的地方。
// 讓多遠、怎麼滑寫在 styles.css；這裡等它滑回原位，才真的收起來。
const isLayered = (details) => getComputedStyle(details.lastElementChild).position === "absolute";

function slideBelow(details, opening, { aim, close }) {
  details.classList.toggle("is-closing", !opening);
  glide(details, (seen) => aim(seen, opening));
  if (opening) return;
  const sliding = details.parentElement.getAnimations({ subtree: true }).filter(({ transitionProperty }) => transitionProperty === "translate");
  Promise.allSettled(sliding.map(({ finished }) => finished)).then(() => {
    if (!details.classList.contains("is-closing")) return;
    details.classList.remove("is-closing");
    close();
  });
}

// 收著的內容瀏覽器平常不排版，第一次按下去才整段排，慢的手機會頓一下。所以先趁空閒排好，一次只排一段。
let unprepared = [];

function prepareFolds() {
  const waiting = unprepared.length;
  unprepared = [...document.querySelectorAll("details:not([open])")];
  if (!waiting) whenIdle(prepareNextFold);
}

function prepareNextFold() {
  const details = unprepared.shift();
  if (!details) {
    // 剛打開網頁時忙著準備，那時的慢不算數；都準備好了，才開始看這台裝置跟不跟得上。
    frameWatch.on ??= true;
    return;
  }
  // 問它多高，瀏覽器就得排好。
  void details.lastElementChild.offsetHeight;
  whenIdle(prepareNextFold);
}

const foldRow = ":is(.report-details, .choice) > summary";

document.addEventListener("click", (event) => {
  const summary = event.target.closest(foldRow);
  if (!summary || event.defaultPrevented) return;
  event.preventDefault();
  const details = summary.parentElement;
  setDetailsOpen(details, !isOpening(details));
});

// 點開來選一個：用滑鼠或手指選好就收起來；用方向鍵挑的時候先開著，按 Enter、空白鍵或 Esc 才收。
for (const choice of document.querySelectorAll(".choice")) {
  choice.addEventListener("click", ({ detail, target }) => {
    if (detail && target.closest("label")) setDetailsOpen(choice, false);
  });
  choice.addEventListener("keydown", (event) => {
    const choosing = event.target instanceof HTMLInputElement && ["Enter", " "].includes(event.key);
    if (!choice.open || !(choosing || event.key === "Escape")) return;
    event.preventDefault();
    if (choosing && !event.target.checked) event.target.click();
    setDetailsOpen(choice, false);
  });
  choice.addEventListener("toggle", () => {
    // 收起來後，選項已經看不見，鍵盤的位置回到框上。
    if (!choice.open && choice.contains(document.activeElement)) choice.firstElementChild.focus({ preventScroll: true });
  });
  // 蓋住了別的東西的，按到或走到別的地方就收起來。
  const leave = (target) => {
    if (choice.open && target && !choice.contains(target) && isLayered(choice)) setDetailsOpen(choice, false);
  };
  choice.addEventListener("focusout", ({ relatedTarget }) => leave(relatedTarget));
  document.addEventListener("pointerdown", ({ target }) => leave(target));
}

// iPhone 要有人聽觸控，按下去的樣子（:active）才會出現。
document.addEventListener("touchstart", () => {}, { passive: true });

// 在同一個位置連按時，畫面一捲，指標底下就換成別的東西：這不是要按它，當成再按一次剛才那一列。
let lastPress = null;

document.addEventListener("click", (event) => {
  if (!event.detail) return;
  const { timeStamp, clientX, clientY } = event;
  const summary = event.target.closest(foldRow);
  const repeated = lastPress && timeStamp - lastPress.timeStamp < 600 &&
    Math.hypot(clientX - lastPress.clientX, clientY - lastPress.clientY) < 16;
  if (repeated && summary !== lastPress.summary) {
    event.preventDefault();
    event.stopPropagation();
    lastPress.summary.click();
  }
  const pressed = repeated ? lastPress.summary : summary;
  lastPress = pressed && { summary: pressed, timeStamp, clientX, clientY };
}, true);

// ---- 滑鼠滾輪 ----

// 手指和觸控板本來就有慣性，交給瀏覽器。滑鼠滾輪是一格一格的：這裡讓畫面用彈簧追上去，連著滾會連成一氣，
// 停手時慢慢停住。跟不上的電腦退回瀏覽器原本的捲法，那不必等程式。
const wheelResponse = 0.4;
// 自己會捲的小框：滑鼠在上面時先捲它。
const innerScrolls = ".file-list, .table-wrap";
// seen 是上一格捲到哪裡；innerAt 是最後一次捲小框的時刻；late 是最近有幾格來不及。
const wheel = { roll: createSpring(0, wheelResponse, 1, 0.5), frame: 0, last: 0, seen: 0, innerAt: -Infinity, late: 0 };

const rollsInside = (box, step) => box && box.scrollHeight > box.clientHeight &&
  (step < 0 ? box.scrollTop > 0 : box.scrollTop + box.clientHeight < box.scrollHeight - 1);

// 畫面要捲去別的地方了，滾輪就讓開。
function stopRolling() {
  cancelAnimationFrame(wheel.frame);
  wheel.frame = 0;
}

function rollStep(now) {
  const { roll } = wheel;
  wheel.frame = 0;
  // 別的東西也在捲（拉捲軸、按鍵盤、換頁）就讓給它。
  if (Math.abs(window.scrollY - wheel.seen) > 1) return;
  const took = now - wheel.last;
  wheel.late = took > slowFrame ? wheel.late + 1 : Math.max(0, wheel.late - 0.2);
  if (wheel.late > 6) {
    window.removeEventListener("wheel", rollPage);
    window.scrollTo({ top: roll.target, behavior: "smooth" });
    return;
  }
  wheel.last = now;
  Object.assign(roll, springAt(roll, Math.min(Math.max(took, 0), 64) / 1000));
  const arrived = springResting(roll, roll);
  window.scrollTo(0, arrived ? roll.target : roll.value);
  wheel.seen = window.scrollY;
  if (!arrived) wheel.frame = requestAnimationFrame(rollStep);
}

function rollPage(event) {
  const { deltaX, deltaY, wheelDeltaY } = event;
  // 滑鼠滾輪每一格是 120；觸控板是零碎的數字，而且一定是捲動距離的三倍。
  const notched = event.deltaMode === 0 && wheelDeltaY && wheelDeltaY % 120 === 0 && wheelDeltaY !== -3 * deltaY && !deltaX;
  // 按著 Ctrl 是縮放、Shift 是左右捲；瀏覽器已經在捲的也不能搶。
  if (!notched || !event.cancelable || event.defaultPrevented || event.ctrlKey || event.shiftKey || reduceMotion.matches) return;
  if (rollsInside(event.target.closest?.(innerScrolls), deltaY)) wheel.innerAt = event.timeStamp;
  // 小框剛捲到底時先停在那裡，過一下再滾才輪到整頁，和瀏覽器原本一樣。
  if (event.timeStamp - wheel.innerAt < 300) return;
  event.preventDefault();
  const { roll } = wheel;
  if (!wheel.frame) {
    // 瀏覽器正在捲的（例如點了標題，還在回頂端的路上）先停下來，才接得住。
    window.scrollTo(0, window.scrollY);
    Object.assign(roll, { value: window.scrollY, velocity: 0, target: window.scrollY });
    Object.assign(wheel, { seen: window.scrollY, last: performance.now(), frame: requestAnimationFrame(rollStep) });
  }
  const end = document.documentElement.scrollHeight - window.innerHeight;
  roll.target = Math.min(Math.max(roll.target + deltaY, 0), end);
}

// Mac 的滑鼠滾輪系統已經處理過，手機沒有滾輪。
if (window.matchMedia("(hover: hover) and (pointer: fine)").matches && !/Mac/.test(navigator.platform)) {
  window.addEventListener("wheel", rollPage, { passive: false });
}

// ---- 跟不上的裝置 ----

// 毛玻璃的模糊最吃顯示晶片。記憶體很小的手機一開始就不用；其他的先看畫面在動時每一格隔多久，
// 大半都太慢才換掉（樣式見 styles.css 的 .is-lite）。換掉後到關掉網頁前都不換回來，才不會忽明忽暗。
const slowFrame = 25;
// on 是要不要看；until 是會動到什麼時候；time 是這一輪看了多久、slowTime 是其中太慢的佔多久；
// rounds 是看了幾輪，smooth 是連續幾輪都跟得上。
const frameWatch = { on: null, until: 0, request: 0, last: 0, time: 0, slowTime: 0, rounds: 0, smooth: 0 };

function useLiteEffects() {
  frameWatch.on = false;
  document.documentElement.classList.add("is-lite");
  window.removeEventListener("wheel", rollPage);
}

// 看滿半秒評一次。連續四輪都跟得上，或看了十二輪都還不必換，就不再看：看也要花力氣。
function judgeFrames() {
  const share = frameWatch.slowTime / frameWatch.time;
  const { rounds, smooth } = frameWatch;
  Object.assign(frameWatch, { time: 0, slowTime: 0, rounds: rounds + 1, smooth: share > 0.25 ? 0 : smooth + 1 });
  if (share > 0.5) useLiteEffects();
  else if (frameWatch.smooth === 4 || frameWatch.rounds === 12) frameWatch.on = false;
}

function watchFrame(now) {
  frameWatch.request = 0;
  if (!frameWatch.on) return;
  if (frameWatch.last) {
    // 卡住一次最多算 0.1 秒：剛好停頓一下的不算跟不上，一直都慢的才算。
    const took = Math.min(now - frameWatch.last, 100);
    frameWatch.time += took;
    if (took > slowFrame) frameWatch.slowTime += took;
    if (frameWatch.time > 500) judgeFrames();
  }
  if (now > frameWatch.until) return;
  frameWatch.last = now;
  frameWatch.request = requestAnimationFrame(watchFrame);
}

// 畫面要開始動的時候呼叫；lasting 是會動多久（毫秒）。
function watchFrames(lasting = 100) {
  frameWatch.until = Math.max(frameWatch.until, performance.now() + lasting);
  if (!frameWatch.on || frameWatch.request) return;
  frameWatch.last = 0;
  frameWatch.request = requestAnimationFrame(watchFrame);
}

// 畫面最近半秒有沒有在動。
const isMoving = () => performance.now() < frameWatch.until + 400;

window.addEventListener("scroll", () => watchFrames(), { passive: true });
if (navigator.deviceMemory <= 2) useLiteEffects();
