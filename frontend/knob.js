"use strict";

// 滑桿和圓環：拖的都是一顆球，兩邊有加減鈕。「指定落點」用來調強度和旋球，系統和公開網站共用。
// 號碼存在看不見的 <input type="range"> 裡，鍵盤和報讀軟體用的也是它；號碼一變就發出 input 事件，字由用的人自己寫。
// 手按的地方在網頁裡是它的 <label>：拖完之後，可以接著用方向鍵一號一號微調。

// 球用彈簧走（見 motion.js），兩個數字是大約花幾秒：拖著時球黏著手，手和球還有距離才用 held 補上；
// 放手、按加減鈕、用鍵盤時用 released 滑過去。從頭到尾是同一條彈簧，途中改去別的地方也從當下的速度接著走，不會一頓一頓。
const ballPace = { held: 0.18, released: 0.3 };
// 放手時球照手的速度多滑一段再慢慢停：手每毫秒走幾 px，扣掉 coastFrom 之後再滑 coastTime 毫秒。慢慢拖的就停在放手的地方。
const coastFrom = 0.3;
const coastTime = 100;
// 手停住超過這麼多毫秒才放開，就不算在滑。
const coastWindow = 50;
// 按下去之後移動超過這麼多 px 才算在拖，手抖一下不算。
const dragSlop = { mouse: 2, touch: 10 };

// 滑桿和圓環共用的部分。root 裡有號碼、球和加減鈕，area 是手可以按的地方，其餘由滑桿和圓環各自說明：
//   measure(area 的寬, 球的寬) 在手按下去的那一刻叫一次，回傳 locate(x, y) 手在 area 裡的哪個位置，看不出來就是 null，
//   和 pixel 走一個 px 是多少；still 是離多近就算到了；
//   apart(to, from) 從 from 到 to 差多少；limit(place) 不能超出兩端；rest(place) 手拖到 place 時球停在哪裡；
//   placeOf(number)、numberAt(place) 號碼和位置互換；draw(place) 把球畫在那裡；
//   loops 是最後一號的下一號會不會回到第一號；scrolls 是手指往上下滑時要讓網頁捲動。
function createKnob(root, area, {
  measure, still, placeOf, numberAt, draw, apart = (to, from) => to - from, limit = (place) => place, rest = limit,
  loops = false, scrolls = false,
}) {
  const knob = root.querySelector("input");
  const ball = root.querySelector(".knob-ball");
  const spring = createSpring(placeOf(knob.valueAsNumber), ballPace.released, 1, still);
  let frame = 0;
  let last = 0;
  // 手按著的時候：x、y、slop 和 byFinger 是怎麼按下去的；left、top、locate 和 pixel 是那一刻量的，拖動時就不必每一步都再問版面；
  // grip 是按在球上時手和球差多少，之後一直差這麼多，球才不會跳；
  // live 是已經算在拖了；hand 是手上一次拖到哪裡，球那時候沒有跟在手底下就是 null；trail 是最近幾次的時刻和位置，用來算手的速度。
  let drag = null;

  function step(now) {
    Object.assign(spring, springAt(spring, Math.min(Math.max(now - last, 0), 64) / 1000));
    last = Math.max(now, last);
    const arrived = springResting(spring, spring);
    if (arrived) Object.assign(spring, { value: spring.target, velocity: 0 });
    draw(spring.value);
    frame = arrived ? 0 : requestAnimationFrame(step);
    // 真的停了才從那一層放回來：在動的時候不必重畫，停下來邊緣才清楚。
    if (arrived && !drag) root.classList.remove("is-rolling");
  }

  // 讓球往 place 去。moved 是手剛才移動了多少：球先跟著走這麼多，不必等彈簧。
  function go(place, pace, moved = 0) {
    Object.assign(spring, { value: limit(spring.value + moved), target: place, omega: 2 * Math.PI / pace });
    if (!canAnimate(area)) {
      Object.assign(spring, { value: place, velocity: 0 });
      draw(place);
    } else if (!frame) {
      root.classList.add("is-rolling");
      last = performance.now();
      frame = requestAnimationFrame(step);
    }
  }

  // place 離 from 最近的寫法：圓環轉過一圈還是同一點，從比較近的那一邊過去。
  const near = (place, from) => limit(from + apart(place, from));

  function setNumber(number) {
    if (number === knob.valueAsNumber) return;
    knob.value = number;
    knob.dispatchEvent(new Event("input", { bubbles: true }));
  }

  // 加減鈕和鍵盤換的號碼，球滑過去；手拖出來的號碼，球已經在那裡。
  knob.addEventListener("input", () => {
    if (!drag) go(near(placeOf(knob.valueAsNumber), spring.target), ballPace.released);
  });

  // ---- 用手拖 ----

  function follow(event) {
    drag.live = true;
    const at = drag.locate(event.pageX - drag.left, event.pageY - drag.top);
    if (at === null) {
      Object.assign(drag, { hand: null, trail: [] });
      return;
    }
    const hand = near(at - drag.grip, spring.target);
    const place = rest(hand);
    // 被吸住的時候不跟著手，只讓彈簧拉過去，才不會在那裡抖。
    const free = place === hand;
    go(place, ballPace.held, free && drag.hand !== null ? hand - drag.hand : 0);
    drag.hand = free ? hand : null;
    drag.trail.push({ time: event.timeStamp, hand });
    while (drag.trail.length > 2 && event.timeStamp - drag.trail[1].time >= coastWindow) drag.trail.shift();
    setNumber(numberAt(place));
  }

  // 放手時手每毫秒走多少。time 是放手的時刻；被打斷就沒有 time，當成停住。
  function letGoSpeed(trail, time) {
    const [first, latest] = [trail[0], trail.at(-1)];
    if (time === undefined || trail.length < 2 || time - latest.time > coastWindow) return 0;
    return (latest.hand - first.hand) / Math.max(latest.time - first.time, 1);
  }

  function letGo(time) {
    if (!drag) return;
    const speed = letGoSpeed(drag.trail, time);
    const coast = Math.sign(speed) * Math.max(Math.abs(speed) - coastFrom * drag.pixel, 0) * coastTime;
    const { live } = drag;
    drag = null;
    area.classList.remove("is-held");
    const goal = limit(spring.target + coast);
    if (live) setNumber(numberAt(rest(goal)));
    const place = near(placeOf(knob.valueAsNumber), goal);
    go(place, ballPace.released);
    // 彈簧的快慢剛好讓球從手的速度一路減到停，不會衝過頭，也不會先頓一下。
    const left = place - spring.value;
    if (!coast || left * speed <= 0) return;
    spring.omega = Math.min(speed * 1000 / left, 2 * Math.PI / ballPace.held);
    spring.velocity = spring.omega * left;
  }

  area.addEventListener("pointerdown", (event) => {
    if (!event.isPrimary || event.button !== 0) return;
    const { left, top, width } = boxOf(area);
    const { locate, pixel } = measure(width, ball.offsetWidth);
    const at = locate(event.clientX - left, event.clientY - top);
    if (at === null) return;
    const byFinger = event.pointerType === "touch";
    const gap = apart(at, spring.value);
    const onBall = Math.abs(gap) < (ball.offsetWidth / 2 + (byFinger ? 8 : 0)) * pixel;
    area.setPointerCapture(event.pointerId);
    area.classList.add("is-held");
    drag = {
      x: event.clientX, y: event.clientY, slop: byFinger ? dragSlop.touch : dragSlop.mouse, byFinger,
      left: left + window.scrollX, top: top + window.scrollY, locate, pixel,
      onBall, grip: onBall ? gap : 0, live: false, hand: null, trail: [],
    };
    if (onBall) {
      // 球滑到一半被按住，就停在手底下。
      spring.velocity = 0;
      go(spring.value, ballPace.held);
    } else if (!byFinger || !scrolls) {
      // 按在別的地方，球馬上滑過來。手指按在滑桿上可能是要捲動網頁：等他往旁邊拖，或是沒移動就放開，才算數。
      follow(event);
    }
  });

  area.addEventListener("pointermove", (event) => {
    if (!drag || !area.hasPointerCapture(event.pointerId)) return;
    const across = Math.abs(event.clientX - drag.x);
    const down = Math.abs(event.clientY - drag.y);
    const scrolling = drag.byFinger && scrolls && across <= down;
    if (drag.live || (Math.hypot(across, down) >= drag.slop && !scrolling)) follow(event);
  });

  area.addEventListener("pointerup", (event) => {
    if (!drag) return;
    const tapped = !drag.live && !drag.onBall && Math.hypot(event.clientX - drag.x, event.clientY - drag.y) < drag.slop;
    if (tapped) follow(event);
    letGo(event.timeStamp);
  });
  area.addEventListener("lostpointercapture", () => letGo());

  // ---- 加減鈕 ----

  // 按一下差一號，按住就一直走。圓環的最後一號再加就回到第一號；滑桿到頂就停。
  function stepBy(step) {
    const count = Number(knob.max);
    const next = knob.valueAsNumber + step;
    setNumber(loops ? (next + count - 1) % count + 1 : Math.min(Math.max(next, 1), count));
  }

  for (const button of root.querySelectorAll(".step")) {
    let repeating = 0;
    let stepped = false;
    const press = (wait) => {
      // 按著的時候換到別頁就停。
      if (button.closest("[hidden]")) return;
      stepped = true;
      stepBy(Number(button.value));
      repeating = setTimeout(press, wait, 70);
    };
    button.addEventListener("pointerdown", (event) => {
      if (!event.isPrimary || event.button !== 0) return;
      button.setPointerCapture(event.pointerId);
      stepped = false;
      // 手指按下去可能是要捲動網頁，所以放開才算按一下；按住不動就開始一直走。
      if (event.pointerType === "touch") repeating = setTimeout(press, 400, 70);
      else press(400);
    });
    button.addEventListener("lostpointercapture", () => clearTimeout(repeating));
    // 報讀軟體按的時候只有 click，沒有按下和放開。
    button.addEventListener("click", ({ detail }) => {
      if (!detail || !stepped) stepBy(Number(button.value));
    });
  }

  draw(spring.value);
}

// 滑桿：位置從左邊的 0 到右邊的 1。回傳的 at(number) 是那一號在 CSS 裡的位移，給旁邊的記號用。
function createSlider(root) {
  const lane = root.querySelector(".slider-lane");
  const knob = lane.querySelector("input");
  const ball = lane.querySelector(".knob-ball");
  // 球，和亮起來的那一段軌道，一起走。
  const arms = [ball.parentElement, lane.querySelector(".slider-rail > .slider-arm")];
  const steps = knob.max - 1;
  const placeOf = (number) => (number - 1) / steps;
  const shift = (place) => (place * 100).toFixed(3) + "%";
  createKnob(root, lane, {
    placeOf,
    numberAt: (place) => Math.round(place * steps) + 1,
    limit: (place) => Math.min(Math.max(place, 0), 1),
    measure(width, size) {
      const pixel = 1 / (width - size);
      return { pixel, locate: (x) => (x - size / 2) * pixel };
    },
    still: 0.0003,
    draw(place) {
      for (const arm of arms) arm.style.translate = shift(place);
    },
    scrolls: true,
  });
  return { at: (number) => shift(placeOf(number)) };
}

// 圓環：位置是角度，1 號在正上方，順時針每一號差 degrees 度。離正上、正左、正下、正右 snap 度以內就吸過去，
// 不然只有一號寬的正上旋很難轉到。回傳的 at(number) 和滑桿一樣。
function createDial(root, { degrees, snap }) {
  const rim = root.querySelector(".dial-rim");
  const count = Number(root.querySelector("input").max);
  const arm = root.querySelector(".knob-ball").parentElement;
  const placeOf = (number) => (number - 1) * degrees;
  const turn = (place) => place.toFixed(2) + "deg";
  createKnob(root, rim, {
    placeOf,
    // 最後一號再過去、還不到第一號的那一小段，算最後一號。
    numberAt: (place) => Math.min(Math.round((place % 360 + 360) % 360 / degrees) % (360 / degrees) + 1, count),
    apart: (to, from) => ((to - from) % 360 + 540) % 360 - 180,
    rest(place) {
      const straight = Math.round(place / 90) * 90;
      return Math.abs(place - straight) < snap ? straight : place;
    },
    measure(width) {
      const locate = (x, y) => {
        const across = x - width / 2;
        const down = y - width / 2;
        // 太靠近圓心時，手抖一下角度就差很多，不算。
        return Math.hypot(across, down) < width / 8 ? null : Math.atan2(across, -down) * 180 / Math.PI;
      };
      return { locate, pixel: 360 / (Math.PI * arm.offsetWidth) };
    },
    still: 0.05,
    draw(place) {
      arm.style.rotate = turn(place);
    },
    loops: true,
  });
  return { at: (number) => turn(placeOf(number)) };
}
