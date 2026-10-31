# OSM → tolls 名称解決・未解決キュー分離版

IC/JCT名の取得元はOSMなので、ABR/Nominatimの列は新しい名前解決には使用しません。ABR/Nominatimによる住所・施設検索は今回の変更対象ではなく、そのままです。

## テーブルと役割

### 確認済みの名称対応：ic_jct_master

| 列 | 内容 |
|---|---|
| id | マスターID（自動採番整数） |
| osm_name | 経路上の元のOSM名。重複不可 |
| ic_jct_name | tollsのfrom_name/to_nameに存在する正式名 |

検索時に、このテーブルへ未解決名を仮登録することはありません。人が確認した対応だけを登録します。1つの正式名に複数のOSM名を対応させることはできます。

### 未解決の記録：not_found_ic_jct

| 列 | 内容 |
|---|---|
| id | UUID v4文字列。初回だけランダム生成し、再検出でも同じIDを保持 |
| osm_name | 見つからなかったOSM名。重複不可 |
| first_seen | 初回検出日時（UTC） |
| last_seen | 最終検出日時（UTC） |
| occurrences | 検出された検索回数。同じ検索内での重複は1回 |
| status | open / resolved / ignored |
| master_id | 解決に使ったマスターID。未解決・対象外はNULL |

正式名が後からtollsへ直接追加されて解決した場合は、status=resolved、master_id=NULLになります。未解決記録は履歴として保持し、削除しません。

## 検索時の動作

1. 参考経路からすべてのIC/JCT名を抽出。
2. tollsの名前との直接一致、登録済みOSM対応、既存の表記正規化を使って料金名を解決。
3. 解決できない名前だけnot_found_ic_jctへ保存。同じ名前は日時と回数だけ更新。
4. 登録済みの対応は、料金照合・JCT料金区間合算にも適用。

区間A→Bの料金がなくても、AとBの名前自体がtollsに存在すれば名称不足として記録しません。名前の存在はtolls全体で確認し、実際の料金取得は従来の車種・候補番号設定に従います。

OSRMの接続点や表示上の元の名前は変えず、料金照合の境界だけ正式名へ変換します。同じ別名の正規化結果が複数の正式名へ対応する場合は推測せず、未解決として扱います。

## ローカルDBをPythonで更新する

`deploy_osm_name_master_update.sh`はサーバー配備用です。APIの停止・コードコピー・再起動を担当し、DBのバックアップ・テーブル作成・旧版からの移行・失敗時の復元は、すべてPythonファイル `scripts/migrate_osm_name_master.py` に任せます。

**ローカルDBだけを更新する場合、シェルの実行は不要です。** Python 3.10以降の標準ライブラリだけで実行できます。API用のvenv、依存パッケージ、`.env`、サービス起動は不要です。ただし、同梱の `app/services/ic_jct_names.py` を読み込むため、ZIPのフォルダー構成は保持してください。

ZIPを展開した `osm-name-resolution-update` フォルダーで実行します。`--db`は更新したい実際のDBパスに置き換えてください。存在しないパスを指定しても空DBは新規作成しません。

### Windows PowerShell

```powershell
# 検証のみ。元DBは変更しません。
py scripts/migrate_osm_name_master.py --db "C:\work\highway_pick.db" --dry-run

# 更新。元DBのバックアップを自動作成してから移行します。
py scripts/migrate_osm_name_master.py --db "C:\work\highway_pick.db"
```

### WSL / Linux

```bash
python3 scripts/migrate_osm_name_master.py --db "$HOME/work/highway_pick.db" --dry-run
python3 scripts/migrate_osm_name_master.py --db "$HOME/work/highway_pick.db"
```

- `--dry-run`は一時コピーで実際の移行を検証します。DBサイズ相当以上の一時ディスク空き容量が必要です。
- 更新時はDBと同じフォルダーに `highway_pick.backup-日時-識別子.db` を保存し、結果の `backup` にパスを表示します。バックアップはSQLiteのbackup APIで作るため、WAL内の確定済みデータも含みます。
- `--backup-to "保存先.db"`で保存先を変更できます。既存バックアップは上書きしません。検証や更新中に失敗した場合、スキーマ変更はロールバックします。
- `tolls`の既存料金行は変更しません。作成済みの新テーブル・不足履歴は保持し、再実行しても重複しません。旧版の4列マスターがある場合は下記の移行を行います。
- 更新対象DBを利用中のAPIやDB編集ツールは停止して実行してください。サーバー側では下記の配備シェルが対象APIを停止します。
- **ローカルとサーバーは別DBなので、それぞれに同じPython移行を実行してください。** ローカルDBの更新だけではサーバーは変わりません。古いローカルDBで本番DBを上書きすると、本番だけの料金追加や不足履歴を失うため、配備ZIPにDBは含めません。

手動で元に戻す場合もPythonを使えます。APIを停止し、バックアップの正確なパスを指定します。復元前のDBも別途自動バックアップします。

```bash
python3 scripts/migrate_osm_name_master.py \
  --db "$HOME/work/highway_pick.db" \
  --restore-from "$HOME/work/highway_pick.backup-実際の日時と識別子.db"
```

## 反映手順

このZIPは稼働中APIへの差分更新用です。料金DBを含まず、首都高CSV追加後のDBを保持します。地図の再構築・コンテナの再作成・依存関係の追加は不要です。

### WindowsのWSLで展開・転送

```bash
python3 -m zipfile -e \
  /mnt/c/Users/taiga/Downloads/osm-name-resolution-update.zip \
  "$HOME"

scp -r ~/osm-name-resolution-update \
  chike@192.168.0.37:~/osm-name-resolution-release
```

転送先は新しいフォルダーを使い、前版のファイルと混ぜないでください。

### ラズパイで反映

```bash
bash ~/osm-name-resolution-release/deploy_osm_name_master_update.sh
```

対象APIだけを停止し、コード・設定と**現行DB全体**をバックアップします。その後コードとテーブルを移行し、検証・API再起動を行います。首都高を含むtollsの料金行、OSRM地図、接続点、不足接続点の記録は変更しません。

移行に失敗した場合は、SQLiteのbackup APIでDBを戻し、コードも復元します。DBの復元に失敗した場合はAPIを停止したまま明示的に通知します。反映中は別のDB編集・料金インポートを実行しないでください。

## 前版を適用済みの場合

旧 `id, ic_jct_name, nominatim_name, abr_name` のマスターと `ic_jct_name_observations` がある場合、自動移行します。

- 旧テーブルはそれぞれ `ic_jct_master_legacy` / `ic_jct_name_observations_legacy` として退避し、削除しません。
- 取得元が明示的にosmの観測履歴だけを新しい不足テーブルへ移行し、検出日時と回数を保持します。新しい不足IDはUUIDになります。
- tollsに存在する正式名へ修正済みのOSM対応は、新マスターへ移行して解決済みにします。
- 未解決名は新マスターへ入れず、不足テーブルだけへ移行します。
- 旧nominatim_name/abr_nameだけにある別名は、OSM由来と確認できないため自動転用しません。旧テーブルに保存されているので、必要なOSM対応だけ確認して新規登録してください。
- 作成・移行は再実行しても重複しません。退避先の名前が既に使われているなど不整合があれば、勝手に上書きせず中止します。

## 運用

まず通常のルート検索を行います。不足名は次で確認します。

```bash
cd ~/ChikeToolsHighwayPick-API
venv/bin/python -m scripts.ic_jct_master
```

既定ではopenだけを表示します。出力にはUUID、osm_name、日時、回数、状態に加え、現在のresolved_nameと未解決の理由が含まれます。

### 不足名を正式名に対応付ける

例：「与野入口」がtollsの「与野」と同じICだと確認できた場合。UUIDは実際の一覧に表示されたものへ置き換えます。

```bash
venv/bin/python -m scripts.ic_jct_master \
  --resolve 'ここに一覧のUUID' --name '与野'
```

これにより、確認済みマスターへの登録と、不足記録のresolved/master_id更新を同時に行います。UUID・初回日時・検出回数は保持します。**次回検索から料金照合に反映され、API再起動は不要です。**

### 先に対応表だけ登録する

```bash
venv/bin/python -m scripts.ic_jct_master \
  --add --osm-name '与野入口' --name '与野'
```

正式名がtollsに存在しない場合や、他の対応と競合する場合は登録できません。料金行を新たに作成する機能ではありません。

### 誤検出などを対象外にする

```bash
venv/bin/python -m scripts.ic_jct_master --ignore 'ここに一覧のUUID'
```

再検出されても履歴を更新するだけでopenに戻しません。これは不足リストの管理であり、OSRM経路やIC候補そのものを削除する操作ではありません。再確認する場合:

```bash
venv/bin/python -m scripts.ic_jct_master --reopen 'ここに一覧のUUID'
```

### 全履歴・確認済み対応を見る

```bash
venv/bin/python -m scripts.ic_jct_master --all
venv/bin/python -m scripts.ic_jct_master --list-master
```

マスターの対応先を修正する場合、上のlist-masterに表示された整数IDを使います。以下の123は例です。

```bash
venv/bin/python -m scripts.ic_jct_master --set 123 --name 'tollsにある正式名'
```

SQLツールで直接対応表を変更した場合は、次のコマンドで不足記録の状態をまとめて再判定できます。検索時もその検索で観測した名前の状態を再判定します。

```bash
venv/bin/python -m scripts.ic_jct_master --refresh
```

対応を削除・無効化した結果、名前を解決できなくなれば、対象外記録を除いて再びopenになります。同名の別地域ICなどを安易に同じ正式名へ対応させないでください。今回のマスターは名称だけの対応で、座標による同名ICの識別機能ではありません。

## 補足

- APIユーザーchikeにDBと保存ディレクトリの書き込み権限が必要です。料金は読み取りのみですが、名称テーブルは検索時に書き込みます。保存失敗は503として通知します。
- 新マスターと不足テーブルはhighway_pick.db内です。今後料金DBを入れ替える際、この2テーブルも保持・移行してください。
- 名前不足と、OSRM接続点不足・区間料金不足は別です。名称対応だけで接続点の欠落や誤検出は直りません。
- ABR/Nominatimの住所検索処理・画面コードは変更しません。
- `osm_name_resolution.sql` は新規構成の確認用です。旧版からの移行はSQLを直接実行せず、配備スクリプトまたは `python -m scripts.ic_jct_master --init` を使ってください。

## 検証

既存機能を含む82件のテストが成功しました。UUID、重複防止、マスターへの仮登録禁止、解決・対象外・再開、名称不足と区間料金不足の区別、別名の料金取得とJCT合算、競合の拒否、旧版移行と履歴保持、同時検索を検証しています。

実DBコピーでも不足記録→確認済み対応の登録→料金取得を確認し、tolls全行が変更されていないことを照合しました。配備は模擬サービス環境で、新規・旧版適用済みの両方について成功とコード/DB復元を確認しました。実機への反映は未実施です。

同梱の開発用テストは、差分を反映したAPIソース内で次のように実行できます。

```bash
python3 -m unittest discover -s tests -p test_ic_jct_master.py -v
```

Python移行についても、依存パッケージなしでのCLI実行、dry-run時の元DB不変、バックアップ・復元、WAL内データ、旧版移行、再実行時の履歴保持、失敗時のロールバックを検証しています。
