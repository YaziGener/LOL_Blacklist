#!/bin/bash
set -eu
cd "$(dirname "$0")"
address=http://127.0.0.1:8876
demo_running() {
  curl --silent --fail --max-time 1 --noproxy '*' "$address/api/session" | grep -q '"demo":true'
}
if demo_running; then
  open "$address/"
  exit 0
fi
if [[ ! -x .venv/bin/python || ! -f frontend/dist/index.html ]]; then
  echo "缺少本机开发环境或页面，请按 docs/网页版.md 的首次安装步骤准备。"
  exit 1
fi
echo "本机演示只使用临时数据。按 Ctrl+C 停止，退出后数据清空。"
(
  for attempt in {1..50}; do
    if demo_running; then
      open "$address/"
      exit 0
    fi
    sleep 0.2
  done
) &
exec .venv/bin/python -m cloud --demo
