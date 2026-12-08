# Any-book T-6h 執行測試報告（20261205-ah-anybook-t6h-001）

## Pre-registered spec（跑前鎖死）
- 宇宙放寬：任何 book 有 ≤T-6h 報價就入池（≥1 book）；模型/概率照舊（CatBoost G2 重訓 ≤2024-06-30，500/4/10，seed 20261125，零掃參）
- 訊號價（EV）= 跨 book 中位數共識；執行價（ROI）= 最佳可得價（max）＋記錄執行 book
- 組合鎖死：EV≥0.08（共識價計）/min odds 1.5（執行價計）/排除 p_half>0.25/flat 100/slip 0/comm 0
- OOS1 確認 → OOS2 一注不改 = primary verdict（n≥30）

## 覆蓋
OOS1 18,755 場 / OOS2 27,508 場；有 ≥1 book 報價：5,572 場。Settlement 重算 0 mismatch。

## 結果（primary，OOS2 一注不改）
| 指標 | 值 |
|---|---|
| 注數 | **1,563** |
| ROI | **+12.44%** |
| CI95（match bootstrap） | **[+6.57%, +18.24%]** — 全高於 0 |
| final bankroll | 29,446（本金 10,000） |

OOS1 確認：975 注 +11.65%（方向一致）。

## 關鍵對照（POST-HOC sensitivity）
| 執行價 | OOS2 注數 | ROI |
|---|---|---|
| best（max across books） | 1,563 | **+12.44%** |
| median / consensus | 1,563 | **+2.22%** |

**成個 +10pp 嘅額外 edge 全部嚟自 best-vs-median 價差。**

其他 sensitivity：EV≥6%（best exec）1,811 注 +11.70%；EV≥10% n 減少；n_books≥2 子集結果相近。

## ⚠️ 重大限制（如實）
1. **best-price 執行有 stale-quote 風險**：max-across-books 揀中嘅可能係未更新嘅舊價 — 落注時未必真係攞到。+12.44% 係上限估計，唔係可交易估計
2. **保守估計（exec @ median/consensus）+2.22%**：與 consensus retest（+3.93%，≥2-book 宇宙）一致 — 訊號本身喺市場中性價格下仍然細幅正
3. per-book 分解分散（book_44 +10,243 / book_1011 +6,999 / book_417 −5,650）— 冇單一 book 主導，但亦反映價差捕捉嘅本質
4. 多重比較歷史：全 project 檢定次數多，OOS 兩季係最強證據但仍要 26/27 前瞻驗證

## 結論
1. **Any-book 宇宙 + best-price 執行：OOS2 1,563 注 +12.44%（CI 全正）** — 統計上最強嘅一次結果
2. **但 +12.44% 嘅主要來源係 best-price 價差捕捉**，stale-quote 風險未排除 — 真實可交易性介乎 +2.22%（保守）同 +12.44%（上限）之間
3. 對比歷史：bet365-only +8.51%（153 注）→ anybook best +12.44%（1,563 注）— 注數 ×10、CI 轉全正
4. 判定：**訊號真實存在且規模比想像大；可交易性取決於 best-price 嘅真實可得性** — 下一步若要確認，需要 per-bet timestamp 驗證（max 報價喺落注時點仲係咪 live）
