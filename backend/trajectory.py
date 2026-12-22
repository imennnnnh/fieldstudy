"""用物理公式模擬球路，把「這組參數大概落在哪」算成模型的輸入特徵。

發球機有兩種球路：仰角低的球先彈己方桌面再過網，仰角高的球直接過網，交界處落點會突然跳很遠。
只看四參數的模型看不出這條斷層，模擬球路就能分辨。

模擬包含重力、空氣阻力、旋球弧線（馬格努斯力）、己方桌面彈跳與過網高度。球速、角度範圍取自使用手冊，
機台擺放位置、實際球速、旋轉量等 18 個未知數則由實測資料估計（見 fit_trajectory）。
"""

import os
from concurrent.futures.process import BrokenProcessPool

import numpy as np
from joblib import Parallel, delayed


# 桌面尺寸（公尺）：網子在 1.37，對方桌面沿 X、Y 各切成五格。
NET, NET_HEIGHT, BALL_RADIUS = 1.37, 0.1525, 0.02
CELL_LENGTH, CELL_WIDTH = 1.37 / 5, 1.525 / 5
GRAVITY = 9.81
# 時間步長 0.015 秒：和極細步長相比，落點中位差約 0.05 格，但快很多。
TIME_STEP, MAX_TIME = 0.015, 1.5

# 待估的物理參數：（名稱, 起始值, 合理的變動幅度）。
# 起始值依手冊：球速約 12～86 公里／小時、仰角 1～28 約 45°、左右 1～9 約 36°；其餘取桌球常見數值。
# 側旋的正負號取自先前實測的估計結果；故意從相反方向（+0.9）開始估，也會回到約 −0.9，不影響結論。
PHYSICS = (
    ("出球口高度（公尺）", 0.25, 0.08),
    ("出球口前後位置（公尺）", 0.0, 0.15),
    ("仰角 1 的實際角度（度）", -14.0, 5.0),
    ("仰角每格增加（度）", 1.67, 0.25),
    ("強度 1 的球速（公尺／秒）", 3.4, 0.8),
    ("強度每格增加的球速", 0.2, 0.03),
    ("左右置中時的偏角（度）", 0.0, 2.0),
    ("左右每格偏角（度）", 4.5, 0.8),
    ("強度 1 的轉速（弧度／秒）", 40.0, 30.0),
    ("強度每格增加的轉速", 3.0, 1.0),
    ("側旋相對上下旋的比例與方向", -0.9, 0.4),
    ("空氣阻力係數", 0.12, 0.03),
    ("旋球弧線係數", 0.006, 0.002),
    ("桌面垂直彈性", 0.85, 0.05),
    ("桌面摩擦", 0.2, 0.08),
    ("出球口左右位置（公尺）", 0.0, 0.05),
    ("旋球圓盤角度誤差（度）", 0.0, 6.0),
    ("球速隨強度的彎曲程度", 0.0, 0.03),
)
START = np.array([start for _, start, _ in PHYSICS])
SCALE = np.array([scale for _, _, scale in PHYSICS])

TRAJECTORY_FEATURES = ("模擬 X", "模擬 Y", "過網高度", "是否先彈己方桌", "第一次觸桌位置", "落地前進速度")

# 太短、太長的無效球也能當估計物理參數的線索。擦網球說不準是哪一種，不使用。
TOO_SHORT = {"未過網"}
TOO_LONG = {"飛出台面", "碰桌後彈出"}

# 設定組數太少時 18 個未知數估不準，直接用手冊起始值。
MIN_SETTINGS = 60
# 估計偶爾會卡在壞解：先用多個起點粗估，挑教材誤差最小的再細修。
STARTS, POPULATION = 4, 24
COARSE_GENERATIONS, COARSE_SETTINGS = 70, 220
FINE_GENERATIONS, FINE_SETTINGS = 130, 600
# 最多同時估計幾批。只用一部分處理器，訓練時電腦還能做別的事。
WORKERS = max(1, min(4, (os.cpu_count() or 1) // 4))


def simulate(physics, settings):
    """模擬每組物理參數 × 每組發球設定，回傳形狀（物理組數, 設定數, 特徵數）的陣列。"""
    physics = np.atleast_2d(np.asarray(physics, dtype=np.float32))
    settings = np.asarray(settings, dtype=np.float32)
    shape = len(physics), len(settings)
    (height, start_x, pitch_start, pitch_step, speed_start, speed_step, yaw_start, yaw_step, rate_start, rate_step,
     side_ratio, drag, magnus, bounce, friction, start_y, dial_error, speed_bend) = physics.T[:, :, None]
    angle, position, dial, strength = settings.T[:, None, :]

    pitch = np.radians(pitch_start + pitch_step * (angle - 1))
    yaw = np.radians(yaw_start + yaw_step * (position - 5))
    direction = (dial - 1) * np.float32(2 * np.pi / 60) + np.radians(dial_error)
    speed = np.maximum(
        speed_start + speed_step * (strength - 1) + speed_bend * 1e-3 * (strength - 1) * (strength - 50), 1.5,
    )
    rate = np.maximum(rate_start + rate_step * (strength - 1), 0)
    top, side = rate * np.cos(direction), rate * np.sin(direction) * side_ratio

    # 每欄是一顆球：位置、速度、角速度，以及飛行中用到的物理係數。x 朝對方桌、y 朝接球者右手邊、z 朝上。
    state = np.stack([np.broadcast_to(value, shape).ravel() for value in (
        start_x, start_y, height,
        speed * np.cos(pitch) * np.cos(yaw), speed * np.cos(pitch) * np.sin(yaw), speed * np.sin(pitch),
        -top * np.sin(yaw) - side * np.sin(pitch) * np.cos(yaw),
        top * np.cos(yaw) - side * np.sin(pitch) * np.sin(yaw), side * np.cos(pitch),
        drag, magnus, bounce, friction,
    )]).astype(np.float32)
    balls = state.shape[1]
    active = np.arange(balls)
    landing_x, landing_y, net_height, first_touch, forward = np.full((5, balls), np.nan, dtype=np.float32)
    bounced = np.zeros(balls, dtype=bool)

    dt = TIME_STEP
    for _ in range(int(MAX_TIME / dt)):
        x, y, z, vx, vy, vz, wx, wy, wz, drag, magnus, bounce, friction = state
        slowdown = drag * np.sqrt(vx * vx + vy * vy + vz * vz)
        ax = magnus * (wy * vz - wz * vy) - slowdown * vx
        ay = magnus * (wz * vx - wx * vz) - slowdown * vy
        az = magnus * (wx * vy - wy * vx) - slowdown * vz - GRAVITY
        next_x = x + (vx + 0.5 * ax * dt) * dt
        next_y = y + (vy + 0.5 * ay * dt) * dt
        next_z = z + (vz + 0.5 * az * dt) * dt

        crossing = np.flatnonzero((x < NET) & (next_x >= NET))
        if crossing.size:
            part = (NET - x[crossing]) / (next_x[crossing] - x[crossing])
            net_height[active[crossing]] = z[crossing] + part * (next_z[crossing] - z[crossing])
        vx += ax * dt
        vy += ay * dt
        vz += az * dt

        touching = np.flatnonzero((next_z < BALL_RADIUS) & (vz < 0))
        if touching.size:
            part = np.clip((z[touching] - BALL_RADIUS) / np.maximum(z[touching] - next_z[touching], 1e-6), 0, 1)
            touch_x = x[touching] + part * (next_x[touching] - x[touching])
            touch_y = y[touching] + part * (next_y[touching] - y[touching])
            ids = active[touching]
            first_touch[ids] = np.where(np.isnan(first_touch[ids]), touch_x, first_touch[ids])
            # 己方桌面只能彈一次；彈第二次、或已到對方那側，都算落地。
            rebound = (touch_x > 0) & (touch_x < NET) & ~bounced[ids]
            landed, ended = ids[~rebound], touching[~rebound]
            landing_x[landed], landing_y[landed] = touch_x[~rebound], touch_y[~rebound]
            forward[landed] = vx[ended]

            own = touching[rebound]
            bounced[ids[rebound]] = True
            # 桌面摩擦讓球速和旋轉互相影響：上旋彈起後加速，下旋彈起後減速。
            slip_x = vx[own] - BALL_RADIUS * wy[own]
            slip_y = vy[own] + BALL_RADIUS * wx[own]
            vx[own] -= friction[own] * slip_x
            vy[own] -= friction[own] * slip_y
            wy[own] += 1.5 * friction[own] * slip_x / BALL_RADIUS
            wx[own] -= 1.5 * friction[own] * slip_y / BALL_RADIUS
            vz[own] *= -np.clip(bounce[own], 0.4, 1)
            next_x[own], next_y[own], next_z[own] = touch_x[rebound], touch_y[rebound], BALL_RADIUS + 1e-4
        x[:], y[:], z[:] = next_x, next_y, next_z
        if touching.size:
            # 落地的球不必再算，移出計算可省下一半以上時間。
            flying = np.ones(active.size, dtype=bool)
            flying[ended] = False
            state, active = state[:, flying], active[flying]
            if not active.size:
                break

    # 時間到還沒落地的球（極高吊球）以最後位置代表。
    landing_x[active], landing_y[active], forward[active] = state[0], state[1], state[3]
    first_touch = np.where(np.isnan(first_touch), landing_x, first_touch)
    return np.stack([
        np.clip((landing_x - NET) / CELL_LENGTH + 0.5, -1, 8),
        np.clip(landing_y / CELL_WIDTH + 3, -1, 7),
        np.clip(np.where(np.isnan(net_height), -0.3, net_height), -0.3, 1),
        bounced, np.clip(first_touch, -1, 5), forward,
    ], axis=-1).reshape(*shape, len(TRAJECTORY_FEATURES))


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
    return settings.astype(np.float32), np.stack([*means, valid_count / count, short, long]).astype(np.float32)


def mismatch(physics, settings, observed):
    """模擬與實測的差距。單組差距設上限，少數離譜的球不會帶偏整體估計。"""
    # 搜尋時偶爾會試到不合理的物理參數，球速算到爆掉；這種解記為無限大的差距，不會被選中。
    with np.errstate(over="ignore", invalid="ignore"):
        x, y, net_height, *_ = np.moveaxis(simulate(physics, settings), -1, 0)
    mean_x, mean_y, valid, short, long = observed

    def capped(gap, limit):
        return np.clip(gap, 0, limit) ** 2

    gaps = (
        valid * (capped(np.abs(x - mean_x), 2.5) + capped(np.abs(y - mean_y), 2.5))
        # 有效球應該過網、未過網的球應該過不了網、飛出去的球應該超過最後一排。
        + 0.5 * valid * capped((NET_HEIGHT - net_height) * 15, 2)
        + 0.5 * short * capped((net_height - NET_HEIGHT - BALL_RADIUS) * 15, 2)
        + 0.5 * long * capped(5.3 - x, 2)
    ).mean(axis=1)
    return np.where(np.isfinite(gaps), gaps, np.inf)


def search(settings, observed, start, spread, generations, seed):
    """CMA-ES 演化搜尋：每代試一群物理參數，往誤差小的方向移動，並學習參數之間的連動關係。"""
    random = np.random.default_rng(seed)
    size, parents = START.size, POPULATION // 2
    weights = np.log(parents + 0.5) - np.log(np.arange(1, parents + 1))
    weights /= weights.sum()
    effective = 1 / (weights ** 2).sum()
    step_rate = (effective + 2) / (size + effective + 5)
    damping = 1 + step_rate + 2 * max(0, np.sqrt((effective - 1) / (size + 1)) - 1)
    path_rate = (4 + effective / size) / (size + 4 + 2 * effective / size)
    rank_one = 2 / ((size + 1.3) ** 2 + effective)
    rank_many = min(1 - rank_one, 2 * (effective - 2 + 1 / effective) / ((size + 2) ** 2 + effective))
    expected = np.sqrt(size) * (1 - 1 / (4 * size) + 1 / (21 * size ** 2))

    center = (start - START) / SCALE
    covariance, step_path, path = np.eye(size), np.zeros(size), np.zeros(size)
    for generation in range(1, generations + 1):
        eigenvalues, basis = np.linalg.eigh(covariance)
        lengths = np.sqrt(np.maximum(eigenvalues, 1e-14))
        moves = random.normal(size=(POPULATION, size)) * lengths @ basis.T
        trials = center + spread * moves
        # 輕微懲罰離起始值太遠的解，避免跑到不合理的物理數值。
        losses = mismatch(START + SCALE * trials, settings, observed) + 1e-3 * (trials ** 2).mean(axis=1)
        best = moves[np.argsort(losses)[:parents]]
        move = weights @ best
        center = center + spread * move
        step_path = (1 - step_rate) * step_path + np.sqrt(step_rate * (2 - step_rate) * effective) * (
            basis @ (basis.T @ move / lengths))
        length = np.linalg.norm(step_path)
        steady = length / np.sqrt(1 - (1 - step_rate) ** (2 * generation)) < (1.4 + 2 / (size + 1)) * expected
        path = (1 - path_rate) * path + steady * np.sqrt(path_rate * (2 - path_rate) * effective) * move
        covariance = (
            (1 - rank_one - rank_many) * covariance + rank_one * np.outer(path, path)
            + rank_many * (best.T * weights) @ best
        )
        spread *= np.exp(step_rate / damping * (length / expected - 1))
    return START + SCALE * center


def fit_trajectory(balls, seed=0):
    """由實測球（含無效球）估計 18 個物理參數。只能傳入教材球，考卷的四參數組不可混入。"""
    settings, observed = summarize_settings(balls)
    if len(settings) < MIN_SETTINGS:
        return START.copy()

    order = np.random.default_rng(seed).permutation(len(settings))
    coarse, fine = order[:COARSE_SETTINGS], order[:FINE_SETTINGS]
    rough = [
        search(settings[coarse], observed[:, coarse], START, 0.6, COARSE_GENERATIONS, seed + number)
        for number in range(STARTS)
    ]
    start = rough[int(np.argmin(mismatch(rough, settings, observed)))]
    return search(settings[fine], observed[:, fine], start, 0.25, FINE_GENERATIONS, seed + STARTS)


def fit_trajectories(batches):
    """依序產生每批球估計出的物理參數；各批互不相關，分給幾個處理器核心同時算，約省下一半時間。"""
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
