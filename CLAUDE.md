# CLAUDE.md

AI 向けの作業メモ。作業の前に `doc/STATUS.md`（決めたこと・確度・見送ったこと）を読む。

## 文書の役割

| 文書 | 役割 | 読み手 |
|---|---|---|
| `README.md` | 使い方。経緯は書かない | ツールを使う人 |
| `doc/format.md` | 像の書式の仕様（正本） | 像を鳴らすソフトウェアを作る人 |
| `doc/STATUS.md` | 決定と前提、確度、見送った案、よそのリポジトリへの気づき | AI |

## 構成

- `sf2opl4/sf2.py` — SF2 の読み取り。プリセットとインストゥルメントの値の合成まで
- `sf2opl4/build.py` — ゾーンの組み直し、間引き、標本化周波数の割り当て。変換の中心
- `sf2opl4/envelope.py` — エンベロープと LFO をレジスタの値にする
- `sf2opl4/awm.py` — チップの式、波形ヘッダと波形データの符号化
- `sf2opl4/resample.py` — ループを保ったまま標本化周波数を下げる
- `sf2opl4/image.py` — 像の書き出しと読み取り。`fitom.py` — FITOM_X 用の JSON
- `tests/` — 外の道具が要らない試験。`tools/` — エミュレータで描画する確認

## 書式を変えるとき

`doc/format.md`、`image.py`、`tests/test_convert.py` の `Format`（文書の表を手で写した読み方）を同じコミットで変える。
既存の像を読めなくする変更は版の上の桁を、項目を足すだけなら下の桁を上げる。

## 確かめ方

```
py -m unittest discover -s tests
py tools/check_render.py --bin DIR ...
py tools/compare_fluidsynth.py SF2 IMAGE --bin DIR ...
```

- `--bin` に渡すのは、FMEngineTest.exe・FitomEmuIF.dll・YMFMEngine.dll（と libfluidsynth-3.dll）のあるディレクトリ。
  環境変数 `SF2OPL4_BIN` でもよい
- 変換の中身（音程・音量・エンベロープ）を変えたら 3 つとも走らせる。`compare_fluidsynth.py` は、`--fit` を付けずに
  変換した 1 音色の像でも走らせる。間引いた像では、代用した音のぶんだけ差がばらつき、式の誤りと見分けにくい
- 描画はすべてオフラインで、音も窓も出ない
- 大きな SF2 を `--fit` で変換すると 20〜30 秒かかる

## 気をつけること

- ライセンスは MIT。openMSX など GPL のソースは、挙動を確かめるために読むだけにする。コードや表を写さない。
  ほかのソフトウェアから取り込んだら `THIRD-PARTY-NOTICES.md` に足す
- エンベロープの式を ymfm に合わせない。ymfm の AWM は実チップの 2 倍の速さで進む（`doc/STATUS.md`）
- SF2 と、SF2 から作った像はコミットしない（`.gitignore` 済み）。像には元の SF2 の波形が入っている
- 参照元のリポジトリ（FITOM_X、FITOM_staging、YMEngine、FMEngineTest、FitomEmuIF）のファイルは書き換えない
