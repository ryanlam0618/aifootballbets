# 計劃書 — 賠率變動 ML 信號研究（**v1.1**，已納入 Kris 2026-11-10 09:14 模型序列修訂）

> 日期：2026-11-10 ｜ 作者：Duncan（main）｜ 狀態：**v1.1 已批（Kris 2026-11-10 09:18「1x2, ah 10年數據都要」）— 開工**

> **✅ Kris 拍板決議（09:18）**：1x2 + AH 兩個市場都做，深度目標 10 年（2015+）。執行採**分層近→遠**：Tier 1 = 2023-02+ 兩市場（先夠 ML 開工，~24 天 6 workers）；Tier 2 = 2018–2023；Tier 3 = 2015–2018（bookie 薄，優先級最低）。回填滾動增長，ML 用已收集部分即刻開始，唔等全量。
> 前置證據：T9b / T11 / T14（模型-pick 策略線關閉）、OddHarvester odds-history smoke（20261110-oh-odds-history-smoke.json）

---

## 1. 動機（點解開呢個計劃）

四輪 OOS 驗證（T4/T9b/T11/T14）證明：用公開賽果數據嘅模型（DC/pi/xG）贏唔過收盤價，AH 模型-pick 策略線已關閉。

**但係有兩樣嘢未試過：**
1. **賠率變動序列**（開盤→收盤嘅路徑）— 系統唯一冇嘅關鍵數據。業界 known：market movement 承載聰明錢訊號
2. **「跟市場行」嘅策略框架**（Kris 2026-11-10 提出）：唔係挑戰市場，係用模型做「市場應該點郁」嘅預測器，再睇市場實際反應搵異常（慢線 / 過度反應）

Kris 例子：「以前賠率降 3% 贏咗，之後再降 3% 係咪信號？」— 就係變動條件化信號挖掘，要用 ML 嚟答。

---

## 2. 數據資產盤點（2026-11-10 live 核實）

| 資產 | 現況 |
|---|---|
| 賽果 | 2015-02 → 2026-10，**52,361 場**（11.7 年）✓ |
| 1x2 closing 賠率 | 2023-02 起，96,677 rows / 5,478 場 / 15 bookies ✓ |
| AH closing 賠率 | 2023-02 起，600,705 rows / 11,794 場 / 72 線 ✓ |
| **賠率變動序列** | **0 條** ← 本計劃要種嘅嘢 |

**新數據源（今晚 smoke 證實）**：OddHarvester `--odds-history`
- 每場抓 per-bookmaker **帶時間戳變動點 + opening odds**（唔係只係 closing）
- 10 年深度證實（2015-16 場都有 2016-05-17 變動點）
- bookmaker 覆蓋隨年齡衰減：13 本（2025-26）→ 1 本（2015-16）→ **ML 實用深度 ~2018-2026**
- 已知缺口：timestamp 年份推斷 bug（reference_match_date=None；月日時正確，可修半日）；低知名度場次變動稀疏

---

## 3. 階段一 — 數據建設（Phase 0，~1 週）

**P0.1 修 timestamp bug**（~半日）：`parse_odds_history_modal` 嘅 reference_match_date 傳入 match 日期，年份推斷歸一。修完 smoke 重驗一次。

**P0.2 1x2 變動回填**（~4 天，6 workers）：
- 5,478 場（2023-02+）× ~6 分鐘/場 = 23 天 serial → 6 workers ≈ 4 天
- 環境照 T10/T13：afb-ah-scraper-tmp 容器（12GB + host network，用完即清）
- 產出：`afb_odds_history_points` 新表（match_id / market / bookmaker / selection / line / ts / odds / is_opening）
- checkpoint 機制 + quarantine（照 T10 教訓：partial JSON 唔准當成功）

**P0.3 AH 變動回填**（**可選**，~20 天 6 workers）：
- 11,794 場 × ~14.6 分鐘/場；**輸出稀疏（1.6KB vs 15.9KB）**— bookie 少 + 2 格 + 線移動碎片化 + 次級市場更新少
- **建議：押後**。等 1x2 出唔出料先決定（AH closing 快照照有，日常監察唔受影響）

**P0.4 前向採集**（backfill 完成後開始）：每週對新賽事做 odds-history 抓取，令變動數據持續增長（變成常規資產）

---

## 4. 階段二 — 研究軌道（P0 進行中可並行）

### 軌道 A：10 年收盤 ML 基準（零新數據成本，即刻做到）
- 數據：football-data.co.uk 免費 10+ 年 closing 1x2/AH（配我哋 DB 賽果）
- 問題：「市場喺邊類情況下錯價？」— GBDT（CatBoost）預測**市場殘差**，唔係預測賽果
- 特徵（預先登記）：de-vig 市場概率、pi/DC 概率差距、聯賽、盤口位、賽季
- KPI：OOS walk-forward ROI（計完成本）+ 對照 T9b 基準
- 誠實預期：四輪 OOS 話機會細；價值 = 便宜咁建立「無 edge」嘅硬基準，Track B 有對照組

### 軌道 B：賠率變動信號挖掘（核心，P0.2 完成後）

**⚡ v1.1 主目標重定義（Kris 2026-11-10 修訂）：第一問 = 預測市場變動，唔係預測輸贏**

- Label 定義：設 p_t = 當刻去水後市場概率，y_{t,h} = p_{t+h} − p_t
- 任務（預先登記）：短期變動（15/60 分鐘）、收盤變動（closing − 當刻）、MultiQuantile Q10/Q50/Q90 區間
- **樣本量紅利**：每場幾千個變動點（vs 每場一個結果）— 原本小樣本憂慮大幅緩解
- 只有「變動預測」立得住，先進入「呢注會唔會贏」嘅下一層 — 同「跟市場行」對齊

- 問題（原 Track B，降為第二層）：「變動路徑 X 之後，邊類情況有正期望？」
- 特徵 schema（**預先登記，防數據挖掘偏誤**）：
  - 移動量：開盤→現價 % 變化（隱含概率 de-vig 後計，唔用 raw odds）
  - 時間：距開賽時間、變動發生嘅時點
  - 結構：盤口層級、bookmaker 數、變動次數、方向反轉次數
  - 情境：聯賽、消息事件有冇觸發（接 pipeline v2 S3）
  - Kris 例子正規化：「先前 -3% 且贏 → 再 -3%」= 條件化於（先前變動 × 結果 × 現在變動）嘅交互項
- 模型：GBDT（CatBoost）為主；pattern mining 為輔（出 hypothesis 再用 GBDT 驗證）
- **KPI（唯一北極星）**：CLV — 落注後該場最終 closing 仲有冇肉；其次 OOS ROI 計成本
- 樣本量現實：1x2 變動數據 2023-02+ 共 5,478 場，扣 bookie 薄嘅舊場 → 實際可用 ~2-3 年 × 每週幾百場；**頭 1-2 個月冇結論係正常**

### 軌道 B-2：模型序列與實驗階梯（v1.1 納入 Kris 修訂，全部有官方實作）

**實驗階梯（次序 = 證明嘅嘢，逐級先准上）**：

0. **基準**：零變動預測 + 簡單近期趨勢 — 複雜模型必須先贏呢個，唔係贏「冇模型」
1. **CatBoost Regressor（RMSE）**：變動路徑能否預測未來變動（主模型）
2. **CatBoost MultiQuantile**（alpha=0.1/0.5/0.9）：能否分辨有方向 vs 高不確定性情況
3. **VAR**（statsmodels，Granger）：跨莊家歷史有冇額外預測力 — Track C 慢線假設嘅可檢定版
4. **Kalman / UnobservedComponents**（statsmodels）：估「正常應該點郁」，偏離 = 過度反應研究起點（**回測只用 filtered/forecast，禁 smoothed**）
5. **LightGBM Quantile（challenger）+ Gaussian HMM（後置）**：替代模型 / 市場狀態特徵有冇增量（HMM state 只係事後解讀，**唔准叫「聰明錢」**）

**三條鐵律（落實到資料切分層）**：
1. 同一場比賽嘅 snapshots 唔准散落 train/test — walk-forward 按賽事時間切
2. 「之前跌 3% 而且贏」入面嘅賽果，只准用當刻已完場嘅歷史賽事 — 本場最終結果唔准入本場特徵（零洩漏）
3. **預測到變動 ≠ 可執行 edge** — 三 gate（CLV / 成本後 ROI / paper trading）不變

**前置條件加碼（Gate 1）**：VAR lead/lag 要求跨莊 timestamp 可同步 — 數據審計必須驗證時間戳解析度與一致性；HKJC lag 屬**待驗證假設**（冇 HKJC 歷史報價，只能 paper trading 實測，唔可以當既有優勢）

### 軌道 C：「跟市場行」策略規則化（Kris 框架）
- 模型 = 「市場應該點郁」預測器；市場實際反應 = 訊號
- 兩類規則（**事前寫死，唔准事後解釋**）：
  - 慢線：消息 X → 預期移動 Y 個位 → N 分鐘內實際 < Y/2 → 訊號
  - 過度反應：實際移動 > 2Y → 反方向候選
- 需要：消息事件時間戳（pipeline v2 S3：開賽前 60 分鐘 Grok/X 搜首發+傷停）
- 注意：慢線主要喺軟書；HKJC 固定賠率對亞洲市場有真實 lag — 對 Kris 唯一合法場所可能正係優勢位，要實測確認

---

## 5. 階段三 — 驗證紀律（三個 gate，過唔到唔傾真錢）

- **Gate 1**：P0.2 回填完成，數據質量審計通過（變動點密度、bookie 覆蓋、時間戳正確率）
- **Gate 2**：任何信號要 OOS walk-forward **CLV > 0** + ROI 計完成本 > 0，**n > 1,000**；多重測試校正（事前登記 pattern 族，唔准無限掘）
- **Gate 3**：paper trading 4–8 週（pipeline v2 ledger 全記錄），實測同回測一致先升級
- 法律紅線不變：只 HKJC；工具定位 = 分析＋記錄，repo 唔做自動執行層；唔落真錢直至三 gate 全過

---

## 6. 執行架構（pipeline v2，盡量重用現成）

| Stage | 內容 | 重用 |
|---|---|---|
| S1 intake | 賽程攞取（the-odds-api upcoming / OddHarvester）→ CSV | 現成 |
| S2 odds_tracker | 新賽事賠率時序採集（OddHarvester --odds-history + 定期 poll） | 現成 + P0 |
| S3 intel | 開賽前 60min：Grok/X 搜首發+傷停 → LLM 抽結構化 JSON | 新（LLM 只做結構化，唔做概率） |
| S4 model | pi + DC + grouped-T 校準出 p(model)；特徵 CSV（歷史賽果 51,969 場現貨 + 變動 + 傷停） | **repo 現成 stack** |
| S5 stake | bankroll 輸入 → EV 計算 → 1/4 Kelly（同時段相關性上限）；建議原因 = LLM 生成嘅人類可讀註解 | repo Kelly 數學現成 |
| S6 ledger | Excel：主客/注項/金額/佔本金比/p(model)/EV/賽果空欄 + 統計（分市場勝率、>40% 本金注勝率、總勝率、**CLV**）→ Google Drive（gog CLI 現成） | gog 現成 |

---

## 7. 時程與成本估算

- **第 1 週**：P0.1 修 bug（半日）+ P0.2 1x2 回填開工（4 天 6 workers，可過夜跑）+ 軌道 A 同步開工
- **第 2 週**：回填完成 + 數據審計 + 軌道 A 首輪結果
- **第 3-4 週**：軌道 B 首輪信號挖掘 + 軌道 C 規則定義
- **第 5-12 週**：Gate 2 驗證 + paper trading（Gate 3）
- **成本**：計算資源 = 現有（scraper 容器用完即清）；the-odds-api 免費 500 credits/月夠 S2 前向採集；**唔需要新付費依賴**（變動歷史靠 OddHarvester，唔使 the-odds-api historical plan）

---

## 8. 風險與誠實預期

1. **零結果係合理可能**：四輪 OOS 都係市場贏；變動數據係「未驗證」唔係「已證明有 edge」。本計劃嘅價值下限 = 建立咗變動數據資產 + 完整驗證紀律
2. **數據挖掘偏誤**：幾千個 pattern 總有幾個事後好睇 — 用事前登記 + 多重測試校正 + CLV 對沖
3. **樣本量**：變動數據得 2023+（實用 ~2018+，bookie 薄）；5 年 × 每週幾百場，信號檢定力有限
4. **軟書 gubbing**：若真搵到 edge，實戰會限額/封帳（Kaunitz 前科）— 記錄用途大於實戰
5. **HKJC 抽水 22-27%**：數學上最蝕嘅場所；變動信號即使真，喺 HKJC 兌現率存疑

---

## 9. 等 Kris 拍板嘅決策點

1. **開唔開工**（本計劃整體）
2. **P0.2 1x2 回填**：批准（~4 天過夜跑）
3. **P0.3 AH 回填**：押後（我建議）定一併做（+20 天）
4. **軌道 A**：同步做（我建議）定唔使
5. **軌道 C 嘅 Grok/X 情報採集**：需要 Grok API key（你提供）；可後置

---

*附：OddHarvester smoke 數據 — `subagent_results/20261110-oh-odds-history-smoke.json`；報告 `reports/odds_history_smoke_report.md`；lessons commit `a358f06`*
