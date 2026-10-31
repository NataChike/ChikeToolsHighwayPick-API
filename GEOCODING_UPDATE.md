# ABR → Nominatimフォールバック対応

この更新は稼働中のABR/OSRM版APIに対する住所検索部分の更新です。地図の再構築は不要です。料金DB・接続点・OSRMキャッシュを上書きしない専用スクリプトを使用してください。

## 仕様

- 座標が指定された地点は従来どおり住所検索を省略。
- ABRで一致しない、精度不足、住所の一部が未一致、タイムアウト、接続失敗のとき、自前Nominatimへ切り替え。
- ABRには整形した住所、Nominatimには入力された元のキーワードを送信。
- Nominatim `/search` の日本国内候補から、ランキング順で最初の有効な座標を採用。駅・施設だけでなく住所・道路・地域など抽象的なキーワードも受け付けます。
- Nominatimの同名施設や地域の代表点が目的地と異なる場合があります。`importance` を一致率としては扱いません。
- 両方で座標を取得できない場合、APIのJSON `detail` に以下をそのまま返します。

> 施設名、住所がヒットしませんでした。住所の番地を無くすなどして、より抽象的なキーワードで再度検索してみてください。

検索結果なしはHTTP 422、どちらかの検索サービスで障害があり最終的に座標を取得できなかった場合はHTTP 503。同じメッセージを返し、障害の種類・利用したサービスはサーバーログへ記録します。入力住所やHTTPリクエストURLはログへ出しません。

## 1. 停止中のNominatimを起動（ラズパイ）

```bash
docker start nominatim
docker logs --since=5m --tail=40 nominatim
docker port nominatim
free -h
```

既存のNominatimコンテナとデータを使い、再作成やデータ再取込は行いません。起動完了後に検索します。既定URLは `http://127.0.0.1:8090` です。`docker port` の結果が異なる場合は、APIの `.env` の `NOMINATIM_URL` を合わせてください。

```bash
curl -fsS --max-time 30 --get 'http://127.0.0.1:8090/search' \
  --data-urlencode 'q=東京駅' --data-urlencode 'format=jsonv2' \
  --data-urlencode 'countrycodes=jp' --data-urlencode 'addressdetails=1'
```

配備スクリプトは東京駅と宇都宮駅の検索を検証します。接続失敗や該当データなしの場合、APIを停止する前に中止します。Nominatim起動後のメモリ・スワップも確認してください。

## 2. 最新ZIPを展開・転送（Windows WSL）

```bash
mkdir -p ~/highway-pick-geocoding-update
python3 -m zipfile -e \
  /mnt/c/Users/taiga/Downloads/ChikeToolsHighwayPick-API-master.zip \
  ~/highway-pick-geocoding-update
scp -r ~/highway-pick-geocoding-update/ChikeToolsHighwayPick-API-master \
  chike@192.168.0.37:~/highway-pick-geocoding-release
```

古いリリースと混ざらない新しいフォルダーを使ってください。

## 3. 住所検索部分だけ反映（ラズパイ）

```bash
bash ~/highway-pick-geocoding-release/deploy_geocoding_update.sh
```

`config.py/geocoding.py/route_service.py/.env` をバックアップし、APIだけを停止して住所検索の変更を反映します。料金DB・地図・接続点・キャッシュは変更しません。途中の失敗はバックアップから戻してAPIを再起動します。

## 4. 確認（ラズパイ）

```bash
cd ~/ChikeToolsHighwayPick-API
venv/bin/python -m scripts.check_geocoding_fallback
curl -sS --max-time 330 \
  -X POST 'http://127.0.0.1:8084/api/highway-pick/route/' \
  -H 'Content-Type: application/json' \
  -d '{"origin":"東京駅","destination":"宇都宮駅"}'
```

座標変換を通過しても、OSRMの道路接続や料金登録不足によるエラー・候補なしは別途発生し得ます。

## 5. 画面でメッセージを表示するための変更（未適用）

添付されたプロジェクトはAPIだけで、画面のソースは含まれていません。既存の画面はHTTPコードだけを表示しているため、APIの更新だけでは指定の文章を表示できません。画面側でJSONの `detail` をエラーメッセージに設定してください。

`frontend/route-response.js` はfetch用の組み込み例です。フロントの実プロジェクトへ自動反映するものではありません。

```javascript
import { readRouteResponse } from './route-response.js';

try {
  const response = await fetch(apiUrl, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  const result = await readRouteResponse(response);
  // 既存の検索結果表示処理へresultを渡す
} catch (error) {
  // React/Vueなどの画面状態へ設定する。innerHTMLには渡さない。
  errorMessage = error.message;
}
```

Axiosの場合は `error.response?.data?.detail` が文字列ならそれを表示します。実際の画面コードに合わせた編集には、そのソースが必要です。

## 検証

ローカル40件のテストが成功。ABR成功時の早期終了、施設名・部分一致・通信失敗からのフォールバック、Nominatim検索パラメーター、元のキーワードの維持、日本国外や不正座標の除外、抽象的な検索語、HTTP 422/503と指定文言、OSRMへ進まない失敗経路を検証しました。実サーバーへの配備・実Nominatim検索・既存画面の動作確認は未実施です。

配備スクリプトは模擬サービス環境で、成功時の反映、失敗時の復元、事前確認失敗時に本番APIを停止しないこと、DBと不足記録の保持を確認しました。画面用fetchヘルパーは指定文言の422/503、正常応答、JSONでない502の4ケースを確認しました。
