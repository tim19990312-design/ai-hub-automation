# 專家知識庫貼文目錄 (`expert_posts/`)

GitHub Actions 每次執行皆為無狀態環境（`*.db` 不進 Git 追蹤）。
請將欲注入 Gemini AI 週報與單股解析提示詞的專家筆記、FB 貼文或研究心得存成 `.txt` 或 `.md` 放於此資料夾（或使用 GitHub Actions 的 **CB Knowledge Add** workflow 線上新增並自動 commit）：

- 每次執行 `cb_master_pipeline.py` 或 `cb_single_analyzer.py` 前，系統會自動掃描此資料夾（排除 `README.md`），並同步匯入 `expert_knowledge.db`。
- 建議檔名格式：`YYYYMMDD_主題簡稱.md` 或 `.txt`。
- 系統會自動以關鍵字擴展比對分數挑選最相關筆記：
  - 週報：最多注入 10 則（總字數上限 9,000 字）
  - 單股分析：最多注入 8 則（總字數上限 9,000 字）
