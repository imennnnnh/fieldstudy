"""
這個檔案做什麼：把每一組參數的答案都先算好，存成一張表，網頁查表就有答案

目錄
  第 1 區  固定的設定
  第 2 區  從頭到尾做一次  ← 從這裡開始看
  第 3 區  算出每一組參數的答案
  第 4 區  把答案變小，檔案才不會太大
  第 5 區  「指定落點」用的答案

為什麼要先算好
  公開網站放在 GitHub，那裡只能放檔案、不能跑模型，所以先把答案全部算好。
  「指定落點」要從全部的參數裡挑出最準的幾組，也是先挑好存起來。
  表裡只有模型的答案和成績，沒有原始的 Excel，也沒有模型。

什麼時候會算
  訓練完會自動重算。也可以自己在終端機執行：python -m backend.site_table

會存成兩個檔案（在 site/data 資料夾）
  predictions.bin   每一組參數的答案，一共約 147 萬組
  predictions.json  成績報表、「指定落點」的答案，和網頁查表時要用的資料
"""

import json                                        # 讀寫 JSON（用文字記資料的格式）
from concurrent.futures import ThreadPoolExecutor  # 同時做好幾件事
from hashlib import sha256                         # 算檔案的指紋

import numpy as np                                 # 一次算很多數字的工具

from .evaluation import VALIDITY_BANDS, axis_probabilities, hit_rates
from .excel_loader import PARAMETERS
from .models import predict_axis, valid_probability
from .site_page import AXIS_STEPS, NO_PROBABILITY, ROOT, SITE_DATA
from .storage import load_latest, replace_file


# ==================================================
#  第 1 區  固定的設定
# ==================================================

# 四個參數各有幾種：仰角 28、左右 9、旋球 59、強度 99
SIZES = []
for _key, _label, maximum in PARAMETERS:
    SIZES.append(maximum)
ANGLES, POSITIONS, SPINS, STRENGTHS = SIZES

# 進度條一共有幾步，每一種仰角算一步
STEPS = ANGLES

# 一次同時算幾批
WORKERS = 2

# 「指定落點」：命中機會至少六成，才算打得中
HIT_CHANCE = 0.6

# 「指定落點」的球速分三段：慢球、中速、快球，各是強度幾號到幾號
SPEEDS = ((1, 20), (21, 40), (41, 99))

# 「指定落點」的旋球分八個方向，每個方向 45 度；旋球每加一號，旋鈕轉 6 度
DIRECTIONS = 8
DIRECTION_DEGREES = 45
SPIN_DEGREES = 6

# 「換一組」：同一種球最多準備 5 組參數
MOST_ANSWERS = 5

# 「換一組」：仰角差 3 以上，或強度差 5 以上，才算不同的一組
ANGLE_GAP = 3
STRENGTH_GAP = 5


# ==================================================
#  第 2 區  從頭到尾做一次
# ==================================================

def build_site_table(published, directory, progress):
    """
    做什麼：重算整張答案表，換掉舊的
    輸入：
        published  正在使用的模型
        directory  答案表要存在哪個資料夾
        progress   回報進度用的函式，每次告訴它做完幾步
    輸出：沒有，直接存成兩個檔案
    """
    # 第 1 步：算出每一組參數的答案，這一步最花時間
    table = compute_table(published.models, progress)
    packed = encode(table)

    # 第 2 步：找出「指定落點」的答案
    chances = cell_chances(published.spreads)
    targets = find_targets(table, chances)

    # 第 3 步：整理網頁查表時要用的資料
    report = published.report
    info = {
        "run_id": report["run_id"],
        "table_sha256": sha256(packed).hexdigest(),  # 指紋，用來確認兩個檔案是同一次算的
        "sizes": SIZES,
        "chances": chances,
        "targets": targets,
        "accuracy": hit_rates(report["validation_hits"], report["evaluation"]),
        "report": report,
    }
    text = json.dumps(info, ensure_ascii=False, separators=(",", ":"), allow_nan=False)

    # 第 4 步：存成兩個檔案
    directory.mkdir(parents=True, exist_ok=True)
    replace_file(directory / "predictions.bin", packed)
    replace_file(directory / "predictions.json", text.encode())


def main():
    """
    做什麼：在終端機執行這個檔案時，用現在的模型重算答案表
    輸入：沒有
    輸出：沒有，直接存成檔案
    """
    published = load_latest(ROOT / "data" / "artifacts")
    if published is None:
        raise SystemExit("還沒有訓練好的模型，請先完成訓練。")

    build_site_table(published, SITE_DATA, show_progress)
    print(f"\n答案表已更新：{SITE_DATA}")


def show_progress(completed):
    """
    做什麼：在終端機顯示做完幾 %
    輸入：做完幾步
    輸出：沒有
    """
    # 最前面的 \r 是回到這一行的開頭，數字才會在原地更新
    print(f"\r已完成 {100 * completed // STEPS}%", end="", flush=True)


# ==================================================
#  第 3 區  算出每一組參數的答案
# ==================================================

def compute_table(models, progress):
    """
    做什麼：算出全部 147 萬組參數的答案
    輸入：
        models    訓練好的模型
        progress  回報進度用的函式
    輸出：三列，分別是落點 X、落點 Y 和有效球機率，每組參數一欄

    順序像數字的位數一樣：最後面的強度變得最快，最前面的仰角變得最慢。
    """
    # 第 1 步：分成很多批，仰角和左右都相同的算一批，一共 28 × 9 批
    blocks = []
    for angle in range(1, ANGLES + 1):
        for position in range(1, POSITIONS + 1):
            blocks.append((models, angle, position))

    # 第 2 步：兩批同時算，照順序收回來；每開始一種仰角，就回報前面做完幾種
    results = []
    with ThreadPoolExecutor(WORKERS) as pool:
        for block, result in zip(blocks, pool.map(predict_block, blocks)):
            _models, angle, position = block
            if position == 1:
                progress(angle - 1)
            results.append(result)

    # 第 3 步：全部接成一張表
    return np.concatenate(results, axis=1)


def predict_block(block):
    """
    做什麼：算一批答案，仰角和左右固定，旋球和強度每一種都算
    輸入：(模型, 仰角, 左右)
    輸出：三列，分別是落點 X、落點 Y 和有效球機率
    """
    models, angle, position = block

    # 第 1 步：列出這一批的每一組參數
    settings = np.empty((SPINS * STRENGTHS, 4), dtype=int)
    settings[:, 0] = angle
    settings[:, 1] = position
    settings[:, 2] = np.repeat(np.arange(1, SPINS + 1), STRENGTHS)    # 1, 1, 1, …… 59, 59
    settings[:, 3] = np.tile(np.arange(1, STRENGTHS + 1), SPINS)      # 1, 2, 3, …… 98, 99

    # 第 2 步：猜落點
    x = landing_hundredths(predict_axis(models["x"], settings))
    y = landing_hundredths(predict_axis(models["y"], settings))

    # 第 3 步：猜是有效球的機率
    if "valid" in models:
        valid = whole_percents(valid_probability(models["valid"], settings))
    else:
        valid = np.full(len(settings), NO_PROBABILITY)

    return np.stack((x, y, valid))


def cell_chances(spreads):
    """
    做什麼：算每一種座標落在五格的機率，網頁查表就好，不用再寫一份算法
    輸入：落點在前後、左右各會散開多寬
    輸出：x 和 y 各有 401 列（1.00、1.01、…… 5.00），每列是落在五格的機率
    """
    coordinates = np.arange(100, 501) / 100
    x_spread, y_spread = spreads
    return {
        "x": np.round(axis_probabilities(coordinates, x_spread), 4).tolist(),
        "y": np.round(axis_probabilities(coordinates, y_spread), 4).tolist(),
    }


# ==================================================
#  第 4 區  把答案變小，檔案才不會太大
# ==================================================

def landing_hundredths(values):
    """
    做什麼：把落點存到小數第二位，例如 3.274 存成 327
    輸入：很多個落點
    輸出：很多個整數，單位是一百分之一格

    四捨五入不能讓球換格：1.497 還是第 1 格，所以存成 149，不能存成 150。
    """
    # 第 1 步：乘以 100，再四捨五入
    values = np.asarray(values, dtype=float)
    stored = np.floor(values * 100 + 0.5).astype(np.int64)

    # 第 2 步：存好以後跑到下一格的，退回來一點點
    cell_before = np.floor(values + 0.5)
    cell_after = (stored + 50) // 100
    stored[cell_after > cell_before] -= 1
    return stored


def whole_percents(probabilities):
    """
    做什麼：把有效球機率存成整數，例如 0.834 存成 83（%）
    輸入：很多個機率，在 0～1 之間
    輸出：很多個整數，在 0～100 之間

    四捨五入不能跨過分界：19.7% 還是「極可能無效」，所以存成 19，不能存成 20。
    """
    # 第 1 步：換成 %，再四捨五入
    percents = np.asarray(probabilities, dtype=float) * 100
    stored = np.floor(percents + 0.5).astype(np.int64)

    # 第 2 步：剛好跨過 20%、50%、80% 的，退回來 1
    for band in VALIDITY_BANDS[1:-1]:
        limit = round(band * 100)
        crossed = (stored == limit) & (percents < band * 100)
        stored[crossed] -= 1
    return stored


def encode(table):
    """
    做什麼：把每組參數的三個答案合成一個數字，再存成三個位元組
    輸入：compute_table 算好的表
    輸出：要存進 predictions.bin 的內容

    就像把時、分、秒換算成總秒數：一個數字就能記三件事，要用的時候再拆開。
    每組都一樣長，網頁才知道要的答案在檔案的哪裡，只下載那一小段就好。
    """
    # 第 1 步：三個答案合成一個數字（落點最小是 100，先減掉才會從 0 開始）
    x, y, valid = table
    numbers = (valid * AXIS_STEPS + (y - 100)) * AXIS_STEPS + (x - 100)

    # 第 2 步：拆成三個位元組，每個位元組可以記 0～255
    high = numbers // 65536
    middle = numbers // 256 % 256
    low = numbers % 256
    return np.column_stack((high, middle, low)).astype(np.uint8).tobytes()


# ==================================================
#  第 5 區  「指定落點」用的答案
#
#  由大到小，一層一層往下挑：
#  全部的格子 find_targets → 其中一格 best_balls → 其中一種球 pick_different
# ==================================================

def find_targets(table, chances):
    """
    做什麼：25 格各列一份清單，寫好打得中的每一種球，要用哪幾組參數
    輸入：
        table    compute_table 算好的表
        chances  每一種座標落在五格的機率
    輸出：targets[前後][左右] 就是那一格的清單
    """
    # 第 1 步：換回原本的單位，落點是 1.00～5.00，有效球機率是 0～1
    x, y, valid = table
    valid = np.where(valid == NO_PROBABILITY, 100, valid)  # 沒有有效球的模型，就當作一定有效
    answers = np.stack((x, y, valid)) / 100
    valid_hits = answers[2]

    # 第 2 步：列出表裡每一欄是哪一組參數（從 0 算起，所以要加 1），再分成 24 種球
    settings = np.indices(SIZES).reshape(4, -1) + 1
    kinds = split_kinds(settings)

    # 第 3 步：25 格一格一格找
    x_chances = np.array(chances["x"])
    y_chances = np.array(chances["y"])
    targets = []
    for target_x in range(5):
        row = []
        for target_y in range(5):
            # 命中機會 = 有效球的機率 × 前後剛好的機率 × 左右剛好的機率
            x_hits = x_chances[x - 100, target_x]
            y_hits = y_chances[y - 100, target_y]
            hits = valid_hits * x_hits * y_hits
            row.append(best_balls(kinds, hits, settings, answers))
        targets.append(row)
    return targets


def split_kinds(settings):
    """
    做什麼：把全部的參數分成 24 種球（3 段球速 × 8 個旋球方向）
    輸入：表裡每一欄的四個參數
    輸出：24 種球的清單，每一種是（球速, 旋球方向, 在表裡的哪幾欄）

    旋球方向從上旋開始，照旋鈕轉一圈：
    0 上旋、1 左側上旋、2 左側旋、3 左側下旋、4 下旋、5 右側下旋、6 右側旋、7 右側上旋
    """
    # 第 1 步：看每一欄的旋球最靠近哪個方向
    _angle, _position, spin, strength = settings
    degrees = (spin - 1) * SPIN_DEGREES
    directions = np.round(degrees / DIRECTION_DEGREES) % DIRECTIONS

    # 第 2 步：一種一種球找出是哪幾欄
    kinds = []
    for speed, (slowest, fastest) in enumerate(SPEEDS):
        same_speed = (strength >= slowest) & (strength <= fastest)
        for direction in range(DIRECTIONS):
            columns = np.flatnonzero(same_speed & (directions == direction))
            kinds.append((speed, direction, columns))
    return kinds


def best_balls(kinds, hits, settings, answers):
    """
    做什麼：一格裡打得中的每一種球，各挑出最準的幾組參數
    輸入：
        kinds     split_kinds 分好的 24 種球
        hits      表裡每一欄打中這一格的機會
        settings  表裡每一欄的四個參數
        answers   表裡每一欄的落點和有效球機率
    輸出：一份清單，每一筆是一組參數；同一種球排在一起，最準的排最前面
    """
    balls = []
    for speed, direction, columns in kinds:
        # 第 1 步：這種球只留下打得中這一格的參數
        good = columns[hits[columns] >= HIT_CHANCE]

        # 第 2 步：從裡面挑出最準的幾組，一組一組記下來
        for column in pick_different(good, hits, settings):
            angle, position, spin, strength = settings[:, column].tolist()
            x, y, valid = answers[:, column].tolist()
            balls.append({
                "speed": speed,
                "direction": direction,
                "angle": angle,
                "position": position,
                "spin": spin,
                "strength": strength,
                "x": x,
                "y": y,
                "valid": valid,
                "chance": round(float(hits[column]), 6),  # 命中機會
                "count": len(good),                       # 這種球有幾組參數打得中
            })
    return balls


def pick_different(columns, hits, settings):
    """
    做什麼：從打得中的參數裡，挑出最準的幾組給「換一組」用，差不多的只留一組
    輸入：
        columns   打得中的參數，在表裡的哪幾欄
        hits      表裡每一欄打中這一格的機會
        settings  表裡每一欄的四個參數
    輸出：挑出來的是哪幾欄，最準的排最前面
    """
    angle, _position, _spin, strength = settings
    picked = []

    # 還有剩下的、也還沒挑滿，就一直重複第 1～2 步
    while len(columns) > 0 and len(picked) < MOST_ANSWERS:
        # 第 1 步：從剩下的裡面，挑最準的一組
        best = columns[hits[columns].argmax()]
        picked.append(best)

        # 第 2 步：和它差不多的都拿掉，剩下明顯不同的
        angle_gap = abs(angle[columns] - angle[best])
        strength_gap = abs(strength[columns] - strength[best])
        different = (angle_gap >= ANGLE_GAP) | (strength_gap >= STRENGTH_GAP)
        columns = columns[different]

    return picked


# 直接執行這個檔案的時候，才會做 main
if __name__ == "__main__":
    main()
