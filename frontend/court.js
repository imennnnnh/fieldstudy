"use strict";

// 半張球桌：25 格、邊上的座標、格子的亮度，和落下來的球。「落點預測」和「指定落點」共用。

// 低於此值的機率不寫數字，畫面才看得出重點。
const SMALLEST_SHOWN_CHANCE = 0.05;
// 手機上球桌常在畫面外：露出這麼多才算看得到。
const COURT_SEEN = 0.4;

// 小數落點四捨五入後所屬的格子，和報表「猜中同一格」的算法相同。
function predictedCell({ x, y }) {
  const cell = (value) => Math.min(5, Math.max(1, Math.floor(value + 0.5)));
  return { x: cell(x), y: cell(y) };
}

// root 是網頁裡的 .court；makeCell(x, y) 做出一格，可以只是文字，也可以是按鈕。
function createCourt(root, makeCell) {
  const board = root.querySelector(".court-cells");
  const ball = root.querySelector(".court-marker");
  const axes = { x: [], y: [] };
  const cells = [];
  let shown = null;
  let waiting = null;
  let painted = [];

  // 球員 A 視角：X 往下增加，Y 往右增加；座標寫在球桌邊上，格子裡只放機率。
  for (const axis of ["x", "y"]) {
    for (let index = 1; index <= 5; index++) axes[axis].push(make("span", "", String(index)));
    root.querySelector(".court-axis--" + axis).append(...axes[axis]);
  }
  for (let x = 1; x <= 5; x++) {
    for (let y = 1; y <= 5; y++) cells.push({ x, y, cell: makeCell(x, y) });
  }
  board.prepend(...cells.map(({ cell }) => cell));

  // target 是要標出來的那一格，chances 是球落在每一格的機率，place 是球停在哪裡；沒有的就不畫，look 是 null 就全部清掉。
  function draw(look) {
    if (!look && !shown) return;
    shown = look;
    const { target, chances, place } = look ?? {};
    const highest = chances ? Math.max(...chances.flat()) : 1;
    for (const axis of ["x", "y"]) {
      axes[axis].forEach((label, index) => label.classList.toggle("is-active", target?.[axis] === index + 1));
    }
    // 25 格裡通常只有幾格有顏色，前後都是空的那些不要碰：每碰一格，瀏覽器就要重算那一格。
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

  // 球從球網那側落下、彈兩下停住；碰到桌面時擴散一圈，格子同時亮起來（延遲寫在 CSS）。
  function dropBall() {
    if (!canAnimate(ball)) return;
    stopAnimations(ball);
    const fall = "cubic-bezier(0.5, 0, 0.9, 0.6)";
    const rise = "cubic-bezier(0.1, 0.4, 0.5, 1)";
    // 百分比以球自己的大小為準，不必先量球有多大。
    const height = (balls) => `-50% ${-50 - balls * 100}%`;
    animate(ball, [
      { translate: height(6), scale: 1.5, opacity: 0, easing: fall },
      { opacity: 1, offset: 0.2 },
      { translate: height(0), scale: 1, offset: 0.42, easing: rise },
      { translate: height(1.1), scale: 1.12, offset: 0.62, easing: fall },
      { translate: height(0), scale: 1, offset: 0.8, easing: rise },
      { translate: height(0.25), scale: 1.03, offset: 0.9, easing: fall },
      { translate: height(0), scale: 1, opacity: 1 },
    ], "effects", { duration: 700, easing: "linear" });
    animate(ball, { scale: [0.6, 3.4], opacity: [0.9, 0] }, "effects",
      { pseudoElement: "::after", delay: 290, duration: 520 });
  }

  function land() {
    if (!waiting) return;
    draw(waiting);
    waiting = null;
    watcher.disconnect();
    dropBall();
  }
  const watcher = new IntersectionObserver((entries) => {
    if (entries.at(-1).intersectionRatio >= COURT_SEEN) land();
  }, { threshold: COURT_SEEN });

  // 馬上換成 look 的樣子，球不落下；還沒落下的那一顆也不算了。
  function set(look) {
    waiting = null;
    watcher.disconnect();
    draw(look);
  }

  // 等捲到看得見，格子才亮、球才落下，才不會錯過。scroll 是畫面等一下會捲到哪裡。
  // 看得到的話也等下一格才落：按下去的那一格少做一點事，慢的裝置才不會頓。
  function show(look, scroll = window.scrollY) {
    waiting = look;
    watcher.disconnect();
    const { top, bottom } = settledBox(board);
    const seen = Math.min(bottom, scroll + window.innerHeight) - Math.max(top, scroll);
    if (seen >= (bottom - top) * COURT_SEEN) requestAnimationFrame(land);
    else whenSettled(() => watcher.observe(board));
  }

  return { cells, set, show };
}
