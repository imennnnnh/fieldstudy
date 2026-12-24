"""訓練完的把關：這一版有沒有比上一版差，以及哪幾列的紀錄值得再核對一次。

兩件事都只看留出預測（猜的時候沒學過那組參數），所以模型不會因為背過答案而看不出問題。
"""

from collections import Counter
from math import dist, sqrt

import numpy as np

from .evaluation import nearest_cell
from .excel_loader import PARAMETER_KEYS, is_valid


# 兩版至少要有這麼多組相同的參數，比起來才有意義。
MIN_SHARED_SETTINGS = 100
# 95% 的誤差範圍是正負 1.96 個標準誤。
CONFIDENCE = 1.96
# 一列的平均落點離預測超過這麼多格，就請使用者核對。
# 2026-12-24 用現有資料試過：故意抄成隔壁列的，八成抓得到；沒動過的列也有約 3.6% 會被列出來，不一定是記錯。
LANDING_GAP = 1.2
# 模型有這麼大的把握，實測卻整列相反，也請使用者核對。
SURE = 0.97
# 落點離隔壁列的預測不到這麼多格，算是「像隔壁列的結果」。
NEIGHBOUR_GAP = 0.6


def held_out_predictions(records):
    """{四參數: 留出預測的落點}；同組四參數在同一折，預測都一樣。"""
    return {
        tuple(record[key] for key in PARAMETER_KEYS): (record["predicted_x"], record["predicted_y"])
        for record in records
    }


def compare_runs(previous, records):
    """拿兩版都有的舊球當同一份考卷，比較猜中同一格的比例；相同的參數太少時回傳 None。

    新加入的球不列入考卷：新資料如果記錯了，用它來考就分不出是模型變差還是答案錯。
    同一組參數的五球通常一起對、一起錯，所以誤差範圍以「組」為單位估計。
    """
    landings = {}
    for record in records:
        parameters = tuple(record[key] for key in PARAMETER_KEYS)
        landings.setdefault(parameters, Counter())[record["actual_x"], record["actual_y"]] += 1
    predictions = held_out_predictions(records)

    rows = []
    for parameters in landings.keys() & previous.predicted.keys():
        shared = landings[parameters] & Counter(previous.measured[parameters])
        if shared:
            before, after = (
                shared[nearest_cell(*predicted[parameters])] for predicted in (previous.predicted, predictions)
            )
            rows.append((shared.total(), before, after))
    if len(rows) < MIN_SHARED_SETTINGS:
        return None

    balls, before, after = np.array(rows).T
    total = int(balls.sum())
    gain = (after - before).sum() / total
    margin = CONFIDENCE * sqrt((((after - before) - gain * balls) ** 2).sum()) / total
    return {
        "balls": total, "settings": len(rows),
        # 新模型多學了幾組參數；成績差不多時，這就是值得換上的理由。
        "added": len(landings.keys() - previous.predicted.keys()),
        "before": int(before.sum()) / total, "after": int(after.sum()) / total,
        "margin": margin,
        # 整個誤差範圍都在同一邊，才算變準或變差。
        "verdict": "better" if gain > margin else "worse" if gain < -margin else "same",
    }


def suspicious_rows(balls, records, chances, new_ids):
    """列出值得核對的列：落點離預測很遠，或模型很有把握、實測卻整列相反。

    這次有新檔案就只看新檔案。猜不中不代表記錯，也可能是那次機台飄了，所以只提醒，不自動刪除；
    因為猜不中就刪，成績會虛高。
    """
    predictions = held_out_predictions(records)
    sheets = {}
    for index, ball in enumerate(balls):
        if not new_ids or ball.file_id in new_ids:
            sheets.setdefault((ball.file_id, ball.sheet), {}).setdefault(ball.row, []).append(index)
    found = [row for sheet in sheets.values() for row in check_sheet(balls, list(sheet.values()), predictions, chances)]
    return {"checked": sum(map(len, sheets.values())), "new_only": bool(new_ids), "rows": found}


def check_sheet(balls, rows, predictions, chances):
    """檢查一張工作表；rows 依序是每一列的球在 balls 裡的位置。"""
    expected = [predictions.get(balls[row[0]].parameters) for row in rows]
    found, shifts = {}, {}
    for position, row in enumerate(rows):
        valid = [balls[index].landing for index in row if is_valid(balls[index].landing)]
        chance = None if chances is None else chances[row[0]]
        reason = None
        if valid and dist(center := np.mean(valid, axis=0), expected[position]) > LANDING_GAP:
            reason = "landing"
            for step in (-1, 1):
                neighbour = expected[position + step] if 0 <= position + step < len(rows) else None
                if neighbour and dist(center, neighbour) < NEIGHBOUR_GAP:
                    shifts[position] = step
        elif chance is not None and not valid and chance >= SURE:
            reason = "invalid"
        elif chance is not None and len(valid) == len(row) and chance <= 1 - SURE:
            reason = "valid"
        if reason:
            first = balls[row[0]]
            found[position] = {
                "filename": first.filename, "sheet": first.sheet, "row": first.row, "parameters": first.parameters,
                "landings": [balls[index].raw_landing.strip() for index in row],
                "reason": reason, "predicted": expected[position], "like_row": None,
            }
    # 單獨一列像隔壁列多半是巧合（現有資料 71 列裡約有 7 列）；附近也有別列往同一邊錯開，才提醒可能整段錯位。
    for position, step in shifts.items():
        if any(shifts.get(position + distance) == step for distance in (-2, -1, 1, 2)):
            found[position]["like_row"] = balls[rows[position + step][0]].row
    return list(found.values())
