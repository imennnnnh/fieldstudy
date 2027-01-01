"""
這個檔案做什麼：網頁和後端之間的窗口。網頁送來的請求先到這裡，再交給別的檔案去做

目錄
  第 1 區  固定的設定
  第 2 區  訓練狀態（網頁上顯示的進度）
  第 3 區  啟動系統，哪個網址找哪個函式  ← 從這裡開始看
  第 4 區  擋下不該收的請求
  第 5 區  送出網頁
  第 6 區  上傳 Excel，開始訓練
  第 7 區  成績和預測

看到 async 和 await 時
  系統要一邊訓練、一邊回答網頁，所以不能停在同一件事上。
  await 是「等這件事做完，等的時候先去忙別的」；有用到它的函式，前面要寫 async。
  run_in_threadpool 是把花時間的事交給背景去做，網頁才不會卡住。
"""

import asyncio                                                            # 同時做很多件事
import json                                                               # 讀網頁送來的資料
import logging                                                            # 把錯誤寫在終端機
from collections import Counter                                           # 數每一種各有幾個
from contextlib import asynccontextmanager                                # 規定啟動和關閉要做的事
from decimal import Decimal                                               # 準確的小數
from pathlib import Path, PureWindowsPath                                 # 檔案的位置
from uuid import uuid4                                                    # 產生不重複的編號

from starlette.applications import Starlette                              # 網頁伺服器
from starlette.concurrency import run_in_threadpool                       # 交給背景去做
from starlette.datastructures import Headers, MutableHeaders, UploadFile  # 標頭、上傳的檔案
from starlette.exceptions import HTTPException                            # 要回給網頁的錯誤
from starlette.middleware import Middleware                               # 每個請求都要過的關卡
from starlette.middleware.trustedhost import TrustedHostMiddleware        # 檢查網址的關卡
from starlette.responses import FileResponse, HTMLResponse, JSONResponse  # 回覆的格式
from starlette.routing import Mount, Route                                # 網址對應到哪裡
from starlette.staticfiles import StaticFiles                             # 直接送出整個資料夾

from .evaluation import cell_probabilities, compare_runs, hit_rates, suspicious_rows
from .excel_loader import PARAMETERS, DataError, parse_integer, read_excel
from .models import predict_axis, valid_probability
from .site_page import FRONTEND, ROOT, SITE_DATA, public_page
from .site_table import STEPS, build_site_table
from .storage import (
    clear_training_files, load_latest, load_training_files, publish, read_json,
    replaced_files, stage_training_files, use_retests, write_json,
)
from .training import TrainingError, train


# ==================================================
#  第 1 區  固定的設定
# ==================================================

# 用來把錯誤寫在終端機
LOGGER = logging.getLogger(__name__)

# 給使用者看的訊息
SITE_TABLE_ERROR = "訓練完成，但答案表沒有更新。請再按一次「用已保存的檔案重新訓練」。"
TRAINING_FILES_ERROR = "無法載入已保存的訓練檔案，請查看後端終端機訊息。"
WORSE_MODEL = "新模型比上一版差，所以沒有換上"

# 告訴瀏覽器不要留著舊資料，每次都重新問
NO_STORE = {"Cache-Control": "no-store"}

# 只接受用這些網址連進來，也就是這台電腦自己
# 惡意網站可以把自己的網址指到這台電腦，假裝是系統的網頁；但網址還是它自己的，所以會被擋下
ALLOWED_HOSTS = ("127.0.0.1", "localhost")

# 回覆網頁時附的數字，是所有網頁共用的規定：
#   202 收到了，還在做    400 送來的內容不對    403 不准做     404 找不到
#   409 現在不能做        422 參數填錯          500 系統出錯   503 暫時不能用


# ==================================================
#  第 2 區  訓練狀態（網頁上顯示的進度）
#
#  state 是整個系統共用的記憶，裡面有：
#    data_dir        data 資料夾的位置
#    artifacts       存放模型的資料夾
#    site_data       存放答案表的資料夾
#    published       正在使用的模型，還沒訓練過是 None
#    training_files  已保存的 Excel 清單，讀不出來是 None
#    job             訓練狀態
#    task            正在背景進行的訓練
#
#  它只記在一個程式裡，所以啟動指令的 --workers 1 不要改，不然訓練進度會對不上
# ==================================================

# 訓練狀態有六種：
#   idle 還沒開始      uploading 接收檔案中    running 訓練中
#   completed 完成     failed 失敗             rejected 新模型變差，沒有換上
# 其中這兩種代表正在忙，不能再開始另一次訓練
ACTIVE_STATUSES = ("uploading", "running")


def update_job(state, status, phase, message, details=None):
    """
    做什麼：更新訓練狀態
    輸入：
        state    系統共用的記憶
        status   狀態，例如 "running"
        phase    做到哪個階段，例如 "reading"
        message  給使用者看的話
        details  其他要一起記的，例如做到第幾步；沒有就不用給
    輸出：沒有，直接記在 state.job
    """
    # 第 1 步：寫好新的狀態
    job = {
        "run_id": state.job["run_id"],
        "status": status,
        "phase": phase,
        "message": message,
    }
    if details is not None:
        job.update(details)

    # 第 2 步：球數統計和檢查結果，要一路留到下一次訓練
    for name in ("counts", "review"):
        if name in state.job and name not in job:
            job[name] = state.job[name]

    # 第 3 步：換上新的狀態，並存成檔案
    state.job = job
    persist_job(state)


def persist_job(state):
    """
    做什麼：把訓練狀態存成檔案，重開系統後還看得到
    輸入：系統共用的記憶
    輸出：沒有；存不起來也不影響訓練
    """
    try:
        write_json(state.artifacts / "training_status.json", state.job)
    except OSError:
        LOGGER.exception("訓練狀態存不起來")


def job_payload(state):
    """
    做什麼：整理出網頁要的訓練狀態
    輸入：系統共用的記憶
    輸出：訓練狀態，加上正在用哪一次的模型、已保存哪些 Excel
    """
    # 第 1 步：已保存的 Excel，分成還在的和不見的
    saved = []
    missing = []
    if state.training_files is not None:
        for file in state.training_files:
            if file.path(state.data_dir).is_file():
                saved.append(file.filename)
            else:
                missing.append(file.filename)

    # 第 2 步：全部放在一起
    payload = dict(state.job)
    payload["latest_success_run_id"] = None
    if state.published is not None:
        payload["latest_success_run_id"] = state.published.run_id

    payload["saved_training_files"] = saved
    payload["missing_training_files"] = missing

    payload["training_files_error"] = ""
    if state.training_files is None:
        payload["training_files_error"] = TRAINING_FILES_ERROR

    return payload


# ==================================================
#  第 3 區  啟動系統，哪個網址找哪個函式
# ==================================================

def create_app(data_dir=ROOT / "data", site_data=None):
    """
    做什麼：把整個系統組起來
    輸入：
        data_dir   存資料的資料夾
        site_data  存放答案表的資料夾；有給的話，訓練完會重算公開網站的答案表
    輸出：組好的系統
    """
    # 第 1 步：規定啟動和關閉時要做的事，yield 上面是啟動時，下面是關閉時
    @asynccontextmanager
    async def lifespan(application):
        state = application.state
        await start_up(state, Path(data_dir), site_data)
        try:
            yield
        finally:
            # 還在訓練的話，等它做完再關
            if state.task is not None:
                await state.task

    # 第 2 步：哪個網址找哪個函式
    routes = [
        Route("/", homepage),
        Route("/api/training", start_training, methods=["POST"]),
        Route("/api/training/status", training_status),
        Route("/api/training/files", reset_training_files, methods=["DELETE"]),
        Route("/api/reports/latest", latest_report),
        Route("/api/predict", predict_landing, methods=["POST"]),
        Mount("/static", app=StaticFiles(directory=FRONTEND), name="static"),

        # 公開網站的預覽，內容和放上 GitHub Pages 的一樣
        Route("/site/", site_preview),
        Mount("/site/static", app=StaticFiles(directory=FRONTEND)),
        Mount("/site/data", app=StaticFiles(directory=SITE_DATA, check_dir=False)),
    ]

    # 第 3 步：每個請求都要先過這三關（在第 4 區）
    checks = [
        Middleware(TrustedHostMiddleware, allowed_hosts=ALLOWED_HOSTS, www_redirect=False),
        Middleware(SameSiteWrites),
        Middleware(NoFraming),
    ]

    # 第 4 步：組起來
    return Starlette(
        routes=routes,
        lifespan=lifespan,
        middleware=checks,
        exception_handlers={HTTPException: http_error},
    )


async def start_up(state, data_dir, site_data):
    """
    做什麼：系統啟動時，把上次存好的東西讀進來
    輸入：
        state      系統共用的記憶
        data_dir   存資料的資料夾
        site_data  存放答案表的資料夾
    輸出：沒有，直接記在 state
    """
    # 第 1 步：記下各個資料夾的位置
    state.data_dir = data_dir
    state.artifacts = data_dir / "artifacts"
    state.artifacts.mkdir(parents=True, exist_ok=True)
    state.site_data = site_data
    state.task = None

    # 第 2 步：讀正式使用的模型。讀不出來系統也要能開，使用者才能重新訓練
    state.published = None
    try:
        state.published = await run_in_threadpool(load_latest, state.artifacts)
    except Exception:
        LOGGER.exception("讀不出正式使用的模型和報表")

    # 第 3 步：讀已保存的 Excel 清單
    state.training_files = None
    try:
        state.training_files = await run_in_threadpool(load_training_files, state.artifacts)
    except (OSError, ValueError, TypeError, KeyError):
        LOGGER.exception("讀不出已保存的 Excel 清單")

    # 第 4 步：讀上次的訓練狀態，再看是不是訓練到一半就被關掉
    state.job = load_job(state.artifacts / "training_status.json")
    if state.job["status"] in ACTIVE_STATUSES:
        close_interrupted_job(state)


def load_job(path):
    """
    做什麼：讀出上次的訓練狀態
    輸入：狀態檔放在哪裡
    輸出：上次的狀態；沒有或讀不出來，就當作還沒開始
    """
    not_started = {"run_id": None, "status": "idle", "phase": None, "message": ""}
    if not path.is_file():
        return not_started

    try:
        return read_json(path)
    except (OSError, ValueError):
        LOGGER.exception("讀不出上次的訓練狀態")
        return not_started


def close_interrupted_job(state):
    """
    做什麼：上次訓練到一半就關掉系統時，把狀態改成正確的
    輸入：系統共用的記憶
    輸出：沒有，直接更新 state.job
    """
    run_id = state.job["run_id"]
    phase = state.job["phase"]

    # 情況 1：那次的模型沒有存好，要重新訓練
    if state.published is None or state.published.run_id != run_id:
        update_job(state, "failed", phase, "訓練因服務重啟而中斷，請重新上傳並啟動。")

    # 情況 2：模型存好了，但答案表算到一半
    elif phase == "site_table":
        update_job(state, "completed", "completed", SITE_TABLE_ERROR)

    # 情況 3：全部都做完了
    else:
        update_job(state, "completed", "completed", "訓練完成")


# ==================================================
#  第 4 區  擋下不該收的請求
#
#  這兩個類別是關卡：請求先進到 __call__，沒問題才交給後面的 application
# ==================================================

class SameSiteWrites:
    """
    做什麼：擋下從其他網站送來、會改變系統的請求
    為什麼：不擋的話，逛到惡意網頁時，對方可以叫這台電腦上的系統開始訓練

    瀏覽器會用 Sec-Fetch-Site 寫明請求是從哪裡送出的，網頁自己改不了。
    """

    def __init__(self, application):
        self.application = application

    async def __call__(self, scope, receive, send):
        # 第 1 步：只看資料的請求（GET、HEAD）不會改變系統，不用檢查
        if scope["type"] == "http" and scope["method"] not in ("GET", "HEAD"):

            # 第 2 步：不是系統自己的網頁送出的，就不收
            origin = Headers(scope=scope).get("sec-fetch-site", "same-origin")
            if origin not in ("same-origin", "none"):
                answer = {"error": "不接受其他網站送來的請求。"}
                response = JSONResponse(answer, status_code=403)
                await response(scope, receive, send)
                return

        # 第 3 步：沒問題，交給後面處理
        await self.application(scope, receive, send)


class NoFraming:
    """
    做什麼：不讓其他網站把系統的網頁嵌進去
    為什麼：不擋的話，對方可以把系統藏在假按鈕底下，騙人按到「清除已上傳資料」

    這種點擊是從系統自己的網頁送出的，上面的 SameSiteWrites 分不出來。
    """

    def __init__(self, application):
        self.application = application

    async def __call__(self, scope, receive, send):
        # 送出回覆之前，先加上「不准嵌進別的網頁」的標示
        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["X-Frame-Options"] = "DENY"
                headers["Content-Security-Policy"] = "frame-ancestors 'none'"
            await send(message)

        await self.application(scope, receive, send_with_headers)


async def http_error(_request, error):
    """
    做什麼：把錯誤變成網頁看得懂的格式
    輸入：錯誤，裡面有代碼和訊息
    輸出：給網頁的回覆，例如 {"error": "請先完成訓練"}
    """
    answer = {"error": error.detail}
    return JSONResponse(answer, status_code=error.status_code, headers=error.headers)


# ==================================================
#  第 5 區  送出網頁
# ==================================================

async def homepage(_request):
    """
    做什麼：送出系統的網頁
    輸入：網頁送來的請求（這裡用不到）
    輸出：frontend 資料夾裡的 index.html
    """
    # no-cache 是叫瀏覽器每次都先問有沒有新版，前端更新後才不會看到舊的
    return FileResponse(FRONTEND / "index.html", headers={"Cache-Control": "no-cache"})


async def site_preview(_request):
    """
    做什麼：送出公開網站的網頁，給使用者先預覽
    輸入：網頁送來的請求（這裡用不到）
    輸出：公開網站的首頁
    """
    return HTMLResponse(public_page(), headers={"Cache-Control": "no-cache"})


# ==================================================
#  第 6 區  上傳 Excel，開始訓練
#
#  照順序往下讀：
#  按下按鈕 start_training → 收檔案 receive_files
#  → 背景訓練 train_in_background → 訓練的每一步 run_training
# ==================================================

async def start_training(request):
    """
    做什麼：收下上傳的 Excel，開始訓練；沒有附檔案時，就用已保存的重新訓練
    輸入：網頁送來的請求，裡面有 Excel
    輸出：訓練狀態。訓練在背景進行，網頁之後會自己來問進度
    """
    state = request.app.state

    # 第 1 步：確認現在可以訓練
    if state.job["status"] in ACTIVE_STATUSES:
        raise HTTPException(409, "已有訓練進行中")
    if state.training_files is None:
        raise HTTPException(503, TRAINING_FILES_ERROR)

    # 第 2 步：給這次訓練一個新的編號，狀態改成「接收檔案中」
    run_id = str(uuid4())
    previous_job = state.job
    state.job = {"run_id": run_id}
    update_job(state, "uploading", "uploading", "接收訓練用 Excel")

    # 第 3 步：收下檔案。出錯的話，先把狀態改成失敗，再告訴網頁
    try:
        uploads, training_files, sources, new_ids = await receive_files(request, run_id)
    except HTTPException as error:
        update_job(state, "failed", "uploading", error.detail)
        raise
    except asyncio.CancelledError:
        update_job(state, "failed", "uploading", "上傳已中斷。")
        raise
    except Exception as error:
        LOGGER.exception("收不到上傳的 Excel")
        message = "上傳失敗，請檢查檔案及資料資料夾是否可寫入。"
        update_job(state, "failed", "uploading", message)
        raise HTTPException(500, message) from error

    # 第 4 步：上傳的檔案以前都傳過了，就不用訓練，狀態改回原本的
    if uploads and not new_ids:
        state.job = previous_job
        persist_job(state)
        raise HTTPException(409, "沒有新增的訓練檔案")

    # 第 5 步：在背景開始訓練，馬上回覆網頁
    update_job(state, "running", "reading", "準備讀取 Excel")
    work = train_in_background(state, run_id, sources, training_files, new_ids)
    state.task = asyncio.create_task(work)
    return JSONResponse(job_payload(state), status_code=202)


async def receive_files(request, run_id):
    """
    做什麼：收下網頁送來的 Excel，和之前保存的排成一份清單
    輸入：
        request  網頁送來的請求
        run_id   這次訓練的編號
    輸出：
        uploads         網頁送來的檔案
        training_files  全部的檔案，訓練成功後會存起來
        sources         這次要讀的 Excel，順序和 training_files 一樣
        new_ids         哪幾份是新上傳的
    """
    state = request.app.state
    async with request.form(max_files=float("inf"), max_fields=0) as form:
        # 第 1 步：檢查檔案。沒附檔案也沒有保存過的，excel_uploads 會提醒要上傳
        files = form.getlist("files")
        uploads = []
        if files or not state.training_files:
            uploads = excel_uploads(files)

        # 第 2 步：存起來，內容重複的只留一份
        training_files, sources, new_ids = await run_in_threadpool(
            stage_training_files, state.data_dir, run_id, state.training_files, uploads,
        )

    # 第 3 步：一份能讀的都沒有，就停下來提醒
    if not sources:
        raise HTTPException(400, "已保存的訓練檔案都找不到了，請重新上傳。")
    return uploads, training_files, sources, new_ids


def excel_uploads(files):
    """
    做什麼：檢查上傳的都是 .xlsx 檔
    輸入：網頁送來的檔案
    輸出：每份檔案的（檔名, 內容）
    """
    # 第 1 步：至少要有一份，而且都要是檔案
    if not files:
        raise HTTPException(400, "請至少上傳一份訓練用 .xlsx 檔案。")
    for file in files:
        if type(file) is not UploadFile or not file.filename:
            raise HTTPException(400, "請至少上傳一份訓練用 .xlsx 檔案。")

    # 第 2 步：只留檔名，不要前面的資料夾；不是 .xlsx 就停下來提醒
    uploads = []
    for file in files:
        filename = PureWindowsPath(file.filename).name
        if Path(filename).suffix.lower() != ".xlsx":
            raise HTTPException(400, f"「{filename}」須為 .xlsx 檔案。")
        uploads.append((filename, file.file))
    return uploads


class Progress:
    """
    做什麼：把訓練的進度送到網頁上

    訓練在背景進行，不能直接改訓練狀態，所以要請主程式（loop）代為更新。
    """

    def __init__(self, state):
        self.state = state
        self.loop = asyncio.get_running_loop()
        self.training_steps = 0  # 訓練一共幾步，訓練開始後才知道
        self.table_steps = 0     # 算答案表一共幾步，不用算就是 0
        if state.site_data:
            self.table_steps = STEPS

    def report(self, phase, message, **details):
        """
        做什麼：回報做到哪裡
        輸入：
            phase    做到哪個階段
            message  給使用者看的話
            details  其他要一起記的，例如 completed 做完幾步、total 一共幾步
        輸出：沒有
        """
        # 訓練和算答案表共用一條進度條，所以總步數要把兩邊加起來
        if "total" in details:
            self.training_steps = details["total"]
            details["total"] += self.table_steps
        self.loop.call_soon_threadsafe(update_job, self.state, "running", phase, message, details)

    def report_table(self, completed):
        """
        做什麼：回報答案表算到哪裡
        輸入：答案表做完幾步
        輸出：沒有
        """
        self.report(
            "site_table", "計算每一種參數組合的答案",
            completed=self.training_steps + completed,
            total=self.training_steps,
        )


async def train_in_background(state, run_id, sources, training_files, new_ids):
    """
    做什麼：在背景訓練模型，做完就換上新模型
    輸入：
        state           系統共用的記憶
        run_id          這次訓練的編號
        sources         要讀的 Excel
        training_files  全部的檔案，順序和 sources 一樣
        new_ids         哪幾份是新上傳的
    輸出：沒有，結果記在 state
    """
    progress = Progress(state)

    # 第 1 步：訓練。出錯就把狀態改成失敗，使用者可以再試一次
    try:
        published, files = await run_in_threadpool(
            run_training, state, run_id, sources, training_files, new_ids, progress.report,
        )
    except (DataError, TrainingError) as error:
        # Excel 填錯，或資料不夠訓練：直接把原因給使用者看
        update_job(state, "failed", state.job["phase"], str(error))
        return
    except Exception:
        # 沒料到的問題：詳細的內容寫在終端機
        LOGGER.exception("訓練失敗，訓練編號 %s", run_id)
        phase = state.job["phase"]
        if phase == "publishing":
            message = "成果保存失敗，請檢查資料資料夾是否可寫入及剩餘空間。"
        else:
            message = "訓練失敗，請查看後端終端機訊息。"
        update_job(state, "failed", phase, message)
        return

    # 第 2 步：新模型比上一版差，就不換
    if published is None:
        message = WORSE_MODEL
        if new_ids:
            message += "，這次的檔案也沒有加入"
        update_job(state, "rejected", "rejected", message)
        return

    # 第 3 步：換上新模型，等一下算答案表的時候，就能先用它預測
    state.published = published
    state.training_files = files

    # 第 4 步：重算公開網站的答案表。算不出來也不影響新模型，只提醒要重算
    message = "訓練完成"
    if state.site_data:
        try:
            await run_in_threadpool(
                build_site_table, published, state.site_data, progress.report_table,
            )
        except Exception:
            LOGGER.exception("答案表算不出來，訓練編號 %s", run_id)
            message = SITE_TABLE_ERROR
    update_job(state, "completed", "completed", message, {"counts": published.report["data"]})


def run_training(state, run_id, sources, training_files, new_ids, progress):
    """
    做什麼：從讀 Excel 到保存模型，照順序做完整個訓練
    輸入：
        state           系統共用的記憶
        run_id          這次訓練的編號
        sources         要讀的 Excel
        training_files  全部的檔案，順序和 sources 一樣
        new_ids         哪幾份是新上傳的
        progress        回報進度用的函式
    輸出：新的模型、下次訓練要用的檔案；新模型變差時，模型是 None
    """
    # 第 1 步：讀全部的 Excel
    balls, counts = read_excel(sources, progress)

    # 第 2 步：舊檔案有改正後的版本，就拿掉舊的，重讀一次
    replaced = replaced_files(sources, balls, new_ids)
    kept_sources = []
    kept_files = []
    for source, file in zip(sources, training_files):
        if source.file_id not in replaced:
            kept_sources.append(source)
            kept_files.append(file)
    if replaced:
        balls, counts = read_excel(kept_sources, progress)

    # 第 3 步：重測過的列，只用重測的結果
    balls, counts, retested = use_retests(balls, counts, new_ids)
    progress("reading", "Excel 已展開為逐球資料", counts=counts)

    # 第 4 步：訓練模型，順便考出成績
    models, records, report, chances = train(balls, counts, run_id, progress)

    # 第 5 步：和上一版比。清除過已上傳資料就是重新開始，不用比
    comparison = None
    if state.published is not None and state.training_files:
        comparison = compare_runs(state.published, records)

    # 第 6 步：把檢查結果給使用者看，包含可能記錯的列
    review = {
        "replaced": list(replaced.values()),
        "retested": retested,
        "comparison": comparison,
        "suspects": suspicious_rows(balls, records, chances, new_ids),
    }
    progress("publishing", "保存模型、逐折驗證紀錄與報表", review=review)

    # 第 7 步：新模型明顯變差，就不保存
    if comparison is not None and comparison["verdict"] == "worse":
        return None, kept_files

    # 第 8 步：保存新模型
    published = publish(state.artifacts, run_id, models, records, report, kept_files)
    return published, kept_files


async def training_status(request):
    """
    做什麼：回答訓練到哪裡了，網頁會一直來問
    輸入：網頁送來的請求
    輸出：訓練狀態
    """
    return JSONResponse(job_payload(request.app.state), headers=NO_STORE)


async def reset_training_files(request):
    """
    做什麼：清除已上傳資料，下次訓練就重新開始
    輸入：網頁送來的請求
    輸出：訓練狀態
    """
    state = request.app.state

    # 第 1 步：正在訓練的時候不能清
    if state.job["status"] in ACTIVE_STATUSES:
        raise HTTPException(409, "訓練進行中，暫時無法清除訓練資料。")

    # 第 2 步：清空清單。這裡不交給背景做，才不會和剛好開始的訓練撞在一起
    try:
        clear_training_files(state.artifacts)
    except (OSError, ValueError, TypeError) as error:
        LOGGER.exception("清不掉已保存的 Excel 清單")
        raise HTTPException(500, "無法清除訓練資料，請查看後端終端機訊息。") from error

    state.training_files = []
    return JSONResponse(job_payload(state), headers=NO_STORE)


# ==================================================
#  第 7 區  成績和預測
# ==================================================

async def latest_report(request):
    """
    做什麼：送出正在使用的模型的成績報表
    輸入：網頁送來的請求
    輸出：成績報表
    """
    published = request.app.state.published
    if published is None:
        raise HTTPException(404, "請先完成訓練")
    return JSONResponse(published.report, headers=NO_STORE)


async def predict_landing(request):
    """
    做什麼：收下網頁填的四個參數，預測落點
    輸入：網頁送來的請求，內容像 {"angle": 20, "position": 5, "spin": 1, "strength": 45}
    輸出：預測結果
    """
    # 第 1 步：要先有模型
    published = request.app.state.published
    if published is None:
        raise HTTPException(409, "請先完成訓練")

    # 第 2 步：讀出送來的內容，小數用 Decimal 讀才準確
    try:
        payload = json.loads(await request.body(), parse_float=Decimal)
    except (ValueError, ArithmeticError) as error:
        raise HTTPException(400, "請提供有效的 JSON。") from error
    if type(payload) is not dict:
        raise HTTPException(400, "請提供 JSON 物件。")

    # 第 3 步：四個參數一個一個檢查，填錯就告訴網頁是哪一個
    parameters = []
    for key, label, maximum in PARAMETERS:
        try:
            parameters.append(parse_integer(payload.get(key), label, maximum))
        except DataError as error:
            raise HTTPException(422, str(error)) from error

    # 第 4 步：預測
    result = await run_in_threadpool(predict, published, tuple(parameters))
    return JSONResponse(result)


def predict(published, parameters):
    """
    做什麼：用正在使用的模型，預測一組參數
    輸入：
        published   正在使用的模型
        parameters  四個參數，例如 (20, 5, 1, 45)
    輸出：網頁要的預測結果
    """
    models = published.models

    # 第 1 步：猜落點，X 是前後、Y 是左右
    x = float(predict_axis(models["x"], [parameters])[0])
    y = float(predict_axis(models["y"], [parameters])[0])

    # 第 2 步：猜是有效球的機率
    probability = None
    if "valid" in models:
        probability = float(valid_probability(models["valid"], [parameters])[0])

    # 第 3 步：算落在 25 格的機率，網頁上的熱圖用的
    cells = cell_probabilities(x, y, published.spreads)

    # 第 4 步：這組參數實測過的話，列出每一格落了幾顆，多的排前面
    landings = published.measured.get(parameters, [])
    measured = []
    for cell, balls in Counter(landings).most_common():
        measured.append({"x": cell[0], "y": cell[1], "balls": balls})

    return {
        "run_id": published.run_id,
        "x": x,
        "y": y,
        "valid_probability": probability,
        "cell_probabilities": cells,
        "measured": measured,
        "reliability": reliability(published.report, len(landings) > 0),
    }


def reliability(report, measured):
    """
    做什麼：查同一類的預測過去有多準，讓使用者知道這次能信幾分
    輸入：
        report    成績報表
        measured  這組參數有沒有實測過
    輸出：過去的命中率；沒有考過這一類就是 None
    """
    # 情況 1：實測過，用「測過的參數」的成績
    if measured:
        return report["seen_evaluation"]

    # 情況 2：沒實測過，用「沒學過的參數」的成績
    return hit_rates(report["validation_hits"], report["evaluation"])


# 啟動指令會來這個檔案找 app，所以在最後把系統組起來
app = create_app(site_data=SITE_DATA)
