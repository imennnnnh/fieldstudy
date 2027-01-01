# 桌球發球機系統

輸入四個參數，預測球會落在哪一格；也可以先選格子和球種，由系統找出參數。

- 試用：<https://imennnnnh.github.io/fieldstudy/>
- 模型怎麼做的：[技術說明](docs/技術說明.md)

## 啟動

在專案資料夾開啟 PowerShell，執行：

```powershell
.\.venv\Scripts\python.exe -m uvicorn backend.app:app --host 127.0.0.1 --port 8000 --workers 1
```

再用瀏覽器開啟 <http://127.0.0.1:8000>，用完按 `Ctrl+C` 結束。

## 換新電腦

安裝 Python 3.14，把原本電腦的 `data` 資料夾複製過來，再執行：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

## 補新資料

在 `docs` 的 Excel 填落點，編號看[落點位置圖](docs/落點位置圖.jpg)的下半部，再到「模型訓練」頁上傳。

公開網站要合併到 `main` 才會更新。
