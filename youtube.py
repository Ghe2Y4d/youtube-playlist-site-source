"""YouTubeとのやりとり。

- extract_video_id()：URLから動画ID（11文字）を取り出す
- video_url()：動画IDから、動画単体のURLを作る（#36）
- fetch_video_info()：APIキーで動画のタイトルと長さを取る（#25）
- add_to_playlist()：許可（OAuth）を使って、再生リストに動画を足す（#3）
- remove_from_playlist()：再生リストから動画を消す（#6）
- create_playlist()：限定公開の再生リストを作る（#20, #23）
- classify_error()：YouTubeの操作が失敗した理由を、接続状態の種類に分ける（#24）
- check_connection()：許可が生きているか確かめ、つながっているチャンネル名を返す（#24）
- start_authorization() / finish_authorization()：許可し直す（Googleの同意画面を通る、#45）

APIキー（YOUTUBE_API_KEY）とOAuthクライアント（GOOGLE_CLIENT_ID・GOOGLE_CLIENT_SECRET）は環境変数から、
許可（リフレッシュトークン）はデータベースから読む（#40）。どれも秘密なので表示しない。
"""

import os
import re
from urllib.parse import parse_qs, urlparse

from google.auth.exceptions import RefreshError
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

import db

# 再生リストを作る・動画を足す・消すための許可の範囲（check_playlist.py と同じ）
SCOPES = ["https://www.googleapis.com/auth/youtube"]
AUTH_URI = "https://accounts.google.com/o/oauth2/auth"
TOKEN_URI = "https://oauth2.googleapis.com/token"

# Googleが返す許可の範囲の書き方が少し違っても、エラーにしない
os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")


class NotAuthorized(Exception):
    """許可がまだない、またはOAuthクライアントの設定がない。"""

# 受け付けるYouTubeの住所（ドメイン）
YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"}
SHORT_HOSTS = {"youtu.be", "www.youtu.be"}

# 動画IDは英数字と - _ の11文字
VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")


def extract_video_id(url):
    """YouTubeのURLから動画IDを取り出す。YouTubeの動画のURLでなければ None。

    同じ動画でもURLの書き方は何通りもあるので、IDで比べる（#22）:
      https://www.youtube.com/watch?v=ID
      https://youtu.be/ID
      https://www.youtube.com/shorts/ID  （/live/ID・/embed/ID も）
    """
    url = url.strip()
    if "://" not in url:
        url = "https://" + url  # 「youtu.be/…」のように https:// を省いた形も受け付ける
    parts = urlparse(url)
    host = (parts.hostname or "").lower()
    path = [p for p in parts.path.split("/") if p]

    candidate = None
    if host in SHORT_HOSTS and path:
        candidate = path[0]
    elif host in YOUTUBE_HOSTS:
        if path == ["watch"]:
            candidate = parse_qs(parts.query).get("v", [None])[0]
        elif len(path) >= 2 and path[0] in ("shorts", "live", "embed"):
            candidate = path[1]

    if candidate and VIDEO_ID.fullmatch(candidate):
        return candidate
    return None


def video_url(video_id):
    """動画単体のURLを作る。入力にあった list=（再生リスト）や t=（再生位置）などは付けない（#36）。"""
    return f"https://www.youtube.com/watch?v={video_id}"


def parse_duration(iso):
    """YouTubeの長さ（例：PT1H2M3S）を秒に直す。ライブ配信などは 0。"""
    match = re.fullmatch(
        r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", iso or "")
    if not match:
        return 0
    days, hours, minutes, seconds = (int(x or 0) for x in match.groups())
    return ((days * 24 + hours) * 60 + minutes) * 60 + seconds


def fetch_video_info(video_id):
    """動画のタイトルと長さ（秒）を返す。見つからない（存在しない・非公開）なら None。

    YouTubeにつながらない・1日の使用量の上限などのときは、エラー（例外）がそのまま上がる。
    """
    api_key = os.getenv("YOUTUBE_API_KEY")
    if not api_key:
        raise RuntimeError("YOUTUBE_API_KEY が見つかりません。.env を確かめてください。")
    youtube = build("youtube", "v3", developerKey=api_key, cache_discovery=False)
    response = youtube.videos().list(
        part="snippet,contentDetails", id=video_id).execute()
    items = response.get("items", [])
    if not items:
        return None
    video = items[0]
    return {
        "title": video["snippet"]["title"],
        "duration_seconds": parse_duration(video["contentDetails"]["duration"]),
    }


def _client():
    """OAuthクライアント（このサイトの身分証）のIDとシークレットを環境変数から読む。"""
    client_id = os.getenv("GOOGLE_CLIENT_ID")
    client_secret = os.getenv("GOOGLE_CLIENT_SECRET")
    if not client_id or not client_secret:
        raise NotAuthorized("GOOGLE_CLIENT_ID・GOOGLE_CLIENT_SECRET が .env にありません。")
    return client_id, client_secret


def get_credentials():
    """データベースの許可（リフレッシュトークン）から、YouTubeを操作するための資格を作る（#40）。

    通行証（アクセストークン）は持たずに渡す。YouTubeに問い合わせるときに、
    ライブラリがリフレッシュトークンで自動的にもらう（許可が切れていれば RefreshError）。
    """
    client_id, client_secret = _client()
    with db.connect() as conn:
        refresh_token = db.get_refresh_token(conn)
    if not refresh_token:
        raise NotAuthorized("許可がまだありません。管理ページの「許可し直す」をしてください。")
    return Credentials(
        token=None, refresh_token=refresh_token, token_uri=TOKEN_URI,
        client_id=client_id, client_secret=client_secret, scopes=SCOPES,
    )


def check_connection():
    """許可が生きているか確かめ、つながっているチャンネル名を返す（チャンネルがなければ None）。"""
    youtube = build("youtube", "v3", credentials=get_credentials(), cache_discovery=False)
    response = youtube.channels().list(part="snippet", mine=True).execute()
    items = response.get("items", [])
    return items[0]["snippet"]["title"] if items else None


def _flow(redirect_uri, code_verifier=None):
    client_id, client_secret = _client()
    config = {"web": {
        "client_id": client_id, "client_secret": client_secret,
        "auth_uri": AUTH_URI, "token_uri": TOKEN_URI,
    }}
    return Flow.from_client_config(
        config, scopes=SCOPES, redirect_uri=redirect_uri, code_verifier=code_verifier)


def start_authorization(redirect_uri):
    """許可し直す（1）：Googleの同意画面のURLを作る。

    (同意画面のURL, state, code_verifier) を返す。state と code_verifier は戻ってきたときの
    照合に使うので、クッキー（session）に預けておく。どちらも「取り違え・横取り防止の合言葉」。
    """
    flow = _flow(redirect_uri)
    url, state = flow.authorization_url(
        access_type="offline",  # リフレッシュトークン（長持ちする許可）ももらう
        prompt="consent",       # 毎回同意画面を出す（出さないとリフレッシュトークンがもらえないことがある）
    )
    return url, state, flow.code_verifier


def finish_authorization(redirect_uri, code_verifier, code):
    """許可し直す（2）：Googleから戻ってきた code を、リフレッシュトークンに引き換えて返す。"""
    flow = _flow(redirect_uri, code_verifier=code_verifier)
    flow.fetch_token(code=code)
    refresh_token = flow.credentials.refresh_token
    if not refresh_token:
        raise NotAuthorized("Googleからリフレッシュトークンがもらえませんでした。")
    return refresh_token


def add_to_playlist(playlist_id, video_id):
    """再生リストの最後に動画を足し、YouTube側の項目ID（削除に使う）を返す。

    失敗したらエラー（例外）がそのまま上がる。理由は classify_error() で分ける。
    """
    youtube = build("youtube", "v3", credentials=get_credentials(), cache_discovery=False)
    item = youtube.playlistItems().insert(
        part="snippet",
        body={"snippet": {
            "playlistId": playlist_id,
            "resourceId": {"kind": "youtube#video", "videoId": video_id},
        }},
    ).execute()
    return item["id"]


def create_playlist(title):
    """限定公開の再生リストを作り、その再生リストIDを返す（#20, #23）。"""
    youtube = build("youtube", "v3", credentials=get_credentials(), cache_discovery=False)
    created = youtube.playlists().insert(
        part="snippet,status",
        body={
            "snippet": {"title": title},
            "status": {"privacyStatus": "unlisted"},  # 限定公開
        },
    ).execute()
    return created["id"]


def remove_from_playlist(playlist_item_id):
    """再生リストから項目を消す。YouTube側でもう消えていた（404）なら、消えたとみなして成功にする。"""
    youtube = build("youtube", "v3", credentials=get_credentials(), cache_discovery=False)
    try:
        youtube.playlistItems().delete(id=playlist_item_id).execute()
    except HttpError as error:
        if error.status_code != 404:
            raise


def classify_error(error):
    """失敗の理由を、接続状態の種類（schema.sql の last_result）と短い説明に分ける。"""
    if isinstance(error, (RefreshError, NotAuthorized)):
        # RefreshError：許可が切れている・取り消された（invalid_grant）
        kind = "auth_expired"
    elif isinstance(error, HttpError) and _is_quota_error(error):
        kind = "quota"
    else:
        kind = "error"
    message = f"{type(error).__name__}: {error}"
    # エラー文に問い合わせ先のURLが入ることがある。APIキー（key=…）が混ざっていたら伏せる
    message = re.sub(r"key=[^&\s\"']+", "key=***", message)
    return kind, message[:300]  # 長すぎる文は切る


def _is_quota_error(error):
    """1日の使用量の上限に達したエラーか。"""
    reasons = {detail.get("reason") for detail in (error.error_details or [])
               if isinstance(detail, dict)}
    return bool(reasons & {"quotaExceeded", "dailyLimitExceeded"})
