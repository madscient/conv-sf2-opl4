# CLAUDE.md

AI 向けの作業メモ。作業の前に `doc/STATUS.md`（決めたこと・確度・見送ったこと）を読む。

## 文書の役割

| 文書 | 役割 | 読み手 |
|---|---|---|
| `README.md` | 使い方。経緯は書かない | ツールを使う人 |
| `doc/format.md` | 像の書式の仕様（正本） | 像を鳴らすソフトウェアを作る人 |
| `doc/project.md` | プロジェクトファイルの書式の仕様（正本） | 手で書く人、別のツールを作る人 |
| `doc/STATUS.md` | 決定と前提、確度、見送った案、よそのリポジトリへの気づき | AI |

## 構成

- `sf2opl4/sf2.py` — SF2 の読み取り。プリセットとインストゥルメントの値の合成まで
- `sf2opl4/zones.py` — ゾーンを読み替えて「段 × ノート × ベロシティ」の升目にする
- `sf2opl4/reduce.py` — 枠に収めるための間引き。`rates.py` — 標本化周波数の割り当て
- `sf2opl4/build.py` — 計画（`plan()` → `Plan`）と、計画からの波形作り（`Plan.bank()`）。変換の中心
- `sf2opl4/edit.py` — 波形ごとの手動の指定（`WaveEdit`）とループの編集。`project.py` — プロジェクトファイルと書き出し
- `sf2opl4/player.py` — 試聴のための AWM の再生
- `sf2opl4/gui/` — 画面（PySide6）。`window.py` が本体、`widgets.py` が波形と鍵盤、`background.py` が裏の計算、`audio.py` が音の出口
- `sf2opl4/envelope.py` — エンベロープと LFO をレジスタの値にする
- `sf2opl4/awm.py` — チップの式、波形ヘッダと波形データの符号化
- `sf2opl4/resample.py` — ループを保ったまま標本化周波数を下げる
- `sf2opl4/image.py` — 像の書き出しと読み取り。`fitom.py` — FITOM_X 用の JSON
- `sf2opl4/rom_tones.py` — 純正 ROM の音色表を PROG・ZONE の形にする。表の `yrw801.py` は `tools/make_yrw801.py` が作る（手で直さない）
- `tests/` — 外の道具が要らない試験。`tools/` — エミュレータで描画する確認
- `setup.cmd`・`setup.ps1`・`setup.sh` — 利用者の環境を `.runtime/` に作る。`sf2opl4.cmd`・`sf2opl4.sh` — 起動

## 書式を変えるとき

`doc/format.md`、`image.py`、`tests/test_convert.py` の `Format`（文書の表を手で写した読み方）を同じコミットで変える。
既存の像を読めなくする変更は版の上の桁を、項目を足すだけなら下の桁を上げる。

プロジェクトファイルも同じ。`doc/project.md`、`project.py`・`edit.py`、`tests/test_edit.py` の `ProjectFile` を揃える。

## 確かめ方

```
.runtime/venv/Scripts/python.exe -m unittest discover -s tests     （画面の試験も走る。PySide6 の無い Python では飛ぶ）
py tools/check_render.py --bin DIR ...
py tools/compare_fluidsynth.py SF2 IMAGE --bin DIR ...
py tools/compare_player.py IMAGE --bin DIR ...
```

- `--bin` に渡すのは、FMEngineTest.exe・FitomEmuIF.dll・YMFMEngine.dll（と libfluidsynth-3.dll）のあるディレクトリ。
  環境変数 `SF2OPL4_BIN` でもよい
- 変換の中身（音程・音量・エンベロープ）を変えたら、描画の道具を 3 つとも走らせる。試聴（`player.py`）だけなら `compare_player.py`。`compare_fluidsynth.py` は、`--fit` を付けずに
  変換した 1 音色の像でも走らせる。間引いた像では、代用した音のぶんだけ差がばらつき、式の誤りと見分けにくい
- 描画はすべてオフラインで、音も窓も出ない。画面の試験も `QT_QPA_PLATFORM=offscreen` で走る
- 起動スクリプトは `pythonw` で画面を開く。標準出力が無いので、誤りがどこにも出ずに消える。起動の経路を変えたら
  `test_starts_without_a_console` を見る
- 大きな SF2 を `--fit` で変換すると 20〜30 秒かかる

## 部品の版を上げるとき

- uv：`setup.ps1` と `setup.sh` の版と検査値を、uv のリリースにある `.sha256` から取って揃える
- numpy・PySide6・sounddevice：`uv lock --upgrade` で `uv.lock` を作り直す。PySide6 が求める glibc と macOS の版が
  変わったら、`setup.sh` の判定と README を直す
- 3 つのスクリプトは、空白と日本語を含むフォルダで試す。`.ps1` は BOM 付きの UTF-8（PowerShell 5.1 が日本語を化けさせるため）

## 気をつけること

- ymfm の AWM の誤り（`doc/STATUS.md`）が直った版の YMFMEngine を使うときは、`tools/render.py` の `chip_speed` と
  `tools/compare_player.py` の `as_ymfm()` から、直った違いを外す。残すと、二重に打ち消して外れになる
- 間引き（`build._reduce()`）は、手動の指定のうち「残す」「外す」だけで決める。ループや周波数の指定を見せない
- ライセンスは MIT。openMSX など GPL のソースは、挙動を確かめるために読むだけにする。コードや表を写さない。
  GPL と別の条件を選べるもの（Linux の yrw801.c）は、別の条件の側で受け取り、写す欄を要るものに絞る。
  ほかのソフトウェアから取り込んだら `THIRD-PARTY-NOTICES.md` に足す
- エンベロープの式を ymfm に合わせない。ymfm の AWM は実チップの 2 倍の速さで進む（`doc/STATUS.md`）
- SF2 と、SF2 から作った像はコミットしない（`.gitignore` 済み）。像には元の SF2 の波形が入っている
- 参照元のリポジトリ（FITOM_X、FITOM_staging、YMEngine、FMEngineTest、FitomEmuIF）のファイルは書き換えない
