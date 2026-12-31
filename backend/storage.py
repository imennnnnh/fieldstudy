"""
這個檔案做什麼：存檔和讀檔，包含上傳的 Excel、訓練好的模型、成績報表

目錄
  第 1 區  固定的設定
  第 2 區  資料的格式
  第 3 區  讀寫檔案的小工具
  第 4 區  保存上傳的 Excel  ← 從這裡開始看
  第 5 區  改正過的檔案、重測過的球
  第 6 區  保存訓練好的模型
  第 7 區  讀回訓練好的模型

檔案放在哪裡（都在 data 資料夾；每次訓練都有一個不重複的「訓練編號」）
  uploads/訓練編號/1.xlsx                  上傳的 Excel
  artifacts/latest_success.json            現在用哪一次的模型、下次訓練要用哪些 Excel
  artifacts/訓練編號/report.json           成績報表
  artifacts/訓練編號/fold_predictions.csv  每顆球當考卷時的紀錄
  artifacts/訓練編號/model_x.joblib        猜前後位置（X）的模型
  artifacts/訓練編號/model_y.joblib        猜左右位置（Y）的模型
  artifacts/訓練編號/model_valid.joblib    猜是不是有效球的模型
"""

import csv                                                   # 讀寫 CSV 表格
import json                                                  # 讀寫 JSON（用文字記資料的格式）
import shutil                                                # 複製檔案、刪除資料夾
import time                                                  # 等待
from collections import Counter                              # 數每一種東西各有幾個
from dataclasses import asdict, dataclass                    # 定義資料要記哪些東西
from hashlib import file_digest                              # 算檔案的指紋
from pathlib import Path                                     # 檔案的位置
from tempfile import NamedTemporaryFile, TemporaryDirectory  # 暫存檔、暫存資料夾
from uuid import UUID                                        # 訓練編號的格式

import joblib                                                # 把模型存成檔案、再讀回來
import sklearn                                               # 機器學習的工具

from .evaluation import landing_spread
from .excel_loader import ExcelSource, is_valid


# ==================================================
#  第 1 區  固定的設定
# ==================================================

# 報表的版本編號。模型的做法有改就加 1，舊版的模型讀不進來，要重新訓練
REPORT_VERSION = 9

# 模型只保留最近幾份（含正在使用的），每份約 20～30MB，避免硬碟越用越滿
KEEP_RUNS = 3

# 舊檔案有超過一半的列出現在新檔案裡，就當作同一份資料改過的版本
# 兩批不同的測試，最多只有兩成的列相同
SAME_FILE_SHARE = 0.5


# ==================================================
#  第 2 區  資料的格式
# ==================================================

@dataclass(frozen=True)
class PublishedRun:
    """一次訓練的成果，系統用來預測的就是它"""

    report: dict     # 成績報表
    models: dict     # 模型，x 猜前後、y 猜左右、valid 猜是不是有效球
    measured: dict   # 每組參數實測過的有效落點
    spreads: tuple   # 落點在前後、左右各散開多寬
    predicted: dict  # 每組參數當考卷時，模型猜的落點

    @property
    def run_id(self):
        """這次訓練的編號"""
        return self.report["run_id"]


@dataclass(frozen=True)
class TrainingFile:
    """一份已保存的 Excel，下次訓練會繼續用"""

    filename: str       # 原本的檔名
    upload_run_id: str  # 哪一次訓練上傳的
    file_id: int        # 那一次的第幾份
    sha256: str         # 檔案的指紋：內容一樣，指紋就一樣，用來找出重複的檔案

    def path(self, data_dir):
        """
        做什麼：算出這份檔案放在哪裡
        輸入：data 資料夾的位置
        輸出：檔案的位置，例如 data/uploads/訓練編號/1.xlsx
        """
        return data_dir / "uploads" / self.upload_run_id / f"{self.file_id}.xlsx"


# ==================================================
#  第 3 區  讀寫檔案的小工具
# ==================================================

def is_run_id(name):
    """
    做什麼：看一段文字是不是訓練編號
    輸入：文字，例如資料夾的名字
    輸出：是訓練編號就是 True
    """
    try:
        return str(UUID(name)) == name
    except ValueError:
        return False


def read_json(path):
    """
    做什麼：讀一份 JSON 檔
    輸入：檔案的位置
    輸出：裡面的資料
    """
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, payload):
    """
    做什麼：把資料存成一份 JSON 檔
    輸入：
        path     要存在哪裡
        payload  要存的資料
    輸出：沒有
    """
    text = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False)
    replace_file(path, text.encode())


def replace_file(path, content):
    """
    做什麼：把內容存成檔案，原本有舊檔就換掉
    輸入：
        path     要存在哪裡
        content  要存的內容
    輸出：沒有

    先寫到暫存檔，寫完才一次換過去，所以中途失敗時，舊檔案還是好的。
    """
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            # 第 1 步：寫到同一個資料夾裡的暫存檔
            stream.write(content)
            stream.close()

            # 第 2 步：用暫存檔換掉正式的檔案
            move_when_free(temporary, path)
        finally:
            # 第 3 步：不管成功還是失敗，都不留下暫存檔
            temporary.unlink(missing_ok=True)


def move_when_free(source, target):
    """
    做什麼：把檔案或資料夾搬到新的位置
    輸入：
        source  現在的位置
        target  要搬去哪裡
    輸出：沒有

    防毒軟體剛好在讀同一個檔案時，Windows 會拒絕搬移，等一下再試就好。
    """
    # 第 1 步：被拒絕就等一下再試，一次比一次等久一點（單位是秒）
    for seconds in (0.05, 0.1, 0.2, 0.4):
        try:
            source.replace(target)
            return
        except PermissionError:
            time.sleep(seconds)

    # 第 2 步：試最後一次，還是不行就會停下來報錯
    source.replace(target)


# ==================================================
#  第 4 區  保存上傳的 Excel
# ==================================================

def load_training_files(artifacts):
    """
    做什麼：讀出已保存的 Excel 清單，下次訓練會繼續用
    輸入：存放模型的資料夾
    輸出：檔案清單，還沒訓練過就是空的
    """
    path = artifacts / "latest_success.json"
    if not path.is_file():
        return []

    files = []
    for saved in read_json(path).get("training_files", []):
        files.append(TrainingFile(**saved))  # ** 是照著名稱，把資料一個一個填進去
    return files


def clear_training_files(artifacts):
    """
    做什麼：清空已保存的 Excel 清單，下次訓練就重新開始（模型還在，照樣能預測）
    輸入：存放模型的資料夾
    輸出：沒有
    """
    # 第 1 步：還沒訓練過，就沒有東西要清
    path = artifacts / "latest_success.json"
    if not path.is_file():
        return

    # 第 2 步：只清空 Excel 清單，用哪一次的模型不變
    latest = read_json(path)
    latest["training_files"] = []
    write_json(path, latest)


def stage_training_files(data_dir, run_id, saved_files, uploads):
    """
    做什麼：把之前的和新上傳的 Excel 排成一份清單，內容一樣的只留一份
    輸入：
        data_dir     data 資料夾的位置
        run_id       這次訓練的編號
        saved_files  之前保存的檔案
        uploads      新上傳的檔案，每份是（檔名, 內容）
    輸出：
        files    全部的檔案，訓練成功後會存起來
        sources  這次要讀的 Excel，順序和 files 一樣
        new_ids  哪幾份是新上傳的
    """
    # 第 1 步：之前保存的檔案，不見的和內容重複的不要
    files = []
    seen = set()
    for saved in saved_files:
        if saved.path(data_dir).is_file() and saved.sha256 not in seen:
            seen.add(saved.sha256)
            files.append(saved)
    old_total = len(files)

    # 第 2 步：新上傳的檔案，內容和別份一樣的也不要
    new_uploads = []
    new_digests = []
    for filename, stream in uploads:
        stream.seek(0)  # 回到檔案開頭再讀
        digest = file_digest(stream, "sha256").hexdigest()
        if digest not in seen:
            seen.add(digest)
            stream.seek(0)
            new_uploads.append((filename, stream))
            new_digests.append(digest)

    # 第 3 步：把新檔案存進資料夾，加到清單後面
    if new_uploads:
        new_sources = save_uploads(data_dir, run_id, new_uploads)
        for source, digest in zip(new_sources, new_digests):
            files.append(TrainingFile(source.filename, run_id, source.file_id, digest))

    # 第 4 步：從 1 開始重新編號，這次訓練就用這個編號分辨球來自哪份檔案
    sources = []
    new_ids = set()
    for file in files:
        number = len(sources) + 1
        sources.append(ExcelSource(number, file.filename, file.path(data_dir)))
        if number > old_total:
            new_ids.add(number)

    return files, sources, new_ids


def save_uploads(data_dir, run_id, uploads):
    """
    做什麼：把新上傳的 Excel 存進資料夾
    輸入：
        data_dir  data 資料夾的位置
        run_id    這次訓練的編號，也是新資料夾的名字
        uploads   要存的檔案，每份是（檔名, 內容）
    輸出：存好的檔案，有編號、檔名和位置
    """
    directory = data_dir / "uploads" / run_id
    directory.mkdir(parents=True)

    # 第 1 步：照順序存成 1.xlsx、2.xlsx……
    sources = []
    notes = []
    for filename, stream in uploads:
        number = len(sources) + 1
        path = directory / f"{number}.xlsx"
        with path.open("wb") as copy:
            shutil.copyfileobj(stream, copy)

        sources.append(ExcelSource(number, filename, path))
        notes.append({"file_id": number, "filename": filename, "stored_as": path.name})

    # 第 2 步：另外記下每份檔案原本叫什麼名字
    write_json(directory / "sources.json", notes)
    return sources


# ==================================================
#  第 5 區  改正過的檔案、重測過的球
# ==================================================

def replaced_files(sources, balls, new_ids):
    """
    做什麼：看新上傳的檔案，是不是某份舊檔案改正後的版本
    輸入：
        sources  全部的檔案
        balls    全部的球
        new_ids  哪幾份是新上傳的
    輸出：被取代的舊檔案，例如 {1: {"old": "第一批.xlsx", "new": "改正版.xlsx"}}

    舊的不拿掉，改正前的紀錄就會留在教材裡，和改正後的互相矛盾。
    只有檔名相同不算：每次補測的檔案可能都叫同一個名字，但測的是不同的參數。
    """
    # 第 1 步：把球照每一列分好，記下四個參數、測試編號和落點
    rows = {}
    for ball in balls:
        place = (ball.file_id, ball.sheet, ball.row)
        if place not in rows:
            rows[place] = [ball.parameters, ball.test_id]
        rows[place].append((ball.serve, ball.landing))

    # 第 2 步：每份檔案數一數，有哪些參數、哪些內容
    parameters = {}
    contents = {}
    for source in sources:
        parameters[source.file_id] = Counter()
        contents[source.file_id] = Counter()
    for place, row in rows.items():
        file_id = place[0]
        parameters[file_id][row[0]] += 1
        contents[file_id][tuple(row)] += 1

    # 第 3 步：拿每份舊檔案和每份新檔案比，看有多少列相同
    replaced = {}
    for old in sources:
        for new in sources:
            if old.file_id in new_ids or new.file_id not in new_ids:
                continue

            # 檔名相同就只比參數，落點改了很多也認得；檔名不同要整列都相同才算
            if old.filename.casefold() == new.filename.casefold():
                before = parameters[old.file_id]
                after = parameters[new.file_id]
            else:
                before = contents[old.file_id]
                after = contents[new.file_id]

            same = before & after
            if same.total() > SAME_FILE_SHARE * before.total():
                replaced[old.file_id] = {"old": old.filename, "new": new.filename}

    return replaced


def use_retests(balls, counts, new_ids):
    """
    做什麼：重測過的列只用重測的結果，拿掉原本那一列
    輸入：
        balls    全部的球
        counts   球數統計
        new_ids  哪幾份檔案是新上傳的
    輸出：要用的球、重新數過的統計，和這次的重測檔換掉幾列、有幾列找不到

    檔名、列號和四個參數都相同才換，原本的檔案重新排過時，才不會拿錯列。
    每一列都換，不看重測的結果像不像模型猜的：只換猜得中的，成績會虛高。
    """
    # 第 1 步：整理出要換掉哪些列，這次新上傳的另外記一份
    targets = set()
    new_targets = set()
    for ball in balls:
        if ball.replaces is None:
            continue

        target = (ball.replaces, ball.parameters)
        targets.add(target)
        if ball.file_id in new_ids:
            new_targets.add(target)

    # 第 2 步：要換掉的列拿掉，其他的球留著
    kept = []
    found = set()
    old_rows = set()
    for ball in balls:
        place = ((ball.filename.casefold(), ball.row), ball.parameters)
        if place in targets:
            found.add(place)
            old_rows.add((ball.file_id, ball.sheet, ball.row))
        else:
            kept.append(ball)

    # 第 3 步：重新數球，每拿掉一列就少五顆
    total = counts["total_balls"] - 5 * len(old_rows)
    valid = 0
    for ball in kept:
        if is_valid(ball.landing):
            valid += 1
    new_counts = {
        "total_balls": total,
        "valid_balls": valid,
        "invalid_balls": len(kept) - valid,
        "missing_balls": total - len(kept),
    }

    # 第 4 步：算這次的重測檔，換掉幾列、有幾列找不到原本的紀錄
    found_rows = len(new_targets & found)
    missing_rows = len(new_targets) - found_rows
    return kept, new_counts, {"found": found_rows, "missing": missing_rows}


# ==================================================
#  第 6 區  保存訓練好的模型
# ==================================================

def publish(artifacts, run_id, models, records, report, training_files):
    """
    做什麼：保存這次訓練的成果，之後就用它來預測
    輸入：
        artifacts       存放模型的資料夾
        run_id          這次訓練的編號
        models          訓練好的模型
        records         每顆球當考卷時的紀錄
        report          成績報表
        training_files  這次用到的 Excel，下次訓練會繼續用
    輸出：這次的成果，是從存好的檔案讀回來的，確定重開系統後也讀得到
    """
    # 先放在暫存資料夾，全部都沒問題才搬到正式的位置，中途失敗就不會留下壞掉的模型
    with TemporaryDirectory(dir=artifacts, prefix=".staging-") as name:
        bundle = Path(name) / run_id
        bundle.mkdir()

        # 第 1 步：存模型（compress 是壓縮，數字越大檔案越小、存得越慢）
        for axis, model in models.items():
            joblib.dump(model, bundle / f"model_{axis}.joblib", compress=3)

        # 第 2 步：存每顆球的紀錄，用 Excel 也打得開
        path = bundle / "fold_predictions.csv"
        with path.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=records[0].keys())
            writer.writeheader()
            writer.writerows(records)

        # 第 3 步：存報表，順便記下版本，之後讀的時候用來確認讀不讀得懂
        full_report = dict(report)
        full_report["report_version"] = REPORT_VERSION
        full_report["scikit_learn_version"] = sklearn.__version__
        write_json(bundle / "report.json", full_report)

        # 第 4 步：馬上讀一次，確認存好的檔案沒有問題，再搬到正式的位置
        published = load_bundle(bundle)
        move_when_free(bundle, artifacts / run_id)

    # 第 5 步：記下現在用這一次的模型。模型和 Excel 清單寫在同一個檔案，才不會對不上
    files = []
    for file in training_files:
        files.append(asdict(file))
    write_json(artifacts / "latest_success.json", {"run_id": run_id, "training_files": files})

    # 第 6 步：刪掉太舊的模型
    prune_old_runs(artifacts, run_id)
    return published


def prune_old_runs(artifacts, current_run_id):
    """
    做什麼：刪掉太舊的模型，避免硬碟越用越滿
    輸入：
        artifacts       存放模型的資料夾
        current_run_id  正在使用的是哪一次，這一份不會刪
    輸出：沒有；刪不掉的，下次再試
    """
    # 第 1 步：找出其他次的模型，資料夾的名字是訓練編號才算
    old_runs = []
    for path in artifacts.iterdir():
        if path.is_dir() and is_run_id(path.name) and path.name != current_run_id:
            old_runs.append((path.stat().st_mtime, path))

    # 第 2 步：由新到舊排好，留下最近幾份（正在使用的也算一份），其他的刪掉
    old_runs.sort(reverse=True)
    for _saved_time, path in old_runs[KEEP_RUNS - 1:]:
        shutil.rmtree(path, ignore_errors=True)


# ==================================================
#  第 7 區  讀回訓練好的模型
# ==================================================

def load_latest(artifacts):
    """
    做什麼：讀出現在要用的模型，系統一啟動就會做
    輸入：存放模型的資料夾
    輸出：那一次訓練的成果，還沒訓練過就是 None
    """
    path = artifacts / "latest_success.json"
    if not path.is_file():
        return None
    return load_bundle(artifacts / read_json(path)["run_id"])


def load_bundle(directory):
    """
    做什麼：讀出一次訓練的成果
    輸入：放在哪個資料夾
    輸出：那一次訓練的成果
    """
    # 第 1 步：讀報表。程式或機器學習工具的版本和訓練時不同，模型就不能用，要重新訓練
    report = read_json(directory / "report.json")
    if report["report_version"] != REPORT_VERSION:
        raise ValueError("模型是舊版的程式訓練的，請重新訓練。")
    if report["scikit_learn_version"] != sklearn.__version__:
        raise ValueError("scikit-learn 的版本和訓練時不同，請重新訓練。")

    # 第 2 步：讀每顆球當考卷時的紀錄
    measured, spreads, predicted = load_predictions(directory / "fold_predictions.csv")

    # 第 3 步：讀模型。全部都是有效球時，不會有 valid 那一個
    names = ["x", "y"]
    if report["validity"]["available"]:
        names.append("valid")
    models = {}
    for name in names:
        models[name] = joblib.load(directory / f"model_{name}.joblib")

    return PublishedRun(report, models, measured, spreads, predicted)


def load_predictions(path):
    """
    做什麼：讀每顆球當考卷時的紀錄，照參數整理好
    輸入：紀錄放在哪裡
    輸出：
        measured   每組參數實測過的落點
        spreads    落點在前後、左右各散開多寬
        predicted  每組參數當考卷時，模型猜的落點
    """
    # 第 1 步：把整份表格讀進來
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))

    # 第 2 步：同一組參數的球放在一起
    measured = {}
    predicted = {}
    for row in rows:
        parameters = (
            int(row["angle"]), int(row["position"]), int(row["spin"]), int(row["strength"]),
        )
        if parameters not in measured:
            measured[parameters] = []
        measured[parameters].append((int(row["actual_x"]), int(row["actual_y"])))
        predicted[parameters] = (float(row["predicted_x"]), float(row["predicted_y"]))

    # 第 3 步：估計落點在前後、左右各散開多寬
    spreads = []
    for axis in ("x", "y"):
        guesses = []
        cells = []
        for row in rows:
            guesses.append(float(row[f"predicted_{axis}"]))
            cells.append(int(row[f"actual_{axis}"]))
        spreads.append(landing_spread(guesses, cells))

    return measured, tuple(spreads), predicted
