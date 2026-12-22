# 第三者のソフトウェア

このリポジトリのライセンスは MIT です（[LICENSE](LICENSE)）。次のものは、それぞれのライセンスに従います。

## 導入のときに取得するもの

`setup.cmd`・`setup.sh` が、それぞれの配布元から利用者の PC に直接取得します。このリポジトリには含まれていません。

| 名前 | ライセンス | 配布元 |
|---|---|---|
| uv | MIT または Apache-2.0 | <https://github.com/astral-sh/uv> |
| Python | PSF License ほか | <https://github.com/astral-sh/python-build-standalone> |
| NumPy | BSD-3-Clause ほか | <https://pypi.org/project/numpy/> |
| PySide6（Qt） | LGPL-3.0、GPL-2.0、GPL-3.0 のどれか。このツールは LGPL-3.0 で使う | <https://pypi.org/project/PySide6-Essentials/> |
| sounddevice（PortAudio） | MIT | <https://pypi.org/project/sounddevice/> |
| cffi、pycparser | MIT-0、BSD-3-Clause | <https://pypi.org/project/cffi/>、<https://pypi.org/project/pycparser/> |

## このリポジトリに一部を取り込んでいるもの

### ymfm

`sf2opl4/awm.py` の、LFO の速さと深さの表。<https://github.com/aaronsgiles/ymfm>

```
BSD 3-Clause License

Copyright (c) 2021, Aaron Giles
All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:

1. Redistributions of source code must retain the above copyright notice, this
   list of conditions and the following disclaimer.

2. Redistributions in binary form must reproduce the above copyright notice,
   this list of conditions and the following disclaimer in the documentation
   and/or other materials provided with the distribution.

3. Neither the name of the copyright holder nor the names of its
   contributors may be used to endorse or promote products derived from
   this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE
FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY,
OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

### Linux の YRW801 の音色表

`sf2opl4/yrw801.py` の音色表（音程・音量・定位の欄）。Linux の `sound/drivers/opl4/yrw801.c` から作っています。
<https://github.com/torvalds/linux/blob/master/sound/drivers/opl4/yrw801.c>

元のファイルは、次の条件か、GNU General Public License の第 2 版以降かを選べます。このリポジトリは次の条件で受け取っています。

```
Information about the Yamaha YRW801 wavetable ROM chip

Copyright (c) 2003 by Clemens Ladisch <clemens@ladisch.de>
All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions
are met:
1. Redistributions of source code must retain the above copyright
   notice, this list of conditions, and the following disclaimer,
   without modification.
2. The name of the author may not be used to endorse or promote products
   derived from this software without specific prior written permission.

Alternatively, this software may be distributed and/or modified under the
terms of the GNU General Public License as published by the Free Software
Foundation; either version 2 of the License, or (at your option) any later
version.

THIS SOFTWARE IS PROVIDED BY THE AUTHOR AND CONTRIBUTORS ``AS IS'' AND
ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE
ARE DISCLAIMED. IN NO EVENT SHALL THE AUTHOR OR CONTRIBUTORS BE LIABLE FOR
ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS
OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION)
HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT
LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY
OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF
SUCH DAMAGE.
```
