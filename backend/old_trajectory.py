"""報表版本 6～8 用的球路模擬，只為了讀取當時保存的模型；新模型一律用 trajectory.py。

舊模型是照這個算法的數字學的，換成新算法答案會錯，所以算式一個都不能改。
"""

import numpy as np


NET, BALL_RADIUS, GRAVITY = 1.37, 0.02, 9.81
CELL_LENGTH, CELL_WIDTH = 1.37 / 5, 1.525 / 5
TIME_STEP, MAX_TIME = 0.015, 1.5


def simulate(physics, settings):
    """physics 是舊版估計出的 18 個物理參數；每組設定回傳模擬 X、Y、過網高度、是否先彈己方桌、第一次觸桌位置、前進速度。"""
    settings = np.asarray(settings, dtype=np.float32)
    (height, start_x, pitch_start, pitch_step, speed_start, speed_step, yaw_start, yaw_step, rate_start, rate_step,
     side_ratio, drag, magnus, bounce, friction, start_y, dial_error, speed_bend) = np.asarray(physics, dtype=np.float32)
    angle, position, dial, strength = settings.T

    pitch = np.radians(pitch_start + pitch_step * (angle - 1))
    yaw = np.radians(yaw_start + yaw_step * (position - 5))
    direction = (dial - 1) * np.float32(2 * np.pi / 60) + np.radians(dial_error)
    speed = np.maximum(
        speed_start + speed_step * (strength - 1) + speed_bend * np.float32(1e-3) * (strength - 1) * (strength - 50), 1.5,
    )
    rate = np.maximum(rate_start + rate_step * (strength - 1), 0)
    top, side = rate * np.cos(direction), rate * np.sin(direction) * side_ratio

    state = np.stack([np.broadcast_to(value, len(settings)) for value in (
        start_x, start_y, height,
        speed * np.cos(pitch) * np.cos(yaw), speed * np.cos(pitch) * np.sin(yaw), speed * np.sin(pitch),
        -top * np.sin(yaw) - side * np.sin(pitch) * np.cos(yaw),
        top * np.cos(yaw) - side * np.sin(pitch) * np.sin(yaw), side * np.cos(pitch),
        drag, magnus, bounce, friction,
    )]).astype(np.float32)
    active = np.arange(len(settings))
    landing_x, landing_y, net_height, first_touch, forward = np.full((5, len(settings)), np.nan, dtype=np.float32)
    bounced = np.zeros(len(settings), dtype=bool)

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
            rebound = (touch_x > 0) & (touch_x < NET) & ~bounced[ids]
            landed, ended = ids[~rebound], touching[~rebound]
            landing_x[landed], landing_y[landed] = touch_x[~rebound], touch_y[~rebound]
            forward[landed] = vx[ended]

            own = touching[rebound]
            bounced[ids[rebound]] = True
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
            flying = np.ones(active.size, dtype=bool)
            flying[ended] = False
            state, active = state[:, flying], active[flying]
            if not active.size:
                break

    landing_x[active], landing_y[active], forward[active] = state[0], state[1], state[3]
    return np.stack([
        np.clip((landing_x - NET) / CELL_LENGTH + 0.5, -1, 8),
        np.clip(landing_y / CELL_WIDTH + 3, -1, 7),
        np.clip(np.where(np.isnan(net_height), -0.3, net_height), -0.3, 1),
        bounced, np.clip(np.where(np.isnan(first_touch), landing_x, first_touch), -1, 5), forward,
    ], axis=-1)
