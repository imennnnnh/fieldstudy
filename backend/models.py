"""
這個檔案做什麼：猜落點的模型。先把四個參數換算成特徵，再請好幾個模型一起猜

目錄
  第 1 區  固定的設定
  第 2 區  特徵：把四個參數換算成模型看得懂的數字
  第 3 區  把模型組起來  ← 從這裡開始看
  第 4 區  用模型來猜
  第 5 區  高斯過程：看附近測過的點來猜

五種模型
  ET   種很多棵「如果…就…」的決策樹，各猜各的，再取平均
  HGB  決策樹一棵接一棵，後面的樹專門修正前面猜錯的地方
  GP   高斯過程：參數越像，落點就越像，所以看附近測過的點來猜
  SIM  球路模擬：用物理公式算球會飛到哪裡，不用另外學
  ENS  上面四個一起猜，再取平均；各有長處，平均起來最準

常看到的詞
  特徵       模型用來判斷的數字
  fit        訓練：給模型看題目和答案
  transform  換算：把參數變成特徵
  predict    預測：只給題目，請模型猜答案
  physics    球路的 100 個未知數，從實測的球估計出來（見 trajectory.py）
"""

import sys                                                    # 管理已經載入的程式檔

import numpy as np                                            # 一次算很多數字的工具
from scipy.linalg import cho_factor, cho_solve                # 解很大的方程式
from scipy.optimize import minimize                           # 找出讓結果最小的數字
from scipy.spatial.distance import cdist                      # 算每兩個點的距離
from sklearn.base import (                                    # 自己做模型的底稿
    BaseEstimator, RegressorMixin, TransformerMixin,
)
from sklearn.dummy import DummyClassifier                     # 不用學、永遠答同一種的模型
from sklearn.ensemble import (                                # 決策樹，和取平均的工具
    ExtraTreesClassifier, ExtraTreesRegressor,
    HistGradientBoostingClassifier, HistGradientBoostingRegressor,
    VotingClassifier, VotingRegressor,
)
from sklearn.pipeline import Pipeline                         # 把換算和模型串在一起

from .trajectory import simulate


# ==================================================
#  第 1 區  固定的設定
# ==================================================

# 決策樹種幾棵，越多越穩、也越慢
TREE_COUNT = 300

# 固定亂數，同一批資料每次訓練的結果才會一模一樣
RANDOM_SEED = 42

# 四個模型取平均時，各佔多少比重
# 2026-12-24 用沒拿來挑選過的三種考卷確認：沒測過的參數猜中同一格 59.0% → 61.4%
ENSEMBLE_WEIGHTS = {"ET": 1, "HGB": 1, "GP": 2, "SIM": 2}

# 要各自訓練的四個模型；ENS 是它們的平均，不用另外訓練
BASE_ALGORITHMS = ("ET", "HGB", "GP", "SIM")

# 特徵一共 18 欄，順序是：
#   第 0～4 欄    仰角、左右、側旋、上下旋、強度
#   第 5～9 欄    兩個參數相乘，例如「強度 × 側旋」
#   第 10～17 欄  球路模擬的結果：落點 X、落點 Y、過網高度、是否先彈己方桌、第一次觸桌位置……
ENGINEERED_FEATURES = 10  # 球路模擬從第幾欄開始

# 高斯過程只用這 10 欄（相乘的那 5 欄不用，球路模擬的結果裡已經包含了）
GP_COLUMNS = (0, 1, 2, 3, 4, 10, 11, 12, 13, 14)

# 上面 10 欄各除以多少，讓每一欄的大小差不多，才能一起比遠近
GP_SCALES = (28, 4, 1, 1, 50, 2, 2, 0.25, 1, 1.4)

# 測過的參數，猜的落點要往實測的平均靠近三分之一
# 2026-12-24 比較過：靠近更多的話，隔幾天重測的球反而會猜得比較差
MEASURED_SHARE = 1 / 3


# ==================================================
#  第 2 區  特徵：把四個參數換算成模型看得懂的數字
# ==================================================

def engineer(features):
    """
    做什麼：把四個參數換算成 10 個特徵
    輸入：很多組參數，每一列是（仰角, 左右, 旋球, 強度）
    輸出：每一列 10 個數字

    旋球是一個圓盤：01 在最上面、16 在側邊、31 在最下面，59 又回到 01 旁邊。
    直接給 1～59，模型會以為 59 和 1 差很遠，所以改用它在圓盤上的位置。
    """
    # 第 1 步：四個參數各拿出一整欄（.T 是把直的變成橫的）
    features = np.asarray(features, dtype=float)
    angle, position, spin, strength = features.T

    # 第 2 步：旋球換成圓盤上的位置，side 是左右、top 是上下，都在 -1～1 之間
    turn = (spin - 1) * (2 * np.pi / 60)
    side = np.sin(turn)
    top = np.cos(turn)

    # 第 3 步：把 10 個數字排成 10 欄
    return np.column_stack((
        angle,                  # 仰角
        position,               # 左右
        side,                   # 側旋
        top,                    # 上下旋
        strength,               # 強度
        strength * side,        # 越強的球，側旋的效果越大
        strength * top,         # 越強的球，上下旋的效果越大
        angle * strength,       # 仰角和強度一起決定球飛多遠
        (position - 5) * side,  # 左右位置和側旋互相加強或抵消
        angle * top,            # 仰角和上下旋互相加強或抵消
    ))


class FlightFeatures(TransformerMixin, BaseEstimator):
    """
    做什麼：換算出全部的 18 個特徵，放在每個模型的最前面
    輸入：physics 是球路的未知數
    """

    def __init__(self, physics):
        self.physics = physics

    def fit(self, features, _target=None):
        """
        做什麼：訓練。這裡沒有東西要學，記下參數有幾個就好
        輸入：很多組參數；_target 是正確答案，這裡用不到
        輸出：自己
        """
        self.n_features_in_ = np.shape(features)[1]
        return self

    def transform(self, features):
        """
        做什麼：把參數換算成特徵，前面 10 欄加上後面 8 欄球路模擬的結果
        輸入：很多組參數
        輸出：每組參數 18 個特徵
        """
        return np.column_stack((engineer(features), simulate(self.physics, features)))


# ==================================================
#  第 3 區  把模型組起來
# ==================================================

def make_model(algorithm, axis, physics):
    """
    做什麼：做出一個還沒訓練的落點模型
    輸入：
        algorithm  要哪一種：ET、HGB、GP、SIM 或 ENS
        axis       猜哪一邊：0 是前後（X）、1 是左右（Y）
        physics    球路的未知數
    輸出：可以直接給四個參數的模型
    """
    # 第 1 步：做出會猜的那個模型
    if algorithm == "ENS":
        estimator = make_average(axis)
    else:
        estimator = make_single(algorithm, axis, 1)

    # 第 2 步：前面接上換算特徵，之後只要給四個參數就能猜
    return Pipeline([
        ("features", FlightFeatures(physics)),
        ("model", estimator),
    ])


def make_average(axis):
    """
    做什麼：做出 ENS，也就是四個模型一起猜、再照比重平均
    輸入：axis 是猜哪一邊：0 是前後、1 是左右
    輸出：還沒訓練的模型
    """
    total = sum(ENSEMBLE_WEIGHTS.values())

    members = []
    weights = []
    for name, weight in ENSEMBLE_WEIGHTS.items():
        members.append((name, make_single(name, axis, weight / total)))
        weights.append(weight)

    return VotingRegressor(members, weights=weights)


def make_single(algorithm, axis, share):
    """
    做什麼：做出一個單獨的模型
    輸入：
        algorithm  要哪一種：ET、HGB、GP 或 SIM
        axis       猜哪一邊：0 是前後、1 是左右
        share      它在平均裡佔多少，單獨用就是 1
    輸出：還沒訓練的模型
    """
    if algorithm == "ET":
        return ExtraTreesRegressor(
            n_estimators=TREE_COUNT,   # 種幾棵樹
            min_samples_leaf=3,        # 每個結論至少要有 3 顆球支持，才不會死背
            max_features=1.0,          # 每次都考慮全部的特徵
            n_jobs=-1,                 # 用全部的處理器一起算
            random_state=RANDOM_SEED,  # 固定亂數
        )

    if algorithm == "HGB":
        return HistGradientBoostingRegressor(
            max_iter=400,              # 一共接幾棵樹
            learning_rate=0.05,        # 每棵樹只修正一點點，比較穩
            max_leaf_nodes=31,         # 每棵樹最多有幾個結論
            min_samples_leaf=10,       # 每個結論至少要有 10 顆球支持
            l2_regularization=1.0,     # 避免猜得太極端
            early_stopping=False,      # 固定關閉；沒寫的話，超過一萬筆就會自動抽走一成資料
            random_state=RANDOM_SEED,  # 固定亂數
        )

    if algorithm == "GP":
        # 四個模型裡只有它會往實測靠近，佔的比重越小就要靠得越多，平均後才剛好是三分之一
        return GroupedGaussianProcess(
            GP_COLUMNS,
            GP_SCALES,
            measured_share=MEASURED_SHARE / share,
            random_state=RANDOM_SEED,
        )

    # 剩下的就是 SIM，直接拿球路模擬算出的落點 X 或落點 Y
    return SimulatedLanding(ENGINEERED_FEATURES + axis)


class SimulatedLanding(RegressorMixin, BaseEstimator):
    """
    做什麼：SIM 模型，球路模擬算出的落點就是答案，不另外學
    輸入：column 是那個落點放在特徵的第幾欄
    """

    def __init__(self, column):
        self.column = column

    def fit(self, inputs, _target=None):
        """
        做什麼：訓練。這裡沒有東西要學，記下特徵有幾個就好
        輸入：很多組參數的特徵；_target 是正確答案，這裡用不到
        輸出：自己
        """
        self.n_features_in_ = np.shape(inputs)[1]
        return self

    def predict(self, inputs):
        """
        做什麼：拿出模擬的落點。飛出桌外的先拉回桌面，和別的模型平均時才不會差太多
        輸入：很多組參數的特徵
        輸出：每組參數一個座標
        """
        return within_table(np.asarray(inputs, dtype=float)[:, self.column])


def make_validity_model(labels, physics):
    """
    做什麼：做出一個還沒訓練、用來猜「是不是有效球」的模型
    輸入：
        labels   教材裡每顆球是不是有效球，是 1、不是 0
        physics  球路的未知數
    輸出：可以直接給四個參數的模型

    取 ET 和 HGB 兩個模型的平均。2026-12-22 比較過，比原本單獨用隨機森林準。
    """
    if np.unique(labels).size < 2:
        # 教材只有一種結果，沒有東西可以學，直接回答那一種
        estimator = DummyClassifier(strategy="prior")
    else:
        trees = ExtraTreesClassifier(
            n_estimators=TREE_COUNT,   # 種幾棵樹
            min_samples_leaf=5,        # 每個結論至少要有 5 顆球支持
            max_features=1.0,          # 每次都考慮全部的特徵
            n_jobs=-1,                 # 用全部的處理器一起算
            random_state=RANDOM_SEED,  # 固定亂數
        )
        boosting = HistGradientBoostingClassifier(
            max_iter=200,              # 一共接幾棵樹
            learning_rate=0.05,        # 每棵樹只修正一點點
            min_samples_leaf=20,       # 每個結論至少要有 20 顆球支持
            l2_regularization=1.0,     # 避免猜得太極端
            early_stopping=False,      # 固定關閉，原因和上面的 HGB 一樣
            random_state=RANDOM_SEED,  # 固定亂數
        )
        # soft 是把兩個模型說的機率平均，不是投票決定有或沒有
        estimator = VotingClassifier([("ET", trees), ("HGB", boosting)], voting="soft")

    return Pipeline([
        ("features", FlightFeatures(physics)),
        ("model", estimator),
    ])


def single_threaded(model):
    """
    做什麼：訓練完之後，改成只用一個處理器核心來猜
    輸入：訓練好的模型
    輸出：同一個模型

    網頁一次只猜一組參數，叫很多核心一起來幫忙的時間，比自己算完還久。
    """
    estimator = model.named_steps["model"]

    # 取平均的模型，裡面的每一個都要改
    if type(estimator) is VotingRegressor or type(estimator) is VotingClassifier:
        members = estimator.estimators_
    else:
        members = [estimator]

    for member in members:
        if "n_jobs" in member.get_params():
            member.set_params(n_jobs=None)
    return model


# ==================================================
#  第 4 區  用模型來猜
# ==================================================

def within_table(coordinates):
    """
    做什麼：把座標拉回第 1～5 格
    輸入：猜的座標，一個或很多個都可以
    輸出：小於 1 的變成 1、大於 5 的變成 5

    有效球一定在這個範圍，所以拉回來只會更準，不會更差。
    """
    return np.clip(coordinates, 1, 5)


def predict_axis(model, features):
    """
    做什麼：猜落點，一次只猜前後或只猜左右
    輸入：
        model     訓練好的落點模型
        features  很多組參數
    輸出：每組參數一個座標
    """
    return within_table(model.predict(features))


def valid_probability(model, features):
    """
    做什麼：猜是有效球的機率
    輸入：
        model     訓練好的有效球模型
        features  很多組參數
    輸出：每組參數一個機率，在 0～1 之間
    """
    # 第 1 步：教材裡一顆有效球都沒有的話，機率就是 0
    answers = list(model.classes_)
    if 1 not in answers:
        return np.zeros(len(features))

    # 第 2 步：模型會給「無效」和「有效」兩欄機率，拿出有效（1）的那一欄
    chances = model.predict_proba(features)
    return chances[:, answers.index(1)]


# ==================================================
#  第 5 區  高斯過程：看附近測過的點來猜
#
#  想法：參數越像，落點就越像。要猜一組新的參數，就看附近測過的點，越近的影響越大。
#  每個特徵都有自己的「影響距離」：距離短，代表這個特徵差一點點，落點就會差很多。
#
#  這一區是數學公式，知道它在做什麼就好，不用每一行都看懂。
#  工具內建的版本算這麼多特徵很慢，所以自己寫，答案一樣但快很多。
# ==================================================

ROOT3 = np.sqrt(3)

# 訓練時要找的三種數字，各自可以在什麼範圍內找
AMPLITUDE_BOUNDS = (1e-2, 1e3)  # 訊號大小：落點本身的變化有多大
LENGTH_BOUNDS = (0.05, 100)     # 影響距離
NOISE_BOUNDS = (1e-3, 1)        # 雜訊大小：同一組參數，每次落點不一樣的程度

# 找影響距離時最多調整幾次。2026-12-22 比較過：25 次和 100 次一樣準，時間少一半
TUNING_ROUNDS = 25

# 降低離譜測點的影響力
# 2026-12-23 用三種考卷比較過：沒測過的參數平均少差約 0.006 格，測過的參數沒有變差
TAIL = 4            # 數字越小，離譜的測點影響力降得越多
USUAL_NOISE = 0.8   # 原本的雜訊被離譜的測點撐大了，所以一般的測點打八折
ROBUST_ROUNDS = 4   # 反覆修正幾次


def matern(left, right, amplitude):
    """
    做什麼：算兩邊的測點有多像，離得越遠越不像
    輸入：
        left, right  兩邊的測點，每一列是一個
        amplitude    訊號大小
    輸出：每兩個測點有多像，和算到一半的數字（後面調整影響距離時會用到）
    """
    distance = ROOT3 * cdist(left, right)
    decay = amplitude * np.exp(-distance)
    return decay * (1 + distance), decay


def negative_likelihood(logs, inputs, target):
    """
    做什麼：看一組影響距離有多不適合這批資料，訓練時就是要讓它越小越好
    輸入：
        logs    正在試的數字：訊號大小、每個特徵的影響距離、雜訊大小（都先取對數）
        inputs  每個測點的特徵
        target  每個測點的落點
    輸出：有多不適合，和每個數字該往哪一邊調
    """
    # 第 1 步：把三種數字拿出來，exp 是把對數變回原本的數字
    amplitude = np.exp(logs[0])
    lengths = np.exp(logs[1:-1])
    noise = np.exp(logs[-1])

    # 第 2 步：算每兩個測點有多像
    scaled = inputs / lengths
    kernel, decay = matern(scaled, scaled, amplitude)

    # 第 3 步：算每個測點的影響力，再算這組數字有多不適合
    size = len(target)
    factor = cho_factor(kernel + (noise + 1e-8) * np.eye(size), lower=True)
    weights = cho_solve(factor, target)
    value = 0.5 * target @ weights + np.log(np.diag(factor[0])).sum()

    # 第 4 步：算每個數字該往哪一邊調，用整張表相乘，比一個一個特徵算快很多
    pull = np.outer(weights, weights) - cho_solve(factor, np.eye(size))
    mixed = pull * decay * 3
    squares = 2 * (scaled ** 2).T @ mixed.sum(axis=1)
    products = 2 * (scaled * (mixed @ scaled)).sum(axis=0)

    for_amplitude = [(pull * kernel).sum()]
    for_lengths = squares - products
    for_noise = [noise * np.trace(pull)]
    gradient = -0.5 * np.concatenate((for_amplitude, for_lengths, for_noise))
    return value, gradient


def robust_weights(kernel, means, noise):
    """
    做什麼：算每個測點的影響力，離譜的測點影響力要小一點
    輸入：
        kernel  每兩個測點有多像
        means   每個測點的落點
        noise   雜訊大小
    輸出：每個測點的影響力
    """
    size = len(means)
    noises = np.full(size, noise)

    for _round in range(ROBUST_ROUNDS):
        # 第 1 步：假裝沒測過這個點，用其他的點猜它，看差多少（1 左右正常，遠大於 1 就是離譜）
        factor = cho_factor(kernel + np.diag(noises + 1e-8), lower=True)
        inverse = cho_solve(factor, np.eye(size))
        surprise = (inverse @ means) ** 2 / np.diag(inverse)

        # 第 2 步：越離譜的點，雜訊調得越大，影響力就越小
        noises = noise * USUAL_NOISE * (TAIL + surprise) / (TAIL + 1)

    # 第 3 步：用最後的雜訊算出影響力
    factor = cho_factor(kernel + np.diag(noises + 1e-8), lower=True)
    return cho_solve(factor, means)


class GroupedGaussianProcess(RegressorMixin, BaseEstimator):
    """
    做什麼：GP 模型
    輸入：
        columns          用哪幾欄特徵
        scales           每一欄除以多少
        setting_columns  前面幾欄用來分辨是不是同一組參數
        measured_share   測過的參數，猜的落點要往實測靠近多少，0 是不靠近、1 是完全照實測
        tuning_settings  找影響距離時最多用幾個測點
        random_state     固定亂數
    """

    def __init__(self, columns, scales, setting_columns=5, measured_share=0.5,
                 tuning_settings=600, random_state=0):
        self.columns = columns
        self.scales = scales
        self.setting_columns = setting_columns
        self.measured_share = measured_share
        self.tuning_settings = tuning_settings
        self.random_state = random_state

    def pick_points(self, inputs):
        """
        做什麼：拿出要用的那幾欄特徵，再各自除以 scales
        輸入：很多組參數的特徵
        輸出：每組參數一列，每一欄的大小差不多，才能一起比遠近
        """
        chosen = np.asarray(inputs, dtype=float)[:, list(self.columns)]
        return chosen / np.asarray(self.scales, dtype=float)

    def pick_settings(self, inputs):
        """
        做什麼：拿出前面幾欄，用來分辨是不是同一組參數
        輸入：很多組參數的特徵
        輸出：每組參數一列，兩列完全一樣就是同一組
        """
        return np.round(np.asarray(inputs, dtype=float)[:, :self.setting_columns], 6)

    def fit(self, inputs, target):
        """
        做什麼：訓練
        輸入：
            inputs  每顆球的特徵
            target  每顆球的落點，只看前後或只看左右
        輸出：訓練好的模型
        """
        self.n_features_in_ = np.shape(inputs)[1]

        # 第 1 步：同一組參數的球合成一個測點，落點取平均
        settings, first, groups = np.unique(
            self.pick_settings(inputs), axis=0, return_index=True, return_inverse=True,
        )
        groups = groups.ravel()
        points = self.pick_points(inputs)[first]
        means = np.bincount(groups, np.asarray(target, dtype=float)) / np.bincount(groups)

        # 第 2 步：落點先減掉平均、再除以散開的程度，數字的大小才會剛好
        self.center_ = means.mean()
        self.spread_ = means.std()
        if self.spread_ == 0:
            self.spread_ = 1.0  # 全部的落點都一樣，除以 1 就好
        means = (means - self.center_) / self.spread_

        # 第 3 步：找出最適合的影響距離，隨機挑一部分測點來找就夠準了
        shuffled = np.random.default_rng(self.random_state).permutation(len(points))
        chosen = shuffled[:self.tuning_settings]
        width = points.shape[1]
        start = np.log([1.0] + [1.5] * width + [0.05])
        bounds = np.log([AMPLITUDE_BOUNDS] + [LENGTH_BOUNDS] * width + [NOISE_BOUNDS])
        result = minimize(
            negative_likelihood,
            start,
            args=(points[chosen], means[chosen]),
            jac=True,
            method="L-BFGS-B",
            bounds=bounds,
            options={"maxiter": TUNING_ROUNDS},
        )
        self.amplitude_ = np.exp(result.x[0])
        self.lengths_ = np.exp(result.x[1:-1])
        self.noise_ = np.exp(result.x[-1])

        # 第 4 步：用全部的測點，算出每個測點的影響力
        self.points_ = points / self.lengths_
        kernel, _decay = matern(self.points_, self.points_, self.amplitude_)
        self.weights_ = robust_weights(kernel, means, self.noise_)

        # 第 5 步：記下測過的參數各要補多少，猜的時候才會往實測靠近
        corrections = self.measured_share * self.spread_ * (means - kernel @ self.weights_)
        self.corrections_ = {}
        for setting, correction in zip(settings.tolist(), corrections.tolist()):
            self.corrections_[tuple(setting)] = correction
        return self

    def predict(self, inputs):
        """
        做什麼：猜落點
        輸入：很多組參數的特徵
        輸出：每組參數一個座標
        """
        # 第 1 步：看附近的測點，越像的影響越大，加起來就是猜的落點
        points = self.pick_points(inputs) / self.lengths_
        kernel, _decay = matern(points, self.points_, self.amplitude_)
        guesses = self.center_ + self.spread_ * (kernel @ self.weights_)

        # 第 2 步：測過的參數補上記下來的差距，沒測過的補 0
        corrections = []
        for setting in self.pick_settings(inputs).tolist():
            corrections.append(self.corrections_.get(tuple(setting), 0.0))
        return guesses + corrections


# 高斯過程原本是另一個檔案 gaussian_process.py，之前存好的模型還會去那裡找它
# 這一行是告訴 Python：要找那個檔案時，來這裡就對了
# 所以這一行不要刪，這個檔案裡的 class 也不要改名，不然存好的模型會打不開
sys.modules["backend.gaussian_process"] = sys.modules[__name__]
