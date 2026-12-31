"""答案表：把正式模型對每一種參數組合的答案先算好，網頁直接查表，不必連到這台電腦。

公開網站的「落點預測」查它；「指定落點」要從全部組合裡挑一組，系統和公開網站都查它。
訓練完成後會自動重算；也可以單獨執行 `python -m backend.site_table`。
表裡只有模型的答案和成績統計，不含原始 Excel 與模型本身。
"""

import json
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from hashlib import sha256
from itertools import product

import numpy as np

from .evaluation import VALIDITY_BANDS, axis_probabilities, hit_rates
from .excel_loader import PARAMETERS
from .models import predict_axis, valid_probability
from .site_page import ANSWER_BYTES, AXIS_STEPS, NO_PROBABILITY, ROOT, SITE_DATA
from .storage import load_latest, replace_file


# 四參數各有幾種：仰角 28、左右 9、旋球 59、強度 99。表依這個順序排，強度變化最快。
SIZES = tuple(maximum for _, _, maximum in PARAMETERS)
# 一次算「同一個仰角、同一個左右位置」的全部旋球和強度，共 28 × 9 批。
BLOCKS = tuple(product(*(range(1, size + 1) for size in SIZES[:2])))
# 進度以仰角為單位，共 28 步。
STEPS = SIZES[0]
WORKERS = 2
CELLS = 5
# 指定落點：命中機會（是有效球、又落在那一格）至少這麼高，才算「打得中」。
HIT_CHANCE = 0.6


def landing_hundredths(values):
    """落點座標存到小數第二位。四捨五入不能讓球換格：1.497 仍屬第 1 格，存成 1.49 而不是 1.50。"""
    values = np.asarray(values, dtype=float)
    stored = np.floor(values * 100 + 0.5).astype(np.int64)
    return stored - ((stored + 50) // 100 > np.floor(values + 0.5))


def whole_percents(probabilities):
    """有效球機率存成整數百分比；19.7% 存成 19，不會因四捨五入跨過「極可能無效」等分界。"""
    percents = np.asarray(probabilities, dtype=float) * 100
    stored = np.floor(percents + 0.5).astype(np.int64)
    for limit in VALIDITY_BANDS[1:-1]:
        stored -= (stored == round(limit * 100)) & (percents < limit * 100)
    return stored


def predict_block(models, block):
    """一批參數的答案，三列分別是 X、Y（百分之一格）與有效球機率（%）。"""
    rest = np.indices(SIZES[2:]).reshape(2, -1).T + 1
    settings = np.column_stack((np.tile(block, (len(rest), 1)), rest))
    valid = models.get("valid")
    return np.stack((
        landing_hundredths(predict_axis(models["x"], settings)),
        landing_hundredths(predict_axis(models["y"], settings)),
        np.full(len(rest), NO_PROBABILITY) if valid is None else whole_percents(valid_probability(valid, settings)),
    ))


def compute_table(models, progress):
    """依序算完全部組合；每開始一個仰角，回報前面完成了幾個。"""
    results = []
    with ThreadPoolExecutor(WORKERS) as pool:
        for (angle, position), result in zip(BLOCKS, pool.map(partial(predict_block, models), BLOCKS), strict=True):
            if position == 1:
                progress(angle - 1)
            results.append(result)
    return np.concatenate(results, axis=1)


def encode(table):
    """每組參數的三個答案合成一個數字，就像把時、分、秒換算成總秒數，剛好放進三個位元組。

    每組一樣長，網頁才算得出要的答案在檔案的哪裡，只下載那一小段，不必先下載整份。
    """
    x, y, valid = table
    numbers = (valid * AXIS_STEPS + y - 100) * AXIS_STEPS + x - 100
    return numbers.astype(">u4").view(np.uint8).reshape(-1, 4)[:, -ANSWER_BYTES:].tobytes()


def cell_chances(spreads):
    """每種座標落在五格的機率。座標只有 1.00～5.00 這 401 種，先算好，網頁就不必再寫一份算法。"""
    if not spreads:
        return None
    coordinates = np.arange(100, CELLS * 100 + 1) / 100
    return {
        axis: np.round(axis_probabilities(coordinates, spread), 4).tolist()
        for axis, spread in zip("xy", spreads, strict=True)
    }


def encode_targets(table, packed, chances):
    """「指定落點」的表：想打哪一格，每一種球（旋球和強度）的仰角和左右位置要調多少。

    25 格各一段，網頁只下載選到的那一格，約 29 KB。每種球五個位元組：命中機會最高的是第幾種仰角和左右位置、
    那一組的答案（和 encode() 的一樣），以及有幾種仰角和左右位置打得中。
    """
    if chances is None:
        return b""
    aims = SIZES[0] * SIZES[1]
    x, y, valid = table.reshape(3, aims, -1)
    valid = np.where(valid == NO_PROBABILITY, 100, valid) / 100
    answers = np.frombuffer(packed, np.uint8).reshape(aims, -1, ANSWER_BYTES)
    along, across = (np.array(chances[axis]) for axis in "xy")
    cells = []
    for row, column in product(range(CELLS), repeat=2):
        hits = valid * along[x - 100, row] * across[y - 100, column]
        best = hits.argmax(axis=0)
        cells.append(np.column_stack((
            best, answers[best, np.arange(best.size)], (hits >= HIT_CHANCE).sum(axis=0),
        )))
    return np.concatenate(cells).astype(np.uint8).tobytes()


def describe(published, chances, packed, targets):
    """網頁除了表以外需要的資料：每種座標對應的五格機率、對沒測過的參數有多準，以及「模型成績」頁的報表。

    另外記下兩張表的指紋，更新網站時才能確認這些檔案是同一次算出來的（見 site_page.py 的 check_table()）。
    """
    report = published.report
    return {
        "run_id": report["run_id"],
        "table_sha256": sha256(packed).hexdigest(),
        "targets_sha256": sha256(targets).hexdigest(),
        "sizes": SIZES,
        "chances": chances,
        "accuracy": hit_rates(report["validation_hits"], report["evaluation"]),
        "report": report,
    }


def build_site_table(published, directory, progress):
    """重算整張表並取代網站上的舊表。"""
    table = compute_table(published.models, progress)
    packed = encode(table)
    chances = cell_chances(published.spreads)
    targets = encode_targets(table, packed, chances)
    description = json.dumps(
        describe(published, chances, packed, targets), ensure_ascii=False, separators=(",", ":"), allow_nan=False,
    )
    directory.mkdir(parents=True, exist_ok=True)
    replace_file(directory / "predictions.bin", packed)
    replace_file(directory / "targets.bin", targets)
    replace_file(directory / "predictions.json", description.encode())


def main():
    published = load_latest(ROOT / "data" / "artifacts")
    if published is None:
        raise SystemExit("還沒有訓練好的模型，請先完成訓練。")

    def progress(completed):
        print(f"\r已完成 {100 * completed // STEPS}%", end="", flush=True)

    build_site_table(published, SITE_DATA, progress)
    print(f"\n答案表已更新：{SITE_DATA}")


if __name__ == "__main__":
    main()
