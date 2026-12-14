# 検証記録

2026-12-14、Windows 11 x64（ビルド 26300）、CPython 3.14.1。127.0.0.1 と一時フォルダを使用。FTP 系は ftplib / FTP_TLS（Implicit は接続直後に SSL ソケット化）、SFTP は Paramiko で実通信した。外部の試験機器は使用していない。

## 再実行

ビルド後にプロジェクト直下の PowerShell から実行する。GUI テストにはデスクトップ、通信テストにはループバック接続、large_test には約 5.3 GB 以上の空きが必要。

```powershell
.venv/Scripts/python -m unittest -v
.venv/Scripts/python -X utf8 large_test.py
.venv/Scripts/python -X utf8 smoke.py
```

smoke.py は最新の dist 配下のアプリを日本語名の別フォルダにコピーし、一時ユーザーと一時ポートを設定して exe を起動する。テストの認証情報を公開版に同梱しない。

## 実施結果

unittest の18件はすべて成功。

|テスト|確認内容|
|---|---|
|test_tftp|UDP 上で 0、1024、21196 B を双方向転送。blksize・tsize、TRACE のブロックと完了ログを確認|
|test_tftp_permissions|FTP と同番号の TCP / UDP、書込・上書き・範囲外拒否、未完了ファイルの除去、再起動|
|test_tftp_retry|ACK 欠落時の再送、重複 DATA の二重書込防止、最終 ACK 再送、既存ファイル置換|
|test_tftp_curl|Windows curl 8.22.0 で認証なしの 21196 B 往復、1468 B ブロック、内容一致|
|test_gui|旧設定を読み込み TFTP が無効かつ UDP 69、FTP 設定維持を確認。Tk の6タブ生成、ユーザー登録、平文パスワード非保存、上書き確認の拒否と許可（ダイアログ応答を模擬）、生成、終了|
|test_ftp|アクティブ・パッシブの STOR、NLST、RETR、SHA-256 一致|
|test_secure|Explicit と Implicit のそれぞれでアクティブ・パッシブ、TLS 証明書検証、往復 SHA-256 一致。SFTP パスワード認証、フォルダ、往復バイト一致、改名・削除|
|test_shared|同一ポートで FTP と Explicit FTPS|
|test_import|別パスの PEM 証明書・鍵、SSH 鍵を再読込、指紋一致、Explicit FTPS 匿名ログイン・一覧|
|test_ssh_key|SFTP 公開鍵認証、シェル拒否、上位パス拒否、TRACE の READ / WRITE・ステータス・実バイト数|
|test_parallel|FTP 4クライアント、REST 5000、実転送 1043576 B、アップロード中の管理側切断、解放・再起動|
|test_large_transfer|100000000 B 生成後に FTP で往復転送、サイズ・SHA-256 一致|
|test_limit|上限1で2接続目を拒否|
|test_restrictions|FTP 認証失敗、匿名、権限・範囲外拒否、接続・切断、コマンド・応答、PASS マスク、日別ファイル保存|
|test_failures|ポート競合、公開先なし、上書き禁止、途中キャンセル、空き容量超過指定で既存ファイル維持、一時ファイル削除|
|test_sizes|0、1、100、1024、21196、100000000 バイト生成・実測一致|
|test_modes_and_links|4生成方式、UTF-8 端数、10進・2進換算、ハードリンク拒否|
|test_junction|NTFS ジャンクションを実際に作成し、範囲外ファイルのパス拒否、FTP 一覧から除外、移動拒否|

large_test.py でゼロ埋めファイルを分割書き込みし、次の2件で指定値・実測値が一致。SHA-256 は生成時の計算値。

|バイト数|SHA-256|
|---:|---|
|1000000000|bc17f06f9d9b5f6f79ca189a1772b1a3a38d6e40c45bec50f9c4f28144efddca|
|4294967297|fbb82f7b353676bb562eb82157fcf0ea42c36492ca13ee56dbf82c08b6802c5c|

smoke.py でコピーした配布版 exe の起動、全方式同時待受、FTP、Explicit / Implicit FTPS の両転送モード、SFTP の転送・操作、TFTP の送受信、終了とログ保存に成功。

## 未実施の試験と確認方法

- Windows 10、開発ツールのない Windows 10 / 11、オフライン、標準ユーザーでの独立試験。各環境でネットワークを切り、ZIP をユーザーの書込可能な場所に展開する。昇格や追加インストールなしで exe を起動し、ファイル生成とループバック転送を確認する。終了後フォルダを移し、設定・指紋と生成物を確認する。
- 実機器・別 PC、FileZilla、WinSCP、Windows ftp、curl（TFTP 以外）、OpenSSH との相互運用。隔離 LAN の IP を指定して必要なポートだけ許可し、README の各方式で接続する。FTP 系では両モードと EPRT / EPSV を試す。ログで IP、データ接続、応答、暗号方式とセッション ID を照合する。匿名の Implicit FTPS も確認する。TFTP は実機から GET と PUT を行い、動的 UDP ポートの通過とハッシュ一致を確認する。TFTP でのブロック番号循環と長時間転送は未実施。
- 1 GB 以上のネットワーク転送、途中の物理断、複数方式での長時間負荷。4 GiB＋1 B を生成し、各方式で送受信しながら別のファイルを生成する。送受信両端で Get-FileHash を照合する。途中で回線を切り、ログの実転送量と残存ファイル、再開後のハッシュを確認する。
- 日付をまたぐログローテーション、過負荷時の欠落数、全 GUI 操作の目視、異なる DPI。TRACE で通信を継続し、日別ファイル、検索、フィルター、コピー、エクスポート、自動スクロール、欠落件数を確認する。実ディスクを満杯にはしていない。専用の小容量ボリュームで生成中の書込失敗を試す。
- シンボリックリンク全種、他ホストからの不正なデータ接続、全権限組み合わせ、第三者によるセキュリティ監査は未実施。専用の検証フォルダでリンク先が一覧や読書きに使えないこと、権限を一つずつ外した操作が拒否されることを確認する。ローカルで同時にパスを差し替える用途には使わない。
