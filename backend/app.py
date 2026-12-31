"""定義模型訓練、報表與單球預測的 HTTP 路由。"""

import asyncio
import json
import logging
from collections import Counter
from contextlib import asynccontextmanager
from decimal import Decimal
from pathlib import Path, PureWindowsPath
from uuid import uuid4

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers, MutableHeaders, UploadFile
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import FileResponse, HTMLResponse, JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from .evaluation import cell_probabilities, hit_rates
from .excel_loader import PARAMETERS, DataError, parse_integer, read_excel
from .models import predict_axis, valid_probability
from .review import compare_runs, suspicious_rows
from .site_page import SITE_DATA, public_page
from .site_table import STEPS, build_site_table
from .storage import (
    HONEST_SEEN_EVALUATION_VERSION, clear_training_files, load_latest, load_training_files, publish, read_json,
    replaced_files, stage_training_files, use_retests, write_json,
)
from .training import TrainingError, train


ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"
LOGGER = logging.getLogger(__name__)
ACTIVE_STATUSES = {"uploading", "running"}
SITE_TABLE_ERROR = "訓練完成，但答案表沒有更新。請再按一次「用已保存的檔案重新訓練」。"
TRAINING_FILES_ERROR = "無法載入已保存的訓練檔案，請查看後端終端機訊息。"
WORSE_MODEL = "新模型比上一版差，所以沒有換上"
NO_STORE = {"Cache-Control": "no-store"}
# 只接受用這些網址連進來：這台電腦自己，以及手機用的 Tailscale。
# 惡意網站可以把自己的網址指到這台電腦，假裝是系統的網頁；但網址仍是它自己的，所以會被擋下。
ALLOWED_HOSTS = ("127.0.0.1", "localhost", "*.ts.net")


def update_job(state, status, phase, message, **details):
    """更新目前訓練任務，並嘗試保存狀態；資料統計和把關結果一路保留到下一次訓練。"""
    for name in ("counts", "review"):
        if name in state.job:
            details.setdefault(name, state.job[name])
    state.job = {
        "run_id": state.job["run_id"],
        "status": status, "phase": phase, "message": message,
        **details,
    }
    persist_job(state)


def persist_job(state):
    try:
        write_json(state.artifacts / "training_status.json", state.job)
    except OSError:
        LOGGER.exception("Could not persist training status")


def create_app(data_dir=ROOT / "data", site_data=None):
    """建立 Starlette 應用程式並設定正式模型的載入流程；有給 site_data 時，訓練完會重算答案表（見 site_table.py）。"""
    @asynccontextmanager
    async def lifespan(application):
        state = application.state
        state.data_dir = Path(data_dir)
        state.artifacts = state.data_dir / "artifacts"
        state.artifacts.mkdir(parents=True, exist_ok=True)
        state.site_data = site_data
        state.task = None
        state.published = None
        try:
            state.published = await run_in_threadpool(load_latest, state.artifacts)
        # 正式模型讀取出錯時，保留可啟動新訓練的服務狀態。
        except Exception:  # pylint: disable=broad-exception-caught
            LOGGER.exception("Could not load the published model and report")

        state.training_files = None
        try:
            state.training_files = await run_in_threadpool(load_training_files, state.artifacts)
        except (OSError, ValueError, TypeError, KeyError):
            LOGGER.exception("Could not load the saved training files")

        state.job = {"run_id": None, "status": "idle", "phase": None, "message": ""}
        status_path = state.artifacts / "training_status.json"
        if status_path.is_file():
            try:
                saved = read_json(status_path)
                if not isinstance(saved, dict) or not {"run_id", "status", "phase", "message"} <= saved.keys():
                    raise ValueError("Invalid training status")
                state.job = saved
            except (OSError, ValueError):
                LOGGER.exception("Could not load training status")
        if state.job["status"] in ACTIVE_STATUSES:
            if state.published and state.published.run_id == state.job["run_id"]:
                interrupted = state.job["phase"] == "site_table"
                update_job(state, "completed", "completed", SITE_TABLE_ERROR if interrupted else "訓練完成")
            else:
                update_job(state, "failed", state.job["phase"], "訓練因服務重啟而中斷，請重新上傳並啟動。")
        try:
            yield
        finally:
            if state.task is not None:
                await state.task

    return Starlette(
        routes=[
            Route("/", homepage),
            Route("/api/training", start_training, methods=["POST"]),
            Route("/api/training/status", training_status),
            Route("/api/training/files", reset_training_files, methods=["DELETE"]),
            Route("/api/reports/latest", latest_report),
            Route("/api/predict", predict_landing, methods=["POST"]),
            Mount("/static", app=StaticFiles(directory=FRONTEND), name="static"),
            # 公開網站的預覽，內容和放上 GitHub Pages 的一樣。
            Route("/site/", site_preview),
            Mount("/site/static", app=StaticFiles(directory=FRONTEND)),
            Mount("/site/data", app=StaticFiles(directory=SITE_DATA, check_dir=False)),
        ],
        lifespan=lifespan,
        middleware=[
            Middleware(TrustedHostMiddleware, allowed_hosts=ALLOWED_HOSTS, www_redirect=False),
            Middleware(SameSiteWrites),
            Middleware(NoFraming),
        ],
        exception_handlers={HTTPException: http_error},
    )


class SameSiteWrites:
    """擋下其他網站發起的寫入：否則瀏覽惡意網頁時，對方可以叫這台電腦上的系統開始訓練。

    瀏覽器會用 Sec-Fetch-Site 標明請求從哪裡發起，網頁自己改不了。
    """

    def __init__(self, application):
        self.application = application

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["method"] not in {"GET", "HEAD"}:
            origin = Headers(scope=scope).get("sec-fetch-site", "same-origin")
            if origin not in {"same-origin", "none"}:
                response = JSONResponse({"error": "不接受其他網站送來的請求。"}, status_code=403)
                await response(scope, receive, send)
                return
        await self.application(scope, receive, send)


class NoFraming:
    """不讓其他網站把系統的網頁嵌進去：否則對方可以把它藏在假按鈕底下，騙人按到「清除已上傳資料」。

    這種點擊是從系統自己的網頁發出的，SameSiteWrites 分不出來。
    """

    def __init__(self, application):
        self.application = application

    async def __call__(self, scope, receive, send):
        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["X-Frame-Options"] = "DENY"
                headers["Content-Security-Policy"] = "frame-ancestors 'none'"
            await send(message)
        await self.application(scope, receive, send_with_headers)


async def http_error(_request, error):
    """以 JSON 回傳 HTTP 錯誤，保留狀態碼與標頭。"""
    return JSONResponse(
        {"error": error.detail}, status_code=error.status_code, headers=error.headers,
    )


async def homepage(_request):
    """提供桌球落點預測系統的前端頁面。"""
    # 首頁每次都向伺服器確認，前端更新後瀏覽器才會拿到新的 ?v= 版本號，不會沿用舊的 app.js。
    return FileResponse(FRONTEND / "index.html", headers={"Cache-Control": "no-cache"})


async def site_preview(_request):
    """預覽公開網站的網頁。"""
    return HTMLResponse(public_page(), headers={"Cache-Control": "no-cache"})


def job_payload(state):
    """回傳訓練狀態與最近成功發布的模型批次。"""
    saved, missing = [], []
    for file in state.training_files or []:
        names = saved if file.path(state.data_dir).is_file() else missing
        names.append(file.filename)
    return {
        **state.job,
        "latest_success_run_id": state.published.run_id if state.published else None,
        "saved_training_files": saved,
        "missing_training_files": missing,
        "training_files_error": TRAINING_FILES_ERROR if state.training_files is None else "",
    }


def excel_uploads(files):
    """檢查上傳內容都是 .xlsx，回傳（檔名, 內容）。"""
    if not files or any(not isinstance(file, UploadFile) or not file.filename for file in files):
        raise HTTPException(400, "請至少上傳一份訓練用 .xlsx 檔案。")
    uploads = [(PureWindowsPath(file.filename).name, file.file) for file in files]
    for filename, _ in uploads:
        if Path(filename).suffix.lower() != ".xlsx":
            raise HTTPException(400, f"「{filename}」須為 .xlsx 檔案。")
    return uploads


async def start_training(request):
    """接收新增的訓練檔案，與已保存的資料一起重新訓練；沒有附檔案時，直接用已保存的資料重新訓練。"""
    state = request.app.state
    if state.job["status"] in ACTIVE_STATUSES:
        raise HTTPException(409, "已有訓練進行中")
    if state.training_files is None:
        raise HTTPException(503, TRAINING_FILES_ERROR)

    run_id = str(uuid4())
    previous_job = state.job
    state.job = {"run_id": run_id}
    update_job(state, "uploading", "uploading", "接收訓練用 Excel")
    try:
        async with request.form(max_files=float("inf"), max_fields=0) as form:
            files = form.getlist("files")
            uploads = []
            if files or not state.training_files:
                uploads = excel_uploads(files)
            training_files, sources, new_ids = await run_in_threadpool(
                stage_training_files, state.data_dir, run_id, state.training_files, uploads,
            )
            if not sources:
                raise HTTPException(400, "已保存的訓練檔案都找不到了，請重新上傳。")
    except HTTPException as error:
        update_job(state, "failed", "uploading", error.detail)
        raise
    except asyncio.CancelledError:
        update_job(state, "failed", "uploading", "上傳已中斷。")
        raise
    except Exception as error:
        LOGGER.exception("Could not receive Excel uploads")
        message = "上傳失敗，請檢查檔案及資料資料夾是否可寫入。"
        update_job(state, "failed", "uploading", message)
        raise HTTPException(500, message) from error

    if uploads and not new_ids:
        state.job = previous_job
        persist_job(state)
        raise HTTPException(409, "沒有新增的訓練檔案")

    update_job(state, "running", "reading", "準備讀取 Excel")
    state.task = asyncio.create_task(train_in_background(state, run_id, sources, training_files, new_ids))
    return JSONResponse(job_payload(state), status_code=202)


async def train_in_background(state, run_id, sources, training_files, new_ids):
    """讀取資料、訓練模型並在成果完整時發布；比上一版差的模型不發布。"""
    loop = asyncio.get_running_loop()
    # 訓練和算答案表共用一條進度條，總步數從頭到尾不變。
    table_steps = STEPS if state.site_data else 0
    training_steps = 0

    def progress(phase, message, **details):
        nonlocal training_steps
        if "total" in details:
            training_steps = details["total"]
            details["total"] += table_steps

        def update():
            update_job(state, "running", phase, message, **details)
        loop.call_soon_threadsafe(update)

    def run():
        """回傳（正式模型, 下次要沿用的檔案）；新模型比上一版差時，正式模型是 None。"""
        balls, counts = read_excel(sources, progress)
        replaced = replaced_files(sources, balls, new_ids)
        kept = [source for source in sources if source.file_id not in replaced]
        files = [file for file, source in zip(training_files, sources, strict=True) if source in kept]
        if replaced:
            balls, counts = read_excel(kept, progress)
        balls, counts, retested = use_retests(balls, counts, new_ids)
        progress("reading", "Excel 已展開為逐球資料", counts=counts)
        models, records, report, chances = train(balls, counts, run_id, progress)
        # 清除已上傳資料後是重新開始，不和之前的模型比。
        comparison = compare_runs(state.published, records) if state.published and state.training_files else None
        progress("publishing", "保存模型、逐折驗證紀錄與報表", review={
            "replaced": list(replaced.values()),
            "retested": retested,
            "comparison": comparison,
            "suspects": suspicious_rows(balls, records, chances, new_ids),
        })
        if comparison and comparison["verdict"] == "worse":
            return None, files
        return publish(state.artifacts, run_id, models, records, report, files), files

    def table_progress(completed):
        progress(
            "site_table", "計算每一種參數組合的答案",
            completed=training_steps + completed, total=training_steps,
        )

    try:
        published, files = await run_in_threadpool(run)
    except (DataError, TrainingError) as error:
        update_job(state, "failed", state.job["phase"], str(error), **getattr(error, "details", {}))
    # 未預期的背景錯誤也必須標成訓練失敗，讓使用者能重試。
    except Exception:  # pylint: disable=broad-exception-caught
        LOGGER.exception("Training failed for run %s", run_id)
        phase = state.job["phase"]
        message = "成果保存失敗，請檢查資料資料夾是否可寫入及剩餘空間。"
        if phase != "publishing":
            message = "訓練失敗，請查看後端終端機訊息。"
        update_job(state, "failed", phase, message)
    else:
        if published is None:
            update_job(state, "rejected", "rejected", WORSE_MODEL + ("，這次的檔案也沒有加入" if new_ids else ""))
            return
        # 新模型先上線，算表的時候就能用它預測。
        state.published = published
        state.training_files = files
        message = "訓練完成"
        if state.site_data:
            try:
                await run_in_threadpool(build_site_table, published, state.site_data, table_progress)
            # 表算不出來不影響已經上線的模型，只提醒要重算。
            except Exception:  # pylint: disable=broad-exception-caught
                LOGGER.exception("Could not build the site table for run %s", run_id)
                message = SITE_TABLE_ERROR
        update_job(state, "completed", "completed", message, counts=published.report["data"])


async def training_status(request):
    """提供前端輪詢所需的訓練狀態。"""
    return JSONResponse(job_payload(request.app.state), headers=NO_STORE)


async def reset_training_files(request):
    state = request.app.state
    if state.job["status"] in ACTIVE_STATUSES:
        raise HTTPException(409, "訓練進行中，暫時無法清除訓練資料。")
    # 同一個事件迴圈內完成小型 JSON 的替換，避免兩項操作交錯。
    try:
        clear_training_files(state.artifacts)
    except (OSError, ValueError, TypeError) as error:
        LOGGER.exception("Could not clear the saved training files")
        raise HTTPException(500, "無法清除訓練資料，請查看後端終端機訊息。") from error
    state.training_files = []
    return JSONResponse(job_payload(state), headers=NO_STORE)


async def latest_report(request):
    """回傳目前正式模型批次的五折報表。"""
    published = request.app.state.published
    if published is None:
        raise HTTPException(404, "請先完成訓練")
    return JSONResponse(published.report, headers=NO_STORE)


def reliability(report, measured):
    """依這組參數有沒有實測過，回傳同類預測過去的命中率，讓使用者知道這個預測能信幾分。"""
    if measured:
        # 版本 5 之前的已實測命中率是拿訓練球回測，偏高，寧可不顯示。
        if report.get("report_version", 0) < HONEST_SEEN_EVALUATION_VERSION:
            return None
        return report.get("seen_evaluation")
    evaluation, hits = report.get("evaluation"), report.get("validation_hits")
    return hit_rates(hits, evaluation) if evaluation and hits else None


def predict(published, parameters):
    """以正式 X、Y 模型產生單球預測；附上每格機率、有效球機率、這組參數的實測落點及預測可信度。"""
    x, y = (float(predict_axis(published.models[axis], [parameters])[0]) for axis in "xy")
    validity_model = published.models.get("valid")
    probability = None if validity_model is None else float(valid_probability(validity_model, [parameters])[0])
    landings = published.measured.get(parameters, [])
    cells = Counter(landings).most_common()
    return {
        "run_id": published.run_id, "x": x, "y": y, "valid_probability": probability,
        "cell_probabilities": cell_probabilities(x, y, published.spreads) if published.spreads else None,
        "measured": [{"x": cell[0], "y": cell[1], "balls": balls} for cell, balls in cells],
        "reliability": reliability(published.report, bool(landings)),
    }


async def predict_landing(request):
    """驗證單球請求並回傳預測結果。"""
    published = request.app.state.published
    if published is None:
        raise HTTPException(409, "請先完成訓練")
    try:
        payload = json.loads(await request.body(), parse_float=Decimal)
    except (ValueError, ArithmeticError) as error:
        raise HTTPException(400, "請提供有效的 JSON。") from error
    if not isinstance(payload, dict):
        raise HTTPException(400, "請提供 JSON 物件。")
    try:
        parameters = tuple(
            parse_integer(payload.get(key), label, maximum)
            for key, label, maximum in PARAMETERS
        )
    except DataError as error:
        return JSONResponse({"error": str(error), **error.details}, status_code=422)
    result = await run_in_threadpool(predict, published, parameters)
    return JSONResponse(result)


app = create_app(site_data=SITE_DATA)
