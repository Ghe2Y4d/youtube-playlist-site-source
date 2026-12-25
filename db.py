"""データベース（Neon Postgres）とのつなぎ役。サイトの読み書きは、すべてここを通す。

- connect()：データベースにつなぐ
- init_db()：schema.sql を実行して表を作る（何回実行してもデータは消えない）
- get_active_round() / list_videos()：一覧の表示に使う
- video_exists() / add_video()：動画の追加に使う
- set_synced()：反映できた動画に、YouTube側の項目IDを書き込む
- get_video() / delete_video()：動画の削除に使う
- record_connection() / get_connection()：YouTube操作の結果を記録する・読む（#24）
- get_refresh_token() / save_refresh_token()：YouTubeの許可を読む・書く（#40, #45）
- create_round()：回を作ってアクティブにする（前の回は同時に外す）
- list_rounds() / get_round() / activate_round() / delete_round()：管理ページで使う

表を作る・確かめるとき（作業フォルダで、venvを有効にしてから）:
    python db.py

接続文字列（DATABASE_URL）は .env から読む。秘密なので表示しない（docs/AGENTS.md）。
"""

import os
import sys
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from psycopg.rows import dict_row

PROJECT_DIR = Path(__file__).resolve().parent
SCHEMA_FILE = PROJECT_DIR / "schema.sql"

# 手元では .env を読む。Vercelでは環境変数が最初から入っているので、.env がなくても困らない
load_dotenv(PROJECT_DIR / ".env")

TABLES = {
    "rounds": "回",
    "videos": "動画",
    "connection_status": "接続状態",
    "youtube_auth": "YouTubeの許可",
}


def connect():
    """データベースにつなぐ。with 文で使うと、使い終わったときに自動で閉じる。"""
    url = os.getenv("DATABASE_URL")
    if not url:
        raise RuntimeError(
            "DATABASE_URL が見つかりません。.env の変数名と値を確かめてください。")
    return psycopg.connect(
        url,
        # 命令ごとに自動で確定する。いくつかの命令をまとめて確定したいときは
        # with conn.transaction(): の中に書く（途中で失敗したら全部取り消される）
        autocommit=True,
        # 読み出した行を {"列の名前": 値} の形（辞書）で受け取る
        row_factory=dict_row,
        # Neonの「接続の相乗り（プーラー）」と相性の悪い
        # 「よく使う命令をサーバーに覚えさせる」機能を切っておく（#32）
        prepare_threshold=None,
    )


def init_db(conn):
    """schema.sql の命令をまとめて実行し、表を作る。"""
    conn.execute(SCHEMA_FILE.read_text(encoding="utf-8"))


def get_active_round(conn):
    """アクティブな回を返す。回がまだ1つもなければ None。"""
    return conn.execute(
        "SELECT id, name, playlist_id, created_at FROM rounds WHERE is_active"
    ).fetchone()


def list_videos(conn, round_id):
    """回の動画を、追加した順に返す（#21）。"""
    return conn.execute(
        """
        SELECT id, video_id, url, title, duration_seconds, playlist_item_id
        FROM videos
        WHERE round_id = %s
        ORDER BY id
        """,
        (round_id,),
    ).fetchall()


def video_exists(conn, round_id, video_id):
    """その回に、同じ動画IDの動画がもうあるか（#22）。"""
    row = conn.execute(
        "SELECT 1 FROM videos WHERE round_id = %s AND video_id = %s",
        (round_id, video_id),
    ).fetchone()
    return row is not None


def add_video(conn, round_id, video_id, url, title, duration_seconds, delete_key):
    """動画を1本保存し、その行の番号を返す。この時点では未反映（YouTube側の項目IDは空）。

    delete_key は空（None）でもよい。その動画は誰も消せない（#37）。
    同じ回に同じ動画がもうあれば psycopg.errors.UniqueViolation が起きる
    （2人がほぼ同時に同じ動画を追加したときなど。表の決まりが弾く、#31）。
    """
    row = conn.execute(
        """
        INSERT INTO videos (round_id, video_id, url, title, duration_seconds, delete_key)
        VALUES (%s, %s, %s, %s, %s, %s)
        RETURNING id
        """,
        (round_id, video_id, url, title, duration_seconds, delete_key),
    ).fetchone()
    return row["id"]


def set_synced(conn, video_row_id, playlist_item_id):
    """反映できた動画に、YouTube側の項目IDを書き込む（これで「未反映」が消える、#31）。"""
    conn.execute(
        "UPDATE videos SET playlist_item_id = %s WHERE id = %s",
        (playlist_item_id, video_row_id),
    )


def get_video(conn, video_row_id):
    """動画1本を返す（削除キーも含む）。なければ None。"""
    return conn.execute(
        """
        SELECT id, round_id, video_id, title, delete_key, playlist_item_id
        FROM videos
        WHERE id = %s
        """,
        (video_row_id,),
    ).fetchone()


def delete_video(conn, video_row_id):
    """動画を表から消す（行ごと消す、#31）。"""
    conn.execute("DELETE FROM videos WHERE id = %s", (video_row_id,))


def get_refresh_token(conn):
    """YouTubeの許可（リフレッシュトークン）を返す。まだなければ None。秘密なので表示しないこと。"""
    row = conn.execute("SELECT refresh_token FROM youtube_auth WHERE id = 1").fetchone()
    return row["refresh_token"] if row else None


def save_refresh_token(conn, refresh_token):
    """YouTubeの許可を保存する（前の許可は上書きされる）。"""
    conn.execute(
        "UPDATE youtube_auth SET refresh_token = %s, updated_at = now() WHERE id = 1",
        (refresh_token,),
    )


def get_connection(conn):
    """接続状態（直近のYouTube操作の結果）を返す（#24）。"""
    return conn.execute(
        "SELECT last_result, last_message, last_attempt_at, last_success_at "
        "FROM connection_status WHERE id = 1"
    ).fetchone()


def record_connection(conn, result, message=None):
    """YouTube操作の結果を接続状態に記録する（#24）。成功なら「最後に成功した日時」も更新する。"""
    conn.execute(
        """
        UPDATE connection_status
        SET last_result = %(result)s,
            last_message = %(message)s,
            last_attempt_at = now(),
            last_success_at = CASE WHEN %(result)s = 'ok' THEN now()
                                   ELSE last_success_at END
        WHERE id = 1
        """,
        {"result": result, "message": message},
    )


def create_round(conn, name, playlist_id):
    """回を作ってアクティブにし、その回の番号を返す。

    アクティブな回は常に1つ（#13, #31）。「前の回を外す」と「新しい回を付ける」を
    1回の確定にまとめるので、途中で失敗しても 0 にも 2 にもならない。
    """
    with conn.transaction():
        conn.execute("UPDATE rounds SET is_active = false WHERE is_active")
        row = conn.execute(
            """
            INSERT INTO rounds (name, playlist_id, is_active)
            VALUES (%s, %s, true)
            RETURNING id
            """,
            (name, playlist_id),
        ).fetchone()
    return row["id"]


def list_rounds(conn):
    """すべての回を、新しい順に返す（動画の本数つき）。管理ページで使う（#18）。"""
    return conn.execute(
        """
        SELECT r.id, r.name, r.created_at, r.is_active, count(v.id) AS video_count
        FROM rounds r
        LEFT JOIN videos v ON v.round_id = r.id
        GROUP BY r.id
        ORDER BY r.id DESC
        """
    ).fetchall()


def get_round(conn, round_id):
    """回を1つ返す（動画の本数つき）。なければ None。"""
    return conn.execute(
        """
        SELECT r.id, r.name, r.created_at, r.is_active, count(v.id) AS video_count
        FROM rounds r
        LEFT JOIN videos v ON v.round_id = r.id
        WHERE r.id = %s
        GROUP BY r.id
        """,
        (round_id,),
    ).fetchone()


def delete_round(conn, round_id):
    """回とその動画を、はじめから無かったように消す（#52）。YouTubeの再生リストには触らない。

    アクティブな回は消さない（アクティブは常に1つ、#13）。消せたら True。
    動画を先に消してから回を消す。1回の確定にまとめるので、途中で失敗しても何も消えない。
    """
    with conn.transaction():
        row = conn.execute(
            "SELECT is_active FROM rounds WHERE id = %s FOR UPDATE", (round_id,)).fetchone()
        if row is None or row["is_active"]:
            return False
        conn.execute("DELETE FROM videos WHERE round_id = %s", (round_id,))
        conn.execute("DELETE FROM rounds WHERE id = %s", (round_id,))
    return True


def activate_round(conn, round_id):
    """過去の回をアクティブに戻す（#13）。その回がなければ False。

    create_round と同じく、「前の回を外す」と「この回を付ける」を1回の確定にまとめる（#31）。
    """
    with conn.transaction():
        exists = conn.execute(
            "SELECT 1 FROM rounds WHERE id = %s", (round_id,)).fetchone()
        if exists is None:
            return False
        conn.execute("UPDATE rounds SET is_active = false WHERE is_active")
        conn.execute("UPDATE rounds SET is_active = true WHERE id = %s", (round_id,))
    return True


def main():
    try:
        conn = connect()
    except RuntimeError as error:
        print(error)
        sys.exit(1)
    except psycopg.OperationalError as error:
        # エラー文に接続文字列は含まれないが、念のため種類だけ出す
        print(f"データベースにつなげませんでした（{type(error).__name__}）。")
        print("接続文字列が正しいか、ネットにつながっているかを確かめてください。")
        sys.exit(1)

    with conn:
        version = conn.execute("SHOW server_version").fetchone()["server_version"]
        print(f"データベースにつながりました（PostgreSQL {version}）。")

        init_db(conn)
        print("表を作りました（すでにあった表はそのまま）。")

        for table, label in TABLES.items():
            count = conn.execute(f"SELECT count(*) AS n FROM {table}").fetchone()["n"]
            print(f"  {table}（{label}）：{count} 行")

        active = get_active_round(conn)
        if active:
            print(f"アクティブな回：{active['name']}（番号 {active['id']}）")
        else:
            print("アクティブな回：まだありません")

    print("OK")


if __name__ == "__main__":
    main()
