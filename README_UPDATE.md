> **最新の住所検索変更（2026-11-01）**: ABRで特定できないとき、自前Nominatimへフォールバックします。稼働中APIへの今回の反映は **GEOCODING_UPDATE.md** と **deploy_geocoding_update.sh** を使用してください。下記のABRのみという記述は前版の移行説明です。料金DBを再反映する必要はありません。

# ABR住所検索・OSRM参考経路・highway_pick.db対応版

## 処理の流れ

1. 出発地・目的地の住所をABRで座標化。緯度経度が指定された地点はABRを呼びません。
2. 一般道・高速を含む参考経路用OSRMで、出発地から目的地までの経路を取得。
3. 参考経路の形状と全国IC/JCTアンカーを照合し、通過順に一覧化。
4. その並びに沿う入口・出口候補を作り、一般道用・高速用OSRMで区間を計算。
5. `highway_pick.db` の `tolls` から料金を取得。

Google・HERE・Nominatimへの呼び出しはありません。IC/JCTが近接・並行する道路では、形状との照合に誤差が残り得ます。全国の接続点不足修正や既存高速グラフの修正は、このパッケージの対象に含みません。

## 必要な3つのOSRM

| 用途 | ホスト側URL | 道路範囲 |
|---|---|---|
| 一般道区間 | http://127.0.0.1:5000 | 既存surfaceプロファイル |
| 高速区間 | http://127.0.0.1:5001 | 既存highwayプロファイル |
| 参考経路 | http://127.0.0.1:5002 | 一般道と高速を含むcarプロファイル、時間優先、フェリー除外 |

参考経路用には新たに全国地図を構築します。既存2系統のデータはそのまま使います。参考経路はOSRMの時間推定による経路で、渋滞のリアルタイム反映はありません。料金優先経路ではありません。

参考経路の追加構築は、全国版のextract/partition/customizeをもう1回行います。4GBラズパイでは行わず、前回成功したWindows PCのWSL（12GB RAM上限・48GB swap）を使ってください。必要メモリ・ディスク・所要時間は道路数によって変わり、この環境での成功や所要時間は未検証です。全国surfaceと同程度以上の負荷を想定し、ほかの重い処理は止めてください。Piで3系統を同時運用したときの応答時間・メモリ・スワップも確認が必要です。

## 1. WindowsのWSLへ展開

ダウンロードしたZIP名が変わっている場合はコマンドのファイル名を合わせます。古いリリースと混ざらない新しいフォルダーを使ってください。

```bash
mkdir -p ~/highway-pick-abr-osrm-update
python3 -m zipfile -e \
  /mnt/c/Users/taiga/Downloads/ChikeToolsHighwayPick-API-master.zip \
  ~/highway-pick-abr-osrm-update

docker info --format '{{.OSType}}/{{.Architecture}}'
```

Dockerが使えなければWindowsのDocker Desktopを起動し、UbuntuのWSL連携を有効にします。

## 2. WindowsのWSLで参考経路用地図を構築

```bash
tmux new -s osrm-reference
```

tmux内で実行します。

```bash
cd ~/highway-pick-abr-osrm-update/ChikeToolsHighwayPick-API-master
bash deploy/reference/build_reference.sh \
  ~/osrm-japan/downloads/japan-latest.osm.pbf
```

前回使ったPBFと同じものを使用してください。出力は `~/osrm-japan/data/reference`、ログは `~/osrm-japan/logs/reference-日時/` です。各段階の終了コードを記録し、3段階すべて成功すると `SHA256SUMS` を作ります。

出力先にファイルがある場合は上書きせず停止します。失敗時の再実行では `REFERENCE_OUTPUT=~/osrm-japan/data/reference-retry bash ...` のように新しい空の出力先を指定し、以下の転送元もその出力先へ変更してください。extractの途中から再開する機能はありません。

`Ctrl+B` の後に `D` でtmuxから離れられます。戻るには `tmux attach -t osrm-reference`。Windowsの再起動・スリープ・Docker終了・`wsl --shutdown` は構築を中断します。

## 3. 完成後にラズパイへ転送

**WindowsのWSLで実行:**

```bash
ssh chike@192.168.0.37 \
  'mkdir -p ~/osrm-japan/data/reference ~/osrm-reference-runtime'

scp ~/osrm-japan/data/reference/* \
  chike@192.168.0.37:~/osrm-japan/data/reference/

scp \
  ~/highway-pick-abr-osrm-update/ChikeToolsHighwayPick-API-master/deploy/reference/compose.yaml \
  chike@192.168.0.37:~/osrm-reference-runtime/compose.yaml

scp -r \
  ~/highway-pick-abr-osrm-update/ChikeToolsHighwayPick-API-master \
  chike@192.168.0.37:~/highway-pick-abr-osrm-release
```

これらの転送先は新規ディレクトリを想定しています。既に参考経路用OSRMが動いている場合は、その稼働中データへ直接コピーしないでください。

## 4. ラズパイで参考経路用OSRMを起動

**ラズパイのSSHで実行:**

```bash
cd ~/osrm-japan/data/reference
sha256sum -c SHA256SUMS

# 5002番が使われていないことを確認
ss -ltn 'sport = :5002'

cd ~/osrm-reference-runtime
docker compose up -d
docker compose logs --tail=40
```

`running and waiting for requests` を確認してから試します。初回は地図の読み込み・I/Oで時間がかかる場合があります。

```bash
curl -fsS --max-time 180 \
  'http://127.0.0.1:5002/route/v1/driving/139.8818,35.732337;139.967674,35.9388965?overview=false&radiuses=200;200'
```

`code: Ok` を確認します。5002番を使っているサービスがあれば、composeのホストポートと `.env` の `OSRM_REFERENCE_URL` を一緒に変更してください。

## 5. ABRと参考経路を確認してAPIを更新

以前のログではABRが `ConnectError` でした。ABRのサービスを起動し、接続先URLを確認する必要があります。既存 `.env` の `ABR_GEOCODER_URL` を使い、未設定なら `http://127.0.0.1:3000` を使用します。このパッケージはABR本体や住所データをインストールしません。

既存アダプターと同じ `GET /geocode?address=...&limit=1` を使い、GeoJSONの `features[].geometry` と `properties`（score/match_level/coordinates_level/unmatched_address）を検査します。町域の代表点や部分一致は採用しません。ABRの公開形式がこれと異なる場合はアダプターの調整が必要です。

**ラズパイで実行:**

```bash
# ABRがカバーしている、実際の番地を含む住所へ置き換えてください
export ABR_TEST_ADDRESS='東京都千代田区丸の内一丁目9番1号'

bash ~/highway-pick-abr-osrm-release/deploy_tolls_refactor.sh
```

スクリプトは料金DB・ABR住所検索・参考経路OSRMを確認し、成功してから本番APIを停止します。不成功なら本番APIを止めずに終了します。ABRで上の住所を特定できない場合は、対応範囲内の実際の住所に変更してください。

APIの `app/scripts/data/main.py/requirements.txt/.env` をバックアップし、新コード・新料金DBを反映します。途中の失敗は復元します。全国接続点JSON、既存OSRMキャッシュ、不足接続点の記録、一般道・高速OSRMは保持します。OSRMの地図更新ではないため既存キャッシュの版も維持します。

Google/HERE/Nominatimの不要な `.env` 設定と旧コードを削除します。旧料金DBとHEREデータはバックアップに残し、稼働ディレクトリから削除します。依存パッケージの追加はありません。systemdのワーカー設定も変更しません。systemdでURL・DB設定を直接指定している場合は、その指定も更新してください。

## 6. APIの確認

```bash
cd ~/ChikeToolsHighwayPick-API
venv/bin/python -m scripts.validate_toll_db
venv/bin/python -m scripts.check_route_backends --address "$ABR_TEST_ADDRESS"
curl -fsS http://127.0.0.1:8084/health
```

小岩駅・守谷SAのような施設名はABRで住所検索できるとは限りません。既存の出発地座標に加え、`destination_lat` / `destination_lng` を追加しました。両方の緯度経度を指定すれば、ABRを呼ばずに経路検索します。

```bash
curl -fsS --max-time 330 \
  -X POST http://127.0.0.1:8084/api/highway-pick/route/ \
  -H 'Content-Type: application/json' \
  -d '{"origin":"小岩駅前","destination":"守谷SA下り入口", "origin_lat":35.732337,"origin_lng":139.8818,"destination_lat":35.9388965,"destination_lng":139.967674}'
```

画面から施設座標を渡すにはフロントエンド側の対応が必要です（今回はAPIのみ変更）。

ログでは `geocoding_abr_s`、`reference_osrm_s` とOSRM呼び出し数を確認できます。

```bash
sudo journalctl -u fastapi-chiketools-highway-pick-api.service \
  --since '5 minutes ago' --no-pager -n 80
free -h
vmstat 2 5
```

## 料金DB

- 読取専用で `data/highway_pick.db` の `tolls` を参照。
- 車種は既定 `普通車`。旧設定の `normal` は普通車に変換。
- 候補は既定 `route_no=1`。2・3を重複料金として混ぜません。
- 同じ区間の履歴は最新 `searched_at` を採用。同時刻の料金不一致は未確定扱い。
- ETCがNULLのときだけ既存設定に従い通常料金へフォールバック。0円は有効。
- 距離・所要時間はOSRM、料金はDB。ETC2料金の選択や日時別料金検索は未実装。
- 料金行89,954件は変更せず、検索用の索引を追加。
- DB出発日時はすべて `2026-10-01T12:00`。DB候補1とOSRM形状が完全に一致する保証はありません。

旧 `here_matched` レスポンス項目は削除しています。フロントエンドが参照している場合は削除してください。

## 検証

29件のローカルテストが成功。ABRの成功・失敗・低精度時の停止、外部フォールバックなし、目的地座標、参考経路URLと形状、IC/JCTの通過順、料金取得と区間合算、APIのモック応答を検証しました。IC/JCTの順序判定は線分の途中位置も考慮するよう修正しています。

配備の更新・復元はサービス操作を模した隔離環境で確認しました。実際の全国参考グラフ構築、Piでの3系統同時稼働、実ABRの応答形式、実道路経路はこの環境で未検証です。上記の手順で実機確認してから切り替えてください。

## 2026-11-01：実ABR応答への対応

ABR 3.0.51では `unmatched_address` が配列で返ることを確認しました。未一致なしの `[]` を受け付け、`["-1"]` のような未一致要素がある応答はscore=1でも採用しません。旧形式の空文字列も引き続き受け付けます。

実機の試験住所 `東京都千代田区丸の内一丁目9番1号` は「9番」まで一致し「1号」が未一致でした。この住所で配備前検査が失敗するのは意図した動作です。ABR応答の `unmatched_address` が空で、許可された住所精度に達する実際の住所を `ABR_TEST_ADDRESS` に指定してください。確認候補として、応答の `matched_address` と同じ `東京都千代田区丸の内一丁目9` を検索できますが、実機の応答を確認してから使用してください。

この修正にOSRM地図の再構築、ABRデータ削除、既存コンテナの再作成は必要ありません。旧ZIPを転送済みの場合、最新ZIPを別フォルダーへ展開し、そのリリースから配備してください。現在稼働中の旧APIへのファイル単独上書きは不要です。
