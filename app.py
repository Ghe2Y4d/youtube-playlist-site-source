"""サイト本体（Flask）。

手元で動かすとき
→ ブラウザで http://127.0.0.1:5000
"""

import hmac
import os
import re
import time
from datetime import timedelta, timezone
from urllib.parse import urlparse

import psycopg
from flask import Flask, abort, redirect, render_template, request, session, url_for
from googleapiclient.errors import HttpError
from werkzeug.middleware.proxy_fix import ProxyFix

import db  # db.py が .env を読み込む
import youtube


def required_env(name):
    """なくては動かない環境変数を読む。なければ、何が足りないかを出して止まる。"""
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"{name} が見つかりません。.env を確かめてください（docs/SETUP.md 9）。")
    return value


# CSSや画像は public/ に置き、サイトの一番上の住所（/style.css など）で配る（#53）。
# Vercelでは public/ の中身を Vercel が直接配る決まり。手元では Flask が同じ住所で配る
app = Flask(__name__, static_folder="public", static_url_path="")
if os.getenv("VERCEL"):
    # Vercelでは手前の中継サーバーが https を受け持つ。本当の住所（https・ドメイン）を
    # Flask に伝えてもらう（許可し直すときの戻り先URLや、送信元の確認で使う）
    app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1, x_host=1)

# クッキー（session）の署名に使う鍵。サイトだけが知っている必要がある（SECURITY.md 1）
app.secret_key = required_env("SECRET_KEY")
SITE_PASSPHRASE = required_env("SITE_PASSPHRASE")
ADMIN_PASSWORD = required_env("ADMIN_PASSWORD")

# 合言葉を入れてから、聞き直すまでの期間（#41）
ENTRY_LIFETIME = timedelta(days=90)
app.config.update(
    PERMANENT_SESSION_LIFETIME=ENTRY_LIFETIME,  # クッキーそのものの寿命
    SESSION_COOKIE_SAMESITE="Lax",  # 別のサイトからの送信には付けない（CSRF対策の土台、#41）
    # https のときだけ送る。手元の http://127.0.0.1 では外す（Vercelでは VERCEL=1 が入っている）
    SESSION_COOKIE_SECURE=bool(os.getenv("VERCEL")),
)

# 管理者の目印の有効期間（#41）
ADMIN_LIFETIME = timedelta(hours=1)
# 回の名前の長さの上限（YouTubeの再生リスト名の上限に合わせる）
ROUND_NAME_MAX = 150
# 日時は日本時間で出す
JST = timezone(timedelta(hours=9))

# 合言葉なしで開けるページ（#28）。static は public/ の CSS や画像
PUBLIC_ENDPOINTS = {"entry", "privacy", "static"}

# 削除キーは半角数字4桁だけ（全角の数字は弾く、#34）。[0-9] は半角の数字だけに当てはまる
DELETE_KEY = re.compile(r"[0-9]{4}")


@app.before_request
def check_request():
    """どのページを開く前にも通る関所。送信元の確認と、合言葉の確認をする。"""
    # 1. フォームの送信（POST）は、このサイトのページから来たものだけ受け付ける（CSRF対策、#41）
    if request.method == "POST" and not is_same_origin():
        abort(403)

    # 2. 合言葉を入れていなければ、入口へ（/privacy などは除く）
    if request.endpoint not in PUBLIC_ENDPOINTS and not has_entered():
        return redirect(url_for("entry"))
    return None


def is_same_origin():
    """送信元がこのサイトか。ブラウザが付ける Origin（なければ Referer）の住所で確かめる。"""
    source = request.headers.get("Origin") or request.headers.get("Referer")
    if not source:
        return False
    return urlparse(source).netloc == request.host


def has_entered():
    """合言葉を入れてから、期間内か（#41）。"""
    entered_at = session.get("entered_at")
    if not isinstance(entered_at, (int, float)):
        return False
    return time.time() - entered_at < ENTRY_LIFETIME.total_seconds()


@app.after_request
def add_safety_headers(response):
    """すべてのページに、安全のための見出し（ヘッダー）を付ける（SECURITY.md 6）。"""
    # 検索エンジンに載せないよう頼む（#41）
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    # よそのサイトの中に、このサイトを埋め込ませない（透明に重ねて押させる「クリックジャッキング」対策、#50）
    response.headers["X-Frame-Options"] = "DENY"
    # ファイルの種類をブラウザに勝手に推測させない
    response.headers["X-Content-Type-Options"] = "nosniff"
    # YouTubeなど外のサイトへのリンクを開いたとき、このサイトのURLを相手に伝えない（#50）
    response.headers["Referrer-Policy"] = "same-origin"
    return response


@app.route("/entry", methods=["GET", "POST"])
def entry():
    """入口：合言葉を入れる（#1）。"""
    if request.method == "GET":
        if has_entered():
            return redirect(url_for("index"))
        return render_template("entry.html")

    passphrase = request.form.get("passphrase", "").strip()
    # compare_digest：かかる時間で中身を推測されない比べ方（SECURITY.md 2）
    if not passwords_match(passphrase, SITE_PASSPHRASE):
        return render_template("entry.html", error="パスワードが違います。"), 400

    session.clear()
    session["entered_at"] = time.time()  # 入った日時。ここから3カ月で聞き直す
    session.permanent = True  # ブラウザを閉じても覚えておく
    return redirect(url_for("index"))


@app.route("/privacy")
def privacy():
    """プライバシーポリシー。合言葉なしで見られる（#28）。"""
    return render_template("privacy.html")


def passwords_match(given, expected):
    """パスワードを比べる。かかる時間で中身を推測されない比べ方（SECURITY.md 2, 3）。"""
    return hmac.compare_digest(given.encode(), expected.encode())


def is_admin():
    """管理者パスワードを入れてから1時間以内か（#41）。"""
    admin_until = session.get("admin_until")
    return isinstance(admin_until, (int, float)) and time.time() < admin_until


@app.template_filter("jst")
def format_jst(moment):
    """日時を日本時間の「yyyy-mm-dd」の形にする。"""
    return moment.astimezone(JST).strftime("%Y-%m-%d")


@app.template_filter("jst_time")
def format_jst_time(moment):
    """日時を日本時間の「yyyy-mm-dd hh:mm」の形にする。空なら「なし」。"""
    return moment.astimezone(JST).strftime("%Y-%m-%d %H:%M") if moment else "なし"


@app.template_filter("duration")
def format_duration(seconds):
    """秒を「1:02:03」や「4:13」の形にする（画面の中で {{ 秒 | duration }} と書いて使う）。"""
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02}:{secs:02}"
    return f"{minutes}:{secs:02}"


def show_main(conn, error=None, form=None, status=200):
    """メイン画面を返す。error があれば追加フォームの上に出し、入力した値を残す。"""
    active = db.get_active_round(conn)
    videos = db.list_videos(conn, active["id"]) if active else []
    total = sum(video["duration_seconds"] for video in videos)
    unsynced = [video for video in videos if not video["playlist_item_id"]]
    # 直近のYouTube操作が許可切れで失敗していたら、注意を出す（#24）
    connection = db.get_connection(conn)
    auth_problem = connection is not None and connection["last_result"] == "auth_expired"
    return render_template(
        "index.html", round=active, videos=videos, total=total,
        unsynced_count=len(unsynced), auth_problem=auth_problem,
        error=error, form=form or {},
    ), status


@app.route("/")
def index():
    """メイン：アクティブな回の一覧（SPEC.md「メイン」）。"""
    with db.connect() as conn:
        return show_main(conn)


@app.post("/add")
def add():
    """動画を追加する。うまくいったらメイン画面に戻り、だめなら理由を出す。"""
    url = request.form.get("url", "").strip()
    delete_key = request.form.get("delete_key", "").strip()
    form = {"url": url, "delete_key": delete_key}

    with db.connect() as conn:
        error = try_add(conn, url, delete_key)
        if error:
            return show_main(conn, error=error, form=form, status=400)

    # 成功したら一覧へ戻す（再読み込みで二重に送られないように、POSTのあとは移動させる）
    return redirect(url_for("index"))


def try_add(conn, url, delete_key):
    """チェックして保存する。だめなときは、画面に出す理由の文を返す。成功なら None。"""
    active = db.get_active_round(conn)
    if active is None:
        return "まだリストがありません。"

    video_id = youtube.extract_video_id(url)
    if video_id is None:
        return "YouTubeの動画のURLを入れてください。"
    # 削除キーは空でもよい（その動画は誰も消せない、#37）。入れるなら半角数字4桁
    if delete_key and not DELETE_KEY.fullmatch(delete_key):
        return "削除キーは半角数字4桁で入れてください（空欄なら削除できない動画になります）。"

    # YouTubeに問い合わせる前に、重複を確かめる（使用量の節約）
    if db.video_exists(conn, active["id"], video_id):
        return "この動画は既にリストにあります。"

    try:
        info = youtube.fetch_video_info(video_id)
    except HttpError:
        return "YouTubeから動画の情報を取れませんでした。少し待ってから、もう一度試してください。"
    if info is None:
        return "動画が見つかりません（存在しない・非公開・削除済み）。"

    try:
        # URLは入力のままではなく、動画単体の形で保存する（list= や t= を落とす、#36）
        video_row_id = db.add_video(conn, active["id"], video_id,
                                    youtube.video_url(video_id),
                                    info["title"], info["duration_seconds"],
                                    delete_key or None)
    except psycopg.errors.UniqueViolation:
        # 確かめてから保存するまでの間に、誰かが同じ動画を入れた
        return "この動画は既にリストにあります。"

    # 保存できたら、すぐYouTubeの再生リストに反映する（#3）。
    # 失敗しても動画は保存済みなので、追加は成功として一覧に戻る（「未反映」の印がつく、#10）
    sync_to_youtube(conn, active["playlist_id"], video_row_id, video_id)
    return None


def sync_to_youtube(conn, playlist_id, video_row_id, video_id):
    """動画1本をYouTubeの再生リストに足し、結果を記録する。

    結果の種類を返す："ok"（反映できた）、"auth_expired"・"quota"・"error"（失敗）。
    追加のときと、書き出し（未反映をまとめて送り直す）で使う。
    """
    try:
        item_id = youtube.add_to_playlist(playlist_id, video_id)
    except Exception as error:  # どんな失敗でも、サイトは止めずに「未反映」で残す
        kind, message = youtube.classify_error(error)
        db.record_connection(conn, kind, message)
        app.logger.warning("YouTubeへの反映に失敗しました（%s）：%s", kind, message)
        return kind
    db.set_synced(conn, video_row_id, item_id)
    db.record_connection(conn, "ok")
    return "ok"


@app.post("/export")
def export():
    """書き出し：アクティブな回の未反映の動画を、追加した順にYouTubeへ送り直す。誰でも押せる（#19）。"""
    with db.connect() as conn:
        active = db.get_active_round(conn)
        if active:
            for video in db.list_videos(conn, active["id"]):
                if video["playlist_item_id"]:
                    continue  # 反映済みは送らない（何度押しても二重にならない）
                result = sync_to_youtube(conn, active["playlist_id"], video["id"], video["video_id"])
                # 許可切れ・使用量の上限は、続けても全部失敗するので、そこでやめる（#44）
                if result in ("auth_expired", "quota"):
                    break
    # 結果は一覧の「未反映」の印と、許可切れの注意で分かる
    return redirect(url_for("index"))


@app.route("/delete/<int:video_row_id>", methods=["GET", "POST"])
def delete(video_row_id):
    """動画の削除。GET：削除キーを聞くページを出す。POST：キーが合えば消す（#6, #27）。"""
    with db.connect() as conn:
        video = db.get_video(conn, video_row_id)
        active = db.get_active_round(conn)
        # 消せるのはアクティブな回の動画だけ（#13）
        if video is None or active is None or video["round_id"] != active["id"]:
            return render_template("delete.html", video=None,
                                   error="動画が見つかりません（もう消されたかもしれません）。"), 404
        if request.method == "GET":
            return render_template("delete.html", video=video)

        # 削除キーのない動画も、ふつうの動画と同じに見せる（キーがあるかどうかは明かさない、#39）。
        # 何を入れても「違います」になる
        if video["delete_key"] is None or request.form.get("delete_key", "").strip() != video["delete_key"]:
            return render_template("delete.html", video=video, error="削除キーが違います。"), 400

        # 反映済みなら、先にYouTubeの再生リストから消す。
        # YouTubeで消せなかったら、サイトからも消さない（2か所が食い違わないように、#38）
        if video["playlist_item_id"]:
            try:
                youtube.remove_from_playlist(video["playlist_item_id"])
            except Exception as error:
                kind, message = youtube.classify_error(error)
                db.record_connection(conn, kind, message)
                app.logger.warning("YouTubeからの削除に失敗しました（%s）：%s", kind, message)
                return render_template(
                    "delete.html", video=video,
                    error="YouTubeから消せなかったので、削除していません。少し待ってから、もう一度試してください。",
                ), 503
            db.record_connection(conn, "ok")

        db.delete_video(conn, video["id"])
    return redirect(url_for("index"))


def show_admin(conn, error=None, info=None, form=None, status=200):
    """管理ページを返す。管理者でなければ、管理者パスワードを聞く画面にする。"""
    if not is_admin():
        return render_template("admin.html", logged_in=False, error=error), status
    return render_template(
        "admin.html", logged_in=True, rounds=db.list_rounds(conn),
        connection=db.get_connection(conn), has_auth=bool(db.get_refresh_token(conn)),
        error=error, info=info, form=form or {},
    ), status


@app.route("/admin")
def admin():
    """管理ページ（#5, #15）。メインの「新しい回を作る」から来る。"""
    with db.connect() as conn:
        return show_admin(conn)


@app.post("/admin/login")
def admin_login():
    """管理者パスワードを確かめる。合っていたら1時間だけ管理者にする（#41）。"""
    password = request.form.get("password", "").strip()
    if not passwords_match(password, ADMIN_PASSWORD):
        return render_template("admin.html", logged_in=False,
                               error="管理者パスワードが違います。"), 400
    session["admin_until"] = time.time() + ADMIN_LIFETIME.total_seconds()
    return redirect(url_for("admin"))


@app.post("/admin/rounds")
def admin_create_round():
    """新しい回を作る：YouTubeに限定公開の再生リストを作り、その回をアクティブにする（#23）。"""
    if not is_admin():
        return redirect(url_for("admin"))
    name = request.form.get("name", "").strip()
    form = {"name": name}

    with db.connect() as conn:
        if not name:
            return show_admin(conn, error="リストの名前を入れてください。", form=form, status=400)
        if len(name) > ROUND_NAME_MAX:
            return show_admin(conn, error=f"リストの名前は{ROUND_NAME_MAX}文字までです。",
                              form=form, status=400)
        # 先にYouTubeで再生リストを作る（回には再生リストIDが要るため）。
        # 失敗したら回も作らない
        try:
            playlist_id = youtube.create_playlist(name)
        except Exception as error:
            kind, message = youtube.classify_error(error)
            db.record_connection(conn, kind, message)
            app.logger.warning("再生リストを作れませんでした（%s）：%s", kind, message)
            return show_admin(
                conn, form=form, status=503,
                error="YouTubeで再生リストを作れなかったので、リストは作っていません。"
                      "許可が切れていないか確かめてください。",
            )
        db.record_connection(conn, "ok")
        db.create_round(conn, name, playlist_id)
    return redirect(url_for("index"))


@app.route("/admin/rounds/<int:round_id>/activate", methods=["GET", "POST"])
def admin_activate(round_id):
    """過去の回をアクティブに戻す（#13）。GET：確認のページ。POST：実行（#52）。"""
    if not is_admin():
        return redirect(url_for("admin"))
    with db.connect() as conn:
        target = db.get_round(conn, round_id)
        if target is None:
            return show_admin(conn, error="そのリストが見つかりません。", status=404)
        if request.method == "GET":
            return render_template("admin_confirm.html", action="activate", target=target,
                                   active=db.get_active_round(conn))
        db.activate_round(conn, round_id)
    return redirect(url_for("index"))


@app.route("/admin/rounds/<int:round_id>/delete", methods=["GET", "POST"])
def admin_delete_round(round_id):
    """リスト（回）を削除する。GET：確認のページ。POST：実行（#52）。

    そのリストと動画を、はじめから無かったように消す。YouTubeの再生リストは残す。
    アクティブなリストは消せない（アクティブは常に1つ、#13）。
    """
    if not is_admin():
        return redirect(url_for("admin"))
    with db.connect() as conn:
        target = db.get_round(conn, round_id)
        if target is None:
            return show_admin(conn, error="そのリストが見つかりません。", status=404)
        if target["is_active"]:
            return show_admin(conn, error="アクティブなリストは削除できません。先に別のリストをアクティブにしてください。",
                              status=400)
        if request.method == "GET":
            return render_template("admin_confirm.html", action="delete", target=target)
        db.delete_round(conn, round_id)
        return show_admin(conn, info=f"リスト「{target['name']}」を削除しました。YouTubeの再生リストは残っています。")


# 接続状態の種類を、管理ページで出すことばにする
RESULT_LABELS = {
    "unknown": "まだ一度も操作していません",
    "ok": "つながっています",
    "auth_expired": "許可が切れています（「許可し直す」をしてください）",
    "quota": "今日のYouTubeの使用量の上限に達しました（日本時間の夕方に戻ります）",
    "error": "YouTube側の一時的な不調などで失敗しました",
}
app.jinja_env.globals["RESULT_LABELS"] = RESULT_LABELS


@app.post("/admin/check")
def admin_check():
    """接続を確かめる：許可が生きているか、押したときだけYouTubeに問い合わせる（#24）。"""
    if not is_admin():
        return redirect(url_for("admin"))
    with db.connect() as conn:
        try:
            channel = youtube.check_connection()
        except Exception as error:
            kind, message = youtube.classify_error(error)
            db.record_connection(conn, kind, message)
            return show_admin(conn, error=f"つながりませんでした：{RESULT_LABELS[kind]}")
        db.record_connection(conn, "ok")
        if channel is None:
            return show_admin(conn, error="つながりましたが、このアカウントにはYouTubeチャンネルがありません。")
        return show_admin(conn, info=f"つながっています（チャンネル：{channel}）。")


def oauth_redirect_uri():
    """Googleの同意画面から戻ってくる先のURL。Google Cloud に同じURLを登録しておく（SETUP.md 4）。"""
    return url_for("admin_oauth_callback", _external=True)


@app.post("/admin/oauth/start")
def admin_oauth_start():
    """許可し直す（1）：Googleの同意画面へ移る（#45）。"""
    if not is_admin():
        return redirect(url_for("admin"))
    try:
        url, state, code_verifier = youtube.start_authorization(oauth_redirect_uri())
    except youtube.NotAuthorized as error:
        with db.connect() as conn:
            return show_admin(conn, error=str(error), status=500)
    # 戻ってきたときに照合するため、クッキーに預ける
    session["oauth_state"] = state
    session["oauth_code_verifier"] = code_verifier
    return redirect(url)


@app.route("/admin/oauth/callback")
def admin_oauth_callback():
    """許可し直す（2）：Googleの同意画面から戻ってくる。許可をデータベースに保存する（#40, #45）。"""
    if not is_admin():
        return redirect(url_for("admin"))
    state = session.pop("oauth_state", None)
    code_verifier = session.pop("oauth_code_verifier", None)

    with db.connect() as conn:
        if request.args.get("error"):
            # 同意画面で「キャンセル」などを押した
            return show_admin(conn, error="許可されませんでした。もう一度「許可し直す」を押してください。")
        # state が預けたものと同じか確かめる（よそから送り込まれた戻りを弾く、CSRF対策）
        if not state or not hmac.compare_digest(request.args.get("state", ""), state):
            return show_admin(conn, error="確認に失敗しました。もう一度「許可し直す」を押してください。",
                              status=400)
        try:
            refresh_token = youtube.finish_authorization(
                oauth_redirect_uri(), code_verifier, request.args.get("code", ""))
        except Exception as error:
            app.logger.warning("許可を受け取れませんでした：%s", youtube.classify_error(error)[1])
            return show_admin(conn, error="許可を受け取れませんでした。もう一度「許可し直す」を押してください。",
                              status=400)
        db.save_refresh_token(conn, refresh_token)
        db.record_connection(conn, "ok")  # これでメイン画面の注意も消える
        return show_admin(conn, info="許可し直しました。「接続を確かめる」で、つながっているチャンネルを確認できます。")


if __name__ == "__main__":
    # debug=True：コードを書き換えると自動で読み直し、エラーの詳しい画面を出す。手元専用
    app.run(debug=True)
