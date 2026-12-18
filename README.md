# 台股全市場大戶持股週篩選器 v2（全產業細分・免費全自動版）

這是一個零伺服器費用、每週六自動抓取集保開放資料（TDCC）並部署至 GitHub Pages 的台股籌碼篩選網頁工具。
**v2 新增內容**：完整內建 **TWSE / TPEx 全部 38 項官方產業代碼細分字典**、**9 大跨產業研究主題**、`macro` 大類群組篩選、「僅看未細分標的」待整理清單，以及擴充至 **343 列（331 檔代表性標的）** 的 6 欄細分種子名單。

## 檔案結構

```text
.
├── .github/workflows/weekly_update.yml   # 每週六自動抓取 + 部署 GitHub Pages
├── data/
│   ├── industry_subsectors.json          # 全部 38 項官方產業 + 9 大跨產業主題細分字典
│   ├── custom_taxonomy.csv               # 第 3 層自訂細分種子初稿（343 列 / 331 檔）
│   └── value_chains.json                 # 第 2 層官方價值鏈預留檔（{}）
├── public/
│   ├── index.html                        # 網頁版前端（含「全產業細分總覽」互動視窗）
│   └── data/latest.json                  # 每週自動產生的全市場快照
├── scripts/
│   └── fetch_tdcc.py                     # 抓取全市場母體＋行情＋集保＋三層合併與字典嵌入
├── requirements.txt
└── README.md
```

## 快速上線 4 步驟

1. **建立 Public Repo 並上傳檔案**：前往 `https://github.com/new` 建立 Public 儲存庫（如 `tw-tdcc-screener`），點 `uploading an existing file` 上傳解壓縮後的檔案。**特別留意隱藏資料夾 `.github/workflows/weekly_update.yml`**；若網頁拖曳上傳漏掉 `.github`，請用 `Add file → Create new file` 輸入檔名 `.github/workflows/weekly_update.yml` 貼上內容補齊。
2. **開啟權限**：
   - `Settings → Pages → Source` 改選 **`GitHub Actions`**。
   - `Settings → Actions → General → Workflow permissions` 勾選 **`Read and write permissions`** 並 Save。
3. **跑第一次基準抓取**：進到 `Actions → Weekly TDCC Update & Deploy → Run workflow`。跑完後到 `Settings → Pages` 點網址即可開啟（第一次會建立全市場基準快照；隔週六跑第二次後所有週增減欄位就會點亮）。
4. **串接 Google 試算表（選配但強烈推薦）**：匯入 `tw_all_industries_taxonomy_v2.xlsx`（或 `custom_taxonomy_template-v2.csv`），將 **`個股細分總表`** 分頁發佈為 CSV 網址後，貼到網頁右上角「綁定 Google 試算表」或 GitHub `Variables → CUSTOM_TAXONOMY_CSV_URL`。

## 資料涵蓋說明

- **全市場母體**：`fetch_tdcc.py` 每週直接串接 TWSE 與 TPEx 開放資料，**涵蓋全部上市與上櫃普通股**（於 GitHub Variables 新增 `INCLUDE_EMERGING = true` 可一併納入興櫃如 `4573 高明鐵`）。
- **細分字典 vs. 種子名單**：`industry_subsectors.json` 完整列出 38 項官方產業代碼（114 個官方細分項）與 9 大跨產業主題（28 個主題細分項）；`custom_taxonomy.csv` 內含 331 檔代表性標的之種子初稿，尚未手動建檔的其餘上市櫃個股仍會完整出現在第 1 層官方產業中，並可透過網頁勾選「僅看尚未建第3層細分的標的」逐步擴充。
- 實際投資研究前，請依各公司最新年報與法說會進度核對「核心／跨界」標記與業務純度。
