"""公開網站的網頁：直接由系統的網頁改出來，所以兩邊的畫面永遠一樣。

系統的 frontend/ 有改，網站就跟著改；只拿掉訪客用不到的訓練區，並把答案來源換成查表（frontend/site.js）。
GitHub 更新網站時執行 `python3 -m backend.site_page 輸出資料夾`，所以這裡只用 Python 內建的功能。
"""

import gzip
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
STATIC_FILES = ("styles.css", "common.js", "report.js", "navigation.js", "prediction.js", "site.js")
DATA_FILES = ("predictions.json", "predictions.bin")
# 沒有有效球機率模型時，表裡以這個數字代表「沒有」。
NO_PROBABILITY = 255
# 表裡三列各自可能出現的數字：落點 X、Y 是 1.00～5.00 格，有效球機率是 0～100%。
TABLE_VALUES = (range(100, 501), range(100, 501), (*range(101), NO_PROBABILITY))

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
  <meta name="description" content="輸入桌球發球機的四個設定，預測球會落在桌上哪一格。">"""
REPLACEMENTS = (
    ('<meta charset="utf-8">', HEAD),
    ("/static/app.js", "/static/site.js"),
    # 網站放在 GitHub 的子資料夾底下，檔案位置要從目前的網頁算起。
    ('"/static/', '"static/'),
    # 訪客一進來先看到落點預測；另一頁只剩成績可看。
    ("<body>", '<body data-home="prediction-view">'),
    ('id="home-link" href="#training-view"', 'id="home-link" href="#prediction-view"'),
    ("模型訓練", "模型成績"),
    ("等待訓練迴歸模型", "資料載入中…"),
)


def public_page():
    """把系統的網頁改成公開版；找不到要改的地方就停下來，不會放出改到一半的網頁。"""
    page, removed = SYSTEM_ONLY.subn("", (FRONTEND / "index.html").read_text(encoding="utf-8"))
    if not removed:
        raise ValueError("網頁裡找不到「只在系統」的標記。")
    for original, replacement in REPLACEMENTS:
        if original not in page:
            raise ValueError(f"網頁裡找不到「{original}」。")
        page = page.replace(original, replacement)
    return page


def check_table(directory):
    """答案表壞掉、不完整，或兩個檔案不是同一次算出來的，就停下來；GitHub 會繼續用原本的網站。"""
    info = json.loads((directory / "predictions.json").read_text(encoding="utf-8"))
    packed = directory / "predictions.bin"
    if sha256(packed.read_bytes()).hexdigest() != info.get("table_sha256"):
        raise ValueError("predictions.bin 和 predictions.json 不是同一次算出來的，請重新計算答案表。")
    count = prod(info["sizes"])
    # 格式見 site_table.py 的 encode()。只多讀一個位元組就知道有沒有太長，不必整份解開。
    with gzip.open(packed) as stream:
        numbers = stream.read(6 * count + 1)
    if len(numbers) != 6 * count:
        raise ValueError("答案表的大小不對，請重新計算答案表。")
    for row, allowed in enumerate(TABLE_VALUES):
        low, high = (numbers[(2 * row + part) * count:(2 * row + part + 1) * count] for part in range(2))
        if not {first + 256 * second for first, second in set(zip(low, high))} <= set(allowed):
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
