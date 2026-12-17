# Windows / Linux からのセットアップ手順（Mac なし）

Mac を使わずに Windows または Linux から **MuseDive for iPhone** を導入し、AssistiveTouch の丸ボタンから**テキスト入力（チャット）**で Muse に画面操作を頼むための手順書です。

> **現在の検証状況（正直な前提）**
> - 本手順の Windows / Linux 経路（未署名 IPA のサイドロード、`bless` による BLE ペアリング、slim 構成での実機動作、テキスト Intent の実機動作）は **実機未検証** の項目を含みます。各セクションに未検証箇所を明記しています。
> - 音声機能（マイク録音・読み上げ）はこの経路では必須にしません。テキストチャットで操作し、返答はバナー（通知またはライブアクティビティ）で受け取ります。

---

## 事前に準備するもの

- **iPhone**（iOS 27 以降。リポジトリのビルド設定 `IPHONEOS_DEPLOYMENT_TARGET = 27.0` に準拠）
- **BLE 対応の ESP32 ボード**（ESP32-S3 / C3 / C6 / 初代 ESP32。M5Stack Cardputer ADV / CoreS3 / Seeed XIAO ESP32S3 など）と USB ケーブル
- **Muse アカウント ＆ SDK トークン**（[gadgets.muse.ai](https://gadgets.muse.ai/settings/sdk-tokens) で `mgst_...` を発行。[Gadget SDK Terms](https://gadgets.muse.ai/sdk-terms) の範囲で使用）
- **Windows 10/11 PC**（または Linux PC）
  - Bluetooth LE ペリフェラル対応アダプタ
  - Python 3.10 以降
  - Chrome または Edge（ESP32 ファーム書き込み用）
- **GitHub アカウント**（リポジトリをフォークして GitHub Actions で未署名 `.ipa` を生成する場合）

---

## Windows での手順

### 1. 未署名 IPA をダウンロードする（GitHub Actions）

1. 本リポジトリ（または自分のフォーク）の **Actions** タブを開きます。
2. ワークフロー **「Build unsigned IPA」**（`.github/workflows/build-unsigned-ipa.yml`）を選び、**Run workflow** を実行します。
3. 入力 **`slim`** は既定の **`true`** のままにします。
   - `slim = true` の場合、ビルド済み `AdvPilot.app` からウィジェット拡張（`AdvPilotWidgets.appex`）を取り除き、日本語入力に必要なキーボード拡張（`AgentFlickKeyboard.appex`）だけを残して `.ipa` 化します。
   - **理由:** 無料 Apple ID は同時に有効化できるアプリ（App ID）が **3 つまで** です。アプリ本体＋キーボード拡張で 2 枠を使うため、AltStore（1 枠）と併用しても 3 枠に収めるには `slim = true` が必要です（Sideloadly を使う場合も App ID 枠を節約できます）。
4. 実行が終わったら、Artifacts から **`musedive-unsigned-ipa-slim`**（`MuseDive-unsigned-slim.ipa`）をダウンロードして展開します。

### 2. AltStore または Sideloadly で署名・iPhone へ転送する

無料 Apple ID を使って PC から署名し、iPhone にインストールします。

- **Sideloadly**（推奨・App ID 枠を 1 つ節約できる）または **AltStore**（PC 上の AltServer 経由で再署名しやすい）を用意します。
- Windows 版 iTunes（Microsoft Store 版ではなく Apple 公式インストーラ版）と iCloud（同じく公式インストーラ版）が必要な場合があります（各ツールの公式手順に従ってください）。

#### 転送手順（概要）
1. iPhone を USB ケーブルで Windows PC に接続し、iPhone 側で「このコンピュータを信頼」を選びます。
2. Sideloadly または AltStore で `MuseDive-unsigned-slim.ipa` を読み込み、自分の Apple ID で署名・転送します。
3. iPhone で初回のみ以下を有効化します。
   - **開発元を信頼:** `設定 › 一般 › VPNとデバイス管理` で自分の Apple ID を選び「信頼」
   - **デベロッパモード:** `設定 › プライバシーとセキュリティ › デベロッパモード` をオン（再起動が必要）

#### 無料 Apple ID の制約と未検証事項
- **7 日ごとの再署名:** 無料 Apple ID で署名したアプリは 7 日間で失効します。期限前に再度署名・転送してください。
- **同時 3 アプリ・週 10 App ID 上限:** 無料 Apple ID の制限により、同時に有効にできるアプリは 3 つまで（アプリ拡張もそれぞれ 1 枠を消費）です。
- **画面収録 entitlement（未検証）:** 本アプリは `Config/ScreenRecording.entitlements` に `com.apple.developer.screen-recording` を持ちます。無料 Apple ID のプロファイルで Sideloadly / AltStore がこのまま署名できるか、また画面共有が動作するかは **実機未検証** です。署名時に entitlement エラーが出る場合は、ツールの制限・有料 Apple Developer Program の要否を確認してください。

### 3. ESP32 ボードへファームウェアを書き込む（ブラウザ）

1. ESP32 ボードを USB で Windows PC に接続します。
2. Chrome または Edge で公式インストーラを開きます:
   <https://notef-neighbor.github.io/musedive-iphone/>
3. 画面の案内に従い、対応ボード（ESP32-S3 / C3 / C6 / ESP32）を選んで書き込みます。
4. 書き込みが終わったら、iPhone の `設定 › Bluetooth` からボードをペアリングします。
5. iPhone のマウス操作設定を有効にします。
   - `設定 › アクセシビリティ › タッチ › AssistiveTouch` を **オン**（Bluetooth マウスのポインタ表示に必須）
   - `AssistiveTouch › 滞留コントロール` を **オフ**（誤タップ防止）
   - `設定 › 画面表示と明るさ › 自動ロック` は長めまたは「なし」を推奨

### 4. Python ペアリング helper で鍵ファイルを作る（初回のみ）

iOS では同一端末内の 2 アプリ間で BLE ペアリングできないため、初回のみ Windows PC の Bluetooth LE を使って Muse アプリとペアリングし、`muse-pairing.json` を生成します。

1. `mgst_...` から始まる SDK トークンだけを 1 行で書いたファイル（例: `sdk-token.txt`）を作ります（リポジトリ内には置かないでください）。
2. BLE ペリフェラル用ライブラリ `bless` をインストールします（暗号処理・プロトコル自体は標準ライブラリのみで動作します）。
   ```powershell
   pip install bless
   ```
3. リポジトリの `Tools` フォルダへ移動し、ペアリング helper を起動します（出力先を省略するとリポジトリ外のユーザー専用フォルダ `%LOCALAPPDATA%\MuseDive\muse-pairing.json` に保存されます）。
   ```powershell
   cd Tools
   python -m pairing --token-file C:\path\to\sdk-token.txt
   ```
   - `READY name=MG-mac node_id=gadget-xxxxxx` と表示されたら待機状態です（トークン値はログに出ません）。
   - 通知が途中で途切れる場合は `--mtu 23` を付けて試してください。
4. iPhone（または別端末）の **Muse アプリ** で次を開きます:
   `Settings › Devices › Developer mode › Allow community devices` をオン → **Add Device** → **`MG-mac`** を選択。
5. `PAIRED_OK saved=...` と表示されれば、ユーザー専用フォルダ（既定では `%LOCALAPPDATA%\MuseDive\muse-pairing.json`）に `muse-pairing.json` が作成されます。

> **注意（Windows のファイル権限・BLE 互換性）**
> - Windows では POSIX の `0600` 権限が効かないため、既定の保存先をリポジトリ外のユーザー専用領域（`%LOCALAPPDATA%\MuseDive\`）にして他ユーザーからの閲覧リスクを緩和しています。それでも iPhone へ取り込んだ後は、`muse-pairing.json` と `sdk-token.txt` を速やかに削除してください。
> - Windows 環境の `bless`（WinRT GATT Server）と Muse iOS アプリ間の実機ペアリングは **実機未検証** です。接続がすぐ切れる場合は Bluetooth アダプタのドライバ確認や `--mtu 23` をお試しください。

### 5. `muse-pairing.json` を iPhone の MuseDive に取り込む

1. 作成した `muse-pairing.json` を iPhone の「ファイル」アプリへ移します（USB 転送、ローカル共有など、第三者に見られない方法を使用。クラウド同期フォルダに置く場合は取り込み後に必ず削除してください）。
2. iPhone で **MuseDive** を開き、`くわしく › Muse とつなぐ` を開きます。
3. 次のいずれかで取り込みます。
   - **ファイルから取り込む:** **「muse-pairing.json を選ぶ…」** を押し、「ファイル」から `muse-pairing.json` を選択
   - **貼り付けて取り込む:** JSON の中身をコピーして入力欄に貼り付け、**「取り込む」** を押す
4. 形式検証に通ると、一時ファイルを残さず直接 Keychain へ保存されます（Mac からの USB 転送 `Scripts/device.sh muse-stage` の取り込み経路も引き続き使えます）。画面に `ペアリング済み`（または `接続を確認`）が出れば取り込み済みです。
5. **取り込み後:** iPhone の「ファイル」や PC 上に残した平文の `muse-pairing.json`、クリップボード履歴、`sdk-token.txt` を削除してください。

### 6. キーボード・通知・丸ボタンを設定する

1. **日本語入力用キーボード拡張（推奨）**
   - `設定 › アプリ › MuseDive › キーボード` で **`MuseDive`** と **「フルアクセスを許可」** をオンにします。
2. **通知の許可（slim 版では特に重要）**
   - `slim = true` でビルドした IPA にはウィジェット拡張が含まれないため、ライブアクティビティは動きません。
   - Muse の返答やエラーは **iOS の通知バナー** で届きます。セットアップ画面の権限許可、「準備して待機する」を押したとき、または画面共有がオフの状態で丸ボタンから初めて MuseDive が前面に開いたときに表示される通知許可ダイアログで許可してください（後から変更する場合は `設定 › 通知 › MuseDive` でバナー・サウンドを許可）。
3. **AssistiveTouch 丸ボタンに「チャット」ショートカットを割り当てる**
   - iPhone の **ショートカット** アプリを開きます。
   - `ライブラリ › App › MuseDive` から **「チャット」**（または右上の `＋` → 「Muse」で検索 → **「Muse にチャットする」** を 1 つだけ追加）でショートカットを作成します。
     - パラメータ「メッセージ」は空（毎回尋ねる）のままにします。
   - `設定 › アクセシビリティ › タッチ › AssistiveTouch › シングルタップ` に、作成したショートカットを割り当てます。

### 7. 安全な初回タスクを試す

最初は設定を変更しない安全な確認から始めます。

1. ESP32 ボードの電源を入れ、iPhone と Bluetooth 接続されていることを確認します。
2. **MuseDive** を開き、**「準備して待機する」** → **「画面全体を共有」** を選びます。「指示を待っています」と表示されたら準備 OK です。
3. iPhone の **「設定」** アプリのトップ画面を開きます。
4. AssistiveTouch の丸ボタンをタップします。
   - 画面共有が有効な状態であれば、アプリを切り替えずにチャット入力欄が出ます（画面共有が止まっている場合は MuseDive が前面に開いて準備フローへ誘導します）。
5. 入力欄に次を入力して送信します:
   > `バッテリー画面を開いて。設定は変えないで`
6. カーソルが動いて「バッテリー」画面が開き、結果のバナーが表示されたら成功です。
7. **確認が終わったら必ず MuseDive に戻り、「止める」を押してください。**

---

## Linux での手順と制約（未検証）

Linux からの導入経路は **全体を通して実機未検証** です。利用可能な選択肢と既知の制約を以下に整理します。

### 1. 未署名 IPA の取得
- Windows 手順の「1. 未署名 IPA をダウンロードする」と同じく、GitHub Actions の **Build unsigned IPA**（`slim = true`）から取得できます。

### 2. IPA の署名・転送（制約あり）
- **SideStore**（初回のみ PC から導入し、以降は iPhone 単体＋WireGuard VPN で 7 日更新）または **AltServer-Linux** 等のコミュニティツールが選択肢になります。
- いずれも公式サポート外であり、iOS 27 での署名・転送・`com.apple.developer.screen-recording` entitlement の扱いは **未検証** です。
- 既存の `usbmuxd` / `libimobiledevice`（`ideviceinstaller`）だけでは無料 Apple ID のプロファイル生成・再署名ができないため、署名ツールと組み合わせる必要があります。

### 3. ESP32 ファームウェア書き込み
- Chrome / Chromium から <https://notef-neighbor.github.io/musedive-iphone/> で書き込めます。
- シリアルポート（`/dev/ttyACM0` や `/dev/ttyUSB0`）を開く権限がない場合は、ユーザーを `dialout`（Arch 系は `uucp`）グループに追加して再ログインしてください。

### 4. Python ペアリング helper（`Tools/pairing`）
- 暗号とプロトコルの単体テストは標準ライブラリのみで動作します:
  ```bash
  python3 -m unittest discover -s Tools/pairing/tests -v
  ```
- 実際の BLE ペアリングには `bless`（BlueZ 5.55 以降 + D-Bus 権限が必要）を使います（出力先を省略すると `~/.config/musedive/muse-pairing.json` に `0600` で保存されます）:
  ```bash
  pip install bless
  cd Tools
  python3 -m pairing --token-file /path/to/sdk-token.txt
  ```
- Linux では保存される `muse-pairing.json` に `0600` 権限（親ディレクトリ新規作成時は `0700`）が自動設定されます。
- BlueZ の設定やアダプタのペリフェラル対応状況により、アドバタイズや GATT 通知が失敗する場合があります（**実機未検証**）。必要に応じて `bluetooth` グループ権限や `--mtu 23` を確認してください。

### 5. 鍵インポート以降（iPhone 側）
- Windows 手順の「5. `muse-pairing.json` を iPhone の MuseDive に取り込む」〜「7. 安全な初回タスクを試す」と同じです。

---

## 安全とセキュリティに関する注意（必ずお読みください）

使う前に、以下のリスクと止め方を必ず理解しておいてください。詳細はリポジトリ直下の [README.ja.md](../README.ja.md#安全とセキュリティ) および [SECURITY.md](../SECURITY.md) も参照してください。

- **全画面共有の扱い:** 画面共有中は、AI の要求に応じて画面の静止画（JPEG）と OCR で読み取った文字が Muse のクラウドへ送信されます。静止画は Muse の VM 上（`gadget-data/iphone-screen.jpg`）に次の上書きまで残ります。パスワード・ワンタイムコード・銀行口座などを見せないよう注意してください。
- **送信・支払い・削除を止めません:** 現在の MuseDive には、メッセージ送信・決済・データ削除などの危険な操作を自動で拒否する仕組みがありません。Web ページやチャット文面の内容を AI が指示と誤認するリスク（プロンプトインジェクション）もあります。
- **待機中はいつでも操作可能です:** 「指示を待っています」の状態（画面共有がオン）の間は、iPhone の丸ボタンから指示を送っていない時でも、同じ Muse アカウントの別端末などからの指示で iPhone が操作されます。使わない時は待機を終了してください。
- **止め方:** 操作や待機を確実に止めるには、**MuseDive アプリを開いて「止める」を押してください**（または iOS の画面収録インジケータから画面共有を停止）。丸ボタンを押すだけでは、すでに AI へ渡された操作は止まりません。
- **秘密鍵・トークンの管理:** SDK トークン（`mgst_...`）と `muse-pairing.json` には認証情報が含まれます。絶対に git にコミットしたり、ログや他人に共有したりしないでください。iPhone の Keychain へ取り込んだ後は、PC や「ファイル」アプリ上の平文ファイルを削除してください。
