"""高斯過程迴歸：每組四參數取平均落點當一個測點，再依「條件有多像」在測點之間平滑推估。

每個特徵有自己的影響距離，由資料自動決定（邊際概似最大化）：影響距離短代表落點對這個特徵很敏感。
scikit-learn 內建版本算這麼多特徵的梯度很慢，這裡改用矩陣相乘的寫法，結果相同但快很多。
"""

import numpy as np
from scipy.linalg import cho_factor, cho_solve
from scipy.optimize import minimize
from scipy.spatial.distance import cdist
from sklearn.base import BaseEstimator, RegressorMixin


ROOT3 = np.sqrt(3)
# 依序為：訊號大小、每個特徵的影響距離、雜訊大小。
AMPLITUDE_BOUNDS, LENGTH_BOUNDS, NOISE_BOUNDS = (1e-2, 1e3), (0.05, 100), (1e-3, 1)
# 調整影響距離的回合數。2026-12-22 比較過：25 回合和 100 回合一樣準，時間少一半。
TUNING_ROUNDS = 25
# 抗離群：和鄰近測點差很多的測點，雜訊調大、影響力變小（等同假設誤差呈自由度 4 的 t 分布）。
# 原本的雜訊大小被離譜的測點撐大了，所以一般測點打八折。2026-12-23 用三種五折切法比較，
# 沒測過的參數平均誤差都少約 0.006 格；參數組數只有 33%、60% 時也一樣有進步，測過的參數沒有變差。
TAIL, USUAL_NOISE, ROBUST_ROUNDS = 4, 0.8, 4


def matern(left, right, amplitude):
    """Matern 3/2 相似度：允許落點隨參數較快轉折，比完全平滑的設定更適合有斷層的落點。"""
    distance = ROOT3 * cdist(left, right)
    decay = amplitude * np.exp(-distance)
    return decay * (1 + distance), decay


def negative_likelihood(logs, inputs, target):
    """回傳負對數邊際概似及其梯度；數值越小，代表這組影響距離越能解釋資料。"""
    amplitude, lengths, noise = np.exp(logs[0]), np.exp(logs[1:-1]), np.exp(logs[-1])
    scaled = inputs / lengths
    kernel, decay = matern(scaled, scaled, amplitude)
    factor = cho_factor(kernel + (noise + 1e-8) * np.eye(len(target)), lower=True)
    weights = cho_solve(factor, target)
    value = 0.5 * target @ weights + np.log(np.diag(factor[0])).sum()

    pull = np.outer(weights, weights) - cho_solve(factor, np.eye(len(target)))
    # Σ m_ij (x_i − x_j)² 展開成兩個矩陣乘積，不必逐一特徵建立 n×n 的距離表。
    mixed = pull * decay * 3
    spread = 2 * (scaled ** 2).T @ mixed.sum(axis=1) - 2 * (scaled * (mixed @ scaled)).sum(axis=0)
    gradient = -0.5 * np.concatenate(([(pull * kernel).sum()], spread, [noise * np.trace(pull)]))
    return value, gradient


def robust_weights(kernel, means, noise):
    """求每個測點的權重，並逐回合降低離譜測點的影響力。

    每回合拿掉一個測點、用其他測點推估它，差距越大，下一回合它的雜訊就越大（不必真的重算，可直接由反矩陣得到）。
    """
    noises = np.full(len(means), noise)
    for _ in range(ROBUST_ROUNDS):
        inverse = cho_solve(cho_factor(kernel + np.diag(noises + 1e-8), lower=True), np.eye(len(means)))
        # 留一差距的平方 ÷ 它應有的變異；1 左右屬於正常，遠大於 1 就是離譜。
        surprise = (inverse @ means) ** 2 / np.diag(inverse)
        noises = noise * USUAL_NOISE * (TAIL + surprise) / (TAIL + 1)
    return cho_solve(cho_factor(kernel + np.diag(noises + 1e-8), lower=True), means)


class GroupedGaussianProcess(RegressorMixin, BaseEstimator):
    """columns 為要使用的特徵欄，scales 為各欄除以多少，讓不同單位的特徵大小相近。

    前 setting_columns 欄用來辨認是不是同一組四參數。測過的參數不完全照抄實測平均，也不完全抹平：
    推估值與實測平均的差距補回 measured_share。2026-12-22 以 40 組在兩份檔案各測過的參數比較，
    補一半對「隔次重測」的平均誤差最小（樣本少，差距不大）。
    """

    def __init__(self, columns, scales, setting_columns=5, measured_share=0.5, tuning_settings=600, random_state=0):
        self.columns = columns
        self.scales = scales
        self.setting_columns = setting_columns
        self.measured_share = measured_share
        self.tuning_settings = tuning_settings
        self.random_state = random_state

    def _select(self, inputs):
        return np.asarray(inputs, dtype=float)[:, list(self.columns)] / np.asarray(self.scales, dtype=float)

    def _settings(self, inputs):
        return np.round(np.asarray(inputs, dtype=float)[:, :self.setting_columns], 6)

    def fit(self, inputs, target):
        self.n_features_in_ = np.shape(inputs)[1]
        settings, first, groups = np.unique(
            self._settings(inputs), axis=0, return_index=True, return_inverse=True,
        )
        points, groups = self._select(inputs)[first], groups.ravel()
        means = np.bincount(groups, np.asarray(target, dtype=float)) / np.bincount(groups)
        self.center_, self.spread_ = means.mean(), means.std() or 1.0
        means = (means - self.center_) / self.spread_

        # 影響距離只用部分測點決定就夠準；最後的推估仍使用全部測點。
        chosen = np.random.default_rng(self.random_state).permutation(len(points))[:self.tuning_settings]
        width = points.shape[1]
        result = minimize(
            negative_likelihood, np.log([1.0, *[1.5] * width, 0.05]), args=(points[chosen], means[chosen]),
            jac=True, method="L-BFGS-B", options={"maxiter": TUNING_ROUNDS},
            bounds=np.log([AMPLITUDE_BOUNDS, *[LENGTH_BOUNDS] * width, NOISE_BOUNDS]),
        )
        self.amplitude_, self.noise_ = np.exp(result.x[0]), np.exp(result.x[-1])
        self.lengths_ = np.exp(result.x[1:-1])
        self.points_ = points / self.lengths_
        kernel, _ = matern(self.points_, self.points_, self.amplitude_)
        self.weights_ = robust_weights(kernel, means, self.noise_)
        corrections = self.measured_share * self.spread_ * (means - kernel @ self.weights_)
        self.corrections_ = dict(zip(map(tuple, settings.tolist()), corrections.tolist()))
        return self

    def predict(self, inputs):
        kernel, _ = matern(self._select(inputs) / self.lengths_, self.points_, self.amplitude_)
        correction = [self.corrections_.get(tuple(row), 0.0) for row in self._settings(inputs).tolist()]
        return self.center_ + self.spread_ * (kernel @ self.weights_) + correction
