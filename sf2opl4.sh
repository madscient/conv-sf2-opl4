#!/bin/sh
# 引数が無いか、.sf2 / プロジェクトのファイルなら画面を開く。それ以外はコマンドとして動かす。
here=$(cd "$(dirname "$0")" && pwd)
python="$here/.runtime/venv/bin/python"
if [ ! -x "$python" ]; then
    echo '先に setup.sh を実行してください。' >&2
    exit 1
fi
export PYTHONPATH="$here"
case "${1-}" in
    '' | *.sf2 | *.SF2 | *.sf2opl4) exec "$python" -m sf2opl4 gui "$@" ;;
    *) exec "$python" -m sf2opl4 "$@" ;;
esac
