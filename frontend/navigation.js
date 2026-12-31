"use strict";

// 導覽：頁面切換、導覽列的玻璃選取框、手機頁首收合。

const siteHeader = document.querySelector(".site-header");
const brand = byId("home-link");
const pageArea = byId("top");
const navigation = byId("site-navigation");
const bottomNavigation = byId("bottom-navigation");
const wideLayout = window.matchMedia("(min-width: 46rem)");
let activeView = null;
// While the pages move along with the navigation lens: that lens, where the pages start in main, how far
// they slide, how fast they fade, and the page about to open once the lens is on its way. Otherwise null.
let pageTurn = null;
const views = [
  {
    id: "training-view", link: byId("training-link"), mobileLink: byId("mobile-training-link"),
    heading: byId("training-heading") ?? byId("training-data-summary-heading"),
  },
  {
    id: "prediction-view", link: byId("prediction-link"), mobileLink: byId("mobile-prediction-link"),
    heading: byId("prediction-heading"),
  },
  {
    id: "target-view", link: byId("target-link"), mobileLink: byId("mobile-target-link"),
    heading: byId("target-heading"),
  },
];
for (const view of views) view.page = byId(view.id);
// 網址沒有指定時先開哪一頁：系統是第一頁，公開網站是落點預測（見 site_page.py）。
const homeView = views.find((view) => view.id === document.body.dataset.home) ?? views[0];

function markCurrentLinks(view) {
  for (const item of views) {
    for (const link of [item.link, item.mobileLink]) {
      if (item === view) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    }
  }
  for (const state of lensNavs) restLens(state);
}

function showView(view, moveFocus = false) {
  activeView = view;
  // Once a page has been open, all of it is laid out.
  for (const block of view.page.querySelectorAll(".is-in-line")) block.classList.remove("is-in-line");
  for (const item of views) item.page.hidden = item !== view && !pageTurn;
  markCurrentLinks(view);
  if (!moveFocus) return;
  window.scrollTo(0, 0);
  view.heading.focus({ preventScroll: true });
}

// Turning the page by hand: while the lens is held or on its way back, the pages slide along with it, and
// sliding back brings the first one back. They have a spring of their own that heads for the same place as the
// lens but more gently, so a whole screen moves softly and a shaky finger doesn't shake it.
// They move a whole screen the way the lens does, like turning a page: side by side along the bottom bar, one
// below the other beside the side menu, all in the order of the bar. So their text never overlaps and the screen
// never goes dark in between, which would flicker when someone goes back and forth in a hurry.
// All are laid out once, at the press, while nothing moves yet; after that only transform and opacity change.
const pageResponse = { held: 0.2, released: 0.46 };
// How long after letting go the page really opens, in ms. Until then another press can still take it back.
const pageLandingDelay = 200;
// Room between the pages when one is below the other, in px, for the edge the lower one has in styles.css.
const pageEdge = 80;
let turnedBefore = false;
function startPageTurn(lens) {
  turnedBefore = true;
  for (const view of views) stopAnimations(view.page);
  pageArea.classList.add("is-turning");
  // The lower page starts higher up when it is scrolled, so it has that much further to go to be out of sight.
  const scrolled = activeView === views[0] ? 0 : window.scrollY;
  const shift = lens.axis === "x" ? pageArea.clientWidth : window.innerHeight + pageEdge + scrolled;
  pageTurn = { lens, start: activeView.page.offsetTop, shift, landing: null };
  // 彈簧的位置照選單上的距離算，頁面走的比它遠十幾二十倍。頁面自己差不到 0.1px 才算停好，最後才不會跳一下。
  lens.springs.page.rest = 0.1 * lens.span / Math.max(shift * (views.length - 1), lens.span);
  // The other pages show their top, wherever the open one is scrolled to.
  stackPages(activeView, () => window.scrollY);
  followPageTurn(lens);
}

// One page stays in the flow; the others lie over it, each offset so that it looks right at this scroll position.
function stackPages(inFlow, offsetOf) {
  for (const view of views) {
    const { page } = view;
    const beside = view !== inFlow;
    page.hidden = false;
    page.classList.toggle("is-beside", beside);
    page.style.top = beside ? pageTurn.start + offsetOf(view) + "px" : "";
  }
}

function pageLook({ axis, span }, index, position) {
  const away = Math.min(Math.max(position / span, 0), 1) * (views.length - 1) - index;
  const slide = (-away * pageTurn.shift).toFixed(2) + "px";
  if (axis === "x") return { transform: `translate(${slide}, 0)`, opacity: (1 - 0.3 * Math.abs(away)).toFixed(4) };
  // The lower page covers the rest of the one above it, so neither may be seen through.
  return { transform: `translate(0, ${slide})`, opacity: 1 };
}

// While held: called for every frame of the lens.
function followPageTurn(lens) {
  if (pageTurn?.lens !== lens) return;
  const position = lens.springs.page.value;
  views.forEach(({ page }, index) => Object.assign(page.style, pageLook(lens, index, position)));
  watchFrames();
}

// Released on a page. Opening it changes the address and lays the page out again, and either would hold up the
// very frame in which the lens lets go. So the motion is handed to the compositor first, and the page opens a
// moment into it.
function landPageTurn(view) {
  // 要開的頁從頂端開始，手機的頁首也跟著一起展開，不等頁面開好才動。下一格才做，不耽誤放手的這一格。
  const header = requestAnimationFrame(() => fitHeader({ top: true }));
  pageTurn.landing = { view, header, timer: setTimeout(finishPageLanding, pageLandingDelay) };
  markCurrentLinks(view);
}

function finishPageLanding() {
  if (!pageTurn?.landing) return;
  const { view, timer } = pageTurn.landing;
  pageTurn.landing = null;
  clearTimeout(timer);
  updateAddress(view);
  // The page goes back to its top, so the one that leaves is moved up by as much to stay where it was.
  const scrolled = window.scrollY;
  stackPages(view, (other) => other === activeView ? -scrolled : 0);
  showView(view, true);
}

// Pressed again before the page had opened: it never does, so tapping back and forth in a hurry neither fills
// the browser's history nor sends the page that comes back to its top. Tells whether a page was taken back.
function cancelPageLanding() {
  if (!pageTurn?.landing) return false;
  const { header, timer } = pageTurn.landing;
  pageTurn.landing = null;
  clearTimeout(timer);
  cancelAnimationFrame(header);
  fitHeader(scrolledTo);
  markCurrentLinks(activeView);
  return true;
}

function finishPageTurn() {
  finishPageLanding();
  if (!pageTurn) return;
  pageTurn = null;
  pageArea.classList.remove("is-turning");
  for (const view of views) {
    const { page } = view;
    page.hidden = view !== activeView;
    page.classList.remove("is-beside");
    for (const name of ["top", "transform", "opacity"]) page.style.removeProperty(name);
  }
  prepareHiddenPage();
}

// The pages that aren't open stay laid out out of sight (see .workspace[hidden] in styles.css), so opening one
// doesn't have to wait for that. Whatever has changed in them is worked out while the browser has nothing to do.
// The first time takes long, so their panels and blocks stand in line and get their turn one by one: whoever
// starts typing in the meantime has to wait for one at the most.
for (const view of views) {
  if (view === viewFromLocation()) continue;
  for (const block of view.page.querySelectorAll(".panel, .report-block")) {
    // A panel made of blocks lets them wait one by one instead.
    if (!block.querySelector(".report-block")) block.classList.add("is-in-line");
  }
}
let preparing = 0;
let unpreparedViews = [];
function prepareHiddenPage() {
  unpreparedViews = views.filter((view) => view !== activeView);
  preparing ||= whenIdle(prepareNextBlock);
}

function prepareNextBlock() {
  preparing = 0;
  const { page, heading } = unpreparedViews[0];
  // Asking for a size is what makes the browser lay it out: the block let in last time, and then the next one.
  void heading.offsetHeight;
  const next = page.querySelector(".is-in-line");
  if (next) next.classList.remove("is-in-line");
  else unpreparedViews.shift();
  if (unpreparedViews.length) preparing = whenIdle(prepareNextBlock);
  else if (!rehearsePageTurn()) prepareFolds();
}
onWidthChange(prepareHiddenPage);

// 全新的瀏覽器第一次換頁時，要臨時編譯二十幾段顯示卡程式，畫面會停 0.1 秒以上。所以先趁沒有東西在動的時候，
// 在原地「按下又放開」排練一次：看起來完全沒變，之後真的換頁就不會頓。回傳有沒有開始排練。
function rehearsePageTurn() {
  if (turnedBefore || reduceMotion.matches) return false;
  const lens = lensNavs.find(isShown);
  if (isMoving() || !canAnimate(lens.nav) || !measureLens(lens)) {
    setTimeout(prepareHiddenPage, 500);
    return false;
  }
  updateLensField(lens);
  // 玻璃框和其他頁都淡到看不出來（見 styles.css 的 .is-rehearsing），但瀏覽器照樣會畫。
  lens.nav.classList.add("is-lensing", "is-rehearsing");
  startPageTurn(lens);
  for (const view of views) if (view !== activeView) view.page.style.opacity = 0.01;
  const rehearsal = pageTurn;
  setTimeout(() => {
    lens.nav.classList.remove("is-rehearsing");
    // 這時候剛好真的有人按了，就交給那一次。
    if (!lens.drag && !lens.playing && (!pageTurn || pageTurn === rehearsal)) placeLens(lens);
  }, 250);
  return true;
}

// 這一頁是不是還開著，也沒有正要換走。答案晚到、人已經去別頁時，不能再捲動畫面：捲走的會是別頁。
const isStaying = (page) => page === (pageTurn?.landing?.view ?? activeView)?.page;

function viewFromLocation() {
  return views.find((view) => window.location.hash === "#" + view.id) ?? homeView;
}

function updateAddress(view) {
  const hash = "#" + view.id;
  if (window.location.hash !== hash) window.history.pushState(null, "", hash);
}

// 按了「上一頁」，網址會先換；頁面還沒換就又按回來的話，網址也要跟著回到現在這一頁。
function restoreAddress() {
  if (viewFromLocation() !== activeView) updateAddress(activeView);
}

// 不是按著選單拖的換頁都走這裡：鍵盤、瀏覽器的上一頁。和拖著換頁一樣，選取框先走，頁面跟著滑過去。
function openView(view) {
  if (pageTurn?.landing?.view === view) return;
  // Going elsewhere before the page let go on has opened: it must not open, or change the address, after all.
  const back = cancelPageLanding();
  if (view === activeView) {
    restoreAddress();
    if (!back) returnToTop();
    return;
  }
  const lens = lensNavs.find(isShown);
  if (canAnimate(lens.nav) && (lens.rects || measureLens(lens))) {
    catchLens(lens);
    startPageTurn(lens);
    landPageTurn(view);
    return;
  }
  finishPageTurn();
  updateAddress(view);
  showView(view, true);
}

// 已經在這一頁又按一次，或是點標題：滑回頂端。
function returnToTop() {
  stopRolling();
  window.scrollTo({ top: 0, behavior: reduceMotion.matches ? "instant" : "smooth" });
  activeView.heading.focus({ preventScroll: true });
}

function navigate(event, view) {
  if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  openView(view);
}

for (const view of views) {
  view.link.addEventListener("click", (event) => navigate(event, view));
  view.mobileLink.addEventListener("click", (event) => navigate(event, view));
}
// 標題不換頁。正在換頁時按的，算是要新的那一頁；它一打開就在最上面。
brand.addEventListener("click", (event) => navigate(event, pageTurn?.landing?.view ?? activeView));

// 瀏覽器的上一頁、下一頁。捲動位置自己管：交給瀏覽器的話，它會先把還沒換掉的這一頁捲走，畫面會跳一下。
// 重新整理、從別的網站回來時才讓瀏覽器照舊捲回原位。
window.addEventListener("popstate", (event) => {
  const view = viewFromLocation();
  if (view === activeView && !pageTurn?.landing) return;
  if (!event.hasUAVisualTransition) {
    openView(view);
    return;
  }
  // 手指從螢幕邊緣滑回來時，瀏覽器已經把畫面滑過去了，不必再滑一次。
  cancelPageLanding();
  finishPageTurn();
  showView(view, true);
});
window.history.scrollRestoration = "manual";
window.addEventListener("pagehide", () => { window.history.scrollRestoration = "auto"; });
window.addEventListener("pageshow", () => { window.history.scrollRestoration = "manual"; });

// Liquid glass selection for both navigation bars. Press anywhere on a bar and the selection lifts
// into a clear lens under the finger or pointer, follows it, and on release snaps to the nearest page,
// which then opens; taps go through the same path. A cutout copy of the labels has a lens-shaped hole
// and the lens shows its own copy through an SVG filter that magnifies and frosts them at its rim.
// The technique follows Glisse (MIT, github.com/0kzh/glisse), rewritten without React.
//
// Motion works the way Apple describes fluid interfaces: springs set by response and damping, the lens
// tracks the finger exactly, and a new gesture or a release picks up the current position and speed.
// Every frame changes only transform and opacity on a few small layers, so nothing is laid out or
// repainted. While it follows a sliding finger, the springs are stepped once per frame. The rest, after a press
// and after a release, has nothing left to wait for, so it is handed to the compositor as keyframes: it stays
// smooth however slow the phone is and while the next page is being laid out.
const svgNamespace = "http://www.w3.org/2000/svg";
const lensDefs = document.createElementNS(svgNamespace, "svg");
lensDefs.setAttribute("class", "lens-defs");
lensDefs.setAttribute("aria-hidden", "true");
lensDefs.setAttribute("focusable", "false");
document.body.append(lensDefs);
const lensNavs = [];
// How much wider and taller a held lens gets, in px: 4px on every side, so it stays inside the bottom bar
// and off the other label. Any higher and a quick tap looks like a hop.
const lensGrow = 8;
const lensMaxStretch = 0.05;
// How far a pointer may wander, in px, and still count as a tap.
const lensSlop = 6;
// 放手時手指每毫秒還在走 flickSpeed px 以上就算甩一下，離最後一次移動超過 flickWindow 毫秒則是手已經停住。
// 甩的時候照手指的速度推算還會往前滑多遠：用 Apple 計算捲動減速的方式，每過一毫秒剩 0.995。
const flickSpeed = 0.2;
const flickWindow = 50;
const flickReach = 0.995 / (1 - 0.995);
let lensClickGuardUntil = 0;

// The scale a held lens reaches on each axis, before any stretch from moving it.
function liftScale(width, height) {
  return [1 + lensGrow / width, 1 + lensGrow / height];
}

// A displacement field for the held lens: zero in the middle and, along a convex rim, pulling inward,
// most at the very edge, so what lies under the rim is magnified toward it. Red holds the x shift and
// green the y shift, around mid-grey; blue holds how far into the rim a point is, which the filter
// uses to frost it. The field covers a margin around the lens for the frosting to reach.
function lensField(w, h) {
  const r = Math.min(w, h) / 2;
  const short = Math.min(w, h);
  const bezel = short * 0.44;
  // Kept to about half of what the rim can take: nearer to it, letters smear into bars.
  const bend = short * 0.13;
  const margin = Math.ceil(bend) + 6;
  const fieldW = Math.ceil(w) + margin * 2;
  const fieldH = Math.ceil(h) + margin * 2;
  const shift = new Float32Array(fieldW * fieldH * 2);
  const rim = new Float32Array(fieldW * fieldH);
  let largest = 0;
  for (let y = 0; y < fieldH; y += 1) {
    for (let x = 0; x < fieldW; x += 1) {
      const px = x + 0.5 - fieldW / 2;
      const py = y + 0.5 - fieldH / 2;
      const qx = Math.abs(px) - (w / 2 - r);
      const qy = Math.abs(py) - (h / 2 - r);
      const depth = r - Math.hypot(Math.max(qx, 0), Math.max(qy, 0)) - Math.min(Math.max(qx, qy), 0);
      if (depth <= 0 || depth >= bezel) continue;
      let nx = 0;
      let ny = 0;
      if (qx > 0 && qy > 0) {
        const length = Math.hypot(qx, qy);
        nx = Math.sign(px) * qx / length;
        ny = Math.sign(py) * qy / length;
      } else if (qx > qy) {
        nx = Math.sign(px);
      } else {
        ny = Math.sign(py);
      }
      const fall = Math.exp(-((depth / (bezel * 0.5)) ** 2));
      const index = y * fieldW + x;
      shift[index * 2] = -nx * bend * fall;
      shift[index * 2 + 1] = -ny * bend * fall;
      rim[index] = fall;
      largest = Math.max(largest, Math.abs(shift[index * 2]), Math.abs(shift[index * 2 + 1]));
    }
  }
  const scale = Math.max(largest * 2, 1);
  const canvas = document.createElement("canvas");
  canvas.width = fieldW;
  canvas.height = fieldH;
  const context = canvas.getContext("2d");
  const image = context.createImageData(fieldW, fieldH);
  for (let index = 0; index < fieldW * fieldH; index += 1) {
    image.data[index * 4] = Math.round((0.5 + shift[index * 2] / scale) * 255);
    image.data[index * 4 + 1] = Math.round((0.5 + shift[index * 2 + 1] / scale) * 255);
    image.data[index * 4 + 2] = Math.round(rim[index] * 255);
    image.data[index * 4 + 3] = 255;
  }
  context.putImageData(image, 0, 0);
  return {
    href: canvas.toDataURL(),
    scale,
    box: { x: (w - fieldW) / 2, y: (h - fieldH) / 2, width: fieldW, height: fieldH },
    blur: 1.6,
  };
}

function svgElement(name, attributes) {
  const element = document.createElementNS(svgNamespace, name);
  for (const [key, value] of Object.entries(attributes)) element.setAttribute(key, String(value));
  return element;
}

// The labels are bent by the field, then the rim is frosted with a blur that fades out inward.
function setLensFilter(filter, field) {
  const { box } = field;
  for (const [key, value] of Object.entries({
    ...box, filterUnits: "userSpaceOnUse", primitiveUnits: "userSpaceOnUse", "color-interpolation-filters": "sRGB",
  })) filter.setAttribute(key, String(value));
  const image = svgElement("feImage", { ...box, preserveAspectRatio: "none", result: "field", href: field.href });
  image.setAttributeNS("http://www.w3.org/1999/xlink", "xlink:href", field.href);
  filter.replaceChildren(
    image,
    svgElement("feDisplacementMap", {
      in: "SourceGraphic", in2: "field", scale: field.scale,
      xChannelSelector: "R", yChannelSelector: "G", result: "bent",
    }),
    svgElement("feColorMatrix", {
      in: "field", type: "matrix", values: "0 0 0 0 0  0 0 0 0 0  0 0 0 0 0  0 0 1 0 0", result: "rim",
    }),
    svgElement("feGaussianBlur", { in: "bent", stdDeviation: field.blur, result: "soft" }),
    svgElement("feComposite", { in: "soft", in2: "rim", operator: "in", result: "frosted" }),
    svgElement("feComposite", { in: "bent", in2: "rim", operator: "out", result: "sharp" }),
    svgElement("feComposite", { in: "frosted", in2: "sharp", operator: "arithmetic", k2: 1, k3: 1 }),
  );
}

// The field is the one heavy step, so it is only drawn again once the bar has stopped changing size and the
// browser has nothing else to do; a press that comes sooner draws it there and then.
function updateLensField(state) {
  clearTimeout(state.fieldTimer);
  const { w, h } = state.held;
  const key = Math.round(w) + "," + Math.round(h);
  if (key === state.fieldKey) return;
  state.fieldKey = key;
  setLensFilter(state.filter, lensField(w, h));
}

function measureLens(state) {
  const { nav, links } = state;
  const box = nav.getBoundingClientRect();
  if (!box.width || !box.height) {
    state.rects = null;
    state.placed = false;
    return false;
  }
  // Everything below is in the bar's own pixels, so a scaled or zoomed bar still lines up.
  const scale = box.width / nav.offsetWidth || 1;
  state.scale = scale;
  state.left = box.left + nav.clientLeft * scale;
  state.top = box.top + nav.clientTop * scale;
  state.rects = links.map((link) => {
    const rect = link.getBoundingClientRect();
    return {
      x: (rect.left - state.left) / scale, y: (rect.top - state.top) / scale,
      w: rect.width / scale, h: rect.height / scale,
    };
  });
  const layoutKey = state.rects.flatMap(({ x, y, w, h }) => [x, y, w, h].map((value) => value.toFixed(2))).join();
  if (layoutKey === state.layoutKey) return true;
  state.layoutKey = layoutKey;

  const [first, second] = state.rects;
  state.axis = Math.abs(second.y - first.y) > Math.abs(second.x - first.x) ? "y" : "x";
  const [liftX, liftY] = liftScale(first.w, first.h);
  const held = { w: first.w * liftX, h: first.h * liftY };
  state.lift = [liftX, liftY];
  state.held = held;
  // The cutout has to reach every label from either end of the bar, also while it is scaled down.
  const span = state.rects.at(-1)[state.axis] - first[state.axis];
  state.span = span;
  state.length = state.axis === "x" ? first.w : first.h;
  const reach = (size, travel, lift) => ((travel + size / 2 + 6) * lift * (1 + lensMaxStretch)).toFixed(2) + "px";
  const properties = {
    "--lens-x": first.x + first.w / 2 + "px", "--lens-y": first.y + first.h / 2 + "px",
    "--lens-w": first.w + "px", "--lens-h": first.h + "px",
    "--lift-x": liftX, "--lift-y": liftY,
    "--lens-round": Math.min(held.w, held.h) / 2 + "px",
    "--lens-glare": Math.hypot(first.w, first.h) * 0.3 + "px",
    "--cutout-x": reach(first.w, state.axis === "x" ? span : 0, liftX),
    "--cutout-y": reach(first.h, state.axis === "y" ? span : 0, liftY),
  };
  // The hole is the pill the held lens makes on screen.
  const [width, height, round] = [held.w, held.h, Math.min(held.w, held.h) / 2].map((value) => value.toFixed(2));
  const hole = "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 " + width + " " + height + "' preserveAspectRatio='none'>" +
    "<rect width='" + width + "' height='" + height + "' rx='" + round + "'/></svg>";
  properties["--lens-hole"] = "url(\"data:image/svg+xml," + encodeURIComponent(hole) + "\")";
  for (const [name, value] of Object.entries(properties)) nav.style.setProperty(name, value);
  state.rects.forEach((rect, index) => {
    // Copies are placed from the middle of the lens, the point both copies' layers move and scale around.
    for (const copies of state.copies) {
      Object.assign(copies[index].style, {
        left: rect.x - first.x - first.w / 2 + "px", top: rect.y - first.y - first.h / 2 + "px",
        width: rect.w + "px", height: rect.h + "px",
      });
    }
  });
  clearTimeout(state.fieldTimer);
  state.fieldTimer = setTimeout(() => whenIdle(() => updateLensField(state)), 150);
  return true;
}

// What every layer looks like for one set of spring values, in the order of state.layers. The copies
// undo the movement and scale of the layer around them, so they stay lined up with the real labels.
// One spring drives both the size and the change from well to glass, and the well grows and shrinks with
// the lens, so on screen it is one shape all the way, never a small one showing up inside a large one.
// The labels never fade: while the lens is up the copies stand in for the real ones, so there is only
// ever one of each to see.
function lensLooks(state, { position, size, stretch }) {
  const [liftX, liftY] = state.lift;
  // Whatever the springs do, the lens stops at the first and last page, and a stretched one is held back
  // by what the stretch adds, so it never sticks out of its bar.
  const extra = (state.length + lensGrow * size) * Math.max(stretch - 1, 0) / 2;
  const place = Math.min(Math.max(position, extra), state.span - extra);
  const [x, y] = state.axis === "x" ? [place, 0] : [0, place];
  const thin = 1 / Math.sqrt(stretch);
  const [along, across] = state.axis === "x" ? [stretch, thin] : [thin, stretch];
  const sx = (1 + (liftX - 1) * size) / liftX * along;
  const sy = (1 + (liftY - 1) * size) / liftY * across;
  const lift = Math.min(Math.max(size, 0), 1);
  // Halfway up, both the well and the glass are fully there, so the shape never thins out on the way.
  const glass = Math.min(lift * 2, 1).toFixed(4);
  const solid = Math.min((1 - lift) * 2, 1).toFixed(4);
  const move = `translate(${x.toFixed(3)}px, ${y.toFixed(3)}px)`;
  const well = `${move} scale(${(sx * liftX).toFixed(5)}, ${(sy * liftY).toFixed(5)})`;
  const lens = `${move} scale(${sx.toFixed(5)}, ${sy.toFixed(5)})`;
  const undo = `scale(${(1 / sx).toFixed(5)}, ${(1 / sy).toFixed(5)}) translate(${(-x).toFixed(3)}px, ${(-y).toFixed(3)}px)`;
  return [
    { transform: well, opacity: solid },
    { transform: lens },
    { transform: undo },
    { transform: lens },
    { transform: undo },
    { transform: lens, opacity: glass },
  ];
}

function drawLens(state) {
  const looks = lensLooks(state, springValues(state.springs, 0));
  state.layers.forEach((layer, index) => Object.assign(layer.style, looks[index]));
}

// Stops whatever is moving the lens and leaves the springs at the position and speed it had. Notes the time
// that was, for playLens to carry on from.
function catchLens(state) {
  cancelAnimationFrame(state.frame);
  if (state.frame) state.caught = state.time;
  state.frame = 0;
  if (!state.playing) return;
  state.caught = catchSprings(state.springs, state.playing);
  state.playing = null;
}

// Chrome never quite lets go of an element that has been animated: from then on, each change of its style takes
// several times as long, and the pages below are painted again every frame. So before the layers follow the finger
// frame by frame, new ones that look the same take their place.
function renewLayers(state) {
  state.layers = state.layers.map((layer) => {
    const copy = layer.cloneNode(false);
    copy.append(...layer.childNodes);
    layer.replaceWith(copy);
    return copy;
  });
  state.animated = false;
}

// Straight to where the springs are heading, without motion.
function placeLens(state) {
  catchLens(state);
  state.caught = null;
  restSprings(state.springs);
  drawLens(state);
  if (state.drag) return;
  state.nav.classList.remove("is-lensing");
  if (pageTurn?.lens === state) finishPageTurn();
}

// While it follows the finger: one step per frame, and no frames at all once everything has come to rest.
function followSprings(state) {
  if (reduceMotion.matches) {
    placeLens(state);
    return;
  }
  if (state.frame) return;
  if (state.animated) renewLayers(state);
  let last = performance.now();
  state.time = null;
  state.caught = null;
  const step = (now) => {
    state.time = now;
    advanceSprings(state.springs, Math.min(Math.max(now - last, 0), 64) / 1000);
    last = Math.max(now, last);
    const moving = Object.values(state.springs).some((spring) => !springResting(spring, spring));
    if (!moving) restSprings(state.springs);
    drawLens(state);
    followPageTurn(state);
    state.frame = moving ? requestAnimationFrame(step) : 0;
  };
  state.frame = requestAnimationFrame(step);
}

// How far, in spring values, a frame may be from a straight line between its neighbours before it shows: a tenth
// of a px for the lens and a quarter for the pages, which move further than their spring does.
function lensTolerance({ span, length }) {
  const travel = (pageTurn?.shift ?? 0) * (views.length - 1);
  return { position: 0.1, page: 0.25 * span / Math.max(travel, span), size: 0.1 / lensGrow, stretch: 0.1 / length };
}

// Pressed or released: the whole way, of the lens and of the pages that turn along with it, is worked out now and
// played by the compositor. If it was caught moving just now, the motion counts from that moment, so it carries
// straight on instead of standing still for the frame or two the browser needs to start an animation.
function playLens(state) {
  const { nav, springs } = state;
  const startTime = state.caught !== null && document.timeline.currentTime - state.caught < 100 ? state.caught : null;
  state.caught = null;
  if (!canAnimate(nav)) {
    placeLens(state);
    return;
  }
  // With no lens on show, only the well has to slide.
  const layers = nav.classList.contains("is-lensing") ? state.layers : state.layers.slice(0, 1);
  const turning = pageTurn?.lens === state;
  const target = lensLooks(state, Object.fromEntries(Object.entries(springs).map(([name, spring]) => [name, spring.target])));
  state.layers.forEach((layer, index) => Object.assign(layer.style, target[index]));
  state.animated = true;
  state.playing = playSprings(springs, lensTolerance(state), [...layers, ...(turning ? views.map(({ page }) => page) : [])], (values) => [
    ...lensLooks(state, values).slice(0, layers.length),
    ...(turning ? views.map((_, index) => pageLook(state, index, values.page)) : []),
  ], startTime);
  if (!state.playing) {
    placeLens(state);
    return;
  }
  // On a device that has just been stuck, word that a motion is over may come after the next one has begun.
  const [first] = state.playing;
  first.addEventListener("finish", () => { if (first === state.playing?.[0]) placeLens(state); });
}

// The faster someone goes back and forth, sliding or tapping, the faster the pages follow, so that every turn
// really gets there. Notes when the lens turned round, and how long after the time before.
function noteTurn({ rhythm, span }, along, time) {
  const step = along - rhythm.furthest;
  if (step * rhythm.direction > 0) {
    rhythm.furthest = along;
  } else if (Math.abs(step) > span / (views.length - 1) / 4) {
    Object.assign(rhythm, { furthest: along, direction: Math.sign(step), time, took: time - rhythm.time });
  }
}

// Sends the page after the lens: at the usual pace, unless the turns come quicker than that.
function sendPage({ rhythm, springs: { page } }, along, response) {
  const turn = Math.max(rhythm.took, performance.now() - rhythm.time) / 1000;
  page.target = along;
  page.omega = 2 * Math.PI / Math.min(response, Math.max(turn * 1.3, 0.1));
}

// Only one of the bars is on show, and measuring the other would hold up the frame for nothing. It is measured
// when it appears.
const isShown = ({ nav }) => (nav === navigation) === wideLayout.matches;

function restLens(state) {
  if (state.drag || !isShown(state) || (!state.rects && !measureLens(state))) return;
  const index = Math.max(0, state.links.findIndex((link) => link.hasAttribute("aria-current")));
  const target = state.rects[index][state.axis] - state.rects[0][state.axis];
  const { position, page, size, stretch } = state.springs;
  if (state.playing && position.target === target && size.target === 0) return;
  catchLens(state);
  position.target = target;
  // The next turn starts from here, wherever the last one had got to.
  Object.assign(state.rhythm, { furthest: target, direction: 0 });
  sendPage(state, target, pageResponse.released);
  // Gentler from here on, but no slower than the page is already going, or it would shoot past.
  const left = target - page.value;
  const pace = page.velocity * Math.sign(left) / Math.max(Math.abs(left), 1);
  page.omega = Math.max(page.omega, pace);
  size.target = 0;
  stretch.target = 1;
  // A bar that has just appeared starts on its page instead of sliding in from the corner.
  if (!state.placed) placeLens(state);
  else playLens(state);
  state.placed = true;
}

// 選取框在 place 時，最靠近哪一頁。
function nearestPage({ rects, axis }, place) {
  const distances = rects.map((rect) => Math.abs(rect[axis] - place));
  return distances.indexOf(Math.min(...distances));
}

// The label that would open stays bright, as it was under the pointer before the press.
function markTarget(state, target) {
  state.drag.target = target;
  state.copies[1].forEach((copy, index) => copy.classList.toggle("is-target", index === target));
}

function followLens(state, event) {
  const { rects, axis, drag, springs } = state;
  const size = axis === "x" ? rects[0].w : rects[0].h;
  const pointerX = (event.clientX - state.left) / state.scale;
  const pointerY = (event.clientY - state.top) / state.scale;
  const pointer = axis === "x" ? pointerX : pointerY;
  const under = Math.min(Math.max(pointer - size / 2, rects[0][axis]), rects.at(-1)[axis]);
  const target = nearestPage(state, under);
  const glareAt = (position) => {
    const [x, y] = axis === "x" ? [position, rects[0].y] : [rects[0].x, position];
    const glareX = (pointerX - x - rects[0].w / 2) * state.lift[0];
    const glareY = (pointerY - y - rects[0].h / 2) * state.lift[1];
    state.glare.style.transform = `translate(${glareX.toFixed(1)}px, ${glareY.toFixed(1)}px)`;
  };
  if (state.playing) {
    // Pressed and not moved yet: the lens is on its way by itself, and a trembling finger changes nothing.
    if (!drag.moved && drag.target === target) {
      glareAt(rects[target][axis]);
      return;
    }
    catchLens(state);
  }
  markTarget(state, target);
  // Until the pointer really moves, the lens sits on the label that was pressed, not on the pointer, so
  // after a tap there is nothing left to put right.
  const position = drag.moved ? under : rects[target][axis];
  const along = position - rects[0][axis];
  if (!drag.following) {
    // The press, and the start of a slide: spring over from wherever the lens is.
    springs.position.target = along;
    drag.following = drag.moved;
  } else {
    // From then on the lens moves exactly as far as the pointer does; only what is left of the
    // way over is still sprung. Turning back before the lens has caught up must not push it off the end.
    const moved = springs.position.value + along - springs.position.target;
    springs.position.value = Math.min(Math.max(moved, 0), state.span);
    springs.position.target = along;
  }
  // 手指多快（每毫秒幾 px）：看最近 flickWindow 毫秒多一點總共走了多遠，短短一甩也量得準。
  const { trail } = drag;
  trail.push({ time: event.timeStamp, pointer });
  while (trail.length > 2 && event.timeStamp - trail[1].time >= flickWindow) trail.shift();
  drag.speed = (pointer - trail[0].pointer) / Math.max(event.timeStamp - trail[0].time, 1);
  drag.position = position;
  noteTurn(state, along, event.timeStamp);
  sendPage(state, along, drag.moved ? pageResponse.held : pageResponse.released);
  glareAt(position);
  if (!drag.moved) {
    playLens(state);
    return;
  }
  // Moving fast pulls the lens longer along the bar.
  if (!reduceMotion.matches) springs.stretch.target = 1 + Math.min(Math.abs(drag.speed) * 0.25, lensMaxStretch);
  followSprings(state);
  clearTimeout(state.relax);
  state.relax = setTimeout(() => {
    if (!state.drag) return;
    state.drag.speed = 0;
    springs.stretch.target = 1;
    followSprings(state);
  }, 100);
}

// 放開（time 是那一刻），或是被打斷（沒有 time）。
function endLens(state, time = null) {
  const { nav, drag } = state;
  if (!drag) return;
  const commit = time !== null && Boolean(state.rects);
  // 輕輕一甩也能換頁，不必拖過一半：看會滑到哪裡，離哪一頁近就開哪一頁。甩得再用力也只到旁邊那一頁。
  if (commit && drag.moved) {
    if (time - drag.trail.at(-1).time > flickWindow) drag.speed = 0;
    const flick = Math.abs(drag.speed) < flickSpeed ? 0 : drag.speed * flickReach;
    const passed = (drag.position - state.rects[0][state.axis]) / state.span * (views.length - 1);
    const target = nearestPage(state, drag.position + flick);
    markTarget(state, Math.min(Math.max(target, Math.floor(passed)), Math.ceil(passed)));
  }
  state.drag = null;
  clearTimeout(state.relax);
  catchLens(state);
  if (nav.hasPointerCapture(drag.pointerId)) nav.releasePointerCapture(drag.pointerId);
  nav.classList.remove("is-pressed");
  const view = views[drag.target];
  // The lens leaves the finger at the finger's speed, but not so fast that it would shoot past its page.
  const { position } = state.springs;
  const landing = commit ? state.rects[drag.target][state.axis] - state.rects[0][state.axis] : position.value;
  const limit = position.omega * Math.abs(landing - position.value);
  position.velocity = Math.min(Math.max(position.velocity + drag.speed * 1000, -limit), limit);
  if (commit) {
    // The browser may still send a click for this press; it would open a page a second time.
    lensClickGuardUntil = performance.now() + 600;
    if (view !== activeView) {
      if (pageTurn) landPageTurn(view);
      else openView(view);
      return;
    }
  }
  restLens(state);
  restoreAddress();
  // Sliding or quickly tapping away and back onto the open page leaves it as it was; a plain tap on it returns to
  // the top.
  if (commit && !drag.moved && !drag.back) returnToTop();
}

function createLens(nav, links) {
  const make = (className, ...children) => {
    const element = document.createElement("span");
    element.className = className;
    element.append(...children);
    return element;
  };
  const makeCopies = () => links.map((link) => {
    const copy = make("nav-lens-copy");
    copy.textContent = link.textContent;
    return copy;
  });
  const copies = [makeCopies(), makeCopies()];
  const well = make("nav-well");
  const lensRow = make("nav-lens-row", ...copies[0]);
  const glare = make("nav-lens-glare");
  const lens = make("nav-lens", make("nav-lens-view", lensRow));
  const glass = make("nav-glass", glare);
  const cutoutRow = make("nav-lens-row", ...copies[1]);
  const cutout = make("nav-cutout", cutoutRow);
  for (const element of [well, cutout, lens, glass]) element.setAttribute("aria-hidden", "true");
  nav.prepend(well, cutout, lens, glass);
  const filter = svgElement("filter", { id: "nav-lens-" + lensNavs.length });
  lensDefs.append(filter);
  nav.style.setProperty("--lens-filter", "url(#" + filter.id + ")");
  nav.classList.add("has-lens");
  const state = {
    nav, links, glare, copies, filter, layers: [well, lens, lensRow, cutout, cutoutRow, glass],
    springs: {
      position: createSpring(0, 0.34, 0.9, 0.1),
      page: createSpring(0, pageResponse.released, 1, 0.1),
      size: createSpring(0, 0.32, 1, 0.003),
      stretch: createSpring(1, 0.3, 1, 0.001),
    },
    rects: null, axis: "x", span: 0, length: 0, layoutKey: "", fieldKey: "", fieldTimer: 0, placed: false,
    drag: null, relax: 0, frame: 0, time: null, caught: null, playing: null, animated: false,
    // Back and forth along the bar: the furthest point since the last turn, which way, when, and how long after
    // the one before.
    rhythm: { furthest: 0, direction: 0, time: -Infinity, took: Infinity },
  };

  nav.addEventListener("pointerdown", (event) => {
    if (state.drag || !event.isPrimary || event.button !== 0) return;
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    if (!measureLens(state)) return;
    updateLensField(state);
    const start = state.axis === "x" ? event.clientX : event.clientY;
    state.drag = {
      pointerId: event.pointerId, start, moved: false, following: false, back: false, target: 0, speed: 0, trail: [],
    };
    try {
      nav.setPointerCapture(event.pointerId);
    } catch {
      // A pointer that is already gone can't be captured; the press still has to start and end cleanly.
    }
    catchLens(state);
    // Also when pressed again while the pages are still settling: the one that is leaving may be wanted back.
    if (canAnimate(nav)) {
      state.drag.back = cancelPageLanding();
      startPageTurn(state);
    }
    state.placed = true;
    nav.classList.remove("is-rehearsing");
    nav.classList.add("is-pressed", "is-lensing");
    state.springs.size.target = 1;
    followLens(state, event);
  });
  nav.addEventListener("pointermove", (event) => {
    const { drag } = state;
    if (!drag || event.pointerId !== drag.pointerId) return;
    const coordinate = state.axis === "x" ? event.clientX : event.clientY;
    if (Math.abs(coordinate - drag.start) > lensSlop) drag.moved = true;
    followLens(state, event);
  });
  nav.addEventListener("pointerup", (event) => {
    if (state.drag && event.pointerId === state.drag.pointerId) endLens(state, event.timeStamp);
  });
  nav.addEventListener("pointercancel", () => endLens(state));
  nav.addEventListener("lostpointercapture", () => endLens(state));
  nav.addEventListener("dragstart", (event) => event.preventDefault());
  // A long press would otherwise open the link menu in the middle of a slide.
  nav.addEventListener("contextmenu", (event) => {
    if (state.drag) event.preventDefault();
  });
  // Keyboard activation sends a click with detail 0, which always goes through.
  nav.addEventListener("click", (event) => {
    if (event.detail === 0 || performance.now() > lensClickGuardUntil) return;
    lensClickGuardUntil = 0;
    event.preventDefault();
    event.stopPropagation();
  }, true);
  // A bar that changes size keeps its selection in place rather than sliding it there.
  new ResizeObserver(() => {
    const { layoutKey } = state;
    if (!measureLens(state) || state.drag || (state.placed && layoutKey === state.layoutKey)) return;
    state.placed = false;
    restLens(state);
  }).observe(nav);
  lensNavs.push(state);
}

createLens(navigation, views.map((view) => view.link));
createLens(bottomNavigation, views.map((view) => view.mobileLink));

wideLayout.addEventListener("change", () => {
  for (const state of lensNavs) endLens(state);
  finishPageTurn();
  const previousNavigation = wideLayout.matches ? bottomNavigation : navigation;
  if (previousNavigation.contains(document.activeElement)) {
    const link = wideLayout.matches ? activeView.link : activeView.mobileLink;
    link.focus({ preventScroll: true });
  }
});
reduceMotion.addEventListener("change", () => {
  if (!reduceMotion.matches) return;
  for (const animation of runningAnimations) animation.cancel();
  for (const state of lensNavs) if (state.rects) placeLens(state);
});
showView(viewFromLocation());

// 手機頁首收合：版面一次換到定位，再從原來的位置滑過去。文字只平移；玻璃底板由舊的縮放淡出、
// 新的縮放淡入接手。全程只動位移、縮放和透明度，不重排也不重畫，捲動時不會卡。
const headerPlate = byId("header-plate");
const oldHeaderPlate = siteHeader.querySelector(".header-plate--old");
const headerParts = [headerPlate, brand, byId("model-state")];

function setHeaderCompact(compact) {
  if (siteHeader.classList.contains("is-compact") === compact) return;
  if (wideLayout.matches || !canAnimate(siteHeader)) {
    siteHeader.classList.toggle("is-compact", compact);
    return;
  }
  const measure = () => headerParts.map((part) => part.getBoundingClientRect());
  const before = measure();
  [oldHeaderPlate, ...headerParts].forEach(stopAnimations);
  siteHeader.classList.toggle("is-compact", compact);
  const after = measure();
  const [from, to] = [before[0], after[0]];
  const [scaleX, scaleY] = [to.width / from.width, to.height / from.height];
  Object.assign(oldHeaderPlate.style, {
    width: from.width + "px", height: from.height + "px", left: `calc(50% - ${from.width / 2}px)`,
  });
  oldHeaderPlate.hidden = false;
  // 新底板先蓋上來，舊的再退場，玻璃才不會中途變淡。
  animate(headerPlate, { opacity: [0, 1] }, "effects");
  animate(oldHeaderPlate, { opacity: [1, 0] }, "effects", { delay: 90, fill: "backwards" });
  animate(headerPlate, { transform: [`scale(${1 / scaleX}, ${1 / scaleY})`, "scale(1)"] }, "spatial");
  animate(oldHeaderPlate, { transform: ["scale(1)", `scale(${scaleX}, ${scaleY})`] }, "spatial")
    ?.addEventListener("finish", () => { oldHeaderPlate.hidden = true; });
  headerParts.slice(1).forEach((part, index) => {
    const [start, end] = [before[index + 1], after[index + 1]];
    animate(part, { translate: [`${start.left - end.left}px ${start.top - end.top}px`, "0 0"] }, "spatial");
  });
}

// 捲到哪裡了：top 是停在頁面最上面；passed 是已經捲過頁首該縮小的地方。
const scrolledTo = { top: true, passed: false };

function fitHeader({ top, passed }) {
  for (const bar of [siteHeader, bottomNavigation]) bar.classList.toggle("is-scrolled", !top);
  if (top) setHeaderCompact(false);
  else if (passed) setHeaderCompact(true);
}

const pageStart = byId("page-start");
const headerCollapseThreshold = byId("header-collapse-threshold");
const pageEnd = byId("page-end");
const pageEdges = new IntersectionObserver((entries) => {
  for (const { target, isIntersecting } of entries) {
    if (target === pageStart) scrolledTo.top = isIntersecting;
    else if (target === headerCollapseThreshold) scrolledTo.passed = !isIntersecting;
    else document.body.classList.toggle("can-scroll-down", !isIntersecting);
  }
  // 正要換到別頁時，頁首已經先照那一頁的樣子換好了。
  if (!pageTurn?.landing) fitHeader(scrolledTo);
});
pageEdges.observe(pageStart);
pageEdges.observe(headerCollapseThreshold);
pageEdges.observe(pageEnd);
