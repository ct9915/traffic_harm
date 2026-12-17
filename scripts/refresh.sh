#!/bin/sh
# 更新資料：下載 → 匯出 → commit site/data → push。任一步失敗就停下。
set -eu
cd "$(dirname "$0")/.."

python3 scripts/update.py
python3 scripts/export.py
git add site/data

# git diff --quiet：0 = 沒有差異、1 = 有差異、其他 = 出錯
status=0
git diff --cached --quiet -- site/data || status=$?
case $status in
  0) echo "資料沒有變動，不建立 commit。" ;;
  1) git commit -m "更新資料" -- site/data ;;
  *) exit "$status" ;;
esac

# 沒有新 commit 也執行，讓上次 push 失敗留下的 commit 補送出去
git push
