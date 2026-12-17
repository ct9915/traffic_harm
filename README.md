# 全臺違停死傷事故地圖

以警政署「傷亡道路交通事故資料」繪製違規停車相關死傷事故，可依年份、縣市篩選。

## 更新資料
需要 Python 3.10 以上，不需安裝任何套件。

```sh
./scripts/refresh.sh        # 更新、匯出、commit、push 一次完成
```

依序執行下列步驟，任一步失敗就停下；資料沒變時不會產生 commit。

```sh
python3 scripts/update.py   # 官方 ZIP → db/traffic.db（只抓有變動的年度）
python3 scripts/export.py   # db/traffic.db → site/data/
git add site/data && git commit -m "更新資料" && git push
```

- `update.py --verify`：不看檔案大小，全部重抓比對內容。
- `update.py --year 114`：只處理指定年度（民國年）。
- `update.py --force`：重抓並重寫（預設全部年度，可搭配 `--year`），且關閉「件數少超過 5% 就中止」的保護。
- 有變動的年度整年取代（官方資料沒有事故編號，且會回頭修正）。
- `db/`、`raw/` 不進 git；`raw/` 可隨時刪除。

## 本機預覽
```sh
python3 -m http.server --directory site 8000
```
開啟 <http://localhost:8000>（不能直接雙擊 index.html）。

## 認定規則
見 `config/causes.json`。改完只要重跑 `export.py`。
資料庫收錄所有肇因標籤含「停車」的事故；出現未分類的新標籤時，匯出會中止。
若官方改用不含「停車」二字的標籤，把它加入 `include` 後執行 `update.py --force` 重建。
同一座標有 10 件以上且分屬 3 個以上行政區者視為座標預設值，只計件數、不上圖。

## 測試
```sh
python3 -m unittest discover -s tests
```

## 部署到 GitHub Pages
1. 在 GitHub 建立 repo（免費方案需為公開 repo）。
2. `git remote add origin <repo 網址>`，`git push -u origin main`。
3. repo 的 Settings → Pages → Source 選 **GitHub Actions**。

之後每次 push 到 `main` 會自動部署 `site/`。

## 授權
資料：政府資料開放授權條款－第1版（內政部警政署）。底圖：內政部國土測繪中心。
地圖函式庫：MapLibre GL JS 5.24.2（授權見 `site/vendor/`）。
