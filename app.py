"""Sentiment analysis demo with local password accounts and persistent per-user history."""

import hmac
import os
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from functools import wraps
from pathlib import Path
from threading import Lock
from unicodedata import normalize

from flask import Flask, jsonify, redirect, render_template, request, session, url_for
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.security import check_password_hash, generate_password_hash

ROOT = Path(__file__).resolve().parent
DB = Path(os.getenv("SENTIMENT_DB_PATH", str(ROOT / "history.db")))
MODEL_NAME = os.getenv("SENTIMENT_MODEL", "cointegrated/rubert-tiny-sentiment-balanced")
KEY_FILE = ROOT / ".flask_secret"
USERNAME_RE = re.compile(r"^[a-zA-Z0-9_.-]{3,30}$")
PERSON_NAME_RE = re.compile(r"^[^\W\d_]+(?:[ '\-’][^\W\d_]+)*$", re.UNICODE)
PAGE_SIZE = 20
HISTORY_TONES = {
    "positive": "Положительная",
    "neutral": "Нейтральная",
    "negative": "Отрицательная",
}


def get_secret_key():
    """Persist the Flask signing key across server restarts."""
    override = os.getenv("FLASK_SECRET_KEY")
    if override:
        return override
    if KEY_FILE.exists():
        return KEY_FILE.read_text(encoding="utf-8").strip()
    # If two processes start simultaneously, the last writer could win; this
    # application is intended as a single-process local development server.
    key = secrets.token_hex(32)
    KEY_FILE.write_text(key, encoding="utf-8")
    try:
        KEY_FILE.chmod(0o600)
    except OSError:
        pass
    return key


app = Flask(__name__)
app.config.update(
    SECRET_KEY=get_secret_key(),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    # For local http://127.0.0.1:5000 this must be False.
    SESSION_COOKIE_SECURE=os.getenv("SENTIMENT_HTTPS", "0") == "1",
    PERMANENT_SESSION_LIFETIME=timedelta(days=7),
    MAX_CONTENT_LENGTH=64 * 1024,
)
_pipeline = None
_model_checked = False
_model_lock = Lock()
# A modest in-process guard for a local demonstration. Production needs a
# centralized, persistent limiter and HTTPS.
_login_failures = {}


@contextmanager
def db():
    connection = sqlite3.connect(DB, timeout=20)
    try:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
    finally:
        connection.close()


def init_db():
    DB.parent.mkdir(parents=True, exist_ok=True)
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        c.execute("""CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL UNIQUE COLLATE NOCASE,
            password_hash TEXT NOT NULL,
            created_at TEXT NOT NULL,
            first_name TEXT,
            last_name TEXT,
            birth_year INTEGER
        )""")
        # Upgrade the existing accounts table without touching passwords or history.
        user_columns = {r["name"] for r in c.execute("PRAGMA table_info(users)")}
        for name, kind in (("first_name", "TEXT"), ("last_name", "TEXT"), ("birth_year", "INTEGER")):
            if name not in user_columns:
                c.execute(f"ALTER TABLE users ADD COLUMN {name} {kind}")
        # Keep the original table and data: existing history.db remains intact.
        c.execute("""CREATE TABLE IF NOT EXISTS analyses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sid TEXT NOT NULL,
            text TEXT NOT NULL,
            sentiment TEXT NOT NULL,
            confidence REAL NOT NULL,
            method TEXT NOT NULL,
            created TEXT NOT NULL,
            user_id INTEGER,
            created_ts INTEGER
        )""")
        columns = {r["name"] for r in c.execute("PRAGMA table_info(analyses)")}
        if "user_id" not in columns:
            c.execute("ALTER TABLE analyses ADD COLUMN user_id INTEGER")
        if "created_ts" not in columns:
            c.execute("ALTER TABLE analyses ADD COLUMN created_ts INTEGER")
        c.execute("CREATE INDEX IF NOT EXISTS idx_analyses_user_date ON analyses(user_id, created_ts DESC, id DESC)")
        # Existing rows were stored with local timestamps. Keep them in place
        # until the owner explicitly migrates them using import_legacy_history.py.
        rows = c.execute("SELECT id, created FROM analyses WHERE created_ts IS NULL").fetchall()
        for row in rows:
            try:
                timestamp = int(datetime.strptime(row["created"], "%d.%m.%Y %H:%M").timestamp())
            except ValueError:
                continue
            c.execute("UPDATE analyses SET created_ts=? WHERE id=?", (timestamp, row["id"]))


def csrf_token():
    if not session.get("csrf_token"):
        session["csrf_token"] = secrets.token_urlsafe(32)
    return session["csrf_token"]


@app.before_request
def check_csrf():
    if request.path.startswith("/api/") and request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        expected = session.get("csrf_token")
        supplied = request.headers.get("X-CSRF-Token", "")
        if not expected or not hmac.compare_digest(expected.encode(), supplied.encode()):
            return jsonify(error="Сессия изменилась. Обновите страницу и повторите действие."), 403


@app.errorhandler(RequestEntityTooLarge)
def request_too_large(error):
    if request.path.startswith("/api/"):
        return jsonify(error="Запрос слишком большой."), 413
    return error


@app.after_request
def prevent_sensitive_caching(response):
    if request.path in ("/", "/login") or request.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


def current_user():
    user_id = session.get("user_id")
    if not isinstance(user_id, int):
        return None
    with db() as c:
        return c.execute(
            "SELECT id, username, first_name, last_name, birth_year FROM users WHERE id=?", (user_id,)
        ).fetchone()


def validate_profile(data):
    """Validate account profile fields shared by registration and profile editing."""
    first_name = data.get("first_name")
    last_name = data.get("last_name")
    year = data.get("birth_year")
    if not isinstance(first_name, str) or not 2 <= len(first_name.strip()) <= 60 \
            or not PERSON_NAME_RE.fullmatch(first_name.strip()):
        return None, "Укажите имя (2–60 букв; допустимы пробелы и дефисы)."
    if not isinstance(last_name, str) or not 2 <= len(last_name.strip()) <= 60 \
            or not PERSON_NAME_RE.fullmatch(last_name.strip()):
        return None, "Укажите фамилию (2–60 букв; допустимы пробелы и дефисы)."
    if isinstance(year, bool) or not isinstance(year, (str, int)) or not re.fullmatch(r"\d{4}", str(year)):
        return None, "Введите год рождения четырьмя цифрами."
    birth_year = int(year)
    if not 1900 <= birth_year <= datetime.now().year:
        return None, f"Год рождения должен быть от 1900 до {datetime.now().year}."
    return (first_name.strip(), last_name.strip(), birth_year), None


def require_login(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        user = current_user()
        if user is None:
            if request.path.startswith("/api/"):
                return jsonify(error="Войдите в учётную запись.", login_required=True), 401
            return redirect(url_for("login_page"))
        return func(user, *args, **kwargs)

    return wrapper


def reset_session(user_id):
    session.clear()
    session.permanent = True
    session["user_id"] = user_id
    csrf_token()


@app.get("/login")
def login_page():
    if current_user() is not None:
        return redirect(url_for("index"))
    mode = "register" if request.args.get("mode") == "register" else "login"
    return render_template("auth.html", csrf_token=csrf_token(), mode=mode,
                           current_year=datetime.now().year)


@app.get("/")
@require_login
def index(user):
    names = [name for name in (user["first_name"], user["last_name"]) if name]
    display_name = " ".join(names) or user["username"]
    initials = ("".join(name[0] for name in names) or user["username"][0]).upper()
    return render_template("index.html", username=user["username"], user=user,
                           display_name=display_name, current_year=datetime.now().year,
                           initials=initials, history_tones=HISTORY_TONES,
                           csrf_token=csrf_token())


@app.post("/api/auth/register")
def register():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(error="Некорректный запрос."), 400
    username = data.get("username", "")
    password = data.get("password", "")
    confirm = data.get("confirm", "")
    if not isinstance(username, str) or not USERNAME_RE.fullmatch(username):
        return jsonify(error="Логин: 3–30 символов, латинские буквы, цифры, точка, дефис или подчёркивание."), 400
    if not isinstance(password, str) or not 8 <= len(password) <= 128:
        return jsonify(error="Пароль должен содержать от 8 до 128 символов."), 400
    if password != confirm:
        return jsonify(error="Пароли не совпадают."), 400
    profile, error = validate_profile(data)
    if error:
        return jsonify(error=error), 400
    username = username.lower()
    password_hash = generate_password_hash(password)
    try:
        with db() as c:
            result = c.execute(
                """INSERT INTO users(username, password_hash, created_at, first_name, last_name, birth_year)
                   VALUES(?,?,?,?,?,?)""",
                (username, password_hash, datetime.now().astimezone().isoformat(timespec="seconds"), *profile),
            )
            user_id = result.lastrowid
    except sqlite3.IntegrityError:
        return jsonify(error="Такой логин уже занят. Выберите другой."), 409
    reset_session(user_id)
    return jsonify(ok=True, username=username), 201


@app.post("/api/auth/login")
def login():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(error="Некорректный запрос."), 400
    username = data.get("username", "")
    password = data.get("password", "")
    if not isinstance(username, str) or not isinstance(password, str):
        return jsonify(error="Неверный логин или пароль."), 401
    username = username.strip().lower()
    if len(username) > 30 or len(password) > 128:
        return jsonify(error="Неверный логин или пароль."), 401
    identifier = (request.remote_addr or "unknown", username)
    now = time.monotonic()
    recent = [x for x in _login_failures.get(identifier, []) if now - x < 600]
    if len(recent) >= 5:
        return jsonify(error="Слишком много попыток входа. Повторите через 10 минут."), 429
    with db() as c:
        user = c.execute("SELECT id, username, password_hash FROM users WHERE username=?", (username,)).fetchone()
    if user is None or not check_password_hash(user["password_hash"], password):
        recent.append(now)
        _login_failures[identifier] = recent
        return jsonify(error="Неверный логин или пароль."), 401
    _login_failures.pop(identifier, None)
    reset_session(user["id"])
    return jsonify(ok=True, username=user["username"])


@app.get("/api/profile")
@require_login
def get_profile(user):
    return jsonify(username=user["username"], first_name=user["first_name"] or "",
                   last_name=user["last_name"] or "", birth_year=user["birth_year"])


@app.patch("/api/profile")
@require_login
def update_profile(user):
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(error="Некорректный запрос."), 400
    profile, error = validate_profile(data)
    if error:
        return jsonify(error=error), 400
    with db() as c:
        c.execute("UPDATE users SET first_name=?, last_name=?, birth_year=? WHERE id=?",
                  (*profile, user["id"]))
    return jsonify(ok=True, first_name=profile[0], last_name=profile[1], birth_year=profile[2])


@app.post("/api/auth/logout")
@require_login
def logout(user):
    session.clear()
    return jsonify(ok=True)


def model():
    global _pipeline, _model_checked
    if _model_checked:
        return _pipeline
    with _model_lock:
        if _model_checked:
            return _pipeline
        try:
            from transformers import pipeline
            _pipeline = pipeline("sentiment-analysis", model=MODEL_NAME, tokenizer=MODEL_NAME, device=-1)
        except Exception as exc:
            app.logger.warning("ML model unavailable: %s", exc)
            _pipeline = None
        _model_checked = True
    return _pipeline


POS = frozenset("""
    хорошо хороший хорошая хорошее отлично отличный отличная прекрасный прекрасная люблю нравится
    доволен довольна счастлив рад рада классно супер замечательно спасибо благодарю красиво великолепно
    приятно лучший лучшая рекомендую удобно качественный качественная понравился понравилась
""".split())
NEG = frozenset("""
    плохо плохой плохая ужасно ужасный ненавижу разочарован разочарована кошмар отвратительно ошибка
    проблема проблемы сломалось неудобно медленно дорого обман ужас худший худшая бесполезно злой злая провал неудачно
""".split())


def fallback(text):
    score = 0
    previous = ""
    for token in re.findall(r"\w+|[^\w\s]", text.lower().replace("ё", "е")):
        polarity = int(token in POS) - int(token in NEG)
        score += -polarity if previous == "не" else polarity
        previous = token
    method = "Резервный словарный анализ"
    if not score:
        return "Нейтральная", .55, method
    sentiment = "Положительная" if score > 0 else "Отрицательная"
    return sentiment, min(.60 + .08 * abs(score), .92), method


def analyze(text):
    m = model()
    if m:
        try:
            result = m(text, truncation=True, max_length=512)[0]
            label = str(result.get("label", "")).upper()
            if "POS" in label or label in ("LABEL_2", "2"):
                sentiment = "Положительная"
            elif "NEG" in label or label in ("LABEL_0", "0"):
                sentiment = "Отрицательная"
            else:
                sentiment = "Нейтральная"
            return sentiment, float(result.get("score", 0)), "Модель " + MODEL_NAME
        except Exception as exc:
            app.logger.warning("ML inference failed: %s", exc)
    return fallback(text)


@app.post("/api/analyze")
@require_login
def api_analyze(user):
    data = request.get_json(silent=True)
    text = data.get("text", "") if isinstance(data, dict) else None
    if not isinstance(text, str):
        return jsonify(error="Введите текст строкой."), 400
    text = text.strip()
    if not text:
        return jsonify(error="Введите текст для анализа."), 400
    if len(text) > 4000:
        return jsonify(error="Максимальная длина текста — 4000 символов."), 400
    sentiment, confidence, method = analyze(text)
    now = datetime.now().astimezone()
    created = now.strftime("%d.%m.%Y %H:%M")
    with db() as c:
        cur = c.execute("""INSERT INTO analyses(sid,text,sentiment,confidence,method,created,user_id,created_ts)
                           VALUES(?,?,?,?,?,?,?,?)""", (
            f"account:{user['id']}", text, sentiment, confidence, method, created,
            user["id"], int(now.timestamp()),
        ))
        aid = cur.lastrowid
    return jsonify(id=aid, text=text, sentiment=sentiment,
                   confidence=round(confidence * 100, 1), method=method, created=created)


def search_key(text):
    return normalize("NFC", text).casefold()


@app.get("/api/history")
@require_login
def history(user):
    days = request.args.get("days", "all")
    if days not in {"all", "7", "14", "30"}:
        return jsonify(error="Неизвестный период."), 400
    tone = request.args.get("sentiment", "all")
    if tone != "all" and tone not in HISTORY_TONES:
        return jsonify(error="Неизвестная тональность."), 400
    query = request.args.get("q", "").strip()
    if len(query) > 4000:
        return jsonify(error="Максимальная длина поискового запроса — 4000 символов."), 400
    try:
        page = int(request.args.get("page", "1"))
    except ValueError:
        return jsonify(error="Неверный номер страницы."), 400
    if not 1 <= page <= 1_000_000:
        return jsonify(error="Неверный номер страницы."), 400
    params = [user["id"]]
    where = "user_id=?"
    if days != "all":
        where += " AND created_ts>=?"
        params.append(int(time.time()) - int(days) * 86400)
    if tone != "all":
        where += " AND sentiment=?"
        params.append(HISTORY_TONES[tone])
    if query:
        where += " AND instr(search_key(text), ?) > 0"
        params.append(search_key(query))
    with db() as c:
        if query:
            c.create_function("search_key", 1, search_key, deterministic=True)
        c.execute("BEGIN")
        total = c.execute(f"SELECT COUNT(*) FROM analyses WHERE {where}", params).fetchone()[0]
        rows = c.execute(
            f"SELECT id, text, sentiment, confidence, method, created FROM analyses WHERE {where} "
            "ORDER BY created_ts DESC, id DESC LIMIT ? OFFSET ?",
            [*params, PAGE_SIZE, (page - 1) * PAGE_SIZE],
        ).fetchall()
    items = [dict(id=r["id"], text=r["text"], sentiment=r["sentiment"],
                  confidence=round(r["confidence"] * 100, 1), method=r["method"],
                  created=r["created"]) for r in rows]
    return jsonify(items=items, total=total, page=page, page_size=PAGE_SIZE,
                   pages=max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE))


@app.delete("/api/history")
@require_login
def clear_history(user):
    with db() as c:
        c.execute("DELETE FROM analyses WHERE user_id=?", (user["id"],))
    return jsonify(ok=True)


@app.get("/api/status")
@require_login
def status(user):
    if request.args.get("load") == "0":
        if not _model_checked:
            return jsonify(mode="pending", model=MODEL_NAME)
        return jsonify(mode="model" if _pipeline is not None else "fallback", model=MODEL_NAME)
    return jsonify(mode="model" if model() is not None else "fallback", model=MODEL_NAME)


# WSGI/Flask CLI launch should also create or upgrade the database.
init_db()

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)
