"""公開網站的網頁：直接由系統的網頁改出來，所以兩邊的畫面永遠一樣。

系統的 frontend/ 有改，網站就跟著改；只拿掉訪客用不到的訓練區，並把答案來源換成查表（frontend/site.js）。
GitHub 更新網站時執行 `python3 -m backend.site_page 輸出資料夾`，所以這裡只用 Python 內建的功能。
"""

import json
import re
import shutil
import sys
from hashlib import sha256
from math import prod
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"
SITE_DATA = ROOT / "site" / "data"
# 網站只會有這些檔案，其他一律不上傳。
STATIC_FILES = (
    "styles.css", "common.js", "motion.js", "report.js", "navigation.js", "court.js", "prediction.js", "table.js",
    "knob.js", "target.js", "site.js",
)
DATA_FILES = ("predictions.json", "predictions.bin", "targets.bin")
# 答案表裡每組參數佔三個位元組，是三個答案合成的一個數字（見 site_table.py 的 encode()）：
# 落點 X、Y 是 1.00～5.00 格，各有 401 種；有效球機率是 0～100%，沒有這個模型時記成 101。
ANSWER_BYTES = 3
AXIS_STEPS = 401
NO_PROBABILITY = 101
ANSWER_LIMIT = AXIS_STEPS ** 2 * (NO_PROBABILITY + 1)
# 「指定落點」的表是 25 格各一段，每種球佔五個位元組，中間三個就是上面的答案（見 encode_targets()）。
TARGET_CELLS = 25
TARGET_BYTES = 5

# 網頁裡標示「只在系統」的段落，訪客看不到。
SYSTEM_ONLY = re.compile(r"[ \t]*<!-- 只在系統 -->.*?<!-- /只在系統 -->[ \t]*\r?\n", re.DOTALL)
# 只准載入自己網站的檔案：就算有人想辦法塞進外部程式，瀏覽器也會擋下，資料也送不出去。
# data: 只用在圖片，是選單玻璃框自己畫出來的圖。
POLICY = (
    "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; "
    "base-uri 'none'; form-action 'none'"
)
HEAD = f"""<meta charset="utf-8">
  <meta http-equiv="Content-Security-Policy" content="{POLICY}">
  <meta name="referrer" content="no-referrer">
  <meta name="description" content="輸入桌球發球機的四個設定，預測球會落在桌上哪一格；也可以選好格子，反過來找出設定。">
  <link rel="preload" id="site-data" href="data/predictions.json?v=VERSION" as="fetch" crossorigin>"""
REPLACEMENTS = (
    ('<meta charset="utf-8">', HEAD),
    ("/static/app.js", "/static/site.js"),
    # 網站放在 GitHub 的子資料夾底下，檔案位置要從目前的網頁算起。
    ('"/static/', '"static/'),
    # 訪客一進來先看到落點預測；另一頁只剩成績可看。
    ("<body>", '<body data-home="prediction-view">'),
    ("模型訓練", "模型成績"),
    ("等待訓練迴歸模型", "資料載入中…"),
)


def fingerprint(path):
    """檔案內容的指紋：內容有任何不同，指紋就不同。"""
    return sha256(path.read_bytes()).hexdigest()


def public_page():
    """把系統的網頁改成公開版；找不到要改的地方就停下來，不會放出改到一半的網頁。"""
    page, removed = SYSTEM_ONLY.subn("", (FRONTEND / "index.html").read_text(encoding="utf-8"))
    if not removed:
        raise ValueError("網頁裡找不到「只在系統」的標記。")
    for original, replacement in REPLACEMENTS:
        if original not in page:
            raise ValueError(f"網頁裡找不到「{original}」。")
        page = page.replace(original, replacement)
    # 內容沒變時編號也不變，瀏覽器就用存著的那一份。
    return page.replace("VERSION", fingerprint(SITE_DATA / "predictions.json")[:12])


def possible_answers(high, middle, low):
    """三個答案都合理時，合成的數字一定小於 ANSWER_LIMIT。三個位元組由高位比到低位，就等於比整個數字。"""
    return max(zip(high, middle, low)) < tuple(ANSWER_LIMIT.to_bytes(ANSWER_BYTES, "big"))


def check_table(directory):
    """答案表壞掉、不完整，或幾個檔案不是同一次算出來的，就停下來；GitHub 會繼續用原本的網站。"""
    info = json.loads((directory / "predictions.json").read_text(encoding="utf-8"))
    for name, key in (("predictions.bin", "table_sha256"), ("targets.bin", "targets_sha256")):
        if fingerprint(directory / name) != info.get(key):
            raise ValueError(f"{name} 和 predictions.json 不是同一次算出來的，請重新計算答案表。")
    numbers = (directory / "predictions.bin").read_bytes()
    targets = (directory / "targets.bin").read_bytes()
    aims, balls = prod(info["sizes"][:2]), prod(info["sizes"][2:])
    # 沒有每格機率的模型挑不出最準的一組，「指定落點」的表就是空的。
    expected = TARGET_CELLS * TARGET_BYTES * balls if info["chances"] else 0
    if (len(numbers), len(targets)) != (ANSWER_BYTES * aims * balls, expected):
        raise ValueError("答案表的大小不對，請重新計算答案表。")
    possible = possible_answers(*(numbers[place::ANSWER_BYTES] for place in range(ANSWER_BYTES)))
    if targets:
        best, high, middle, low, hits = (targets[place::TARGET_BYTES] for place in range(TARGET_BYTES))
        possible = possible and possible_answers(high, middle, low) and max(best) < aims and max(hits) <= aims
    if not possible:
        raise ValueError("答案表裡有不可能的數字，請重新計算答案表。")


def build_site(directory):
    """檢查答案表，再把網站需要的檔案收集到同一個資料夾。"""
    check_table(SITE_DATA)
    for folder, source, names in (("static", FRONTEND, STATIC_FILES), ("data", SITE_DATA, DATA_FILES)):
        (directory / folder).mkdir(parents=True, exist_ok=True)
        for name in names:
            shutil.copyfile(source / name, directory / folder / name)
    (directory / "index.html").write_text(public_page(), encoding="utf-8")


if __name__ == "__main__":
    build_site(Path(sys.argv[1]))
