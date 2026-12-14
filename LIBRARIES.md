# 利用ライブラリ

ビルド時の Python パッケージ版は requirements.txt に固定。配布版の licenses フォルダにはインストール済みパッケージのライセンスと Python、Tk のライセンスを収録しています。

|構成要素|用途|ライセンス|
|---|---|---|
|CPython 3.14.1 / Tkinter|実行環境、GUI、ハッシュ、ソケット|PSF License、同梱物は Python.txt 参照|
|Tcl/Tk 8.6|GUI|Tcl/Tk License|
|tftpy 0.8.7|TFTP パケット処理・転送制御|MIT|
|pyftpdlib 2.2.0|FTP、FTPS|MIT|
|pyasynchat 1.0.5、pyasyncore 1.0.5|非同期 FTP 処理|PSF-2.0|
|pyOpenSSL 26.5.1|TLS|Apache-2.0|
|cryptography 51.0.1|証明書、鍵、暗号|Apache-2.0 または BSD-3-Clause|
|OpenSSL 3 系|TLS、暗号|Apache-2.0|
|Paramiko 5.1.0|SSH、SFTP|LGPL-2.1|
|bcrypt 5.1.0、PyNaCl 1.6.2|SSH 関連依存|Apache-2.0|
|libsodium|PyNaCl 同梱|ISC 系、LICENSE.libsodium.txt 参照|
|invoke 3.0.3|Paramiko 依存|BSD-2-Clause|
|cffi 2.1.1、pycparser 3.12|ネイティブ連携|MIT-0、BSD-3-Clause|
|psutil 7.2.2|NIC 一覧|BSD-3-Clause|
|PyInstaller 6.22.3|配布用ビルド|GPL-2.0-or-later、配布向け特別例外あり|
|pyinstaller-hooks-contrib|解析用フック|GPL-2.0-or-later ほか、同梱 LICENSE 参照|
|altgraph、pefile、packaging、pywin32-ctypes、setuptools|ビルド依存|MIT、MIT、Apache-2.0 または BSD-2-Clause、BSD-3-Clause、MIT|
|Black、click、mypy_extensions、pathspec、platformdirs、pytokens|開発・整形用|MIT、BSD-3-Clause、MIT、MPL-2.0、BSD-3-Clause、MIT|

Paramiko は改変せず、置き換え可能な Python ソースとして配布版の `_internal/paramiko` に含めています。[Paramiko の配布元](https://pypi.org/project/paramiko/5.1.0/) も参照できます。Windows のランタイム DLL には各提供元の条件が適用されます。
