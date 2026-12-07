<div align="center">

# Akasha Grimoire · アカシャ秘典

**一度の成功した Agent 協働を、チームが繰り返し使える能力へ。**

[![Agent Skills](https://img.shields.io/badge/Agent_Skills-27-6C5CE7?style=flat-square)](#スキル一覧)
[![Best on Codex App](https://img.shields.io/badge/Best_on-Codex_App-111827?style=flat-square)](#スキル一覧)
[![Languages](https://img.shields.io/badge/Languages-中文_·_English_·_日本語-2D9CDB?style=flat-square)](#)
[![Source of Truth](https://img.shields.io/badge/Source_of_Truth-Git-2EA44F?style=flat-square)](#利用する理由)
[![License: Apache 2.0 + Commercial](https://img.shields.io/badge/License-Apache_2.0_%2B_Commercial-F59E0B?style=flat-square)](LICENSE)

[简体中文](README.zh-CN.md) · [English](README.md) · **日本語**

</div>

---

Akasha Grimoire は、**Codex App** での利用に最適な、チーム共有の Agent Skill コレクションです。タスク境界、ツールの事実、実行スクリプト、低ノイズな待機、独立した受け入れ確認をインストール可能な能力としてまとめ、実プロジェクトで Agent の推測や反復ポーリングを減らし、証拠に基づく納品を実現します。個別の Skill は、ほかの互換 Agent や CLI でも利用できます。

> **画像・動画・音声・音楽の生成をすぐに試したい場合：** [LovBrowser](https://lovbrowser.com) でアカウントを登録し、クレジットを追加してください。Akasha Grimoire は既定で `https://newapi.1234bot.com/v1` に接続します。1 つの new-api Key で GPT Image、Grok、Seedance、MiniMax H3 Max/H3、Kling、Gemini Omni、Fish Audio、Suno を利用でき、サービスごとの Base URL 設定は不要です。

## 1 分で利用開始

1. Codex で GPT Image、Grok、Seedance、MiniMax H3 Max/H3、Kling、Gemini Omni、Fish Audio、Suno にメディア処理を直接依頼します。
2. Agent はメディア Skill 自身の設定済みまたは既定 URL の `/v1/models` でローカルの `OPENAI_API_KEY` を検証し、利用できれば Key を再利用します。`OPENAI_BASE_URL` は参照しません。
3. 利用できない場合は共通の `LOVBROWSER_API_KEY` とユーザー認証情報を検証します。メディア固有の Key は参照しません。それらも失敗した場合にだけ LovBrowser のデバイス認証 QR コード、クリック可能なリンク、短いコードを生成します。
4. スマートフォンでスキャンし、登録またはログインして同じコードを確認します。その後、ローカルクライアントがポーリング、保存、検証を行い、元のメディア処理を一度だけ再開します。実際の Key は会話、クリップボード、コマンド引数を通りません。

`python3 shared/akasha_credentials.py status|start|finish|cancel|rollback` を実行して設定を管理することもできます。認証情報は既定で `~/.config/akasha/credentials.env` に保存されます。実行時はローカル `OPENAI_API_KEY` > `LOVBROWSER_API_KEY` > ユーザー認証情報 > 設定ガイドの順に検証し、すべてのメディア Skill が同じ Key を共有します。

既存の `NEW_API_API_KEY` とメディア固有 Key は低優先度の互換入力として残します。新規設定は `LOVBROWSER_API_KEY` を使用し、旧 `credentials.env` は初回読み込み時に原子的にフィールド名を変更して 0600 の `.bak` を保存します。

## 利用する理由

- **契約を先に定義**：実行前にトリガー、入力、出力、禁止事項、完了条件を明確にします。
- **事実に基づく**：CLI のバージョン、引数、エンドポイント、制約は、現在の実行環境と信頼できる実装に照らして確認します。
- **低ノイズ実行**：定型ポーリングや機械的な処理はスクリプトに任せ、token を判断と Review に残します。
- **独立した受け入れ確認**：自己申告ではなく、累積 diff、テスト、成果物、リモート状態の検証を根拠にします。
- **唯一の情報源**：共有 Skill の正本はリポジトリとし、ローカルにはシンボリックリンクで導入します。

## スキル一覧

リポジトリには現在 **27 個の Skill** があります。1 つだけ導入することも、コンテンツ理解、メディア生成、編集 QA、マルチプラットフォーム配信までを一体化したパイプラインとして組み合わせることもできます。

### 最近の更新

- **コンテンツの並列配信**：`multi-platform-video-publishing` が Douyin、小紅書、Bilibili、WeChat Channels のアカウント確認、プラットフォーム別コピー、アップロード、台帳、リモート検証を統合しました。
- **UI ベンチマークと視覚的収束**：`ui-ux-imitation-development` と `design-tool-closed-loop` が同一 viewport の screenshot、半透明 overlay、差分 hotspot で UI とデザインの収束を駆動します。
- **動画機能の拡張**：Gemini Omni 動画編集、Seedance の最終フレーム継続、H3/Kling ゲーム PV、WeChat Channels の talking-head 編集（Fish STT 強制アライメント、Apple Vision 幾何検証、参照テンプレート cover 修復状態機械）、秒単位の演出 prompt を追加・強化しました。
- **Remotion 完成版 engine**：`remotion-video-production` が video-shotcraft の shot recipe、正確な Demo、追跡可能な SFX manifest、決定論的 render、独立した最終 Review を標準化します。

### 認証情報と入口

| Skill | 主な用途 | 中核機能 |
| --- | --- | --- |
| [`akasha-key-setup`](skills/akasha-key-setup/) | メディア Skill の初回利用または new-api 認証情報の管理 | LovBrowser デバイス認証、Key のローカル保存、接続検証、キャンセル、rollback |

### コンテンツ制作

| Skill | 主な用途 | 中核機能 |
| --- | --- | --- |
| [`content-pipeline`](skills/content-pipeline/) | 中国語のアイデア、記事、資料から小紅書形式の画像投稿パッケージを制作 | コンテンツ契約、出典調査、コピー、内容 map、HTML/CSS card、必要時の画像生成、モバイル QA |

`content-pipeline` 単体でテキスト中心の HTML/CSS card を制作できます。写真やイラストを生成する場合は、`gpt-image-generation` と `akasha-key-setup` も導入してください。

### 動画制作

| Skill | 主な用途 | 中核機能 |
| --- | --- | --- |
| [`video-production`](skills/video-production/) | アイデア、記事、脚本、既存素材から完成動画を制作 | Remotion または動画 model を先に選び、演出、素材、完成版、QA を統括 |
| [`remotion-video-production`](skills/remotion-video-production/) | code animation、interface demo、写真/コピー構成、復元可能な Remotion 動画 | video-shotcraft shot recipe、正確な Demo、必要時の SFX、二版 render、専門受け入れ確認 |
| [`video-director`](skills/video-director/) | 脚本、演出、絵コンテ、生成前計画 | narrative beat、shot coverage、camera movement、continuity bible、生成計画 |
| [`video-source-research`](skills/video-source-research/) | B-roll、画像、音声の検索、取得、整理 | shot ごとの検索、download、ffprobe、SHA-256、追跡可能な `sources.json` |
| [`video-editing`](skills/video-editing/) | 一般的な rough/fine cut、B-roll、音声、字幕、書き出し | Review 可能な `edl.json`、決定論的 FFmpeg render、音画同期、複数 aspect の export |
| [`video-qc`](skills/video-qc/) | 生成 clip、preview、完成動画の受け入れ確認 | 全体 decode、黒画面/freeze/silence/loudness/subtitle 検査、代表 frame、連続性 Review |
| [`wechat-channels-talking-head`](skills/wechat-channels-talking-head/) | WeChat Channels の口播、interview、解説動画を編集 | 意味ベースの rough cut、最終音声からの単語単位字幕、info card/PiP、cover、配信 package、過剰編集防止の再検証 |
| [`article-to-short-video`](skills/article-to-short-video/) | 中国語の長文記事や論説をタイトル主導の Remotion 縦型動画へ変換 | ナレーション分割確認、ページ別レイアウトと動き、音声合成サンプル、実音声タイムライン、マルチトラック、完全な文の字幕、完成版確認 |
| [`seedance-video-generation`](skills/seedance-video-generation/) | Seedance の text-to-video、image-to-video、first/last-frame、multi-reference 生成 | 秒単位の演出 prompt、model-level 制約、非同期 polling、安全な download、出力 probe |
| [`seedance-video-continuation`](skills/seedance-video-continuation/) | 既存 MP4 の最終 frame から続きを生成 | 最後の有効 frame 抽出、first-frame continuation、連続性 prompt、segment 結合、再検証 |
| [`h3-kling-video-generation`](skills/h3-kling-video-generation/) | MiniMax H3 Max/H3、Kling の shot とゲーム PV | T2V/I2V/reference-to-video、director-style prompt、2D animation/MG/UI 合成、model 検証、MP4 download |
| [`minimax-h3-lip-sync`](skills/minimax-h3-lip-sync/) | 1 枚の人物画像と音声からリップシンク動画を生成 | MiniMax H3 Max lip-sync 非同期生成、長尺音声の無音分割と再結合、MP4 検証 |
| [`latentsync-video-lip-sync`](skills/latentsync-video-lip-sync/) | 実写動画バックドロップと長尺音声によるリップシンク動画合成 | LatentSync video-to-video リップシンク、`pingpong` ループ、無音 CFR バックドロップ前処理、MP4 検証 |
| [`comfyui-minimax-h3`](skills/comfyui-minimax-h3/) | ローカル ComfyUI + MiniMax H3 動画生成・編集・2K 超解像・衣装シート基盤エンジン | FastH3 2-pass 音声付き T2V、Ref2VA、先頭フレーム I2V、Regenerate-2K、MOSS 衣装シート、WDDM ピンメモリ保護 |
| [`minimax-h3-op-remix`](skills/minimax-h3-op-remix/) | MiniMax H3 Ref2VA によるアニメ OP/MV キャラクター・テキスト全編差し替え | Cast 連続性台帳、フレーム単位分割、6 セクション Context-IR、多人数 2-pass cascade、全編 MAD リーク検査、9:16 縦型書き出し |
| [`gemini-omni-video-generation`](skills/gemini-omni-video-generation/) | Gemini Omni の動画生成と編集 | 公開素材や過去 task からの継続、job polling、MP4 検証、予期しない音声の診断 |
| [`multi-platform-video-publishing`](skills/multi-platform-video-publishing/) | 受け入れ済み動画を四つのプラットフォームへ配信 | 並列 account check/upload、プラットフォーム別コピー、SHA 重複防止、台帳、remote status 検証、復旧 |

完成版 engine が指定されていない場合、`video-production` は Remotion と動画 model のどちらを使うか先に確認します。Remotion、video-shotcraft、具体的な動画 model が明示されていれば、その route に直接入ります。動画 model route は shot の要件に応じて H3、Grok、Seedance を選びます。静止画、narration、music はそれぞれ GPT Image、Fish Audio、Suno へ振り分けます。Web 動画の取得には追加で `yt-dlp`、決定論的な編集と QA には FFmpeg/ffprobe、正式配信にはログイン済みの `mpau` runtime が必要です。

### 画像・ゲーム・音声

| Skill | 主な用途 | 中核機能 |
| --- | --- | --- |
| [`game-asset-forge`](skills/game-asset-forge/) | キャラクター、scene、UI、icon、tileset、sprite、animation frame | asset 契約、batch 前の smoke、alpha/halo 検査、character 一貫性、animation loop、engine import の受け入れ確認 |
| [`gpt-image-generation`](skills/gpt-image-generation/) | GPT Image または Gemini の参照画像による生成・編集 | generations/edits、multi-reference 合成、安全な保存、実 format/dimension 検証、endpoint 診断 |
| [`grok-media-generation`](skills/grok-media-generation/) | Grok の画像・動画生成と編集 | stable/preview endpoint、画像編集、video job polling、結果解析、実 file の受け入れ確認 |
| [`fish-audio-speech`](skills/fish-audio-speech/) | TTS、STT、voice 検索/cloning、character voice | public/private voice、感情制御、character ごとの binding、timestamp 付き転記、音声保存 |
| [`suno-music-generation`](skills/suno-music-generation/) | song、lyrics、instrumental music | 非同期 job、ローカルでの無出力 polling、複数候補の音声/cover download、項目別受け入れ確認 |
| [`codex-live-voice`](skills/codex-live-voice/) | new-api Codex gpt-live チャネル経由のリアルタイム双方向音声 | WebRTC 上り音声 + WebSocket イベント/音声チャネル、読み上げ TTS の WAV 保存、リンク診断 |

### UI と視覚的アライメント

| Skill | 主な用途 | 特徴 |
| --- | --- | --- |
| [`ui-ux-imitation-development`](skills/ui-ux-imitation-development/) | 既存 UI を参照 product に合わせる | 同一 viewport の参照/現状 screenshot、overlay 差分、範囲確認、修正、screenshot 再検証 |
| [`design-tool-closed-loop`](skills/design-tool-closed-loop/) | HTML/デザインの正確なピクセル描画と差分ヒートマップ | ヘッドレスブラウザ描画、半透明オーバーレイ、差分ヒートマップ、グリッド順位付け |

## ケース 1：`lov-talk`——6 分の気軽な口播を配信可能な動画へ

「Cross-Session Communication and Agent Workflows」は、表示が 90° 回転したスマートフォン素材から始まりました。Agent はまず意味 map を作り、365.424 秒の素材を 309.566 秒へ圧縮しました。silence で機械的に切るのではなく、「新機能 → 従来の問題 → Goal mode の反例 → 三 Agent workflow → 生産能力の結論」という論証全体を保持しています。

[![lov-talk「Cross-Session Communication and Agent Workflows」完成版の contact sheet。クリックすると preview を再生](docs/assets/lov-talk-agent-workflow-contact-sheet.jpg)](docs/assets/lov-talk-agent-workflow-preview.mp4)

[▶ 32 秒の talking-head 編集 preview を再生または download](docs/assets/lov-talk-agent-workflow-preview.mp4)（冒頭、Goal mode、三 Agent workflow、生産能力の結論から各 8 秒。完成版の音声を保持）

| 工程 | 使用した能力 | 再検証可能な結果 |
| --- | --- | --- |
| 意味編集 | `wechat-channels-talking-head` + `video-editing` | 1 本の全長 baseline clip を 39 個の意味 clip へ変換し、`cut-plan.csv`、`edl.json`、適用可能な patch を出力 |
| 情報強化 | `wechat-channels-talking-head` | 話者の主画面と字幕 safe area を保った 7 枚の解説 info card |
| 字幕と音声 | 最終 A-roll 音声との整合 + FFmpeg | 75 個の単語単位字幕と dialogue-sidechain music。重複、負の duration、範囲外 cue はゼロ |
| 完成版受け入れ | `video-qc` | 1080 × 1920、30 fps、H.264/AAC。全体 decode 成功、-15.69 LUFS、True Peak -0.98 dBTP |
| 復元可能な納品 | Patch + rollback + SHA-256 | 修正版を再構築可能。rollback copy の hash は原本と一致 |

このケースから得られた重要な規則は、**意味と最終音声を固定してから、字幕と視覚的な強化を追加する**ことです。そうしなければ字幕が中間版に伴ってずれたり、「テンポを速くする」ために論証に必要な文脈を切り落としたりします。

## ケース 2：`lov-anime`——75 秒の 2D アニメーション「履卦・回身」

アニメーション制作は「1 本の Prompt で完成」ではありません。`lov-anime` はまず内容契約と視覚契約を固定し、character/scene anchor と難しい shot の smoke を受け入れてから、統一 style の 6 segment を batch 生成し、最後に Fish Audio の女性 narration、Suno music、字幕、mix、配信 package を完成させました。

[![lov-anime「履卦・回身」75 秒アニメーションの代表 frame。クリックすると全編を再生](docs/assets/lov-anime-lugua-contact-sheet.jpg)](docs/assets/lov-anime-lugua-75s-preview.mp4)

[▶ 「履卦・回身」75 秒の圧縮 preview 全編を再生または download](docs/assets/lov-anime-lugua-75s-preview.mp4)（540 × 960、24 fps、H.264/AAC、女性 narration と music を保持）

| 工程 | 使用した能力 | 再検証可能な結果 |
| --- | --- | --- |
| 演出と一貫性 | `video-director` + `h3-kling-video-generation` | 内容/視覚契約、6 segment の演出計画、anchor と難しい shot の smoke、shot ごとの QA |
| 音声と音楽 | `fish-audio-speech` + `suno-music-generation` | 独立した女性 narration、instrumental BGM、voice 選択記録、候補受け入れ |
| 編集と mix | `video-editing` | 2.5 kHz を常時 1.5 dB carve。music は narration に合わせて dynamic ducking せず、dialogue は明瞭 |
| 完成版受け入れ | `video-qc` | 75 秒、1080 × 1920、24 fps、1,800 frame。-16.0 LUFS、True Peak -2.0 dBFS、全体 decode 成功、黒 frame 0 |
| 配信 package と fallback | `video-editing` + 実行可能な rollback | 2 種類の cover、字幕、manifest、SHA-256、配信コピー、実行可能な rollback。受け入れ後は四 platform 配信へ移行可能 |

この workflow は、教育アニメーション、ブランド短編、AI MV に適しています。最小限の smoke で character drift、制御困難な shot、audio masking を露出させてから生成規模を拡大します。

## ケーススタディ3：画像・動画・音声・音楽の生成

| 目的 | Skill の組み合わせ | 完了済みの例 |
| --- | --- | --- |
| 画像生成・編集 | `gpt-image-generation` / `grok-media-generation` + `game-asset-forge` | [Mahjong King #230](https://github.com/lov-team/mahjong-game/issues/230) で 12 人の original character の brief と小規模 sample batch を確認してから portrait を一括生成し、Godot import、12 個の `portrait_path`、serialization、旧 IP の negative audit を検証 |
| 動画生成 | `seedance-video-generation` + `seedance-video-continuation` | [60 秒「一枚の卵を支えるチーム」](docs/cases/fanjingshan-eggs-behind-team.md) は 15 秒 × 4 本の Seedance 2.0 縦型 animation を組み合わせ、実際の末尾 video と前景の遮蔽で連続性を維持 |
| 音声生成 | `fish-audio-speech` | 「履卦・回身」の中国語女性 voice を選び、分割 TTS を生成して 75 秒の narration を合成し、STT/CER を併用した聞き返しで明瞭度を確認 |
| 歌・音楽生成 | `suno-music-generation` | 「回身」の song と instrumental BGM を生成し、download した各候補に ffprobe、全体 decode、loudness、silence、SHA-256 の受け入れ確認を実施 |

![Mahjong King の original character「林夜徹」portrait 例](docs/assets/mahjong-lin-yeche-portrait.jpg)

[![60 秒「一枚の卵を支えるチーム」の poster。クリックすると全編を再生](docs/assets/fanjingshan-eggs-behind-team-poster.jpg)](docs/assets/fanjingshan-eggs-behind-team-60s.mp4)

[▶ 60 秒「一枚の卵を支えるチーム」を再生または download](docs/assets/fanjingshan-eggs-behind-team-60s.mp4)

メディア生成に共通する規則は、**batch 前に 1 件を smoke する。download 前に raw response と task ID を保存する。最後に API の「success」を納品とみなさず、実 file を確認する**ことです。

## ケーススタディ4：雪の故宮・古紙手帳——Remotion で画像ワークフローを動画化

「一枚の普通の写真は、どうすれば古紙の手帳ページになるのか？」このケースでは、雪の故宮写真が古紙ポスターへ変化する過程を、元画像の登場、Prompt の組み立て、主題の縮小、余白の拡大、紙の経年加工、朱赤の版ずれ、完成版の提示、Before/After という八つの読み取れる段階に分けています。`remotion-video-production` が操作ロジック、ショット、字幕、サウンドを、再現可能な35秒の縦型 Case Film にまとめます。

https://github.com/user-attachments/assets/96fe95f6-2558-4e70-b03d-bc30fae36372

公開プレビューは SFX のみの版です。540 × 960、30 fps、H.264/AAC で、タイプ音、紙、版ずれ、スライダーの効果音を残しています。

| 工程 | 使用する能力 | 再検証できる結果 |
| --- | --- | --- |
| 物語と timeline | `video-director` + `remotion-video-production` | 8 scene が frame 0–1049 を連続して覆い、各 scene は一つの視覚変化だけを説明します |
| ショット設計 | Remotion の motion choreography | terminal の逐字入力、紙片の固定、二色の版ずれ、Before/After slider をコードで frame 単位に制御します |
| 決定論的 animation | Remotion の frame 計算 | 1080 × 1920、30 fps、1050 frame。source code は実時間の日付や非決定論的な乱数に依存しません |
| sound design | 追跡可能な6個の SFX | タイプ音、return bell、紙の slide、裁断、固定、quick sweep を scene 開始 frame からの offset で固定します |
| 成片の受け入れ | `video-qc` | 公開するのは SFX のみの1版。完全 decode、1050 frame の連続性、black frame 0 を確認しています |

このケースから得られた重要な原則は、**Remotion が素材の変化を理解できる形で伝えること**です。素材は画像生成、動画 model、screenshot、user file から受け取れます。timeline に入った後は、shot、字幕、sound、parameter、QA が決定可能で、検査でき、再構築できます。

## クイックインストール

リポジトリを clone した後もリポジトリを唯一の情報源として維持するため、シンボリックリンクでの導入を推奨します。

```bash
git clone git@github.com:lov-team/akasha-grimoire.git
cd akasha-grimoire
```

1 つの Skill を導入：

```bash
skill_name="suno-music-generation"
skills_home="${CODEX_HOME:-$HOME/.codex}/skills"
mkdir -p "$skills_home"
ln -s "$PWD/skills/$skill_name" "$skills_home/$skill_name"
```

既存の対象を保持しながら全 Skill を導入：

```bash
skills_home="${CODEX_HOME:-$HOME/.codex}/skills"
mkdir -p "$skills_home"

for skill_dir in "$PWD"/skills/*; do
  skill_name="$(basename "$skill_dir")"
  target="$skills_home/$skill_name"
  if [ -e "$target" ] || [ -L "$target" ]; then
    echo "既存の対象を保持：$target"
  else
    ln -s "$skill_dir" "$target"
  fi
done
```

既存対象を強制上書きしないでください。先に差分を監査し、不明な内容は復元可能な形で保持します。

## 使用例

Codex で Skill を直接指定します。

```text
$content-pipeline を使ってこの中国語記事を小紅書の画像投稿 set に変換し、原意を保持し、先に cover の方向性を確認して、復元可能な local package を納品してください。

$video-production を使ってこの製品アイデアを 30 秒の縦型動画にしてください。制作 route は未指定なので、最初に Remotion と動画 model のどちらを使うか確認してください。

$remotion-video-production と内蔵 video-shotcraft recipe を使い、この写真と字幕を 30 秒の縦型動画にして、復元可能な project、音声 2 version、keyframe、QA を納品してください。

$wechat-channels-talking-head を使ってこのスマートフォン口播を WeChat Channels 動画に編集してください。先に意味 map と過剰編集防止の rough cut を作り、最終音声から字幕、info card、cover、配信 package を生成してください。

$seedance-video-continuation を使ってこの MP4 の最後の有効 frame から次の segment を生成し、character、scene、camera direction を維持し、結合後に seam を再検証してください。

$video-source-research を使ってこの shot list 用の B-roll を検索し、採用 asset を download して、ffprobe metadata と SHA-256 を含む sources.json を出力してください。

$game-asset-forge を使って 2D ゲーム用の透明背景 character animation frame を作り、最初に 1 件 smoke してから batch 生成してください。

$grok-media-generation を使ってこの画像/動画を生成または編集し、download した実 file を受け入れ確認してください。

$suno-music-generation を使ってこの song description から music を生成し、すべての候補を download してください。

$fish-audio-speech を使ってこの narration を音声化し、冒頭、中盤、末尾を確認してください。

$multi-platform-video-publishing を使って受け入れ済み animation を Douyin、小紅書、Bilibili、WeChat Channels へ配信してください。platform ごとにコピーを調整し、台帳を保存して remote status を確認してください。

$ui-ux-imitation-development を使って現在の interface をこの参照画像に合わせてください。同じ viewport で screenshot を撮り、overlay 差分を分析し、修正後に再度 screenshot で収束を検証してください。
```

## 認証情報と実行環境

| 能力 | 設定元 | 契約 |
| --- | --- | --- |
| 既定 new-api | `https://newapi.1234bot.com/v1` | Base URL の設定は不要。recharge ticket の署名は公式入口 `llmapi.lovbrowser.com` と `llmapi-direct.lovbrowser.com` にも対応。private deployment の場合だけ `NEW_API_BASE_URL` または `--base-url` で上書き |
| GPT Image | `LOVBROWSER_API_KEY` またはローカル `OPENAI_API_KEY` | Key を command argument、prompt、log、repository に保存しない |
| Grok / Seedance / H3 / Kling / Gemini Omni | `LOVBROWSER_API_KEY` またはローカル `OPENAI_API_KEY` | すべてのメディア Skill が同じ Key を共有。実行前に 1 件 smoke を行う |
| Suno / Fish Audio | `LOVBROWSER_API_KEY` または `OPENAI_API_KEY` | 実際の呼び出しは credit を消費。基本 test では外部 service を呼び出さない |
| 公式の自主／残高不足 recharge | `python3 shared/akasha_recharge.py` で payment session を作成し、LovBrowser page で金額を選択 | 自主 recharge に残高不足は不要。公式 new-api のみ。Agent はクリック可能な `publicPageUrl` だけを返し、QR code は表示せず、Key/ticket を漏らさない |
| 動画編集と素材取得 | FFmpeg/ffprobe。Web download には追加で yt-dlp | macOS では `brew install ffmpeg yt-dlp` を使用。download 後も media を probe し、source と hash を記録 |

## 検証

各 Skill には標準 frontmatter と `agents/openai.yaml` があります。変更後、最低限次を実行します。

```bash
validator="${CODEX_HOME:-$HOME/.codex}/skills/.system/skill-creator/scripts/quick_validate.py"
for skill_dir in skills/*; do
  python3 "$validator" "$skill_dir"
done

git diff --check
```

新しい script には構文検査と副作用のない動作 test も必要です。画像、音楽、音声、動画、外部書き込みでは、local fake service または限定的な smoke test から始めます。end-to-end で検証していない能力は明示してください。

## 構成とメンテナンス

```text
skills/<skill-name>/
├── SKILL.md              # trigger の説明と中核作業契約
├── agents/openai.yaml    # Agent UI metadata
├── scripts/              # 反復可能で決定論的な実行 logic（任意）
├── references/           # tool の事実と専門契約（任意）
└── assets/               # 成果物へコピーする template と resource（任意）
```

- Skill 本文は簡潔に保ち、複雑な事実は一階層下の `references/` で段階的に開示します。
- Skill directory に README、changelog、cache、作業過程のまとめを追加しません。
- CLI/API 契約を変更したときは、実際の version、help、schema、信頼できる実装を再確認します。
- 正式納品前に累積 diff を読み、TODO、認証情報、ローカル絶対 path、cache、生成物を検査します。
- push 後に local SHA、remote SHA、重要 file の内容を照合します。

## ライセンス

現行 release には [Apache License 2.0 + 追加商用条件](LICENSE) が適用されます。商用決済以外の利用は Apache 2.0 条項に従い、本番環境での商用決済利用は累計決済額 1,000,000 米ドルまで無料で、それを超える前に書面による商用ライセンスが必要です。この組み合わせは未変更の Apache License 2.0 ではありません。全文は [ライセンス説明](LICENSING.md)、中国語の商用条件は [COMMERCIAL-LICENSE.md](COMMERCIAL-LICENSE.md) を参照してください。

以前 GPLv3 で配布された release には元のライセンスが引き続き適用されます。

---

<div align="center">

**Agent の能力を一度の会話で終わらせず、検証・再利用・進化できる仕事の仕組みに。**

</div>
