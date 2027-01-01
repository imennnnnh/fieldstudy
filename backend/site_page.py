"""
這個檔案做什麼：做出公開網站。直接拿系統的網頁來改，所以兩邊的畫面永遠一樣

目錄
  第 1 區  固定的設定
  第 2 區  做出整個網站  ← 從這裡開始看
  第 3 區  把系統的網頁改成公開版
  第 4 區  檢查答案表

什麼時候會執行
  推上 GitHub 以後，GitHub 會自動執行 python3 -m backend.site_page，把網站換成新的。
  GitHub 那裡沒有安裝其他工具，所以這個檔案只能用 Python 內建的功能。
"""

import json                 # 讀寫 JSON（用文字記資料的格式）
import shutil               # 複製檔案
import sys                  # 讀指令後面接的文字
from hashlib import sha256  # 算檔案的指紋
from pathlib import Path    # 檔案的位置


# ==================================================
#  第 1 區  固定的設定
# ==================================================

# 專案資料夾、放網頁的資料夾、放答案表的資料夾
ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"
SITE_DATA = ROOT / "site" / "data"

# 公開網站只會有這些檔案，其他的一律不放上去
STATIC_FILES = ("styles.css", "common.js", "pages.js", "site.js")
DATA_FILES = ("predictions.json", "predictions.bin")

# 答案表 predictions.bin 的格式（site_table.py 照這個格式存，網頁照這個格式讀）
ANSWER_BYTES = 3      # 一組參數的答案佔三個位元組，位元組是檔案大小的單位
AXIS_STEPS = 401      # 落點存到小數第二位，1.00～5.00 一共有 401 種
NO_PROBABILITY = 101  # 有效球機率存成 0～100（%），沒有這個模型的時候存成 101

# 三個答案會合成一個數字，合理的答案一定比這個數字小
ANSWER_LIMIT = AXIS_STEPS * AXIS_STEPS * (NO_PROBABILITY + 1)

# 系統的網頁裡，這兩個標記中間的段落（上傳和訓練）不給訪客看
SYSTEM_START = "<!-- 只在系統 -->"
SYSTEM_END = "<!-- /只在系統 -->"

# 規定瀏覽器只能載入自己網站的檔案，別人塞進來的程式會被擋下
# data: 只用在圖片，是選單的玻璃框自己畫出來的圖
POLICY = (
    "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
    "img-src 'self' data:; base-uri 'none'; form-action 'none'"
)

# 網站的簡介，搜尋的時候會看到
DESCRIPTION = (
    "輸入桌球發球機的四個設定，預測球會落在桌上哪一格；"
    "也可以選好格子，反過來找出設定。"
)

# 答案表的位置，VERSION 等一下會換成編號
ANSWERS = "data/predictions.json?v=VERSION"

# 網頁開頭要加上的內容：規定和簡介，最後一行是先下載答案表，打開網頁才會快
HEAD = f"""<meta charset="utf-8">
  <meta http-equiv="Content-Security-Policy" content="{POLICY}">
  <meta name="referrer" content="no-referrer">
  <meta name="description" content="{DESCRIPTION}">
  <link rel="preload" id="site-data" href="{ANSWERS}" as="fetch" crossorigin>"""

# 系統的網頁要改哪些地方，左邊的換成右邊的
REPLACEMENTS = (
    ('<meta charset="utf-8">', HEAD),
    ("/static/app.js", "/static/site.js"),  # 不連這台電腦，改成查答案表
    ('"/static/', '"static/'),              # 網站放在子資料夾裡，位置要從目前的網頁算起
    ("模型訓練", "模型成績"),
    ("等待訓練迴歸模型", "資料載入中…"),
)


# ==================================================
#  第 2 區  做出整個網站
# ==================================================

def build_site(directory):
    """
    做什麼：把公開網站要用的檔案，全部收集到同一個資料夾
    輸入：要放在哪個資料夾
    輸出：沒有，直接存成檔案
    """
    # 第 1 步：先確認答案表沒有問題
    check_table(SITE_DATA)

    # 第 2 步：複製畫面和答案表的檔案
    copy_files(STATIC_FILES, FRONTEND, directory / "static")
    copy_files(DATA_FILES, SITE_DATA, directory / "data")

    # 第 3 步：放進改好的網頁
    (directory / "index.html").write_text(public_page(), encoding="utf-8")


def copy_files(names, source, target):
    """
    做什麼：把幾個檔案複製到另一個資料夾
    輸入：
        names   要複製哪些檔案
        source  從哪個資料夾
        target  到哪個資料夾
    輸出：沒有
    """
    target.mkdir(parents=True, exist_ok=True)
    for name in names:
        shutil.copyfile(source / name, target / name)


# ==================================================
#  第 3 區  把系統的網頁改成公開版
# ==================================================

def public_page():
    """
    做什麼：把系統的網頁改成公開版
    輸入：沒有，直接讀 frontend 資料夾裡的 index.html
    輸出：改好的網頁

    找不到要改的地方就會停下來，不會放出改到一半的網頁。
    """
    # 第 1 步：拿掉不給訪客看的段落
    page = (FRONTEND / "index.html").read_text(encoding="utf-8")
    page = remove_system_only(page)

    # 第 2 步：換掉要改的地方
    for original, replacement in REPLACEMENTS:
        if original not in page:
            raise ValueError(f"網頁裡找不到「{original}」。")
        page = page.replace(original, replacement)

    # 第 3 步：寫上答案表的編號。內容沒變、編號就不變，瀏覽器會直接用存著的那一份
    version = fingerprint(SITE_DATA / "predictions.json")[:12]
    return page.replace("VERSION", version)


def remove_system_only(page):
    """
    做什麼：拿掉兩個標記中間的段落，標記自己也拿掉
    輸入：系統的網頁
    輸出：訪客可以看的部分
    """
    # 第 1 步：一行一行看，遇到開始的標記就不留，直到結束的標記為止
    kept = []
    removed = 0
    hidden = False
    for line in page.splitlines(keepends=True):
        if SYSTEM_START in line:
            hidden = True
            removed += 1
        if not hidden:
            kept.append(line)
        if SYSTEM_END in line:
            hidden = False

    # 第 2 步：一個標記都沒有，或只有開始、沒有結束，就停下來
    if removed == 0 or hidden:
        raise ValueError("網頁裡找不到「只在系統」的標記。")
    return "".join(kept)


# ==================================================
#  第 4 區  檢查答案表
# ==================================================

def check_table(directory):
    """
    做什麼：確認答案表沒有壞掉。有問題就停下來，GitHub 會繼續用原本的網站
    輸入：檔案放在哪個資料夾
    輸出：沒有
    """
    # 第 1 步：指紋要對，兩個檔案才是同一次算出來的
    info = json.loads((directory / "predictions.json").read_text(encoding="utf-8"))
    if fingerprint(directory / "predictions.bin") != info["table_sha256"]:
        raise ValueError("答案表的兩個檔案不是同一次算出來的，請重新計算答案表。")

    # 第 2 步：大小要剛剛好，不能少一段，也不能多出東西
    answers = (directory / "predictions.bin").read_bytes()
    angles, positions, spins, strengths = info["sizes"]
    settings = angles * positions * spins * strengths  # 一共有幾組參數
    if len(answers) != ANSWER_BYTES * settings:
        raise ValueError("答案表的大小不對，請重新計算答案表。")

    # 第 3 步：找出最大的答案，連最大的都合理才可以
    # [0::3] 是從第 0 個開始，每隔三個拿一個；像比較 321 和 312，先比最前面的，一樣才比下一個
    high, middle, low = max(zip(answers[0::3], answers[1::3], answers[2::3]))
    if high * 65536 + middle * 256 + low >= ANSWER_LIMIT:
        raise ValueError("答案表裡有不可能的數字，請重新計算答案表。")

    # 第 4 步：列出「指定落點」的每個數字最小、最大可以是多少，照著檢查
    limits = {
        "speed": (0, 2),              # 3 段球速
        "direction": (0, 7),          # 8 個旋球方向
        "angle": (1, angles),         # 四個參數
        "position": (1, positions),
        "spin": (1, spins),
        "strength": (1, strengths),
        "x": (1, 5),                  # 落點
        "y": (1, 5),
        "valid": (0, 1),              # 有效球機率
        "chance": (0, 1),             # 命中機會
        "count": (1, settings),       # 有幾組參數打得中
    }
    check_targets(info["targets"], limits)


def check_targets(targets, limits):
    """
    做什麼：確認「指定落點」的答案沒有少，也沒有不可能的數字
    輸入：
        targets  25 格的答案，每一格是一份清單，每一筆是一組參數
        limits   每個數字最小和最大可以是多少
    輸出：沒有
    """
    # 第 1 步：一定要剛好是 5 × 5 格
    if [len(row) for row in targets] != [5, 5, 5, 5, 5]:
        raise ValueError("「指定落點」的格子數量不對，請重新計算答案表。")

    # 第 2 步：每一格的每一組參數都要檢查
    for row in targets:
        for balls in row:
            for ball in balls:
                check_ball(ball, limits)


def check_ball(ball, limits):
    """
    做什麼：確認一組參數的資料沒有多、沒有少，數字也都合理
    輸入：
        ball    一組參數的資料
        limits  每個數字最小和最大可以是多少
    輸出：沒有
    """
    # 第 1 步：該有的都要有，也不能多出別的
    if ball.keys() != limits.keys():
        raise ValueError("「指定落點」的資料多了或少了，請重新計算答案表。")

    # 第 2 步：每個數字都要在範圍裡
    for name, (smallest, biggest) in limits.items():
        if not smallest <= ball[name] <= biggest:
            raise ValueError("「指定落點」有不可能的數字，請重新計算答案表。")


def fingerprint(path):
    """
    做什麼：算一份檔案的指紋
    輸入：檔案的位置
    輸出：一串文字，檔案的內容只要差一點點，指紋就會不同
    """
    return sha256(path.read_bytes()).hexdigest()


# 直接執行這個檔案的時候才會做，要放在哪個資料夾寫在指令的最後面
if __name__ == "__main__":
    build_site(Path(sys.argv[1]))
