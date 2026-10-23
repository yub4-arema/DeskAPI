# DeskAPI 実装計画 — 机を叩いて API を実行する

## Context
机の裏に振動センサーを 4 個貼り、打撃ごとの**相対ピーク強度**から叩いた領域（4 象限）を、**タップ回数**から操作を判定して API（Slack / GitHub Actions / 任意 Webhook）を実行する。TDOA や時刻同期は使わない。机の材質や共振で強度は距離に比例しないため、「最大強度のセンサー」ではなく**領域ごとに叩いて学習させた分類器**を使う。JPHACKS 向けの最低ラインは「4 領域の識別 + シングル/ダブルタップ」。

リポジトリは README だけの状態なので新規に作る。確定した方針：
- センサー：**ESP32 + ピエゾ素子**（自作）を 4 台。ファームが打撃ごとのピーク値を送る
- 通信：**まず PC と USB で有線接続**（給電もシリアル通信も USB 1 本）。BLE の取りこぼしや給電の問題を後回しにして、検出と分類を先に検証する。BLE は後から Source を差し替えて追加する
- PC：**Python**（pyserial / scikit-learn / httpx。BLE 段階で bleak を追加）
- UI：**CLI と、簡単な Web ダッシュボード**（4 センサーの強度バー・判定結果・ログ）

## 全体構成
```
[ESP32+Piezo ×4] --USB Serial (Phase 1) / BLE notify (Phase 2)--> {id, seq, t_local, peak, energy}
  PC: Source → Grouper(同じ打撃の測定値を束ねる) → Classifier(領域) → GestureFSM(回数) → ActionRunner(API)
                                                                    └→ Dashboard (WebSocket)
```
Source は `async def readings() -> AsyncIterator[SensorReading]` という共通インターフェースにする。serial、sim、ble のどれでも後段のコードは変わらない。

## ディレクトリ構成
```
firmware/desktap_sensor/        PlatformIO (Arduino-ESP32 core 3.x)
  platformio.ini                env ごとに -DSENSOR_ID=0..3、-DTRANSPORT_SERIAL / -DTRANSPORT_BLE
  src/main.cpp                  検出ロジックは共通。出力部分だけ #ifdef で切り替える
pc/
  pyproject.toml                uv 管理。依存: pyserial numpy scikit-learn joblib httpx pyyaml python-dotenv fastapi uvicorn typer（bleak は extras に）
  deskapi/
    models.py        SensorReading / TapEvent / Gesture の dataclass
    config.py        config.yaml と .env の読み込み
    sources/serial.py  4 つの COM ポートをそれぞれスレッドで読み、asyncio.Queue に入れる。ポートと sensor_id の対応は起動時の HELLO 行で自動判定
    sources/sim.py     擬似センサー（領域ごとの強度プロファイル + ノイズ + 取りこぼし率）。キーボード操作モードあり
    sources/ble.py     （Phase 2）bleak で 4 台に同時接続し、切断されたら再接続
    grouper.py       同じ打撃のまとめ方
    classifier.py    学習・保存・推論（信頼度付き）
    gestures.py      タップ回数を数える状態機械
    actions.py       slack_webhook / github_dispatch / webhook。--dry-run に対応
    dashboard/server.py, static/index.html
    cli.py           typer のエントリポイント
  tests/
config.example.yaml, .env.example, data/（サンプル、モデル。git 管理外）
```

## 1. ハードウェア（センサー 1 個あたり）
- ピエゾ素子（φ27 mm）に 1 MΩ を並列につなぐ → 10 kΩ を直列に挟む → **ADC1** の端子（GPIO34 など）へ。BLE を入れる段階に備えて ADC2 は使わない
- 100 kΩ ×2 の分圧で 1.65 V にバイアスし、両極性を測る。過電圧対策に BAT54S で 3.3 V/GND へクランプする
- 取り付け方は 4 個とも同じにする（同じ両面テープかホットボンド、同じ向き）。学習データが変わってしまうので、学習後は貼り直さない
- **Phase 1 の給電**：PC に USB ハブ（セルフパワーを推奨）をつなぎ、ESP32 を 4 台つなぐ。ケーブルが机に触れると振動を拾うので、ケーブルはたるませて机から浮かせる
- **Phase 2 の給電**：モバイルバッテリーか LiPo（例：M5Atom Lite + バッテリーベース）。Phase 1 で実際の消費電流を測っておく

## 2. ファームウェア `firmware/desktap_sensor/src/main.cpp`
- ADC 連続（DMA）モードで約 8 kHz サンプリング。`x = |raw − baseline|`。baseline は無音時の EMA で追従させる
- トリガー：`x > THRESHOLD` で開始 → 20 ms の窓で `peak = max(x)`、`energy = Σx²`（スケールして uint16 に収める）を取る → 80 ms の不応期で余韻による再トリガーを防ぐ
- **Serial 出力（Phase 1）**：115200 bps のテキスト行
  - 起動時と 2 秒ごと：`HELLO,<id>`
  - 打撃ごと：`T,<id>,<seq>,<t_local_ms>,<peak>,<energy>`
  - デバッグ用：`S,<raw>` で生の波形を流すモード（シリアルプロッタで閾値を調整するため）
- **BLE 出力（Phase 2）**：デバイス名 `DeskTap-<id>`、独自 UUID の Notify。12 バイト LE：`u8 id, u8 flags, u16 seq, u32 t_local_ms, u16 peak, u16 energy`
- `seq` を連番にして、PC 側で取りこぼしを検出できるようにする
- 閾値はシリアル入力（`TH,<value>`）で変更できるようにする

## 3. PC 側パイプライン
**grouper.py（同じ打撃の対応付け）** — 最初の値を PC が受け取った時刻から `group_window_ms`（初期値 40 ms。BLE では 60 ms）の間に届いた各センサーの値を 1 つの TapEvent にまとめる。届かなかったセンサーは 0 で埋める（「閾値を超えなかった」こと自体が情報になる）。USB シリアルは遅延が小さく安定しているので窓を狭くできる。ダブルタップの間隔は 150 ms 以上あるので、別の打撃と混ざらない。

**classifier.py** — 特徴量は `log1p(peak)` と `log1p(energy)` を 4 センサー分（8 次元）とし、合計で正規化した比率を加える。モデルは `StandardScaler + KNeighbors(k=5)`（少ないサンプルで安定）にし、比較用に `LogisticRegression` を使えるようにしておく。予測確率が `min_confidence` 未満なら `unknown` として捨てる（誤発火を防ぐ）。保存は joblib。学習データには source の種類（serial/ble）を記録する。通信方式が変わってもピーク値自体は変わらないので、そのまま流用できる見込み。

**gestures.py** — 領域ごとの状態機械。同じ領域を `tap_gap_ms`（初期値 400 ms）以内に再び叩けば回数を +1。無音が続くか別の領域が叩かれたら確定して `Gesture(region, count)` を出す。最適化として、その領域に count ≥ 2 の割り当てがなければ待たずにすぐ確定する（シングルタップの遅延をなくす）。

**actions.py** — `config.yaml` の割り当てで `(region, count)` → アクションを引く。ブロッキングを避けるため httpx の async で実行する。秘密情報は `.env` に置く。
```yaml
source: {type: serial, ports: auto}   # auto = HELLO 行で ESP32 を自動検出
gesture: {group_window_ms: 40, tap_gap_ms: 400, min_confidence: 0.6}
actions:
  - when: {region: top_left, taps: 1}
    type: slack_webhook          # SLACK_WEBHOOK_URL
    text: ":bell: 机がノックされました"
  - when: {region: top_left, taps: 2}
    type: slack_webhook
    text: "今から休憩します"
  - when: {region: top_right, taps: 1}
    type: github_dispatch        # POST /repos/{repo}/actions/workflows/{workflow}/dispatches, GITHUB_TOKEN
    repo: owner/repo
    workflow: deploy.yml
    ref: main
  - when: {region: bottom_right, taps: 3}
    type: webhook
    url: ${CUSTOM_WEBHOOK_URL}
    method: POST
```

## 4. CLI（`deskapi …`）
| コマンド | 内容 |
|---|---|
| `scan` | COM ポートを走査し、`HELLO,<id>` を返す ESP32 と sensor_id の対応を表示（BLE 段階では `DeskTap-*` も） |
| `monitor [--sim]` | まとめた後の 4 次元強度と取りこぼし率（seq の欠番、欠けたセンサー数）を表示。閾値の調整用 |
| `calibrate --region top_left --taps 20` | 案内に従って叩かせ、ラベル付きで `data/samples.csv` に追記 |
| `train` | 5-fold CV の精度と混同行列を表示し、`data/model.joblib` に保存 |
| `run [--source serial|sim|ble] [--dry-run] [--port 8000]` | 本番のパイプラインとダッシュボード |

## 5. ダッシュボード
FastAPI と WebSocket `/ws` を使い、TapEvent・判定・Gesture・アクション結果を送る。`index.html` は素の JS で、机の図（4 象限のハイライト）、4 本の強度バー、センサーの接続状態、実行ログを表示する。

## マイルストーン
1. シミュレーター上で grouper → classifier → gestures → actions(dry-run) を通す。ハードがなくても開発とデモができる
2. センサー 1 個を USB でつなぎ、ファームを作る。シリアルプロッタで波形を見て閾値を決め、`monitor` で 1 打撃 1 行になっていることを確認
3. センサーを 4 個にし（USB ハブ経由）、`calibrate` / `train` で 4 領域を識別（**最低ライン**）
4. シングル/ダブルタップと Slack・GitHub Actions を接続し、ダッシュボードを作る（**最低ライン。有線のままデモ可能**）
5. トリプルタップと任意 Webhook、仕上げ
6. **BLE 化**：`TRANSPORT_BLE` でビルドし、`sources/ble.py` を追加、バッテリーで給電する。`monitor` で有線のときと欠番率と強度分布を比べ、必要なら学習し直す

## リスクと対策
- **USB ケーブル経由の振動**：ケーブルを机から浮かせる。拾ってしまう場合はケーブルを固定してから学習する
- **BLE の取りこぼし、4 台同時接続（Phase 2）**：`monitor` で欠番率を有線と比べる。Windows で 4 台が不安定なら、受信機用の ESP32 を 1 台置き、ESP-NOW で集約して USB シリアルで PC に送る方式にする（serial Source をそのまま流用できる）
- **余韻による多重トリガー**：不応期と閾値をシリアルプロッタと `monitor` で調整する

## 検証
- `pytest`：grouper（窓の境界、欠けたセンサーの 0 埋め）、serial の行パース、gestures（1/2/3 回、別領域による割り込み、即時確定）、classifier（シミュレーターのデータで精度 95% 以上）、actions（httpx の MockTransport でリクエスト内容を検証）
- `deskapi run --source sim --dry-run`：キーボードで擬似タップし、ダッシュボードとログで全経路が動くことを確認
- 実機（有線）：`monitor` で 4 センサーがそろう率 95% 以上 → 各領域 20 回の `calibrate` → `train` の CV 精度 90% 以上 → `run` で実際に Slack に投稿されることを確認
