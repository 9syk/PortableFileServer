# Portable File Server 設計記録

## 実装前の技術選定
Windows x64 の CPython 3.14 と標準 Tk/ttk を採用。日本語のネイティブダイアログを利用でき、ブラウザや常駐サービスは不要。PyInstaller のフォルダ配布で Tcl/Tk、Python、OpenSSL 関連バイナリを同梱し、大きな単一 exe の毎回の展開を避ける。psutil で NIC と IPv4 を列挙する。

- [pyftpdlib API](https://pyftpdlib.readthedocs.io/en/latest/api.html) と 2.2.0 の control、dispatchers、data の実装を確認。FTPHandler、DummyAuthorizer と AbstractedFS の拡張で匿名・通常認証、PORT/EPRT、PASV/EPSV、REST、STOR/RETR、コマンド応答と実転送量を扱う。TLS_FTPHandler は Explicit 用。Implicit は同じ pyOpenSSL の secure_connection を挨拶前に呼び、ハンドシェイク完了後に挨拶する。制御とデータの両方を保護。FTP と Explicit は同一ポートのときだけ共用する。
- [Paramiko ServerInterface](https://docs.paramiko.org/en/stable/api/server.html) と [SFTPServerInterface](https://docs.paramiko.org/en/stable/api/sftp.html) および 5.1.0 の SFTPServer を確認。パスワード・公開鍵、ファイルハンドル、要求処理と応答のフックが利用できる。独立した SSH Transport で sftp サブシステムだけを受け付ける。暗号・証明書は cryptography 等の既存実装に任せる。詳細ログには内部 API も使うため依存版を固定する。
- [OWASP の推奨値](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html)を参考に PBKDF2-HMAC-SHA256 60万回と個別ソルトを採用。認証処理は GUI 外で行う。

## 構成と境界
main.py は GUI、core.py は設定・生成・共有権限・監査、servers.py はリスナーと FTP、secure.py は鍵と SSH。プロトコルごとに待受スレッド、接続ごとに独立した処理スレッドを使う。最大数は全体で制限。設定はメモリ上で更新し、待受ごとの設定を比較して変更対象だけを再構成する。共用待受の構成変更時は残る方式を起動し直す。自動反映と JSON 永続化は独立しており、右上の設定保存だけが書き込みを行う。GUI はタイマーで状態を取得し、ログ保存用スレッドとは上限付きキューで分離。生成は別スレッドで一時ファイルへ分割書き込みし、検証後に同じフォルダで置換する。

外部から指定されたパスの各要素を検査し、再解析ポイント、別ストリーム、特殊名、範囲外を拒否。専用の公開フォルダを用い、設定・鍵・ログを分離する。ローカルで同時にフォルダを差し替えられる管理者や別プロセスは信頼境界内とする。初期状態はループバック、ユーザーなし、起動なし。ファイアウォールは変更しない。

## v1.1 TFTP の追加設計

[RFC 1350](https://www.rfc-editor.org/rfc/rfc1350) と [tftpy 0.8.7](https://pypi.org/project/tftpy/) のソースを確認。MIT の tftpy のパケット解析、送信、ACK 待ち、ブロック番号循環を利用する。標準サーバーの直接書き込みと書き込み前 ACK を避けるため、受信は共有のパス検証と専用一時ファイルを用い、最終 ACK 前に保存を確定する。UDP の初期要求と転送ソケットを分離し、送信元 IP とポートを限定。共通セッション上限と停止処理を適用。TFTP は認証できないので独立権限を設ける。旧設定には UDP 69 を補完し、対象プロトコルには自動追加しない。
