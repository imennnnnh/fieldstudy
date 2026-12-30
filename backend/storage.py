"""保存與載入：上傳的 Excel、訓練完成的模型和報表，以及下次訓練要沿用的檔案清單。"""

import csv
import json
import shutil
import time
from collections import Counter
from dataclasses import asdict, dataclass, field, replace
from hashlib import file_digest
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from uuid import UUID

import joblib
import sklearn
from sklearn.base import is_classifier, is_regressor
from sklearn.utils.validation import check_is_fitted

from .evaluation import landing_spread
from .excel_loader import PARAMETER_KEYS, ExcelSource, is_valid


# 版本 2：模型內含旋球角度與交互特徵轉換，候選加入梯度提升樹及三模型平均。
# 版本 3：另加有效球機率模型。版本 2 仍可載入，只是沒有有效球機率。
# 版本 4：候選加入 MLP，模型平均改為四者；報表另記已實測參數的命中率。舊版仍可載入。
# 版本 5：已實測參數的命中率改用逐球五折（不再拿訓練球回測，舊算法偏高）。
# 版本 6：加入球路物理模擬特徵與高斯過程，落點模型以此取代 Random Forest 與 MLP，模型平均改為三者。舊版仍可載入。
# 版本 7：有效球機率改為 Extra Trees 和梯度提升樹的平均；落點預測限制在第 1～5 格的範圍內。舊版仍可載入。
# 版本 8：高斯過程會降低離譜測點的影響力。舊版仍可載入。
# 版本 9：球路模擬重寫成 100 個未知數，它算出的落點也直接加入模型平均。舊版仍可載入。
REPORT_VERSION = 9
SUPPORTED_REPORT_VERSIONS = {2, 3, 4, 5, 6, 7, 8, 9}
# 從這一版起，報表的 seen_evaluation 才是沒看過該球的成績；更舊的版本不拿來給使用者看。
HONEST_SEEN_EVALUATION_VERSION = 5
# 每份模型約 20～30MB，只保留最近幾份（含正式模型），避免硬碟越用越滿。
KEEP_RUNS = 3
# 舊檔案有超過一半的列出現在新檔案裡，就是同一份資料改過的版本；兩批不同的測試最多只有兩成的列相同。
SAME_FILE_SHARE = 0.5


@dataclass(frozen=True)
class PublishedRun:
    report: dict
    models: dict
    # 每組四參數實測過的有效落點，單球預測時列出給使用者對照。
    measured: dict = field(default_factory=dict)
    # 落點在 X、Y 軸散開的寬度，由留出球估計，用來計算單球預測的每格機率。
    spreads: tuple | None = None
    # 每組四參數在五折驗證時的預測（沒學過這組參數），下一次訓練完用來比較新舊模型。
    predicted: dict = field(default_factory=dict)

    @property
    def run_id(self):
        return self.report["run_id"]


@dataclass(frozen=True)
class TrainingFile:
    filename: str
    upload_run_id: str
    file_id: int
    sha256: str | None = None

    def __post_init__(self):
        if (str(UUID(self.upload_run_id)) != self.upload_run_id or
                type(self.file_id) is not int or self.file_id < 1 or
                not isinstance(self.filename, str) or not self.filename):
            raise ValueError("已保存的訓練檔案資料不完整。")

    def path(self, data_dir):
        return data_dir / "uploads" / self.upload_run_id / f"{self.file_id}.xlsx"


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def retry_while_busy(action):
    """防毒或搜尋索引剛好在讀同一個檔案時，Windows 會拒絕取代或改名，稍等再試就好。"""
    for wait in (0.05, 0.1, 0.2, 0.4):
        try:
            return action()
        except PermissionError:
            time.sleep(wait)
    return action()


def replace_file(path, content):
    """先寫暫存檔再一次取代，中途失敗時舊檔案仍然完整。暫存檔要放在同一磁碟區才能一次取代。"""
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(content)
            stream.close()
            retry_while_busy(lambda: temporary.replace(path))
        finally:
            temporary.unlink(missing_ok=True)


def write_json(path, payload):
    replace_file(path, json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False).encode())


def save_uploads(data_dir, run_id, files):
    directory = data_dir / "uploads" / run_id
    directory.mkdir(parents=True)
    sources = []
    for number, (filename, stream) in enumerate(files, start=1):
        path = directory / f"{number}.xlsx"
        with path.open("wb") as destination:
            shutil.copyfileobj(stream, destination)
        sources.append(ExcelSource(number, filename, path))
    write_json(directory / "sources.json", [
        {"file_id": source.file_id, "filename": source.filename, "stored_as": source.path.name}
        for source in sources
    ])
    return sources


def file_hash(stream):
    return file_digest(stream, "sha256").hexdigest()


def with_training_files(pointer, files):
    return {**pointer, "training_files": [asdict(file) for file in files]}


def load_training_files(artifacts):
    """讀取下次訓練要沿用的已保存檔案清單。"""
    pointer_path = artifacts / "latest_success.json"
    if not pointer_path.is_file():
        return []
    pointer = read_json(pointer_path)
    return [TrainingFile(**file) for file in pointer.get("training_files", [])]


def clear_training_files(artifacts):
    pointer_path = artifacts / "latest_success.json"
    pointer = read_json(pointer_path) if pointer_path.is_file() else {"run_id": None}
    write_json(pointer_path, with_training_files(pointer, []))


def stage_training_files(data_dir, run_id, saved_files, uploads):
    """按內容去重，僅保存新增的 Excel，並重新編排本批次的來源編號。

    回傳（檔案清單, 本次要讀取的來源, 新增檔案的來源編號）；清單和來源的順序相同。
    """
    files = []
    seen = set()
    for file in saved_files:
        path = file.path(data_dir)
        if not path.is_file():
            continue
        digest = file.sha256
        if digest is None:
            with path.open("rb") as stream:
                digest = file_hash(stream)
        if digest not in seen:
            seen.add(digest)
            files.append(replace(file, sha256=digest))

    new_uploads = []
    digests = []
    for filename, stream in uploads:
        stream.seek(0)
        digest = file_hash(stream)
        if digest not in seen:
            seen.add(digest)
            stream.seek(0)
            new_uploads.append((filename, stream))
            digests.append(digest)

    new_sources = save_uploads(data_dir, run_id, new_uploads) if new_uploads else []
    new_files = [
        TrainingFile(source.filename, run_id, source.file_id, digest)
        for source, digest in zip(new_sources, digests, strict=True)
    ]
    files.extend(new_files)
    sources = [
        ExcelSource(index, file.filename, file.path(data_dir))
        for index, file in enumerate(files, start=1)
    ]
    return files, sources, {source.file_id for source in sources[len(files) - len(new_files):]}


def replaced_files(sources, balls, new_ids):
    """找出這次上傳取代了哪些舊檔案，回傳 {舊檔案的來源編號: 給使用者看的說明}。

    舊的不拿掉，改正前的紀錄就會留在教材裡，和改正後的互相矛盾。
    平常要整列（測試編號、四參數和落點）相同才算同一列，改了檔名也認得出來；檔名相同時只比四參數，落點改了很多也算。
    只有檔名相同不算取代：每一輪的補測檔案可能都叫同一個名字，但測的是不同的參數。
    """
    rows = {}
    for ball in balls:
        rows.setdefault((ball.file_id, ball.sheet, ball.row), [ball.parameters, ball.test_id]).append(
            (ball.serve, ball.landing)
        )
    settings, contents = ({source.file_id: Counter() for source in sources} for _ in range(2))
    for (file_id, *_), row in rows.items():
        settings[file_id][row[0]] += 1
        contents[file_id][tuple(row)] += 1

    replaced = {}
    for old in sources:
        for new in sources:
            if old.file_id in new_ids or new.file_id not in new_ids:
                continue
            same_name = old.filename.casefold() == new.filename.casefold()
            before, after = ((settings if same_name else contents)[source.file_id] for source in (old, new))
            if (before & after).total() > SAME_FILE_SHARE * before.total():
                replaced[old.file_id] = {"old": old.filename, "new": new.filename}
    return replaced


def use_retests(balls, counts, new_ids):
    """重測過的列只用重測的結果，拿掉原本那一列；還沒測的列沒有球，原本的紀錄照舊。

    檔名、列號和四參數都相同才換，原本的檔案重新排過時才不會拿錯列。
    每一列都換，不看重測的結果像不像模型猜的：只換猜得中的，成績會虛高。
    回傳（要用的球, 球數統計, 這次上傳的重測檔換掉幾列、有幾列找不到原本的紀錄）。
    """
    def place(ball):
        return (ball.filename.casefold(), ball.row), ball.parameters

    retested = {(ball.replaces, ball.parameters) for ball in balls if ball.replaces}
    kept = [ball for ball in balls if place(ball) not in retested]
    old_rows = {(ball.file_id, ball.sheet, ball.row) for ball in balls if place(ball) in retested}

    valid = sum(is_valid(ball.landing) for ball in kept)
    total = counts["total_balls"] - 5 * len(old_rows)
    counts = {
        "total_balls": total, "valid_balls": valid, "invalid_balls": len(kept) - valid, "missing_balls": total - len(kept),
    }
    new = {(ball.replaces, ball.parameters) for ball in balls if ball.replaces and ball.file_id in new_ids}
    found = len(new & {place(ball) for ball in balls})
    return kept, counts, {"found": found, "missing": len(new) - found}


def load_predictions(path, expected_balls):
    """讀取逐折驗證紀錄，回傳每組四參數的實測落點、落點在兩軸散開的寬度，以及每組四參數當時的預測。"""
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if "ball_id" not in (reader.fieldnames or []):
            raise ValueError("逐折驗證紀錄不完整。")
        rows = list(reader)
    ball_ids = [row["ball_id"] for row in rows]
    if len(ball_ids) != expected_balls or len(set(ball_ids)) != len(ball_ids) or not all(ball_ids):
        raise ValueError("逐折驗證紀錄的球數或唯一球號不符。")
    measured, predicted = {}, {}
    for row in rows:
        parameters = tuple(int(row[key]) for key in PARAMETER_KEYS)
        measured.setdefault(parameters, []).append((int(row["actual_x"]), int(row["actual_y"])))
        predicted[parameters] = float(row["predicted_x"]), float(row["predicted_y"])
    spreads = tuple(
        landing_spread([float(row[f"predicted_{axis}"]) for row in rows], [int(row[f"actual_{axis}"]) for row in rows])
        for axis in "xy"
    )
    return measured, spreads, predicted


def check_model(model, name, expected_type, type_name):
    if not expected_type(model):
        raise ValueError(f"{name}須為{type_name}。")
    check_is_fitted(model)
    if model.n_features_in_ != len(PARAMETER_KEYS):
        raise ValueError(f"{name}的輸入參數數目不符。")


def load_bundle(directory, run_id):
    """載入一份訓練成果，內容不完整或版本不符時拒絕載入。"""
    report = read_json(directory / "report.json")
    if not isinstance(report, dict):
        raise ValueError("訓練報表須為 JSON 物件。")
    if type(report.get("report_version")) is not int or report["report_version"] not in SUPPORTED_REPORT_VERSIONS:
        raise ValueError(f"不支援的報表版本（{report.get('report_version')}），請重新訓練。")
    if report["run_id"] != run_id or report["scikit_learn_version"] != sklearn.__version__:
        raise ValueError("訓練批次或 scikit-learn 版本不符。")
    landings = load_predictions(directory / "fold_predictions.csv", report["data"]["training_balls"])
    models = {axis: joblib.load(directory / f"model_{axis}.joblib") for axis in "xy"}
    for axis, model in models.items():
        check_model(model, f"{axis.upper()} 軸模型", is_regressor, "迴歸模型")
    if (report.get("validity") or {}).get("available"):
        model = joblib.load(directory / "model_valid.joblib")
        check_model(model, "有效球機率模型", is_classifier, "分類模型")
        if not set(model.classes_) <= {0, 1}:
            raise ValueError("有效球機率模型的類別不符。")
        models["valid"] = model
    return PublishedRun(report, models, *landings)


def publish(artifacts, run_id, models, records, report, training_files):
    with TemporaryDirectory(dir=artifacts, prefix=".staging-") as name:
        staging = Path(name)
        bundle = staging / run_id
        bundle.mkdir()
        for axis, model in models.items():
            joblib.dump(model, bundle / f"model_{axis}.joblib", compress=3)
        with (bundle / "fold_predictions.csv").open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=records[0].keys())
            writer.writeheader()
            writer.writerows(records)
        write_json(bundle / "report.json", {
            **report,
            "report_version": REPORT_VERSION,
            "scikit_learn_version": sklearn.__version__,
        })
        published = load_bundle(bundle, run_id)
        retry_while_busy(lambda: bundle.rename(artifacts / run_id))
    # 同一次原子替換提交模型和訓練清單，重啟時兩者會來自同一批次。
    write_json(artifacts / "latest_success.json", with_training_files({"run_id": run_id}, training_files))
    prune_old_runs(artifacts, run_id)
    return published


def prune_old_runs(artifacts, current_run_id):
    """刪除較舊的模型資料夾；只動以 run_id 命名的資料夾，刪不掉時留到下次再試。"""
    runs = []
    for path in artifacts.iterdir():
        try:
            if path.is_dir() and str(UUID(path.name)) == path.name:
                runs.append(path)
        except ValueError:
            continue
    runs.sort(key=lambda path: (path.name == current_run_id, path.stat().st_mtime), reverse=True)
    for path in runs[KEEP_RUNS:]:
        shutil.rmtree(path, ignore_errors=True)


def load_latest(artifacts):
    pointer = artifacts / "latest_success.json"
    if not pointer.is_file():
        return None
    run_id = read_json(pointer)["run_id"]
    if run_id is None:
        return None
    run_id = str(UUID(run_id))
    return load_bundle(artifacts / run_id, run_id)
