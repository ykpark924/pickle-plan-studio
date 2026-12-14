"""기획안 정리소 — backend.

나 혼자 쓰는 기획안 목록(localStorage)을 SQLite 로 옮기고, 기획안 하나를 고르면 그 기획안의
수정 메모·구현 기록·서브 기획을 한 화면에서 다룬다.

이 앱은 사람마다 자기 계정에 따로 설치해 쓰는 앱이다(전용 메신저와 같은 방식).
  · 각자 자기 DB(plans.db)에 자기 기획안을 둔다. 남의 기획안은 내 DB 에 없다.
  · 다른 사람과 기획안을 나누는 길은 두 가지다.
      ① 6자리 공유 코드 + 공유 꾸러미(PS1-…). 코드를 가진 사람이 자기 앱에서 받아 보고
         의견을 남긴다. (다른 사람의 DB 를 열어 보지 않는다)
      ② 내 앱에 함께 쓰기로 초대한 사람(member)은 내 앱 안에서 공유 중인 기획안을 보고
         의견을 남긴다. 이때도 '나만 보기' 기획안은 절대 보이지 않는다.
  · 페이지·서버 코드 업데이트는 만든 사람(박영규)이 내보내고, 각자 🚀 자체빌드로 다시 설치한다.

하단 개발자 앱 목록은 dev_app_list.py(공용 모듈)를 기본값으로 쓰고, 만든 사람이 앱 안에서
바꾼 값은 app_meta 에 남겨 그 미니앱만 다르게 쓴다.
"""

import base64
import io
import json
import os
import re
import sqlite3
import time
import uuid
import zipfile
import zlib
from pathlib import Path

from flask import Flask, Response, jsonify, request

app = Flask(__name__)

# 한글을 \uXXXX 로 부풀리지 않고 그대로 내보낸다. 응답이 커지면 플랫폼이 192KB 를 넘겨
# 답을 버리기 때문에(too_large), 응답은 짧게: 이스케이프 없이 + 공백 없이 보낸다.
try:  # Flask 2.2+ 의 JSON 설정
    app.json.ensure_ascii = False
    app.json.compact = True
    app.json.sort_keys = False
except Exception:  # noqa: BLE001  (예전 Flask)
    pass
app.config["JSON_AS_ASCII"] = False
app.config["JSON_SORT_KEYS"] = False

def data_dir():
    """지금 실행 폴더의 데이터 자리.

    앱 설정(app.config)이 있으면 그것을, 없으면 플랫폼이 넣어 주는 DATA_DIR 을 쓴다.
    시험에서는 여러 데이터 자리를 번갈아 쓰려고 설정값으로 바꿔 끼운다.
    """
    return (app.config.get("DATA_DIR")
            or os.environ.get("DATA_DIR")
            or os.path.join(os.path.dirname(os.path.abspath(__file__)), "_data"))

def db_path():
    return os.path.join(data_dir(), "plans.db")

# 화면이 새 버전을 알아채는 데 쓰는 버전 문자열. 페이지를 고쳐 배포할 때마다 올린다.
APP_VERSION = "2026.12.14-r9"

# --- 공유 코드 -------------------------------------------------------------
# 0/O, 1/I 처럼 헷갈리는 글자를 뺀 32자. 6자리면 10억 가지가 넘는다.
CODE_CHARS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
CODE_LEN = 6
PACKAGE_PREFIX = "PS1"
PACKAGE_MAX = 190000

# --- 값 크기 ---------------------------------------------------------------
TITLE_MAX = 80
CATEGORY_MAX = 20
CATEGORY_LIMIT = 12
DESC_MAX = 20000
SUB_LIMIT = 60
SUB_TITLE_MAX = 200
SUB_DESC_MAX = 1000
REPORT_MAX = 60000
NOTE_MAX = 4000
COMMENT_MAX = 2000
DOC_MAX = 150000
NAME_MAX = 40

STATUSES = ("draft", "review", "done")
VISIBILITIES = ("private", "shared")

# --- 하단 개발자 앱 목록 ----------------------------------------------------
# 기본값은 mini-apps/_shared/dev_app_list.json → dev_app_list.py 로 내려온 공용 목록이다.
# 이 줄은 자체 빌드(.zip)를 만들 때 그때의 설정값으로 바뀌어 들어간다.
try:
    from dev_app_list import DEFAULT_DEV_APPS as _DEV_MODULE_APPS
except Exception:  # noqa: BLE001  (모듈이 아직 없는 폴더에서도 그대로 돈다)
    _DEV_MODULE_APPS = [
        {"id": "game-yongho-yuhui", "label": "🎮 용호유희",
         "url": "https://the-way-of-big-fury-prototype.driedgoat8.chatgpt.site/",
         "kind": "game", "order": 1},
        {"id": "mini-app-messenger", "label": "💬 전용 메신저",
         "url": "pickle://mini-app?id=fa4b343f-bd39-4d6a-9f53-b5af814faa72",
         "kind": "mini-app", "order": 2},
    ]

DEV_APPS = [dict(x) for x in _DEV_MODULE_APPS]
DEFAULT_DEV_APPS = [dict(x) for x in DEV_APPS]  # @dev-apps
# 하단 목록·설치 창은 '제작자가 만든 다른 앱'이라 자기 앱은 뺀다.
OWN_APP_ID = "mini-app-plan-studio"
DEV_APPS_KEY = "dev_apps_json"
FOOTER_META_KEY = "footer_link_json"  # 예전 한 줄 링크에서 옮겨 온 값
DEV_APPS_MAX = 6
DEV_LABEL_MAX = 40
DEV_URL_MAX = 300
DEV_KINDS = ("game", "mini-app", "web")
DEV_URL_RE = re.compile(r"^(https://[^\s<>\"']+|pickle://mini-app\?id=[0-9a-fA-F-]{8,64})$")

def now_ms():
    return int(time.time() * 1000)

def clean_text(raw, limit, default="", strip=True):
    """사용자가 쓴 글을 다듬는다. 제어문자를 없애고 길이를 자른다.

    strip=False 면 앞뒤 공백을 건드리지 않는다 — 구현 기록처럼 글자를 그대로
    살려야 하는 값에 쓴다. (옮겨 온 기획안이 한 글자도 달라지지 않게)
    """
    if raw is None:
        return default
    if not isinstance(raw, str):
        return default
    text = raw.replace("\r\n", "\n").replace("\r", "\n")
    text = "".join(ch for ch in text if ch == "\n" or ch == "\t" or ord(ch) >= 32)
    if strip:
        text = text.strip()
    if len(text) > limit:
        text = text[:limit]
    return text

def clean_name(raw):
    return " ".join(clean_text(raw, NAME_MAX).split())

# ---------------------------------------------------------------- SQLite
def get_db():
    folder = data_dir()
    os.makedirs(folder, exist_ok=True)
    conn = sqlite3.connect(db_path(), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS plans (
            id TEXT PRIMARY KEY,
            doc TEXT NOT NULL DEFAULT '{}',
            visibility TEXT NOT NULL DEFAULT 'private',
            share_code TEXT NOT NULL DEFAULT '',
            link_public INTEGER NOT NULL DEFAULT 0,  -- 보기 전용 링크에도 공개할지 (기본 0 = 링크로는 안 보임)
            owner_id TEXT NOT NULL DEFAULT '',
            owner_name TEXT NOT NULL DEFAULT '',
            received INTEGER NOT NULL DEFAULT 0,
            origin_id TEXT NOT NULL DEFAULT '',
            origin_owner TEXT NOT NULL DEFAULT '',
            created_at INTEGER NOT NULL DEFAULT 0,
            updated_at INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    # 예전 DB(r7 이하)에는 link_public 이 없다 — 있으면 그대로, 없으면 더한다.
    # 기본값 0 이라 예전에 '공유 중'이던 기획안도 보기 전용 링크에서는 가려진다.
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(plans)").fetchall()}
    if "link_public" not in cols:
        conn.execute("ALTER TABLE plans ADD COLUMN link_public INTEGER NOT NULL DEFAULT 0")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_plans_updated ON plans(updated_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_plans_code ON plans(share_code)")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS plan_comments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            plan_id TEXT NOT NULL,
            author_id TEXT NOT NULL DEFAULT '',
            author_name TEXT NOT NULL DEFAULT '',
            author_role TEXT NOT NULL DEFAULT '',
            content TEXT NOT NULL DEFAULT '',
            reflected INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_comments_plan ON plan_comments(plan_id, id)"
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS app_meta (
            k TEXT PRIMARY KEY,
            v TEXT NOT NULL DEFAULT ''
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS people (
            user_id TEXT PRIMARY KEY,
            name TEXT NOT NULL DEFAULT '',
            updated_at INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    # 사람 수 (방장만 본다). 정상 호출(owner·member)마다 사람별 한 줄씩 남긴다.
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS app_visitors (
            user_id TEXT PRIMARY KEY,
            name TEXT NOT NULL DEFAULT '',
            role TEXT NOT NULL DEFAULT '',
            first_seen INTEGER NOT NULL DEFAULT 0,
            last_seen INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    conn.commit()
    return conn

def get_caller():
    """요청한 사람. 페이지가 붙여 주는 X-User / X-User-Role 헤더로만 정한다.

    헤더가 없는 호출(보기 전용 링크, 앱 밖의 api/load)은 신원 없는 viewer 로 본다.
    예전에는 그런 호출을 곧바로 방장(local-owner)으로 승격시켰다.
    (로컬 시험에서만 PLANSTUDIO_TEST_OWNER=1 로 예전처럼 방장이 된다.)
    """
    user_id = clean_text(request.headers.get("X-User"), 80)
    role = (request.headers.get("X-User-Role") or "").strip().lower()
    if role not in ("owner", "member"):
        role = "viewer"
    if not user_id:
        if os.environ.get("PLANSTUDIO_TEST_OWNER") == "1" and role == "owner":
            return "local-owner", "owner"
        return "", "viewer"
    return user_id, role

def meta_value(conn, key):
    row = conn.execute("SELECT v FROM app_meta WHERE k = ?", (key,)).fetchone()
    return (row["v"] if row else "") or ""

def meta_set(conn, key, value):
    conn.execute(
        "INSERT INTO app_meta (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v",
        (key, value or ""),
    )

def person_name(conn, user_id, role):
    row = conn.execute("SELECT name FROM people WHERE user_id = ?", (user_id,)).fetchone()
    name = (row["name"] if row else "") or ""
    if name:
        return name
    owner = meta_value(conn, "owner_name")
    if role == "owner" and owner:
        return owner
    return ""

# ------------------------------------------------------------- 사람 수 (방장만)
def record_visitor(conn, user_id, role, name=""):
    """정상 호출(owner·member)을 사람별 한 줄로 남긴다. 익명(viewer)은 기록하지 않는다."""
    user_id = clean_text(user_id, 80)
    if not user_id or role not in ("owner", "member"):
        return
    now = now_ms()
    try:
        conn.execute(
            "INSERT INTO app_visitors(user_id,name,role,first_seen,last_seen)"
            " VALUES(?,?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET"
            " last_seen=excluded.last_seen,"
            " role=CASE WHEN app_visitors.role='owner' THEN 'owner' ELSE excluded.role END,"
            " name=CASE WHEN excluded.name!='' THEN excluded.name ELSE app_visitors.name END",
            (user_id, clean_text(name, 24), role, now, now),
        )
        conn.commit()
    except sqlite3.Error:
        pass

def owner_stats(conn):
    """방장 화면에만 내려 줄 사람 수. total_users = 본인 포함, member_users = 본인 외."""
    try:
        rows = conn.execute("SELECT user_id, role FROM app_visitors").fetchall()
    except sqlite3.Error:
        return {"total_users": 0, "member_users": 0}
    owner_id = meta_value(conn, "owner_user")
    members = 0
    for r in rows:
        if (r["role"] or "") == "owner" or (owner_id and r["user_id"] == owner_id):
            continue
        members += 1
    return {"total_users": len(rows), "member_users": members}

def seed_app_visitors(conn, owner_id):
    """처음 한 번: 이미 이 앱을 쓰던 사람(기획안 주인·의견 쓴 사람·이름표)을 사람 수에 채운다."""
    if meta_value(conn, "migr_app_visitors") == "1":
        return
    if not owner_id:
        return
    people = set()

    def add(uid):
        uid = clean_text(uid, 80)
        if uid and uid not in ("local-owner", "anonymous"):
            people.add(uid)

    for r in conn.execute("SELECT owner_id FROM plans").fetchall():
        add(r["owner_id"])
    for r in conn.execute("SELECT author_id FROM plan_comments").fetchall():
        add(r["author_id"])
    for r in conn.execute("SELECT user_id FROM people").fetchall():
        add(r["user_id"])
    now = now_ms()
    for uid in people:
        role = "owner" if uid == owner_id else "member"
        try:
            conn.execute(
                "INSERT INTO app_visitors(user_id,name,role,first_seen,last_seen)"
                " VALUES(?,?,?,?,?) ON CONFLICT(user_id) DO NOTHING",
                (uid, "", role, now, now),
            )
        except sqlite3.Error:
            pass
    meta_set(conn, "migr_app_visitors", "1")
    conn.commit()

@app.before_request
def _touch_app_visitor():
    """이 앱을 여는 정상 호출마다 그 사람을 사람 수에 남긴다 (익명은 빠진다)."""
    if not request.path.startswith("/api/"):
        return None
    user_id, role = get_caller()
    if not user_id or role not in ("owner", "member"):
        return None
    try:
        conn = get_db()
        try:
            record_visitor(conn, user_id, role)
        finally:
            conn.close()
    except Exception:  # noqa: BLE001  (사람 수 기록 때문에 요청을 막지 않는다)
        pass
    return None

# ---------------------------------------------------------------- plan doc
def clean_subs(raw):
    out = []
    if not isinstance(raw, list):
        return out
    for item in raw[:SUB_LIMIT]:
        if isinstance(item, str):
            title, desc, cat = clean_text(item, SUB_TITLE_MAX), "", ""
        elif isinstance(item, dict):
            title = clean_text(item.get("title"), SUB_TITLE_MAX)
            desc = clean_text(item.get("desc"), SUB_DESC_MAX)
            cat = clean_text(item.get("category"), CATEGORY_MAX)
        else:
            continue
        if not title and not desc:
            continue
        row = {"title": title, "desc": desc}
        if cat:
            row["category"] = cat
        out.append(row)
    return out

def clean_doc(raw, base=None):
    """기획안 본문(JSON)을 검사해 다듬는다. 잘못된 값이면 ValueError."""
    if not isinstance(raw, dict):
        raise ValueError("기획안 형식이 올바르지 않습니다.")
    base = base or {}
    title = clean_text(raw.get("title", base.get("title")), TITLE_MAX)
    if not title:
        raise ValueError("기획안 제목을 넣어 주세요.")
    status = clean_text(raw.get("status", base.get("status")), 10)
    if status not in STATUSES:
        status = base.get("status") if base.get("status") in STATUSES else "draft"
    desc = clean_text(raw.get("desc", base.get("desc")), DESC_MAX, strip=False)
    report = clean_text(raw.get("impl_report", base.get("impl_report")), REPORT_MAX, strip=False)
    note = clean_text(raw.get("revision_note", base.get("revision_note")), NOTE_MAX)
    subs = clean_subs(raw.get("subs") if "subs" in raw else base.get("subs"))
    cats = []
    for c in (raw.get("categories") or base.get("categories") or [])[:CATEGORY_LIMIT]:
        c = clean_text(c, CATEGORY_MAX)
        if c and c not in cats:
            cats.append(c)
    doc = {
        "title": title,
        "desc": desc,
        "status": status,
        "subs": subs,
        "impl_report": report,
        "revision_note": note,
        "categories": cats,
    }
    blob = json.dumps(doc, ensure_ascii=False)
    if len(blob.encode("utf-8")) > DOC_MAX:
        raise ValueError("기획안이 너무 큽니다. 내용을 조금 나눠 주세요.")
    return doc

def doc_of(row):
    try:
        doc = json.loads(row["doc"])
    except (TypeError, ValueError):
        doc = {}
    if not isinstance(doc, dict):
        doc = {}
    return doc

def flag_of(row, key):
    """sqlite3.Row 에서 0/1 값을 안전하게 bool 로 읽는다(칸이 없는 예전 행도 0)."""
    try:
        return bool(row[key])
    except (IndexError, KeyError, TypeError):
        return False

def plan_public(row, comment_count=None, mask_code=False):
    """공유 화면(api/load)에도 보여도 되는 기획안 모양. 사람 id·비공개 표시는 넣지 않는다.

    mask_code=True 는 보기 전용 링크(api/load)용이다 — 그 화면은 누구나 열 수 있으므로
    지정한 사람에게만 알려 주는 6자리 코드를 빈 값으로 가린다.
    """
    doc = doc_of(row)
    out = {
        "id": row["id"],
        "title": doc.get("title") or "(제목 없음)",
        "desc": doc.get("desc") or "",
        "status": doc.get("status") or "draft",
        "subs": doc.get("subs") or [],
        "impl_report": doc.get("impl_report") or "",
        "revision_note": doc.get("revision_note") or "",
        "categories": doc.get("categories") or [],
        "visibility": row["visibility"] or "private",
        "share_code": "" if mask_code else (row["share_code"] or ""),
        "link_public": flag_of(row, "link_public"),
        "owner_name": row["owner_name"] or "",
        "origin_id": row["origin_id"] or "",
        "origin_owner": row["origin_owner"] or "",
        "received": bool(row["received"]),
        "updated_at": int(row["updated_at"] or 0),
    }
    if comment_count is not None:
        out["comment_count"] = comment_count
    return out

def plan_full(row, comment_count=0, editable=False):
    out = plan_public(row, comment_count)
    out["visibility"] = row["visibility"] or "private"
    out["editable"] = bool(editable)
    out["created_at"] = int(row["created_at"] or 0)
    return out

def plan_row(conn, plan_id):
    return conn.execute("SELECT * FROM plans WHERE id = ?", (plan_id,)).fetchone()

def comment_rows(conn, plan_id):
    return conn.execute(
        "SELECT id, author_name, author_role, content, reflected, created_at "
        "FROM plan_comments WHERE plan_id = ? ORDER BY id ASC",
        (plan_id,),
    ).fetchall()

def comments_payload(conn, plan_id):
    return [
        {
            "id": int(r["id"]),
            "author_name": r["author_name"] or "",
            "author_role": r["author_role"] or "",
            "content": r["content"] or "",
            "reflected": bool(r["reflected"]),
            "created_at": int(r["created_at"] or 0),
        }
        for r in comment_rows(conn, plan_id)
    ]

def count_comments(conn, plan_id):
    row = conn.execute(
        "SELECT COUNT(*) AS c FROM plan_comments WHERE plan_id = ?", (plan_id,)
    ).fetchone()
    return int(row["c"] or 0) if row else 0

# ---------------------------------------------------------------- 권한
def is_editable(row, user_id, role):
    """이 사람이 이 기획안을 고치고 지울 수 있는가.

    받은 기획안은 아무도 못 고친다. 만든 사람(owner)은 자기 기획안과 예전 화면에서
    옮겨 온 기획안만 다룬다 — 함께 쓰는 사람(member)이 만든 기획안은 건드리지 않는다.
    """
    if bool(row["received"]):
        return False
    owner_id = row["owner_id"] or ""
    if owner_id == user_id:
        return True
    if role == "owner" and owner_id in ("", "local-owner"):
        return True
    return False

def can_save_notes(row, user_id, role):
    """받은 기획안이라도 그 '내 사본'의 수정 메모·구현 기록은 저장할 수 있는가.

    받은 기획안의 원본 본문(title·desc·subs·status·categories)은 원작자 것이라
    그대로 두고, 내 앱 사본에만 쌓이는 revision_note·impl_report 만 받는다.
    삭제와 공유 설정은 이 함수로 열리지 않는다(is_editable 이 계속 막는다).
    """
    if not bool(row["received"]):
        return False
    owner_id = row["owner_id"] or ""
    if owner_id == user_id:
        return True
    return role == "owner" and owner_id in ("", "local-owner")

def can_view(row, user_id, role):
    if role == "owner":
        return True
    if user_id and (row["owner_id"] or "") == user_id:
        return True
    if (row["visibility"] or "private") == "shared":
        # 함께 쓰는 사람에게만 보이는 공유분과, 링크에도 공개한 공유분을 나눈다.
        # (신원 없는 열람자에게 '지정한 사람만' 공유분을 내보내지 않는다)
        if role == "member":
            return True
        return int(row["link_public"] or 0) == 1
    return False

# ---------------------------------------------------------------- 공유 코드·꾸러미
def new_share_code(conn):
    for _ in range(40):
        code = "".join(CODE_CHARS[b % len(CODE_CHARS)] for b in os.urandom(CODE_LEN))
        dup = conn.execute(
            "SELECT 1 FROM plans WHERE share_code = ? LIMIT 1", (code,)
        ).fetchone()
        if not dup:
            return code
    return uuid.uuid4().hex[:CODE_LEN].upper()

def make_package(row):
    """기획안 하나를 다른 앱으로 옮길 수 있는 글 한 덩어리로 만든다.

    다른 사람의 DB 를 열어 보는 것이 아니라, 이 글을 받은 사람의 앱이 자기 DB 에
    '받은 기획안'으로 새로 넣는다. 코드는 사람이 불러 주기 좋은 이름표다.
    """
    doc = doc_of(row)
    payload = {
        "v": 1,
        "kind": "plan-studio",
        "code": row["share_code"] or "",
        "owner": row["owner_name"] or "",
        "origin_id": row["id"],
        "plan": {
            "title": doc.get("title") or "",
            "desc": doc.get("desc") or "",
            "status": doc.get("status") or "draft",
            "subs": doc.get("subs") or [],
            "impl_report": doc.get("impl_report") or "",
            "revision_note": doc.get("revision_note") or "",
            "categories": doc.get("categories") or [],
        },
        "updated_at": int(row["updated_at"] or 0),
    }
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    body = base64.urlsafe_b64encode(zlib.compress(raw, 9)).decode("ascii")
    return "%s-%s-%s" % (PACKAGE_PREFIX, payload["code"], body)

def parse_package(text):
    """공유 꾸러미(또는 그 안의 JSON)를 읽는다. 잘못된 값이면 ValueError."""
    raw = "".join(ch for ch in (text or "") if not ch.isspace())
    if not raw:
        raise ValueError("공유 꾸러미를 붙여 넣어 주세요.")
    if len(raw) > PACKAGE_MAX:
        raise ValueError("공유 꾸러미가 너무 큽니다.")
    payload = None
    if raw.startswith("{"):
        try:
            payload = json.loads(raw)
        except ValueError:
            payload = None
    else:
        parts = raw.split("-", 2)
        if len(parts) == 3 and parts[0].upper() == PACKAGE_PREFIX:
            blob = parts[2]
            blob += "=" * (-len(blob) % 4)
            try:
                payload = json.loads(zlib.decompress(base64.urlsafe_b64decode(blob)).decode("utf-8"))
            except Exception:  # noqa: BLE001
                payload = None
    if not isinstance(payload, dict) or not isinstance(payload.get("plan"), dict):
        raise ValueError("공유 꾸러미를 읽을 수 없어요. 코드와 꾸러미를 다시 확인해 주세요.")
    return payload

# ---------------------------------------------------------------- 하단 목록 값
def clean_dev_apps(raw):
    """하단 목록을 검사해 다듬는다. 잘못된 값이면 ValueError(한국어 안내)."""
    if not isinstance(raw, list):
        raise ValueError("목록 모양이 아니에요.")
    out = []
    for i, item in enumerate(raw):
        if not isinstance(item, dict):
            continue
        label = " ".join(clean_text(item.get("label"), DEV_LABEL_MAX).split())
        url = clean_text(item.get("url"), DEV_URL_MAX)
        kind = clean_text(item.get("kind"), 10) or "web"
        if kind not in DEV_KINDS:
            kind = "web"
        if not label:
            raise ValueError("%d번째 항목의 이름이 비어 있어요." % (i + 1))
        if not DEV_URL_RE.match(url):
            raise ValueError("%d번째 항목의 주소는 https:// 또는 pickle://mini-app?id=… 여야 해요." % (i + 1))
        out.append({
            "id": clean_text(item.get("id"), 60) or ("item-%d" % (i + 1)),
            "label": label, "url": url, "kind": kind, "order": i + 1,
        })
    if not out:
        raise ValueError("항목을 하나는 남겨 주세요.")
    if len(out) > DEV_APPS_MAX:
        raise ValueError("하단 목록은 %d개까지만 넣을 수 있어요." % DEV_APPS_MAX)
    return out

def dev_apps_from_meta(conn):
    raw = meta_value(conn, DEV_APPS_KEY)
    if raw:
        try:
            return clean_dev_apps(json.loads(raw))
        except (TypeError, ValueError):
            pass
    # 예전 한 줄 링크(footer_link_json)만 있던 앱이면 그 링크를 목록 맨 앞에 살려 둔다.
    legacy = meta_value(conn, FOOTER_META_KEY)
    if legacy:
        try:
            obj = json.loads(legacy)
            if isinstance(obj, dict) and obj.get("url"):
                return [{
                    "id": "legacy-footer",
                    "label": clean_text(obj.get("label"), DEV_LABEL_MAX) or "링크",
                    "url": clean_text(obj.get("url"), DEV_URL_MAX),
                    "kind": "web", "order": 1,
                }]
        except ValueError:
            pass
    return [dict(x) for x in DEFAULT_DEV_APPS if x.get("id") != OWN_APP_ID]

# ---------------------------------------------------------------- API: 읽기
@app.get("/api/load")
def load():
    """앱이 화면을 열 때 부르는 응답. 여기에는 '공유 중' 기획안만 담는다.

    보기 전용 링크로 여는 사람도 이 응답을 그대로 받으므로 '나만 보기' 기획안은
    절대 여기에 넣지 않는다. 내 기획안·의견은 페이지가 api/state 로 따로 받는다.
    """
    conn = get_db()
    try:
        # 보기 전용 링크에는 '지정한 사람에게만 공유 중'인 기획안을 절대 넣지 않는다.
        # 링크에도 공개하겠다고 따로 켠(link_public = 1) 기획안만 내려준다.
        rows = conn.execute(
            "SELECT * FROM plans WHERE visibility = 'shared' AND COALESCE(link_public, 0) = 1 "
            "ORDER BY updated_at DESC"
        ).fetchall()
        shared = [plan_public(r, count_comments(conn, r["id"]), mask_code=True) for r in rows]
        return jsonify(
            ok=True,
            app_version=APP_VERSION,
            bundle=BUNDLE_NAME,
            footer_links=dev_apps_from_meta(conn),
            dev_apps=[dict(x) for x in DEV_APPS],
            owner_name=meta_value(conn, "owner_name"),
            shared=shared,
            shared_count=len(shared),
        )
    finally:
        conn.close()

@app.get("/api/state")
def state():
    """이 사람이 볼 수 있는 기획안 + 의견. 만든 사람은 전부, 초대받은 사람은 공유분과 자기 것만."""
    user_id, role = get_caller()
    now = now_ms()
    conn = get_db()
    try:
        name = person_name(conn, user_id, role)
        if role == "owner":
            meta_set(conn, "owner_user", user_id)
            if name:
                meta_set(conn, "owner_name", name)
            # 주인 없이 저장된 예전 기획안은 만든 사람 것으로 귀속한다 (자료 손실 0).
            # 이렇게 해 두면 다음부터는 역할이 아니라 user_id 하나로 만든 사람을 가린다.
            conn.execute(
                "UPDATE plans SET owner_id = ? WHERE COALESCE(owner_id,'') IN ('', 'local-owner')",
                (user_id,),
            )
            conn.commit()
            try:
                seed_app_visitors(conn, user_id)
            except sqlite3.Error:
                pass
        if user_id and role in ("owner", "member"):
            record_visitor(conn, user_id, role, name)

        rows = conn.execute("SELECT * FROM plans ORDER BY updated_at DESC").fetchall()
        plans = []
        comments = {}
        for r in rows:
            if not can_view(r, user_id, role):
                continue
            editable = is_editable(r, user_id, role)
            cnt = count_comments(conn, r["id"])
            plans.append(plan_full(r, cnt, editable))
            if (r["visibility"] or "private") == "shared" or bool(r["received"]):
                comments[r["id"]] = comments_payload(conn, r["id"])

        return jsonify(
            ok=True,
            role=role,
            is_owner=(role == "owner"),
            my_user_id=user_id,
            my_name=name,
            owner_name=meta_value(conn, "owner_name"),
            plans=plans,
            comments=comments,
            footer_links=dev_apps_from_meta(conn),
            dev_apps=[dict(x) for x in DEV_APPS],
            shared_count=sum(1 for r in rows if (r["visibility"] or "") == "shared"),
            app_version=APP_VERSION,
            # 사람 수는 방장에게만 나간다 (다른 응답에는 이 열쇠 자체가 없다)
            **({"owner_stats": owner_stats(conn)} if role == "owner" else {}),
            now=now,
        )
    finally:
        conn.close()

# ---------------------------------------------------------------- API: 기획안
@app.post("/api/plans")
def plans_write():
    """만들기·저장·지우기·공개 범위. 내 기획안만 고칠 수 있다."""
    user_id, role = get_caller()
    body = request.get_json(silent=True) or {}
    action = clean_text(body.get("action"), 20) or "save"
    now = now_ms()
    conn = get_db()
    try:
        if action == "myname":
            name = clean_name(body.get("name"))
            conn.execute(
                "INSERT INTO people (user_id, name, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(user_id) DO UPDATE SET name = excluded.name, updated_at = excluded.updated_at",
                (user_id, name, now),
            )
            if role == "owner" and name:
                meta_set(conn, "owner_name", name)
            conn.commit()
            return jsonify(ok=True, my_name=name)

        if action == "create":
            raw = body.get("plan") if isinstance(body.get("plan"), dict) else {}
            doc = clean_doc(raw)
            plan_id = clean_text(raw.get("id"), 60)
            if not plan_id or plan_row(conn, plan_id) is not None:
                plan_id = "%d-%s" % (now, uuid.uuid4().hex[:4])
            name = person_name(conn, user_id, role)
            conn.execute(
                "INSERT INTO plans (id, doc, visibility, share_code, owner_id, owner_name, "
                "received, origin_id, origin_owner, created_at, updated_at) "
                "VALUES (?, ?, 'private', '', ?, ?, 0, '', '', ?, ?)",
                (plan_id, json.dumps(doc, ensure_ascii=False), user_id, name, now, now),
            )
            conn.commit()
            row = plan_row(conn, plan_id)
            return jsonify(ok=True, created_id=plan_id, plan=plan_full(row, 0, True))

        if action == "sync_local":
            # 예전 화면이 localStorage 에 쌓아 둔 기획안을 서버로 옮긴다 (없는 id 만 넣는다).
            if role != "owner":
                return jsonify(ok=False, message="기존 기획안 옮기기는 만든 사람만 할 수 있어요."), 403
            items = body.get("plans")
            if not isinstance(items, list):
                return jsonify(ok=False, message="옮길 기획안 목록이 없어요."), 400
            imported = 0
            skipped = 0
            for raw in items[:200]:
                if not isinstance(raw, dict):
                    continue
                plan_id = clean_text(raw.get("id"), 60)
                if not plan_id:
                    continue
                if plan_row(conn, plan_id) is not None:
                    skipped += 1
                    continue
                try:
                    doc = clean_doc(raw)
                except ValueError:
                    skipped += 1
                    continue
                try:
                    updated = int(raw.get("updated_at") or now)
                except (TypeError, ValueError):
                    updated = now
                conn.execute(
                    "INSERT INTO plans (id, doc, visibility, share_code, owner_id, owner_name, "
                    "received, origin_id, origin_owner, created_at, updated_at) "
                    "VALUES (?, ?, 'private', '', ?, ?, 0, '', '', ?, ?)",
                    (plan_id, json.dumps(doc, ensure_ascii=False), user_id,
                     person_name(conn, user_id, role), updated, updated),
                )
                imported += 1
            conn.commit()
            return jsonify(ok=True, imported=imported, skipped=skipped,
                           plans=_state_plans(conn, user_id, role))

        plan_id = clean_text(body.get("id"), 60)
        row = plan_row(conn, plan_id) if plan_id else None
        if row is None:
            return jsonify(ok=False, message="기획안을 찾지 못했어요."), 404

        if action == "save" and can_save_notes(row, user_id, role):
            # 받은 기획안: 원작자의 본문은 그대로 두고, 내 사본의 메모·검토 기록만 저장한다.
            raw = body.get("plan") if isinstance(body.get("plan"), dict) else {}
            base = doc_of(row)
            merged = dict(base)
            if "revision_note" in raw:
                merged["revision_note"] = raw.get("revision_note")
            if "impl_report" in raw:
                merged["impl_report"] = raw.get("impl_report")
            doc = clean_doc(merged, base)
            conn.execute(
                "UPDATE plans SET doc = ?, updated_at = ? WHERE id = ?",
                (json.dumps(doc, ensure_ascii=False), now, plan_id),
            )
            conn.commit()
            new_row = plan_row(conn, plan_id)
            return jsonify(ok=True, plan=plan_full(new_row, count_comments(conn, plan_id), False))

        if not is_editable(row, user_id, role):
            return jsonify(ok=False, message="이 기획안은 고칠 수 없어요. (받은 기획안이거나 남의 기획안)"), 403

        if action == "save":
            raw = body.get("plan") if isinstance(body.get("plan"), dict) else {}
            doc = clean_doc(raw, doc_of(row))
            conn.execute(
                "UPDATE plans SET doc = ?, updated_at = ? WHERE id = ?",
                (json.dumps(doc, ensure_ascii=False), now, plan_id),
            )
            conn.commit()
            new_row = plan_row(conn, plan_id)
            return jsonify(ok=True, plan=plan_full(new_row, count_comments(conn, plan_id), True))

        if action == "delete":
            conn.execute("DELETE FROM plan_comments WHERE plan_id = ?", (plan_id,))
            conn.execute("DELETE FROM plans WHERE id = ?", (plan_id,))
            conn.commit()
            return jsonify(ok=True, deleted_id=plan_id)

        if action == "visibility":
            want = clean_text(body.get("visibility"), 10)
            if want not in VISIBILITIES:
                return jsonify(ok=False, message="공개 범위 값이 올바르지 않아요."), 400
            code = row["share_code"] or ""
            if want == "shared" and not code:
                code = new_share_code(conn)
            link_public = 1 if flag_of(row, "link_public") else 0
            if want == "private":
                code = ""  # 코드를 끄면 예전 코드로는 아무것도 받을 수 없다
                link_public = 0  # 나만 보기로 돌리면 보기 전용 링크 공개도 함께 꺼진다
            conn.execute(
                "UPDATE plans SET visibility = ?, share_code = ?, link_public = ?, updated_at = ? "
                "WHERE id = ?",
                (want, code, link_public, now, plan_id),
            )
            if role == "owner":
                meta_set(conn, "owner_name", person_name(conn, user_id, role))
            conn.commit()
            new_row = plan_row(conn, plan_id)
            return jsonify(ok=True, share_code=code, link_public=bool(link_public),
                           plan=plan_full(new_row, count_comments(conn, plan_id), True))

        if action == "link_public":
            # 보기 전용 링크에도 공개할지. 지정한 사람에게 공유 중일 때만 켤 수 있다.
            want = bool(body.get("link_public"))
            if want and (row["visibility"] or "private") != "shared":
                return jsonify(ok=False,
                               message="지정한 사람에게 공유 중일 때만 보기 전용 링크에 공개할 수 있어요."), 400
            conn.execute(
                "UPDATE plans SET link_public = ?, updated_at = ? WHERE id = ?",
                (1 if want else 0, now, plan_id),
            )
            conn.commit()
            new_row = plan_row(conn, plan_id)
            return jsonify(ok=True, link_public=want,
                           plan=plan_full(new_row, count_comments(conn, plan_id), True))

        return jsonify(ok=False, message="모르는 요청이에요."), 400
    finally:
        conn.close()

def _state_plans(conn, user_id, role):
    rows = conn.execute("SELECT * FROM plans ORDER BY updated_at DESC").fetchall()
    out = []
    for r in rows:
        if not can_view(r, user_id, role):
            continue
        out.append(plan_full(r, count_comments(conn, r["id"]), is_editable(r, user_id, role)))
    return out

@app.post("/api/plans/<plan_id>/share-code")
def share_code(plan_id):
    """공유 코드를 발급한다(이미 있으면 그대로). 코드를 내면 그 기획안은 공유 중이 된다."""
    user_id, role = get_caller()
    now = now_ms()
    conn = get_db()
    try:
        row = plan_row(conn, plan_id)
        if row is None:
            return jsonify(ok=False, message="기획안을 찾지 못했어요."), 404
        if not is_editable(row, user_id, role):
            return jsonify(ok=False, message="공유 코드는 이 기획안의 주인만 만들 수 있어요."), 403
        code = row["share_code"] or ""
        if code and (row["visibility"] or "") == "shared":
            # 이미 공유 중이면 코드·수정 시각을 그대로 두고 꾸러미만 다시 담아 준다
            # 꾸러미 안에 기획안 전체가 들어 있으므로 plan 을 또 담지 않는다(응답 2배 방지)
            return jsonify(
                ok=True,
                share_code=code,
                visibility="shared",
                package=make_package(row),
            )
        if not code:
            code = new_share_code(conn)
        conn.execute(
            "UPDATE plans SET visibility = 'shared', share_code = ?, updated_at = ? WHERE id = ?",
            (code, now, plan_id),
        )
        if role == "owner":
            meta_set(conn, "owner_name", person_name(conn, user_id, role))
        conn.commit()
        row = plan_row(conn, plan_id)
        return jsonify(
            ok=True,
            share_code=code,
            visibility="shared",
            package=make_package(row),
        )
    finally:
        conn.close()

@app.post("/api/plans/<plan_id>/comments")
def add_comment(plan_id):
    """공유 중인 기획안에 의견을 남긴다. 나만 보기 기획안에는 남길 수 없다."""
    user_id, role = get_caller()
    body = request.get_json(silent=True) or {}
    content = clean_text(body.get("content"), COMMENT_MAX)
    if not content:
        return jsonify(ok=False, message="의견을 적어 주세요."), 400
    now = now_ms()
    conn = get_db()
    try:
        row = plan_row(conn, plan_id)
        if row is None:
            return jsonify(ok=False, message="기획안을 찾지 못했어요."), 404
        if not can_view(row, user_id, role):
            return jsonify(ok=False, message="이 기획안에 의견을 남길 수 없어요."), 403
        if (row["visibility"] or "private") != "shared" and not bool(row["received"]):
            return jsonify(ok=False, message="공유 중인 기획안에만 의견을 남길 수 있어요."), 403
        raw_name = clean_name(body.get("name"))
        if raw_name:
            conn.execute(
                "INSERT INTO people (user_id, name, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(user_id) DO UPDATE SET name = excluded.name, updated_at = excluded.updated_at",
                (user_id, raw_name, now),
            )
        author = raw_name or person_name(conn, user_id, role) or ("만든 사람" if role == "owner" else "함께 보는 사람")
        conn.execute(
            "INSERT INTO plan_comments (plan_id, author_id, author_name, author_role, content, reflected, created_at) "
            "VALUES (?, ?, ?, ?, ?, 0, ?)",
            (plan_id, user_id, author[:NAME_MAX], role, content, now),
        )
        conn.commit()
        return jsonify(ok=True, comments=comments_payload(conn, plan_id),
                       my_name=author)
    finally:
        conn.close()

@app.post("/api/plans/<plan_id>/reflect")
def reflect_comment(plan_id):
    """만든 사람이 의견을 '반영함'으로 표시하거나, 수정 메모에 그대로 붙여 넣는다."""
    user_id, role = get_caller()
    body = request.get_json(silent=True) or {}
    try:
        comment_id = int(body.get("comment_id"))
    except (TypeError, ValueError):
        return jsonify(ok=False, message="의견 번호가 없어요."), 400
    want = body.get("reflect", True)
    copy_to_note = bool(body.get("copy_to_note"))
    now = now_ms()
    conn = get_db()
    try:
        row = plan_row(conn, plan_id)
        if row is None:
            return jsonify(ok=False, message="기획안을 찾지 못했어요."), 404
        if not is_editable(row, user_id, role):
            return jsonify(ok=False, message="의견 반영 표시는 만든 사람만 할 수 있어요."), 403
        c = conn.execute(
            "SELECT id, author_name, content FROM plan_comments WHERE id = ? AND plan_id = ?",
            (comment_id, plan_id),
        ).fetchone()
        if c is None:
            return jsonify(ok=False, message="의견을 찾지 못했어요."), 404
        conn.execute(
            "UPDATE plan_comments SET reflected = ? WHERE id = ?",
            (1 if want else 0, comment_id),
        )
        doc = None
        if copy_to_note:
            doc = doc_of(row)
            stamp = time.strftime("%Y-%m-%d", time.localtime(now / 1000))
            line = "[의견 · %s · %s] %s" % (c["author_name"] or "함께 보는 사람", stamp, c["content"])
            note = (doc.get("revision_note") or "").strip()
            note = (note + "\n" + line).strip() if note else line
            doc["revision_note"] = note[:NOTE_MAX]
            conn.execute(
                "UPDATE plans SET doc = ?, updated_at = ? WHERE id = ?",
                (json.dumps(doc, ensure_ascii=False), now, plan_id),
            )
        conn.commit()
        new_row = plan_row(conn, plan_id)
        return jsonify(ok=True, comments=comments_payload(conn, plan_id),
                       plan=plan_full(new_row, count_comments(conn, plan_id), True))
    finally:
        conn.close()

@app.post("/api/plans/import")
def import_plan():
    """공유 코드 + 꾸러미를 받아 내 앱에 '받은 기획안'으로 넣는다.

    받은 기획안은 읽기만 되고, 여기에 남긴 의견은 내 앱에 쌓인다. 남의 DB 를 건드리지 않는다.
    """
    user_id, role = get_caller()
    body = request.get_json(silent=True) or {}
    try:
        payload = parse_package(body.get("package"))
    except ValueError as exc:
        return jsonify(ok=False, message=str(exc)), 400
    want_code = re.sub(r"[^A-Z0-9]", "", (clean_text(body.get("code"), 20) or "").upper())
    code = re.sub(r"[^A-Z0-9]", "", (payload.get("code") or "").upper())
    if want_code and code and want_code != code:
        return jsonify(ok=False, message="코드와 꾸러미가 서로 맞지 않아요."), 400
    code = code or want_code
    if not code:
        return jsonify(ok=False, message="공유 코드를 확인해 주세요."), 400
    try:
        doc = clean_doc(payload.get("plan"))
    except ValueError as exc:
        return jsonify(ok=False, message=str(exc)), 400
    origin_id = clean_text(payload.get("origin_id"), 60) or ("shared-" + code)
    owner_name = clean_name(payload.get("owner"))
    now = now_ms()
    conn = get_db()
    try:
        existing = conn.execute(
            "SELECT * FROM plans WHERE received = 1 AND share_code = ? AND origin_id = ? LIMIT 1",
            (code, origin_id),
        ).fetchone()
        if existing is not None:
            conn.execute(
                "UPDATE plans SET doc = ?, owner_name = ?, origin_owner = ?, updated_at = ? WHERE id = ?",
                (json.dumps(doc, ensure_ascii=False), owner_name, owner_name, now, existing["id"]),
            )
            conn.commit()
            row = plan_row(conn, existing["id"])
            return jsonify(ok=True, received_id=existing["id"], refreshed=True,
                           plan=plan_full(row, count_comments(conn, row["id"]), False),
                           plans=_state_plans(conn, user_id, role))
        plan_id = "rx-%s-%s" % (code.lower(), uuid.uuid4().hex[:4])
        conn.execute(
            "INSERT INTO plans (id, doc, visibility, share_code, owner_id, owner_name, "
            "received, origin_id, origin_owner, created_at, updated_at) "
            "VALUES (?, ?, 'shared', ?, '', ?, 1, ?, ?, ?, ?)",
            (plan_id, json.dumps(doc, ensure_ascii=False), code, owner_name,
             origin_id, owner_name, now, now),
        )
        conn.commit()
        row = plan_row(conn, plan_id)
        return jsonify(ok=True, received_id=plan_id, refreshed=False,
                       plan=plan_full(row, 0, False),
                       plans=_state_plans(conn, user_id, role))
    finally:
        conn.close()

# ---------------------------------------------------------------- API: 하단 목록
@app.post("/api/footer-links")
def footer_links_save():
    """맨 아래 고정 목록을 바꾼다. 만든 사람만 저장할 수 있다."""
    _user_id, role = get_caller()
    if role != "owner":
        return jsonify(ok=False, message="하단 목록은 만든 사람만 바꿀 수 있어요."), 403
    body = request.get_json(silent=True) or {}
    conn = get_db()
    try:
        if body.get("reset"):
            conn.execute("DELETE FROM app_meta WHERE k = ?", (DEV_APPS_KEY,))
            conn.commit()
            return jsonify(ok=True, footer_links=dev_apps_from_meta(conn))
        try:
            apps = clean_dev_apps(body.get("links"))
        except ValueError as exc:
            return jsonify(ok=False, message=str(exc)), 400
        meta_set(conn, DEV_APPS_KEY, json.dumps(apps, ensure_ascii=False))
        conn.commit()
        return jsonify(ok=True, footer_links=dev_apps_from_meta(conn))
    finally:
        conn.close()

# ---------------------------------------------------------------- 자체 빌드(.zip)
# 이 미니앱의 페이지·서버 코드·공용 목록 모듈을 zip 한 개로 담아 준다. 받은 사람이
# 자기 피클 채팅에 올리면 같은 기획안 정리소를 자기 계정에 다시 만든다.
#
# 이 플랫폼은 백엔드 실행 폴더에 .py 만 넣고 페이지(index.html)는 넣지 않는다. 그래서
#   ① 실행 폴더에 원본이 있으면 그것을 담고(내 컴퓨터·시험 환경),
#   ② 없으면 bundle_source.py 에 담아 둔 사본(base64(zlib))으로 담는다.
BUNDLE_NAME = "plan-studio.zip"
BUNDLE_PAGE = "index.html"
# bundle_source.py 도 상자에 넣는다. 그래야 이 .zip 으로 새로 만든 사본도 자기 설치 파일을
# 다시 만들어 다른 사람에게 내려 줄 수 있다(사본의 실행 폴더에는 페이지가 없다).
BUNDLE_FILES = (BUNDLE_PAGE, "app.py", "dev_app_list.py", "bundle_source.py")
BUNDLE_DIRS = ()
BUNDLE_SKIP_DIRS = ("__pycache__", "tests", "test", "_data")
BUNDLE_SKIP_EXT = (
    ".db", ".db-wal", ".db-shm", ".sqlite", ".sqlite3", ".pyc", ".pyo", ".zip",
)

try:  # 배포본에 담아 둔 페이지 사본 (없으면 실행 폴더의 원본만 쓴다)
    import bundle_source
except Exception:  # noqa: BLE001
    bundle_source = None

def bundle_allowed(rel_path):
    for part in rel_path.replace("\\", "/").split("/"):
        if not part or part.startswith("."):
            return False
        if part in BUNDLE_SKIP_DIRS:
            return False
    return not rel_path.lower().endswith(BUNDLE_SKIP_EXT)

def bundle_files_from_disk(root):
    out = []
    for name in BUNDLE_FILES:
        path = Path(root) / name
        if path.is_file() and bundle_allowed(name):
            out.append((name, str(path)))
    return out

def bundle_bytes_from_source():
    out = {}
    if bundle_source is None:
        return out
    for name, entry in getattr(bundle_source, "FILES", {}).items():
        if not bundle_allowed(name):
            continue
        try:
            out[name] = zlib.decompress(base64.b64decode(entry["z"]))
        except Exception:  # noqa: BLE001
            continue
    return out

# 상자 안 페이지·서버 코드의 기본값을 지금 설정값으로 바꿔, 이 .zip 으로 새로 만든 사본도
# 첫 화면부터 같은 하단 목록을 보여 주게 한다. 바꿀 자리는 두 곳뿐이다.
#   app.py    : DEFAULT_DEV_APPS = [...]  # @dev-apps
#   index.html: var DEV_APPS_DEFAULT = [...];  // @dev-apps
APP_DEV_APPS_MARK = "# @dev-apps"
PAGE_DEV_APPS_MARK = "// @dev-apps"

def bake_dev_apps_file(name, data, apps):
    if name == BUNDLE_PAGE:
        line = ("  var DEV_APPS_DEFAULT = %s;  %s"
                % (json.dumps(apps, ensure_ascii=False), PAGE_DEV_APPS_MARK)).encode("utf-8")
        out, hits = re.subn(
            rb"(?m)^[ \t]*var DEV_APPS_DEFAULT = .*?;  // @dev-apps\s*$", lambda m: line, data
        )
        return out if hits else data
    if name == "app.py":
        line = ("DEFAULT_DEV_APPS = %s  %s"
                % (json.dumps(apps, ensure_ascii=False), APP_DEV_APPS_MARK)).encode("utf-8")
        out, hits = re.subn(
            rb"(?m)^DEFAULT_DEV_APPS = .*?  # @dev-apps\s*$", lambda m: line, data
        )
        return out if hits else data
    return data

def bundle_zip_info(name):
    """같은 원본이면 같은 바이트가 나오도록 시각을 고정한다."""
    info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_DEFLATED
    return info

@app.get("/api/bundle")
def bundle():
    """설치 파일(.zip) — 페이지·서버 코드·공용 목록 모듈을 그대로 담는다."""
    root = Path(__file__).resolve().parent
    conn = get_db()
    try:
        apps = dev_apps_from_meta(conn)
    finally:
        conn.close()
    buf = io.BytesIO()
    written = []
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for name, path in bundle_files_from_disk(root):
            with open(path, "rb") as fh:
                data = fh.read()
            zf.writestr(bundle_zip_info(name), bake_dev_apps_file(name, data, apps),
                        compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
            written.append(name)
        for name, data in sorted(bundle_bytes_from_source().items()):
            if name in written:
                continue
            zf.writestr(bundle_zip_info(name), bake_dev_apps_file(name, data, apps),
                        compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
            written.append(name)
    if BUNDLE_PAGE not in written or "app.py" not in written:
        return jsonify(ok=False, message="설치 파일로 담을 원본을 찾지 못했어요."), 500
    return Response(
        buf.getvalue(),
        mimetype="application/zip",
        headers={
            "Content-Disposition": "attachment; filename=%s" % BUNDLE_NAME,
            "Cache-Control": "no-store",
        },
    )

if __name__ == "__main__":
    app.run(debug=True)
