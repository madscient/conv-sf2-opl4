# sf2opl4

SoundFont 2 (.sf2) を、YMF278B (OPL4) の AWM 音源で鳴らせる波形の像に変換するツールです。

像には波形のほかに、鍵域、音色名、音程と音量の補正などの情報も入ります。鳴らす側のソフトウェアは、
像だけを読んで音色を鳴らせます。書式は [doc/format.md](doc/format.md) にあります。

## 必要なもの

- Python 3.9 以降
- numpy

```
pip install numpy
```

## 使い方

このディレクトリで実行します。

```
python -m sf2opl4 list    入力.sf2                     音色の一覧を見る
python -m sf2opl4 convert 入力.sf2 出力.bin [オプション]   変換する
python -m sf2opl4 dump    出力.bin                     像に入っている情報を見る
```

例：GM の 128 音色と標準ドラムセットを、4 MiB の像に収める。

```
python -m sf2opl4 convert font.sf2 out/gm.bin --presets 0:0-127,128:0 --fit
```

変換すると、像のほかに FITOM_X 用の音色バンク `出力.bankNNN.samplezonebank.json` もできます（NNN は SF2 のバンク番号）。

### オプション

| オプション | 働き | 省いたとき |
|---|---|---|
| `--layout rom` | 純正の波形 ROM と置き換える像を作る（512 波形、4 MiB まで） | これになる |
| `--layout ram` | 純正の波形 ROM を残し、RAM に足す像を作る（128 波形、2 MiB まで） | |
| `--size 大きさ` | 像の大きさの上限。`2M`、`640K` のように書く。RAM の容量に合わせるときに使う | 置き方ごとの最大 |
| `--presets 指定` | 変換する音色。`バンク:番号`、`バンク:番号-番号`、`バンク` をカンマで並べる。ドラムはバンク 128 | 全部 |
| `--fit` | 枠に収まらないとき、自動で減らして収める | 収まらなければ止まる |
| `--bits 8`/`12`/`16` | 波形のビット数 | 12 |
| `--max-rate HZ` | 波形の標本化周波数の上限 | なし |
| `--max-layers 数` | 1 つのノートで同時に鳴らす波形の数の上限 | 8 |
| `--single-velocity` | ベロシティによる波形の切り替えをやめ、1 種類にする | 切り替える |
| `--attenuation-scale 倍率` | SF2 の減衰の値に掛ける倍率。音色の間の音量の釣り合いがおかしいときは `1` を試す | 0.4 |
| `--no-json` | FITOM_X 用の音色バンクを作らない | 作る |

### 枠に収まらないとき

OPL4 で使える波形は最大 512 種、4 MiB です。大きな SF2 は、そのままでは入りません。

`--fit` を付けると、収まるまで次の順に減らします。何をどれだけ減らしたかは、変換のたびに表示します。

1. 音の重ねを減らす（2 つまで、次に 1 つだけ）。
2. ベロシティによる切り替えをやめる。
3. 鍵域ごとの波形を間引き、隣の鍵域の波形で代用する。よく似たエンベロープを共通にする。
4. 高い音の成分が少ない波形から、標本化周波数を下げる。

ドラムセットの音は、3 の代用をしません。

よい音で使うには、`--presets` で必要な音色だけを選ぶのが最も効きます。

## 変換で変わること

| SF2 | 変換後 |
|---|---|
| ステレオのサンプル | 左右を混ぜてモノラルにします |
| 65,535 サンプルより長い波形 | 標本化周波数を下げて収めます |
| フィルタ | 反映しません。暗い音色は元より明るく聞こえます |
| 音量のエンベロープ | チップで表せる最も近い値になります。立ち上がりの遅い音は、出だしが元より小さくなります |
| ビブラート、トレモロ | 鳴り始めからかかるものだけを反映します。遅れてかかるものは反映しません |
| 音程のエンベロープ | 落ち着いた後の音程だけを反映します |
| モジュレータ、エフェクト | 反映しません |

SF3 のような圧縮された SoundFont は読めません。

変換した像には、元の SF2 の波形が入っています。配布するときは、元の SF2 の利用条件に従ってください。

## 鳴らすとき

### FITOM_X

- `--layout rom` の像は、PCM イメージカタログ（`pcm_image_catalog.json`）の `OPL4AWM` に指定します。
- `samplezonebank.json` は、バンク一覧の `hw_banks` に、`group` を `AWM` として登録します。
- 1 つのノートで鳴る波形は 1 つです。重ねのある音色は、最も大きく鳴る 1 つだけになります。
- `--layout ram` の像は、FITOM_X からは鳴らせません。

### 自作のソフトウェア

[doc/format.md](doc/format.md) の「鳴らし方」に、レジスタに書く値の求め方があります。

## ライセンス

MIT License です（[LICENSE](LICENSE)）。取り込んでいる第三者のソフトウェアは
[THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md) にあります。

## 試験

```
python -m unittest discover -s tests
```

`tools/` には、エミュレータで描画して確かめる道具があります。音は出ません。
[FMEngineTest](https://github.com/madscient/FMEngineTest)、[FitomEmuIF](https://github.com/madscient/FitomEmuIF)、
[YMEngine](https://github.com/madscient/YMEngine) のビルドが要ります。場所は `--bin` で渡します。

```
python tools/check_render.py --bin DIR                      正弦波で、音程・音量・定位などを期待値と比べる
python tools/compare_fluidsynth.py font.sf2 out.bin --bin DIR   FluidSynth で鳴らした元の SF2 と比べる
```
