# AH→AH 兩階段 A×B 組合報告（20261202-ah-ab-combo-001）

## 設計
A（multiclass movement 分類：follow/neutral/fade；特徵 P/C 價 + rolling xG + book one-hot；class_weight=balanced；l2 val 揀 0.0001）→ B（train+val 真實走勢→結算 3×3 Laplace 表）→ P(k)=Σ P_A(s)·P_B(k|s)。

## Model A（test n=13,928）
- macro LL 0.1091；recall：follow 1.000 / neutral 0.998 / fade 0.952
- 近乎完美係 by construction：label = f(P, C)（movement=C−P，cutoff 0.15）

## Model B（train+val 49,749 rows）
| s | P(win) | P(half) | P(full loss) |
|---|---|---|---|
| follow_home | 0.445 | 0.198 | 0.357 |
| neutral | 0.458 | 0.215 | 0.327 |
| fade_home | 0.314 | 0.217 | 0.469 |

test 實測 fade 勝率 0.307 — 表方向成立。

## 組合 vs 直接模型（test n=13,928）
- 3-class LL：combined 1.0765 vs marginal 基線 1.0772（+0.0007，冇用）
- **binary win LL：combined 0.6815 vs A2 direct 0.6425 vs c_only 0.6451 — A×B 輸**

## Backtest（EV>0 flat 100，T-6h 報價，test window）
| 組合 | bets | ROI |
|---|---|---|
| A×B overall | 5,466 | **-11.95%** |
| A×B bet365 | 533 | -9.52% |
| A×B BIA(sharp) | 427 | -4.64% |
| A×B others | 4,506 | -12.93% |
| A2-direct approx | 3,430 | -8.17% |

## 結論
1. A 分類近乎完美（by construction）
2. B 條件表方向 test 成立
3. 但 A×B 組合 LL 差過 A2 direct — 兩階段分解丟失連續價格資訊，冇增值
4. Backtest 全組負 ROI；BIA(sharp) 輸最少
5. 兩階段路線唔值得再投資；與 A0-A3 一致：對市場收市價冇易食 edge

## 限制
test 非零變動 128+374 場；快照語義無執行層；A2 backtest 嘅 half/loss 拆分係近似；唔承諾正 ROI。
