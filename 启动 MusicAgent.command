#!/bin/zsh
set -e
cd "$(dirname "$0")"
if [[ ! -x .venv/bin/python || ! -f ui/dist/index.html ]]; then
    echo '请先按 README.md 完成首次安装和界面构建。'
    exit 1
fi
exec .venv/bin/python app.py
