"""
這個檔案做什麼：訓練模型。整理資料、分成五份輪流考試、選出最準的模型，再用全部的球訓練一次

目錄
  第 1 區  固定的設定
  第 2 區  整趟訓練  ← 從這裡開始看
  第 3 區  進度條
  第 4 區  整理資料：分組、找離群的球、算統計
  第 5 區  分成五份考卷
  第 6 區  估計球路的未知數
  第 7 區  考試，選出最準的模型
  第 8 區  測過的參數有多準
  第 9 區  有效球機率

什麼是「五折」
  把球分成 A～E 五份，輪流拿一份當考卷、其他四份當教材，一共考五輪。
  每顆球都剛好考一次，而且考的時候模型沒有看過它，成績才不會灌水。

常看到的詞
  training    教材，拿來訓練的球
  validation  考卷，拿來考試的球
  fold        第幾份考卷（A～E）
  groups      每顆球是第幾組參數，四個參數都一樣就是同一組
  離群的球    同一組裡，落點和大家差很多的球；不當教材，但還是要考
"""

import warnings                                  # 處理工具跳出來的提醒
from collections import Counter                  # 數每一種東西各有幾個
from statistics import mean                      # 平均

import numpy as np                               # 一次算很多數字的工具
from sklearn.metrics import mean_squared_error   # 算誤差
from sklearn.model_selection import (            # 分考卷的四種方法
    GroupKFold, KFold, StratifiedGroupKFold, StratifiedKFold,
)

from .evaluation import evaluate, hit_rates, landing_errors, summarize_validity, validation_hits
from .excel_loader import PARAMETERS, is_valid
from .models import (
    BASE_ALGORITHMS, ENSEMBLE_WEIGHTS, RANDOM_SEED,
    make_model, make_validity_model, predict_axis, single_threaded, valid_probability, within_table,
)
from .trajectory import fit_trajectories


# ==================================================
#  第 1 區  固定的設定
# ==================================================

# 五份考卷的名字
FOLDS = "ABCDE"

# 分考卷的設定：分成五份、先打亂順序、固定亂數（每次分的結果才會一樣）
SPLIT_SETTINGS = {"n_splits": 5, "shuffle": True, "random_state": RANDOM_SEED}

# 落點有兩個方向，要分開猜：第 0 欄是 X（前後）、第 1 欄是 Y（左右）
AXES = ((0, "x"), (1, "y"))
AXIS_NAMES = {"x": "前後落點", "y": "左右落點"}

# 參加比較的模型：左邊是名字，右邊是（哪一種模型, 猜第幾欄）
CANDIDATES = {
    "ETx": ("ET", 0),
    "HGBx": ("HGB", 0),
    "GPx": ("GP", 0),
    "SIMx": ("SIM", 0),
    "ENSx": ("ENS", 0),
    "ETy": ("ET", 1),
    "HGBy": ("HGB", 1),
    "GPy": ("GP", 1),
    "SIMy": ("SIM", 1),
    "ENSy": ("ENS", 1),
}

# 最簡單的猜法：每一顆都猜平均。模型一定要贏過它才有用
BASELINES = ("baseline_x", "baseline_y")

# 同一組參數至少要有幾顆有效球，才看得出哪一顆離群
OUTLIER_MIN_BALLS = 3

# 單獨一個模型的誤差，要比「平均」少 1% 以上才改用它；差不多的時候，用平均比較穩
# 例如 2026-12-23，GP 猜左右只少 0.02%，但單獨用它，測過的參數平均會從差 0.28 格變成 0.31 格
CLEARLY_BETTER = 0.99


class TrainingError(ValueError):
    """資料不夠、沒辦法訓練時用的錯誤，訊息會直接給使用者看"""


# ==================================================
#  第 2 區  整趟訓練
# ==================================================

def train(balls, counts, run_id, progress):
    """
    做什麼：從頭到尾做完一趟訓練
    輸入：
        balls     全部的球
        counts    球數統計
        run_id    這次訓練的編號
        progress  回報進度用的函式
    輸出：
        models   訓練好的模型：x 猜前後、y 猜左右、valid 猜是不是有效球
        records  每顆有效球當考卷時的紀錄
        report   成績報表
        chances  每顆球當考卷時猜的有效機率，沒有這個模型就是 None
    """
    # 第 1 步：挑出有效球，落點模型只學有效球
    valid_balls = []
    settings = set()
    for ball in balls:
        if is_valid(ball.landing):
            valid_balls.append(ball)
            settings.add(ball.parameters)

    counts = dict(counts)
    counts["training_balls"] = len(valid_balls)
    counts["training_groups"] = len(settings)
    progress("analyzing", "逐球篩選並分析有效落點", counts=counts)

    # 第 2 步：球不夠就沒辦法訓練，停下來提醒
    if not valid_balls:
        raise TrainingError("無有效球可訓練。")
    if len(settings) < len(FOLDS):
        raise TrainingError("五折驗證至少需要五組不同的有效四參數設定。")

    # 第 3 步：參數和落點各排成一張表，再找出離群的球
    features = []
    coordinates = []
    for ball in valid_balls:
        features.append(ball.parameters)
        coordinates.append(ball.landing)
    features = np.asarray(features, dtype=int)
    coordinates = np.asarray(coordinates, dtype=int)

    groups = group_numbers(features)
    outliers = outlier_mask(coordinates, groups)
    counts["outlier_balls"] = int(outliers.sum())
    summary = summarize_data(valid_balls, features, coordinates)

    # 第 4 步：分成五份考卷，教材拿掉離群的球（~ 是「不是」的意思）
    progress("splitting", "建立 A～E 五折", counts=counts)
    all_folds, split = make_folds(features, coordinates)
    folds = []
    for fold, (training, validation) in zip(FOLDS, all_folds):
        training = training[~outliers[training]]
        folds.append((training, validation))
        split["folds"][fold]["fitted_balls"] = len(training)

    # 第 5 步：另外兩種考試也先分好：測過的參數、有效球機率
    ball_folds = seen_folds(groups)
    validity_data = prepare_validity(balls)
    steps = Steps(progress, count_steps(validity_data))

    # 第 6 步：用實測的球，估計球路的未知數
    fold_physics, ball_fold_physics, physics, validity_physics = estimate_physics(
        balls, valid_balls, folds, ball_folds, validity_data, steps,
    )

    # 第 7 步：考試，看前後和左右各用哪一個模型最準
    scores, predictions, fold_names = cross_validate(
        features, coordinates, folds, fold_physics, steps,
    )
    selection = {}
    for name, fold_scores in scores.items():
        selection[name] = {"folds": fold_scores, "mean": mean(fold_scores.values())}
    winners = choose_winners(selection)

    # 第 8 步：寫下每顆球的考試紀錄
    records = []
    for index, ball in enumerate(valid_balls):
        guesses = {}
        for name, values in predictions.items():
            guesses[name] = float(values[index])
        record = validation_record(ball, fold_names[index], guesses, winners, outliers[index])
        records.append(record)

    # 第 9 步：再考一次「測過的參數」有多準
    seen = seen_evaluation(
        features, coordinates, groups, winners, ball_folds, ball_fold_physics, steps,
    )

    # 第 10 步：考完了，用全部的球（離群的除外）再訓練一次，這就是正式使用的模型
    models = {}
    for column, axis in AXES:
        steps.start("refitting", AXIS_NAMES[axis])
        algorithm, _column = CANDIDATES[winners[axis]]
        model = make_model(algorithm, column, physics)
        model.fit(features[~outliers], coordinates[~outliers, column])
        models[axis] = single_threaded(model)

    # 第 11 步：訓練猜「是不是有效球」的模型
    validity_model, validity, chances = train_validity(
        validity_data, physics, validity_physics, steps,
    )
    if validity_model is not None:
        models["valid"] = validity_model

    # 第 12 步：把成績整理成報表
    report = {
        "seen_evaluation": seen,
        "run_id": run_id,
        "data": counts,
        "data_summary": summary,
        "split": split,
        "selection": selection,
        "winners": winners,
        "validation_hits": validation_hits(records),
        "evaluation": evaluate(records),
        "baseline_evaluation": evaluate(records, "baseline_x", "baseline_y"),
        "validity": validity,
    }
    return models, records, report, chances


# ==================================================
#  第 3 區  進度條
# ==================================================

class Steps:
    """
    做什麼：記住整趟訓練做到第幾步，網頁上的進度條就是看它
    輸入：
        progress  回報進度用的函式
        total     一共有幾步
    """

    def __init__(self, progress, total):
        self.progress = progress
        self.total = total
        self.completed = 0

    def start(self, phase, message):
        """
        做什麼：要開始下一步了，先回報前面完成幾步
        輸入：
            phase    現在是哪一個階段
            message  要顯示在網頁上的文字
        輸出：沒有，直接回報進度
        """
        self.progress(phase, message, completed=self.completed, total=self.total)
        self.completed += 1


def count_steps(validity):
    """
    做什麼：算整趟訓練一共有幾步，進度條才知道有多長
    輸入：有效球機率的教材（prepare_validity 整理好的）
    輸出：總步數
    """
    folds = len(FOLDS)
    steps = folds + folds + 1                  # 估計球路：兩種考試各五次，全部的球一次
    steps += folds * 2 * len(BASE_ALGORITHMS)  # 考試：五輪 × 兩個方向 × 四個模型
    steps += folds * 2                         # 測過的參數：五輪 × 兩個方向
    steps += 2                                 # 正式的模型：兩個方向

    # 有效球機率：估計球路五次、考五輪、正式的模型一次
    if validity["reason"] is None:
        steps += folds + folds + 1
    return steps


def round_message(fold, axis=None):
    """
    做什麼：寫出進度的文字
    輸入：
        fold  第幾份考卷
        axis  猜哪個方向，不分方向就不用給
    輸出：例如「第 2 輪（共 5 輪），左右落點」
    """
    number = FOLDS.index(fold) + 1
    message = f"第 {number} 輪（共 {len(FOLDS)} 輪）"
    if axis is not None:
        message += f"，{AXIS_NAMES[axis]}"
    return message


# ==================================================
#  第 4 區  整理資料：分組、找離群的球、算統計
# ==================================================

def group_numbers(features):
    """
    做什麼：四個參數都一樣的球，給同一個組別編號
    輸入：每顆球的四個參數
    輸出：每顆球是第幾組

    同一組的球不能有的當教材、有的當考卷，不然就等於先看過答案。
    """
    _settings, groups = np.unique(features, axis=0, return_inverse=True)
    return groups.ravel()


def contiguous_runs(values):
    """
    做什麼：把靠在一起的球分成一群，中間隔超過 1 格就分開
    輸入：同一組的球各落在第幾格，例如 [3, 4, 4, 3, 1]
    輸出：每一群有哪幾顆，例如 [[4], [0, 3, 1, 2]]（數字是第幾顆，從 0 開始數）
    """
    # 第 1 步：由小到大排好，每顆都記得自己原本是第幾顆
    ordered = []
    for index in range(len(values)):
        ordered.append((values[index], index))
    ordered.sort()

    # 第 2 步：和前一顆差超過 1 格，就換新的一群
    runs = []
    previous = None
    for value, index in ordered:
        if previous is None or value - previous > 1:
            runs.append([])
        runs[-1].append(index)
        previous = value
    return runs


def outlier_mask(coordinates, groups):
    """
    做什麼：找出離群的球
    輸入：
        coordinates  每顆球的落點
        groups       每顆球是第幾組
    輸出：每顆球一個答案，True 就是離群

    同一組的球照落點分群，不在最大那一群的就是離群；前後和左右分開看。
    最大的不只一群（例如兩顆在 1、兩顆在 4），分不出誰才正常，就都留著。
    """
    outliers = np.zeros(len(coordinates), dtype=bool)

    for group in np.unique(groups):
        # 第 1 步：找出這一組的球，太少就不判斷
        members = np.flatnonzero(groups == group)
        if members.size < OUTLIER_MIN_BALLS:
            continue

        for column, _axis in AXES:
            # 第 2 步：分群，看每一群有幾顆
            runs = contiguous_runs(coordinates[members, column].tolist())
            sizes = []
            for run in runs:
                sizes.append(len(run))

            # 第 3 步：最大的只有一群，其他群的球就是離群
            biggest = max(sizes)
            if sizes.count(biggest) == 1:
                for run in runs:
                    if len(run) < biggest:
                        outliers[members[run]] = True

    return outliers


def summarize_data(balls, features, coordinates):
    """
    做什麼：算這批資料的統計，網頁上的資料分布就是用它畫的
    輸入：
        balls        全部的有效球
        features     每顆球的四個參數
        coordinates  每顆球的落點
    輸出：每一格有幾顆球、哪些格子沒有球、參數和落點的關係
    """
    # 第 1 步：數每一格有幾顆球、有哪些參數打得到
    ball_counts = Counter()
    settings = {}
    for ball in balls:
        ball_counts[ball.landing] += 1
        if ball.landing not in settings:
            settings[ball.landing] = set()
        settings[ball.landing].add(ball.parameters)

    # 第 2 步：照 5 × 5 排好，順便記下沒有球的、參數太少的格子
    grid = []
    unobserved = []
    sparse = []
    for y in range(1, 6):
        row = []
        for x in range(1, 6):
            total = ball_counts[(x, y)]
            kinds = len(settings.get((x, y), ()))
            row.append({"balls": total, "groups": kinds})

            if total == 0:
                unobserved.append([x, y])
            elif kinds < len(FOLDS):
                sparse.append({"x": x, "y": y, "balls": total, "groups": kinds})
        grid.append(row)

    # 第 3 步：前後的每一排、左右的每一排，各加起來有幾顆
    x_counts = [0, 0, 0, 0, 0]
    y_counts = [0, 0, 0, 0, 0]
    for y in range(5):
        for x in range(5):
            x_counts[x] += grid[y][x]["balls"]
            y_counts[y] += grid[y][x]["balls"]

    # 第 4 步：算參數和落點兩兩之間的關係
    labels = []
    for _key, label, _maximum in PARAMETERS:
        labels.append(label)
    labels.append("實測 X")
    labels.append("實測 Y")
    matrix = correlation_matrix(np.column_stack((features, coordinates)))

    return {
        "x_counts": x_counts,
        "y_counts": y_counts,
        "grid": grid,
        "unobserved_cells": unobserved,
        "min_observed_balls": min(ball_counts.values()),
        "sparse_cells": sparse,
        "pearson": {"labels": labels, "matrix": matrix},
    }


def correlation_matrix(columns):
    """
    做什麼：算每兩欄的相關係數，看它們會不會一起變大或變小
    輸入：一張表，每一欄是一種數字
    輸出：每兩欄一個 -1～1 的數字；整欄都一樣的算不出來，是 None
    """
    # 第 1 步：先準備一張全部是 None 的表
    size = columns.shape[1]
    matrix = []
    for _row in range(size):
        matrix.append([None] * size)

    # 第 2 步：找出數字有變化的欄，只有它們能算
    varying = np.flatnonzero(np.any(columns != columns[0], axis=0))
    if varying.size == 0:
        return matrix

    # 第 3 步：算出來填進表裡，自己和自己一定是 1
    correlations = np.atleast_2d(np.corrcoef(columns[:, varying], rowvar=False))
    for row, i in enumerate(varying):
        for column, j in enumerate(varying):
            if i == j:
                matrix[i][j] = 1.0
            else:
                matrix[i][j] = float(correlations[row, column])
    return matrix


# ==================================================
#  第 5 區  分成五份考卷
#
#  用到的分法：
#    StratifiedGroupKFold  同一組不拆開，而且每一份的落點分布差不多（最好）
#    GroupKFold            只顧到同一組不拆開（上面那種不能用時才用）
#    StratifiedKFold       反過來，把同一組的球分散到五份（測過的參數用的）
#    KFold                 隨便分（每一組都不到五顆時才用）
# ==================================================

def make_folds(features, coordinates):
    """
    做什麼：把有效球分成五份，考落點模型用的
    輸入：
        features     每顆球的四個參數
        coordinates  每顆球的落點
    輸出：五份的（教材, 考卷），和怎麼分的說明
    """
    # 第 1 步：同一組不能拆開，所以至少要有五組
    groups = group_numbers(features)
    if np.unique(groups).size < len(FOLDS):
        raise TrainingError("五折驗證至少需要五組不同的有效四參數設定。")

    # 第 2 步：把 25 格編成 1～25 號，分的時候會讓每一份的落點差不多
    cells = (coordinates[:, 1] - 1) * 5 + coordinates[:, 0]

    # 第 3 步：先用最好的分法，工具跳出來的提醒也記下來
    method = "StratifiedGroupKFold"
    reminders = []
    fallback_reason = None  # 不能用最好的分法時，原因記在這裡
    most_balls = max(Counter(cells).values())
    if most_balls < len(FOLDS):
        fallback_reason = f"單格最大球數為 {most_balls}，少於五顆。"
    else:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", UserWarning)
            splitter = StratifiedGroupKFold(**SPLIT_SETTINGS)
            folds = split_balls(splitter, features, cells, groups)
        for warning in caught:
            reminders.append(str(warning.message))

        try:
            validate_folds(folds, groups)
        except TrainingError as error:
            fallback_reason = f"StratifiedGroupKFold 切分未通過驗證。{error}"

    # 第 4 步：不行的話，改用 GroupKFold
    if fallback_reason is not None:
        method = "GroupKFold"
        splitter = GroupKFold(**SPLIT_SETTINGS)
        folds = split_balls(splitter, features, cells, groups)
        try:
            validate_folds(folds, groups)
        except TrainingError as error:
            raise TrainingError(f"GroupKFold 切分未通過驗證。{error}") from error

    # 第 5 步：記下每一份有幾顆球、幾組參數
    details = {}
    for fold, (training, validation) in zip(FOLDS, folds):
        details[fold] = {
            "training_balls": len(training),
            "validation_balls": len(validation),
            "training_groups": int(np.unique(groups[training]).size),
            "validation_groups": int(np.unique(groups[validation]).size),
        }

    return folds, {
        "method": method,
        "warnings": reminders,
        "fallback_reason": fallback_reason,
        "folds": details,
    }


def split_balls(splitter, features, cells, groups):
    """
    做什麼：照指定的分法，真的把球分成五份
    輸入：
        splitter  用哪一種分法
        features  每顆球的四個參數
        cells     每顆球落在幾號格子
        groups    每顆球是第幾組
    輸出：五份的（教材, 考卷）
    """
    try:
        return list(splitter.split(features, cells, groups))
    except Exception as error:
        method = type(splitter).__name__
        reason = f"{type(error).__name__}: {error}"
        raise TrainingError(f"{method} 切分失敗（{reason}）。") from error


def validate_folds(folds, groups):
    """
    做什麼：檢查五份考卷分得對不對
    輸入：
        folds   五份的（教材, 考卷）
        groups  每顆球是第幾組
    輸出：沒有；分錯就停下來
    """
    if len(folds) != len(FOLDS):
        raise TrainingError(f"預期五折，實際取得 {len(folds)} 折。")

    # 第 1 步：每一份都要有球，而且同一組不能又是教材、又是考卷
    exam_times = np.zeros(len(groups), dtype=int)
    for fold, (training, validation) in zip(FOLDS, folds):
        if len(training) == 0 or len(validation) == 0:
            raise TrainingError(f"{fold} 折缺少訓練或驗證資料。")
        if np.intersect1d(groups[training], groups[validation]).size > 0:
            raise TrainingError(f"{fold} 折的訓練集和驗證集出現同一組四參數。")
        np.add.at(exam_times, validation, 1)  # 這次考到的球，次數加 1

    # 第 2 步：每顆球都要剛好考一次
    if not np.all(exam_times == 1):
        raise TrainingError("每顆有效球須恰好被驗證一次。")


def seen_folds(groups):
    """
    做什麼：分成五份，考「測過的參數」用的，同一組的球盡量分散到五份
    輸入：每顆球是第幾組
    輸出：五份的（教材, 考卷）
    """
    indices = np.arange(len(groups))
    with warnings.catch_warnings():
        # 有些組不到五顆球，工具會跳出提醒，本來就會這樣，不用理它
        warnings.simplefilter("ignore", UserWarning)
        try:
            splitter = StratifiedKFold(**SPLIT_SETTINGS)
            return list(splitter.split(indices, groups))
        except ValueError:
            splitter = KFold(**SPLIT_SETTINGS)
            return list(splitter.split(indices))


def validity_folds(features, labels, groups):
    """
    做什麼：分成五份，考有效球機率用的，同一組不拆開，每一份的有效比例差不多
    輸入：
        features  每顆球的四個參數
        labels    每顆球是不是有效球，是 1、不是 0
        groups    每顆球是第幾組
    輸出：五份的（教材, 考卷）
    """
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        try:
            splitter = StratifiedGroupKFold(**SPLIT_SETTINGS)
            folds = list(splitter.split(features, labels, groups))
            validate_folds(folds, groups)
            return folds
        except (ValueError, TrainingError):
            splitter = GroupKFold(**SPLIT_SETTINGS)
            return list(splitter.split(features, labels, groups))


# ==================================================
#  第 6 區  估計球路的未知數
# ==================================================

def estimate_physics(balls, valid_balls, folds, ball_folds, validity, steps):
    """
    做什麼：估計整趟訓練要用到的球路未知數，每一輪都要先拿掉考卷，不能偷看
    輸入：
        balls        全部的球，無效球也有用
        valid_balls  全部的有效球
        folds        落點模型的五份考卷
        ball_folds   測過的參數的五份考卷
        validity     有效球機率的教材
        steps        進度條
    輸出：落點模型五份、測過的參數五份、全部的球一份、有效球機率五份
    """
    # 第 1 步：準備好每一批要用的球
    batches = []
    for _training, validation in folds:
        batches.append(drop_settings(balls, valid_balls, validation))
    for _training, validation in ball_folds:
        batches.append(drop_balls(balls, valid_balls, validation))
    batches.append(balls)
    for training, _validation in validity.get("folds", ()):
        batch = []
        for index in training:
            batch.append(balls[index])
        batches.append(batch)

    # 第 2 步：很多批同時算，算好一批拿一批（next 是「給我下一個」）
    results = fit_trajectories(batches)
    fitted = []
    for _batch in batches:
        steps.start("physics", "用實測球推算球速、角度和旋轉")
        fitted.append(next(results))

    # 第 3 步：照剛才放進去的順序，拆回四種
    count = len(FOLDS)
    for_landing = fitted[:count]
    for_seen = fitted[count:2 * count]
    for_everything = fitted[2 * count]
    for_validity = fitted[2 * count + 1:]
    return for_landing, for_seen, for_everything, for_validity


def drop_settings(balls, valid_balls, validation):
    """
    做什麼：拿掉考卷裡的那幾組參數，連它們的無效球也拿掉
    輸入：
        balls        全部的球
        valid_balls  全部的有效球
        validation   考卷是哪幾顆有效球
    輸出：剩下的球
    """
    held_out = set()
    for index in validation:
        held_out.add(valid_balls[index].parameters)

    kept = []
    for ball in balls:
        if ball.parameters not in held_out:
            kept.append(ball)
    return kept


def drop_balls(balls, valid_balls, validation):
    """
    做什麼：只拿掉考卷的那幾顆球，同一組的其他球留著
    輸入：
        balls        全部的球
        valid_balls  全部的有效球
        validation   考卷是哪幾顆有效球
    輸出：剩下的球
    """
    held_out = set()
    for index in validation:
        held_out.add(valid_balls[index].ball_id)

    kept = []
    for ball in balls:
        if ball.ball_id not in held_out:
            kept.append(ball)
    return kept


# ==================================================
#  第 7 區  考試，選出最準的模型
# ==================================================

def cross_validate(features, coordinates, folds, fold_physics, steps):
    """
    做什麼：五份輪流當考卷，每個模型都考
    輸入：
        features      每顆球的四個參數
        coordinates   每顆球的落點
        folds         五份的（教材, 考卷）
        fold_physics  每一輪用的球路未知數
        steps         進度條
    輸出：
        scores       每個模型每一輪的誤差
        predictions  每個模型猜每顆球落在哪裡
        fold_names   每顆球在哪一份考卷
    """
    # 第 1 步：每個模型準備一張答案紙，一顆球一格
    predictions = {}
    scores = {}
    for name in list(CANDIDATES) + list(BASELINES):
        predictions[name] = np.empty(len(features))
        scores[name] = {}
    fold_names = np.empty(len(features), dtype=object)

    for fold, (training, validation), physics in zip(FOLDS, folds, fold_physics):
        fold_names[validation] = fold

        for column, axis in AXES:
            # 第 2 步：四個模型各自用教材訓練，再猜考卷
            answers = coordinates[training, column]
            guesses = {}
            for algorithm in BASE_ALGORITHMS:
                steps.start("cross_validation", round_message(fold, axis))
                model = make_model(algorithm, column, physics)
                model.fit(features[training], answers)
                guesses[algorithm + axis] = model.predict(features[validation])

            # 第 3 步：照比重平均，就是 ENS；和正式的模型一樣先平均、再拉回桌面
            weights = list(ENSEMBLE_WEIGHTS.values())
            average = np.average(list(guesses.values()), axis=0, weights=weights)
            guesses["ENS" + axis] = average

            # 第 4 步：最簡單的猜法，全部都猜教材的平均
            guesses["baseline_" + axis] = np.full(len(validation), answers.mean())

            # 第 5 步：記下猜的落點，和這一輪的誤差
            actual = coordinates[validation, column]
            for name, values in guesses.items():
                values = within_table(values)
                predictions[name][validation] = values
                scores[name][fold] = float(mean_squared_error(actual, values))

    return scores, predictions, fold_names


def choose_winners(selection):
    """
    做什麼：選出前後和左右各用哪一個模型
    輸入：每個模型五輪的誤差
    輸出：例如 {"x": "ENSx", "y": "ENSy"}
    """
    winners = {}
    for _column, axis in AXES:
        # 第 1 步：四個單獨的模型裡，誤差最小的是誰
        best = None
        for algorithm in BASE_ALGORITHMS:
            name = algorithm + axis
            if best is None or selection[name]["mean"] < selection[best]["mean"]:
                best = name

        # 第 2 步：平常都用平均，除非它明顯更準
        average = "ENS" + axis
        if selection[best]["mean"] < CLEARLY_BETTER * selection[average]["mean"]:
            winners[axis] = best
        else:
            winners[axis] = average
    return winners


def validation_record(ball, fold, predictions, winners, outlier):
    """
    做什麼：寫一顆球的考試紀錄，也就是 fold_predictions.csv 的一列
    輸入：
        ball         這顆球
        fold         在哪一份考卷
        predictions  每個模型猜的落點
        winners      前後和左右各用哪一個模型
        outlier      是不是離群的球
    輸出：這一列的內容，順序就是檔案裡欄位的順序
    """
    angle, position, spin, strength = ball.parameters
    actual_x, actual_y = ball.landing
    x = predictions[winners["x"]]
    y = predictions[winners["y"]]

    # 第 1 步：這顆球是哪來的、實測落在哪裡
    record = {
        "ball_id": ball.ball_id,
        "file_id": ball.file_id,
        "filename": ball.filename,
        "sheet": ball.sheet,
        "excel_row": ball.row,
        "test_id": ball.test_id,
        "serve": ball.serve,
        "angle": angle,
        "position": position,
        "spin": spin,
        "strength": strength,
        "raw_landing": ball.raw_landing,
        "fold": fold,
        "actual_x": actual_x,
        "actual_y": actual_y,
    }

    # 第 2 步：每個模型猜的落點，和最後採用的答案
    for name in CANDIDATES:
        record[name] = predictions[name]
    record["predicted_x"] = x
    record["predicted_y"] = y
    for name in BASELINES:
        record[name] = predictions[name]

    # 第 3 步：猜的和實測差多遠
    record.update(landing_errors(ball.landing, (x, y)))
    record["outlier"] = int(outlier)
    return record


# ==================================================
#  第 8 區  測過的參數有多準
# ==================================================

def seen_evaluation(features, coordinates, groups, winners, folds, fold_physics, steps):
    """
    做什麼：考「測過的參數」：同一組的其他球都當過教材，再猜這一顆
    輸入：
        features      每顆球的四個參數
        coordinates   每顆球的落點
        groups        每顆球是第幾組
        winners       前後和左右各用哪一個模型
        folds         五份的（教材, 考卷）
        fold_physics  每一輪用的球路未知數
        steps         進度條
    輸出：命中率；沒有球可以考就是 None

    不能拿正式的模型去猜它學過的球，那等於考卷寫過一次再考，成績會偏高。
    同一組的球多半是連續發的，所以這是「同一次連發」的成績；隔幾天重測會低一些。
    """
    predicted = np.empty(coordinates.shape, dtype=float)
    scored = np.zeros(len(groups), dtype=bool)

    for fold, (training, validation), physics in zip(FOLDS, folds, fold_physics):
        # 第 1 步：從教材拿掉離群的球。只能看教材來判斷，看到考卷就是偷看
        outliers = outlier_mask(coordinates[training], groups[training])
        training = training[~outliers]

        # 第 2 步：同一組要有別的球當教材，這顆球才能考
        scored[validation] = np.isin(groups[validation], groups[training])

        # 第 3 步：前後和左右分開訓練、分開猜
        for column, axis in AXES:
            steps.start("seen_validation", round_message(fold, axis))
            if not scored[validation].any():
                continue
            algorithm, _column = CANDIDATES[winners[axis]]
            model = make_model(algorithm, column, physics)
            model.fit(features[training], coordinates[training, column])
            predicted[validation, column] = predict_axis(model, features[validation])

    if not scored.any():
        return None

    # 第 4 步：算成績
    records = []
    for actual, guess in zip(coordinates[scored], predicted[scored]):
        record = {
            "actual_x": int(actual[0]),
            "actual_y": int(actual[1]),
            "predicted_x": float(guess[0]),
            "predicted_y": float(guess[1]),
        }
        record.update(landing_errors(actual, guess))
        records.append(record)
    return hit_rates(validation_hits(records), evaluate(records))


# ==================================================
#  第 9 區  有效球機率
# ==================================================

def prepare_validity(balls):
    """
    做什麼：把全部的球（包含無效球）整理成教材，給猜「是不是有效球」的模型用
    輸入：全部的球
    輸出：整理好的教材；資料不夠的話，只有原因（reason）
    """
    # 第 1 步：參數和「是不是有效球」各排成一張表
    features = []
    labels = []
    for ball in balls:
        features.append(ball.parameters)
        labels.append(is_valid(ball.landing))
    features = np.asarray(features, dtype=int)
    labels = np.asarray(labels, dtype=int)

    # 第 2 步：組數太少，或全部都是有效球，就沒辦法學
    groups = group_numbers(features)
    if np.unique(groups).size < len(FOLDS):
        return {"reason": "全部球（含無效球）的四參數組合少於五組，無法做五折驗證。"}
    if labels.all():
        return {"reason": "這批資料沒有無效球，無法學習哪些參數容易發出無效球。"}

    # 第 3 步：分成五份考卷
    return {
        "reason": None,
        "features": features,
        "labels": labels,
        "folds": validity_folds(features, labels, groups),
    }


def train_validity(data, physics, fold_physics, steps):
    """
    做什麼：考完五輪，再用全部的球訓練正式的有效球模型
    輸入：
        data          prepare_validity 整理好的教材
        physics       用全部的球估計的球路未知數
        fold_physics  每一輪用的球路未知數
        steps         進度條
    輸出：
        正式的模型（資料不夠就是 None）
        成績（資料不夠就只有原因）
        每顆球當考卷時猜的有效機率
    """
    if data["reason"] is not None:
        return None, {"available": False, "reason": data["reason"]}, None

    features = data["features"]
    labels = data["labels"]
    probabilities = np.empty(len(labels))
    baseline = np.empty(len(labels))

    # 第 1 步：五份輪流當考卷
    for fold, (training, validation), fold_values in zip(FOLDS, data["folds"], fold_physics):
        steps.start("validity", round_message(fold))
        model = make_validity_model(labels[training], fold_values)
        model.fit(features[training], labels[training])
        probabilities[validation] = valid_probability(model, features[validation])

        # 最簡單的猜法：全部都猜教材的有效比例，拿來比較用的
        baseline[validation] = labels[training].mean()

    # 第 2 步：用全部的球，訓練正式的模型
    steps.start("validity", "用全部資料重訓")
    model = make_validity_model(labels, physics)
    model.fit(features, labels)
    model = single_threaded(model)

    # 第 3 步：算成績
    summary = {"available": True}
    summary.update(summarize_validity(labels, probabilities, baseline))
    return model, summary, probabilities
