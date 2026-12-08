# Away-side backtest 報告（20261204-ah-awayside-backtest-001）

## 背景與盲點
AH 每場有兩邊：主隊 −0.25 同客隊 +0.25（完美鏡像）。之前所有 backtest 只計主隊邊 EV。Kris 發現呢個盲點。

## ⚠️ 重大數據語義修正（首版假 +35% 已作廢）
- 第一版用 `selection='away' line='0.25'` 抽 away 報價 → ROI +35%（1,600+ 注）— **假結果**
- 診斷：該 feed 嘅 line 標籤係 per-selection 觀點 — `away/'0.25'` 係 **away 讓 0.25**（home 收讓邊）嘅價，唔係 away 收 +0.25
- 正確來源：`away/'−0.25'` = away 喺 home 讓 0.25 線嘅價 = away 收 +0.25（驗證：home'−0.25'+away'−0.25' implied probs 加埋 ≈1.01 ✓）
- 三個 sanity check 揭發：(a) 所有 EV 門檻 ROI 一樣 +35.3%（EV 過濾冇作用）(b) 同場兩邊齊注 +32%（數學上不可能）(c) 鏡像 implied-prob 檢查失敗

## Away 鏡像規則（已驗證）
| away +0.25 結果 | 條件 | payout |
|---|---|---|
| 全贏 | home 輸（settlement='full_loss'）| ×(O_away−1) |
| 贏半 | 和波（'half_loss'）| ×(O_away−1)/2 |
| 全輸 | home 贏（'win'）| −1 |

概率拆分：CatBoost G2 binary P(home win) → B 表 neutral ratio（0.4279，fit rows ≤2024-06 估計）— 如實記錄係近似。

## 覆蓋率
OOS1 18,755/18,755（100%）· OOS2 27,508/27,508（100%）— away 收讓價覆蓋完整。

## 三案結果（OOS1 揀組合 → OOS2 一注不改）
| 案 | OOS1 | OOS2 (真 OOS) |
|---|---|---|
| ①home only（現有基準 combo） | 133 注 +6.41% | 153 注 **+8.51%** ✅ |
| ②away only（OOS1 best：BIA sharp，EV≥4%） | 437 注 +7.91% | 466 注 **−10.02%** ❌ |
| ③both-sides 齊注（EV≥8%） | 2,499 注 −2.50% | 3,984 注 **−7.99%** ❌ |
| ③' max-EV side only | 同 both（每行兩邊都過 EV 門檻）| 同左 ❌ |

## 如實結論
1. **Away side edge 唔鏡像**：OOS1 BIA(sharp) +7.91% 係選擇噪聲，OOS2 一注改成 −10.02% — away 收讓價（尤其 sharp book）效率高，模型嘅 home-side 訊號唔會自動變成 away-side 訊號
2. **Home side 維持通過**：+6.41% → +8.51%（兩季一致）
3. **兩邊齊注毀滅 home edge**：away 注拖累整體去 -8%
4. 結論：**可交易邊只有 home −0.25 @ bet365**（現有 combo）；away side 收工
5. 限制：away 概率拆分係 B 表 neutral 比例近似（非獨立模型）；153-179 注/季樣本；無執行層全部現實
