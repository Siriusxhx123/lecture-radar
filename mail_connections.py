"""Saved IMAP connections and per-mailbox synchronization state."""

import secrets
import time
from datetime import date, timedelta
from uuid import uuid4

from lecture_services import MAIL_IMPORT_LIMIT, ServiceError
from lecture_sources import now


AUTO_INTERVAL = 15 * 60
CONNECTIONS_FILE = "mail_connections.json"
PUBLIC_FIELDS = ("id", "provider", "address", "automatic", "last_sync", "added", "error", "next_sync_at")


def next_check(timestamp):
    return (int(timestamp) // AUTO_INTERVAL + 1) * AUTO_INTERVAL


class MailConnections:
    def __init__(self, storage):
        self.storage = storage

    def read(self):
        return self.storage.read(CONNECTIONS_FILE, [])

    def save(self, rows):
        due = min((row["next_sync_at"] for row in rows if row["automatic"]), default=0)
        self.storage.write(CONNECTIONS_FILE, rows, mail_due=due)

    def public(self):
        return [{field: row.get(field) for field in PUBLIC_FIELDS} for row in self.read()]

    @staticmethod
    def find(rows, mailbox_id):
        row = next((row for row in rows if row["id"] == mailbox_id), None)
        if row is None:
            raise ServiceError("这个邮箱连接已移除。", 404)
        return row

    def remember(self, provider, address, code, added):
        rows = self.read()
        row = next((row for row in rows if row["provider"] == provider
                    and row["address"].casefold() == address.casefold()), None)
        if row is None:
            row = {"id": uuid4().hex, "provider": provider, "automatic": False, "next_sync_at": 0}
            rows.append(row)
        row.update(address=address, code=code, last_sync=now(), added=added, error=None)
        row.pop("lease", None)
        row.pop("busy_until", None)
        if row["automatic"]:
            row["next_sync_at"] = next_check(time.time())
        self.save(rows)

    def set_automatic(self, mailbox_id, enabled):
        rows = self.read()
        row = self.find(rows, mailbox_id)
        if row["automatic"] != enabled:
            row.update(automatic=enabled, next_sync_at=next_check(time.time()) if enabled else 0)
            self.save(rows)

    def disconnect(self, mailbox_id):
        rows = self.read()
        row = self.find(rows, mailbox_id)
        rows.remove(row)
        self.save(rows)

    def sync(self, mailbox_id, receive, date_range=None, *, automatic=False):
        rows = self.read()
        row = self.find(rows, mailbox_id)
        current = time.time()
        if automatic and (not row["automatic"] or row["next_sync_at"] > current):
            return None
        if row.get("busy_until", 0) > current:
            if automatic:
                return None
            raise ServiceError("正在同步这个邮箱，请稍候。", 409)
        lease = secrets.token_hex(12)
        row.update(lease=lease, busy_until=int(current) + 180)
        if row["automatic"]:
            row["next_sync_at"] = next_check(current)
        self.save(rows)

        today = date.fromisoformat(now()[:10])
        if automatic and row.get("last_auto_sync"):
            start = max(today - timedelta(days=14), date.fromisoformat(row["last_auto_sync"][:10]))
            date_range = (start, today)
        try:
            result = receive(row, date_range)
        except ServiceError as error:
            self.finish(mailbox_id, lease, error=error)
            raise
        self.finish(mailbox_id, lease, result=result, automatic=automatic)
        return result

    def finish(self, mailbox_id, lease, *, result=None, error=None, automatic=False):
        # The mailbox may have been disconnected or reconnected during IMAP.
        for _ in range(2):
            rows = self.read()
            row = next((row for row in rows if row["id"] == mailbox_id and row.get("lease") == lease), None)
            if row is None:
                return
            row.pop("lease")
            row.pop("busy_until", None)
            if error:
                row["error"] = str(error)
                if error.status == 400:
                    row.update(automatic=False, next_sync_at=0)
            else:
                row.update(last_sync=now(), added=result["added"], error=None)
                if automatic and result["matched"] < MAIL_IMPORT_LIMIT:
                    row["last_auto_sync"] = row["last_sync"]
            try:
                self.save(rows)
                return
            except ServiceError as conflict:
                if conflict.status != 409:
                    raise
        raise ServiceError("邮箱同步状态正在被其他页面更新，请刷新后查看。", 409)
