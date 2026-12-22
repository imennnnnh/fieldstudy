"""模型本身：把四參數轉成特徵，以及落點模型、有效球機率模型的組成。

訓練流程在 training.py，計分在 evaluation.py，球路物理模擬在 trajectory.py。
"""

import numpy as np
from sklearn.base import BaseEstimator, TransformerMixin
from sklearn.dummy import DummyClassifier
from sklearn.ensemble import (
    ExtraTreesClassifier, ExtraTreesRegressor, HistGradientBoostingClassifier, HistGradientBoostingRegressor,
    VotingClassifier, VotingRegressor,
)
from sklearn.neural_network import MLPRegressor
from sklearn.pipeline import Pipeline

from .gaussian_process import GroupedGaussianProcess
from .trajectory import START, TRAJECTORY_FEATURES, simulate


TREE_COUNT = 300
RANDOM_SEED = 42
# 個別模型先在五折中各自訓練；ENS 為三者預測的加權平均，不另外訓練。
# 樹模型擅長切出落點跳格的邊界，高斯過程擅長在測點之間平滑內插，兩類平均比任一類單獨準。
# 高斯過程單獨最準，佔 2/3；2026-12-22 用兩種五折切法比較，這個比例的 MSE 都最低。
ENSEMBLE_WEIGHTS = {"ET": 1, "HGB": 1, "GP": 4}
BASE_ALGORITHMS = tuple(ENSEMBLE_WEIGHTS)
ALGORITHMS = (*BASE_ALGORITHMS, "ENS")

# 高斯過程只用不重複的特徵：仰角、左右、側旋、上下旋、強度，以及前五個模擬特徵。
# 交互項已包含在模擬結果裡。GP_SCALES 是各特徵除以多少，讓大小相近。
ENGINEERED_FEATURES = 10
GP_COLUMNS = (0, 1, 2, 3, 4, *range(ENGINEERED_FEATURES, ENGINEERED_FEATURES + len(TRAJECTORY_FEATURES) - 1))
GP_SCALES = (28, 4, 1, 1, 50, 2, 2, 0.25, 1, 1.4)


def engineer(features):
    """把四參數轉成模型特徵：旋球是 360° 圓盤（01 上、16、31 下、46），改用角度的 sin/cos，再加上物理交互項。"""
    features = np.asarray(features, dtype=float)
    angle, position, spin, strength = features.T
    theta = (spin - 1) * (2 * np.pi / 60)
    side, top = np.sin(theta), np.cos(theta)
    return np.column_stack((
        angle, position, side, top, strength,
        strength * side, strength * top, angle * strength, (position - 5) * side, angle * top,
    ))


class LandingFeatures(TransformerMixin, BaseEstimator):
    """四參數 → 旋球角度與交互項（engineer）＋模擬球路的落點特徵。physics 為該批教材估計的物理參數。"""

    def __init__(self, physics):
        self.physics = physics

    def fit(self, features, _target=None):
        self.n_features_in_ = np.shape(features)[1]
        return self

    def transform(self, features):
        return np.column_stack((engineer(features), simulate(self.physics, features)[0]))


class AdaptiveMLP(MLPRegressor):
    """報表版本 4、5 的正式模型用到的神經網路；現在不再訓練，保留類別才能載入舊模型檔。"""


def make_estimator(algorithm):
    if algorithm == "ET":
        return ExtraTreesRegressor(
            n_estimators=TREE_COUNT, min_samples_leaf=3, max_features=1.0,
            n_jobs=-1, random_state=RANDOM_SEED,
        )
    if algorithm == "HGB":
        # early_stopping 預設在超過一萬筆時自動開啟並抽走一成資料，固定關閉讓資料變多時行為一致。
        return HistGradientBoostingRegressor(
            max_iter=400, learning_rate=0.05, max_leaf_nodes=31, min_samples_leaf=10,
            l2_regularization=1.0, early_stopping=False, random_state=RANDOM_SEED,
        )
    if algorithm == "GP":
        return GroupedGaussianProcess(GP_COLUMNS, GP_SCALES, random_state=RANDOM_SEED)
    return VotingRegressor(
        [(name, make_estimator(name)) for name in BASE_ALGORITHMS], weights=list(ENSEMBLE_WEIGHTS.values()),
    )


def make_model(algorithm, physics=START):
    """回傳可直接輸入原始四參數的落點模型；特徵轉換與球路物理參數一併保存在模型內。"""
    return Pipeline([("features", LandingFeatures(physics)), ("model", make_estimator(algorithm))])


def make_validity_model(labels, physics=START):
    """預測一組四參數發出有效球的機率，取 Extra Trees 和梯度提升樹的平均；輸入同樣是原始四參數。

    2026-12-22 以同樣的五折比較，兩者平均的機率誤差（Brier）比原本單用隨機森林低。
    """
    if np.unique(labels).size < 2:
        # 教材只有一種結果時沒有東西可學，直接回答那一種。
        estimator = DummyClassifier(strategy="prior")
    else:
        estimator = VotingClassifier([
            ("ET", ExtraTreesClassifier(
                n_estimators=TREE_COUNT, min_samples_leaf=5, max_features=1.0,
                n_jobs=-1, random_state=RANDOM_SEED,
            )),
            ("HGB", HistGradientBoostingClassifier(
                max_iter=200, learning_rate=0.05, min_samples_leaf=20,
                l2_regularization=1.0, early_stopping=False, random_state=RANDOM_SEED,
            )),
        ], voting="soft")
    return Pipeline([("features", LandingFeatures(physics)), ("model", estimator)])


def single_threaded(model):
    """訓練完改成單執行緒；單球預測時多執行緒的啟動成本比計算本身還高。"""
    estimator = model.named_steps["model"]
    voting = isinstance(estimator, (VotingRegressor, VotingClassifier))
    for fitted in estimator.estimators_ if voting else [estimator]:
        if "n_jobs" in fitted.get_params():
            fitted.set_params(n_jobs=None)
    return model


def predict_axis(model, features):
    """單軸落點座標。有效球一定在第 1～5 格，超出時拉回邊界，誤差只會變小、不會變大。"""
    return np.clip(model.predict(features), 1, 5)


def valid_probability(model, features):
    """回傳有效球（類別 1）的機率；訓練資料只有單一類別時也能正確回答。"""
    classes = list(model.classes_)
    if 1 not in classes:
        return np.zeros(len(features))
    return model.predict_proba(features)[:, classes.index(1)]
