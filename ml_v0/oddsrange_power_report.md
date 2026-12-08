# 賠率區間 × EV 門檻 聯合優化報告（20261206-ah-oddsrange-power-001）

## Pre-registered spec（跑前鎖死）
- 模型/概率照舊（oos_retrain pipeline，fit ≤2024-06-30，500/4/10，seed 20261125，零掃參）
- Grid（OOS1 24/25 上掃）：odds bucket 6 桶（執行價計）× EV 門檻 8 檔 × 桶組合 11 個（6 單桶 + 5 相鄰對，合併規則預寫）
- 選擇規則鎖死：檢定力代理量 EV(τ)·√N/σ 最大、n≥80
- OOS1 揀組合 → OOS2 一注不改 = primary verdict；對照現行 EV≥8+min_odds1.5 全範圍
- 所有 sweep 標 OOS1-validation；OOS2 唔准入任何選擇

## OOS1 揀出組合
- **bet365 版**：1.9-2.4 bucket + EV≥3%（n=90，OOS1 +14.94%，power 1.493）
- **anybook 版**：**2.4-99.0 bucket + EV≥2%（n=533，OOS1 +21.64%，power 3.236）**

## OOS2 primary verdict（一注不改）
| 版本 | 組合 | 注數 | ROI | CI95 |
|---|---|---|---|---|
| bet365 | 1.9-2.4 + EV≥3% | 120 | **+4.52%**（CI 包 0） | [−11.95%, +20.88%] |
| anybook | **2.4-99.0 + EV≥2%** | 873 | **+23.65%** | **[+12.74%, +34.51%]** |
| control bet365（現行 EV≥8 全範圍） | — | 153 | +8.51% | — |
| control anybook（EV≥8 全範圍 best exec） | — | 3,626 | +5.85% | — |

## Edge-by-odds-bucket 曲線（OOS1，EV≥8%）— 核心結構性發現
**anybook 版 edge 隨賠率單調上升**：
1.5-1.7 **−21.30%**（n=468，CI 明確負）→ 1.7-1.9 −2.09% → 1.9-2.1 +9.86% → 2.1-2.4 +5.60% → 2.4-3.0 **+16.94%**（CI [+4.11%, +29.97%]）→ 3.0+ **+28.64%**（CI [+2.82%, +56.33%]）

bet365 版同方向但噪聲大（2.1-2.4 +33.31% n=35 係唯一突出桶）。

Power curve（anybook 全範圍）：EV 門檻 0.02→0.12，ROI 單調 +1.87%→+5.79%，power 1.08→2.22 — 模型 EV 排名有真實單調預測力。

## 如實結論
1. **Edge 集中喺高賠率（≥2.4）**：anybook 版 OOS1/OOS2 兩季一致（+21.64%→+23.65%），CI 全正 — 結構性模式，唔係單季噪聲
2. **低賠率（1.5-1.7）係明確負 edge**（−21.3%）— 模型喺低賠率過度自信，呢啲注應該剔除
3. **但 three-caveat 如實**：
   a. **Stale-quote 風險喺高賠率最重**：best price ≥2.4 嘅 max-across-books 最易吸附未更新嘅漂移價 — +23.65% 假設 best price 可得
   b. **Model calibration by odds**：高賠率正 edge 可能係模型對 underdog 嘅系統性低估 — 係模型 artifact 定真訊號，需要 calibration 分析分辨
   c. **bet365 版無法複製**：選中組合 +4.52% 差過 control +8.51% — 單莊執行下 odds-range 優化冇用
4. **多重比較**：88 格 grid 掃描，anybook ≥2.4 嘅 OOS2 CI 全正係最強單項證據，但整體證據鏈要打折

## 總判定
**高賠率（≥2.4）子集係真正 edge 所在**（兩季一致 + CI 全正），低賠率係負 edge — 策略應該限縮到 odds≥2.4。但 tradability 受 stale-quote（高賠率最嚴重）同 model calibration 分析未做限制 — 交 Kris 拍板下一步（calibration 深挖 / 26/27 paper-trade 用 ≥2.4 規則 / 收工）。
