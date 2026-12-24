"""模型本身：把四參數轉成特徵，以及落點模型、有效球機率模型的組成。

訓練流程在 training.py，計分在 evaluation.py，球路物理模擬在 trajectory.py。
"""

import numpy as np
from sklearn.base import BaseEstimator, RegressorMixin, TransformerMixin
from sklearn.dummy import DummyClassifier
from sklearn.ensemble import (
    ExtraTreesClassifier, ExtraTreesRegressor, HistGradientBoostingClassifier, HistGradientBoostingRegressor,
    VotingClassifier, VotingRegressor,
)
from sklearn.neural_network import MLPRegressor
from sklearn.pipeline import Pipeline

from . import old_trajectory
from .gaussian_process import GroupedGaussianProcess
from .trajectory import START, simulate


TREE_COUNT = 300
RANDOM_SEED = 42
# 個別模型先在五折中各自訓練；ENS 為四者預測的加權平均，不另外訓練。
# 樹模型擅長切出落點跳格的邊界，高斯過程擅長在測點之間平滑內插，SIM 是球路模擬直接算出的落點；各有長處，平均最準。
# 2026-12-24 用沒拿來挑選過的三種五折切法確認：沒測過的參數猜中同一格 59.0% → 61.4%。
ENSEMBLE_WEIGHTS = {"ET": 1, "HGB": 1, "GP": 2, "SIM": 2}
BASE_ALGORITHMS = tuple(ENSEMBLE_WEIGHTS)
ALGORITHMS = (*BASE_ALGORITHMS, "ENS")

# 特徵的排列：前 10 欄來自 engineer，之後是 trajectory.py 的 FLIGHT_FEATURES（最前面是模擬 X、模擬 Y）。
# 高斯過程只用不重複的特徵：仰角、左右、側旋、上下旋、強度，以及前五個模擬特徵。
# 交互項已包含在模擬結果裡。GP_SCALES 是各特徵除以多少，讓大小相近。
ENGINEERED_FEATURES = 10
GP_COLUMNS = (0, 1, 2, 3, 4, *range(ENGINEERED_FEATURES, ENGINEERED_FEATURES + 5))
GP_SCALES = (28, 4, 1, 1, 50, 2, 2, 0.25, 1, 1.4)
# 測過的參數，預測要往實測平均靠三分之一，由高斯過程負責補。
# 2026-12-24 比較過，這個程度對同一輪連發和隔次重測都和版本 8 差不多；再多，隔次重測會變差。
MEASURED_SHARE = 1 / 3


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


class FlightFeatures(TransformerMixin, BaseEstimator):
    """四參數 → 旋球角度與交互項（engineer）＋模擬球路的特徵。physics 為該批教材估計的球路未知數。"""

    def __init__(self, physics):
        self.physics = physics

    def fit(self, features, _target=None):
        self.n_features_in_ = np.shape(features)[1]
        return self

    def transform(self, features):
        return np.column_stack((engineer(features), simulate(self.physics, features)))


class LandingFeatures(FlightFeatures):
    """報表版本 6～8 的特徵，用的是當時的球路模擬；保留才能載入舊模型檔。"""

    def transform(self, features):
        return np.column_stack((engineer(features), old_trajectory.simulate(self.physics, features)))


class AdaptiveMLP(MLPRegressor):
    """報表版本 4、5 的正式模型用到的神經網路；現在不再訓練，保留類別才能載入舊模型檔。"""


class SimulatedLanding(RegressorMixin, BaseEstimator):
    """球路模擬算出的落點就是答案，不另外學習；column 是「模擬 X」或「模擬 Y」在特徵裡的位置。"""

    def __init__(self, column):
        self.column = column

    def fit(self, inputs, _target=None):
        self.n_features_in_ = np.shape(inputs)[1]
        return self

    def predict(self, inputs):
        # 模擬會算出飛到桌外多遠；先拉回桌面，和其他模型平均時才不會被單一個大數字帶走。
        return within_table(np.asarray(inputs, dtype=float)[:, self.column])


def make_estimator(algorithm, axis, weight=1):
    """weight 是這個模型在模型平均裡佔的比重；單獨使用時是 1。"""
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
        # 佔的比重小，自己就要補得多，整個模型才會剛好靠近三分之一。
        return GroupedGaussianProcess(
            GP_COLUMNS, GP_SCALES, measured_share=MEASURED_SHARE / weight, random_state=RANDOM_SEED,
        )
    if algorithm == "SIM":
        return SimulatedLanding(ENGINEERED_FEATURES + axis)
    weights = list(ENSEMBLE_WEIGHTS.values())
    return VotingRegressor([
        (name, make_estimator(name, axis, weight / sum(weights))) for name, weight in ENSEMBLE_WEIGHTS.items()
    ], weights=weights)


def make_model(algorithm, axis=0, physics=START):
    """回傳可直接輸入原始四參數的落點模型，axis 是 0（前後）或 1（左右）；特徵轉換與球路未知數一併保存在模型內。"""
    return Pipeline([("features", FlightFeatures(physics)), ("model", make_estimator(algorithm, axis))])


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
    return Pipeline([("features", FlightFeatures(physics)), ("model", estimator)])


def single_threaded(model):
    """訓練完改成單執行緒；單球預測時多執行緒的啟動成本比計算本身還高。"""
    estimator = model.named_steps["model"]
    voting = isinstance(estimator, (VotingRegressor, VotingClassifier))
    for fitted in estimator.estimators_ if voting else [estimator]:
        if "n_jobs" in fitted.get_params():
            fitted.set_params(n_jobs=None)
    return model


def within_table(coordinates):
    """有效球一定在第 1～5 格，超出時拉回邊界，誤差只會變小、不會變大。"""
    return np.clip(coordinates, 1, 5)


def predict_axis(model, features):
    """單軸落點座標。"""
    return within_table(model.predict(features))


def valid_probability(model, features):
    """回傳有效球（類別 1）的機率；訓練資料只有單一類別時也能正確回答。"""
    classes = list(model.classes_)
    if 1 not in classes:
        return np.zeros(len(features))
    return model.predict_proba(features)[:, classes.index(1)]
