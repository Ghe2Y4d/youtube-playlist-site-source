# YouTube プレイリスト作成サイト

各自でYouTubeの動画を持ち寄って、一つの再生リストに入れられる身内向けサイト。

## できること
- パスワードで入場（クッキーは3カ月有効）
- YouTubeの動画のURLを入れて追加する。すぐYouTubeの再生リスト（限定公開）にも入る
- 追加した動画を消す可能性がある場合は削除キー（数字4桁）も登録する。任意
- YouTubeに反映できない場合は送り直すボタンを押す。それでもダメなら教えて

## 仕組み
- サーバー：Python の Flask（画面は素のHTML/CSS、JavaScript不使用）
- データ：Neon（PostgreSQL）。動画の一覧はここが本体で、YouTubeの再生リストはその写し
- YouTube：YouTube Data API v3
- 公開先：Vercel

## ファイル
- `app.py`：サイト本体（画面ごとの処理）
- `db.py`：データベースとのやりとり
- `youtube.py`：YouTubeとのやりとり
- `schema.sql`：データベースの表の定義
- `templates/`：画面のHTML
- `public/`：CSSと画像
- `vercel.json`・`.python-version`：Vercelの設定（サーバーの場所、Pythonの版）

## 手元で動かすには
1. Python 3.14 を用意し、ライブラリを入れる：`pip install -r requirements.txt`
2. `.env.example` を `.env` にコピーし、値を入れる（データベースの接続文字列、YouTubeのAPIキー、OAuthクライアント、パスワードなど）
3. 表を作る：`python db.py`
4. 起動する：`python app.py` → http://127.0.0.1:5000
5. 管理ページの「許可し直す」で、YouTubeの再生リストを操作する許可をもらう
