# CatBoost movement 終審報告（20261203-ah-catboost-final-001）

## 問題
連續 movement（C−P）對結算預測有冇**額外**價值（超越 P+C 本身）？

## 設計
Binary win（home −0.25 settlement=='win'，同 A2/A×B 頭條口徑）；T-B 鎖死 windows；iterations/depth/l2_leaf_reg val 揀一次（grid 2×2×2）；refit train+val；test 只評一次；seed 20261125。

## 三組對比（test n=13,928）
| 模型 | LL | acc |
|---|---|---|
| CatBoost G1（P,C,xG,book — A2 特徵等價） | **0.6328** | 0.6484 |
| CatBoost G2（G1 + movement 連續值） | **0.6306** | 0.6533 |
| A2 logistic direct（recorded） | 0.6425 | 0.6193 |
| c_only market proxy（recorded） | 0.6451 | 0.6210 |

- G1 vs A2：**GBM 本身好過 logistic 0.0097 LL**（非線性 + 交互項有真實價值）
- G2 vs G1：**movement 額外 +0.0022 LL**；paired bootstrap（10,000 次）CI [−0.003018, −0.001416]，p≈0 — **統計顯著，唔係噪聲**

## Backtest（EV>0 flat 100，T-6h 報價，test window）
| 組合 | bets | ROI |
|---|---|---|
| CatBoost G2 overall | 2983 | **-1.47%** |
| bet365 | 262 | -0.23% |
| BIA(sharp) | 227 | -2.96% |
| others | 2494 | -1.46% |

對比：A×B overall -11.95%、A2-approx -8.17% — CatBoost G2 大幅接近打和但仍輕微負。

## 如實結論
1. **Movement 連續值有統計顯著嘅額外預測價值**（p≈0，CI 唔包 0）— 推翻咗 A×B 桶狀分解嘅「冇用」結論：唔係 movement 冇料，係 3 桶查表太粗
2. **GBM（CatBoost）本身好過 logistic**（+0.0097 LL）— 非線性結構有真實價值
3. 但 **backtest ROI 仍輕微負（-1.47%）** — 預測改善未轉化成可落注嘅正 ROI；BIA/BET365 接近打和
4. 限制：無執行層/滑價/手續費；P(half)/P(loss) 拆分係 B 表 neutral 比例近似；test 單一窗口

## 總判定
Movement 線嘅乾淨句號：**學術上有增量（顯著），實務上未到正 ROI** — 如要再推，下一步係執行層模擬（滑價/手續費敏感度）同更細 line 覆蓋，但嗰個係另一個 project 級別嘅決策。
