# E1 報告：Dixon-Coles 結構特徵餵 CatBoost（20261207-ah-dc-features-e1-001）

任務：驗證「統計模型結構特徵」對現有 CatBoost 有無淨增益。E1a（binary 架構 + DC 特徵）與 E1b（MultiClass W/D/L 架構）分開判決。

## 0. DC 特徵引擎（交付物）

`ml_v0/build_dc_features_e1.py`（v3 重寫版）→ `ml_v0/ah_dc_features.jsonl`（99,565 rows，81,706 全 6 特徵，總耗時 344s）。

**重要 spec 偏差（如實申報）**：spec 原定 DC 用「滾動加權 xG」fit。實作時發現 shotmap xG 有 60% 缺失（463,401/766,488 rows NULL/0），rounded-xG 作 target 會令 MLE 退化（λ→0、NLL→0，v2 實測 refit 0.2s 假收斂）。改用 **實際入球**（matches.home_score/away_score，DC 標準做法）fit；xG 只用於 lam_div 特徵（rolling λ_goals − λ_xG，僅計有 xG 場次）。六個特徵語義不變：

1. `dP_DC_draw` = P_DC(m=0) − P_Pois(m=0)
2. `dP_DC_m1` = P_DC(m=1) − P_Pois(m=1)
3. `lam_div_home` / 4. `lam_div_away`（終結背離）
5. `dc_pcover_minus_market`（DC P(cover −0.25) − bet365 T-6h 去水隱含）
6. `dc_pdraw`

Walk-forward as-of：140 個 30 日間距 refit（2015-04 → 2026-09），warm start，log 空間參數 + 解析梯度（bincount），L-BFGS-B bounds 防參數爆走。指數衰減 ξ=0.0065/日。**嚴禁 raw λ 入模 — 照辦**（只有 6 個衍生特徵）。

工程教訓（重寫過程）：
- pace gate 最初把一次性 DB fetch（~7 分鐘）計入 130-refit 外推 → 誤判 191 分鐘；修正為 fit-only 外推（實測 140 refits ≈ 6 分鐘，全流程 344s ≪ 2 小時預算）
- tau 負值 clip 後 gradient 未 mask → L-BFGS-B 全程 nit=0 假 fit；加 `valid` mask + bounds 修復
- NLL 恆常 3509.8 係指數加權正確結果（有效樣本 ≈1850），唔係退化

## 1. E1a：binary 架構 + DC 特徵（`build_dc_e1a.py` → `dc_e1a_report.json`）

Protocol：CatBoost 凍結 500/4/10、seed 20261125；fit ≤2024-06-30（53,302 rows）；OOS1 = 24/25（18,755）；OOS2 = 25/26（27,508）一注不改。Control = oos_retrain-001 8 特徵原版重跑（**control OOS2 ROI +8.51%、153 注，逐位重現 oos_retrain-001 ✓**）。

| 指標 | Control (8 特徵) | Treat (+6 DC) |
|---|---|---|
| OOS1 LL | 0.6298 | 0.6285 |
| OOS2 LL | 0.6449 | 0.6463 |
| OOS2 ROI（frozen combo EV≥8% bet365） | **+8.51%**（153 注） | +5.88%（167 注） |

Paired bootstrap（10k）：
- OOS1 LL diff（treat−control）：−0.00127 [−0.00196, −0.00059] — OOS1 顯著改善 ✓
- **OOS2 LL diff：+0.00147 [+0.00072, +0.00221] — OOS2 顯著惡化 ✗**
- OOS2 ROI：treat 比 control 差 2.63pp（153→167 注，組合組成改變）

**E1a 判決：不採用。** DC 特徵喺 OOS1 有統計顯著 LL 改善，但 OOS2 一注不改反轉為顯著惡化 + ROI 差 2.63pp。兩個 pre-registered 採用條件都唔達標（LL 增益方向錯、ROI 差過 control）。OOS1 改善唔能外推——同 88 格教訓一致。

## 2. E1b：MultiClass W/D/L 架構（`build_dc_e1b.py` → `dc_e1b_report.json`）

Protocol：CatBoost MultiClass 3-class（W/D/L，labels 由 home −0.25 settlement 1:1 映射：win→W、half_loss→D、full_loss→L）、凍結 500/4/10、seed 20261125、fit ≤2024-06-30。校準層喺 OOS1 擬合（raw / Temperature / Platt 三選一，按 OOS1 NLL）— 兩臂都選咗 **Platt**。EV 精確版：EV = P_w×O + 0.5×P_d − 1；回報：W→O−1、D→−0.5、L→−1。Frozen combo：EV≥8%、bet365、flat100、排除 P_d>0.25、min_odds 1.5。

| 指標 | Control (8 特徵) | Treat (+6 DC) |
|---|---|---|
| OOS1 NLL（Platt 後） | 0.9877 | 0.9873 |
| OOS2 NLL（Platt 後） | 1.0019 | 1.0016 |
| OOS1 ROI（frozen combo） | +2.33%（117 注） | +1.21%（107 注） |
| OOS2 ROI（frozen combo，一注不改） | **−1.90%**（140 注） | −2.34%（122 注） |

Paired bootstrap（10k）：OOS2 NLL diff（treat−control）= −0.00037 [−0.00083, +0.00009] — **CI 包 0**，方向勉強向 treat 但唔顯著。

**E1b 判決：不採用。** 兩個採用條件都唔達標（NLL gain CI 包 0；ROI −2.34% 差過 −1.90%）。

**架構層面附帶發現（exploratory，唔係 pre-registered 判決）**：MultiClass + 精確 EV 架構本身（連 control 無 DC 都係）OOS2 ROI −1.90%，遠差過 binary 架構 + B-table half-ratio 嘅 +8.51%。喺呢個 dataset 上，3-class W/D/L 概率 + 精確 EV 揀注唔及 binary settlement 架構。呢個發現對日後架構選擇有參考價值，但要留意 frozen combo 係為 binary 架構設計，唔係為 MultiClass 調過。

## 3. 總結

- **E1a：不採用**（OOS2 LL 顯著惡化 +0.00147 [+0.00072, +0.00221]；ROI +5.88% vs control +8.51%）
- **E1b：不採用**（OOS2 NLL gain CI 包 0；ROI −2.34% vs −1.90%）
- DC 結構特徵喺 OOS1 有微弱訊號（E1a LL −0.00127 顯著、E1b NLL −0.0004）但兩個架構都唔能通過 OOS2 一注不改驗證
- 交付：`ah_dc_features.jsonl`（99,565 rows）、`dc_e1a_report.json`、`dc_e1b_report.json`、`build_dc_features_e1.py`（344s 全流程，Cache `dc_e1_refits_cache.npz`）
- 所有 post-hoc 觀察已標 exploratory；OOS2 每臂只跑咗一次（frozen combo），符合 88 格教訓紀律
