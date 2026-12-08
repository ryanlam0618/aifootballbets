# 單季 OOS 實驗報告（20261208-ah-singleseason-oos-001）

任務：模擬真實向前流程 — 訓練集加入 24/25 全季之後，bet365 組合喺 25/26 表現會點（對比現有 control）。Kris 10:11 提議，pre-registered 判決框架。

## 1. 誠實聲明（必讀）

**25/26 已經被觀察過多次（非處女 OOS）— 今次結果唔可以當新 edge 證據。** 呢個只係「訓練集更新會唔會改善模型」嘅 diagnostic，用嚟設計 26/27 管道（到時訓練 cutoff 會係 ≤2026-06-30）。

## 2. 實驗設計

- **Variant A（新）**：CatBoost G2 重訓，fit ≤**2025-06-30**（含 24/25 全季，72,057 rows vs control 53,302），超參凍結（500/4/10，seed 20261125），特徵照舊 8 個；B 表 half-ratio 喺自己 fit 集重估（0.4189 vs control 0.4279）。
- **Control（驗證 harness 用，重跑）**：fit ≤2024-06-30。
- **測試**：25/26 單季，frozen combo（EV≥8%、bet365、exclude_high_half、min_odds 1.5、flat 100、零滑價佣金），**唔准掃任何嘢**。

## 3. Harness 驗證（control 重跑 vs 已公佈數字）

| Control | 重跑 | 已公佈 | 一致 |
|---|---|---|---|
| OOS1（24/25） | +6.41% / 133 注 | +6.41% / 133 | ✓ 逐位 |
| OOS2（25/26） | +8.51% / 153 注 | +8.51% / 153 | ✓ 逐位 |

## 4. 結果（25/26 單季）

| 指標 | Control（fit ≤2024-06） | Variant A（fit ≤2025-06） |
|---|---|---|
| 25/26 LL | 0.6449 | **0.6416** |
| 25/26 組合 | +8.51%（153 注，pnl +1,302） | **+14.91%**（114 注，pnl +1,700） |

- LL paired bootstrap（A − control）：−0.00323 [−0.00472, −0.00175] — **A 嘅 25/26 LL 顯著好過 control**（CI 不包 0）。
- ROI two-sample bootstrap（A − control per-bet diff）：+0.064 [−0.171, +0.298] — **CI 大幅包 0**，ROI 差異唔顯著（114 vs 153 注，樣本太細）。

## 5. 判決（pre-registered）

- 規則：25/26 ROI 顯著好過 control（CI low > 0）→ 支持訓練集加新季；否則維持現有做法。
- **結果：ROI 唔顯著好過（CI low −0.171 < 0）→ 維持現有做法。**
- 26/27 管道照用 ≤2026-06-30 cutoff（兩個分支本來都係最新 cutoff，呢個結果主要影響期望管理）。

## 6. 如實解讀

1. 訓練集加 24/25 之後，25/26 **LL 統計顯著改善**（−0.0032）— 模型本身學到嘢。
2. 但組合層面 ROI（+8.51% → +14.91%）喺統計上分唔開（n=114/153，bootstrap CI [−0.17, +0.30]）— 揀注集合變咗（153→114 注，EV≥8% 門檻下更揀擇），pnl 反而多咗 400，但唔可以排除運氣。
3. 結論句子（按任務要求框架）：**「訓練集加入 24/25 令 25/26 概率估計顯著改善（LL −0.0032，CI 不包 0），組合 ROI 方向向好但統計唔顯著；呢個係 diagnostic 而非新 edge 證據，支持 26/27 管道照計劃用 ≤2026-06-30 cutoff 重訓，期望管理上唔應因 +14.91% 呢個數字調高預期。」**
4. 25/26 對 Variant A 嚟講係完全 out-of-sample（訓練 cutoff 喺 2025-06-30），但對我哋嘅觀察者嚟講已睇過多次 — 所以 LL 改善都只能當「訓練集更新機制有效」嘅證據，唔係 25/26 有新 edge 嘅證據。

## 7. 交付

- `ml_v0/build_singleseason_oos.py` / `singleseason_oos_report.json`
- 本報告：`ml_v0/singleseason_oos_report.md`
- Artifact：`/root/.openclaw/workspace-coding/subagent_results/20261208-ah-singleseason-oos-001.json`
