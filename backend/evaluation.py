"""
這個檔案做什麼：算成績，看模型猜得準不準；也檢查新模型有沒有變差、Excel 有沒有記錯

目錄
  第 1 區  固定的設定
  第 2 區  一顆球猜得差多遠
  第 3 區  一整批球的成績  ← 從這裡開始看
  第 4 區  落在每一格的機率
  第 5 區  有效球機率準不準
  第 6 區  和上一版模型比較
  第 7 區  找出可能記錯的列

常看到的詞
  考卷     模型沒學過的球，拿來考它
  records  考完的紀錄，每顆球一筆，有實測的落點和模型猜的落點
"""

from collections import Counter             # 數每一種東西各有幾個
from math import dist, floor, hypot, sqrt   # 兩點距離、捨去小數、斜邊長、開根號
from statistics import mean                 # 平均

import numpy as np                          # 一次算很多數字的工具
from scipy.optimize import minimize_scalar  # 找出讓結果最小的數字
from scipy.special import ndtr              # 常態分布（鐘形曲線）的機率
from sklearn.metrics import roc_auc_score   # 算 AUC：分不分得出有效球和無效球

from .excel_loader import is_valid


# ==================================================
#  第 1 區  固定的設定
# ==================================================

# 有效球機率分成這幾段來檢查，例如機率說 20% 時，實測是不是真的大約兩成有效
VALIDITY_BANDS = (0.0, 0.2, 0.5, 0.8, 1.0)

# 五格的邊界：1.5 以下是第 1 格，1.5～2.5 是第 2 格，依此類推（np.inf 是無限大）
CELL_EDGES = np.array([-np.inf, 1.5, 2.5, 3.5, 4.5, np.inf])

# 每一格的機率裡，留 2% 給偶爾離譜的球，平均分給五格
# 2026-12-24 驗證過：說 37% 的格子實際 37%，說 58% 的實際 61%，說 77% 的實際 77%
STRAY_SHARE = 0.02

# 新舊兩版至少要有這麼多組相同的參數，比起來才有意義
MIN_SHARED_SETTINGS = 100

# 誤差範圍取 95%，統計上就是 1.96 個標準誤
CONFIDENCE = 1.96

# 一列的平均落點離模型猜的超過這麼多格，就請使用者核對
# 2026-12-24 試過：故意抄成隔壁列的，八成抓得到；沒動過的列也有約 3.6% 會被列出來
LANDING_GAP = 1.2

# 模型有這麼大的把握，實測卻整列相反，也請使用者核對
SURE = 0.97

# 落點離隔壁列猜的不到這麼多格，算是「像隔壁列的結果」
NEIGHBOUR_GAP = 0.6


# ==================================================
#  第 2 區  一顆球猜得差多遠
# ==================================================

def landing_errors(actual, predicted):
    """
    做什麼：算一顆球猜得差多遠
    輸入：
        actual     實測的落點 (X, Y)
        predicted  模型猜的落點 (X, Y)
    輸出：dx 前後差幾格、dy 左右差幾格、distance 直線距離差幾格
    """
    dx = float(predicted[0] - actual[0])
    dy = float(predicted[1] - actual[1])
    return {"dx": dx, "dy": dy, "distance": hypot(dx, dy)}


def nearest_cell(x, y):
    """
    做什麼：看猜的座標落在哪一格，也就是四捨五入
    輸入：猜的 x 和 y，例如 2.6 和 3.1
    輸出：格子，例如 (3, 3)
    """
    return floor(x + 0.5), floor(y + 0.5)


# ==================================================
#  第 3 區  一整批球的成績
# ==================================================

def evaluate(records, x_key="predicted_x", y_key="predicted_y"):
    """
    做什麼：算一整批球平均差多遠
    輸入：
        records  考完的紀錄
        x_key    猜的 X 記在哪個欄位
        y_key    猜的 Y 記在哪個欄位
    輸出：前後（x）、左右（y）和整顆球的平均誤差
    """
    # 第 1 步：算出每顆球差多遠
    errors = []
    for record in records:
        actual = (record["actual_x"], record["actual_y"])
        predicted = (record[x_key], record[y_key])
        errors.append(landing_errors(actual, predicted))

    # 第 2 步：前後和左右分開算
    metrics = {"balls": len(errors)}
    for axis in ("x", "y"):
        sizes = []    # 差幾格，不管往哪一邊
        squares = []  # 差幾格的平方，差越多的球罰越重
        for error in errors:
            difference = error["d" + axis]
            sizes.append(abs(difference))
            squares.append(difference ** 2)

        mse = mean(squares)
        metrics[axis] = {"mae": mean(sizes), "mse": mse, "rmse": sqrt(mse)}

    # 第 3 步：再算整顆球的直線距離
    distances = []
    for error in errors:
        distances.append(error["distance"])
    metrics["mean_distance"] = mean(distances)
    metrics["rmse_distance"] = sqrt(metrics["x"]["mse"] + metrics["y"]["mse"])

    return metrics


def validation_hits(records):
    """
    做什麼：數一數猜中幾顆球
    輸入：考完的紀錄
    輸出：same_cell 猜中同一格的球數、within_one 差 1 格以內的球數
    """
    same_cell = 0
    within_one = 0

    for record in records:
        predicted = nearest_cell(float(record["predicted_x"]), float(record["predicted_y"]))
        actual = (int(record["actual_x"]), int(record["actual_y"]))
        if predicted == actual:
            same_cell += 1
        if float(record["distance"]) <= 1:
            within_one += 1

    return {"same_cell": same_cell, "within_one": within_one}


def hit_rates(hits, evaluation):
    """
    做什麼：把猜中的球數換成比例，讓使用者知道這類預測大概多準
    輸入：
        hits        validation_hits 數出來的球數
        evaluation  evaluate 算出來的平均誤差
    輸出：球數、猜中同一格的比例、差 1 格以內的比例、平均差幾格
    """
    balls = evaluation["balls"]
    return {
        "balls": balls,
        "same_cell": hits["same_cell"] / balls,
        "within_one": hits["within_one"] / balls,
        "mean_distance": evaluation["mean_distance"],
    }


# ==================================================
#  第 4 區  落在每一格的機率
#
#  想法：球大多落在猜的座標附近，離得越遠機率越低，像一個鐘形
# ==================================================

def axis_probabilities(centers, spread):
    """
    做什麼：算球落在第 1～5 格的機率，前後和左右分開算，這裡一次只算一邊
    輸入：
        centers  模型猜的座標，一個或很多個都可以
        spread   落點平常會散開多寬
    輸出：每個座標一列，每列 5 個機率
    """
    # 第 1 步：每個格子邊界離猜的座標多遠
    centers = np.reshape(centers, (-1, 1))
    distances = (CELL_EDGES - centers) / spread

    # 第 2 步：ndtr 是「落在邊界左邊」的機率，相鄰兩個相減，就是落在那一格的機率
    inside = np.diff(ndtr(distances), axis=1)

    # 第 3 步：98% 照上面的機率分，2% 平均分給五格
    return (1 - STRAY_SHARE) * inside + STRAY_SHARE / 5


def landing_spread(predicted, actual):
    """
    做什麼：從考卷的球，估計落點平常會散開多寬
    輸入：
        predicted  每顆球猜的座標（只看前後，或只看左右）
        actual     每顆球實測在第幾格
    輸出：最符合實測的寬度
    """
    rows = np.arange(len(actual))
    cells = np.asarray(actual, dtype=int) - 1

    # 這個寬度有多不像實測：實測那一格的機率越低，數字越大
    def mismatch(spread):
        chances = axis_probabilities(predicted, spread)[rows, cells]
        return -np.log(chances).sum()

    # 在 0.1～2 格之間，找出最像實測的寬度
    best = minimize_scalar(mismatch, bounds=(0.1, 2), method="bounded")
    return float(best.x)


def cell_probabilities(x, y, spreads):
    """
    做什麼：算有效球落在 25 格的機率，網頁上的熱圖就是用它畫的
    輸入：
        x, y     模型猜的座標
        spreads  前後、左右各會散開多寬
    輸出：5 列 × 5 欄的機率，全部加起來是 1
    """
    x_spread, y_spread = spreads
    x_chances = axis_probabilities(x, x_spread)[0]
    y_chances = axis_probabilities(y, y_spread)[0]

    # 落在某一格的機率 = 前後落在那一格的機率 × 左右落在那一格的機率
    return np.outer(x_chances, y_chances).tolist()


# ==================================================
#  第 5 區  有效球機率準不準
# ==================================================

def summarize_validity(labels, probabilities, baseline):
    """
    做什麼：檢查「有效球機率」準不準，並和最簡單的猜法比較
    輸入：
        labels         每顆球是不是有效球，是 1、不是 0
        probabilities  模型說的有效機率
        baseline       最簡單的猜法：每顆球都猜整體的有效比例
    輸出：各種成績，會放進報表
    """
    # 第 1 步：把機率分段，數每一段有幾顆球、實際有幾顆是有效球
    bands = []
    for low, high in zip(VALIDITY_BANDS, VALIDITY_BANDS[1:]):
        # 最後一段要包含 100%，其他段不包含上限
        if high < 1:
            inside = (probabilities >= low) & (probabilities < high)
        else:
            inside = (probabilities >= low) & (probabilities <= high)

        bands.append({
            "low": low,
            "high": high,
            "balls": int(inside.sum()),
            "valid_balls": int(labels[inside].sum()),
        })

    # 第 2 步：AUC 要同時有「有效」和「無效」的球才能算
    auc = None
    if 0 < labels.sum() < labels.size:
        auc = float(roc_auc_score(labels, probabilities))

    # 第 3 步：機率過半就當作猜「有效」，算猜對的比例
    guesses = probabilities >= 0.5
    simple_guess = labels.mean() >= 0.5

    return {
        "balls": int(labels.size),
        "valid_rate": float(labels.mean()),
        "accuracy": float((guesses == labels).mean()),
        "baseline_accuracy": float((labels == simple_guess).mean()),
        "brier": float(np.mean((probabilities - labels) ** 2)),
        "baseline_brier": float(np.mean((baseline - labels) ** 2)),
        "auc": auc,
        "bands": bands,
    }


# ==================================================
#  第 6 區  和上一版模型比較
# ==================================================

def get_parameters(record):
    """
    做什麼：從一筆紀錄拿出四個參數
    輸入：一顆球的紀錄
    輸出：(仰角, 左右, 旋球, 強度)
    """
    return (record["angle"], record["position"], record["spin"], record["strength"])


def held_out_predictions(records):
    """
    做什麼：整理出每組參數當考卷時，模型猜的落點
    輸入：考完的紀錄
    輸出：例如 {(20, 5, 1, 45): (2.19, 3.0)}，左邊是四個參數，右邊是猜的落點
    """
    predictions = {}
    for record in records:
        # 同一組參數的球都在同一份考卷，猜的落點一樣，記一次就好
        predictions[get_parameters(record)] = (record["predicted_x"], record["predicted_y"])
    return predictions


def compare_runs(previous, records):
    """
    做什麼：拿兩版都有的舊球當同一份考卷，比誰猜中同一格的比較多
    輸入：
        previous  上一版的模型和紀錄
        records   這次考完的紀錄
    輸出：兩版的命中率和結論；相同的參數太少時是 None

    新加入的球不當考卷：萬一新資料記錯了，就分不出是模型變差，還是答案本來就錯。
    """
    # 第 1 步：整理這次的球，每組參數落在哪些格、各有幾顆
    landings = {}
    for record in records:
        parameters = get_parameters(record)
        if parameters not in landings:
            landings[parameters] = Counter()
        cell = (record["actual_x"], record["actual_y"])
        landings[parameters][cell] += 1

    # 第 2 步：兩版都有的參數，數一數兩版各猜中幾顆
    predictions = held_out_predictions(records)
    rows = []
    for parameters in landings.keys() & previous.predicted.keys():
        # 只算兩版都有的球
        shared = landings[parameters] & Counter(previous.measured[parameters])
        if not shared:
            continue

        old_x, old_y = previous.predicted[parameters]
        new_x, new_y = predictions[parameters]
        before = shared[nearest_cell(old_x, old_y)]
        after = shared[nearest_cell(new_x, new_y)]
        rows.append((shared.total(), before, after))

    # 第 3 步：相同的參數太少，比了也不準
    if len(rows) < MIN_SHARED_SETTINGS:
        return None

    # 第 4 步：算新版的命中率多了多少（gain），和誤差範圍（margin）
    # 同一組參數的球通常一起對、一起錯，所以誤差範圍一組一組算，不是一顆一顆算
    balls, before, after = np.array(rows).T
    total = int(balls.sum())
    change = after - before
    gain = change.sum() / total
    margin = CONFIDENCE * sqrt(((change - gain * balls) ** 2).sum()) / total

    # 第 5 步：差距要超過誤差範圍，才算真的變準或變差
    if gain > margin:
        verdict = "better"
    elif gain < -margin:
        verdict = "worse"
    else:
        verdict = "same"

    return {
        "balls": total,
        "before": int(before.sum()) / total,
        "after": int(after.sum()) / total,
        "margin": margin,
        "verdict": verdict,
    }


# ==================================================
#  第 7 區  找出可能記錯的列
# ==================================================

def suspicious_rows(balls, records, chances, new_ids):
    """
    做什麼：列出 Excel 裡值得再核對一次的列
    輸入：
        balls    全部的球
        records  考完的紀錄
        chances  每顆球當考卷時，模型說的有效機率；沒有這個模型時是 None
        new_ids  這次新加入的檔案編號；有新檔案就只看新檔案
    輸出：檢查了幾列，和值得核對的是哪些列

    只提醒，不會自動刪除：猜不中也可能是那次機台飄了，猜不中就刪，成績會虛高。
    """
    # 第 1 步：把球照「檔案和工作表」、「第幾列」分好
    sheets = {}
    for index, ball in enumerate(balls):
        if new_ids and ball.file_id not in new_ids:
            continue

        sheet = (ball.file_id, ball.sheet)
        if sheet not in sheets:
            sheets[sheet] = {}
        if ball.row not in sheets[sheet]:
            sheets[sheet][ball.row] = []
        sheets[sheet][ball.row].append(index)

    # 第 2 步：一張一張工作表檢查
    predictions = held_out_predictions(records)
    checked = 0
    found = []
    for rows in sheets.values():
        checked += len(rows)
        found.extend(check_sheet(balls, list(rows.values()), predictions, chances))

    return {"checked": checked, "new_only": bool(new_ids), "rows": found}


def check_sheet(balls, rows, predictions, chances):
    """
    做什麼：檢查一張工作表，找出和模型猜的差很多的列
    輸入：
        balls        全部的球
        rows         每一列有哪些球，記的是在 balls 裡的位置
        predictions  每組參數當考卷時，模型猜的落點
        chances      每顆球當考卷時，模型說的有效機率
    輸出：值得核對的列
    """
    # 第 1 步：查出每一列模型猜會落在哪裡
    expected = []
    for row in rows:
        first = balls[row[0]]
        expected.append(predictions.get(first.parameters))

    # 第 2 步：一列一列檢查
    found = {}
    shifts = {}
    for position, row in enumerate(rows):
        reason, center = find_problem(balls, row, expected[position], chances)
        if reason is None:
            continue

        first = balls[row[0]]
        raw_landings = []
        for index in row:
            raw_landings.append(balls[index].raw_landing.strip())
        found[position] = {
            "filename": first.filename,
            "sheet": first.sheet,
            "row": first.row,
            "parameters": first.parameters,
            "landings": raw_landings,
            "reason": reason,
            "predicted": expected[position],
            "like_row": None,
        }

        # 落點差很多的列，再看是不是像上一列（-1）或下一列（1）的結果，可能是抄錯列
        if reason == "landing":
            for step in (-1, 1):
                if 0 <= position + step < len(rows):
                    neighbour = expected[position + step]
                    if neighbour is not None and dist(center, neighbour) < NEIGHBOUR_GAP:
                        shifts[position] = step

    # 第 3 步：單獨一列像隔壁列多半是巧合；附近也有別列往同一邊錯開，才提醒可能整段抄錯
    for position, step in shifts.items():
        for distance in (-2, -1, 1, 2):
            if shifts.get(position + distance) == step:
                neighbour_row = rows[position + step]
                found[position]["like_row"] = balls[neighbour_row[0]].row

    return list(found.values())


def find_problem(balls, row, expected, chances):
    """
    做什麼：看一列的實測和模型猜的合不合
    輸入：
        balls     全部的球
        row       這一列有哪些球，記的是在 balls 裡的位置
        expected  模型猜這一列會落在哪裡
        chances   每顆球當考卷時，模型說的有效機率
    輸出：有什麼問題（沒問題是 None），和這一列的平均落點

    問題有三種：landing 落點差很多、invalid 該有效卻全部無效、valid 該無效卻全部有效
    """
    # 第 1 步：算這一列有效球的平均落點
    landings = []
    for index in row:
        if is_valid(balls[index].landing):
            landings.append(balls[index].landing)

    center = None
    if landings:
        center = np.mean(landings, axis=0)

    # 第 2 步：平均落點離模型猜的太遠
    if landings and dist(center, expected) > LANDING_GAP:
        return "landing", center

    # 第 3 步：模型很有把握，實測卻整列相反
    if chances is not None:
        chance = chances[row[0]]
        if len(landings) == 0 and chance >= SURE:
            return "invalid", center
        if len(landings) == len(row) and chance <= 1 - SURE:
            return "valid", center

    return None, center
