"""定義模型訓練、報表、獨立測試與單球預測的 HTTP 路由。"""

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
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from .evaluation import cell_probabilities, evaluate_test_workbook, hit_rates
from .excel_loader import PARAMETERS, DataError, ExcelSource, parse_integer, read_excel
from .models import predict_axis, valid_probability
from .storage import (
    HONEST_SEEN_EVALUATION_VERSION, clear_training_files, load_latest, load_training_files, publish, read_json,
    stage_training_files, write_json,
)
from .training import TrainingError, train


ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"
LOGGER = logging.getLogger(__name__)
ACTIVE_STATUSES = {"uploading", "running"}
TRAINING_FILES_ERROR = "無法載入已保存的訓練檔案，請查看後端終端機訊息。"
NO_STORE = {"Cache-Control": "no-store"}


def update_job(state, status, phase, message, **details):
    """更新目前訓練任務，並嘗試保存狀態。"""
    if "counts" in state.job:
        details.setdefault("counts", state.job["counts"])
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


def create_app(data_dir=ROOT / "data"):
    """建立 Starlette 應用程式並設定正式模型的載入流程。"""
    @asynccontextmanager
    async def lifespan(application):
        state = application.state
        state.data_dir = Path(data_dir)
        state.artifacts = state.data_dir / "artifacts"
        state.artifacts.mkdir(parents=True, exist_ok=True)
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
                update_job(state, "completed", "completed", "訓練完成")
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
            Route("/api/evaluation", evaluate_model, methods=["POST"]),
            Route("/api/predict", predict_landing, methods=["POST"]),
            Mount("/static", app=StaticFiles(directory=FRONTEND), name="static"),
        ],
        lifespan=lifespan,
        exception_handlers={HTTPException: http_error},
    )


async def http_error(_request, error):
    """以 JSON 回傳 HTTP 錯誤，保留狀態碼與標頭。"""
    return JSONResponse(
        {"error": error.detail}, status_code=error.status_code, headers=error.headers,
    )


async def homepage(_request):
    """提供桌球落點預測系統的前端頁面。"""
    # 首頁每次都向伺服器確認，前端更新後瀏覽器才會拿到新的 ?v= 版本號，不會沿用舊的 app.js。
    return FileResponse(FRONTEND / "index.html", headers={"Cache-Control": "no-cache"})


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


def excel_uploads(files, too_few):
    """檢查上傳內容都是 .xlsx，回傳（檔名, 內容）；數量不足時以 too_few 說明。"""
    if not files or any(not isinstance(file, UploadFile) or not file.filename for file in files):
        raise HTTPException(400, too_few)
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
                uploads = excel_uploads(files, "請至少上傳一份訓練用 .xlsx 檔案。")
            training_files, sources, new_filenames = await run_in_threadpool(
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

    if uploads and not new_filenames:
        state.job = previous_job
        persist_job(state)
        raise HTTPException(409, "沒有新增的訓練檔案")

    update_job(state, "running", "reading", "準備讀取 Excel")
    state.task = asyncio.create_task(train_in_background(state, run_id, sources, training_files))
    return JSONResponse(job_payload(state), status_code=202)


async def train_in_background(state, run_id, sources, training_files):
    """讀取資料、訓練模型並在成果完整時發布。"""
    loop = asyncio.get_running_loop()

    def progress(phase, message, **details):
        def update():
            update_job(state, "running", phase, message, **details)
        loop.call_soon_threadsafe(update)

    def run():
        balls, counts = read_excel(sources, progress)
        progress("reading", "Excel 已展開為逐球資料", counts=counts)
        models, records, report = train(balls, counts, run_id, progress)
        progress("publishing", "保存模型、逐折驗證紀錄與報表")
        return publish(state.artifacts, run_id, models, records, report, training_files)

    try:
        published = await run_in_threadpool(run)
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
        state.published = published
        state.training_files = training_files
        update_job(state, "completed", "completed", "訓練完成", counts=published.report["data"])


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


async def evaluate_model(request):
    """使用目前已發布的模型評估一份測試 Excel。"""
    state = request.app.state
    published = state.published
    if published is None:
        raise HTTPException(409, "請先完成訓練")

    try:
        async with request.form(max_files=1, max_fields=0) as form:
            (filename, stream), = excel_uploads(form.getlist("files"), "請上傳一份測試用 .xlsx 檔案。")
            source = ExcelSource(1, filename, stream)
            result = await run_in_threadpool(evaluate_test_workbook, published, source)
    except DataError as error:
        if state.published is not published:
            raise HTTPException(409, "正式模型已更新，請重新執行獨立測試。") from error
        return JSONResponse({"error": str(error), **error.details}, status_code=422)
    except HTTPException as error:
        if str(error.detail).startswith("Too many files."):
            raise HTTPException(400, "每次只能上傳一份測試用 .xlsx 檔案。") from error
        raise
    except Exception as error:
        LOGGER.exception("Independent evaluation failed for run %s", published.run_id)
        raise HTTPException(500, "評估失敗，請查看後端終端機訊息。") from error

    if state.published is not published:
        raise HTTPException(409, "正式模型已更新，請重新執行獨立測試。")
    return JSONResponse(result, headers=NO_STORE)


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


app = create_app()
