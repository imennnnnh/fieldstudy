"""訓練流程：清理離群球、分組五折驗證、選出兩軸模型，再用全部資料重訓正式模型。

模型的組成在 models.py，計分方式在 evaluation.py。
"""

import warnings
from collections import Counter
from statistics import mean

import numpy as np
from sklearn.metrics import mean_squared_error
from sklearn.model_selection import GroupKFold, KFold, StratifiedGroupKFold, StratifiedKFold

from .evaluation import evaluate, hit_rates, landing_errors, summarize_validity, validation_hits
from .excel_loader import PARAMETERS, PARAMETER_KEYS, is_valid
# engineer、LandingFeatures、AdaptiveMLP 在這裡沒有用到，但已保存的舊模型檔記的是這個位置，拿掉就讀不回來。
from .models import (  # noqa: F401  pylint: disable=unused-import
    ALGORITHMS, BASE_ALGORITHMS, ENSEMBLE_WEIGHTS, RANDOM_SEED, AdaptiveMLP, LandingFeatures,
    engineer, make_model, make_validity_model, predict_axis, single_threaded, valid_probability, within_table,
)
from .trajectory import fit_trajectories


FOLDS = "ABCDE"
CANDIDATES = {
    f"{algorithm}{axis}": (algorithm, column)
    for column, axis in enumerate("xy")
    for algorithm in ALGORITHMS
}
BASELINES = ("baseline_x", "baseline_y")
AXIS_NAMES = {"x": "前後落點", "y": "左右落點"}
# 同一組四參數至少要有幾顆有效球，才判斷離群球；球太少時無從比較。
OUTLIER_MIN_BALLS = 3
# 單一模型的 MSE 要比模型平均低 1% 以上才改用它。2026-12-23 左右落點的高斯過程只低 0.02%（等於平手），
# 但單獨用它，已實測參數的平均誤差會從 0.28 變成 0.31 格；平手時用模型平均比較穩。
CLEARLY_BETTER = 0.99
REPORT_NOTE = "成績來自五折留出的球。正式模型再用全部資料重訓。"


class TrainingError(ValueError):
    pass


class Steps:
    """整趟訓練共用一條進度條：total 是總步數，每開始一步就回報前面完成了幾步。"""

    def __init__(self, progress, total):
        self.progress = progress
        self.total = total
        self.completed = 0

    def start(self, phase, message):
        self.progress(phase, message, completed=self.completed, total=self.total)
        self.completed += 1


def round_message(fold, axis=None):
    """進度文字，例如「第 2 輪（共 5 輪），左右落點」。"""
    message = f"第 {FOLDS.index(fold) + 1} 輪（共 {len(FOLDS)} 輪）"
    return f"{message}，{AXIS_NAMES[axis]}" if axis else message


# ---- 資料整理：分組、離群球、報表用的資料摘要 ----

def group_numbers(features):
    """同一組四參數給同一個編號；同組的球不能拆到教材和考卷兩邊。"""
    return np.unique(features, axis=0, return_inverse=True)[1].ravel()


def contiguous_runs(values):
    """把整數座標排序後切成「連在一起」的群：相鄰兩值差 1 格以內算同一群。"""
    order = sorted(range(len(values)), key=values.__getitem__)
    runs = [[order[0]]]
    for previous, current in zip(order, order[1:]):
        if values[current] - values[previous] > 1:
            runs.append([])
        runs[-1].append(current)
    return runs


def outlier_mask(coordinates, groups):
    """標出離群球：同組四參數的有效球，X、Y 分開看，不在最大「連在一起」群的球即離群。

    最大群不唯一（例如兩顆在 1、兩顆在 4）時無法判斷誰才是正常落點，該軸不剔除。
    只用來清理訓練資料；評估仍以全部有效球計分，成績反映發球機的真實表現。
    """
    outliers = np.zeros(len(coordinates), dtype=bool)
    for group in np.unique(groups):
        members = np.flatnonzero(groups == group)
        if members.size < OUTLIER_MIN_BALLS:
            continue
        for column in range(2):
            runs = contiguous_runs(coordinates[members, column].tolist())
            sizes = sorted(map(len, runs), reverse=True)
            if len(runs) > 1 and sizes[0] > sizes[1]:
                largest = max(runs, key=len)
                outliers[np.delete(members, largest)] = True
    return outliers


def correlation_matrix(columns):
    """各欄兩兩的 Pearson 相關係數；整欄數值都相同時無法計算，以 None 表示。"""
    size = columns.shape[1]
    matrix = [[None] * size for _ in range(size)]
    varying = np.flatnonzero(np.any(columns != columns[0], axis=0))
    if varying.size:
        correlations = np.atleast_2d(np.corrcoef(columns[:, varying], rowvar=False))
        for row, i in enumerate(varying):
            for column, j in enumerate(varying):
                matrix[i][j] = 1.0 if i == j else float(correlations[row, column])
    return matrix


def summarize_data(balls, features, coordinates):
    cells = Counter(ball.landing for ball in balls)
    groups = {cell: set() for cell in cells}
    for ball in balls:
        groups[ball.landing].add(ball.parameters)

    grid = []
    unobserved = []
    sparse = []
    for y in range(1, 6):
        row = []
        for x in range(1, 6):
            cell = (x, y)
            counts = {"balls": cells[cell], "groups": len(groups.get(cell, ()))}
            row.append(counts)
            if not counts["balls"]:
                unobserved.append([x, y])
            elif counts["groups"] < len(FOLDS):
                sparse.append({"x": x, "y": y, **counts})
        grid.append(row)

    return {
        "x_counts": [sum(row[x]["balls"] for row in grid) for x in range(5)],
        "y_counts": [sum(cell["balls"] for cell in row) for row in grid],
        "grid": grid,
        "unobserved_cells": unobserved,
        "min_observed_balls": min(cells.values()),
        "sparse_cells": sparse,
        "pearson": {
            "labels": [label for _, label, _ in PARAMETERS] + ["實測 X", "實測 Y"],
            "matrix": correlation_matrix(np.column_stack((features, coordinates))),
        },
    }


# ---- 切分五折 ----

def fold_options():
    return dict(n_splits=len(FOLDS), shuffle=True, random_state=RANDOM_SEED)


def validate_folds(folds, groups):
    if len(folds) != len(FOLDS):
        raise TrainingError(f"預期五折，實際取得 {len(folds)} 折。")
    seen = np.zeros(len(groups), dtype=int)
    for fold, (training, validation) in zip(FOLDS, folds, strict=True):
        if not len(training) or not len(validation):
            raise TrainingError(f"{fold} 折缺少訓練或驗證資料。")
        if np.intersect1d(groups[training], groups[validation]).size:
            raise TrainingError(f"{fold} 折的訓練集和驗證集出現同一組四參數。")
        np.add.at(seen, validation, 1)
    if not np.all(seen == 1):
        raise TrainingError("每顆有效球須恰好被驗證一次。")


def make_folds(features, coordinates):
    """落點模型的五折：同組四參數不拆開，並讓各折的落點格分布相近。"""
    groups = group_numbers(features)
    if np.unique(groups).size < len(FOLDS):
        raise TrainingError("五折驗證至少需要五組不同的有效四參數設定。")

    # X、Y 實測值仍分別作為迴歸目標。合成的格號只用於分層。
    landing_classes = (coordinates[:, 1] - 1) * 5 + coordinates[:, 0]

    def split(splitter):
        method = type(splitter).__name__
        try:
            return list(splitter.split(features, landing_classes, groups))
        except Exception as error:
            raise TrainingError(f"{method} 切分失敗（{type(error).__name__}: {error}）。") from error

    split_warnings = []
    fallback_reason = None
    max_balls_in_cell = max(Counter(landing_classes).values())
    method = "StratifiedGroupKFold"
    if max_balls_in_cell < len(FOLDS):
        fallback_reason = f"單格最大球數為 {max_balls_in_cell}，少於五顆。"
    else:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", UserWarning)
            folds = split(StratifiedGroupKFold(**fold_options()))
        split_warnings = [str(warning.message) for warning in caught]
        try:
            validate_folds(folds, groups)
        except TrainingError as error:
            fallback_reason = f"StratifiedGroupKFold 切分未通過驗證。{error}"

    if fallback_reason is not None:
        method = "GroupKFold"
        folds = split(GroupKFold(**fold_options()))
        try:
            validate_folds(folds, groups)
        except TrainingError as error:
            raise TrainingError(f"GroupKFold 切分未通過驗證。{error}") from error

    return folds, {
        "method": method,
        "warnings": split_warnings,
        "fallback_reason": fallback_reason,
        "folds": {
            fold: {
                "training_balls": len(training),
                "validation_balls": len(validation),
                "training_groups": int(np.unique(groups[training]).size),
                "validation_groups": int(np.unique(groups[validation]).size),
            }
            for fold, (training, validation) in zip(FOLDS, folds, strict=True)
        },
    }


def seen_folds(groups):
    """「已實測參數」評估的逐球五折：以四參數組當分層標籤，同組的球盡量分散到各折。"""
    indices = np.arange(len(groups))
    with warnings.catch_warnings():
        # 有些組不到五顆球時 sklearn 會警告，這裡本來就預期如此。
        warnings.simplefilter("ignore", UserWarning)
        try:
            return list(StratifiedKFold(**fold_options()).split(indices, groups))
        except ValueError:
            # 每組都不到五顆球時無法分層，改用單純隨機切。
            return list(KFold(**fold_options()).split(indices))


def validity_folds(features, labels, groups):
    """有效球機率模型的五折：同組四參數不拆開，並讓各折的有效比例相近。"""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        try:
            folds = list(StratifiedGroupKFold(**fold_options()).split(features, labels, groups))
            validate_folds(folds, groups)
            return folds, "StratifiedGroupKFold"
        except (ValueError, TrainingError):
            return list(GroupKFold(**fold_options()).split(features, labels, groups)), "GroupKFold"


# ---- 五折驗證與選模 ----

def cross_validate(features, coordinates, folds, fold_physics, steps):
    """每折只用教材訓練，猜考卷那幾顆球。回傳每折 MSE、每顆球的預測，以及每顆球所在的折。"""
    predictions = {name: np.empty(len(features)) for name in (*CANDIDATES, *BASELINES)}
    scores = {name: {} for name in predictions}
    fold_names = np.empty(len(features), dtype=object)
    for fold, (training, validation), physics in zip(FOLDS, folds, fold_physics, strict=True):
        fold_names[validation] = fold
        for column, axis in enumerate("xy"):
            target = coordinates[training, column]
            estimates = {}
            for algorithm in BASE_ALGORITHMS:
                steps.start("cross_validation", round_message(fold, axis))
                model = make_model(algorithm, column, physics).fit(features[training], target)
                estimates[f"{algorithm}{axis}"] = model.predict(features[validation])
            # 順序和正式模型一樣：先平均，再拉回桌面；考的才是真正會上線的那個模型。
            estimates[f"ENS{axis}"] = np.average(
                list(estimates.values()), axis=0, weights=list(ENSEMBLE_WEIGHTS.values()),
            )
            estimates[BASELINES[column]] = np.full(len(validation), target.mean())
            for name, values in estimates.items():
                values = within_table(values)
                predictions[name][validation] = values
                scores[name][fold] = float(mean_squared_error(coordinates[validation, column], values))
    return scores, predictions, fold_names


def choose_winners(selection):
    """兩軸各自選模型：預設用模型平均，除非某個單一模型的五折平均 MSE 明顯更低。"""
    winners = {}
    for axis in "xy":
        average = f"ENS{axis}"
        best = min((f"{algorithm}{axis}" for algorithm in BASE_ALGORITHMS), key=lambda name: selection[name]["mean"])
        clearly_better = selection[best]["mean"] < CLEARLY_BETTER * selection[average]["mean"]
        winners[axis] = best if clearly_better else average
    return winners


def validation_record(ball, fold, predictions, winners, outlier):
    """fold_predictions.csv 的一列：一顆留出球的來源、實測落點和各模型的預測。"""
    x, y = (predictions[winners[axis]] for axis in "xy")
    return {
        "ball_id": ball.ball_id,
        "file_id": ball.file_id,
        "filename": ball.filename,
        "sheet": ball.sheet,
        "excel_row": ball.row,
        "test_id": ball.test_id,
        "serve": ball.serve,
        **dict(zip(PARAMETER_KEYS, ball.parameters, strict=True)),
        "raw_landing": ball.raw_landing,
        "fold": fold,
        "actual_x": ball.landing[0],
        "actual_y": ball.landing[1],
        **{name: predictions[name] for name in CANDIDATES},
        "predicted_x": x,
        "predicted_y": y,
        **{name: predictions[name] for name in BASELINES},
        **landing_errors(ball.landing, (x, y)),
        "outlier": int(outlier),
    }


def seen_evaluation(features, coordinates, groups, winners, folds, fold_physics, steps):
    """「已實測參數」的命中率：同一次連發的其他球都當過教材，再猜這一球。

    不能拿正式模型回測它訓練過的同一批球（等於拿考過的考卷再考一次，會偏高）。
    改成逐球五折：每顆球由「同組其他球都當過教材、只有這顆沒看過」的兩軸勝者模型來猜。
    同組沒有其他球可當教材的球（例如整組只有一顆有效球）不計分；全部都不能計分時回傳 None。
    同組的球多半是同一列連發的五球，所以這是「同一次連發」的重現性；改天重測同一組參數會低一些。
    離群球每折只用教材自己判斷：用全部資料判斷的話，考卷那顆球的落點會影響哪些教材球被剔除，等於偷看。
    球路物理參數同理：fold_physics 是每折拿掉考卷球之後的估計結果。
    """
    predicted = np.empty(coordinates.shape, dtype=float)
    scored = np.zeros(len(groups), dtype=bool)
    for fold, (training, validation), physics in zip(FOLDS, folds, fold_physics, strict=True):
        training = training[~outlier_mask(coordinates[training], groups[training])]
        scored[validation] = np.isin(groups[validation], groups[training])
        for column, axis in enumerate("xy"):
            steps.start("seen_validation", round_message(fold, axis))
            if not scored[validation].any():
                continue
            model = make_model(*CANDIDATES[winners[axis]], physics).fit(
                features[training], coordinates[training, column],
            )
            predicted[validation, column] = predict_axis(model, features[validation])
    if not scored.any():
        return None
    records = [
        {
            "actual_x": int(actual[0]), "actual_y": int(actual[1]),
            "predicted_x": float(estimate[0]), "predicted_y": float(estimate[1]),
            **landing_errors(actual, estimate),
        }
        for actual, estimate in zip(coordinates[scored], predicted[scored], strict=True)
    ]
    return hit_rates(validation_hits(records), evaluate(records))


# ---- 有效球機率 ----

def prepare_validity(balls):
    """把全部球（含無效球）整理成有效球機率模型的教材；資料不足時只回傳原因。"""
    features = np.asarray([ball.parameters for ball in balls], dtype=int)
    labels = np.asarray([is_valid(ball.landing) for ball in balls], dtype=int)
    groups = group_numbers(features)
    if np.unique(groups).size < len(FOLDS):
        return {"reason": "全部球（含無效球）的四參數組合少於五組，無法做五折驗證。"}
    if labels.all():
        return {"reason": "這批資料沒有無效球，無法學習哪些參數容易發出無效球。"}
    folds, method = validity_folds(features, labels, groups)
    return {
        "reason": None, "features": features, "labels": labels,
        "groups": int(np.unique(groups).size), "folds": folds, "method": method,
    }


def train_validity(data, physics, fold_physics, steps):
    """五折驗證並重訓有效球機率模型，回傳（正式模型, 報表, 每顆球的留出機率）；資料不足時報表只有原因，不中斷落點訓練。"""
    if data["reason"]:
        return None, {"available": False, "reason": data["reason"]}, None
    features, labels = data["features"], data["labels"]
    probabilities = np.empty(len(labels))
    baseline = np.empty(len(labels))
    for fold, (training, validation), held_out_physics in zip(FOLDS, data["folds"], fold_physics, strict=True):
        steps.start("validity", round_message(fold))
        model = make_validity_model(labels[training], held_out_physics).fit(features[training], labels[training])
        probabilities[validation] = valid_probability(model, features[validation])
        baseline[validation] = labels[training].mean()
    steps.start("validity", "用全部資料重訓")
    model = single_threaded(make_validity_model(labels, physics).fit(features, labels))
    return model, {
        "available": True,
        "method": data["method"],
        "groups": data["groups"],
        **summarize_validity(labels, probabilities, baseline),
    }, probabilities


# ---- 整趟訓練 ----

def estimate_physics(balls, valid_balls, folds, ball_folds, validity, steps):
    """估計整趟訓練要用的球路物理參數，每一折都先拿掉考卷。

    回傳（落點五折, 已實測五折, 全部資料, 有效球五折）。各批互不相關，由 fit_trajectories 同時計算。
    """
    def without_settings(indices):
        # 考卷的四參數組，連同它們的無效球，都不能用來估計。
        held_out = {valid_balls[index].parameters for index in indices}
        return [ball for ball in balls if ball.parameters not in held_out]

    def without_balls(indices):
        held_out = {valid_balls[index].ball_id for index in indices}
        return [ball for ball in balls if ball.ball_id not in held_out]

    batches = [
        *(without_settings(validation) for _, validation in folds),
        *(without_balls(validation) for _, validation in ball_folds),
        balls,
        *([balls[index] for index in training] for training, _ in validity.get("folds", ())),
    ]
    results = fit_trajectories(batches)
    fitted = []
    for _ in batches:
        steps.start("physics", "用實測球推算球速、角度和旋轉")
        fitted.append(next(results))
    count = len(FOLDS)
    return fitted[:count], fitted[count:2 * count], fitted[2 * count], fitted[2 * count + 1:]


def count_steps(validity):
    """整趟訓練的總步數，順序和 train 裡的步驟相同。"""
    folds = len(FOLDS)
    physics = 2 * folds + 1
    landing = 2 * folds * len(BASE_ALGORITHMS)
    seen = 2 * folds
    refit = 2
    if validity["reason"]:
        return physics + landing + seen + refit
    return (physics + folds) + landing + seen + refit + (folds + 1)


def train(balls, counts, run_id, progress):
    """用逐球資料完成整趟訓練，回傳（正式模型, 逐球驗證紀錄, 報表, 每顆球的留出有效機率）。

    逐球驗證紀錄只有有效球；留出有效機率和 balls 同順序（含無效球），沒有這個模型時是 None。
    """
    valid_balls = [ball for ball in balls if is_valid(ball.landing)]
    counts = {
        **counts, "training_balls": len(valid_balls),
        "training_groups": len({ball.parameters for ball in valid_balls}),
    }
    progress("analyzing", "逐球篩選並分析有效落點", counts=counts)
    if not valid_balls:
        raise TrainingError("無有效球可訓練。")
    if counts["training_groups"] < len(FOLDS):
        raise TrainingError("五折驗證至少需要五組不同的有效四參數設定。")
    if len({ball.ball_id for ball in valid_balls}) != len(valid_balls):
        raise TrainingError("逐球紀錄包含重複的唯一球號。")

    features = np.asarray([ball.parameters for ball in valid_balls], dtype=int)
    coordinates = np.asarray([ball.landing for ball in valid_balls], dtype=int)
    groups = group_numbers(features)
    outliers = outlier_mask(coordinates, groups)
    counts["outlier_balls"] = int(outliers.sum())
    summary = summarize_data(valid_balls, features, coordinates)

    progress("splitting", "建立 A～E 五折", counts=counts)
    folds, split = make_folds(features, coordinates)
    # 離群球不當教材，但仍留在驗證集計分。
    folds = [(training[~outliers[training]], validation) for training, validation in folds]
    for (training, _), fold in zip(folds, FOLDS, strict=True):
        split["folds"][fold]["fitted_balls"] = len(training)
    ball_folds = seen_folds(groups)
    validity_data = prepare_validity(balls)
    steps = Steps(progress, count_steps(validity_data))

    fold_physics, ball_fold_physics, physics, validity_physics = estimate_physics(
        balls, valid_balls, folds, ball_folds, validity_data, steps,
    )
    scores, predictions, fold_names = cross_validate(features, coordinates, folds, fold_physics, steps)
    selection = {
        name: {"folds": fold_scores, "mean": mean(fold_scores.values())}
        for name, fold_scores in scores.items()
    }
    winners = choose_winners(selection)
    records = [
        validation_record(
            ball, fold_names[index], {name: float(values[index]) for name, values in predictions.items()},
            winners, outliers[index],
        )
        for index, ball in enumerate(valid_balls)
    ]
    seen = seen_evaluation(features, coordinates, groups, winners, ball_folds, ball_fold_physics, steps)

    models = {}
    for column, axis in enumerate("xy"):
        steps.start("refitting", AXIS_NAMES[axis])
        model = make_model(*CANDIDATES[winners[axis]], physics)
        models[axis] = single_threaded(model.fit(features[~outliers], coordinates[~outliers, column]))
    validity_model, validity, chances = train_validity(validity_data, physics, validity_physics, steps)
    if validity_model is not None:
        models["valid"] = validity_model
    return models, records, {
        "seen_evaluation": seen,
        "run_id": run_id,
        "data": counts,
        "data_summary": summary,
        "split": split,
        "selection": selection,
        "winners": winners,
        "validation_hits": validation_hits(records),
        "evaluation": evaluate(records),
        "baseline_evaluation": evaluate(records, *BASELINES),
        "validity": validity,
        "note": REPORT_NOTE,
    }, chances
