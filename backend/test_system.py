"""驗證實測資料解析、模型評分與服務 API。"""

import asyncio
import csv
import io
import json
import os
import re
import tempfile
import unittest
from collections import Counter
from concurrent.futures.process import BrokenProcessPool
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import numpy as np
from openpyxl import Workbook

from . import models, old_trajectory, site_page, training
from .app import SITE_TABLE_ERROR, create_app, reliability
from .evaluation import cell_probabilities, evaluate, landing_errors, landing_spread, summarize_validity
from .excel_loader import EXCEL_HEADERS, PARAMETER_KEYS, Ball, DataError, ExcelSource, parse_integer, read_excel
from .gaussian_process import GroupedGaussianProcess, matern, negative_likelihood, robust_weights
from .models import (
    ENGINEERED_FEATURES, LandingFeatures, engineer, make_model, make_validity_model, predict_axis, single_threaded,
    valid_probability,
)
from .review import MIN_SHARED_SETTINGS, compare_runs, suspicious_rows
from .site_table import (
    HIT_CHANCE, NO_PROBABILITY, SIZES, STEPS, build_site_table, encode, landing_hundredths, whole_percents,
)
from .storage import KEEP_RUNS, PublishedRun, prune_old_runs, read_json, replaced_files, use_retests, write_json
from .training import (
    Steps, TrainingError, choose_winners, cross_validate, make_folds, outlier_mask, prepare_validity, seen_evaluation,
    seen_folds, train, train_validity,
)
from .trajectory import (
    FLIGHT_FEATURES, MACHINE, NET, NET_HEIGHT, SCALE, SPLITS, START, fit_trajectories, fit_trajectory, launch_terms,
    mismatch, simulate, summarize_settings,
)


RUNTIME = Path(__file__).resolve().parent.parent / "runtime"


class GroupMean:
    """測試用模型：預測同四參數訓練球的平均；看過這顆球就會被拉向它自己。"""

    def fit(self, inputs, target):
        self.means = {}
        for row, value in zip(map(tuple, inputs), target):
            self.means.setdefault(row, []).append(value)
        return self

    def predict(self, inputs):
        return [float(np.mean(self.means.get(tuple(row), [3.0]))) for row in inputs]


def workbook_bytes(rows, extra_sheets=None):
    """以指定資料列建立記憶體中的 Excel 測試檔。"""
    workbook = Workbook()
    workbook.active.title = "實測"
    for sheet, data in {"實測": rows, **(extra_sheets or {})}.items():
        target = workbook.active if sheet == "實測" else workbook.create_sheet(sheet)
        for row in data:
            target.append(row)
    stream = io.BytesIO()
    workbook.save(stream)
    workbook.close()
    return stream.getvalue()


def ball(row, landing, *, file_id=1, serve=1, filename="檔.xlsx"):
    """一顆假的實測球；每一列各是一組不同的參數。"""
    setting = (row % 28 + 1, row % 9 + 1, row % 59 + 1, row % 99 + 1)
    raw = f"({landing[0]},{landing[1]})" if landing != (0, 0) else "未過網"
    return Ball(f"{file_id}:實測:{row}:{serve}", file_id, filename, "實測", row, row, serve, setting, raw, landing)


def prediction(measured, predicted):
    """逐球驗證紀錄裡，把關用得到的那幾欄。"""
    return {
        **dict(zip(PARAMETER_KEYS, measured.parameters, strict=True)),
        "actual_x": measured.landing[0], "actual_y": measured.landing[1],
        "predicted_x": predicted[0], "predicted_y": predicted[1],
    }


class FixedAxis:
    """不管輸入什麼都猜同一個數字的假模型。"""

    def __init__(self, value):
        self.value = value

    def predict(self, features):
        return [self.value] * len(features)


class DataTests(unittest.TestCase):
    """涵蓋 Excel 格式、資料類型及逐球展開規則。"""

    def setUp(self):
        RUNTIME.mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=RUNTIME)
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)

    def source(self, number, contents):
        """將測試 Excel 放進此案例的暫存目錄。"""
        path = self.directory / f"{number}.xlsx"
        path.write_bytes(contents)
        return ExcelSource(number, "同名.xlsx", path)

    def test_expansion_keeps_source_and_repeats(self):
        """確認重複資料有各自的球號，並可追溯來源。"""
        row = ("A", "13.0", 2, 3, 4, "(1, 2)", "(1,2)", "未過網", None, "(0,3)")
        data = workbook_bytes(
            [(*EXCEL_HEADERS, "補測順位"), ("預填",), row, row,
             ("全缺測", 1, 2, 3, 4, "(0,0)", "無效球", "（1，2）")],
            {"補測": [EXCEL_HEADERS, row], "說明": [("項目", "內容")]},
        )
        balls, counts = read_excel([self.source(n, data) for n in (1, 2)], lambda *args: None)
        self.assertEqual(len(balls), 18)
        self.assertEqual(len({ball.ball_id for ball in balls}), 18)
        self.assertEqual(balls[0].row, 3)
        self.assertEqual(balls[0].parameters, (13, 2, 3, 4))
        self.assertEqual(balls[0].test_id, "A")
        self.assertEqual([ball.landing for ball in balls[:3]], [(1, 2), (1, 2), (0, 0)])
        self.assertEqual(
            [
                counts[name]
                for name in ("total_balls", "valid_balls", "invalid_balls", "missing_balls")
            ],
            [40, 12, 6, 22],
        )
        self.assertNotIn("training_balls", counts)
        self.assertNotIn("training_groups", counts)

    def test_invalid_parameter_even_if_all_landings_are_missing(self):
        """確認落點全缺測的資料列仍會檢查四參數。"""
        data = workbook_bytes([EXCEL_HEADERS, ("A", 13.5, 2, 3, 4)])
        with self.assertRaises(DataError) as failure:
            read_excel([self.source(1, data)], lambda *args: None)
        self.assertEqual(failure.exception.details, {
            "file": "同名.xlsx", "sheet": "實測", "row": 2, "field": "仰角角度", "raw_value": "13.5",
        })

    def test_retested_rows_name_the_row_they_replace(self):
        """重測檔多兩欄，寫明原本的檔案和列號；沒寫的列就是一般的新資料，列號寫錯要講出來。"""
        headers = (*EXCEL_HEADERS, "原本的檔案", "原本第幾列")
        row = ("A", 1, 2, 3, 4, "(1,2)", None, None, None, None)
        good = self.source(1, workbook_bytes([headers, (*row, " 第一批.XLSX ", "36"), row]))
        balls, _ = read_excel([good], lambda *args: None)
        self.assertEqual([(ball.parameters, ball.replaces) for ball in balls], [
            ((1, 2, 3, 4), ("第一批.xlsx", 36)), ((1, 2, 3, 4), None),
        ])
        with self.assertRaises(DataError) as failure:
            read_excel([self.source(2, workbook_bytes([headers, (*row, "第一批.xlsx")]))], lambda *args: None)
        self.assertEqual((failure.exception.details["row"], failure.exception.details["field"]), (2, "原本第幾列"))

    def test_every_file_needs_a_qualified_sheet(self):
        """確認每份檔案至少有一張格式正確的工作表。"""
        good = self.source(1, workbook_bytes([EXCEL_HEADERS]))
        bad = self.source(2, workbook_bytes([("說明",)]))
        with self.assertRaisesRegex(DataError, "找不到"):
            read_excel([good, bad], lambda *args: None)
        with self.assertRaisesRegex(DataError, "無法讀取"):
            read_excel([good, self.source(3, b"invalid xlsx")], lambda *args: None)

    def test_integer_validation(self):
        """檢查等於整數的數字可用，其他輸入會被拒絕。"""
        for accepted in (13, 13.0, " 13.00 ", "1.3e1"):
            self.assertEqual(parse_integer(accepted, "仰角", 28), 13)
        for rejected in (True, None, 13.5, "13.000000000000001", "NaN", "", 29, 0):
            with self.subTest(rejected=rejected), self.assertRaises(DataError):
                parse_integer(rejected, "仰角", 28)


class ModelTests(unittest.TestCase):
    def splits_for(self, first_groups, second_groups, repeats=1):
        features = np.asarray([
            [group, 2, 3, 4] for group in range(1, first_groups + second_groups + 1)
            for _ in range(repeats)
        ])
        coordinates = np.asarray([(1, 2)] * first_groups * repeats + [(5, 4)] * second_groups * repeats)
        folds, meta = make_folds(features, coordinates)
        self.assertEqual(len(folds), 5)
        seen = []
        for label, (training, validation) in zip("ABCDE", folds, strict=True):
            train_groups = {tuple(row) for row in features[training]}
            val_groups = {tuple(row) for row in features[validation]}
            self.assertTrue(train_groups.isdisjoint(val_groups))
            self.assertEqual(meta["folds"][label], {
                "training_balls": len(training), "validation_balls": len(validation),
                "training_groups": len(train_groups), "validation_groups": len(val_groups),
            })
            seen.extend(validation.tolist())
        self.assertEqual(sorted(seen), list(range(len(features))))
        return meta

    def test_outlier_mask_drops_disconnected_balls_per_axis(self):
        """同組五球 X、Y 分開看，不和多數「連在一起」的球才算離群；平手或球太少不剔除。"""
        cases = [
            # X 的 1 和其他球隔一格以上 → 離群；3、4 相鄰算連在一起。
            ([(3, 2), (4, 2), (4, 2), (3, 2), (1, 2)], [False, False, False, False, True]),
            # Y 的 5 與多數群斷開 → 離群；X 都連在一起。
            ([(2, 1), (2, 2), (3, 1), (2, 2), (2, 5)], [False, False, False, False, True]),
            # 2 對 2 平手，無法判斷誰才正常 → 不剔除。
            ([(1, 3), (1, 3), (4, 3), (4, 3)], [False] * 4),
            # 只有兩顆球 → 不判斷。
            ([(1, 1), (5, 5)], [False, False]),
        ]
        for landings, expected in cases:
            with self.subTest(landings=landings):
                coordinates = np.asarray(landings)
                groups = np.zeros(len(landings), dtype=int)
                self.assertEqual(outlier_mask(coordinates, groups).tolist(), expected)
        # 不同組各自判斷，不會互相影響。
        coordinates = np.asarray([(1, 1)] * 3 + [(5, 5)] * 3)
        self.assertFalse(outlier_mask(coordinates, np.asarray([0, 0, 0, 1, 1, 1])).any())

    def test_prune_old_runs_keeps_recent_and_current(self):
        """只留最近幾份模型資料夾；正式模型即使最舊也不刪，非 run_id 的資料夾不動。"""
        RUNTIME.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=RUNTIME) as directory:
            artifacts = Path(directory)
            runs = [str(uuid4()) for _ in range(KEEP_RUNS + 2)]
            for age, run_id in enumerate(runs):
                (artifacts / run_id).mkdir()
                stamp = 1_000_000 + age
                os.utime(artifacts / run_id, (stamp, stamp))
            (artifacts / ".staging-x").mkdir()
            (artifacts / "latest_success.json").write_text("{}", encoding="utf-8")
            current = runs[0]  # 最舊的那份是正式模型
            prune_old_runs(artifacts, current)
            kept = {path.name for path in artifacts.iterdir()}
            self.assertEqual(kept, {current, *runs[-(KEEP_RUNS - 1):], ".staging-x", "latest_success.json"})

    def test_saving_waits_while_another_program_reads_the_file(self):
        """防毒剛好在讀舊檔時 Windows 會拒絕取代：放開後要存得進去；一直不放就報錯，舊檔不受影響。"""
        RUNTIME.mkdir(exist_ok=True)
        replace_now = Path.replace
        refusals = iter([True, True, False])

        def busy(source, target):
            if next(refusals):
                raise PermissionError("另一個程式正在讀")
            return replace_now(source, target)

        with tempfile.TemporaryDirectory(dir=RUNTIME) as directory:
            path = Path(directory) / "狀態.json"
            write_json(path, {"次": 1})
            with patch("backend.storage.time.sleep") as wait, patch.object(Path, "replace", busy):
                write_json(path, {"次": 2})
            self.assertEqual((read_json(path), wait.call_count), ({"次": 2}, 2))
            with (
                patch("backend.storage.time.sleep"), patch.object(Path, "replace", side_effect=PermissionError),
                self.assertRaises(PermissionError),
            ):
                write_json(path, {"次": 3})
            self.assertEqual((read_json(path), [file.name for file in path.parent.iterdir()]), ({"次": 2}, [path.name]))

    def test_stratified_fold_keeps_sparse_warning(self):
        split = self.splits_for(10, 1)
        self.assertEqual(split["method"], "StratifiedGroupKFold")
        self.assertTrue(split["warnings"])
        self.assertIsNone(split["fallback_reason"])

    def test_small_cells_use_group_kfold(self):
        with patch("backend.training.StratifiedGroupKFold") as stratified:
            split = self.splits_for(4, 4)
        stratified.assert_not_called()
        self.assertEqual(split["method"], "GroupKFold")
        self.assertIn("單格最大球數為 4", split["fallback_reason"])

    def test_sparse_group_coverage_does_not_trigger_fallback(self):
        rows = [EXCEL_HEADERS] + [
            ("測試", n, 2, 3, 4, "(1,2)", "(1,2)") if n <= 3 else
            ("測試", n, 2, 3, 4, "(5,4)", "(5,4)")
            for n in range(1, 7)
        ]
        balls, counts = read_excel(
            [ExcelSource(1, "組數不足.xlsx", io.BytesIO(workbook_bytes(rows)))], lambda *args: None,
        )
        with patch("backend.models.TREE_COUNT", 2):
            _, _, report, _ = train(balls, counts, "test", lambda *args, **kwargs: None)
        self.assertEqual(report["split"]["method"], "StratifiedGroupKFold")
        self.assertIsNone(report["split"]["fallback_reason"])
        summary = report["data_summary"]
        self.assertEqual(summary["sparse_cells"], [
            {"x": 1, "y": 2, "balls": 6, "groups": 3},
            {"x": 5, "y": 4, "balls": 6, "groups": 3},
        ])
        self.assertEqual(summary["grid"][1][0], {"balls": 6, "groups": 3})
        self.assertEqual(summary["grid"][3][4], {"balls": 6, "groups": 3})
        self.assertEqual(summary["grid"][0][0], {"balls": 0, "groups": 0})
        self.assertEqual(summary["x_counts"], [6, 0, 0, 0, 6])
        self.assertEqual(summary["y_counts"], [0, 6, 0, 6, 0])
        self.assertEqual(len(summary["unobserved_cells"]), 23)
        self.assertEqual(summary["min_observed_balls"], 6)

    def test_invalid_stratified_folds_fall_back_and_validate(self):
        invalid = [(np.array([0]), np.array([], dtype=int))] * 5
        with patch("backend.training.StratifiedGroupKFold.split", return_value=iter(invalid)):
            split = self.splits_for(6, 6)
        self.assertEqual(split["method"], "GroupKFold")
        self.assertIn("A 折缺少訓練或驗證資料", split["fallback_reason"])
        with patch("backend.training.GroupKFold.split", return_value=iter(invalid)):
            with self.assertRaisesRegex(TrainingError, "GroupKFold 切分未通過驗證"):
                self.splits_for(4, 4)

    def test_unexpected_split_failure_keeps_reason(self):
        with (
            patch("backend.training.StratifiedGroupKFold.split", side_effect=ValueError("split failure")),
            patch("backend.training.GroupKFold") as backup,
        ):
            with self.assertRaisesRegex(TrainingError, "ValueError: split failure"):
                self.splits_for(6, 6)
        backup.assert_not_called()

    def test_model_settings(self):
        expected = {
            "ET": ("ExtraTreesRegressor", {"n_estimators": 300, "min_samples_leaf": 3, "max_features": 1.0}),
            "HGB": ("HistGradientBoostingRegressor", {"max_iter": 400, "learning_rate": 0.05, "early_stopping": False}),
        }
        for algorithm, (name, settings) in expected.items():
            estimator = make_model(algorithm).named_steps["model"]
            self.assertEqual(type(estimator).__name__, name)
            self.assertEqual(estimator.get_params()["random_state"], 42)
            for key, value in settings.items():
                self.assertEqual(estimator.get_params()[key], value)
        ensemble = make_model("ENS").named_steps["model"]
        self.assertEqual(type(ensemble).__name__, "VotingRegressor")
        self.assertEqual([name for name, _ in ensemble.estimators], ["ET", "HGB", "GP", "SIM"])
        self.assertEqual(ensemble.weights, [1, 1, 2, 2])
        # 不管單獨用還是平均，測過的參數都往實測靠三分之一。
        alone = make_model("GP").named_steps["model"]
        self.assertEqual(type(alone).__name__, "GroupedGaussianProcess")
        self.assertAlmostEqual(alone.measured_share, 1 / 3)
        self.assertAlmostEqual(dict(ensemble.estimators)["GP"].measured_share * 2 / 6, 1 / 3)

    def test_average_is_scored_the_way_it_will_be_used(self):
        """五折考的模型平均，要和正式上線的那個模型算出一模一樣的答案。"""
        random = np.random.default_rng(0)
        features = np.column_stack([random.integers(1, top + 1, 40) for top in (28, 9, 59, 99)])
        coordinates = np.column_stack([random.integers(1, 6, 40) for _ in range(2)])
        folds = [(np.delete(np.arange(40), part), part) for part in np.split(np.arange(40), 5)]
        with patch("backend.models.TREE_COUNT", 2):
            _, predictions, _ = cross_validate(
                features, coordinates, folds, [START] * 5, Steps(lambda *args, **kwargs: None, 40),
            )
            training_part, validation = folds[2]
            for column, axis in enumerate("xy"):
                model = make_model("ENS", column, START).fit(features[training_part], coordinates[training_part, column])
                np.testing.assert_allclose(
                    predictions[f"ENS{axis}"][validation], predict_axis(model, features[validation]),
                )

    def test_spin_is_treated_as_a_dial(self):
        """旋球 01 在圓盤頂端、16 在側邊、31 在底部，59 與 01 相鄰。"""
        rows = engineer([[7, 5, 1, 10], [7, 5, 16, 10], [7, 5, 59, 10], [7, 5, 31, 10]])
        self.assertEqual(rows.shape, (4, 10))
        side, top = rows[:, 2], rows[:, 3]
        self.assertAlmostEqual(side[0], 0.0)
        self.assertAlmostEqual(top[0], 1.0)
        self.assertAlmostEqual(side[1], 1.0)
        self.assertAlmostEqual(top[3], -1.0)
        self.assertLess(np.hypot(side[2] - side[0], top[2] - top[0]), 0.25)
        model = make_model("ET").fit([[n, 5, n, 10] for n in range(1, 9)], range(8))
        self.assertEqual(model.n_features_in_, 4)

    def test_saved_models_predict_single_threaded(self):
        """正式模型存檔前改為單執行緒，個別模型與模型平均都要生效。"""
        features, target = [[n, 5, n, 10] for n in range(1, 13)], range(12)
        for algorithm in ("ET", "GP", "ENS"):
            estimator = single_threaded(make_model(algorithm).fit(features, target)).named_steps["model"]
            parts = estimator.estimators_ if algorithm == "ENS" else [estimator]
            for part in parts:
                if "n_jobs" in part.get_params():
                    self.assertIsNone(part.get_params()["n_jobs"], algorithm)

    def test_simulated_flight_follows_physics(self):
        """低仰角先彈己方桌、高仰角直接過網；下旋落點比上旋遠；左右位置讓落點往兩側分開；側旋讓球往旁邊彎。"""
        def one(*setting):
            return dict(zip(FLIGHT_FEATURES, simulate(START, [setting])[0], strict=True))

        low, high = one(1, 5, 1, 30), one(28, 5, 1, 30)
        self.assertEqual((low["是否先彈己方桌"], high["是否先彈己方桌"]), (1, 0))
        self.assertLess(low["第一次觸桌位置"], NET)
        self.assertGreater(high["過網高度"], NET_HEIGHT)
        self.assertLess(high["落地下墜速度"], 0)
        self.assertGreater(one(20, 5, 31, 20)["模擬 X"], one(20, 5, 1, 20)["模擬 X"])
        self.assertLess(one(20, 1, 1, 20)["模擬 Y"], 3)
        self.assertGreater(one(20, 9, 1, 20)["模擬 Y"], 3)
        self.assertAlmostEqual(high["模擬 Y"], 3, delta=0.2)
        self.assertGreater(abs(one(20, 5, 16, 20)["模擬 Y"] - one(20, 5, 46, 20)["模擬 Y"]), 0.5)

    def test_simulation_does_not_depend_on_batch(self):
        """同一組參數單獨算、和其他參數一起算，結果都要一模一樣。"""
        settings = [[angle, position, dial, 35] for angle in (1, 14, 28) for position in (2, 8) for dial in (1, 20, 46)]
        together = simulate(START, settings)
        self.assertEqual(together.shape, (18, len(FLIGHT_FEATURES)))
        self.assertTrue(np.isfinite(together).all())
        for index, setting in enumerate(settings):
            np.testing.assert_array_equal(simulate(START, [setting])[0], together[index])

    def test_models_saved_before_the_new_simulation_keep_their_answers(self):
        """報表版本 6～8 的模型檔記著 18 個未知數；載入後要用當時的模擬算，答案才不會變。"""
        physics = [0.25, 0, -14, 1.67, 3.4, 0.2, 0, 4.5, 40, 3, -0.9, 0.12, 0.006, 0.85, 0.2, 0, 0, 0]
        settings = [[1, 5, 1, 30], [28, 5, 1, 30], [20, 2, 46, 45], [7, 8, 16, 99]]
        expected = [
            [5.0726428, 3.0, 0.2100835, 1, 0.6959665, 5.3426394], [8.0, 3.0, 0.7961314, 0, 3.9092591, 4.4191122],
            [8.0, 3.8662517, 0.6133546, 0, 5.0, 5.2239904], [4.0876660, 3.9928236, 0.1324250, 0, 2.3530204, 16.5900784],
        ]
        np.testing.assert_allclose(old_trajectory.simulate(physics, settings), expected, rtol=1e-6)
        features = LandingFeatures(physics).fit(settings).transform(settings)
        self.assertEqual(features.shape, (4, ENGINEERED_FEATURES + 6))
        np.testing.assert_allclose(features[:, ENGINEERED_FEATURES:], expected, rtol=1e-6)

    def test_trajectory_fit_recovers_the_machine(self):
        """用已知的假機台造資料，估計後的模擬要明顯比起始值貼近；資料太少時沿用起始值。"""
        random = np.random.default_rng(1)
        machine = START + 0.5 * SCALE * random.normal(size=START.size)
        settings = np.column_stack([random.integers(1, top + 1, 260) for top in (28, 9, 59, 60)])
        balls = []
        for number, (setting, (x, y, net, *_)) in enumerate(zip(settings, simulate(machine, settings))):
            if net < NET_HEIGHT:
                raw, landing = "未過網", (0, 0)
            elif x > 5.5:
                raw, landing = "飛出台面", (0, 0)
            else:
                landing = tuple(int(np.clip(round(float(value)), 1, 5)) for value in (x, y))
                raw = f"({landing[0]},{landing[1]})"
            balls.append(Ball(str(number), 1, "假機台.xlsx", "實測", number, number, 1, tuple(map(int, setting)), raw, landing))
        measured, observed = summarize_settings(balls)
        terms = launch_terms(measured)
        fitted = fit_trajectory(balls)
        self.assertLess(mismatch(fitted, terms, observed), 0.5 * mismatch(START, terms, observed))
        np.testing.assert_array_equal(fit_trajectory(balls[:20]), START)

    def test_trajectory_batches_match_one_by_one(self):
        """同時估計多批的結果，要和逐批估計一模一樣；計算程序中途被系統關掉時，剩下的改回逐批算。"""
        balls = [
            Ball(str(number), 1, "檔.xlsx", "實測", number, number, 1, (number % 28 + 1, number % 9 + 1, number % 59 + 1, number), "(3,3)", (3, 3))
            for number in range(1, 91)
        ]
        batches = [balls, balls[:80], balls[:10]]
        with patch("backend.trajectory.MAX_ROUNDS", 2):
            expected = [fit_trajectory(batch) for batch in batches]
            self.assertFalse(np.array_equal(expected[0], START))
            with patch("backend.trajectory.WORKERS", 1):
                np.testing.assert_array_equal(list(fit_trajectories(batches)), expected)

            def killed(*_args, **_kwargs):
                def run(_tasks):
                    yield expected[0]
                    raise BrokenProcessPool("記憶體不足")
                return run

            with patch("backend.trajectory.Parallel", side_effect=killed):
                np.testing.assert_array_equal(list(fit_trajectories(batches)), expected)
        np.testing.assert_array_equal(expected[2], START)

    def test_hopeless_physics_never_wins(self):
        """不合理的物理參數讓球速算到爆掉時，差距要記為無限大，不能變成無法比較的數字。"""
        terms = launch_terms([[5, 5, 1, 99], [20, 5, 31, 50]])
        observed = np.asarray([[3, 3], [3, 3], [1, 1], [0, 0], [0, 0]], dtype=float)
        broken = START.copy()
        broken[SPLITS[-1] + list(MACHINE).index("drag")] = -50
        self.assertEqual(mismatch(broken, terms, observed), np.inf)
        self.assertLess(mismatch(START, terms, observed), np.inf)

    def test_gaussian_process_interpolates_and_blends_measured_settings(self):
        random = np.random.default_rng(0)
        inputs = random.uniform(-2, 2, (150, 5))
        target = np.sin(inputs[:, 0]) + 0.5 * inputs[:, 1]
        logs = np.log([1.2, *[0.9, 1.4, 2.0, 3.0, 1.1], 0.05])
        _, gradient = negative_likelihood(logs, inputs[:40], target[:40])
        for index in range(logs.size):
            shift = np.eye(logs.size)[index] * 1e-5
            slope = (negative_likelihood(logs + shift, inputs[:40], target[:40])[0]
                     - negative_likelihood(logs - shift, inputs[:40], target[:40])[0]) / 2e-5
            self.assertAlmostEqual(gradient[index], slope, places=3)

        model = GroupedGaussianProcess(range(5), [1] * 5).fit(inputs[:120], target[:120])
        self.assertLess(np.abs(model.predict(inputs[120:]) - target[120:]).mean(), 0.15)

        # 某一組實測和鄰近趨勢不同：測過的參數介於推估與實測平均之間，沒測過的參數不受這項補正影響。
        target[0] += 3
        smooth, blended, exact = (
            GroupedGaussianProcess(range(5), [1] * 5, measured_share=share).fit(inputs[:120], target[:120])
            for share in (0, 0.5, 1)
        )
        first = [float(model.predict(inputs[:1])[0]) for model in (smooth, blended, exact)]
        self.assertAlmostEqual(first[2], target[0], places=5)
        self.assertAlmostEqual(first[1], (first[0] + first[2]) / 2, places=5)
        np.testing.assert_allclose(smooth.predict(inputs[120:]), exact.predict(inputs[120:]))

    def test_gaussian_process_resists_a_wild_setting(self):
        """一組離譜的實測只能稍微影響附近的推估，也不能讓正常的測點跟著失準。"""
        inputs = np.linspace(-3, 3, 61)[:, None]
        target = np.sin(inputs[:, 0])
        wild = target.copy()
        wild[30] += 4
        kernel, _ = matern(inputs, inputs, 1.0)
        noise = 0.05
        plain = kernel @ np.linalg.solve(kernel + noise * np.eye(len(target)), wild)
        robust = kernel @ robust_weights(kernel, wild, noise)
        nearby = np.r_[25:30, 31:36]
        self.assertLess(np.abs(robust - target)[nearby].mean(), 0.5 * np.abs(plain - target)[nearby].mean())
        self.assertLess(np.abs(kernel @ robust_weights(kernel, target, noise) - target).mean(), 0.05)

    def test_trajectory_never_sees_the_held_out_settings(self):
        """五折估計球路時，考卷的四參數組連同無效球都要拿掉；已實測評估只拿掉考卷那幾顆球。"""
        rows = [EXCEL_HEADERS] + [
            ("測試", group, 2, 3, 4, *["(1,2)" if group % 2 else "(2,2)"] * 4, "未過網") for group in range(1, 11)
        ]
        balls, counts = read_excel(
            [ExcelSource(1, "防偷看.xlsx", io.BytesIO(workbook_bytes(rows)))], lambda *args: None,
        )
        calls = []

        def record(training):
            calls.append(list(training))
            return START

        with patch("backend.trajectory.fit_trajectory", side_effect=record), patch("backend.models.TREE_COUNT", 2):
            _, records, _, chances = train(balls, counts, "test", lambda *args, **kwargs: None)
        self.assertEqual(len(chances), len(balls))
        # 五折、已實測五折、正式重訓一次、有效球機率五折。
        self.assertEqual(len(calls), 16)
        for fold, training in zip("ABCDE", calls[:5]):
            held_out = {row["angle"] for row in records if row["fold"] == fold}
            self.assertEqual({ball.parameters[0] for ball in training}, set(range(1, 11)) - held_out)
            self.assertEqual(len(training), 5 * (10 - len(held_out)))
        missing = [{ball.ball_id for ball in balls} - {ball.ball_id for ball in training} for training in calls[5:10]]
        self.assertEqual(sorted(ball_id for group in missing for ball_id in group), sorted(row["ball_id"] for row in records))
        self.assertEqual(calls[10], balls)

    def test_baseline_uses_training_means_and_average_wins_ties(self):
        rows = [EXCEL_HEADERS] + [
            ("測試", group, 2, 3, 4, f"({group},2)") for group in range(1, 6)
        ]
        balls, counts = read_excel(
            [ExcelSource(1, "基準線.xlsx", io.BytesIO(workbook_bytes(rows)))], lambda *args: None,
        )
        fitted = []

        class MeanModel:
            def fit(self, features, target):
                self.value = float(target.mean())
                fitted.append((len(features), self.value))
                return self

            def predict(self, features):
                return [self.value] * len(features)

        with (
            patch("backend.training.make_model", side_effect=lambda algorithm, column, physics: MeanModel()),
            patch("backend.training.single_threaded", side_effect=lambda model: model),
        ):
            _, records, report, chances = train(balls, counts, "test", lambda *args, **kwargs: None)
        self.assertIsNone(chances)
        self.assertEqual(report["winners"], {"x": "ENSx", "y": "ENSy"})
        # 五組各只有一顆球：已實測參數命中率沒有球可計分，不多訓練，也不給數字。
        self.assertEqual([count for count, _ in fitted], [4] * 40 + [5, 5])
        self.assertIsNone(report["seen_evaluation"])
        self.assertEqual(report["selection"]["ETx"], report["selection"]["baseline_x"])
        self.assertEqual(report["selection"]["ENSx"], report["selection"]["baseline_x"])
        self.assertEqual(report["selection"]["ETy"], report["selection"]["baseline_y"])
        self.assertEqual(report["evaluation"], report["baseline_evaluation"])
        for record in records:
            self.assertEqual(record["baseline_x"], (15 - record["actual_x"]) / 4)
            self.assertEqual(record["baseline_y"], 2.0)

    def test_average_is_replaced_only_by_a_clearly_better_model(self):
        """單一模型只贏一點點等於平手，仍用模型平均；贏很多才換。"""
        scores = {"ETx": 0.27, "HGBx": 0.28, "GPx": 0.2499, "SIMx": 0.29, "ENSx": 0.25,
                  "ETy": 0.27, "HGBy": 0.28, "GPy": 0.24, "SIMy": 0.26, "ENSy": 0.25}
        selection = {name: {"mean": score} for name, score in scores.items()}
        self.assertEqual(choose_winners(selection), {"x": "ENSx", "y": "GPy"})

    def test_seen_evaluation_never_scores_a_ball_the_model_saw(self):
        """已實測參數命中率：每顆球由同組其他球訓練、沒看過這顆的模型來猜；整組只有一顆的球不計分。"""
        features = np.asarray([[group, 5, 1, 50] for group in range(1, 7) for _ in range(5)] + [[20, 5, 1, 50]])
        # 每組五球 X 為 2,2,3,4,4：拿掉任何一顆，剩下的仍連在一起，不會有離群球。Y 固定。
        coordinates = np.asarray([(x, group % 5 + 1) for group in range(1, 7) for x in (2, 2, 3, 4, 4)] + [(3, 3)])
        _, groups = np.unique(features, axis=0, return_inverse=True)
        groups = groups.ravel()

        for training, validation in seen_folds(groups):
            self.assertFalse(np.intersect1d(training, validation).size)
            # 同組五球平均分到五折：每折每組剛好一顆。
            self.assertEqual(sorted(groups[validation][groups[validation] < 6].tolist()), list(range(6)))

        stages = []
        with patch("backend.training.make_model", side_effect=lambda algorithm, column, physics: GroupMean()):
            result = seen_evaluation(
                features, coordinates, groups, {"x": "ETx", "y": "ETy"}, seen_folds(groups), [START] * 5,
                Steps(lambda phase, *args, **kwargs: stages.append(phase), 10),
            )
        self.assertEqual(set(stages), {"seen_validation"})
        self.assertEqual(result["balls"], 30)
        # 猜 X=k 那顆時只看得到同組另外四顆：(15-k)/4，差 1.25、0、1.25。若偷看到自己（五顆平均 3），平均偏差會是 0.8 而不是 1.0。
        self.assertAlmostEqual(result["mean_distance"], 1.0)
        # 只有 X=3 那顆猜中（3.25、2.75 都四捨五入成 3）。
        self.assertAlmostEqual(result["same_cell"], 0.2)

    def test_seen_evaluation_judges_outliers_without_the_held_out_ball(self):
        """離群球每折只用教材判斷：考卷那顆球的落點不能決定哪些教材球被剔除。"""
        # 第一組 X 為 1,1,4,4,4：五顆一起看時兩顆 1 是離群球。
        # 但拿掉一顆 4 當考卷後，教材剩 1,1,4,4，兩群一樣大、無法判斷，不剔除，平均 2.5。
        # 若用全部資料判斷，兩顆 1 一律被剔除，猜 4 的球會被猜成 4（偷看到考卷那顆在 4 那群）。
        features = np.asarray([[1, 5, 1, 50]] * 5 + [[2, 5, 1, 50]] * 5)
        coordinates = np.asarray([(x, 3) for x in (1, 1, 4, 4, 4)] + [(2, 3)] * 5)
        _, groups = np.unique(features, axis=0, return_inverse=True)

        with patch("backend.training.make_model", side_effect=lambda algorithm, column, physics: GroupMean()):
            result = seen_evaluation(
                features, coordinates, groups.ravel(), {"x": "ETx", "y": "ETy"}, seen_folds(groups.ravel()), [START] * 5,
                Steps(lambda *args, **kwargs: None, 10),
            )
        # 考 X=1：教材 1,4,4,4，那顆 1 是離群球，猜 4，差 3。考 X=4：教材 1,1,4,4 不剔除，猜 2.5，差 1.5。
        # 第一組 (3+3+1.5×3)/5 = 2.1；第二組全中。偷看的話第一組只有 (3+3)/5 = 1.2，同格 0.8。
        self.assertAlmostEqual(result["mean_distance"], (3 + 3 + 1.5 * 3) / 10)
        self.assertAlmostEqual(result["same_cell"], 0.5)

    def test_old_reports_hide_the_inflated_seen_rate(self):
        """版本 4 的已實測命中率是拿訓練球回測，偏高，單球預測不顯示；版本 5 起照常顯示。"""
        seen = {"balls": 10, "same_cell": 0.9, "within_one": 1.0, "mean_distance": 0.2}
        self.assertIsNone(reliability({"report_version": 4, "seen_evaluation": seen}, True))
        self.assertEqual(reliability({"report_version": 5, "seen_evaluation": seen}, True), seen)

    def test_validity_model_learns_which_settings_fly_out(self):
        """強度高的設定全是無效球時，有效球機率要明顯偏低，且五折以四參數分組。"""
        rows = [EXCEL_HEADERS] + [
            ("測試", angle, 5, 1, strength, *(["飛出台面"] * 5 if strength > 50 else ["(3,3)"] * 5))
            for angle in range(1, 11) for strength in (10, 20, 80, 90)
        ]
        balls, _ = read_excel([ExcelSource(1, "有效率.xlsx", io.BytesIO(workbook_bytes(rows)))], lambda *args: None)
        stages = []
        steps = Steps(lambda phase, *args, **kwargs: stages.append(phase), 6)
        with patch("backend.models.TREE_COUNT", 20):
            model, summary, chances = train_validity(prepare_validity(balls), START, [START] * 5, steps)
        self.assertEqual(set(stages), {"validity"})
        # 每顆球的留出機率和球的順序相同。
        flew_out = np.array([ball.landing == (0, 0) for ball in balls])
        self.assertLess(chances[flew_out].mean(), chances[~flew_out].mean())
        self.assertTrue(summary["available"])
        self.assertEqual((summary["balls"], summary["groups"]), (200, 40))
        self.assertAlmostEqual(summary["valid_rate"], 0.5)
        self.assertGreater(summary["accuracy"], 0.9)
        self.assertLess(summary["brier"], summary["baseline_brier"])
        self.assertLess(valid_probability(model, [[5, 5, 1, 90]])[0], 0.2)
        self.assertGreater(valid_probability(model, [[5, 5, 1, 10]])[0], 0.8)

    def test_validity_model_needs_both_outcomes_and_five_settings(self):
        rows = [EXCEL_HEADERS] + [("測試", angle, 2, 3, 4, "(1,2)") for angle in range(1, 6)]
        balls, _ = read_excel([ExcelSource(1, "全有效.xlsx", io.BytesIO(workbook_bytes(rows)))], lambda *args: None)
        model, summary, chances = train_validity(prepare_validity(balls), START, [], None)
        self.assertIsNone(model)
        self.assertIsNone(chances)
        self.assertEqual(summary, {"available": False, "reason": "這批資料沒有無效球，無法學習哪些參數容易發出無效球。"})
        rows = [EXCEL_HEADERS] + [("測試", angle, 2, 3, 4, "(1,2)", "未過網") for angle in range(1, 5)]
        balls, _ = read_excel([ExcelSource(1, "組數不足.xlsx", io.BytesIO(workbook_bytes(rows)))], lambda *args: None)
        self.assertIn("少於五組", train_validity(prepare_validity(balls), START, [], None)[1]["reason"])

    def test_validity_summary_bands_and_single_class_model(self):
        labels = np.array([0, 0, 1, 1, 1])
        summary = summarize_validity(labels, np.array([0.1, 0.3, 0.6, 0.9, 1.0]), np.full(5, 0.6))
        self.assertEqual(
            [(band["balls"], band["valid_balls"]) for band in summary["bands"]],
            [(1, 0), (1, 0), (1, 1), (2, 2)],
        )
        self.assertEqual((summary["accuracy"], summary["baseline_accuracy"], summary["auc"]), (1.0, 0.6, 1.0))
        self.assertAlmostEqual(summary["baseline_brier"], 0.24)
        only_invalid = make_validity_model([0] * 5).fit([[n, 5, n, 10] for n in range(1, 6)], [0] * 5)
        self.assertEqual(valid_probability(only_invalid, [[1, 5, 1, 10]]).tolist(), [0.0])

    def test_saved_models_can_still_find_their_code(self):
        """已保存的模型檔記著程式的位置（backend.training），整理程式時這些名稱不能不見。"""
        for name in ("engineer", "LandingFeatures", "AdaptiveMLP"):
            self.assertIs(getattr(training, name), getattr(models, name))

    def test_predictions_stay_on_the_table(self):
        model = GroupMean().fit([[1, 1, 1, 1], [2, 1, 1, 1], [3, 1, 1, 1]], [0.4, 3.3, 5.8])
        self.assertEqual(predict_axis(model, [[1, 1, 1, 1], [2, 1, 1, 1], [3, 1, 1, 1]]).tolist(), [1, 3.3, 5])

    def test_cell_probabilities_match_how_often_balls_land_there(self):
        """假造已知散開寬度的球：估出的寬度要接近真值，說幾成機率的格子，實際就約有幾成球落在那裡。"""
        random = np.random.default_rng(0)
        centers = random.uniform(1, 5, 6000)
        actual = np.clip(np.round(centers + random.normal(0, 0.4, 6000)), 1, 5).astype(int)
        spread = landing_spread(centers, actual)
        self.assertAlmostEqual(spread, 0.4, delta=0.06)

        chosen = np.flatnonzero((centers > 2.6) & (centers < 2.8))
        table = np.asarray(cell_probabilities(2.7, 1.0, (spread, spread)))
        self.assertEqual(table.shape, (5, 5))
        self.assertAlmostEqual(table.sum(), 1)
        self.assertEqual(np.unravel_index(table.argmax(), table.shape), (2, 0))
        self.assertAlmostEqual(table[2].sum(), (actual[chosen] == 3).mean(), delta=0.08)

    def test_progress_is_one_bar_that_only_moves_forward(self):
        """整趟訓練的進度只會往前，總步數不變，最後一步剛好對上總數。"""
        for landings in (["(1,2)", "(2,2)", "未過網"], ["(1,2)", "(2,2)"]):
            rows = [EXCEL_HEADERS] + [("測試", group, 2, 3, 4, *landings) for group in range(1, 8)]
            balls, counts = read_excel(
                [ExcelSource(1, "進度.xlsx", io.BytesIO(workbook_bytes(rows)))], lambda *args: None,
            )
            reported = []

            def progress(_phase, _message, completed=None, total=None, **_details):
                if total is not None:
                    reported.append((completed, total))

            with patch("backend.models.TREE_COUNT", 2):
                train(balls, counts, "test", progress)
            total = reported[0][1]
            self.assertEqual(reported, [(step, total) for step in range(total)])

    def test_errors_and_fold_weighting(self):
        folds = [[{
            "actual_x": 2, "actual_y": 3, "predicted_x": x, "predicted_y": 4,
        }] * count for x, count in ((3, 1), (3, 1), (3, 1), (3, 1), (4, 6))]
        self.assertAlmostEqual(sum(evaluate(fold)["x"]["mse"] for fold in folds) / 5, 1.6)
        pooled = evaluate([record for fold in folds for record in fold])
        self.assertAlmostEqual(pooled["x"]["mse"], 2.8)
        self.assertAlmostEqual(pooled["y"]["mse"], 1.0)
        self.assertAlmostEqual(pooled["rmse_distance"], 3.8 ** 0.5)
        errors = landing_errors((2, 3), (2.6, 4.0))
        self.assertAlmostEqual(errors["dx"], 0.6)
        self.assertEqual(errors["dy"], 1.0)
        self.assertAlmostEqual(errors["distance"], 1.36 ** 0.5)


class ReviewTests(unittest.TestCase):
    """訓練完的把關：變差的模型不換上、可能記錯的列要列出來、改過的檔案取代舊的。"""

    def compare(self, hits_before, hits_after, extra=()):
        """每組參數一球、實測都是 (3, 3)；兩份清單各說上一版和這一版有沒有猜中。"""
        balls = [ball(row, (3, 3)) for row in range(len(hits_before))]
        guess = {True: (3.2, 2.9), False: (1.0, 1.0)}
        previous = PublishedRun(
            {}, {}, measured={item.parameters: [item.landing] for item in balls},
            predicted={item.parameters: guess[bool(hit)] for item, hit in zip(balls, hits_before, strict=True)},
        )
        records = [prediction(item, guess[bool(hit)]) for item, hit in zip(balls, hits_after, strict=True)]
        return compare_runs(previous, [*records, *extra])

    def test_a_clearly_worse_model_is_told_apart_from_noise(self):
        """差距超過誤差範圍才算變準或變差；小小的起伏算差不多，完全相同也是差不多。"""
        half = [row % 2 for row in range(200)]
        worse = [row % 2 and row > 40 for row in range(200)]
        noise = [not hit if row in {1, 2, 3} else hit for row, hit in enumerate(half)]
        self.assertEqual(self.compare(half, worse)["verdict"], "worse")
        self.assertEqual(self.compare(worse, half)["verdict"], "better")
        self.assertEqual(self.compare(half, noise)["verdict"], "same")
        same = self.compare(half, half)
        self.assertEqual((same["verdict"], same["before"], same["after"], same["margin"]), ("same", 0.5, 0.5, 0))
        self.assertEqual((same["balls"], same["settings"], same["added"]), (200, 200, 0))

    def test_only_balls_known_to_both_versions_are_on_the_exam(self):
        """新加入的球和改正過的落點不能當考題；相同的參數太少就不比。"""
        half = [row % 2 for row in range(200)]
        # 20 組新參數，再加上一顆舊參數、但落點上一版沒有的球；全部猜錯也不影響結果。
        extra = [prediction(ball(row, (5, 5)), (1.0, 1.0)) for row in range(1000, 1020)]
        extra.append(prediction(ball(0, (4, 4)), (1.0, 1.0)))
        result = self.compare(half, half, extra)
        self.assertEqual((result["verdict"], result["balls"], result["settings"]), ("same", 200, 200))
        self.assertEqual(result["added"], 20)
        few = half[:MIN_SHARED_SETTINGS - 1]
        self.assertIsNone(self.compare(few, few))

    def test_balls_of_one_setting_count_as_one_opinion(self):
        """同一組的五球一起對或一起錯，誤差範圍要以組估計，不能當成五倍的證據。"""
        balls = [ball(row, (3, 3), serve=serve) for row in range(150) for serve in range(1, 6)]
        previous = PublishedRun(
            {}, {}, measured={item.parameters: [(3, 3)] * 5 for item in balls},
            predicted={item.parameters: (3, 3) for item in balls},
        )
        records = [prediction(item, (1, 1) if item.row < 15 else (3, 3)) for item in balls]
        result = compare_runs(previous, records)
        self.assertEqual((result["balls"], result["settings"]), (750, 150))
        self.assertAlmostEqual(result["margin"], 1.96 * (0.1 * 0.9 / 150) ** 0.5)

    def test_rows_worth_checking_again(self):
        """離預測很遠、或模型很有把握卻整列相反，才列出來；檢查只列出，不會更動資料。"""
        landings = {
            1: [(2, 2)] * 5, 2: [(5, 5)] * 5, 3: [(0, 0)] * 5, 4: [(3, 3)] * 5, 5: [(2, 3), *[(0, 0)] * 4], 6: [(0, 0)] * 5,
        }
        balls = [ball(row, landing, serve=serve) for row, five in landings.items() for serve, landing in enumerate(five, 1)]
        chance = {1: 0.9, 2: 0.9, 3: 0.99, 4: 0.01, 5: 0.01, 6: 0.5}
        records = [prediction(item, (2.4, 2.4)) for item in balls if item.landing != (0, 0)]
        chances = np.array([chance[item.row] for item in balls])
        result = suspicious_rows(balls, records, chances, set())
        self.assertEqual(
            [(row["row"], row["reason"]) for row in result["rows"]], [(2, "landing"), (3, "invalid"), (4, "valid")],
        )
        self.assertEqual((result["checked"], result["new_only"]), (6, False))
        self.assertEqual(result["rows"][1]["landings"], ["未過網"] * 5)
        self.assertEqual(json.loads(json.dumps(result["rows"][0]))["predicted"], [2.4, 2.4])
        # 沒有有效球機率模型時，只看落點。
        self.assertEqual([row["row"] for row in suspicious_rows(balls, records, None, set())["rows"]], [2])
        # 有新檔案時只檢查新檔案。
        newer = suspicious_rows([*balls, ball(9, (2, 2), file_id=2)], records + [
            prediction(ball(9, (2, 2)), (2, 2)),
        ], np.append(chances, 0.9), {2})
        self.assertEqual(newer, {"checked": 1, "new_only": True, "rows": []})

    def test_a_shifted_block_points_to_the_neighbouring_row(self):
        """連續幾列都像下一列的結果，才提醒可能整段錯開；單獨一列像隔壁列當作巧合。"""
        places = [(1, 1), (5, 5), (1, 5), (5, 1), (3, 3), (1, 3), (5, 3), (3, 1), (3, 5), (1, 1), (5, 5)]
        for wrong, expected in (({3, 4, 5}, {3: 4, 4: 5, 5: 6}), ({3}, {3: None})):
            with self.subTest(wrong=wrong):
                balls = [ball(row, places[row + (row in wrong)]) for row in range(10)]
                records = [prediction(item, places[item.row]) for item in balls]
                found = suspicious_rows(balls, records, None, set())["rows"]
                self.assertEqual({row["row"]: row["like_row"] for row in found}, expected)

    def test_a_corrected_file_replaces_the_old_one(self):
        """改過的版本取代舊的，改檔名也認得；測別的參數、只重測一小部分、一起上傳的檔案都不算取代。"""
        def replaced(new_name, change):
            old = [ball(row, (3, 3), filename="第一批.xlsx") for row in range(100)]
            new = [change(replace(item, file_id=2, filename=new_name)) for item in old]
            sources = [ExcelSource(1, "第一批.xlsx", None), ExcelSource(2, new_name, None)]
            balls = [*old, *(item for item in new if item)]
            self.assertEqual(replaced_files(sources, balls, {1, 2}), {})
            return replaced_files(sources, balls, {2})

        def corrected(item):
            return replace(item, landing=(4, 4)) if item.row < 10 else item

        def measured_again(item):
            return replace(item, landing=(4, 4))

        self.assertEqual(replaced("第一批.xlsx", corrected), {1: {"old": "第一批.xlsx", "new": "第一批.xlsx"}})
        self.assertEqual(replaced("改正版.xlsx", corrected), {1: {"old": "第一批.xlsx", "new": "改正版.xlsx"}})
        self.assertTrue(replaced("第一批.XLSX", measured_again))
        self.assertFalse(replaced("重測.xlsx", measured_again))
        self.assertFalse(replaced("重測.xlsx", lambda item: item if item.row < 10 else None))
        self.assertFalse(replaced("第一批.xlsx", lambda item: replace(item, parameters=(28, 9, 59, item.row % 99 + 1))))


    def test_retests_replace_only_the_rows_they_name(self):
        """重測檔只換掉它寫明、而且已經測過的列；別份檔案的同一組參數、參數對不上的列都不動。"""
        old = [ball(row, (3, 3), serve=serve, filename="第一批.xlsx") for row in range(1, 5) for serve in range(1, 6)]
        elsewhere = ball(1, (5, 5), file_id=2, filename="第二批.xlsx")

        def retest(row, landing, target):
            return replace(ball(row, landing, file_id=3, filename="重測.xlsx"), replaces=("第一批.xlsx", target))

        # 第 1 列重測成別格、第 2 列重測是無效球、第 3 列寫錯列號（參數對不上），第 4 列還沒測。
        again = [retest(1, (4, 4), 1), retest(2, (0, 0), 2), retest(3, (4, 4), 4)]
        # 一共 8 列：第一批 4 列、第二批 1 列、重測檔測過的 3 列。
        counts = {"total_balls": 40, "valid_balls": 23, "invalid_balls": 1, "missing_balls": 16}
        balls, left, retested = use_retests([*old, elsewhere, *again], counts, {3})
        self.assertEqual(balls, [*old[10:], elsewhere, *again])
        self.assertEqual(left, {"total_balls": 30, "valid_balls": 13, "invalid_balls": 1, "missing_balls": 16})
        self.assertEqual(retested, {"found": 2, "missing": 1})
        # 之後每次訓練都照樣換掉，只是不再重複提醒。
        self.assertEqual(use_retests([*old, elsewhere, *again], counts, set()), (balls, left, {"found": 0, "missing": 0}))
        # 沒有重測檔時，什麼都不變。
        counts = {"total_balls": 25, "valid_balls": 21, "invalid_balls": 0, "missing_balls": 4}
        self.assertEqual(use_retests([*old, elsewhere], counts, {1}), ([*old, elsewhere], counts, {"found": 0, "missing": 0}))


async def respond(app, method, path, *, body=b"", content_type=b"application/json", site=None, host=b"127.0.0.1:8000"):
    """直接送出 ASGI 請求，收集 HTTP 狀態、標頭與原始內容。"""
    messages = []
    incoming = [{"type": "http.request", "body": body, "more_body": False}]

    async def receive():
        # 內容只送一次；之後和真的連線一樣等著，直到回應送完。
        return incoming.pop() if incoming else await asyncio.Event().wait()

    async def send(message):
        messages.append(message)

    await app({
        "type": "http", "asgi": {"version": "3.0"}, "method": method,
        "path": path, "root_path": "", "query_string": b"",
        "headers": [
            (b"host", host), (b"content-type", content_type), *([(b"sec-fetch-site", site)] if site else []),
        ],
    }, receive, send)
    return messages[0]["status"], dict(messages[0]["headers"]), b"".join(part.get("body", b"") for part in messages[1:])


async def request(*args, **options):
    """送出請求，回傳 HTTP 狀態與內容（JSON 會先解開）。"""
    status, headers, content = await respond(*args, **options)
    is_json = headers[b"content-type"] == b"application/json"
    return status, json.loads(content) if is_json else content.decode("utf-8")


def multipart(files):
    """產生 API 測試所需的 multipart 上傳內容。"""
    boundary = b"TableTennisTestBoundary"
    parts = []
    for name, contents in files:
        parts.append(
            b"--" + boundary + b'\r\nContent-Disposition: form-data; name="files"; filename="' +
            name.encode("utf-8") + b'"\r\n\r\n' + contents + b"\r\n"
        )
    return {
        "body": b"".join(parts) + b"--" + boundary + b"--\r\n",
        "content_type": b"multipart/form-data; boundary=" + boundary,
    }


class SurfaceAxis:
    """假模型：答案隨四參數變化，用來確認表的排列順序和數字沒有對錯格。"""

    classes_ = (0, 1)

    def __init__(self, *weights):
        self.weights = weights

    def predict(self, features):
        return 1 + 4 * (np.asarray(features) @ self.weights % 1)

    def predict_proba(self, features):
        share = np.asarray(features) @ self.weights % 1
        return np.column_stack((1 - share, share))


def read_site_table(directory):
    """照 frontend/table.js 的做法把表還原，每列一種答案、每格一組參數。"""
    return unpack_answers(np.frombuffer((directory / "predictions.bin").read_bytes(), np.uint8)).reshape(3, *SIZES)


def unpack_answers(packed):
    numbers = packed.reshape(-1, 3) @ (65536, 256, 1)
    return np.stack((100 + numbers % 401, 100 + numbers // 401 % 401, numbers // 401 ** 2))


def read_targets(directory):
    """「指定落點」的表：最準的是第幾種仰角和左右位置、那一組的答案、有幾種打得中；各依格子、旋球、強度排列。"""
    rows = np.frombuffer((directory / "targets.bin").read_bytes(), np.uint8).reshape(-1, 5)
    shape = (5, 5, *SIZES[2:])
    return rows[:, 0].reshape(shape), unpack_answers(rows[:, 1:4]).reshape(3, *shape), rows[:, 4].reshape(shape)


# 兩組參數的小表：X 是 1.00 和 5.00、Y 是 1.50 和 5.00，有效球機率是 100% 和「沒有」。
GOOD_NUMBERS = encode(np.array([[100, 500], [150, 500], [100, NO_PROBABILITY]]))
# 同一份小表的「指定落點」：25 格都一樣，兩種球各有一組打得中。
GOOD_TARGETS = b"".join(b"\0" + GOOD_NUMBERS[start:start + 3] + b"\1" for start in (0, 3)) * 25


def write_small_table(directory, numbers=GOOD_NUMBERS, targets=GOOD_TARGETS, **changes):
    """寫出一份只有兩組參數的答案表，用來測試更新網站前的檢查。"""
    directory.mkdir(exist_ok=True)
    (directory / "predictions.bin").write_bytes(numbers)
    (directory / "targets.bin").write_bytes(targets)
    write_json(directory / "predictions.json", {
        "sizes": [1, 1, 1, 2], "chances": {"x": [], "y": []},
        "table_sha256": sha256(numbers).hexdigest(), "targets_sha256": sha256(targets).hexdigest(), **changes,
    })


class SiteTableTests(unittest.TestCase):
    """從答案表查到的，要和模型算的一樣。"""

    def test_rounding_never_moves_a_ball_to_another_cell(self):
        values = np.linspace(1, 5, 40001)
        stored = landing_hundredths(values)
        self.assertTrue(np.array_equal(np.floor(stored / 100 + 0.5), np.floor(values + 0.5)))
        self.assertLess(np.abs(stored / 100 - values).max(), 0.0101)
        self.assertEqual(landing_hundredths([1.497, 1.5, 5]).tolist(), [149, 150, 500])

    def test_rounding_keeps_the_validity_warning(self):
        self.assertEqual(whole_percents([0, 0.197, 0.2, 0.4999, 0.5, 0.934, 1]).tolist(), [0, 19, 20, 49, 50, 93, 100])

    def test_table_answers_every_setting_like_the_model(self):
        fakes = {
            "x": SurfaceAxis(0.013, 0.11, 0.0071, 0.0037), "y": SurfaceAxis(0.031, 0.07, 0.0113, 0.0019),
            "valid": SurfaceAxis(0.017, 0.05, 0.0029, 0.0101),
        }
        report = {
            "run_id": "test-run", "validation_hits": {"same_cell": 6, "within_one": 9},
            "evaluation": {"balls": 10, "mean_distance": 0.5},
        }
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory) / "data"
            steps = []
            build_site_table(PublishedRun(report, fakes, {}, (0.4, 0.5)), folder, steps.append)
            self.assertEqual(steps, list(range(STEPS)))
            table, info = read_site_table(folder), read_json(folder / "predictions.json")
            self.assertEqual((info["run_id"], tuple(info["sizes"])), ("test-run", SIZES))
            self.assertEqual((info["accuracy"]["within_one"], info["report"]), (0.9, report))
            site_page.check_table(folder)
            for setting in ((1, 1, 1, 1), (28, 9, 59, 99), (20, 5, 1, 45), (3, 8, 41, 7)):
                x, y, valid = table[(slice(None), *(value - 1 for value in setting))]
                exact = [fakes[axis].predict([setting])[0] for axis in "xy"]
                self.assertLess(np.abs(np.array([x, y]) / 100 - exact).max(), 0.0101)
                self.assertAlmostEqual(valid / 100, fakes["valid"].predict_proba([setting])[0, 1], delta=0.0101)
                looked_up = np.outer(info["chances"]["x"][x - 100], info["chances"]["y"][y - 100])
                np.testing.assert_allclose(looked_up, cell_probabilities(x / 100, y / 100, (0.4, 0.5)), atol=2e-4)
            self.check_targets(folder, table, info["chances"])
            # 沒有有效球機率模型時仍能產生表；沒有每格機率就挑不出最準的一組，「指定落點」的表是空的。
            del fakes["valid"]
            build_site_table(PublishedRun(report, fakes), folder, steps.append)
            self.assertTrue((read_site_table(folder)[2] == NO_PROBABILITY).all())
            self.assertIsNone(read_json(folder / "predictions.json")["chances"])
            site_page.check_table(folder)
            self.assertEqual((folder / "targets.bin").read_bytes(), b"")
            self.assertEqual(len(list(folder.iterdir())), 3)

    def check_targets(self, folder, table, chances):
        """「指定落點」給的那一組，要是全部仰角和左右位置裡最準的，而且和「落點預測」查到的是同一個答案。"""
        aims, answers, hits = read_targets(folder)
        x, y, valid = table
        along, across = np.array(chances["x"]), np.array(chances["y"])
        for front, side in ((0, 0), (2, 3), (4, 4)):
            every = valid / 100 * along[x - 100, front] * across[y - 100, side]
            every = every.reshape(SIZES[0] * SIZES[1], *SIZES[2:])
            best = aims[front, side][None]
            np.testing.assert_array_equal(np.take_along_axis(every, best, 0)[0], every.max(axis=0))
            np.testing.assert_array_equal(hits[front, side], (every >= HIT_CHANCE).sum(axis=0))
            for given, whole in zip(answers[:, front, side], table, strict=True):
                np.testing.assert_array_equal(given, np.take_along_axis(whole.reshape(every.shape), best, 0)[0])
        self.assertGreater(hits.max(), 0)

    def test_the_page_reads_the_table_the_way_it_was_written(self):
        script = "".join((site_page.FRONTEND / name).read_text(encoding="utf-8") for name in ("table.js", "target.js"))
        for name in ("ANSWER_BYTES", "AXIS_STEPS", "NO_PROBABILITY", "TARGET_BYTES"):
            self.assertIn(f"const {name} = {getattr(site_page, name)};", script)
        # 球速和旋球的分類要從 1 號接到最後一號，中間不能有漏掉或重複的。
        for name, last in (("SPINS", SIZES[2]), ("SPEEDS", SIZES[3])):
            kinds = re.search(rf"const {name} = \[(.*?)\];", script, re.DOTALL)[1]
            numbers = [n for first, end in re.findall(r", (\d+), (\d+)\]", kinds) for n in range(int(first), int(end) + 1)]
            self.assertEqual(numbers, list(range(1, last + 1)), name)


class SitePageTests(unittest.TestCase):
    """公開網站和系統共用畫面，但不能帶到訓練功能，也不能放進多餘的檔案。"""

    def test_visitors_get_the_same_page_without_training(self):
        system = (site_page.FRONTEND / "index.html").read_text(encoding="utf-8")
        page = site_page.public_page()
        prediction = re.compile(r'<section class="workspace" id="prediction-view".*</main>', re.DOTALL)
        self.assertEqual(
            prediction.search(page)[0], prediction.search(system)[0].replace("等待訓練迴歸模型", "資料載入中…"),
        )
        for hidden in (
            "train-button", 'type="file"', "clear-training-files", "training-review", "app.js", "模型訓練", "只在系統",
        ):
            self.assertIn(hidden, system)
            self.assertNotIn(hidden, page)
        self.assertIn("default-src 'none'; script-src 'self'", page)
        self.assertRegex(page, r'href="data/predictions\.json\?v=[0-9a-f]{12}"')
        self.assertNotRegex(page, r'(?:src|href)="(?:/|https?:)')
        self.assertNotRegex(page, r'<script(?![^>]*src=)|\sstyle=|\son\w+=')

    def test_scripts_never_take_each_others_names(self):
        """同一頁的程式共用所有名稱：兩個檔案有同名的函式時，後載入的會悄悄蓋掉先載入的。"""
        for page in ((site_page.FRONTEND / "index.html").read_text(encoding="utf-8"), site_page.public_page()):
            scripts = re.findall(r'<script src="/?static/([^"?]+)', page)
            names = Counter(
                name for script in scripts for name in re.findall(
                    r"^(?:async )?(?:function|const|let|class) (\w+)",
                    (site_page.FRONTEND / script).read_text(encoding="utf-8"), re.MULTILINE,
                )
            )
            self.assertIn("requestPrediction", names)
            self.assertEqual([name for name, count in names.items() if count > 1], [])

    def test_only_listed_files_are_uploaded(self):
        with tempfile.TemporaryDirectory() as directory:
            data, output = Path(directory) / "data", Path(directory) / "output"
            write_small_table(data)
            (data / "不該公開.xlsx").write_bytes(b"{}")
            with patch("backend.site_page.SITE_DATA", data):
                site_page.build_site(output)
            files = {path.relative_to(output).as_posix() for path in output.rglob("*") if path.is_file()}
            page = (output / "index.html").read_text(encoding="utf-8")
        self.assertEqual(files, {
            "index.html", "data/predictions.json", "data/predictions.bin", "data/targets.bin",
            *(f"static/{name}" for name in site_page.STATIC_FILES),
        })
        self.assertLessEqual(set(re.findall(r'(?:src|href)="(static/[^"?]+)', page)), files)

    def test_the_current_table_can_go_online(self):
        site_page.check_table(site_page.SITE_DATA)

    def test_a_broken_table_never_goes_online(self):
        """壞掉的答案表要在收集任何檔案之前就停下來。"""
        impossible = site_page.ANSWER_LIMIT.to_bytes(3, "big")
        damage = {
            "兩個檔案不是同一次算的": lambda data: (data / "predictions.bin").write_bytes(bytes(6)),
            "指定落點的表不是同一次算的": lambda data: (data / "targets.bin").write_bytes(bytes(250)),
            "沒有指紋的舊檔案": lambda data: write_small_table(data, table_sha256=None),
            "指定落點的表沒有指紋": lambda data: write_small_table(data, targets_sha256=None),
            "只剩一半": lambda data: write_small_table(data, GOOD_NUMBERS[:3]),
            "多出內容": lambda data: write_small_table(data, GOOD_NUMBERS + b"\0"),
            "不可能的答案": lambda data: write_small_table(data, GOOD_NUMBERS[:3] + impossible),
            "指定落點少一格": lambda data: write_small_table(data, targets=GOOD_TARGETS[:-10]),
            "指定落點是空的": lambda data: write_small_table(data, targets=b""),
            "指定落點有不可能的答案": lambda data: write_small_table(data, targets=b"\0" + impossible + GOOD_TARGETS[4:]),
            "指定落點有不存在的仰角": lambda data: write_small_table(data, targets=b"\1" + GOOD_TARGETS[1:]),
            "指定落點打得中的組數太多": lambda data: write_small_table(data, targets=GOOD_TARGETS[:-1] + b"\2"),
            "不是答案表": lambda data: write_small_table(data, b"<!doctype html>"),
            "合併衝突留下的記號": lambda data: (data / "predictions.json").write_text("<<<<<<< HEAD", encoding="utf-8"),
            "檔案不見了": lambda data: (data / "predictions.bin").unlink(),
            "指定落點的表不見了": lambda data: (data / "targets.bin").unlink(),
        }
        for reason, spoil in damage.items():
            with self.subTest(reason), tempfile.TemporaryDirectory() as directory:
                data, output = Path(directory) / "data", Path(directory) / "output"
                write_small_table(data)
                site_page.check_table(data)
                spoil(data)
                with patch("backend.site_page.SITE_DATA", data), self.assertRaises((ValueError, OSError)):
                    site_page.build_site(output)
                self.assertFalse(output.exists())

    def test_a_changed_page_stops_instead_of_going_out_half_done(self):
        with tempfile.TemporaryDirectory() as directory, patch("backend.site_page.FRONTEND", Path(directory)):
            (Path(directory) / "index.html").write_text("<body></body>", encoding="utf-8")
            with self.assertRaises(ValueError):
                site_page.public_page()


class APITests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        RUNTIME.mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=RUNTIME)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    async def test_prediction_without_optional_models(self):
        """正式模型沒有有效球機率、落點分布和命中率時，仍能預測落點，其餘欄位留空。"""
        app = create_app(self.root)
        parameters = b'{"angle":1,"position":2,"spin":3,"strength":4}'
        report = {"run_id": "test-run", "winners": {"x": "RFx", "y": "ETy"}}
        async with app.router.lifespan_context(app):
            self.assertEqual(
                await request(app, "POST", "/api/predict", body=parameters), (409, {"error": "請先完成訓練"}),
            )
            app.state.published = PublishedRun(report, {"x": FixedAxis(2.6), "y": FixedAxis(4.0)})
            self.assertEqual(await request(app, "GET", "/api/reports/latest"), (200, report))
            self.assertEqual(await request(app, "POST", "/api/predict", body=parameters), (200, {
                "run_id": "test-run", "x": 2.6, "y": 4.0, "valid_probability": None,
                "cell_probabilities": None, "measured": [], "reliability": None,
            }))

    async def test_other_websites_cannot_start_training(self):
        """其他網站的網頁不能叫系統訓練或清資料；自己的網頁和直接開啟不受影響。"""
        app = create_app(self.root)
        upload = multipart([("壞檔.txt", b"")])
        async with app.router.lifespan_context(app):
            for site in (b"cross-site", b"same-site"):
                self.assertEqual((await request(app, "POST", "/api/training", site=site, **upload))[0], 403)
                self.assertEqual((await request(app, "DELETE", "/api/training/files", site=site))[0], 403)
            self.assertEqual(app.state.job["status"], "idle")
            self.assertEqual((await request(app, "POST", "/api/training", site=b"same-origin", **upload))[0], 400)
            self.assertEqual((await request(app, "GET", "/api/training/status", site=b"cross-site"))[0], 200)

    async def test_only_own_addresses_are_accepted(self):
        """惡意網站把自己的網址指到這台電腦時，連讀取都不行；電腦和手機原本的網址照常使用。"""
        app = create_app(self.root)
        async with app.router.lifespan_context(app):
            for host in (b"127.0.0.1:8000", b"localhost:8001", b"example.tail1234.ts.net"):
                self.assertEqual((await request(app, "GET", "/api/training/status", host=host))[0], 200)
            for host in (b"evil.example:8000", b"127.0.0.1.evil.example", b"ts.net.evil.example", b"evilts.net", b""):
                for method, path in (("GET", "/api/training/status"), ("DELETE", "/api/training/files")):
                    status, _ = await request(app, method, path, host=host, site=b"same-origin")
                    self.assertEqual(status, 400, (host, method))

    async def test_other_websites_cannot_embed_the_system(self):
        """網頁、檔案、API 和錯誤訊息都不能被別的網站嵌進去。"""
        app = create_app(self.root)
        async with app.router.lifespan_context(app):
            for path, expected in (
                ("/", 200), ("/site/", 200), ("/static/app.js", 200), ("/api/training/status", 200), ("/沒有", 404),
            ):
                status, headers, _ = await respond(app, "GET", path)
                self.assertEqual(status, expected, path)
                self.assertEqual(headers[b"x-frame-options"], b"DENY", path)
                self.assertEqual(headers[b"content-security-policy"], b"frame-ancestors 'none'", path)

    async def test_training_refreshes_the_site_table(self):
        """訓練完自動更新答案表；算表失敗時模型照樣上線，只提醒要重算。"""
        rows = [EXCEL_HEADERS] + [("測試", group, 2, 3, 4, "(1,2)", "(2,2)", "未過網") for group in range(1, 8)]
        site_data = self.root / "site"
        app = create_app(self.root, site_data)
        reported = []

        def fake_table(published, directory, progress):
            self.assertEqual((directory, app.state.published.run_id), (site_data, published.run_id))
            for step in range(STEPS):
                progress(step)

        def remember(path, payload):
            if path.name == "training_status.json" and payload.get("total"):
                reported.append((payload["completed"], payload["total"]))
            write_json(path, payload)

        async with app.router.lifespan_context(app):
            with (
                patch("backend.models.TREE_COUNT", 2), patch("backend.app.write_json", side_effect=remember),
                patch("backend.app.build_site_table", side_effect=fake_table),
            ):
                await request(app, "POST", "/api/training", **multipart([("一.xlsx", workbook_bytes(rows))]))
                await app.state.task
            self.assertEqual((app.state.job["status"], app.state.job["message"]), ("completed", "訓練完成"))
            total = reported[0][1]
            self.assertEqual(reported, [(step, total) for step in range(total)])

            with (
                patch("backend.models.TREE_COUNT", 2), self.assertLogs("backend.app", level="ERROR"),
                patch("backend.app.build_site_table", side_effect=OSError("磁碟已滿")),
            ):
                _, job = await request(app, "POST", "/api/training", **multipart([]))
                await app.state.task
            self.assertEqual(app.state.published.run_id, job["run_id"])
            self.assertEqual((app.state.job["status"], app.state.job["message"]), ("completed", SITE_TABLE_ERROR))

        # 算到一半關掉系統：模型已經上線，但要提醒表是舊的。
        write_json(self.root / "artifacts" / "training_status.json", {
            "run_id": job["run_id"], "status": "running", "phase": "site_table", "message": "",
        })
        restarted = create_app(self.root)
        async with restarted.router.lifespan_context(restarted):
            self.assertEqual(restarted.state.job["message"], SITE_TABLE_ERROR)

    async def test_zero_valid_and_too_few_groups_report_counts(self):
        app = create_app(self.root)
        async with app.router.lifespan_context(app):
            for landing, expected, message in [
                ("未過網", (0, 0), "無有效球可訓練"),
                ("(2,3)", (2, 1), "至少需要五組"),
            ]:
                rows = [EXCEL_HEADERS, ("A", 1, 2, 3, 4, landing, landing)]
                files = [("有效設定不足.xlsx", workbook_bytes(rows))]
                self.assertEqual((await request(app, "POST", "/api/training", **multipart(files)))[0], 202)
                await app.state.task
                status, job = await request(app, "GET", "/api/training/status")
                self.assertEqual((status, job["status"]), (200, "failed"))
                self.assertIn(message, job["message"])
                counts = job["counts"]
                self.assertEqual((counts["training_balls"], counts["training_groups"]), expected)
                self.assertEqual((counts["valid_balls"], counts["missing_balls"]), (expected[0], 3))

    async def test_old_report_version_is_not_loaded(self):
        """舊版報表不載入，重新訓練後可正常使用。"""
        artifacts = self.root / "artifacts"
        run_id = str(uuid4())
        bundle = artifacts / run_id
        bundle.mkdir(parents=True)
        write_json(artifacts / "latest_success.json", {"run_id": run_id, "training_files": []})
        write_json(bundle / "report.json", {"run_id": run_id, "report_version": 1})
        app = create_app(self.root)
        with patch("backend.storage.joblib.load") as load, self.assertLogs("backend.app", level="ERROR") as logs:
            async with app.router.lifespan_context(app):
                _, job = await request(app, "GET", "/api/training/status")
                self.assertEqual((job["status"], job["latest_success_run_id"]), ("idle", None))
                self.assertEqual((await request(app, "GET", "/api/reports/latest"))[0], 404)
            load.assert_not_called()
        self.assertIn("請重新訓練", logs.output[0])
        rows = [EXCEL_HEADERS] + [("新資料", angle, 2, 3, 4, "(1,2)") for angle in range(1, 6)]
        app = create_app(self.root)
        with self.assertLogs("backend.app", level="ERROR"):
            async with app.router.lifespan_context(app):
                with patch("backend.models.TREE_COUNT", 2):
                    status, new_job = await request(app, "POST", "/api/training", **multipart([
                        ("重新訓練.xlsx", workbook_bytes(rows)),
                    ]))
                    self.assertEqual(status, 202)
                    await app.state.task
                _, report = await request(app, "GET", "/api/reports/latest")
                self.assertEqual((report["report_version"], report["run_id"]), (9, new_job["run_id"]))
        restarted = create_app(self.root)
        async with restarted.router.lifespan_context(restarted):
            self.assertEqual(await request(restarted, "GET", "/api/reports/latest"), (200, report))

    async def test_retrain_with_saved_files_only(self):
        """程式更新後不必重新上傳：沒附檔案時，直接用已保存的資料重新訓練，已保存清單不變。"""
        rows = [EXCEL_HEADERS] + [("資料", angle, 2, 3, 4, "(1,2)", "(1,3)") for angle in range(1, 7)]
        app = create_app(self.root)
        async with app.router.lifespan_context(app):
            with patch("backend.models.TREE_COUNT", 2):
                _, first = await request(app, "POST", "/api/training", **multipart([("第一批.xlsx", workbook_bytes(rows))]))
                await app.state.task
                status, second = await request(app, "POST", "/api/training", **multipart([]))
                self.assertEqual(status, 202)
                await app.state.task
            _, job = await request(app, "GET", "/api/training/status")
            self.assertEqual((job["status"], job["saved_training_files"]), ("completed", ["第一批.xlsx"]))
            self.assertEqual(job["latest_success_run_id"], second["run_id"])
            self.assertNotEqual(first["run_id"], second["run_id"])
            for file in app.state.training_files:
                file.path(self.root).unlink()
            status, error = await request(app, "POST", "/api/training", **multipart([]))
            self.assertEqual((status, error), (400, {"error": "已保存的訓練檔案都找不到了，請重新上傳。"}))

    async def test_corrected_upload_replaces_the_old_file(self):
        """上傳改正過的同名檔案：舊的那份不再當教材，也不留在清單；檔名和可疑的列只給系統看，不進公開的報表。"""
        rows = [("資料", angle, 2, 3, 4, "(1,2)", "(1,3)") for angle in range(1, 9)]
        app = create_app(self.root)
        async with app.router.lifespan_context(app):
            with patch("backend.models.TREE_COUNT", 2):
                for corrected in ([], [("資料", 8, 2, 3, 4, "(5,5)", "(5,5)", "(5,5)")]):
                    data = workbook_bytes([EXCEL_HEADERS, *rows[:len(rows) - len(corrected)], *corrected])
                    await request(app, "POST", "/api/training", **multipart([("第一批.xlsx", data)]))
                    await app.state.task
            _, job = await request(app, "GET", "/api/training/status")
            self.assertEqual((job["status"], job["saved_training_files"]), ("completed", ["第一批.xlsx"]))
            self.assertEqual(job["counts"]["valid_balls"], 17)
            review = job["review"]
            self.assertEqual(review["replaced"], [{"old": "第一批.xlsx", "new": "第一批.xlsx"}])
            # 相同的參數不到 100 組，不比較新舊。
            self.assertIsNone(review["comparison"])
            self.assertEqual((review["suspects"]["checked"], review["suspects"]["new_only"]), (8, True))
            self.assertIn(9, [row["row"] for row in review["suspects"]["rows"]])
            _, report = await request(app, "GET", "/api/reports/latest")
            self.assertNotIn("review", report)
            self.assertNotIn(".xlsx", json.dumps(report, ensure_ascii=False))
        # 重開系統後，檢查結果還在。
        restarted = create_app(self.root)
        async with restarted.router.lifespan_context(restarted):
            self.assertEqual((await request(restarted, "GET", "/api/training/status"))[1]["review"], review)

    async def test_a_retest_upload_replaces_only_its_rows(self):
        """只上傳重測的那幾列：原本的檔案留著，但測過的列改用重測的結果；之後重新訓練也一樣。"""
        rows = [("資料", angle, 2, 3, 4, "(1,2)", "(1,3)") for angle in range(1, 9)]
        headers = (*EXCEL_HEADERS, "原本的檔案", "原本第幾列")
        blank = (None,) * 5
        retest = [
            ("重測", 8, 2, 3, 4, *("(5,5)",) * 5, "第一批.xlsx", 9), ("重測", 7, 2, 3, 4, *blank, "第一批.xlsx", 8),
        ]
        app = create_app(self.root)
        async with app.router.lifespan_context(app):
            with patch("backend.models.TREE_COUNT", 2):
                for files, expected in (
                    ([("第一批.xlsx", workbook_bytes([EXCEL_HEADERS, *rows]))], (16, {"found": 0, "missing": 0})),
                    ([("重測.xlsx", workbook_bytes([headers, *retest]))], (19, {"found": 1, "missing": 0})),
                    ([], (19, {"found": 0, "missing": 0})),
                ):
                    await request(app, "POST", "/api/training", **multipart(files))
                    await app.state.task
                    _, job = await request(app, "GET", "/api/training/status")
                    self.assertEqual((job["status"], job["counts"]["valid_balls"], job["review"]["retested"]),
                                     ("completed", *expected))
            self.assertEqual(job["saved_training_files"], ["第一批.xlsx", "重測.xlsx"])
            self.assertEqual(app.state.published.measured[8, 2, 3, 4], [(5, 5)] * 5)
            self.assertEqual(app.state.published.measured[7, 2, 3, 4], [(1, 2), (1, 3)])

    async def test_a_worse_model_is_not_switched_to(self):
        """新模型明顯變差時，正式模型、已保存的檔案和答案表都維持原樣；清除資料重新開始就不再比較。"""
        def data(landing):
            return workbook_bytes([EXCEL_HEADERS] + [("資料", angle, 2, 3, 4, landing) for angle in range(1, 7)])

        worse = {
            "balls": 500, "settings": 100, "added": 6, "before": 0.6, "after": 0.5, "margin": 0.02, "verdict": "worse",
        }
        app = create_app(self.root, self.root / "site")
        async with app.router.lifespan_context(app):
            with (
                patch("backend.models.TREE_COUNT", 2), patch("backend.app.build_site_table") as build,
                patch("backend.app.compare_runs", return_value=worse) as compare,
            ):
                _, first = await request(app, "POST", "/api/training", **multipart([("一.xlsx", data("(1,2)"))]))
                await app.state.task
                compare.assert_not_called()
                self.assertEqual(build.call_count, 1)

                _, second = await request(app, "POST", "/api/training", **multipart([("二.xlsx", data("(5,2)"))]))
                await app.state.task
                _, job = await request(app, "GET", "/api/training/status")
                self.assertEqual((job["run_id"], job["status"]), (second["run_id"], "rejected"))
                self.assertIn("沒有換上，這次的檔案也沒有加入", job["message"])
                self.assertEqual((job["review"]["comparison"], job["counts"]["valid_balls"]), (worse, 12))
                self.assertEqual((job["latest_success_run_id"], job["saved_training_files"]), (first["run_id"], ["一.xlsx"]))
                self.assertFalse((self.root / "artifacts" / second["run_id"]).exists())
                self.assertEqual((compare.call_count, build.call_count), (1, 1))

                # 同一份檔案改好後可以再傳一次；沒附檔案的重新訓練也一樣要比較。
                _, _ = await request(app, "POST", "/api/training", **multipart([]))
                await app.state.task
                _, job = await request(app, "GET", "/api/training/status")
                self.assertEqual((job["status"], job["message"]), ("rejected", "新模型比上一版差，所以沒有換上"))

                await request(app, "DELETE", "/api/training/files")
                _, fresh = await request(app, "POST", "/api/training", **multipart([("二.xlsx", data("(5,2)"))]))
                await app.state.task
                _, job = await request(app, "GET", "/api/training/status")
                self.assertEqual((job["status"], job["latest_success_run_id"]), ("completed", fresh["run_id"]))
                self.assertEqual((job["saved_training_files"], job["review"]["comparison"]), (["二.xlsx"], None))
                self.assertEqual(compare.call_count, 2)

    async def test_invalid_regression_metadata_precedes_joblib_loading(self):
        artifacts = self.root / "artifacts"
        run_id = str(uuid4())
        bundle = artifacts / run_id
        bundle.mkdir(parents=True)
        write_json(artifacts / "latest_success.json", {"run_id": run_id})
        write_json(bundle / "report.json", {"run_id": run_id, "task_type": "regression", "report_version": 99})
        app = create_app(self.root)
        with patch("backend.storage.joblib.load") as load, self.assertLogs("backend.app", level="ERROR") as logs:
            async with app.router.lifespan_context(app):
                self.assertEqual((await request(app, "GET", "/api/reports/latest"))[0], 404)
                _, status = await request(app, "GET", "/api/training/status")
                self.assertEqual(status["status"], "idle")
            load.assert_not_called()
        self.assertIn("不支援的報表版本", logs.output[0])

    async def test_upload_train_restart_and_preserve_previous_success(self):
        """驗證多檔訓練、重啟載入與失敗時保留正式成果。"""
        rows = [EXCEL_HEADERS] + [
            ("重複", n, 2, 3, 4, "(1,1)", "(2,2)", "飛出台面", "(1,1)", None)
            for n in range(1, 16)
        ]
        files = [
            (f"第 {batch + 1} 批.xlsx", workbook_bytes([rows[0], *[
                (f"{row[0]}-{batch}", *row[1:]) for row in rows[1:]
            ]]))
            for batch in range(4)
        ]
        input_values = b'{"angle":13.0,"position":2,"spin":3,"strength":4}'
        with tempfile.TemporaryDirectory(dir=RUNTIME) as directory:
            root = Path(directory)
            app = create_app(root)
            async with app.router.lifespan_context(app):
                self.assertEqual(
                    await request(app, "POST", "/api/predict"),
                    (409, {"error": "請先完成訓練"}),
                )
                self.assertEqual(
                    (await request(app, "POST", "/api/training", **multipart([])))[0], 400,
                )
                with patch("backend.models.TREE_COUNT", 4):
                    status, single_task = await request(
                        app, "POST", "/api/training", **multipart(files[:1]),
                    )
                    self.assertEqual(status, 202)
                    await app.state.task
                    status, single_report = await request(app, "GET", "/api/reports/latest")
                    self.assertEqual(
                        (status, single_report["run_id"]), (200, single_task["run_id"]),
                    )
                    self.assertEqual(single_report["data"]["training_balls"], 45)
                    self.assertEqual(single_report["data"]["training_groups"], 15)

                    self.assertEqual(single_task["saved_training_files"], [])
                    self.assertEqual(
                        await request(app, "POST", "/api/training", **multipart([("改名的重複檔.xlsx", files[0][1])])),
                        (409, {"error": "沒有新增的訓練檔案"}),
                    )
                    status, task = await request(app, "POST", "/api/training", **multipart([*files[1:], files[1]]))
                    self.assertEqual(status, 202)
                    self.assertEqual(task["saved_training_files"], [files[0][0]])
                    self.assertEqual((await request(app, "DELETE", "/api/training/files"))[0], 409)
                    self.assertEqual(
                        await request(app, "POST", "/api/training", **multipart(files)),
                        (409, {"error": "已有訓練進行中"}),
                    )
                    await app.state.task
                run_id = task["run_id"]
                status, task = await request(app, "GET", "/api/training/status")
                self.assertEqual((status, task["status"]), (200, "completed"))
                self.assertEqual(task["saved_training_files"], [filename for filename, _ in files])
                status, report = await request(app, "GET", "/api/reports/latest")
                self.assertEqual((status, report["run_id"]), (200, run_id))
                self.assertEqual(report["data"]["training_balls"], 180)
                self.assertEqual(report["data"]["training_groups"], 15)
                self.assertIsInstance(report["data"]["outlier_balls"], int)
                for counts in report["split"]["folds"].values():
                    self.assertLessEqual(counts["fitted_balls"], counts["training_balls"])
                keys = ("total_balls", "valid_balls", "invalid_balls", "missing_balls")
                self.assertEqual([report["data"][key] for key in keys], [300, 180, 60, 60])
                self.assertEqual(report["report_version"], 9)
                seen = report["seen_evaluation"]
                self.assertEqual(seen["balls"], 180)
                self.assertTrue(0 <= seen["same_cell"] <= seen["within_one"] <= 1)
                validity = report["validity"]
                self.assertTrue(validity["available"])
                self.assertEqual((validity["balls"], validity["groups"]), (240, 15))
                self.assertEqual(sum(band["balls"] for band in validity["bands"]), 240)
                self.assertEqual(sum(band["valid_balls"] for band in validity["bands"]), 180)
                self.assertTrue((root / "artifacts" / run_id / "model_valid.joblib").is_file())
                self.assertEqual(set(report["selection"]), {
                    *(f"{name}{axis}" for name in ("ET", "HGB", "GP", "SIM", "ENS") for axis in "xy"),
                    "baseline_x", "baseline_y",
                })
                self.assertEqual(report["evaluation"]["balls"], 180)
                matrix = report["data_summary"]["pearson"]["matrix"]
                for index in (1, 2, 3):
                    self.assertTrue(all(value is None for value in matrix[index]))
                    self.assertTrue(all(row[index] is None for row in matrix))
                self.assertEqual([matrix[i][i] for i in (0, 4, 5)], [1.0, 1.0, 1.0])
                with (root / "artifacts" / run_id / "fold_predictions.csv").open(
                    encoding="utf-8-sig", newline=""
                ) as stream:
                    records = list(csv.DictReader(stream))
                self.assertEqual(len(records), 180)
                self.assertEqual(len({row["ball_id"] for row in records}), 180)
                self.assertTrue(any(float(row["predicted_x"]) % 1 for row in records))
                folds_by_settings = {}
                for row in records:
                    settings = tuple(row[key] for key in ("angle", "position", "spin", "strength"))
                    folds_by_settings.setdefault(settings, set()).add(row["fold"])
                self.assertTrue(all(len(folds) == 1 for folds in folds_by_settings.values()))
                self.assertEqual({row["fold"] for row in records}, set("ABCDE"))
                for row in records:
                    self.assertEqual(row["predicted_x"], row[report["winners"]["x"]])
                    self.assertEqual(row["predicted_y"], row[report["winners"]["y"]])
                    dx = float(row["predicted_x"]) - int(row["actual_x"])
                    dy = float(row["predicted_y"]) - int(row["actual_y"])
                    self.assertAlmostEqual(float(row["dx"]), dx)
                    self.assertAlmostEqual(float(row["dy"]), dy)
                    self.assertAlmostEqual(float(row["distance"]), (dx ** 2 + dy ** 2) ** 0.5)
                for fold in "ABCDE":
                    training = [row for row in records if row["fold"] != fold]
                    validation = [row for row in records if row["fold"] == fold]
                    for axis in "xy":
                        baseline = sum(int(row[f"actual_{axis}"]) for row in training) / len(training)
                        self.assertTrue(all(float(row[f"baseline_{axis}"]) == baseline for row in validation))
                self.assertEqual(
                    (await request(app, "POST", "/api/predict", body=input_values))[1]["run_id"],
                    run_id,
                )
                status, error = await request(
                    app, "POST", "/api/predict",
                    body=input_values.replace(b"13.0", b"13.000000000000001"),
                )
                self.assertEqual((status, error["field"]), (422, "仰角角度"))
                broken = [*files[:2], ("壞檔.xlsx", b"bad data")]
                self.assertEqual(
                    (await request(app, "POST", "/api/training", **multipart(broken)))[0], 202,
                )
                await app.state.task
                status, failed = await request(app, "GET", "/api/training/status")
                self.assertEqual(
                    (status, failed["status"], failed["file"]), (200, "failed", "壞檔.xlsx"),
                )
                self.assertEqual(failed["latest_success_run_id"], run_id)
                self.assertEqual(failed["saved_training_files"], task["saved_training_files"])

                def reject_publication(path, payload):
                    if path.name == "latest_success.json":
                        raise OSError("simulated publication failure")
                    write_json(path, payload)

                with (
                    patch("backend.models.TREE_COUNT", 4),
                    patch("backend.storage.write_json", side_effect=reject_publication),
                    self.assertLogs("backend.app", level="ERROR"),
                ):
                    self.assertEqual(
                        (await request(app, "POST", "/api/training", **multipart([
                            ("發布失敗.xlsx", workbook_bytes(rows)),
                        ])))[0],
                        202,
                    )
                    await app.state.task
                _, failed = await request(app, "GET", "/api/training/status")
                self.assertEqual((failed["status"], failed["phase"]), ("failed", "publishing"))
                self.assertEqual(failed["latest_success_run_id"], run_id)
                self.assertEqual(
                    (await request(app, "POST", "/api/predict", body=input_values))[1]["run_id"],
                    run_id,
                )

            pointer = read_json(root / "artifacts" / "latest_success.json")
            self.assertEqual(pointer["run_id"], run_id)
            self.assertEqual([file["filename"] for file in pointer["training_files"]], task["saved_training_files"])
            restarted = create_app(root)
            async with restarted.router.lifespan_context(restarted):
                self.assertEqual(
                    await request(restarted, "GET", "/api/reports/latest"), (200, report),
                )
                status, result = await request(restarted, "POST", "/api/predict", body=input_values)
                self.assertEqual(
                    (status, set(result), result["run_id"]),
                    (200, {
                        "run_id", "x", "y", "valid_probability", "cell_probabilities", "measured", "reliability",
                    }, run_id),
                )
                self.assertAlmostEqual(sum(map(sum, result["cell_probabilities"])), 1)
                # (13,2,3,4) 在四份檔案各實測一次：每次 (1,1) 兩球、(2,2) 一球。
                self.assertEqual(result["measured"], [{"x": 1, "y": 1, "balls": 8}, {"x": 2, "y": 2, "balls": 4}])
                self.assertEqual(result["reliability"], report["seen_evaluation"])
                status, unseen = await request(
                    restarted, "POST", "/api/predict", body=b'{"angle":20,"position":2,"spin":3,"strength":4}',
                )
                self.assertEqual((status, unseen["measured"]), (200, []))
                self.assertEqual(unseen["reliability"]["balls"], report["evaluation"]["balls"])
                self.assertTrue(0 <= result["valid_probability"] <= 1)
