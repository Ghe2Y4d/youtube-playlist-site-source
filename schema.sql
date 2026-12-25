-- データベースの表（テーブル）の定義。SPEC.md の「データ構造」と対応する。
-- 実行のしかた：python db.py
-- 「IF NOT EXISTS」＝もう表があれば何もしない。何回実行しても、入っているデータは消えない。
-- 表の形をあとから変えるときは、ここを直すだけでは既存の表に反映されないので注意（その時に相談）。

-- 回：集まり1回分。YouTubeの再生リスト1つに対応する（DECISIONS.md #3）
CREATE TABLE IF NOT EXISTS rounds (
    id          INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY, -- 回の番号（1, 2, 3…と自動で振られる）
    name        TEXT        NOT NULL,                -- 回の名前（管理者が入力、#23）
    playlist_id TEXT        NOT NULL,                -- YouTubeの再生リストID
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 作った日時
    is_active   BOOLEAN     NOT NULL DEFAULT false   -- アクティブな回か（#13）
);

-- アクティブな回は常に1つ（#13）。データベースは「2つ以上」を防ぐ
-- 「is_active が true の行」だけを対象にした重複禁止の目印。2つ目を true にしようとするとエラーになる
-- 「0になる」はプログラム側で防ぐ：切り替えは「前の回を外す」と「次の回を付ける」を1回の確定でまとめて行い、
-- 外すだけの操作は作らない（#31）。0になるのは、回がまだ1つもないときだけ
CREATE UNIQUE INDEX IF NOT EXISTS rounds_only_one_active
    ON rounds (is_active) WHERE is_active;

-- 動画：回に追加された動画1本＝1行
CREATE TABLE IF NOT EXISTS videos (
    id               INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY, -- 動画の番号（自動。追加した順に大きくなる）
    round_id         INTEGER     NOT NULL REFERENCES rounds (id), -- どの回か（rounds の id）
    video_id         TEXT        NOT NULL,                -- YouTubeの動画ID（11文字、#22）
    url              TEXT        NOT NULL,                -- 動画単体のURL（watch?v=動画ID の形にそろえる、#36）
    title            TEXT        NOT NULL,                -- タイトル（追加時にAPIキーで取得、#25）
    duration_seconds INTEGER     NOT NULL,                -- 長さ（秒）
    delete_key       TEXT
                     CHECK (delete_key ~ '^[0-9]{4}$'),   -- 削除キー（半角数字4桁、#6）。空（NULL）なら誰も消せない（#37）
    added_at         TIMESTAMPTZ NOT NULL DEFAULT now(),  -- 追加した日時
    playlist_item_id TEXT,                                -- YouTube側の項目ID。空（NULL）なら未反映（#31）
    UNIQUE (round_id, video_id)                           -- 同じ回に同じ動画は入れられない（#22）
);

-- 【表の形の変更】あとから変えた分を、すでにある表にも当てる。何回実行しても大丈夫
-- 削除キーを空でもよいことにした（#37）
ALTER TABLE videos ALTER COLUMN delete_key DROP NOT NULL;

-- 接続状態：直近のYouTube操作の結果（#24）。いつも1行だけ
CREATE TABLE IF NOT EXISTS connection_status (
    id              INTEGER PRIMARY KEY DEFAULT 1 CHECK (id = 1), -- 1行だけにするための仕掛け
    last_result     TEXT NOT NULL DEFAULT 'unknown'
                    CHECK (last_result IN (
                        'unknown',       -- まだ一度も操作していない
                        'ok',            -- 成功
                        'auth_expired',  -- 許可切れ（invalid_grant）
                        'quota',         -- 1日の使用量の上限
                        'error'          -- その他（YouTube側の一時的な不調など）
                    )),
    last_message    TEXT,         -- 失敗したときの理由（エラーの文）
    last_attempt_at TIMESTAMPTZ,  -- 直近の操作の日時
    last_success_at TIMESTAMPTZ   -- 最後に成功した日時
);

-- 接続状態の1行目を用意しておく（もうあれば何もしない）
INSERT INTO connection_status (id) VALUES (1) ON CONFLICT (id) DO NOTHING;

-- YouTubeの許可（リフレッシュトークン）：専用アカウントの再生リストを操作するための長持ちする許可（#40）
-- 秘密。この表にだけ置く。いつも1行だけ。管理ページの「許可し直す」で書き込む（#45）
CREATE TABLE IF NOT EXISTS youtube_auth (
    id            INTEGER PRIMARY KEY DEFAULT 1 CHECK (id = 1), -- 1行だけにするための仕掛け
    refresh_token TEXT,         -- 空（NULL）なら、まだ許可がない
    updated_at    TIMESTAMPTZ   -- 最後に許可し直した日時
);
INSERT INTO youtube_auth (id) VALUES (1) ON CONFLICT (id) DO NOTHING;
