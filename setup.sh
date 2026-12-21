#!/bin/sh
# sf2opl4 を動かすのに要るものを、このフォルダの .runtime の中に入れる (Linux / macOS)。
#
# uv、Python、numpy、PySide6、sounddevice を入れる。管理者の権限は要らない。
# PATH や、すでに入っている Python は変えない。やり直すときは .runtime を消してもう一度実行する。
set -eu

# 版を上げるときは、setup.ps1 の値も揃える
UV_VERSION=0.14.0

fail() {
    printf '\n失敗: %s\n' "$1" >&2
    exit 1
}

here=$(cd "$(dirname "$0")" && pwd)
runtime="$here/.runtime"
uv_dir="$runtime/uv-$UV_VERSION"
uv="$uv_dir/uv"

if [ ! -x "$uv" ]; then
    echo '[1/3] uv を取得しています'
    case "$(uname -s)-$(uname -m)" in
        Linux-x86_64)
            name=x86_64-unknown-linux-gnu
            sum=5ef099434875a9c9178db4c6d058b829f9b0619aaf9258ee38dec848acc216b9 ;;
        Linux-aarch64)
            name=aarch64-unknown-linux-gnu
            sum=8c02faed8eca1fba99194a9ee56c4795ff78d894bb28559cc2898257d7a88fef ;;
        Darwin-arm64)
            name=aarch64-apple-darwin
            sum=9f29a3f22aff771cb5695eb5e3f77e359177e6d09ea0278b0aa3928ec6b63fb1 ;;
        Darwin-x86_64)
            name=x86_64-apple-darwin
            sum=07fdb9ee2c47f75a690aa112499a47795d16f4d4c6003e1fb039d129a7f75f45 ;;
        *) fail "この環境には対応していません: $(uname -s) $(uname -m)" ;;
    esac
    mkdir -p "$uv_dir"
    archive="$uv_dir/uv.tar.gz"
    url="https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-$name.tar.gz"
    if command -v curl >/dev/null 2>&1; then
        curl -fsSL -o "$archive" "$url" || fail 'uv を取得できませんでした。ネットワークの接続を確かめてください。'
    elif command -v wget >/dev/null 2>&1; then
        wget -q -O "$archive" "$url" || fail 'uv を取得できませんでした。ネットワークの接続を確かめてください。'
    else
        fail 'curl か wget が必要です。'
    fi
    if command -v sha256sum >/dev/null 2>&1; then
        got=$(sha256sum "$archive")
    else
        got=$(shasum -a 256 "$archive")
    fi
    if [ "${got%% *}" != "$sum" ]; then
        rm -f "$archive"
        fail '取得した uv の検査値が合いません。通信の途中で書き換えられた可能性があります。'
    fi
    tar -xzf "$archive" -C "$uv_dir" --strip-components 1
    rm -f "$archive"
else
    echo '[1/3] uv はあります'
fi

export UV_CACHE_DIR="$runtime/cache"
export UV_PYTHON_INSTALL_DIR="$runtime/python"
export UV_PROJECT_ENVIRONMENT="$runtime/venv"
export UV_PYTHON_PREFERENCE=only-managed
export UV_PYTHON_INSTALL_BIN=0

# PySide6 は新しい Linux にしか対応していない。古い Linux では、画面を使わない部分だけを入れる
gui='--extra gui'
if [ "$(uname -s)" = Linux ]; then
    have=$(getconf GNU_LIBC_VERSION 2>/dev/null | awk '{print $2}')
    need=2.34
    [ "$(uname -m)" = x86_64 ] || need=2.39
    if [ "$(printf '%s\n%s\n' "$need" "$have" | sort -V | head -n 1)" != "$need" ]; then
        gui=''
    fi
fi

echo '[2/3] Python と部品を入れています（初回は数分かかります）'
# shellcheck disable=SC2086  # $gui は 2 語か空
"$uv" sync --project "$here" --frozen $gui --python 3.13 \
    || fail 'Python か部品を入れられませんでした。上の表示を確かめてください。'

echo '[3/3] 動くかを確かめています'
if [ -z "$gui" ]; then
    PYTHONPATH="$here" "$runtime/venv/bin/python" -c 'import numpy, sf2opl4' \
        || fail '入れたものが動きません。上の表示を確かめてください。'
    echo
    echo "この Linux は古いので、画面は使えません（glibc $have。画面には $need 以降が要ります）。"
    echo 'コマンドでの変換は使えます。./sf2opl4.sh convert --help で使い方を見られます。'
    exit 0
fi
# 画面と音のための共有ライブラリは OS の側のもので、ここからは入れられない。足りないものを調べて伝える
missing=''
if [ "$(uname -s)" = Linux ]; then
    qt=$(find "$runtime/venv/lib" -type d -name PySide6 | head -n 1)
    lost=$(ldd "$qt"/Qt/plugins/platforms/libqxcb.so "$qt"/QtWidgets.abi3.so 2>/dev/null | awk '/not found/ {print $1}' | sort -u)
    if ! ldconfig -p 2>/dev/null | grep -q 'libportaudio\.so\.2'; then
        lost="$lost libportaudio.so.2"
    fi
    for lib in $lost; do
        case "$lib" in
            libEGL.so.1) p=libegl1 ;;
            libGL.so.1) p=libgl1 ;;
            libdbus-1.so.3) p=libdbus-1-3 ;;
            libfontconfig.so.1) p=libfontconfig1 ;;
            libfreetype.so.6) p=libfreetype6 ;;
            libglib-2.0.so.0 | libgthread-2.0.so.0) p='libglib2.0-0' ;;
            libxkbcommon.so.0) p=libxkbcommon0 ;;
            libxkbcommon-x11.so.0) p=libxkbcommon-x11-0 ;;
            libX11-xcb.so.1) p=libx11-xcb1 ;;
            libX11.so.6) p=libx11-6 ;;
            libportaudio.so.2) p=libportaudio2 ;;
            libxcb*.so.*) p=$(echo "$lib" | sed 's/\.so\././') ;;
            *) p="$lib" ;;
        esac
        # libxcb-cursor.so.0 の Debian でのパッケージ名は libxcb-cursor0
        p=$(echo "$p" | sed 's/^\(libxcb.*\)\.\([0-9]*\)$/\1\2/')
        case " $missing " in *" $p "*) ;; *) missing="$missing $p" ;; esac
    done
fi
if [ -n "$missing" ]; then
    echo
    echo '画面か音に要る OS のライブラリが足りません。Debian / Ubuntu では、次のコマンドで入ります。'
    echo "  sudo apt install$missing"
    echo '入れた後に、もう一度 setup.sh を実行してください。'
    echo 'コマンドでの変換（./sf2opl4.sh convert …）は、このままでも使えます。'
    exit 2
fi
QT_QPA_PLATFORM=offscreen PYTHONPATH="$here" "$runtime/venv/bin/python" -c \
    'import numpy, sounddevice, sf2opl4; from PySide6.QtWidgets import QApplication; QApplication([])' \
    || fail '入れたものが動きません。上の表示を確かめてください。'

echo
echo '終わりました。./sf2opl4.sh で始まります。'
