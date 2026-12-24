"""用物理公式模擬球路，把「這組參數大概落在哪」算成模型的輸入特徵。

發球機有兩種球路：仰角低的球先彈己方桌面再過網，仰角高的球直接過網，交界處落點會突然跳很遠。
只看四參數的模型看不出這條斷層，模擬球路就能分辨。模擬分成兩段：

1. 出球：四參數決定球飛出時的上下角度、左右角度、球速、轉速和旋轉軸（見 launch_terms）。
2. 飛行：重力、空氣阻力、旋球弧線（馬格努斯力），以及己方桌面的彈跳與摩擦（見 fly）。

出球的五個量隨參數怎麼變、機台擺在哪裡、空氣阻力多大，共 100 個未知數，由實測資料估計（見 fit_trajectory）。
這 100 個數字合起來就是程式裡的 physics。

每個未知數的起始值來自 2026-12-24 的研究。它只負責指出該從哪裡開始找：只給手冊上的數值會找錯地方，
沒測過的參數猜中同一格會從 61.9% 掉到 51.2%。它也沒有偷看考卷：改成每一折只用教材自己推出起始值，成績一樣。
"""

import os
from concurrent.futures.process import BrokenProcessPool

import numpy as np
from joblib import Parallel, delayed
from threadpoolctl import threadpool_limits


# 桌面尺寸（公尺）：網子在 1.37，對方桌面沿 X、Y 各切成五格。
NET, NET_HEIGHT, BALL_RADIUS = 1.37, 0.1525, 0.02
CELL_LENGTH, CELL_WIDTH = 1.37 / 5, 1.525 / 5
GRAVITY = 9.81
TIME_STEP, MAX_TIME = 0.015, 1.6

# 不隨四參數改變的 16 個未知數：（起始值, 合理的變動幅度）。x 朝對方桌、y 朝接球者右手邊、z 朝上，單位是公尺和秒。
MACHINE = {
    "pivot_z": (0.30, 0.10),        # 出球管轉軸的高度
    "pivot_x": (-0.15, 0.20),       # 轉軸的前後位置，0 是己方桌緣
    "pivot_y": (0.0, 0.05),         # 轉軸的左右位置，0 是桌子中線
    "barrel": (0.15, 0.10),         # 轉軸到出球口的長度
    "offset": (0.0, 0.03),          # 出球口偏離管軸多少
    "drag": (0.15, 0.04),           # 空氣阻力
    "drag_spin": (0.0, 0.3),        # 轉得越快，阻力增加多少
    "lift": (0.12, 0.05),           # 旋球弧線
    "lift_limit": (0.7, 0.4),       # 轉速高到一個程度後，弧線不再等比例變大
    "bounce": (0.90, 0.05),         # 桌面彈性
    "bounce_speed": (0.0, 0.04),    # 撞得越快，彈性改變多少
    "bounce_slip": (0.0, 0.1),      # 擦著桌面滑得越快，彈性改變多少
    "friction": (0.25, 0.08),       # 桌面摩擦
    "grip": (0.4, 0.05),            # 摩擦最多能抵消多少滑動
    "gyro": (0.0, 0.2),             # 像子彈那樣繞著前進方向轉的比例
    "gyro_side": (0.0, 0.2),        # 上面的比例隨側旋改變多少
}
AIR = ("drag", "drag_spin", "lift", "lift_limit")
TABLE = ("bounce", "bounce_speed", "bounce_slip", "friction", "grip")

# 各強度大約的球速（公尺／秒），中間用直線連接。這只是起點，實際快多少由 launch_terms 的係數修正。
USUAL_SPEED = ((1, 10, 20, 30, 40, 50, 65, 99), (3.9, 4.8, 5.6, 6.4, 7.2, 8.4, 10.8, 17.0))
# 仰角、強度不一定是等比例變化，所以在這些刻度各給一個修正值，中間用直線連接。
ANGLE_KNOTS = (1, 4, 8, 12, 16, 20, 24, 28)
STRENGTH_KNOTS = (1, 5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 57, 65, 80, 99)

FLIGHT_FEATURES = (
    "模擬 X", "模擬 Y", "過網高度", "是否先彈己方桌", "第一次觸桌位置", "落地前進速度", "落地下墜速度", "飛行時間",
)

# 太短、太長的無效球也能當估計的線索。擦網球說不準是哪一種，不使用。
TOO_SHORT = {"未過網"}
TOO_LONG = {"飛出台面", "碰桌後彈出"}

# 設定組數太少時估不準，直接用起始值。
MIN_SETTINGS = 60
# 落點和過網高度差多少算「差一份」；一份約等於正常發球的散布。
LANDING_UNIT, HEIGHT_UNIT = 0.35, 0.03
# 差很多份的球影響力有上限，少數離譜的球不會帶偏整體估計。
GAP_LIMIT = 9.0
# 未知數離起始值太遠時的懲罰，避免跑到不合理的數值；資料越多，懲罰的影響越小。
PRIOR = 0.3
MAX_ROUNDS, SMALL_GAIN = 60, 1e-4
# 最多同時估計幾批。只用一部分處理器，訓練時電腦還能做別的事。
WORKERS = max(1, min(4, (os.cpu_count() or 1) // 4))


# ---- 出球 ----

def bumps(values, knots):
    """每個刻度一欄：在該刻度是 1，往兩旁的刻度直線降到 0。"""
    return [np.interp(values, knots, row) for row in np.eye(len(knots))]


def launch_terms(settings):
    """出球的五個量各由哪些項目加總。回傳五組（固定的部分, [（數值, 起始係數, 係數合理的變動幅度）, …]）。

    依序是上下角度（度）、左右角度（度）、球速（取對數）、轉速（弧度／秒，取對數）、旋轉軸（度）。
    旋球圓盤轉動時出球管會跟著歪一點，球速也會略為改變，所以每個量都有圓盤角度的項目。
    """
    angle, position, dial, strength = np.asarray(settings, dtype=float).T
    turn = np.radians((dial - 1) * 6)
    cos, sin, cos2, sin2 = np.cos(turn), np.sin(turn), np.cos(2 * turn), np.sin(2 * turn)
    usual = np.interp(strength, *USUAL_SPEED)
    # 仰角、左右、球速換成大約 −1～1，各項係數的大小才好比較。
    up, across, fast = (angle - 14.5) / 13.5, (position - 5) / 4, (usual - 6) / 2.5
    one = np.ones_like(turn)

    pitch = [
        (one, 0, 5), (angle - 14.5, 1.5, 0.3), (cos, 0, 2), (sin, 0, 2), (cos * fast, 0, 1), (sin * fast, 0, 1),
        (across, 0, 1), ((6 / usual) ** 2 - 1, 0, 1.5), (up ** 2 - 0.33, 0, 2),
        *((bump, 0, 0.7) for bump in bumps(angle, ANGLE_KNOTS)),
        (cos2, 0, 0.5), (sin2, 0, 0.5), (cos * up, 0, 0.7), (sin * up, 0, 0.7), (up * across, 0, 0.7),
    ]
    yaw = [
        (one, 0, 3), (position - 5, 4.3, 0.6), (cos, 0, 2), (sin, 0, 2), (cos * fast, 0, 1), (sin * fast, 0, 1),
        (up, 0, 1), (across ** 2 - 0.4, 0, 1), (across ** 3 - 0.6 * across, 0, 1.5),
        *(((position == number).astype(float), 0, 0.5) for number in range(1, 10)),
        (cos2, 0, 0.5), (sin2, 0, 0.5), (cos * up, 0, 0.7), (sin * up, 0, 0.7), (up * across, 0, 0.7),
        (fast, 0, 0.5), (across * fast, 0, 0.5),
    ]
    speed = [
        *((bump, 0, 0.15) for bump in bumps(strength, STRENGTH_KNOTS)), (cos, 0, 0.05), (sin, 0, 0.05), (up, 0, 0.05),
        (cos * fast, 0, 0.03), (sin * fast, 0, 0.03), (cos2, 0, 0.02), (sin2, 0, 0.02),
        (cos * up, 0, 0.02), (sin * up, 0, 0.02),
    ]
    spin = [
        (one, np.log(210), 0.4), (fast, 0.25, 0.2), (fast ** 2 - 1, 0, 0.1), (cos, 0, 0.1), (sin, 0, 0.1),
        (cos2, 0, 0.05), (sin2, 0, 0.05),
    ]
    axis = [(one, 6, 8), (cos, 0, 3), (sin, 0, 3), (cos2, 0, 2), (sin2, 0, 2), (fast, 0, 3)]
    return [(0, pitch), (0, yaw), (np.log(usual), speed), (0, spin), ((dial - 1) * 6, axis)]


# 全部未知數排成一列：先是出球五個量的係數，最後是 MACHINE。
LAUNCH = [terms for _, terms in launch_terms([(1, 1, 1, 1)])]
SPLITS = np.cumsum([len(terms) for terms in LAUNCH])
START, SCALE = np.array([
    *(term[1:] for terms in LAUNCH for term in terms), *MACHINE.values(),
], dtype=float).T


def launch(physics, terms):
    """五個出球量，每列一個、每欄一組設定。

    刻意逐項相加：同一組設定單獨算、和其他設定一起算，結果才會一模一樣（矩陣相乘的加總順序會隨筆數改變）。
    """
    amounts = []
    for coefficients, (amount, items) in zip(np.split(physics, SPLITS)[:-1], terms, strict=True):
        for coefficient, (values, _, _) in zip(coefficients, items, strict=True):
            amount = amount + coefficient * values
        amounts.append(amount)
    return np.stack(amounts)


# ---- 飛行 ----

def air_force(velocity, spin, drag, drag_spin, lift, lift_limit):
    """重力、空氣阻力與旋球弧線造成的加速度。"""
    vx, vy, vz = velocity
    wx, wy, wz = spin
    speed = np.sqrt(vx * vx + vy * vy + vz * vz) + 1e-9
    # 旋轉比：球皮轉動的速度是球速的幾倍，桌球發球機約 0.6。
    ratio = BALL_RADIUS * np.sqrt(wx * wx + wy * wy + wz * wz) / speed
    slowdown = drag * speed * (1 + drag_spin * (ratio - 0.6))
    curve = lift * BALL_RADIUS / (ratio + lift_limit)
    return (
        curve * (wy * vz - wz * vy) - slowdown * vx,
        curve * (wz * vx - wx * vz) - slowdown * vy,
        curve * (wx * vy - wy * vx) - slowdown * vz - GRAVITY,
    )


def fly(launches, machine):
    """從出球一路算到落地，每列是一顆球的 FLIGHT_FEATURES。machine 的每個值可以是單一數字，或每顆球各一個。"""
    pitch, yaw, axis = np.radians(launches[[0, 1, 4]])
    speed, rate = np.exp(launches[[2, 3]])
    top, side = rate * np.cos(axis), -rate * np.sin(axis)
    gyro = rate * (machine["gyro"] + machine["gyro_side"] * np.sin(axis))
    ahead, rise = np.cos(pitch), np.sin(pitch)
    reach = machine["barrel"] * ahead - machine["offset"] * rise
    # 每欄是一顆球：位置、速度、角速度，以及飛行和彈跳用到的係數。
    state = np.stack([np.broadcast_to(value, speed.shape) for value in (
        machine["pivot_x"] + reach * np.cos(yaw), machine["pivot_y"] + reach * np.sin(yaw),
        machine["pivot_z"] + machine["barrel"] * rise + machine["offset"] * ahead,
        speed * ahead * np.cos(yaw), speed * ahead * np.sin(yaw), speed * rise,
        -top * np.sin(yaw) - side * rise * np.cos(yaw) + gyro * ahead * np.cos(yaw),
        top * np.cos(yaw) - side * rise * np.sin(yaw) + gyro * ahead * np.sin(yaw), side * ahead + gyro * rise,
        *(machine[name] for name in (*AIR, *TABLE)),
    )]).astype(float)
    balls = speed.size
    flying = np.arange(balls)
    landing_x, landing_y, net_height, first_touch, forward, falling, duration = np.full((7, balls), np.nan)
    bounced = np.zeros(balls, dtype=bool)

    for step in range(int(MAX_TIME / TIME_STEP)):
        place, velocity, spin = state[:3], state[3:6], state[6:9]
        air, table = state[9:9 + len(AIR)], state[9 + len(AIR):]
        # 先用半步後的速度估計受力，再走完整步（中點法），步長不用切得很細就夠準。
        halfway = velocity + TIME_STEP / 2 * np.stack(air_force(velocity, spin, *air))
        force = np.stack(air_force(halfway, spin, *air))
        after = place + TIME_STEP * (velocity + TIME_STEP / 2 * force)
        velocity_after = velocity + TIME_STEP * force

        crossing = np.flatnonzero((place[0] < NET) & (after[0] >= NET))
        if crossing.size:
            part = (NET - place[0, crossing]) / (after[0, crossing] - place[0, crossing]) * TIME_STEP
            net_height[flying[crossing]] = (
                place[2, crossing] + velocity[2, crossing] * part + force[2, crossing] * part * part / 2
            )

        touching = np.flatnonzero((after[2] < BALL_RADIUS) & (velocity_after[2] < 0))
        if touching.size:
            # 這一步的第幾秒碰到桌面：解高度的二次方程式。
            pull, drop, height = force[2, touching] / 2, velocity[2, touching], place[2, touching] - BALL_RADIUS
            root = np.sqrt(np.maximum(drop * drop - 4 * pull * height, 0))
            part = np.clip((-drop - root) / (2 * pull), 0, TIME_STEP)
            touch = place[:2, touching] + velocity[:2, touching] * part + force[:2, touching] * part * part / 2
            impact = velocity[:, touching] + force[:, touching] * part
            ids = flying[touching]
            first_touch[ids] = np.where(np.isnan(first_touch[ids]), touch[0], first_touch[ids])
            # 己方桌面只能彈一次；彈第二次、或已到對方那側，都算落地。
            rebound = (touch[0] > 0) & (touch[0] < NET) & ~bounced[ids]
            landed = ids[~rebound]
            landing_x[landed], landing_y[landed] = touch[:, ~rebound]
            forward[landed], falling[landed] = impact[0, ~rebound], impact[2, ~rebound]
            duration[landed] = step * TIME_STEP + part[~rebound]

            own = touching[rebound]
            if own.size:
                bounced[ids[rebound]] = True
                left = TIME_STEP - part[rebound]
                leaving = bounce(impact[:, rebound], spin, own, *table[:, own])
                # 彈起後，這一步剩下的時間也要算空氣力，否則步長切在哪裡會影響落點。
                force_after = np.stack(air_force(leaving, spin[:, own], *air[:, own]))
                velocity_after[:, own] = leaving + force_after * left
                travelled = leaving * left + force_after * left * left / 2
                after[:2, own] = touch[:, rebound] + travelled[:2]
                after[2, own] = np.maximum(BALL_RADIUS + travelled[2], BALL_RADIUS + 1e-5)
        state[:3], state[3:6] = after, velocity_after
        if touching.size:
            # 落地的球不必再算，移出計算可省下一半以上時間。
            airborne = np.ones(flying.size, dtype=bool)
            airborne[touching[~rebound]] = False
            state, flying = state[:, airborne], flying[airborne]
            if not flying.size:
                break

    # 時間到還沒落地的球（極高吊球）以最後位置代表。
    landing_x[flying], landing_y[flying] = state[:2]
    forward[flying], falling[flying], duration[flying] = state[3], state[5], MAX_TIME
    return np.column_stack([
        np.clip((landing_x - NET) / CELL_LENGTH + 0.5, -6, 14), np.clip(landing_y / CELL_WIDTH + 3, -4, 10),
        np.where(np.isnan(net_height), -0.3, net_height), bounced,
        np.where(np.isnan(first_touch), landing_x, first_touch), forward, falling, duration,
    ])


def bounce(impact, spin, own, bounciness, bounce_speed, bounce_slip, friction, grip):
    """彈一次桌面：回傳彈起後的速度，並直接改變 spin 裡這些球（own）的旋轉。

    桌面摩擦讓球速和旋轉互相影響：上旋彈起後加速，下旋彈起後減速。
    """
    slip_x = impact[0] - BALL_RADIUS * spin[1, own]
    slip_y = impact[1] + BALL_RADIUS * spin[0, own]
    slip = np.sqrt(slip_x * slip_x + slip_y * slip_y) + 1e-9
    hit = -impact[2]
    rebound = np.clip(bounciness + bounce_speed * (hit - 2.7) + bounce_slip * (slip / 10 - 0.6), 0.4, 1.1)
    # 滑得慢時摩擦足以抵消大部分滑動（grip），滑得快時摩擦力有上限（friction）。
    stopped = np.minimum(np.clip(grip, 0, 1), np.maximum(friction, 0) * (1 + rebound) * hit / slip)
    spin[1, own] += 1.5 * stopped * slip_x / BALL_RADIUS
    spin[0, own] -= 1.5 * stopped * slip_y / BALL_RADIUS
    return np.stack((impact[0] - stopped * slip_x, impact[1] - stopped * slip_y, rebound * hit))


def machine_values(physics):
    return dict(zip(MACHINE, physics[SPLITS[-1]:], strict=True))


def simulate(physics, settings):
    """模擬每組發球設定的球路，每列是一組設定的 FLIGHT_FEATURES。"""
    return fly(launch(physics, launch_terms(settings)), machine_values(physics))


# ---- 由實測資料估計未知數 ----

def summarize_settings(balls):
    """每組四參數一列：有效球平均落點、有效比例、太短比例、太長比例。"""
    settings, groups = np.unique([ball.parameters for ball in balls], axis=0, return_inverse=True)
    groups = groups.ravel()
    landings = np.asarray([ball.landing for ball in balls], dtype=float)
    reasons = [ball.raw_landing.strip() for ball in balls]
    count = np.bincount(groups)
    valid = landings[:, 0] > 0
    valid_count = np.bincount(groups, valid)
    means = [np.bincount(groups, landings[:, axis] * valid) / np.maximum(valid_count, 1) for axis in range(2)]
    short, long = (
        np.bincount(groups, [reason in labels for reason in reasons]) / count for labels in (TOO_SHORT, TOO_LONG)
    )
    return settings, np.stack([*means, valid_count / count, short, long])


def gaps(flights, observed):
    """模擬與實測差幾份，每組設定五個數字：前後、左右、有效球該過網、太短的球該不過網、太長的球該出界。"""
    x, y, net_height = flights[..., 0], flights[..., 1], flights[..., 2]
    mean_x, mean_y, valid, short, long = observed
    inside = np.minimum(np.minimum(5.3 - x, y - 0.7), 5.3 - y)
    return np.stack([
        np.sqrt(valid) * (x - mean_x) / LANDING_UNIT,
        np.sqrt(valid) * (y - mean_y) / LANDING_UNIT,
        np.sqrt(valid / 2) * np.maximum(NET_HEIGHT - net_height, 0) / HEIGHT_UNIT,
        np.sqrt(short / 2) * np.maximum(net_height - NET_HEIGHT - BALL_RADIUS, 0) / HEIGHT_UNIT,
        np.sqrt(long / 2) * np.maximum(inside, 0) / LANDING_UNIT,
    ], axis=-1)


def mismatch(physics, terms, observed):
    """模擬與實測的整體差距，加上離起始值太遠的懲罰；越小越好。算到爆掉的解記為無限大，不會被選中。"""
    with np.errstate(divide="ignore", over="ignore", invalid="ignore"):
        squares = gaps(fly(launch(physics, terms), machine_values(physics)), observed) ** 2
        total = (squares / (1 + squares / GAP_LIMIT)).sum() + PRIOR * (((physics - START) / SCALE) ** 2).sum()
    return total if np.isfinite(total) else np.inf


# 量斜率時，五個出球量和各個 MACHINE 值要變動多少。
LAUNCH_NUDGES = np.array([0.15, 0.15, 0.01, 0.04, 1.0])
MACHINE_NUDGES = 0.02 * SCALE[SPLITS[-1]:]
# 斜率大到不合理，代表變動剛好讓球跨過兩種球路的斷層，這一格就不參考。
LAUNCH_SLOPE_LIMITS = np.array([15, 15, 200, 60, 4.0])
MACHINE_SLOPE_LIMIT = 25
# 一次一起模擬幾種變動；陣列小一點，算起來反而快。
NUDGE_BATCH = 6


def slopes(physics, terms, observed):
    """目前的差距，以及每個未知數變動「一個合理幅度」時，差距會改變多少。

    係數只透過五個出球量影響球路，所以先量五個出球量的斜率，再乘上各項的數值，不必為每個係數重新模擬。
    """
    launches, machine = launch(physics, terms), physics[SPLITS[-1]:]
    trials = [(launches, machine)]
    for row, nudge in enumerate(LAUNCH_NUDGES):
        shift = np.zeros((len(launches), 1))
        shift[row] = nudge
        trials += [(launches + shift, machine), (launches - shift, machine)]
    for shift in np.diag(MACHINE_NUDGES):
        trials += [(launches, machine + shift), (launches, machine - shift)]

    count, results = launches.shape[1], []
    for start in range(0, len(trials), NUDGE_BATCH):
        batch = trials[start:start + NUDGE_BATCH]
        flights = fly(
            np.concatenate([amounts for amounts, _ in batch], axis=1),
            dict(zip(MACHINE, np.repeat([values for _, values in batch], count, axis=0).T, strict=True)),
        )
        results.append(flights.reshape(len(batch), count, -1))
    results = gaps(np.concatenate(results), observed)

    current, higher, lower = results[0], results[1::2], results[2::2]
    kinds = len(LAUNCH_NUDGES)
    by_launch = (higher[:kinds] - lower[:kinds]) / (2 * LAUNCH_NUDGES[:, None, None])
    by_launch[~(np.abs(by_launch) <= LAUNCH_SLOPE_LIMITS[:, None, None])] = 0
    by_machine = (higher[kinds:] - lower[kinds:]) / (2 * 0.02)
    by_machine[~(np.abs(by_machine) <= MACHINE_SLOPE_LIMIT)] = 0
    return current, np.concatenate([
        *(np.stack([scale * values[:, None] * slope for values, _, scale in items])
          for (_, items), slope in zip(terms, by_launch, strict=True)),
        by_machine,
    ])


# 固定用單執行緒做矩陣運算：執行緒數不同，加總順序就不同，同一批球會估出略有出入的結果。
@threadpool_limits.wrap(limits=1)
def fit_trajectory(balls):
    """由實測球（含無效球）估計全部未知數。只能傳入教材球，考卷的四參數組不可混入。

    每一輪先量斜率，算出往哪裡走差距會變小，走過去再重來一輪，直到幾乎不再進步（Levenberg–Marquardt 法）。
    """
    settings, observed = summarize_settings(balls)
    physics = START.copy()
    if len(settings) < MIN_SETTINGS:
        return physics

    terms = launch_terms(settings)
    best, caution = mismatch(physics, terms, observed), 1.0
    for _ in range(MAX_ROUNDS):
        current, slope = slopes(physics, terms, observed)
        # 差距很大的球影響力調小，和 mismatch 的上限一致。
        weights = 1 / (1 + current ** 2 / GAP_LIMIT) ** 2
        slope = slope.reshape(len(START), -1)
        weighted = slope * weights.ravel()
        steepness = weighted @ slope.T + PRIOR * np.eye(len(START))
        downhill = -(weighted @ current.ravel() + PRIOR * (physics - START) / SCALE)
        gain = 0
        # caution 越大，步伐越小、越保守；三種步伐都試，都沒有變好就再保守一點。
        for _ in range(8):
            trials = []
            for level in (caution * 0.1, caution, caution * 10):
                move = np.linalg.solve(steepness + level * np.diag(np.diag(steepness)), downhill)
                trial = physics + np.clip(move, -1.5, 1.5) * SCALE
                trials.append((mismatch(trial, terms, observed), level, trial))
            value, level, trial = min(trials, key=lambda result: result[0])
            if value < best - 1e-6:
                gain, best, physics, caution = best - value, value, trial, max(level, 1e-6)
                break
            caution *= 30
        if gain < SMALL_GAIN * best:
            break
    return physics


def fit_trajectories(batches):
    """依序產生每批球估計出的未知數；各批互不相關，分給幾個處理器核心同時算，約省下一半時間。"""
    enough = any(len({ball.parameters for ball in balls}) >= MIN_SETTINGS for balls in batches)
    completed = 0
    try:
        for physics in Parallel(n_jobs=WORKERS if enough else 1, return_as="generator")(
            delayed(fit_trajectory)(balls) for balls in batches
        ):
            completed += 1
            yield physics
    except BrokenProcessPool:
        # 電腦記憶體不足時，系統可能關掉同時計算的程序；剩下的改回逐批算，結果相同，只是比較慢。
        for balls in batches[completed:]:
            yield fit_trajectory(balls)
