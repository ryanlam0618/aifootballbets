#!/usr/bin/env bash
# qwen-local compaction test (inside openclaw-19000)
MODEL="qwen3.8-flash-next-iq3_xxs"
curl -s -o /tmp/ql_test.json -w "http=%{http_code} time=%{time_total}s\n" \
  http://127.0.0.1:8090/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"'"$MODEL"'","max_tokens":300,"messages":[{"role":"system","content":"你係總結助手。用廣東話簡潔總結對話重點，列點。"},{"role":"user","content":"總結以下對話：1) 用戶問今日天氣，助手答多雲25度。2) 用戶問聽日天氣，助手答晴28度。3) 用戶話想行山，助手建議大帽山。4) 用戶問交通，助手答東鐵到大埔墟轉的士。"}]}'
cat /tmp/ql_test.json
