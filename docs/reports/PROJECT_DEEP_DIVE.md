# aifootballbets — 全項目深入了解報告

> 📌 2026-12-07（Duncan 撰寫，Kris 指示）。目的：一份以證據為本嘅項目事實基準，
> 令任何 agent 接手時唔使靠印象/記憶講嘢。**規則：每個事實附出處；核實唔到嘅寫「未能核實」。**
> 主要來源：git log（235 commits，2026-01-09 → 2026-12-04）、docs/project-state.md（11-07 核實版）、
> docs/lessons.md、docs/reports/{planning,coding,seo}/、ml_v0/ 各 report、MEMORY.md 日期條目、
> 本週（12-04~07）live 對話實驗。

═══════════════════════════════
1️⃣ 項目起源與時間線（git log 重建）
═══════════════════════════════

**第一代：v1 預測 app（2026-01-09 ~ 04-12）**
- 01-09 首批 commit（歷史數據 + requirements）
- 早期功能：history_data.csv 重訓模型（73.2% acc，f29a122）、lineups API（API-Football + FotMob，4e7eb2f）、
  Streamlit web 介面（fae7092，後刪 636cf58）、The Odds API 整合（0e6cd23）、injury API（c77f9c9）、
  LLM orchestration（a09b4a8）
- 02-03 月係開發高峰（03-08 一日 13 commits、03-16 一日 20 commits）：TakeData 爬蟲、root-first 重構（d261e99）
- 04-12 之後 v1 線靜止 —— v1 模型線冇被採納做正式策略（單純準確率導向，無 OOS/edge 框架）

**第二代：研究復活 + 分層基建（2026-10-26 ~ 11-09）**
- 10-26 起 repo 重新活躍（docs + layer2 T 系列）
- **Layer 1 數據地基**（sofascore-backfill Gen4，另一 repo/工作區）：SofaScore 全量 backfill
  15/16–25/26 + 26/27（project-state.md §1；唯一結構缺口 = Australia Cup 20/21 COVID 取消）
- **Layer 2 模型層 T1-T5**（10-28~31，全部有 artifact）：T1 Dixon-Coles 全 DB fit（51,969 場/858 隊/rho=+0.010）、
  T1.3 cup-round HA、T2 pi-ratings + 校準（isotonic/temperature/grouped-T）、T3 xG 特徵、T4 market blend、T5 pipeline
  （報告：docs/reports/coding/afb-layer2-*；⚠️ 2026-11-07 事故：Main Agent 曾誤稱「模型層未開工」— 其實早已完成）
- **T4 關鍵發現**（10-31）：market baseline RPS 0.20645，全部 blend 權重 w=0 最優 ⇒ 模型 v1 跑唔贏 de-vig 市場
- **Odds 數據工程**（11-05~07）：OddHarvester（security audit → Patchright → SLUGFIX，覆蓋 11→24 competitions）
  → CLV backfill Batch1+2（96,893 rows / 5,474 matches / 15 bookies）→ T9 CLV 基建（de-vig proportional+Shin、
  closing consensus 5,431 場，commit 526ca48）
- **T9b 模型重考**（11-07）：closing consensus 更銳利（RPS 0.19482）；模型全部 positive raw edge 但 ROI 全負
  = miscalibration 非 value；rolling-xG 特徵零增益
- **T10 AH 爬蟲**（11-07）：430,381 rows / 8,408 場 / 72 條 lines（afb-ah-scraper-tmp 容器，12GB——gateway 4GiB 裝唔落 chromium）
- **T11 AH 回測**（11-07）：market 仍贏但 AH 對模型友善 ~4.4×；isotonic 陷阱（average-view 軟線人人轉正）
- **T12/T12b/T12c 本金模擬**（11-08）：rule-B +5.77%（bootstrap 100% 路徑正但唔答 mean 真偽）；
  ⚠️ T12 第一版有 stake bug（per-unit 當美元，100 倍低估）— 已公開更正
- **T13 25/26 OOS**（11-08，決定性）：**rule-B 完全翻轉**（flat_pi −5.10% near-bankrupt）→ AH 模型-pick 線死亡；
  正面：零洩漏 OOS 紀律被證明有效
- **T14 落差分解**（11-09）：主因 = 評估配置 artifact（pi 狀態定義 + test-half-only）+ 2023 年頭 4 個月短暫正數後陰跌；
  三季 10,793 注 p=0.173 唔顯著

**第三代：賠率結構研究（2026-11-16 ~ 11-22）**
- H1 backtest 判死：「≥3 莊同步落價→跟注」29,667 注 ROI −13.1%（MEMORY.md 11-16）
- AH naive backtest 判死 + **2023 cliff 跨市場確認**（1x2+AH 34 萬注，跟/反天真方向都死）
- **S1 終局**（11-19）：唯一可執行候選 = BetInAsia @ 偏離 ≥1% 自己價執行，465 注 +9.31%
  （survive h8 +0.56%）；sharp 訊號×零售執行冇路（bet365 合併 −7.17%、Betfair −13.98%、共識價 +3.18% 薄）
- 11-22：sub2api 接入 Command Code Go 日（同本項目無直接關係，但同期基建）

**第四代：ML movement 線（2026-11-28 ~ 12-07，現行）**
- 11-28~12-01：AH→AH 研究計劃 v1.1（Kris 修訂：CatBoost 變動預測主軸 + VAR/Kalman 階梯 + 三鐵律，c092e1a/ba79d9f）
- 12-01~04：ml_v0 pipeline 落地（0bfc4dd）+ A×B 組合 + CatBoost final + 兩季 OOS（8b0f018）
- 12-04~07（本週 live 實驗，詳見 §3）：
  • A×B 桶狀組合判死（LL 0.6815 輸 direct 0.6425）
  • CatBoost G2 final：movement 增益統計顯著（+0.0022 LL，p≈0）但 EV>0 backtest −1.47%
  • oos_retrain-001：**重訓 CatBoost + EV≥8% @ bet365 = 兩季 OOS +6.41% / +8.51%（286 注）— 全項目唯一站得住**
  • 共識價重測（+5.94%/+3.93%，CI 包 0）→ anybook-t6h（+11.65%/+12.44%）→ stalequote 審計 →
    oddsrange 88 格（≥2.4 高賠率 +23.65%）→ highodds-calibration 裁定 **ARTIFACT 三連撤回**（詳見 §5）
  • E1（DC 結構殘差特徵餵 CatBoost）進行中（12-07 撰寫時）

═══════════════════════════════
2️⃣ 數據架構實況（已核實版）
═══════════════════════════════

**數據源（兩條腿，採集全部喺本機 host containers，⚠️ Jetson 冇份）**
- **SofaScore**：sofascore-backfill 管道（本工作區）— matches 賽程比分、match_incidents（事件時間線）、
  match_lineups、match_shotmap（xG）、match_statistics、**match_odds（SofaScore pre-match odds，
  45,798 場 / 87.4% 覆蓋，initial+current 兩點、分數格式、bookmaker 欄 NULL）**
- **OddsPortal**：OddHarvester 採集（本機，例：afb-ah-scraper-tmp 容器）—
  afb_odds_history_points（帶時間戳 movement points，~12M 行：AH ~10M + 1X2 ~1.7M）
  + afb_odds_snapshots（closing snapshots；source='oddsharvester_backfill' 697k rows / 11,797 場 + market_avg 聚合 282 行）

**DB 表清單（appdb，MySQL 8 容器 `mysql`，3306）**
- matches（52,361 場；無 home_team 名欄 — teams 由 teams 表 join）
- match_incidents（777k rows / 49,483 場 = 94.5% 覆蓋；minute 欄齊 = 事件時間線；
  substitution 327k / card 176k / period 137k / goal 136k / VAR 1.2k）
- match_lineups（46,440 場 = 88.7%）/ match_shotmap（766k rows / 30,339 場 = 57.9%）
- match_statistics（12,364 場 = 23.6%）/ match_player_stats（479 場，稀）
- match_odds（SofaScore odds，406k rows / 45,798 場；⚠️ bookmaker_id/name 全 NULL；
  ⚠️ 1X2 selection 係 '1','X','2'，有 94 行 hover-era 'Home/Draw/Away'）
- afb_odds_history_points（OddHarvester movement；⚠️ 1X2 selection 係 'home/draw/away'，AH 係 'home'/'away'；
  AH line 標籤 = home 觀點；(home,L) 與 (away,L) 同 line string 係互補盤）
- afb_odds_snapshots（⚠️ 1X2 有 per-book 行但 selection 係 '1/X/2'；**AH 只有 bookmaker='average' 聚合行，
  冇 per-book**；market_key 係 '1X2' 同 'AH −0.25' 呢種格式）
- afb_team_rolling_xg（21K rows）/ afb_state / v_match_*_fixed views
- bookmaker_map.json（ml_v0/）：anon book_N → 真名（由 OddsPortal logo id 解析）；
  ⚠️ named key 係 anon key 子集，dedupe 時 anon 為準；唔知嘅 book_N 要去 /bookmakers/ 頁對 logo

**覆蓋率實數（12-05~07 實測）**
- 總數 52,361 場
- 賠率（任一點）：18,963 = 36.2%（聯合全部 book；瓶頸係爬蟲場次選擇唔係 book 數）
- 時間線深度：≥2 點 100% of covered；≥3 點 46.7%；≥5 點 5.5%；≥10 點 0.14%；平均 max 3.1 點
- 事件時間線（SofaScore）：94.5% ✓；lineups 88.7%；shotmap 57.9%（大五聯 100%、UCL 77-82%、
  Emperor's Cup 0%）；statistics 23.6%
- SofaScore odds：87.4%（initial+current 兩點，無時間戳，無 movement）
-逐年賠率覆蓋：15/16~22/23 約 23-35%；23/24 56%；24/25 57%；25/26 66%；26/27 0（未爬）
- 聯賽：Serie A 56.6% / PL 55.3% / La Liga 50.0% 最高；Coupe de France 0.3% / DFB Pokal 1.4% 幾乎零

═══════════════════════════════
3️⃣ 研究主線與結局（一句結論 + 日期）
═══════════════════════════════

- ❌ v1 準確率模型（01~04 月）：73.2% acc 但無 OOS/edge 框架，未被採納
- ❌ H1「≥3 莊同步落價」跟注（11-16）：−13.1%，年年負
- ❌ AH naive backtest（11-16）：−13.8%；**2023 cliff** = 跨市場結構改變
- ❌ T12c rule-B +5.77%（11-08）：T13 25/26 OOS **−5.10% 翻轉**（11-08）；T14 分解 = 配置 artifact + 短暫正數
- ✅→❌ S1 bookmerge BIA（11-19）：+9.31% 唯一候選，但需 broker 戶口 + 多重比較風險；其後未再推進（被 movement 線取代焦點）
- ❌ 統計模型直用（T1/T2，10-31）：DC 1X2 準確率 49.6%，RPS 輸市場；T4 blend w=0 最優（44 權重全敗）
- ❌ T9b（11-07）：closing consensus 更銳利，模型 miscalibration 非 value
- ❌ 高賠率 ≥2.4（12-07）：ARTIFACT — naive +23.65% → 5min-lag −9.05%（edge 反轉）+ calibration slope <<1
- ❌ any-book best-price（12-05~06）：+12.14% → 5min-lag +3.74%；升級候選判決其後撤回（calibration 同因）
- ⚠️ 共識中位數（12-05）：+5.94%/+3.93% 同向正但 CI 包 0 — 「有希望需持續驗證」
- ✅ **唯一存活：bet365 EV≥8% 版**（oos_retrain-001，12-04）：重訓 CatBoost G2（fit ≤2024-06-30、
  500/4/10、seed 20261125）+ bet365 單莊 + 排除高 half 風險 + min_odds 1.5 + flat 100
  → OOS1 133 注 +6.41% → OOS2 153 注 +8.51%（一注不改）；top5 組合 OOS2 全部正（+4.0~+9.36%）
- ⏳ E1（12-07 進行中）：DC 結構殘差特徵（ΔP(m=0/1)、λ 背離、模型-vs-市場分歧）餵 CatBoost；
  E1a binary 歸因特徵效應、E1b MultiClass+外折校準歸因架構效應

═══════════════════════════════
4️⃣ 關聯項目清單
═══════════════════════════════

- **sofascore-backfill**（/root/.openclaw/workspace/sofascore-backfill）：SofaScore 全量採集管道
  （Gen4 架構、proxy pool、phaseA-F、事件/lineups/shotmap/odds initial+current）；產出直接入 appdb
- **OddHarvester**（OddPortal 採集器，oddsharvester-ops 技能 + repo）：security-audited、Patchright 遷移、
  movement-history API replay、AH backfill（afb-ah-scraper-tmp 容器 12GB）；本機跑
- **sub2api / NV pool / Strata**：模型推理基建（同本項目無數據關係，只係 OpenClaw 附近嘅 infra）
- **Jetson**：⚠️ 同本項目無關（Main Agent 12-07 誤稱已更正）
- **MEMORY.md / memory/*.md**：歷史紀錄層 — 11-16/11-19/11-22 等日期條目係第三代嘅原始紀錄

═══════════════════════════════
5️⃣ ⚠️ 常見誤區清單（Main Agent 實際犯過 + repo 易錯位）
═══════════════════════════════

**A. Main Agent 已犯（有案底，勿重犯）**
1. 11-07「xG 缺教材」— 實查 DB：match_shotmap 766K rows 齊全（lessons.md 事故 1）
2. 11-07「模型層未開工」— 實查：T1-T13 早已完成（lessons.md 事故 2）
3. 11-07「校準層漏咗」— 實查：T2 calibration 已做（lessons.md 事故 3）
4. 12-05「AH snapshots 有 per-book 行」— 實查：AH 只有 'average' 聚合行；1X2 selection 係 '1/X/2'
5. 12-07「OddsPortal 採集喺 Jetson」— 更正：本機 containers；Jetson 同項目無關
6. 12-06 第一版 stalequote 審計審錯注單集（3,522 vs 2,538）— 三次迭代先重現正確注單
7. 12-04 18:01 訊息將「CatBoost EV>0 研究線（−1.47%）」同「OOS 驗證交易規則（EV≥8%，+8.51%）」撈亂
   — 研究閾值 ≠ 交易規則，講策略前必讀 canonical report
8. 12-06 對作廢版審計（紅燈判讀）基於錯注單集 — 已被正式版修訂

**B. repo 結構易錯位**
1. MySQL 保留字：'over' 唔可以做 alias（要用 ovr）
2. match_odds 值係英式分數（5/4）；bookmaker 欄 NULL（未 parse）
3. bookmaker_map.json：anon book_N 為準；named 係子集；junk key（賠率字串）同 'average' 要排除
4. matches 表冇隊名欄 — 要 join teams；competitions join 要 competition_id
5. 1X2 兩種 selection 格式並存（'1/X/2' API-era vs 'home/draw/away' hover-era）
6. match_id 類型：matches BIGINT vs points/snapshots VARCHAR — join 用 str()
7. AH line 語義：per-selection 觀點 — away 收 +0.25 嘅價存喺 away/'−0.25'；
   (home,L)/(away,L) 同 line string 係互補盤（1/o1+1/o2 ≈ 1.00-1.06）
8. 凍結命名：DC frozen 2023-02-16（T11/T13 口徑）vs ML 線 fit cutoff 2024-06-30 — 兩條線唔同 cutoff 唔好撈

**C. 方法論鐵律（docs/lessons.md 全文有效）**
1. Walk-forward 零洩漏；2. 準確率 ≠ edge（真 KPI = CLV）；3. de-vig 先計 CLV；
4. 未校準概率 + Kelly = 破產；5. DB 寫入 backup 先行；6. INSERT IGNORE 冪等（line="" 唔係 NULL）；
7. 未驗證唔落真錢（HK 法律紅線，repo 刻意唔做執行層）；8. **講數據有冇必查 DB**，唔准跟報告/印象；
9. **naive best-price ROI 必須過 5min-lag 重定價 + calibration-by-odds + 注單重現檢查先算數**
（12-05~07 三連撤回教訓）

═══════════════════════════════
6️⃣ 而家嘅狀態（12-07 04:22）
═══════════════════════════════

- 進行中：E1 DC 特徵實驗（coding agent）
- 等 Kris 拍板：bet365 EV≥8% 版 26/27 paper-trade（唯一存活路線）
- 未 push git 報告：consensus_retest、anybook_t6h、stalequote_audit、oddsrange_power、
  highodds_calibration、AH_to_AH 計劃系列
- 舊 carry-over：Robotcar MCU USB / Razer mic、router port forward、8080/9090 收 forward、
  Cloudflare token rotate、RDP 最後一跳（同本 repo 無關，屬 host 層）
