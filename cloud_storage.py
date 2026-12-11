"""Isolated visitor and account workspaces backed by encrypted Redis values."""

import base64
import hashlib
import json
import os
import secrets
from datetime import timedelta

import requests
from cryptography.fernet import Fernet, InvalidToken
from flask import Flask, g, has_request_context, request, session

from lecture_services import ServiceError


MAIL_DUE_INDEX = "radar:mail:due:v1"


class BrowserStorage:
    def __init__(self, url, token, secret):
        self.url, self.token = url, token
        self.crypto = Fernet(base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest())) if secret else None

    @property
    def configured(self):
        return bool(self.url.startswith("https://") and self.token and self.crypto)

    def execute(self, command):
        if not self.configured:
            raise ServiceError("在线工作区尚未配置存储。请联系部署者。", 503)
        try:
            result = requests.post(self.url, json=command, headers={"Authorization": f"Bearer {self.token}"}, timeout=(4, 9))
            result.raise_for_status()
            value = result.json()
            if "error" not in value:
                return value["result"]
        except (requests.RequestException, KeyError, TypeError, ValueError):
            pass
        raise ServiceError("在线存储暂时不可用，请重试。", 503)

    def key(self, path):
        return f"radar:{self.workspace()}:{path}"

    def workspace(self):
        return g.get("mail_worker_workspace") or session["workspace"]

    def encode(self, content):
        return self.crypto.encrypt(json.dumps(content, ensure_ascii=False).encode()).decode()

    def decode(self, value):
        try:
            return json.loads(self.crypto.decrypt(value.encode()))
        except (InvalidToken, ValueError, TypeError) as error:
            raise ServiceError("工作区数据无法解密，请联系部署者。", 503) from error

    def read(self, path, default):
        if not self.url or not self.token or not self.crypto:
            return default
        raw = self.execute(["GET", self.key(path)])
        g.storage_versions[path] = raw
        if raw is None:
            return default
        return self.decode(raw)

    def write(self, path, content, *, mail_due=None):
        if not self.crypto:
            raise ServiceError("在线工作区尚未配置存储。请联系部署者。", 503)
        value = self.encode(content)
        expected = g.storage_versions.get(path) or ""
        script = ("if (redis.call('GET',KEYS[1]) or '') ~= ARGV[1] then return 0 end "
                  "redis.call('SET',KEYS[1],ARGV[2]); "
                  "if ARGV[3] ~= '0' then redis.call('EXPIRE',KEYS[1],ARGV[3]) end; ")
        keys = [self.key(path)]
        persistent = session.get("account") or g.get("mail_worker_workspace")
        args = [expected, value, "0" if persistent else str(90 * 86400)]
        if mail_due is not None:
            keys.append(MAIL_DUE_INDEX)
            args.extend((str(mail_due), self.workspace()))
            script += ("if ARGV[4] == '0' then redis.call('ZREM',KEYS[2],ARGV[5]) "
                       "else redis.call('ZADD',KEYS[2],ARGV[4],ARGV[5]) end; ")
        command = ["EVAL", script + "return 1", str(len(keys)), *keys, *args]
        if self.execute(command) != 1:
            raise ServiceError("工作区刚被另一个页面更新，请刷新后重试。", 409)
        g.storage_versions[path] = value

    def consume(self, scope, maximum, seconds=86400, message="今日体验额度已用完，请明天再试。"):
        key = f"radar:quota:{scope}"
        result = self.execute(["EVAL",
            "local n=redis.call('INCR',KEYS[1]); if n==1 then redis.call('EXPIRE',KEYS[1],ARGV[1]) end; return n",
            "1", key, str(seconds)])
        if result > maximum:
            raise ServiceError(message, 429)


def create_storage(app: Flask, runtime):
    hosted = os.getenv("VERCEL") == "1" or os.getenv("RADAR_HOSTED") == "1"
    if not hosted:
        return None
    secret = os.getenv("RADAR_SESSION_SECRET", "")
    storage = BrowserStorage(os.getenv("UPSTASH_REDIS_REST_URL") or os.getenv("KV_REST_API_URL", ""),
                             os.getenv("UPSTASH_REDIS_REST_TOKEN") or os.getenv("KV_REST_API_TOKEN", ""),
                             secret if len(secret) >= 32 else "")
    # A random fallback can serve the public catalog, but enables no persistent workspaces.
    app.config.update(SECRET_KEY=secret if len(secret) >= 32 else secrets.token_hex(32),
                      SESSION_COOKIE_SECURE=os.getenv("RADAR_INSECURE_TEST_COOKIE") != "1",
                      SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                      PERMANENT_SESSION_LIFETIME=timedelta(days=90), SESSION_REFRESH_EACH_REQUEST=False)
    app.extensions["radar_storage"] = storage
    app.extensions["radar_runtime"] = runtime.resolve()
    return storage


def start_browser_workspace():
    if not session.get("workspace"):
        session["workspace"] = secrets.token_urlsafe(24)
        session.permanent = True
    g.storage_versions = {}


def cloud_path(path):
    if has_request_context():
        from flask import current_app
        storage = current_app.extensions.get("radar_storage")
        if storage:
            root = current_app.extensions["radar_runtime"]
            resolved = path.resolve()
            if resolved.is_relative_to(root):
                return storage, resolved.relative_to(root).as_posix()
    return None
