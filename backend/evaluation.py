"""計分：落點誤差、命中率、每格機率與有效球機率。"""

from math import floor, hypot, sqrt
from statistics import mean

import numpy as np
from scipy.optimize import minimize_scalar
from scipy.special import ndtr
from sklearn.metrics import roc_auc_score


# 有效球機率分段，用來檢查「機率說 20%」時實測是否真的大約兩成有效。
VALIDITY_BANDS = (0.0, 0.2, 0.5, 0.8, 1.0)

# 每格機率：假設落點以預測值為中心、依常態分布散開，另外留 2% 給偶爾離譜的球（平均分給五格）。
# 2026-12-24 用一半參數組估散開寬度、到另一半驗證：說 37% 的格子實際 37%，說 58% 的實際 61%，說 77% 的實際 77%。
CELL_EDGES = np.array([-np.inf, 1.5, 2.5, 3.5, 4.5, np.inf])
STRAY_SHARE = 0.02


def landing_errors(actual, predicted):
    dx = float(predicted[0] - actual[0])
    dy = float(predicted[1] - actual[1])
    return {"dx": dx, "dy": dy, "distance": hypot(dx, dy)}


def nearest_cell(x, y):
    """預測座標落在哪一格。"""
    return floor(x + 0.5), floor(y + 0.5)


def validation_hits(records):
    same_cell = within_one = 0
    for row in records:
        predicted = nearest_cell(float(row["predicted_x"]), float(row["predicted_y"]))
        same_cell += predicted == (int(row["actual_x"]), int(row["actual_y"]))
        within_one += float(row["distance"]) <= 1
    return {"same_cell": same_cell, "within_one": within_one}


def evaluate(records, x_key="predicted_x", y_key="predicted_y"):
    """以同一批球逐球同權計算兩軸及整球誤差。"""
    errors = [
        landing_errors(
            (record["actual_x"], record["actual_y"]),
            (record[x_key], record[y_key]),
        )
        for record in records
    ]
    metrics = {"balls": len(errors)}
    for axis in "xy":
        differences = [error[f"d{axis}"] for error in errors]
        mse = mean(difference ** 2 for difference in differences)
        metrics[axis] = {"mae": mean(map(abs, differences)), "mse": mse, "rmse": sqrt(mse)}
    metrics["mean_distance"] = mean(error["distance"] for error in errors)
    metrics["rmse_distance"] = sqrt(metrics["x"]["mse"] + metrics["y"]["mse"])
    return metrics


def hit_rates(hits, evaluation):
    """命中數換成比例，連同平均偏差，給單球預測說明這類預測大概多準。"""
    balls = evaluation["balls"]
    return {
        "balls": balls,
        "same_cell": hits["same_cell"] / balls,
        "within_one": hits["within_one"] / balls,
        "mean_distance": evaluation["mean_distance"],
    }


def axis_probabilities(centers, spread):
    """單軸落在第 1～5 格的機率，每個預測值一列。"""
    inside = np.diff(ndtr((CELL_EDGES - np.reshape(centers, (-1, 1))) / spread), axis=1)
    return (1 - STRAY_SHARE) * inside + STRAY_SHARE / 5


def landing_spread(predicted, actual):
    """由留出球（模型沒學過的球）估計單軸落點散開的寬度：挑讓實測格子機率最高的寬度。"""
    cells = np.asarray(actual, dtype=int) - 1
    rows = np.arange(cells.size)
    return float(minimize_scalar(
        lambda spread: -np.log(axis_probabilities(predicted, spread)[rows, cells]).sum(),
        bounds=(0.1, 2), method="bounded",
    ).x)


def cell_probabilities(x, y, spreads):
    """有效球落在 25 格的機率，[X − 1][Y − 1] 是落在 (X, Y) 的機率，總和為 1。"""
    along, across = (axis_probabilities(center, spread)[0] for center, spread in zip((x, y), spreads, strict=True))
    return np.outer(along, across).tolist()


def summarize_validity(labels, probabilities, baseline):
    """以逐球留出機率評估：分段命中、Brier 分數與 AUC，並和「只猜整體有效率」的基準線比較。"""
    bands = []
    for low, high in zip(VALIDITY_BANDS, VALIDITY_BANDS[1:]):
        inside = (probabilities >= low) & ((probabilities < high) if high < 1 else (probabilities <= high))
        balls = int(inside.sum())
        bands.append({
            "low": low, "high": high, "balls": balls,
            "valid_balls": int(labels[inside].sum()),
            "mean_probability": float(probabilities[inside].mean()) if balls else None,
        })
    majority = labels.mean() >= 0.5
    return {
        "balls": int(labels.size),
        "valid_rate": float(labels.mean()),
        "accuracy": float(((probabilities >= 0.5) == labels).mean()),
        "baseline_accuracy": float((labels == majority).mean()),
        "brier": float(np.mean((probabilities - labels) ** 2)),
        "baseline_brier": float(np.mean((baseline - labels) ** 2)),
        "auc": float(roc_auc_score(labels, probabilities)) if 0 < labels.sum() < labels.size else None,
        "bands": bands,
    }
