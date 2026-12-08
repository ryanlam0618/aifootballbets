# 擴盤口線研究報告（20261208-ah-line-expansion-001）

任務：驗證鄰近 AH 線（home −0.5 / −0.75 / −1.0）各自有冇獨立 edge（Kris 12:07 指示，歷史 OOS 驗證）。三條線 = 三次獨立 pre-registered 試驗（DSR=3 如實記錄）。

## 1. 設計摘要

- Universe：同 −0.25 主線嘅 18,350 場樣本；bet365（book_16）quotes，P = 最後 ≤T−6h、C = 最後 ≤T−1h（同 build_ah025_sample.py 語義）
- 標籤：真實 margin（−0.5 無 half；−0.75 margin=1 half-win；−1.0 margin=1 push 退款剔除）
- 每線獨立 binary CatBoost（凍結 500/4/10，seed 20261125，8 特徵含該線 movement）
- 每線 B-table ratio（neutral-movement fit rows 入面 non-full-win 嘅 half/push 份額）驅動 EV
- OOS1（24/25）sweep 2160 組合（n≥30 穩健篩選）→ OOS2（25/26）一注不改終審
- 覆蓋 audit：三條線都充足（15K-17K 場），無樣本限制標註需要

## 2. 覆蓋 audit

| 線 | P+C 齊場次 | fit | OOS1 | OOS2 |
|---|---|---|---|---|
| −0.5 | 17,055 | 12,015 | 2,508 | 2,532 |
| −0.75 | 16,659 | 11,781 | 2,428 | 2,450 |
| −1.0 | 15,379 | 10,964 | 2,177 | 2,238 |

## 3. 結果（每線獨立）

| 線 | OOS1 LL | OOS1 best（sweep，n≥30） | OOS2 終審 | OOS2 ROI CI | 判決 |
|---|---|---|---|---|---|
| −0.5 | 0.6156 / 0.6294 | +10.21%（414 注） | −2.82%（413 注） | [−17.3%, +12.2%] | **判死** |
| −0.75 | 0.4895 / 0.5115 | −1.07%（323 注） | −13.23%（434 注） | [−24.6%, −1.4%] | **判死**（顯著為負） |
| −1.0 | 0.5254 / 0.5405 | +26.3%（55 注） | −13.65%（115 注） | [−44.3%, +12.8%] | **判死** |

對照：−0.25 主線 OOS1 +6.41%（133 注）/ OOS2 +8.51%（153 注）。

## 4. 判決（pre-registered：OOS2 ROI ≥ +5% 且 CI 不包 0 → edge 候選）

**三條線全部判死，無一入圍部署候選。**

- −0.5：OOS1 sweep 揀到 +10.2% 但 OOS2 反轉負數 — 同 88 格/E1 教訓一致，OOS1 選組合唔能外推
- −0.75：唯一 OOS2 CI 顯著為負 [−24.6%, −1.4%] — 唔單止無 edge，係系統性輸
- −1.0：OOS1 best 只有 55 注（薄），OOS2 −13.7% — 死

## 5. 如實解讀

1. **注數擴容呢條路唔通**：三條鄰近線 OOS2 合計 962 注、合計 ROI 明顯為負。「未來注數 3-8×」嘅前提（鄰近線有獨立 edge）被數據否定。
2. −0.25 嘅 +7.5% 兩季 OOS 係喺特定線上嘅 localized mispricing；將同樣模型/組合搬到鄰近線，EV 篩選完都係負 — 呢個反而**加強**咗 −0.25 主線 edge 嘅可信度（唔係 generic「揀高 EV 注」效應，而係嗰條線獨有）。
3. DSR=3 三次全敗：無需多重比較校正都知結論穩陣 — 全部判死係穩健結論。
4. 樣本注意：OOS2 每線 413-434 注，比主線 153 注大，統計力足夠偵測中等幅度 edge；判死唔係樣本不足所致（−0.75 甚至顯著為負）。

## 6. 交付

- 報告 JSON：`ml_v0/line_expansion_report.json`
- 本報告：`ml_v0/line_expansion_report.md`
- 腳本：`ml_v0/build_line_expansion.py`（quotes cache：`line_quotes_cache.json`）
- Artifact：`/root/.openclaw/workspace-coding/subagent_results/20261208-ah-line-expansion-001.json`
