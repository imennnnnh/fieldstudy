"""
這個檔案做什麼：用物理公式模擬球怎麼飛，算出它大概會落在哪裡

目錄
  第 1 區  固定的設定
  第 2 區  模擬球路  ← 從這裡開始看
  第 3 區  出球：四個參數決定球怎麼飛出來
  第 4 區  飛行：從出球一路算到落地
  第 5 區  和實測比，看差多少
  第 6 區  估計未知數：讓模擬最像實測

為什麼要模擬
  發球機有兩種球路：仰角低的球先彈己方桌面再過網，仰角高的球直接過網。
  兩種球路的交界處，參數只差一點點，落點就會突然跳很遠。
  只看四個參數看不出這件事，模擬一次就知道。

什麼是 physics
  公式裡有 100 個數字沒辦法直接量，例如空氣阻力、桌面多有彈性、強度 30 到底多快。
  所以用實測的球反推：一直調這 100 個數字，調到模擬的落點和實測最像為止。

看公式之前要知道
  x 是往對方桌子的方向、y 是往接球的人右手邊、z 是往上；長度是公尺，時間是秒。
  大部分的變數都不是一個數字，而是一整排，每顆球一個，所以一次就能算完幾千顆球。
"""

import os                                                 # 看電腦有幾個處理器核心
from concurrent.futures.process import BrokenProcessPool  # 幫忙計算的程式被關掉時的錯誤

import numpy as np                                        # 一次算很多數字的工具
from joblib import Parallel, delayed                      # 分給好幾個核心同時算
from threadpoolctl import threadpool_limits               # 限制一次用幾個核心


# ==================================================
#  第 1 區  固定的設定
# ==================================================

# 桌子和球的大小
NET = 1.37              # 己方桌緣到網子有多遠
NET_HEIGHT = 0.1525     # 網子有多高
BALL_RADIUS = 0.02      # 球的半徑
CELL_LENGTH = 1.37 / 5  # 對方桌面的一格，前後有多長
CELL_WIDTH = 1.525 / 5  # 對方桌面的一格，左右有多寬

# 重力：每秒往下的速度會增加多少
GRAVITY = 9.81

# 每次往前算幾秒、最多算到第幾秒
TIME_STEP = 0.015
MAX_TIME = 1.6

# 100 個未知數裡，有 16 個不會隨四個參數改變。每一列是：（起始值, 合理的變動幅度）
MACHINE = {
    "pivot_z": (0.30, 0.10),      # 出球管轉軸的高度
    "pivot_x": (-0.15, 0.20),     # 轉軸的前後位置，0 是己方桌緣
    "pivot_y": (0.0, 0.05),       # 轉軸的左右位置，0 是桌子中線
    "barrel": (0.15, 0.10),       # 轉軸到出球口有多長
    "offset": (0.0, 0.03),        # 出球口偏離管子中心多少
    "drag": (0.15, 0.04),         # 空氣阻力
    "drag_spin": (0.0, 0.3),      # 轉得越快，阻力增加多少
    "lift": (0.12, 0.05),         # 旋轉讓球轉彎的程度
    "lift_limit": (0.7, 0.4),     # 轉得很快以後，轉彎不再等比例變大
    "bounce": (0.90, 0.05),       # 桌面的彈性
    "bounce_speed": (0.0, 0.04),  # 撞得越快，彈性改變多少
    "bounce_slip": (0.0, 0.1),    # 擦著桌面滑得越快，彈性改變多少
    "friction": (0.25, 0.08),     # 桌面的摩擦
    "grip": (0.4, 0.05),          # 摩擦最多能抵消多少滑動
    "gyro": (0.0, 0.2),           # 像子彈那樣繞著前進方向轉的比例
    "gyro_side": (0.0, 0.2),      # 上面的比例隨側旋改變多少
}
AIR = ("drag", "drag_spin", "lift", "lift_limit")                            # 和空氣有關的
TABLE = ("bounce", "bounce_speed", "bounce_slip", "friction", "grip")        # 和桌面有關的

# 每個強度大約多快（公尺／秒），中間的強度用直線連接
# 這只是起點，實際多快由第 3 區的未知數修正
SPEED_KNOTS = (1, 10, 20, 30, 40, 50, 65, 99)
USUAL_SPEEDS = (3.9, 4.8, 5.6, 6.4, 7.2, 8.4, 10.8, 17.0)

# 仰角和強度不一定是等比例變化，所以在這些刻度各給一個修正值，中間用直線連接
ANGLE_KNOTS = (1, 4, 8, 12, 16, 20, 24, 28)
STRENGTH_KNOTS = (1, 5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 57, 65, 80, 99)

# 太短、太長的無效球，也能當作估計的線索；擦網球說不準是哪一種，不用
TOO_SHORT = ("未過網",)
TOO_LONG = ("飛出台面", "碰桌後彈出")


# ==================================================
#  第 2 區  模擬球路
# ==================================================

def simulate(physics, settings):
    """
    做什麼：模擬每組參數的球路
    輸入：
        physics   100 個未知數
        settings  很多組參數，每一列是（仰角, 左右, 旋球, 強度）
    輸出：每組參數一列、8 個數字，內容見 fly 最後一步
    """
    launches = launch(physics, launch_terms(settings))
    return fly(launches, machine_values(physics))


def machine_values(physics):
    """
    做什麼：從 100 個未知數裡，拿出最後 16 個不隨參數改變的
    輸入：100 個未知數
    輸出：例如 {"pivot_z": 0.3, "drag": 0.15, ……}
    """
    values = {}
    for name, value in zip(MACHINE, physics[SPLITS[-1]:]):
        values[name] = value
    return values


# ==================================================
#  第 3 區  出球：四個參數決定球怎麼飛出來
#
#  球怎麼飛出來，用五個數字表示：上下角度、左右角度、球速、轉速、旋轉軸。
#  每個數字都是很多項加起來的：未知數 × 這一項的數值，再全部相加。
# ==================================================

def bumps(values, knots):
    """
    做什麼：每個刻度算一排數字，剛好在那個刻度是 1，往兩旁的刻度慢慢降到 0
    輸入：
        values  每顆球的數字，例如仰角
        knots   有哪些刻度
    輸出：每個刻度一排
    """
    rows = []
    for row in np.eye(len(knots)):
        rows.append(np.interp(values, knots, row))
    return rows


def launch_terms(settings):
    """
    做什麼：列出五個出球的數字各由哪些項加起來
    輸入：很多組參數
    輸出：五組（固定的部分, 每一項）；每一項是（數值, 未知數的起始值, 合理的變動幅度）

    順序不能改，存好的模型就是照這個順序記未知數的。
    """
    # 第 1 步：準備要用到的數字
    angle, position, dial, strength = np.asarray(settings, dtype=float).T
    usual = np.interp(strength, SPEED_KNOTS, USUAL_SPEEDS)  # 這個強度大約多快
    one = np.ones_like(angle)

    # 旋球圓盤轉到哪裡（一圈 60 格，一格 6 度），後面兩個是轉兩倍的角度
    turn = np.radians((dial - 1) * 6)
    cos = np.cos(turn)
    sin = np.sin(turn)
    cos2 = np.cos(2 * turn)
    sin2 = np.sin(2 * turn)

    # 仰角、左右、球速都換成大約 -1～1，大小才好比較
    up = (angle - 14.5) / 13.5
    across = (position - 5) / 4
    fast = (usual - 6) / 2.5

    # 第 2 步：上下角度（度）
    pitch = [
        (one, 0, 5),                     # 全部的球都多幾度
        (angle - 14.5, 1.5, 0.3),        # 仰角每加 1，大約多 1.5 度
        (cos, 0, 2),                     # 旋球圓盤轉動時，出球管會跟著歪一點
        (sin, 0, 2),
        (cos * fast, 0, 1),              # 歪多少和球速有關
        (sin * fast, 0, 1),
        (across, 0, 1),                  # 和左右位置有關
        ((6 / usual) ** 2 - 1, 0, 1.5),  # 球速慢的時候差比較多
        (up ** 2 - 0.33, 0, 2),          # 仰角不是等比例變化的部分
    ]
    for bump in bumps(angle, ANGLE_KNOTS):
        pitch.append((bump, 0, 0.7))     # 每個仰角刻度各修一點
    pitch += [
        (cos2, 0, 0.5),                  # 圓盤轉一圈會重複兩次的部分
        (sin2, 0, 0.5),
        (cos * up, 0, 0.7),              # 歪多少和仰角有關
        (sin * up, 0, 0.7),
        (up * across, 0, 0.7),           # 仰角和左右位置一起造成的
    ]

    # 第 3 步：左右角度（度）
    yaw = [
        (one, 0, 3),                             # 全部的球都偏幾度
        (position - 5, 4.3, 0.6),                # 左右位置每加 1，大約偏 4.3 度
        (cos, 0, 2),                             # 圓盤轉動時歪掉的部分
        (sin, 0, 2),
        (cos * fast, 0, 1),                      # 歪多少和球速有關
        (sin * fast, 0, 1),
        (up, 0, 1),                              # 和仰角有關
        (across ** 2 - 0.4, 0, 1),               # 左右位置不是等比例變化的部分
        (across ** 3 - 0.6 * across, 0, 1.5),
    ]
    for number in range(1, 10):
        same = (position == number).astype(float)
        yaw.append((same, 0, 0.5))               # 左右位置的 9 個刻度各修一點
    yaw += [
        (cos2, 0, 0.5),                          # 圓盤轉一圈會重複兩次的部分
        (sin2, 0, 0.5),
        (cos * up, 0, 0.7),                      # 歪多少和仰角有關
        (sin * up, 0, 0.7),
        (up * across, 0, 0.7),                   # 仰角和左右位置一起造成的
        (fast, 0, 0.5),                          # 和球速有關
        (across * fast, 0, 0.5),                 # 左右位置和球速一起造成的
    ]

    # 第 4 步：球速（取對數，所以加一點點就是快幾 %）
    speed = []
    for bump in bumps(strength, STRENGTH_KNOTS):
        speed.append((bump, 0, 0.15))            # 每個強度刻度各修一點
    speed += [
        (cos, 0, 0.05),                          # 圓盤轉動時，球速也會改變一點
        (sin, 0, 0.05),
        (up, 0, 0.05),                           # 和仰角有關
        (cos * fast, 0, 0.03),
        (sin * fast, 0, 0.03),
        (cos2, 0, 0.02),
        (sin2, 0, 0.02),
        (cos * up, 0, 0.02),
        (sin * up, 0, 0.02),
    ]

    # 第 5 步：轉速（弧度／秒，也取對數）
    spin = [
        (one, np.log(210), 0.4),                 # 大約每秒 210 弧度，也就是每秒 33 圈
        (fast, 0.25, 0.2),                       # 球速越快，轉得越快
        (fast ** 2 - 1, 0, 0.1),
        (cos, 0, 0.1),                           # 和圓盤的位置有關
        (sin, 0, 0.1),
        (cos2, 0, 0.05),
        (sin2, 0, 0.05),
    ]

    # 第 6 步：旋轉軸（度），也就是繞著哪個方向轉
    axis = [
        (one, 6, 8),                             # 大約偏 6 度
        (cos, 0, 3),                             # 和圓盤的位置有關
        (sin, 0, 3),
        (cos2, 0, 2),
        (sin2, 0, 2),
        (fast, 0, 3),                            # 和球速有關
    ]

    return [
        (0, pitch),
        (0, yaw),
        (np.log(usual), speed),
        (0, spin),
        ((dial - 1) * 6, axis),
    ]


def list_unknowns():
    """
    做什麼：把 100 個未知數排成一列，先是出球的 84 個，最後是 MACHINE 的 16 個
    輸入：沒有
    輸出：
        splits  五個出球的數字，各用到第幾個未知數為止
        start   每個未知數的起始值
        scale   每個未知數合理的變動幅度
    """
    splits = []
    start = []
    scale = []

    # 項目有哪些和參數是多少無關，所以隨便給一組參數就好
    for _fixed, items in launch_terms([(1, 1, 1, 1)]):
        for _values, first, change in items:
            start.append(first)
            scale.append(change)
        splits.append(len(start))

    for first, change in MACHINE.values():
        start.append(first)
        scale.append(change)

    return splits, np.array(start, dtype=float), np.array(scale, dtype=float)


# 起始值來自 2026-12-24 的研究，用來告訴程式從哪裡開始找
# 只給手冊上的數字會找錯地方，沒測過的參數猜中同一格會從 61.9% 掉到 51.2%
# 也確認過沒有偷看考卷：每一輪都只用教材推出起始值，成績一樣
SPLITS, START, SCALE = list_unknowns()


def launch(physics, terms):
    """
    做什麼：算出每顆球怎麼飛出來
    輸入：
        physics  100 個未知數
        terms    launch_terms 列好的每一項
    輸出：五列，照順序是上下角度、左右角度、球速、轉速、旋轉軸；每顆球一欄

    故意一項一項慢慢加，不用矩陣一次算完：
    這樣一顆球單獨算，和很多顆一起算，答案才會一模一樣。
    """
    amounts = []
    number = 0  # 用到第幾個未知數
    for amount, items in terms:
        for values, _first, _change in items:
            amount = amount + physics[number] * values
            number += 1
        amounts.append(amount)
    return np.stack(amounts)


# ==================================================
#  第 4 區  飛行：從出球一路算到落地
#
#  位置、速度、旋轉都是三列的表，三列分別是 x、y、z 方向，每顆球一欄。
# ==================================================

def fly(launches, machine):
    """
    做什麼：從出球一路算到落地，每次往前算 0.015 秒
    輸入：
        launches  每顆球怎麼飛出來（launch 算好的）
        machine   機台、空氣和桌面的 16 個數字，可以全部的球共用，也可以每顆球各一個
    輸出：每顆球一列、8 個數字
    """
    # 第 1 步：準備好每顆球的狀態，和要記下來的東西（還不知道的先記成 nan）
    place, velocity, spin = leave_barrel(launches, machine)
    balls = launches.shape[1]
    air = one_per_ball(machine, AIR, balls)
    table = one_per_ball(machine, TABLE, balls)

    flying = np.arange(balls)                # 還在飛的是哪幾顆
    bounced = np.zeros(balls, dtype=bool)    # 有沒有彈過己方桌面
    landing_x = np.full(balls, np.nan)       # 落地的位置
    landing_y = np.full(balls, np.nan)
    net_height = np.full(balls, np.nan)      # 過網時多高
    first_touch = np.full(balls, np.nan)     # 第一次碰到桌面的位置
    forward = np.full(balls, np.nan)         # 落地時往前的速度
    falling = np.full(balls, np.nan)         # 落地時往下的速度
    duration = np.full(balls, np.nan)        # 飛了幾秒

    # 第 2～8 步一直重複，直到全部的球都落地
    for step in range(int(MAX_TIME / TIME_STEP)):
        # 第 2 步：算 0.015 秒後的位置和速度。先看走半步時受多少力，再用它走完一步，比較準
        halfway = velocity + TIME_STEP / 2 * air_force(velocity, spin, air)
        force = air_force(halfway, spin, air)
        next_place = place + TIME_STEP * (velocity + TIME_STEP / 2 * force)
        next_velocity = velocity + TIME_STEP * force

        # 第 3 步：這一步剛好通過網子的球，記下過網時多高
        crossing = np.flatnonzero((place[0] < NET) & (next_place[0] >= NET))
        if crossing.size > 0:
            here = place[0, crossing]
            there = next_place[0, crossing]
            seconds = (NET - here) / (there - here) * TIME_STEP
            net_height[flying[crossing]] = (
                place[2, crossing]
                + velocity[2, crossing] * seconds
                + force[2, crossing] * seconds * seconds / 2
            )

        # 第 4 步：找出這一步碰到桌面的球。沒有的話，直接算下一步
        touching = np.flatnonzero((next_place[2] < BALL_RADIUS) & (next_velocity[2] < 0))
        if touching.size == 0:
            place = next_place
            velocity = next_velocity
            continue

        # 第 5 步：算第幾秒碰到、碰到的位置（x、y）和那時候的速度
        seconds = touch_time(place[2, touching], velocity[2, touching], force[2, touching])
        touch = (
            place[:2, touching]
            + velocity[:2, touching] * seconds
            + force[:2, touching] * seconds * seconds / 2
        )
        impact = velocity[:, touching] + force[:, touching] * seconds

        ids = flying[touching]
        never = np.isnan(first_touch[ids])
        first_touch[ids[never]] = touch[0, never]

        # 第 6 步：第一次碰到己方桌面的會彈起來；彈第二次、或到了對方那邊的，都算落地
        rebound = (touch[0] > 0) & (touch[0] < NET) & ~bounced[ids]
        ended = ~rebound
        landed = ids[ended]
        landing_x[landed] = touch[0, ended]
        landing_y[landed] = touch[1, ended]
        forward[landed] = impact[0, ended]
        falling[landed] = impact[2, ended]
        duration[landed] = step * TIME_STEP + seconds[ended]

        # 第 7 步：彈起來的球，換成彈起後的速度，再把這一步剩下的時間走完
        own = touching[rebound]
        if own.size > 0:
            bounced[ids[rebound]] = True
            left = TIME_STEP - seconds[rebound]
            leaving = bounce(impact[:, rebound], spin, own, table[:, own])
            force_after = air_force(leaving, spin[:, own], air[:, own])
            travelled = leaving * left + force_after * left * left / 2

            next_velocity[:, own] = leaving + force_after * left
            next_place[:2, own] = touch[:, rebound] + travelled[:2]
            next_place[2, own] = np.maximum(BALL_RADIUS + travelled[2], BALL_RADIUS + 1e-5)

        # 第 8 步：落地的球不用再算，只留下還在飛的
        still = np.ones(flying.size, dtype=bool)
        still[touching[ended]] = False
        flying = flying[still]
        place = next_place[:, still]
        velocity = next_velocity[:, still]
        spin = spin[:, still]
        air = air[:, still]
        table = table[:, still]
        if flying.size == 0:
            break

    # 第 9 步：時間到了還在飛的球（打得非常高），用最後的位置代表
    landing_x[flying] = place[0]
    landing_y[flying] = place[1]
    forward[flying] = velocity[0]
    falling[flying] = velocity[2]
    duration[flying] = MAX_TIME

    # 第 10 步：排成一張表，前兩欄換算成第幾格
    return np.column_stack((
        np.clip((landing_x - NET) / CELL_LENGTH + 0.5, -6, 14),   # 模擬的落點 X
        np.clip(landing_y / CELL_WIDTH + 3, -4, 10),              # 模擬的落點 Y
        np.where(np.isnan(net_height), -0.3, net_height),         # 過網高度，沒過網的記成 -0.3
        bounced,                                                  # 是否先彈己方桌
        np.where(np.isnan(first_touch), landing_x, first_touch),  # 第一次觸桌的位置
        forward,                                                  # 落地時往前的速度
        falling,                                                  # 落地時往下的速度
        duration,                                                 # 飛行時間
    ))


def leave_barrel(launches, machine):
    """
    做什麼：算球剛離開出球口時的位置、速度和旋轉
    輸入：
        launches  每顆球怎麼飛出來（launch 算好的）
        machine   機台、空氣和桌面的 16 個數字
    輸出：位置、速度、旋轉，各是三列的表
    """
    # 第 1 步：角度換成弧度；球速和轉速之前取過對數，用 exp 變回來
    pitch = np.radians(launches[0])
    yaw = np.radians(launches[1])
    speed = np.exp(launches[2])
    rate = np.exp(launches[3])
    axis = np.radians(launches[4])

    # 第 2 步：旋轉拆成三種：上下旋、側旋、像子彈那樣繞著前進方向轉
    top = rate * np.cos(axis)
    side = -rate * np.sin(axis)
    gyro = rate * (machine["gyro"] + machine["gyro_side"] * np.sin(axis))

    # 第 3 步：出球口的位置，從轉軸沿著管子算過去
    ahead = np.cos(pitch)
    rise = np.sin(pitch)
    cos_yaw = np.cos(yaw)
    sin_yaw = np.sin(yaw)
    reach = machine["barrel"] * ahead - machine["offset"] * rise
    place = np.stack((
        machine["pivot_x"] + reach * cos_yaw,
        machine["pivot_y"] + reach * sin_yaw,
        machine["pivot_z"] + machine["barrel"] * rise + machine["offset"] * ahead,
    ))

    # 第 4 步：速度和旋轉，各拆成 x、y、z 三個方向
    velocity = np.stack((
        speed * ahead * cos_yaw,
        speed * ahead * sin_yaw,
        speed * rise,
    ))
    spin = np.stack((
        -top * sin_yaw - side * rise * cos_yaw + gyro * ahead * cos_yaw,
        top * cos_yaw - side * rise * sin_yaw + gyro * ahead * sin_yaw,
        side * ahead + gyro * rise,
    ))
    return place, velocity, spin


def one_per_ball(machine, names, balls):
    """
    做什麼：從 machine 拿出幾種數字，排成每顆球一欄的表
    輸入：
        machine  機台、空氣和桌面的 16 個數字
        names    要拿哪幾種
        balls    一共有幾顆球
    輸出：每一種一列、每顆球一欄
    """
    rows = np.empty((len(names), balls))
    for row, name in enumerate(names):
        rows[row] = machine[name]
    return rows


def air_force(velocity, spin, air):
    """
    做什麼：算球在空中受到的力，有重力、空氣阻力，和旋轉造成的轉彎
    輸入：
        velocity  速度
        spin      旋轉
        air       和空氣有關的四個數字（見 AIR）
    輸出：x、y、z 三個方向的速度，每秒各會改變多少
    """
    vx, vy, vz = velocity
    wx, wy, wz = spin
    drag, drag_spin, lift, lift_limit = air

    # 第 1 步：球飛多快，球皮轉動的速度又是它的幾倍（桌球發球機大約是 0.6 倍）
    speed = np.sqrt(vx * vx + vy * vy + vz * vz) + 1e-9
    ratio = BALL_RADIUS * np.sqrt(wx * wx + wy * wy + wz * wz) / speed

    # 第 2 步：阻力讓球變慢多少、旋轉讓球轉彎多少
    slowdown = drag * speed * (1 + drag_spin * (ratio - 0.6))
    curve = lift * BALL_RADIUS / (ratio + lift_limit)

    # 第 3 步：三個方向各自加起來，往上的方向要再扣掉重力
    return np.stack((
        curve * (wy * vz - wz * vy) - slowdown * vx,
        curve * (wz * vx - wx * vz) - slowdown * vy,
        curve * (wx * vy - wy * vx) - slowdown * vz - GRAVITY,
    ))


def touch_time(height, velocity, force):
    """
    做什麼：算這一步的第幾秒碰到桌面（解二次方程式）
    輸入：
        height    每顆球現在的高度
        velocity  每顆球往上的速度
        force     每顆球往上受到的力
    輸出：第幾秒，在 0～0.015 之間
    """
    pull = force / 2
    above = height - BALL_RADIUS
    root = np.sqrt(np.maximum(velocity * velocity - 4 * pull * above, 0))
    return np.clip((-velocity - root) / (2 * pull), 0, TIME_STEP)


def bounce(impact, spin, own, table):
    """
    做什麼：算球在桌面上彈一下之後的速度和旋轉
    輸入：
        impact  碰到桌面時的速度
        spin    全部球的旋轉，會彈的那幾顆會直接改成彈起後的旋轉
        own     會彈的是哪幾顆
        table   和桌面有關的五個數字（見 TABLE）
    輸出：彈起後的速度

    桌面的摩擦會讓速度和旋轉互相影響：上旋彈起後變快，下旋彈起後變慢。
    """
    bounciness, bounce_speed, bounce_slip, friction, grip = table

    # 第 1 步：球的底部擦著桌面滑多快
    slip_x = impact[0] - BALL_RADIUS * spin[1, own]
    slip_y = impact[1] + BALL_RADIUS * spin[0, own]
    slip = np.sqrt(slip_x * slip_x + slip_y * slip_y) + 1e-9

    # 第 2 步：往下撞多快，會彈回來幾成
    hit = -impact[2]
    rebound = bounciness + bounce_speed * (hit - 2.7) + bounce_slip * (slip / 10 - 0.6)
    rebound = np.clip(rebound, 0.4, 1.1)

    # 第 3 步：摩擦能抵消多少滑動。滑得慢時最多抵消到 grip，滑得快時摩擦力不夠，抵消得更少
    limit = np.maximum(friction, 0) * (1 + rebound) * hit / slip
    stopped = np.minimum(np.clip(grip, 0, 1), limit)

    # 第 4 步：抵消掉的滑動，一部分變成旋轉，一部分改變速度
    spin[1, own] += 1.5 * stopped * slip_x / BALL_RADIUS
    spin[0, own] -= 1.5 * stopped * slip_y / BALL_RADIUS
    return np.stack((
        impact[0] - stopped * slip_x,
        impact[1] - stopped * slip_y,
        rebound * hit,
    ))


# ==================================================
#  第 5 區  和實測比，看差多少
# ==================================================

# 落點、過網高度差多少算「差一份」，大約是正常發球每次會差的量
LANDING_UNIT = 0.35
HEIGHT_UNIT = 0.03

# 差很多份的球，影響力有上限，少數離譜的球才不會把整體帶偏
GAP_LIMIT = 9.0

# 未知數離起始值越遠，扣越多分，避免跑到不合理的數字；資料越多，這一項的影響越小
PRIOR = 0.3


def summarize_settings(balls):
    """
    做什麼：把同一組參數的球合起來，算平均落點和各種球的比例
    輸入：很多顆球，無效球也要
    輸出：
        settings  有哪些參數
        observed  五列：平均落點 X、平均落點 Y、有效的比例、太短的比例、太長的比例
    """
    # 第 1 步：每顆球的參數、落點，和是不是太短或太長
    parameters = []
    landings = []
    too_short = []
    too_long = []
    for ball in balls:
        reason = ball.raw_landing.strip()
        parameters.append(ball.parameters)
        landings.append(ball.landing)
        too_short.append(reason in TOO_SHORT)
        too_long.append(reason in TOO_LONG)

    # 第 2 步：同一組參數給同一個編號，數一數每組有幾顆（bincount 是照編號加起來）
    settings, groups = np.unique(parameters, axis=0, return_inverse=True)
    groups = groups.ravel()
    landings = np.asarray(landings, dtype=float)
    valid = landings[:, 0] > 0
    total = np.bincount(groups)
    valid_total = np.bincount(groups, valid)

    # 第 3 步：算每組的平均落點（只算有效球）和三種比例
    divider = np.maximum(valid_total, 1)  # 沒有有效球的組別當作 1，才不會除以 0
    observed = np.stack((
        np.bincount(groups, landings[:, 0] * valid) / divider,
        np.bincount(groups, landings[:, 1] * valid) / divider,
        valid_total / total,
        np.bincount(groups, too_short) / total,
        np.bincount(groups, too_long) / total,
    ))
    return settings, observed


def gaps(flights, observed):
    """
    做什麼：看模擬和實測差幾份
    輸入：
        flights   模擬的結果（fly 算好的）
        observed  實測的結果（summarize_settings 算好的）
    輸出：每組參數 5 個數字，都是 0 就代表完全一樣
    """
    # 「...」是前面不管有幾層都一樣，這樣一次比很多種情況也能用
    x = flights[..., 0]
    y = flights[..., 1]
    net_height = flights[..., 2]
    mean_x, mean_y, valid, short, long = observed

    # 離對方桌面的邊邊還有多遠，正的就是還在桌上
    inside = np.minimum(np.minimum(5.3 - x, y - 0.7), 5.3 - y)
    below_net = np.maximum(NET_HEIGHT - net_height, 0)
    above_net = np.maximum(net_height - NET_HEIGHT - BALL_RADIUS, 0)

    return np.stack((
        np.sqrt(valid) * (x - mean_x) / LANDING_UNIT,                # 有效球：前後差多少
        np.sqrt(valid) * (y - mean_y) / LANDING_UNIT,                # 有效球：左右差多少
        np.sqrt(valid / 2) * below_net / HEIGHT_UNIT,                # 有效球：應該要過網
        np.sqrt(short / 2) * above_net / HEIGHT_UNIT,                # 太短的球：應該不會過網
        np.sqrt(long / 2) * np.maximum(inside, 0) / LANDING_UNIT,    # 太長的球：應該會出界
    ), axis=-1)


def mismatch(physics, terms, observed):
    """
    做什麼：算這組未知數整體差多少，越小越好
    輸入：
        physics   100 個未知數
        terms     launch_terms 列好的每一項
        observed  實測的結果
    輸出：一個數字；算到壞掉的話是無限大，就不會被選中
    """
    # 數字太大算到壞掉時，不用跳出提醒，最後會處理
    with np.errstate(divide="ignore", over="ignore", invalid="ignore"):
        flights = fly(launch(physics, terms), machine_values(physics))
        squares = gaps(flights, observed) ** 2
        difference = (squares / (1 + squares / GAP_LIMIT)).sum()
        penalty = PRIOR * (((physics - START) / SCALE) ** 2).sum()
        total = difference + penalty

    if np.isfinite(total):
        return total
    return np.inf


# ==================================================
#  第 6 區  估計未知數：讓模擬最像實測
#
#  想像自己在山上，要走到最低的地方：先看四周哪裡是下坡，往那邊走一步，再看一次，
#  一直走到不能再低為止。這裡的「高度」就是模擬和實測差多少。
#  （這個方法叫 Levenberg–Marquardt。）
# ==================================================

# 參數的組數太少會估不準，直接用起始值
MIN_SETTINGS = 60

# 最多走幾步；一步只進步一點點（少於萬分之一）就停
MAX_ROUNDS = 60
SMALL_GAIN = 1e-4

# 看四周的時候，五個出球的數字和 16 個 MACHINE 的數字，各要動多少來試
LAUNCH_NUDGES = np.array([0.15, 0.15, 0.01, 0.04, 1.0])
MACHINE_NUDGE = 0.02
MACHINE_NUDGES = MACHINE_NUDGE * SCALE[SPLITS[-1]:]

# 坡度大到不合理，代表動一下剛好讓球換了另一種球路，這一個就不參考
LAUNCH_SLOPE_LIMITS = np.array([15, 15, 200, 60, 4.0])
MACHINE_SLOPE_LIMIT = 25

# 一次一起模擬幾種情況；太多的話反而比較慢
NUDGE_BATCH = 6

# 最多同時算幾批：四分之一的處理器核心，最少 1 個、最多 4 個，訓練時電腦還能做別的事
WORKERS = max(1, min(4, (os.cpu_count() or 1) // 4))


def fit_trajectories(batches):
    """
    做什麼：好幾批球分給不同的核心同時估計，大約可以省一半的時間
    輸入：很多批球
    輸出：每一批的 100 個未知數，算好一批交出一批（yield 是「先交出這個，等一下繼續」）
    """
    # 第 1 步：只要有一批的參數夠多，就用好幾個核心；都太少的話不用找人幫忙
    workers = 1
    for balls in batches:
        settings = set()
        for ball in balls:
            settings.add(ball.parameters)
        if len(settings) >= MIN_SETTINGS:
            workers = WORKERS

    # 第 2 步：把工作分出去，照順序收回來
    jobs = []
    for balls in batches:
        jobs.append(delayed(fit_trajectory)(balls))
    run_together = Parallel(n_jobs=workers, return_as="generator")
    completed = 0
    try:
        for physics in run_together(jobs):
            completed += 1
            yield physics
    except BrokenProcessPool:
        # 記憶體不夠時，Windows 可能會關掉幫忙的程式；剩下的自己一批一批算，答案一樣，只是比較慢
        for balls in batches[completed:]:
            yield fit_trajectory(balls)


# 固定只用一個核心做矩陣運算：核心數不同，相加的順序就不同，答案會差一點點
@threadpool_limits.wrap(limits=1)
def fit_trajectory(balls):
    """
    做什麼：用一批實測的球，估計 100 個未知數
    輸入：很多顆球，只能給教材，不能有考卷的球；無效球也有用
    輸出：100 個未知數
    """
    settings, observed = summarize_settings(balls)
    physics = START.copy()
    if len(settings) < MIN_SETTINGS:
        return physics

    terms = launch_terms(settings)
    best = mismatch(physics, terms, observed)
    caution = 1.0  # 越大就走越小步

    for _round in range(MAX_ROUNDS):
        # 第 1 步：看四周的坡度。差很多的球影響力調小，和 mismatch 的上限一致
        current, slope = slopes(physics, terms, observed)
        weights = 1 / (1 + current ** 2 / GAP_LIMIT) ** 2
        slope = slope.reshape(len(START), -1)
        weighted = slope * weights.ravel()
        steepness = weighted @ slope.T + PRIOR * np.eye(len(START))
        downhill = -(weighted @ current.ravel() + PRIOR * (physics - START) / SCALE)

        # 第 2 步：往下坡走，沒有變低就縮小步伐再試，最多試 8 次
        gain = 0
        for _try in range(8):
            # 大中小三種步伐都試，挑最低的
            lowest = None
            for level in (caution * 0.1, caution, caution * 10):
                damped = steepness + level * np.diag(np.diag(steepness))
                move = np.linalg.solve(damped, downhill)
                trial = physics + np.clip(move, -1.5, 1.5) * SCALE
                value = mismatch(trial, terms, observed)
                if lowest is None or value < lowest:
                    lowest = value
                    lowest_trial = trial
                    lowest_level = level

            # 有變低就走過去
            if lowest < best - 1e-6:
                gain = best - lowest
                best = lowest
                physics = lowest_trial
                caution = max(lowest_level, 1e-6)
                break
            caution *= 30

        # 第 3 步：幾乎沒有進步了，就停下來
        if gain < SMALL_GAIN * best:
            break

    return physics


def slopes(physics, terms, observed):
    """
    做什麼：看四周的坡度，也就是每個未知數動一下，模擬和實測會多差多少
    輸入：
        physics   現在的 100 個未知數
        terms     launch_terms 列好的每一項
        observed  實測的結果
    輸出：現在差多少，和 100 個未知數的坡度

    出球的 84 個未知數，只會改變五個出球的數字。
    所以只要試那五個數字，再換算回去，不用 84 個都重新模擬，快很多。
    """
    launches = launch(physics, terms)
    machine = physics[SPLITS[-1]:]

    # 第 1 步：列出要模擬的情況：先是現在的樣子，再來每個數字都試「多一點」和「少一點」
    trials = [(launches, machine)]
    for row, nudge in enumerate(LAUNCH_NUDGES):
        shift = np.zeros((len(launches), 1))
        shift[row] = nudge
        trials.append((launches + shift, machine))
        trials.append((launches - shift, machine))
    for row, nudge in enumerate(MACHINE_NUDGES):
        shift = np.zeros(len(machine))
        shift[row] = nudge
        trials.append((launches, machine + shift))
        trials.append((launches, machine - shift))

    # 第 2 步：每 6 種情況排在一起，一次模擬完
    count = launches.shape[1]
    results = []
    for first in range(0, len(trials), NUDGE_BATCH):
        batch = trials[first:first + NUDGE_BATCH]
        batch_launches = []
        batch_machines = []
        for trial_launches, trial_machine in batch:
            batch_launches.append(trial_launches)
            batch_machines.append(np.repeat(trial_machine[:, None], count, axis=1))

        all_launches = np.concatenate(batch_launches, axis=1)
        all_machines = np.concatenate(batch_machines, axis=1)
        flights = fly(all_launches, dict(zip(MACHINE, all_machines)))
        results.append(flights.reshape(len(batch), count, -1))
    results = gaps(np.concatenate(results), observed)

    # 第 3 步：「多一點」減「少一點」就是坡度。太大的、算到壞掉的都當作 0
    current = results[0]
    higher = results[1::2]
    lower = results[2::2]
    kinds = len(LAUNCH_NUDGES)

    launch_slopes = (higher[:kinds] - lower[:kinds]) / (2 * LAUNCH_NUDGES[:, None, None])
    reasonable = np.abs(launch_slopes) <= LAUNCH_SLOPE_LIMITS[:, None, None]
    launch_slopes[~reasonable] = 0

    machine_slopes = (higher[kinds:] - lower[kinds:]) / (2 * MACHINE_NUDGE)
    reasonable = np.abs(machine_slopes) <= MACHINE_SLOPE_LIMIT
    machine_slopes[~reasonable] = 0

    # 第 4 步：五個出球數字的坡度，換算回 84 個未知數；後面接上 MACHINE 的 16 個
    everything = []
    for (_fixed, items), slope in zip(terms, launch_slopes):
        for values, _first, change in items:
            everything.append(change * values[:, None] * slope)
    everything.extend(machine_slopes)
    return current, np.stack(everything)
