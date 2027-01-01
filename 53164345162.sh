echo "== 正在跑什麼"; ps -eo pid,etimes,args --sort=-etimes | grep example | head -5
echo "== 結果"; tail -3 rounds.csv
