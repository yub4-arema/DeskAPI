# DeskAPI

机の裏の 4 台の ESP32＋ピエゾ素子から打撃強度を受け取り、学習した領域とタップ回数で Slack / GitHub Actions / 任意 Webhook を実行します。マイルストーン 1〜5 の USB Serial 版です。BLE は今後の Phase 2 です。

処理は `Source → Grouper → Classifier → GestureFSM → ActionRunner`。PC の受信時刻で打撃をまとめるので、センサー間の時計同期は不要です。

## セットアップ

Python 3.11 以上と [uv](https://docs.astral.sh/uv/) を用意します。リポジトリのルートで次を実行してください。

```powershell
Copy-Item config.example.yaml config.yaml
Copy-Item .env.example .env
cd pc
uv sync
uv run pytest
```

macOS / Linux では `Copy-Item` を `cp` に置き換えます。Python の依存と CLI は `pc/pyproject.toml`、解決したバージョンは `pc/uv.lock` で管理します。uv のキャッシュはリポジトリ内の `.uv-cache/` に置きます。

設定ファイルの既定値はルートの `config.yaml`（なければ `config.example.yaml`）。各コマンドの `--config path/to/config.yaml` で変更できます。`data.samples` / `data.model` と `.env` は設定ファイルのあるディレクトリが基準です。既存の環境変数は `.env` より優先し、`${NAME}` を設定中で展開します。`data/`、`.env`、`.venv/`、ローカル設定は Git 管理外です。

## 実機なしの sim デモ

`pc/` で実行します。外部 API への送信は行いません。

```powershell
uv run deskapi generate-sim-data --taps 100 --seed 42
uv run deskapi train
uv run deskapi monitor --sim --limit 5
uv run deskapi run --source sim --dry-run
```

`http://127.0.0.1:8000` を開いてください。左上シングル、左上ダブル、右上シングル、左下シングル、右下トリプルの自動デモを繰り返します。強度バー、領域、信頼度、タップ回数、接続状態、実行ログを表示します。`dry-run` は秘密情報が空でも動き、HTTP クライアントを作りません。割り当てのない操作は `unmapped` になります。

自分で操作する場合は次を使います。

```powershell
uv run deskapi run --source sim --dry-run --keyboard --port 8000
```

ターミナルの `1`＝左上、`2`＝右上、`3`＝左下、`4`＝右下（Unix のターミナルはキーの後に Enter）。ダッシュボードの領域ボタン、またはブラウザの 1〜4 キーでもタップできます。連打間隔は 150〜400 ms が目安です。Ctrl+C でサーバーと入力処理を終了します。`GET /health` は稼働状態、`GET /state` は直近のイベント、`WS /ws` は状態スナップショットと以後の更新を返します。

`generate-sim-data` は 4 領域それぞれの強度プロファイルに打撃強度の変動とノイズを加えます。既定は取りこぼしなしで、`--dropout 0.05` などで欠測を追加できます。既存 CSV に追記するので、比較実験では `--output ../data/sim-experiment.csv` で別ファイルに分けてください。学習時は `train --samples ../data/sim-experiment.csv --model ../data/sim-model.joblib` と指定できます。sim と実機のデータは分けて学習することを推奨します。sim の精度は実機精度の保証ではありません。

## 配線と取り付け

ESP32 DevKit（classic ESP32 / `esp32dev`）1 台につきピエゾ素子（φ27 mm）1 個をつなぎ、計 4 台を USB ハブで PC に接続します。センサー ID は左上／右上／左下／右下の物理位置と一致する必要はありませんが、一度配置して学習したら固定してください。

センサー 1 台あたりの配線は次のとおりです。GPIO34 は ADC1 の channel 6 です。

```text
3.3V ──100kΩ──┬──100kΩ── GND
               │ Vbias ≈ 1.65V
               └──── ピエゾ片端
                          │
                    1MΩをピエゾと並列
                          │
ピエゾもう片端 ──10kΩ── ADC点 ── GPIO34 (ADC1)
                          │
                          └── BAT54Sで GND / 3.3V へクランプ
```

クランプは ADC 点→3.3V 方向と GND→ADC 点方向にダイオードを配置します（上側カソード＝3.3V、下側アノード＝GND）。BAT54S の実物のピン配置をデータシートで確認してください。基板間で電源を直結せず、各 ESP32 は USB で給電します。ピエゾを ADC へ直接つながず、バイアス・直列抵抗・クランプを入れてください。

机の裏へ同じテープ・向きで 4 個を貼り、ケーブルをたるませて机から浮かせます。セルフパワーの USB ハブを使うと 4 台へ安定して給電できます。学習後に貼り替えたり、ケーブルの固定を変えたりした場合は再学習してください。

## ファームウェア

PlatformIO がある環境で次を実行します。このリポジトリの初期実装環境ではファームウェアのビルド・実機検証は行っていません。

```powershell
cd firmware/desktap_sensor
pio run -e sensor0 -t upload --upload-port COM3
pio run -e sensor1 -t upload --upload-port COM4
pio run -e sensor2 -t upload --upload-port COM5
pio run -e sensor3 -t upload --upload-port COM6
pio device monitor --port COM3 --baud 115200
```

各 env は `SENSOR_ID=0..3` と `TRANSPORT_SERIAL` を設定します。[PlatformIO espressif32 8.0.0](https://github.com/platformio/platform-espressif32/releases/tag/v8.0.0) の Arduino-ESP32 3.x を使用します。`ble0` は `TRANSPORT_BLE` の枠だけで、広告・Notify は TODO です。PC の `sources/ble.py` はありません。

ADC1 の DMA 連続取得を使います。classic ESP32 の [ESP-IDF 定義](https://github.com/espressif/esp-idf/blob/v5.5/components/soc/esp32/include/soc/soc_caps.h) は DMA 周波数の下限を 20 kHz としているため、40 kHz 取得から各 5 サンプルの最大偏差を選び、ピークを残して実効 8 kHz にします。API は [Espressif の連続 ADC ドライバ](https://docs.espressif.com/projects/esp-idf/en/v5.5/esp32/api-reference/peripherals/adc_continuous.html) に基づきます。無音時の EMA で基準値を追従し、閾値を超えると 20 ms の peak と energy を採取、その後 80 ms を不応期にします。energy は二乗和を 256 で割り uint16 に飽和させます。

シリアルプロトコル（115200 bps）：

```text
HELLO,0                    起動時と2秒ごと
T,0,12,10450,932,18200      id, seq(uint16), t_local_ms(uint32), peak, energy
TH,100                     PC→ESP32：閾値変更（1〜4095、改行が必要）
DEBUG,1                    PC→ESP32：S,<raw> の波形表示を有効化
DEBUG,0                    PC→ESP32：波形表示を停止
```

波形表示は 115200 bps に収まるよう 500 Hz に間引きます。`HELLO` / `T` と混在するため、プロッタ側は `S,` 行を選んで表示します。PC の受信処理は `S,`、起動ログ、不正行を無視します。閾値変更は揮発性で、リセット時に既定値 80 に戻ります。モニターやプロッタと DeskAPI は同じ COM ポートを同時に開けないため、片方を閉じて切り替えてください。

## 実機の校正と CLI

`pc/` で、まず `scan` に 4 台が出ることを確認します。`source.ports: auto` は `HELLO` の ID で対応を判定し、重複 ID はエラーにします。明示的に `ports: [COM3, COM4, COM5, COM6]` と指定することもできます。読み取りは各ポートのスレッドから asyncio キューへ渡し、切断時には同じポートへの再接続を試みます。抜き差しで COM 名が変わった場合は再起動してください。

```powershell
uv run deskapi scan
uv run deskapi monitor --limit 20
uv run deskapi calibrate --region top_left --taps 20
uv run deskapi calibrate --region top_right --taps 20
uv run deskapi calibrate --region bottom_left --taps 20
uv run deskapi calibrate --region bottom_right --taps 20
uv run deskapi train
uv run deskapi run --source serial --dry-run
```

各領域を案内に従って 150 ms 以上空けて叩きます。最初に `monitor` で 1 打撃 1 行かつ `present=4/4` の割合が 95% 以上になるよう閾値・取り付けを調整してください。`seq_loss` は受信 seq の欠番率、`missing_sensors` は打撃に含まれなかったセンサー数の割合で、別の指標です。閾値を超えないセンサーは送信しないので、欠測がすべて通信障害とは限りません。

学習は各領域最低 5 件が必要です。既定の `StandardScaler + KNeighbors(k=5)` を 5-fold CV で評価し、精度と混同行列を表示して全データで学習・保存します。`train --algorithm logistic` で LogisticRegression と比較できます。特徴は 4 台分の `log1p(peak)` / `log1p(energy)` と、それぞれの合計に対する比率の計 16 次元です。実機ではまず CV 精度 90% 以上を目標にしてください。モデルは joblib なので、自分が生成した、または信頼できるファイルだけを読み込んでください。

`group_window_ms`（既定 40 ms）の境界から次の打撃として扱い、欠測は 0 で埋めます。`min_confidence`（既定 0.6）未満は `unknown` としてカウントせず、連続ジェスチャーもそこで区切ります。`tap_gap_ms`（既定 400 ms）以内の同一領域のタップをまとめ、無音または別領域へのタップで確定します。2 回以上の割り当てのない領域はシングルを即確定します。その他は無音待ちに加えて集約窓の分だけ確定に余裕を設けます。

## アクションの設定

`config.example.yaml` の `actions` に `(region, taps)` とアクションを定義します。同じ組み合わせの重複は許可しません。秘密情報はルート `.env` へ置きます。

- `slack_webhook`: `.env` の `SLACK_WEBHOOK_URL` と設定の `text` を使って POST。
- `github_dispatch`: `.env` の `GITHUB_TOKEN` を Bearer 認証に使い、`repo` / `workflow` / `ref` と任意の `inputs` で workflow dispatch。
- `webhook`: `url` / `method`（既定 POST）、任意の `json` / `headers` を使って送信。`url: ${CUSTOM_WEBHOOK_URL}` のように環境変数を利用可能。

API は httpx の非同期処理で実行し、センサー受信を止めません。タイムアウトは 10 秒、失敗時の自動再送は行いません（重複実行を避けるため）。ログには URL、トークン、レスポンス本文を出しません。まず `--dry-run` で割り当てを確認してください。`--dry-run` を外すと実際の外部 API を呼び出します。GitHub のトークンには対象 workflow を dispatch できる権限が必要です。

ダッシュボードは `127.0.0.1` のみで待ち受けます。`POST /sim/{region}` は sim 起動時のみ利用できます。

## テスト

```powershell
cd pc
uv run pytest
```

集約の窓境界と 0 埋め、serial の行パース・ID 対応・スレッド終了、seq 周回・欠番、シングル／ダブル／トリプルと領域割り込み、学習の CV と独立 sim データ、API ペイロード・エラー・dry-run、CLI、WebSocket、パイプライン全経路を検証します。外向き HTTP は `httpx.MockTransport` で置換し、ダッシュボードはインプロセスで検証します。
