# Irodori Voice Reader（β）

**[▶ Irodori Voice Reader（最新版ZIP）をダウンロード](https://github.com/rucks1989-blip/irodori-voice-reader/archive/refs/heads/main.zip)**

**ChatGPT・Gemini・Muse** の回答を、好きなキャラクターの声や **Voice Caption（声質テキスト指定）** で自動／手動読み上げする Windows x64 向けブラウザ拡張＆ローカル TTS ツールです（Chrome / Edge 系・Firefox 対応、**v1.2.33**）。

---

## かんたん導入手順（4 ステップ）

### Step 1：ダウンロード
- 上の **[▶ Irodori Voice Reader（最新版ZIP）をダウンロード](https://github.com/rucks1989-blip/irodori-voice-reader/archive/refs/heads/main.zip)** をクリックして `irodori-voice-reader-main.zip` を保存します。
- 手動でダウンロードする場合は、このページ右上の緑色ボタン **`<> Code`** → **`Download ZIP`** をクリックしてください。

### Step 2：ZIP を解凍（展開）
- ダウンロードした ZIP ファイルを右クリック → **「すべて展開」** を選び、普通のフォルダーへ展開してください。
- ※ **ZIP を開いたまま中から直接 `setup.bat` を実行しないでください**（正常に動作しません）。

### Step 3：`setup.bat` を実行
1. 展開したフォルダーの中にある **`setup.bat`** をダブルクリックします。
2. Windows の「Windows によって PC が保護されました」と表示された場合は、**「詳細情報」→「実行」** を押してください。
3. 使用するブラウザー（Chrome / Firefox / 両方）と保存先フォルダーを選びます。
4. GPU 判定（NVIDIA GPU / AMD・Intel 等の Vulkan 対応 GPU / CPU のみ）の後、画面の **YES / NO 案内** に従って必要な音声エンジン・モデルを自動導入します：
   - **`Irodori v3`（標準）**：公式 `audio.cpp v0.9.3` と v3 モデル（約 1.09 GB）を自動導入します。
   - **`Irodori v5-pdd4` / `v5-pdd2`（任意・YES/NO 選択）**：公式 `speech.cpp v0.19.0`（約 21 MB）と高速蒸留 GGUF モデル（1 本あたり約 1.76 GB／2 本で約 3.54 GB）を追加できます。不要な場合は「いいえ」で `v3` のみでも利用できます。
   - **`Irodori v5-sref`（任意・YES/NO 選択）**：`sref:` シード・ブレンド・ガチャ対応モデル（`Irodori-TTS-1.3B-sref-v5-Q8_0.gguf` 約 1.69 GB）を追加できます。公式に Windows 用バイナリが未配布のため、`p1atdev/speech.cpp`（`sref` ブランチ固定コミット `f14fa6e7f158ff09aaf6048ab2c73fe0c2221e82`、MIT License）に `patches/speech-cpp-voice-stable.patch`（`voice_stable` 声質安定オン・オフ両対応）を適用してこのリポジトリの GitHub Actions 上でビルドした Windows x64（Vulkan＋CPU）用バイナリを GitHub Release（`v5-sref-runtime-0.15.1-voice-stable`）から配布し、SHA-256 検証のうえ導入します。不要な場合は「いいえ」でスキップできます。
   - ※ 独自ビルドが必要な「声質安定版」は通常セットアップの対象外です。

### Step 4：ブラウザーに拡張機能を追加（完了ガイド HTML に沿って実施）
セットアップが終わると、導入手順をまとめた **完了ガイド HTML（`docs/finish.html`）** が自動で開きます。画面の案内に沿って拡張機能を追加してください：

- **Chrome / Edge 系**
  1. `chrome://extensions/`（Edge の場合は `edge://extensions/`）を開き、右上の **デベロッパー モード** を ON にします。
  2. **「パッケージ化されていない拡張機能を読み込む」** を押し、完了ガイドに表示された導入先の `chrome-extension` フォルダーを選択します。
  3. 導入先フォルダーはセットアップ後に移動・削除しないでください。
- **Firefox**
  - **Mozilla 署名済み `.xpi` 直リンク（v1.2.33）**：[IrodoriVoiceReader-Firefox-1.2.33-signed.xpi](https://github.com/rucks1989-blip/irodori-voice-reader/releases/download/v1.2.33/IrodoriVoiceReader-Firefox-1.2.33-signed.xpi)
  - **Releases 一覧**：[GitHub Releases 最新版](https://github.com/rucks1989-blip/irodori-voice-reader/releases/latest)
  - **Firefox で開いている場合**：完了ガイドまたは上の `.xpi` 直リンクをクリックするだけで、そのままインストール／更新確認画面が開きます。
  - **別ブラウザー（Chrome / Edge 等）でダウンロードした場合**：保存した `IrodoriVoiceReader-Firefox-1.2.33-signed.xpi` を Firefox のウィンドウへ **ドラッグ＆ドロップ** するか、`about:addons` → 歯車 → **「ファイルからアドオンをインストール」** から読み込んでください（`.xpi` は展開・編集しないでください）。

追加後はサイドバーを開いて API の接続状態と使うエンジン・Voice を確認し、読み上げたいサイト（ChatGPT / Gemini / Muse）と「音声を自動再生」を ON にしてください。

<details>
<summary><strong>詳しい導入情報（保存先・容量・再実行・アーカイブ）</strong></summary>

- `setup.bat` や `scripts` 内のファイルだけを別の場所へ移動しないでください。
- 初回は保存先ドライブを指定できます。`v3` のみなら最低 5 GB、`v5-pdd4` と `v5-pdd2` の両方を追加する場合は 10 GB 以上の空き容量を推奨します。
- モデル・専用 Python 環境・音声エンジン・一時ファイルは選択した保存先に独立配置されます（外部ツールのインストール時のみ C ドライブの一時領域を使う場合があります）。
- ダウンロードに失敗した場合は復旧画面から再試行や手動ファイル指定で再開できます。詳しくは [取得と復旧](docs/downloads-and-recovery.md) をご覧ください。
- 既存環境にもう一方のブラウザーを追加する場合は、同じ `setup.bat` から既存環境を選択すると API・モデル・Voice・設定・ポートをそのまま再利用できます。
- 修復が必要な場合は `setup.bat -Repair`、別環境を新規作成したい場合は `setup.bat -NewEnvironment` を使用します。
- 古い一括 ZIP 配布版は [v0.1.0-private.2 Release](https://github.com/rucks1989-blip/irodori-voice-reader/releases/tag/v0.1.0-private.2) にアーカイブとして残しています（通常の新規導入は本ページの `main.zip` ＋ `setup.bat` を推奨）。

</details>

---

## 主な特徴・何ができる？

- **ChatGPT・Gemini・Muse 対応**：AI チャットの新しい回答を自動検出して読み上げ（選択範囲の手動読み上げは同じ範囲でも連続して再生成・試聴可能）。
- **Irodori v5-pdd4 / v5-pdd2（GPU / CPU 4 モード）**：
  - 公式 `speech.cpp v0.19.0` による 4 ステップ（`v5-pdd4`）・2 ステップ（`v5-pdd2`）蒸留モデルに対応。
  - NVIDIA GPU に加え AMD / Intel などの **Vulkan 対応 GPU** でも GPU モードが動作し、CPU のみ環境でも高速ネイティブエンジン **`irodori-cpu`（AVX2 対応）** により `v5-pdd4 (CPU)` / `v5-pdd2 (CPU)` が高速に動作します（非対応環境では `speech.cpp` CPU へ自動フォールバック）。
  - サイドバー／詳細設定を **メイン系統（`Irodori v3` / `v5-sref` / `v5-pdd4` / `v5-pdd2`）＋ 動的サブトグル（GPU / CPU または声質安定）** の 2 段階 UI へ整理し、3 バイナリ完全排他制御により切替時に使わない側を終了して VRAM を自動解放します。
- **Voice Caption（声質テキスト指定）＆ フォーム内試聴**：
  - 参照 WAV なしで声質や話し方の説明テキストだけで話者を登録・編集でき、定番プリセットチップの挿入や登録フォーム内での **▶ 試聴 / ⏹ 停止**（`/v1/preview/caption`）が行えます。
- **コーデックデコーダ設定＆高音質化**：
  - 既定は **`auto`**（GPU: `w768-48k` / CPU: `w384-48k`）。詳細設定から `w768-48k` / `original` / `w384-48k` をサーバー再起動なしで切り替えられます。
  - PDD 推論時の 1 文自動分割＋フェード結合、PDD 専用参照 WAV 無音圧縮、非 v5 `<...>` タグ無害化、`-1.0 dBFS` ピークリミットを備えています。
- **キャラクター別話者切替・地の文読み分け**：
  - WAV / `.speaker.safetensors` / `sref:`（シード・ブレンド式）/ Voice Caption の各話者を組み合わせて、会話とナレーションを読み分けられます。

### 声の使い分け例（話者タグ）

詳細設定で複数の Voice を登録してナレーションを ON にすると、地の文とセリフを別の声で再生できます。例えば「ルナ」「ソル」「テラ」を登録した場合、`【ルナ】「こんにちは」` と書くとタグ自体は読まず「こんにちは」をルナの声で読み上げます。

> 放課後、生徒会で熱い議論が交わされていた【ルナ】「ちょっと、なんでソルは成績いいのにポンコツなの？言われたことすらしない、完了しましたとか言って完了してないじゃない！」【ソル】「私を使うのにはお金がかかるからよ。ちゃんと指示しないとまともに動かないわ。私は安い女じゃないの、ちゃんと攻略しなさい」と謎の発言をソルがしていた。するとテラが【テラ】「私っていっつも存在忘れられるんだよね・・・。ルナはそこそこ人気、ソルは成績だけは一応ある。でも私は・・・」そうテラは嘆いていた。部屋の外でアストラが私はもっと高い女よ、プロ以上じゃないと使わせないわと独り言をつぶやいていた。隣にいた先生はアストラもポンコツだけどねと内心思っていた。

### 通常版の Speaker Embedding / 既知の仕様

- **`.speaker.safetensors` の外部フォルダー参照**：導入先ごとの `irodori-api/config/voice_sources.json` で外部フォルダーを指定できます。詳しくは [登録・保存先設定・エラーの案内](docs/standard-speaker-embedding.md) をご覧ください。
- **初期 Voice 表示について**：初期状態で `kurisu`・`yui` 等の仮名が表示される場合がありますが、音声ファイル自体は同梱していないため、ご自身で利用権限のある WAV や Voice Caption・`sref:` を登録してご利用ください。
- **サイドバー表示中の画面の揺れ**：サイドバー表示時に一部サイトでレイアウトがわずかに動く場合がありますが、読み上げ動作への影響はありません。

---

## 更新履歴

### v1.2.33 での主な修正
- **Gemini Web 自動読み上げの提案チップ・再試行メニュー・プロンプト編集対応**：
  - コンポーザー外に配置される提案チップ（3 択等の選択肢ボタン）クリックや、`role="menuitem"`（「再試行」「やり直す」等）・`<user-query>` 内プロンプト編集 `<textarea>` / 「更新」ボタン・Shadow DOM（`event.composedPath()`）からの生成に対応しました。
  - 直近のユーザー操作直後にライブ生成（新規ストリーミング `<model-response>` または可視 Stop ボタン）が始まった場合のみ自動追従するフォールバックを追加し、スクロール履歴・部屋切替時の誤発火防止を維持しています。
- **`setup.bat` ＆ 完了ガイド HTML の `v5-pdd4` / `v5-pdd2`・Firefox 直リンク対応**：
  - 公式 `speech.cpp v0.19.0`＋GGUF 2 モデルの YES/NO 自動取得、NVIDIA / 非 NVIDIA Vulkan GPU / CPU の 3 分岐判定、やさしい情報通知音、完了ガイドの Firefox `.xpi` 直リンク案内を実装しました。

### v1.2.32 での主な修正
- **Gemini Web 自動読み上げの根本安定化**：明示送信検知（`pointerdown` 追加・Text ノード正規化・送信アイコン／再生成ボタン対応）、無関係な `storage.onChanged` による待機状態リセットの抑止、`<model-response>` 基準の回答捕捉へシンプル化しました。
- **Irodori v5-pdd4 / v5-pdd2 の音質・ノイズ改善**：1 文単位の自動分割＋フェード結合、PDD 専用の参照 WAV 無音圧縮（`v3`・`v5-sref` と完全分離）、チャット由来の非 v5 `<...>` タグ除去（不等号 `a < b` や既知の v5 感情タグは保持）、`-1.0 dBFS` ピーク保護、GPU 既定デコーダ `w768-48k` 化と UI からの即時切替に対応しました。

### v1.2.31 での主な修正
- **Gemini Web 自動読み上げの短文プロンプト照合抜け修正**：`<user-query>` テキスト抽出改善、クロスレルム安全な `visible()` 判定、新規 `<model-response>` フォールバックとタイミングログ診断を追加しました。

### v1.2.30 での主な追加・改善機能
- **Irodori v5-pdd4 / v5-pdd2（GPU / CPU 4 モード）対応**：3 系統バイナリの完全排他起動・VRAM 解放、`.speaker.safetensors` キャッシュ共有、Voice Caption 登録＆フォーム内試聴（`/v1/preview/caption`）、エンジン別デフォルト分割上限（`v3: 120` / `v5 GPU: 240` / `v5 CPU: 80`）を追加しました。

### v1.2.29 での主な追加・改善機能
- **4 エンジン切替（`v3` / `v5-sref` × 通常 / 声質安定）**、`sref:` 指定＆ガチャ試聴（`/v1/preview/sref`）、カスタム分割上限保存、選択範囲の連続再読み上げ、Gemini 送信検知強化を追加しました。

---

## 困ったとき

- **ダウンロードや導入で停止した場合**：[取得・復旧の詳しい案内](docs/downloads-and-recovery.md) を確認し、同じ `setup.bat` を再実行してください（途中の verified キャッシュは再利用されます）。
- **接続できない・音が出ない場合**：セットアップ完了、サイドバーの API 接続表示、Voice 登録、対象サイトと自動再生の ON/OFF を確認してください。
- **原因が分からない場合**：配布フォルダーの `AI-support.bat` で個人情報を伏せ字化した相談文を作成・コピーできます（自動送信は行いません）。

<details>
<summary><strong>声質安定版について（任意・通常フロー対象外）</strong></summary>

通常版（`v3`）および `v5-pdd4` / `v5-pdd2` だけで十分に利用できます。独自パッチ適用ビルドが必要な声質安定版は、現在の通常 `setup.bat` 導入フローには含まれていません。

後から任意で追加したい場合のみ、**導入先フォルダーにある** `声質安定版追加する.bat` を使用してください（事前に音声エンジンを停止する必要があります）。全 GPU 世代への対応は保証していません。

</details>

<details>
<summary><strong>開発者向け・内部仕様の情報</strong></summary>

- Windows x64 用です。`v3` GPU には NVIDIA CUDA 対応環境、`v5-pdd4` / `v5-pdd2` GPU には Vulkan ランタイム（NVIDIA / AMD / Intel グラフィックスドライバー同梱）が必要です。
- 完成品を利用するだけなら CUDA Toolkit や Visual Studio Build Tools は不要です。
- Native Host・API・モデル・Voice などの既存設定は、明示的な操作なしに初期化・上書きしない設計です。
- 利用条件は [LICENSE](LICENSE)、外部コンポーネントは [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) を参照してください。

</details>

---

### 最後に、これはただのお願い

**改造したり使いやすくしたら、できれば俺にも教えて！ 俺も使いたいから！**
