# AH → AH：兩階段預測研究計劃 v0

> 任務：ah-ah-plan-001（Kris 19:29 規格）｜作者：Forge｜只讀審計＋規劃，零 code 改動、零 DB 寫入、零訓練
> 審計數據：`ml_v0/audit_ah025_coverage.json`（本計劃所有覆蓋數字嘅來源，生成 2026-11-19）

---

## 0. 五行總覽（架構 + 最大風險）

1. **架構**：Model A 用 T−6h 前已知資料預測「T−6h → T−1h 市場走勢」四類機率（大跌/小跌/持平/升）→ Model B 用歷史真走勢學每類走勢下主隊 −0.25 線嘅全贏/半輸/全輸結算機率 → A×B 加總成最終結算機率，再對各莊 T−6h 實際報價紙上回測。
2. **最大風險（數據）**：API-era AH 快照唔係連續時間序列 — 實測 per-(match,book,sel) 係 1–16 個稀疏點（n=2 佔主導，多 session 擷取各記 opening+current），「T−6h 狀態」實際上多數係幾日前嘅 session 開市價，「T−1h 狀態」實際上係收市價（約 T−1～22 分鐘）— 兩時點語義必須如實定義做 last-quote≤T，唔係真 6h/1h 市場狀態。
3. **最大風險（方法）**：T12→T13 已證明 in-window bootstrap 100% 正 ≠ 真 edge（25/26 OOS 全翻轉），本計劃嘅 70/30 切分若唔鎖死測試段、好容易重演「window 運氣當 edge」。
4. **最大風險（結論）**：就算 A→B 機率比 Direct 準，都唔代表有可執行 edge — T12c 已證明 +5.77% 食唔起 HKJC 級抽水，本計劃唔承諾正 ROI，只承諾資訊增益量度。
5. **覆蓋基線（已審計）**：主隊 −0.25 有 274,883 rows / 18,654 場（100% API-era），**18,214 場同時具備可量度走勢 + 完場比分（97.7%）**，14/17 間 canonical 書有數據 — 樣本規模足夠做第一輪，唔需要收新數據。

---

## 1. 研究目標（照 Kris 規格）

- 只研究 AH，唔用 1X2。V1 鎖死「主隊 −0.25」（selection='home', line='-0.25'）。
- 預測時點 T−6h（用嗰刻或之前已知資料），量度時點 T−1h（市場走勢）。
- Model A：預測走勢四分類（大跌/小跌/持平/升）。Model B：歷史真走勢 → 結算機率（全贏/半輸/全輸）。B 唔用 A 估出嘅歷史走勢訓練（用真走勢）。
- 最終：P(結算 k) = Σ_s P_A(s) × P_B(k | s)。回測用各莊 T−6h 實際報價逐間計，唔假設 HKJC，唔將共識價當成交價。

## 2. 已核實資料（只讀審計，2026-11-19 實測）

### 2.1 核心覆蓋（來源：`ml_v0/audit_ah025_coverage.json` + 實時 SQL）

| 項目 | 實測值 |
|---|---|
| AH home −0.25 rows（afb_odds_history_points，API-era） | 274,883 |
| 有 −0.25 home 報價嘅場次 | **18,654** |
| kickoff 可建（match_date+match_time；缺 time 用 12:00 fallback） | 18,654（僅 3 場 fallback） |
| 有完場比分 | 18,638 |
| 至少一間書 T−6h 前有報價 | 18,225（97.7%） |
| 至少一間書 T−1h 前有報價 | 18,252 |
| **可量度走勢（同書兩時點都有）** | **18,225（97.7%）** |
| **label_ok（可量度 + 有比分）** | **18,214** |

### 2.2 Per-book 覆蓋（n_both = 同書兩時點都可量度嘅場次；canonical key 照 bookmaker_map.json）

| canonical | 名 | matches | n_both | 備註 |
|---|---|---|---|---|
| book_16 | bet365 | 17,514 | 16,864 | 覆蓋王 |
| book_417 | 1xBet | 15,502 | 14,891 | |
| book_44 | Betfair Exchange | 15,605 | 14,815 | 價格結構 = back 側 fixed odds（已驗證） |
| book_500 | 22Bet | 12,173 | 11,462 | |
| book_575 | **BetInAsia（BIA）** | 8,961 | 8,191 | sharp 書 |
| book_550 | GGBET | 8,403 | 8,138 | |
| book_43 | Betsson | 8,028 | 7,276 | |
| book_27 | 888sport | 4,484 | 3,826 | |
| book_899 | Cloudbet | 3,153 | 3,112 | |
| book_909 | Bets.io | 3,016 | 2,940 | |
| book_1011 | Megapari | 2,659 | 2,643 | |
| book_573 | Melbet | 2,409 | 2,083 | |
| book_997 | Stake.com | 1,986 | 1,943 | |
| book_1193 | Rainbet | 467 | 464 | <300 場門檻以上 |
| book_3 | bet-at-home | 0 | 0 | **無 −0.25 home 報價**（18,008 場總覆蓋但呢條線零） |
| book_911 | Betfury | 0 | 0 | 同上 |
| book_1015 | Roobet | 0 | 0 | 同上 |

- **14/17 間有 −0.25 home 數據**；bet-at-home/Betfury/Roobet 三間唔引呢條線（唔好作佢哋有）。
- 目標平台（HKJC 等）T−6h 報價：**DB 完全冇** — 待確認（要外部數據源；第一輪用 14 間 canonical books 做紙上執行平台）。

### 2.3 按季覆蓋（label_ok）

11 季齊（2015/16 → 2025/26）：n 由 936（2019/20）到 2,758（2024/25）；label_ok 每季 1,155–2,750。2023/24 起每季 ~2,700 場（API-era 密度提升）。季切詳見 audit JSON `by_season`。

### 2.4 數據質量審計

| 檢查 | 結果 | 影響 |
|---|---|---|
| 精確重複（match,book,ts 同值多行） | 1,463 組（~0.5%） | 每組留一行（anon 優先），其餘丟 — 寫入 ticket 規格 |
| 賠率格式 | 十進制（min 1.00 / max 147.5 / avg 2.25） | 全贏淨收益 = odds − 1；HKJC 港賠換算係後話 |
| line 格式 | 乾淨十進制字串（'-0.25' 等） | 直接 CAST DECIMAL(6,2) 比對 |
| is_opening 旗標 | 50.0%（137,427/274,883） | ⚠️ 係「擷取 session 起點」標記，唔係市場真開市（見 2.5） |
| 時區 | ts 同 matches.match_date/match_time 同一儲存基準（樣本：quotes 15:38–15:59 vs kickoff 16:00，一致性合理） | 待確認：ts 嘅 UTC 對齊要喺 ticket T2 抽國際場樣本核實 |
| 主客方向 | selection='home' + line 負值 = 主讓；audit 全用呢個組合 | 無發現翻轉；ticket T2 加 side-swap 檢查（T11 有 `_ah_side` guard 先例） |
| 新鮮度 | 收市點集中 kickoff 前 1–22 分鐘（兩個樣本場實測） | 「T−1h 狀態」實際 = last-quote≤T−1h ≈ 收市價（見 2.5 語義） |
| canonical vs hover-era | afb_odds_history_points 100% API-era（5 run_id：phaseB 10,580 場 / tier1 4,539 / retry 3,653 / blockfix2 11 / pilot 4） | hover-era（afb_odds_snapshots，430K rows average-view closing-only）**唔可以**用嚟量走勢（無 per-book、無時間序列）— 只可做對照 |

### 2.5 ⚠️ 關鍵數據現實：快照結構（審計最大發現）

- per-(match, book, sel) quote 點數分佈：**n=2 佔 75,339 組（主導）**、n=4 有 25,821 組、長尾 3–16 點。
- 實抽樣本（match 13980058，13 間書）：**每間書啱啱 2 點** — 早點（T−14d~T−6d）+ 收市點（T−1~22 分鐘）。
- 實抽樣本（match 10002537，n=4）：兩個擷取 session，每 session 記 (session 開市價 is_opening=1, session 當時價 is_opening=0)；session 開市價 3.45 → 1.35 大跳 = 線/邊重報價，is_opening 語義已被 session 重置污染。
- **結論**：呢個唔係連續 tick 序列。兩時點取價必須用 **last-quote ≤ T 語義**：
  - T−6h 狀態 = 該書 last quote ≤ kickoff−6h（多數情況 = 第二個 session 嘅開市價，約 T−5d~T−10d，或唯一 session 嘅開市價）
  - T−1h 狀態 = 該書 last quote ≤ kickoff−1h（多數情況 = 收市價，約 T−1~22 分鐘）
  - 走勢 = 兩者差 — 實際跨度係「數日前 → 收市」，唔係字面 6h→1h。計劃內全部叫 **P（pre，T−6h 前最後報價）** 同 **C（close，T−1h 前最後報價）**，如實標明時間跨度。
- 影響：Model A 嘅「6h 動量」特徵（30m/1h/3h 動量）**喺現有數據多數場做唔到**（中間冇點）— A0 動量特徵要改為「P 報價年齡」「session 數」「session 內變幅」等可運算替代，或者降級為結構特徵。

### 2.6 走勢定義（真實市場變幅，照 Kris 規格）

- 對每場、每個 outcome 方向（V1 = 主隊 −0.25 嘅 home 邊）、同線：**逐間書**分別計 `C水位 − P水位`（同一間書兩時點都有價先計；唔准 A 批書嘅中位數減 B 批書嘅中位數）。
- 再取**中位數**做該場嘅走勢值；同時記：有幾多間書可量度、跨書分歧（IQR）。
- 分類（訓練段訂 thresholds，唔准事後）：
  - 大跌 / 小跌：水位變幅 ≤ −t2 / (−t2, −t1]（水位跌 = odds 變細 = 概率升）
  - 持平：(−t1, +t1)
  - 升：>+t1
  - t1/t2 喺訓練段用分位數或 grid 訂，鎖死後應用測試段
- **轉盤（line change）同 −0.25 缺報分開處理**：V1 只睇同線（−0.25）；轉盤場（該書喺 C 時點 −0.25 冇價但有其他線）記 `line_moved` 旗標，唔當走勢樣本；完全缺報記 `no_quote_C`。報告必須列出三類各幾多場（label-loss 會計），唔准靜靜掉走。
- 驗證方法（ticket 內鎖死）：`1h水位 − 6h水位` 嘅單位係 odds 差（十進制），唔係概率差；兩個都報，但主標籤用 odds 差（跟 Kris 規格「水位」字眼）。

## 3. 已核實 vs 待確認 vs V1 可行性

### 已核實（有 audit 數字）
- 18,214 場 label_ok 樣本（11 季、14 書、每季 ≥910）
- 14 間書兩時點覆蓋表（上面 2.2）
- 快照結構（2.5）、重複率、odds 格式、line 格式
- 結算器：`scripts/backtest_t11_ah.py` 有 quarter-line 結算 + 單元測試鎖死（重用前必須重跑測試 — T12 stake bug 教訓）
- DC/pi 模型基建：`afb_team_rolling_xg` 21K rows、DC walk-forward 框架（T1）、pi as-of（T13 紀律）

### 待確認（audit 未覆蓋，唔好作）
- ts 時區對齊（UTC 對國際場 kickoff 嘅正確性）— 抽跨時區樣本核實
- n=4+ 組嘅 session 結構全貌（兩 session 嘅間隔分佈、session 內變幅可行性）
- 1,463 組精確重複嘅成因（同價重複 vs 衝突值）— 影響取哪一行
- 主隊 −0.25 之外，away 邊同其他線嘅覆蓋（V1 唔需要，但 Phase 2 擴展要）
- 14 間書以外嘅執行平台（HKJC 級）T−6h 報價來源 — 現有 DB 零覆蓋
- 聯賽維度嘅深線/淺線結構喺 −0.25 子集嘅再確認（T11 用嘅係每場主線，唔係固定 −0.25）

### V1 即做（有數據有基建）
- 覆蓋樣本表（18,214 場嘅 per-(match,book) P/C 價 + 走勢標籤 + 結算）
- Model A0/A1（L2 多分類 Logistic + CatBoost challenger + Ridge 對照）
- Model B v0 分組表 + B v1 正則化 Logistic
- A×B 加總 + Direct/AB/Oracle 三組對比 + haircut 敏感度
- 全部喺 70/30 時間切框架內

### V1 唔可以即做（缺數據或未驗證）
- 30m/1h/3h 動量特徵（數據唔支持 — 見 2.5；要真 tick 數據先可行）
- 天氣/傷停/正選預測（match_lineups 有但 T−6h 前可取得性未驗證；傷停數據 DB 冇）
- HKJC 或任何目標平台 T−6h 實價回測（DB 零覆蓋）
- 距離/海拔（無可靠資料）
- 任何「市場會追 sharp」嘅設計假設（已由 cc-clean 系列實測否定：gap-closure 中位 0、21-23% 先向 sharp 靠）

## 4. Model A：逐組加因素

**特徵字典（v0；全部標來源/計法/最早可用時間/缺值處理）**

| # | Feature | 來源 | 計法 | 最早可用 | 缺值處理 | 組 |
|---|---|---|---|---|---|---|
| F1 | P 水位（起始） | 每書 last≤T−6h | 十進制 odds；跨書中位數 + 該書偏離 | T−6h | 無 P 書 → 剔除該（場,書） | A0 |
| F2 | 跨莊分歧 | 同上 | 各書 P 水位 IQR / std | T−6h | 單書場 → 缺 | A0 |
| F3 | P 報價年齡 | 同上 | kickoff − quote_ts（小時） | T−6h | 無 | A0 |
| F4 | 可用書數 | audit | 該場有 P 報價嘅書數 | T−6h | 無 | A0 |
| F5 | session 內變幅 | canon series | 最後 session 內（open→close-at-session）變幅 | T−6h | n=2 場 = 0 | A0 |
| F6 | 跌水書比例 | 同上 | session 內變細嘅書 / 可量度書 | T−6h | 無 | A0 |
| F7 | 主盤轉線旗標 | history_points 其他線 | 該書 −0.25 → 0/±0.5 嘅最近轉換 | T−6h | 無轉換 = 0 | A0 |
| F8 | 聯賽 one-hot（top-N） | matches+competitions | 類別 | 賽前 | 其他=OTHER | A1 |
| F9 | 中立場旗標 | matches（venue 欄位有就用，唔准作） | 0/1 | 賽前 | 缺=0 | A1 |
| F10 | Elo / DC 評分差 | repo 既有（T1 DC、pi） | as-of 評分差 | 賽前 | 新隊=中性 | A1 |
| F11 | rolling xG 差 | afb_team_rolling_xg（21K rows） | for−against 差 | 賽前 | n_history<3 → 缺（T9b 口徑） | A1 |
| F12 | 休息日/賽程密度 | matches（同隊前 N 場日期差） | 天數 | 賽前 | 缺=均值 | A1 |
| F13 | 歷史正選次數/分鐘（近5場） | match_lineups（視圖） | 計數 | 賽前（舊場） | 缺=0 + has_lineup 旗標 | A2 |
| F14 | 正選重疊度 | match_lineups | 舊場正選集合重疊率 | 賽前 | 缺=0 | A2 |
| F15 | 賽前預報/傷停/停賽 | 外部（未有） | — | T−6h 前可證 | — | A3（V1 唔做） |

⚠️ 原規格嘅「同線 30m/1h/3h 動量」喺 2.5 現實下不可運算 — 已由 F3/F5/F6 替代（如實標明差異）。F13/F14 嘅「進階版」（舊場最終名單標籤 → 新場正選概率）列 Phase 2；**唔准**將本場 T−6h 未公布名單入 A、唔准由缺席反推受傷。

**模型規格**：
- 主模型：L2 多分類 Logistic（走勢四類；class_weight 平衡可選，訓練段訂）
- Challenger：CatBoost（同特徵同切分）
- 對照：Ridge 迴歸（連續變幅，MSE/MAE）
- 比較順序：先逐組加因素（A0 → A0+A1 → +A2），後換算法 — 唔准兩樣一齊換
- A 嘅 KPI：multiclass log loss + 每類校準（reliability curve + ECE）；Ridge 比 |變幅誤差|

## 5. Model B 同最終機率

- **B v0（分組表）**：按真走勢類 × P 水位桶（訓練段訂）分組，報每組 n、全贏/半輸/全輸比例。小組（n<30）標「觀察唔足」。
- **B v1**：正則化多分類 Logistic（輸入 = 真走勢類 + A1 賽前背景共用子集；標籤 = 主隊 −0.25 真結算）。A、B 共用背景清單要明列，避免撈亂條件。
- **加總**：P(k) = Σ_s P_A(s) × P_B(k | s)。細數字例子（計劃內示範 + 驗證 Σ=100%）：
  - 例：P_A(大跌)=0.2, P_A(小跌)=0.3, P_A(持平)=0.3, P_A(升)=0.2；B：大跌→全贏 0.55/半 0.25/全 0.20；小跌→0.45/0.30/0.25；持平→0.40/0.30/0.30；升→0.35/0.25/0.40
  - P(全贏) = 0.2×0.55 + 0.3×0.45 + 0.3×0.40 + 0.2×0.35 = 0.44；P(半輸) = 0.2×0.25+0.3×0.30+0.3×0.30+0.2×0.25 = 0.28；P(全輸) = 0.2×0.20+0.3×0.25+0.3×0.30+0.2×0.40 = 0.28 → Σ = 1.00 ✓
- **回測**：主隊 −0.25；全贏淨收益 = C 時港賠 − 1（十進制同淨收益互換要單元測試鎖死）；半輸 = −0.5 unit；全輸 = −1 unit。**重用 `backtest_t11_ah.py` 結算器前必重跑其單元測試**（T12 stake 100 倍教訓）。

## 6. 驗證規格（70/30 時間切 + 三組對比）

- 按比賽時間排：前 70% 訓練 + walk-forward 調參/訂 thresholds；後 30% 鎖定測試。**同場所有快照留同一邊**。
- 若後 30% 曾用嚟揀策略/莊家（歷史對照），明確標「歷史對照」，唔准叫盲測。
- 三組（同一批合資格場）：
  - **Direct**：只用 T−6h 已知資料直接估結算（基線）
  - **A→B**：A 走勢機率 × B 情境結算率加總
  - **Oracle**：真 T−1h 走勢餵 B（事後診斷，唔計入策略成績）
- 報告：A 走勢分類成績（log loss/混淆矩陣）、B 及整體結算 log loss + 校準、ROI 逐平台（固定注、注數、總淨 units、bootstrap 區間）、按季 + 2023-08 前後 + 莊家覆蓋分組診斷。
- **唔准**：睇完後 30% 再返轉頭調 thresholds/平台/書單。
- 解讀規則（寫死）：Oracle 有增益但 A→B 冇 = 走勢有資訊但唔能提早用；A→B 機率準過 Direct 但 ROI 冇改善 = 唔宣稱可執行 edge。

## 7. 實驗矩陣 + go/no-go

| 實驗 | 輸入 | 產物 | 判準 |
|---|---|---|---|
| E1 覆蓋樣本表 | audit + history_points | per-(match,book) P/C 表 + 標籤 + 結算 | label 行數 ≥ 18,000；三類缺報會計齊 |
| E2 Model A0 | E1 表 | A0 走勢分類 | log loss < 多數類基線 |
| E3 Model A1/A2 | E2 + 背景特徵 | 逐組增益表 | 每組加因素 log loss 改善 ≥0（測試段） |
| E4 Model B | E1 表 + 真走勢 | B v0 表 + B v1 | B log loss < 結算基線（全體比例） |
| E5 A×B vs Direct vs Oracle | E3+E4 | 三組 ROI/log loss/校準 | Oracle−Direct 增益量化；A→B vs Direct 差異 |
| E6 haircut 敏感度 | E5 | h∈{0,2,4,6,8}% ROI 曲線 | 如實報告（預期：好薄） |

**go/no-go（訂死）**：E5 測試段 A→B 結算 log loss 顯著好過 Direct（>= 一個 bootstrap 顯著門檻）→ go Phase 2（擴展線/邊/特徵）；否則 → no-go，如實記錄。ROI 正負唔係 go/no-go 條件（只報告）。

## 8. Tickets（可逐張執行）

| # | Ticket | 依賴 | 輸入 | 產物 | 驗收 |
|---|---|---|---|---|---|
| T-A | 覆蓋樣本表 builder | 本計劃 | history_points（keyset 分頁）、matches | `ml_v0/build_ah025_sample.py` → parquet/jsonl（per-(match,book) P/C + 走勢標籤 + 結算 + 缺報會計） | 行數 ≈18,214 場對賬；重複 dedup 規則生效；單元測試：結算 quarter-line 規則（重用 backtest_t11_ah.py 測試）全綠 |
| T-B | 走勢 thresholds + 標籤 | T-A | 訓練段 | thresholds 鎖死文檔 + 標籤分佈報告 | 分佈合理（無 99% 單類）； thresholds 只由訓練段計出 |
| T-C | Model A0 | T-B | 樣本表 | A0 模型 + 校準曲線 | log loss < 多數類基線；缺值處理文檔化 |
| T-D | Model A1/A2 | T-C | + 背景 | 逐組增益表 | 每組淨改善報告（正負如實） |
| T-E | Model B | T-B | 真走勢 + 背景 | B v0 表 + B v1 | 小組 n<30 標記；log loss 報告 |
| T-F | A×B + 三組對比 | T-D+T-E | — | Direct/AB/Oracle 對比報告 + 細數字例子 | Σ=100% 驗證；Oracle 唔入策略成績 |
| T-G | haircut + 平台回測 | T-F | 各書 T−6h 價 | 逐平台 ROI 表 | 固定注 + bootstrap 區間；量綱 sanity check（T12 教訓） |

**repo 可重用**：`scripts/backtest_t11_ah.py`（AH quarter-line 結算器 + 單元測試）、`afb_team_rolling_xg`（F11）、T1 DC walk-forward 框架、`ml_v0/audit_ah025_coverage.py`（本審計，T-A 嘅原型）、`ml_v0/bookmaker_map.json`。

## 9. 建議第一張 ticket

**T-A 覆蓋樣本表 builder** — 唔係 train CatBoost。理由：全部下游（thresholds/模型/回測）依賴一張乾淨、可對賬嘅 per-(match,book) P/C 樣本表；本審計已證明 18,214 場 label_ok 可即時生成，但重複 dedup、缺報三類會計、session 語義、結算單元測試必須先鎖死，否則重演 T12/T13 嘅量綱同 window 教訓。

## 10. 待確認清單（呈報 Kris）

1. 原 17,831 條 phaseB match list 檔案已搵唔返 — 394 條 unresolved 截斷 link 要唔要追（需重造 list）
2. ts 時區對齊（跨時區樣本核實）
3. n=4+ session 結構全貌（session 間隔分佈）
4. 1,463 組精確重複成因
5. 目標平台（HKJC 級）T−6h 報價來源 — 現有 DB 零覆蓋，要外部數據先可以做真平台回測
6. away 邊 / 其他線擴展（Phase 2）
