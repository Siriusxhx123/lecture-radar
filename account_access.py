"""Password accounts for hosted Lecture Radar workspaces."""

import hashlib
import os
import re
import secrets
from hmac import compare_digest

from flask import g, request, session
from werkzeug.security import check_password_hash, generate_password_hash

from lecture_services import ServiceError


USERNAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{2,31}", re.ASCII)
SESSION_SECONDS = 30 * 86400
# Verify an unknown username with the same password algorithm as a real one.
DUMMY_HASH = generate_password_hash(secrets.token_urlsafe(32))

# Keep the account, session and visitor transfer in one transaction. The
# indexes protect against a simultaneous update adding a poster to the inbox
# or to a public notice while registration is preparing the transfer.
REGISTER = """
if redis.call('EXISTS', KEYS[1]) == 1 then return 0 end
for i=1,2 do
  if redis.sha1hex(redis.call('GET', KEYS[i+2]) or '') ~= ARGV[i+3] then return -1 end
end
redis.call('SET', KEYS[1], ARGV[1])
redis.call('SET', KEYS[2], ARGV[2], 'EX', ARGV[3])
for i=5,#KEYS,2 do
  if redis.call('EXISTS',KEYS[i]) == 1 then
    redis.call('RENAME',KEYS[i],KEYS[i+1])
    redis.call('PERSIST',KEYS[i+1])
  end
end
return 1
"""


def csrf_token():
    if "account_csrf" not in session:
        session["account_csrf"] = secrets.token_urlsafe(32)
    return session["account_csrf"]


def check_csrf():
    expected = session.get("account_csrf")
    supplied = request.form.get("csrf_token", "")
    if not expected or not compare_digest(expected.encode(), supplied.encode()):
        raise ServiceError("页面已失效，请刷新后重试。", 403)


def session_key(token):
    return f"radar:login:{token}"


def clear_login():
    guest = session.get("guest_workspace")
    session.clear()
    if guest:
        session["workspace"] = guest
        session.permanent = True


def verify_session(storage):
    token = session.get("login_token")
    if session.get("account") and (
        not token or storage.execute(["GET", session_key(token)]) != session.get("workspace")
    ):
        clear_login()


def sign_in(username, workspace, token, *, keep_guest):
    guest = session.get("workspace") if keep_guest else None
    session.clear()
    session.update(account=username, workspace=workspace, login_token=token)
    if guest:
        session["guest_workspace"] = guest
    session.permanent = True


def sign_out(storage):
    token = session.get("login_token")
    if token:
        storage.execute(["DEL", session_key(token)])
    clear_login()


def account_fields(registering):
    shown = request.form.get("username", "").strip()
    password = request.form.get("password", "")
    if not USERNAME.fullmatch(shown):
        raise ServiceError("用户名需要 3–32 个字符，以字母或数字开头，可包含 . _ -。", 400)
    if not (10 if registering else 1) <= len(password) <= 128:
        raise ServiceError("密码需要 10–128 个字符。" if registering else "请输入有效密码。", 400)
    if registering and not compare_digest(password.encode(), request.form.get("confirm_password", "").encode()):
        raise ServiceError("两次输入的密码不一致。", 400)
    return shown.lower(), password


def limit_auth(storage, registering):
    # Use a proxy-supplied address on Vercel and cap attempts across addresses.
    action = "register" if registering else "login"
    address = request.headers.get("X-Vercel-Forwarded-For") if os.getenv("VERCEL") == "1" else None
    address = address or request.remote_addr or "unknown"
    identity = hashlib.sha256(address.encode()).hexdigest()
    message = "尝试次数较多，请稍后重试。"
    storage.consume(f"auth:{action}:ip:{identity}", 16 if registering else 30, 900, message)
    storage.consume(f"auth:{action}:all", 140 if registering else 300, 900, message)


def authenticate(storage, username, password):
    value = storage.execute(["GET", f"radar:account:{username}"])
    account = storage.decode(value) if value else None
    if not check_password_hash(account["password"] if account else DUMMY_HASH, password) or not account:
        raise ServiceError("用户名或密码不正确。", 401)
    token = secrets.token_urlsafe(32)
    storage.execute(["SET", session_key(token), account["workspace"], "EX", str(SESSION_SECONDS)])
    sign_in(username, account["workspace"], token, keep_guest=True)


def register(storage, username, password, data_files):
    workspace = secrets.token_urlsafe(24)
    token = secrets.token_urlsafe(32)
    mail = storage.read("mail.json", [])
    push = storage.read("push_text.json", {})
    paths = set(data_files)
    for folder, records in (("mail_images", mail), ("push_images", push.values())):
        for record in records:
            if isinstance(record, dict):
                paths.update(f"{folder}/{image['id']}.{image['kind']}" for image in record.get("images", []))
    keys = [f"radar:account:{username}", session_key(token),
            storage.key("mail.json"), storage.key("push_text.json")]
    for path in sorted(paths):
        keys.extend((storage.key(path), f"radar:{workspace}:{path}"))
    encrypted = storage.encode({"workspace": workspace, "password": generate_password_hash(password)})
    indexes = (g.storage_versions.get(path) or "" for path in ("mail.json", "push_text.json"))
    versions = [hashlib.sha1(value.encode()).hexdigest() for value in indexes]
    result = storage.execute(["EVAL", REGISTER, str(len(keys)), *keys,
                              encrypted, workspace, str(SESSION_SECONDS), *versions])
    if result == 0:
        raise ServiceError("该用户名已被注册，请换一个或直接登录。", 409)
    if result != 1:
        raise ServiceError("访客资料正在更新，请稍后再试。", 409)
    sign_in(username, workspace, token, keep_guest=False)
