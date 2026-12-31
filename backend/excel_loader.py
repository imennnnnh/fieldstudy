"""
這個檔案做什麼：把實測的 Excel 讀進來，變成一顆一顆球的資料

目錄
  第 1 區  固定的設定：欄位名稱、哪些算無效球
  第 2 區  資料的格式：一顆球要記哪些東西
  第 3 區  看懂一格：數字和落點填得對不對
  第 4 區  讀整份檔案  ← 從這裡開始看
"""

from dataclasses import dataclass              # 定義「一顆球」要記哪些資料
from decimal import Decimal, InvalidOperation  # 準確的小數，和它看不懂時的錯誤
from io import BytesIO                         # 把檔案內容放在記憶體裡
from pathlib import Path                       # 檔案的位置

from openpyxl import load_workbook             # 讀 Excel 的工具


# ==================================================
#  第 1 區  固定的設定：欄位名稱、哪些算無效球
# ==================================================

# 四個參數，每一列是：程式裡的名字、Excel 的欄位名稱、最大可以填多少（最小都是 1）
PARAMETERS = (
    ("angle", "仰角角度", 28),
    ("position", "左右位置", 9),
    ("spin", "旋球角度", 59),
    ("strength", "出球強度", 99),
)

# Excel 一定要有的 10 個欄位（參數的名稱要和上面的 PARAMETERS 一樣）
EXCEL_HEADERS = (
    "測試編號",
    "仰角角度", "左右位置", "旋球角度", "出球強度",
    "發球1_落點", "發球2_落點", "發球3_落點", "發球4_落點", "發球5_落點",
)

# 重測檔會多這兩欄，寫明這一列原本記在哪份檔案的第幾列
RETEST_FILE = "原本的檔案"
RETEST_ROW = "原本第幾列"

# Excel 最多能有幾列，列號不可能比它大
MAX_EXCEL_ROW = 1048576

# 落點填這四種文字，就是無效球
INVALID_LABELS = {"未過網", "球碰網後沒有進入有效區", "飛出台面", "碰桌後彈出"}

# 有效球只有這 25 格。左邊是 Excel 填的文字，右邊是程式用的座標 (X, Y)
LANDING_CELLS = {
    "(1,1)": (1, 1), "(1,2)": (1, 2), "(1,3)": (1, 3), "(1,4)": (1, 4), "(1,5)": (1, 5),
    "(2,1)": (2, 1), "(2,2)": (2, 2), "(2,3)": (2, 3), "(2,4)": (2, 4), "(2,5)": (2, 5),
    "(3,1)": (3, 1), "(3,2)": (3, 2), "(3,3)": (3, 3), "(3,4)": (3, 4), "(3,5)": (3, 5),
    "(4,1)": (4, 1), "(4,2)": (4, 2), "(4,3)": (4, 3), "(4,4)": (4, 4), "(4,5)": (4, 5),
    "(5,1)": (5, 1), "(5,2)": (5, 2), "(5,3)": (5, 3), "(5,4)": (5, 4), "(5,5)": (5, 5),
}


# ==================================================
#  第 2 區  資料的格式：一顆球要記哪些東西
# ==================================================

class DataError(ValueError):
    """資料填錯時用的錯誤，訊息會直接給使用者看"""


@dataclass(frozen=True)
class ExcelSource:
    """一份 Excel 檔案的資料"""

    file_id: int   # 第幾份檔案
    filename: str  # 檔名
    path: Path     # 檔案放在哪裡


@dataclass(frozen=True)
class Ball:
    """一顆球的資料，只有測過落點的球才會記"""

    ball_id: str            # 這顆球的編號，每顆都不一樣
    file_id: int            # 來自第幾份檔案
    filename: str           # 來自哪個檔名
    sheet: str              # 來自哪張工作表
    row: int                # 在 Excel 的第幾列
    test_id: object         # Excel 填的「測試編號」
    serve: int              # 這一列的第幾顆球（1～5）
    parameters: tuple       # 四個參數：仰角、左右、旋球、強度
    raw_landing: str        # 落點原本填的文字，例如 "(2,3)"
    landing: tuple          # 落點座標；無效球是 (0, 0)
    replaces: tuple = None  # 重測檔才有：要換掉哪份檔案的第幾列


# ==================================================
#  第 3 區  看懂一格：數字和落點填得對不對
# ==================================================

def to_number(value):
    """
    做什麼：把一格的內容變成數字
    輸入：那一格的內容，例如 20 或 "20"
    輸出：數字；看不懂的是 None
    """
    # 第 1 步：本來就是數字，直接用
    if type(value) is int or type(value) is float:
        return value

    # 第 2 步：其他的只收文字和 Decimal（網頁送來的小數），日期之類的都不算
    if type(value) is not str and type(value) is not Decimal:
        return None

    # 第 3 步：有數字用不到的字（例如 "二十"），就是看不懂
    text = str(value).strip()
    for letter in text:
        if letter not in "0123456789.+-eE":
            return None

    # 第 4 步：變成數字，寫法不對（例如 "1.2.3"）也是看不懂
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def parse_integer(value, label, maximum):
    """
    做什麼：檢查一格填的是不是對的整數（網頁上填的四個參數也用它檢查）
    輸入：
        value    那一格的內容
        label    欄位名稱，填錯時用來提醒
        maximum  最大可以填多少
    輸出：1～maximum 的整數；填錯就停下來提醒
    """
    # 第 1 步：變成數字
    number = to_number(value)

    # 第 2 步：看不懂、太小、太大或有小數，就停下來提醒
    if number is None or number < 1 or number > maximum or number % 1 != 0:
        raise DataError(f"{label}須為 1～{maximum} 的整數。")

    # 第 3 步：都沒問題，交出整數
    return int(number)


def is_valid(landing):
    """
    做什麼：判斷是不是有效球
    輸入：落點座標，例如 (2, 3)；無效球是 (0, 0)
    輸出：X、Y 都在對方桌面的第 1～5 格是 True，不是就是 False
    """
    x, y = landing
    return 1 <= x <= 5 and 1 <= y <= 5


def is_blank(value):
    """
    做什麼：判斷一格是不是空的
    輸入：那一格的內容
    輸出：沒填或只有空白是 True，有填東西是 False
    """
    if value is None:
        return True
    if type(value) is str and value.strip() == "":
        return True
    return False


def parse_landing(value):
    """
    做什麼：看懂 Excel 裡的一格落點
    輸入：那一格的內容，例如 "(2,3)" 或 "未過網"
    輸出：(2, 3)；無效球是 (0, 0)；沒測是 None
    """
    # 第 1 步：不是文字（例如空白格），當作沒測
    if type(value) is not str:
        return None

    # 第 2 步：是「未過網」這類無效球，記成 (0, 0)
    if value.strip() in INVALID_LABELS:
        return (0, 0)

    # 第 3 步：拿掉所有空白，"( 2, 3 )" 會變成 "(2,3)"
    text = "".join(value.split())

    # 第 4 步：對照 25 格，找到就交出座標，找不到就當作沒測
    return LANDING_CELLS.get(text)


# ==================================================
#  第 4 區  讀整份檔案
#
#  由大到小，一層一層往下讀：
#  全部的檔案 read_excel → 每張工作表 read_sheets → 每一列 read_row
# ==================================================

def read_excel(sources, progress):
    """
    做什麼：讀完全部的 Excel，把所有的球合在一起
    輸入：
        sources   要讀的檔案，一份或很多份
        progress  回報進度用的函式，網頁上的進度文字就是它送出去的
    輸出：全部的球，和球數統計
    """
    # 第 1 步：先準備空的清單，統計都從 0 開始
    balls = []
    counts = {
        "total_balls": 0,    # 總共
        "valid_balls": 0,    # 有效
        "invalid_balls": 0,  # 無效
        "missing_balls": 0,  # 沒測
    }

    # 每一份檔案都做第 2～5 步
    for source in sources:
        # 第 2 步：告訴網頁現在讀到哪一份
        progress("reading", f"讀取並驗證「{source.filename}」")

        try:
            # 第 3 步：把檔案讀進記憶體，再用 Excel 工具打開
            contents = BytesIO(source.path.read_bytes())
            workbook = load_workbook(
                contents,
                read_only=True,  # 只讀，不會改到檔案
                data_only=True,  # 有公式的格子，拿算好的答案
            )

            # 第 4 步：讀裡面的每張工作表，讀完關起來
            sheets = read_sheets(workbook, source, balls, counts)
            workbook.close()

        except DataError:
            # 填錯：訊息已經寫清楚了，直接往外送
            raise

        except Exception as error:
            # 其他問題（例如檔案壞掉）：換成看得懂的訊息再送
            reason = type(error).__name__
            raise DataError(f"無法讀取「{source.filename}」的 Excel 內容（{reason}）。") from error

        # 第 5 步：沒有一張工作表能用，就停下來提醒
        if not sheets:
            raise DataError(f"「{source.filename}」找不到包含 10 個必要欄位的工作表。")

    # 第 6 步：交出全部的球和統計
    return balls, counts


def read_sheets(workbook, source, balls, counts):
    """
    做什麼：讀一份 Excel 裡的每張工作表
    輸入：
        workbook  已經打開的 Excel
        source    這份檔案的編號和檔名
        balls     目前讀到的球，新的球會加在後面
        counts    目前的球數統計，會跟著往上加
    輸出：讀了哪幾張工作表（只有欄位齊全的才會讀）
    """
    sheets = []

    # 每一張工作表都做第 1～4 步
    for sheet in workbook.worksheets:
        # 第 1 步：「說明」和「下拉選單」不是資料，跳過
        if sheet.title == "說明" or sheet.title == "下拉選單":
            continue

        # 第 2 步：拿出第一列，也就是欄位名稱，去掉前後多打的空白
        rows = sheet.values
        first_row = next(rows, ())
        names = []
        for name in first_row:
            if type(name) is str:
                name = name.strip()
            names.append(name)

        # 第 3 步：10 個必要欄位都要剛好一個，少了或重複就跳過這張
        complete = True
        for header in EXCEL_HEADERS:
            if names.count(header) != 1:
                complete = False
        if not complete:
            continue
        sheets.append(sheet.title)

        # 第 4 步：一列一列往下讀，名稱是第 1 列，所以資料從第 2 列開始
        row_number = 1
        for row in rows:
            row_number += 1

            # 把名稱和內容配成對，例如 {"仰角角度": 20, "左右位置": 5}
            values = {}
            for name, value in zip(names, row):
                if name not in values:  # 有同名的欄位時，只看第一個
                    values[name] = value

            read_row(values, source, sheet.title, row_number, balls, counts)

    return sheets


def read_row(values, source, sheet_name, row_number, balls, counts):
    """
    做什麼：讀一列，檢查四個參數，再把五顆球加進 balls
    輸入：
        values      這一列的內容，例如 {"仰角角度": 20, "左右位置": 5}
        source      這份檔案的編號和檔名
        sheet_name  工作表名稱
        row_number  這一列是第幾列
        balls       目前讀到的球，新的球會加在後面
        counts      目前的球數統計，會跟著往上加
    輸出：沒有，直接加進 balls 和 counts
    """
    # 第 1 步：參數和落點全部空白，代表這一列沒用到，不用讀
    empty = True
    for header in EXCEL_HEADERS[1:]:
        if not is_blank(values.get(header)):
            empty = False
            break
    if empty:
        return

    # 第 2 步：檢查四個參數，填錯就停下來，指出是哪一格
    place = (source.filename, sheet_name, row_number)
    parameters = []
    for _key, label, maximum in PARAMETERS:
        number = check_cell(values.get(label), label, maximum, place)
        parameters.append(number)

    # 第 3 步：重測檔才有，記下要換掉哪份檔案的第幾列
    replaces = None
    old_file = values.get(RETEST_FILE)
    if not is_blank(old_file):
        old_row = check_cell(values.get(RETEST_ROW), RETEST_ROW, MAX_EXCEL_ROW, place)
        replaces = (str(old_file).strip().casefold(), old_row)

    # 第 4 步：一列有五顆球，一顆一顆記下來
    counts["total_balls"] += 5
    for serve in range(1, 6):
        raw_landing = values.get(f"發球{serve}_落點")
        landing = parse_landing(raw_landing)

        # 沒測的球只加數量，不記資料
        if landing is None:
            counts["missing_balls"] += 1
            continue

        # 測過的球分成無效和有效
        if landing == (0, 0):
            counts["invalid_balls"] += 1
        else:
            counts["valid_balls"] += 1

        # 把這顆球的資料存起來
        ball = Ball(
            ball_id=f"{source.file_id}:{sheet_name}:{row_number}:{serve}",
            file_id=source.file_id,
            filename=source.filename,
            sheet=sheet_name,
            row=row_number,
            test_id=values.get("測試編號"),
            serve=serve,
            parameters=tuple(parameters),
            raw_landing=raw_landing,
            landing=landing,
            replaces=replaces,
        )
        balls.append(ball)


def check_cell(value, label, maximum, place):
    """
    做什麼：檢查一格的數字，填錯時把檔名和第幾列一起寫進提醒
    輸入：
        value    那一格的內容
        label    欄位名稱
        maximum  最大可以填多少
        place    這一格在哪裡：檔名、工作表、第幾列
    輸出：1～maximum 的整數；填錯就停下來提醒
    """
    # 第 1 步：數字沒問題，直接交出去
    try:
        return parse_integer(value, label, maximum)

    # 第 2 步：填錯了，把在哪裡、原本填什麼都寫進提醒
    except DataError as error:
        filename, sheet_name, row_number = place
        if is_blank(value):
            written = "空白"
        else:
            written = repr(value)

        where = f"「{filename}」／「{sheet_name}」第 {row_number} 列，「{label}」"
        raise DataError(f"{where}原值為 {written}。{error}") from error
