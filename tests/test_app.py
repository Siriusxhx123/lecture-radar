import io
import hashlib
import json
from email.message import EmailMessage
from pathlib import Path
from unittest.mock import Mock

import pytest
from bs4 import BeautifulSoup

import app as site
import lecture_services as services
from academic_web_sources import CUHK, SIGS, SZU, academic_poster, notice_time, parse_event_detail, parse_listing, read_wechat_article
from academic_web_sources import SZU_LIHU, merge_szu_public_notices, parse_lihu_listing, professional_sessions
from lecture_discovery import SOURCES
from lecture_sources import official_asset, paper_score, parse_detail, timestamp, title_terms

ROOT = Path(__file__).resolve().parents[1]
MAIL_SUBJECT = "学术讲座：Robust enhanced index tracking portfolio selection under distributional uncertainty"


def eml(subject=MAIL_SUBJECT, *, message_id="test-lecture", poster=None):
    sample = EmailMessage()
    sample["Subject"] = subject
    sample["From"] = "test@example.com"
    sample["Message-ID"] = f"<{message_id}@example.com>"
    sample.set_content("时间：2026-11-13 16:00\n地点：商学院558")
    if poster:
        sample.add_attachment(poster, maintype="image", subtype="png", filename="poster.png")
    return sample.as_bytes()


@pytest.fixture
def client(tmp_path, monkeypatch):
    for key in ("DEEPSEEK_API_KEY", "LECTURE_MODEL", "LECTURE_MODEL_ENDPOINT",
                "LECTURE_MODEL_VISION", "LECTURE_QQ_ADDRESS", "LECTURE_QQ_IMAP_CODE",
                "LECTURE_SUSTECH_ADDRESS", "LECTURE_SUSTECH_IMAP_CODE"):
        monkeypatch.delenv(key, raising=False)
    data = (ROOT / "data" / "business_lectures.json").read_bytes()
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "business_lectures.json").write_bytes(data)
    return site.create_app(tmp_path).test_client()


def test_official_snapshot(client):
    assert client.get("/").status_code == 200
    lectures = client.get("/api/lectures").json["events"]
    ids = {event["id"] for event in lectures}
    assert len(ids) == len(lectures) >= 30
    sample = next(event for event in lectures if event["id"] == "business-246")
    assert sample["starts_at"] == "2026-11-13T16:00+08:00"
    assert sample["published_on"] == "2026-11-12"
    assert sample["poster_urls"] and sample["detail_fetched"]


def test_topic_study_plan_preserves_edits_and_progress(client):
    lecture_id = "business-246"
    topic = client.post("/api/topics", json={"name": "指数跟踪", "lecture_id": lecture_id}).json["topic"]
    other = client.post("/api/topics", json={"name": "稳健决策", "lecture_id": lecture_id}).json["topic"]
    paper = {"title": "Robust portfolio selection", "url": "https://doi.org/10.1000/example",
             "lecture_id": lecture_id, "note": "核对不确定集的设定"}
    url = f"/api/topics/{topic['id']}"
    for _ in range(2):
        response = client.post(url, json={"operation": "materials.add", "paper": paper})
        assert len(response.json["topic"]["papers"]) == 1
    first = client.post(f"{url}/generate", json={"mode": "local"}).json["topic"]
    lecture = first["nodes"][0]
    paper_node = next(node for node in first["nodes"] if node["title"] == paper["title"])
    assert paper_node["parent"] == lecture["id"]
    task = first["tasks"][0]
    assert client.post(url, json={"operation": "node.edit", "id": lecture["id"], "title": "问题设定",
                                  "parent": paper_node["id"]}).status_code == 400
    client.post(url, json={"operation": "node.edit", "id": lecture["id"], "title": "问题设定", "note": "我的笔记"})
    client.post(url, json={"operation": "task.status", "id": task["id"], "status": "done"})
    repeated = client.post(f"{url}/generate", json={"mode": "local"}).json
    assert repeated["added"] == {"nodes": 0, "tasks": 0}
    assert repeated["topic"]["nodes"][0]["title"] == "问题设定"
    assert repeated["topic"]["tasks"][0]["status"] == "done"
    client.post(url, json={"operation": "lecture.remove", "id": lecture_id})
    stored = {row["id"]: row for row in client.get("/api/topics").json["topics"]}
    assert stored[topic["id"]]["papers"][0]["lecture_id"] == ""
    assert stored[other["id"]]["lectures"][0]["id"] == lecture_id


def test_topic_ai_plan_validates_citations_and_reuses_generation(client, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test")
    generation = Mock(return_value=({
        "questions": [{"key": "q1", "title": "跟踪误差如何衡量", "related": ["m1", "unknown"],
                       "evidence": [{"ref": "L1", "reason": "报告以指数跟踪为应用。"}]}],
        "methods": [{"key": "m1", "title": "不确定性建模", "study_step": "写出一个两资产示例",
                     "evidence": [{"ref": "L1", "reason": "报告介绍跟踪问题。"},
                                  {"ref": "P1", "reason": "论文提供不确定集设定。"},
                                  {"ref": "P5", "reason": "虚构出处。"}]}],
        "gaps": [{"key": "g1", "title": "未知出处", "evidence": [{"ref": "P7", "reason": "未知引用。"}]}],
    }, {"total_tokens": 128}))
    monkeypatch.setattr("topic_workspace.request_model_json", generation)
    topic = client.post("/api/topics", json={"name": "稳健优化", "lecture_id": "business-246"}).json["topic"]
    url = f"/api/topics/{topic['id']}"
    paper = client.post(url, json={"operation": "materials.add", "paper": {
        "title": "Robust Portfolio Selection", "abstract": "Uses an ambiguity set.",
    }}).json["topic"]["papers"][0]
    result = client.post(f"{url}/generate", json={"mode": "ai"}).json
    assert result["usage"]["total_tokens"] == 128
    branches = result["topic"]["nodes"]
    method, question = branches[3], branches[1]
    assert method["parent"] == branches[2]["id"]
    assert question["related"] == [method["id"]]
    assert method["refs"] == ["lecture:business-246", f"paper:{paper['id']}"]
    assert method["evidence"][f"paper:{paper['id']}"]["basis"] == "论文摘要"
    assert not result["topic"]["tasks"]
    assert len(branches) == 4
    task = client.post(url, json={"operation": "task.from_node", "id": method["id"]}).json["topic"]["tasks"][0]
    assert task["refs"] == method["refs"] and task["note"] == "写出一个两资产示例"
    client.post(url, json={"operation": "task.status", "id": task["id"], "status": "done"})
    repeated = client.post(url, json={"operation": "task.from_node", "id": method["id"]}).json["topic"]["tasks"]
    assert len(repeated) == 1 and repeated[0]["status"] == "done"
    assert client.post(f"{url}/generate", json={"mode": "ai"}).json["reused"]
    generation.assert_called_once()


def test_study_order_respects_prerequisites_and_retains_progress(client, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test")
    generation = Mock(return_value=({
        "sequence": [{"ref": "N3", "reason": "应用"}, {"ref": "N2", "reason": "建模"}, {"ref": "N1", "reason": "基础"}],
        "edges": [{"before": "N1", "after": "N2", "reason": "建模需要概念"},
                  {"before": "N2", "after": "N3", "reason": "应用需要模型"},
                  {"before": "N1", "after": "N3", "reason": "传递前置"},
                  {"before": "N3", "after": "N1", "reason": "有环"},
                  {"before": "N1", "after": "N1", "reason": "自环"},
                  {"before": "N8", "after": "N3", "reason": "未知节点"}],
    }, {"total_tokens": 200}))
    monkeypatch.setattr("topic_workspace.request_model_json", generation)
    topic = client.post("/api/topics", json={"name": "学习顺序"}).json["topic"]
    url = f"/api/topics/{topic['id']}"
    for title in ("贝叶斯更新", "队列模型", "充电队列应用"):
        topic = client.post(url, json={"operation": "node.add", "title": title}).json["topic"]
    first, second, third = [node["id"] for node in topic["nodes"]]
    task = client.post(url, json={"operation": "task.add", "title": "练习基础", "node_id": first}).json["topic"]["tasks"][0]
    ordered = client.post(f"{url}/study-order").json["topic"]["study_order"]
    assert [s["node_id"] for s in ordered["steps"]] == [first, second, third]
    assert [s["requires"] for s in ordered["steps"]] == [
        [], [{"node_id": first, "reason": "建模需要概念"}], [{"node_id": second, "reason": "应用需要模型"}],
    ]
    response = client.post(url, json={"operation": "task.status", "id": task["id"], "status": "done"})
    assert response.json["topic"]["study_order"]["stale"] is False
    assert client.post(f"{url}/study-order").json["reused"]
    response = client.post(url, json={"operation": "node.edit", "id": first, "title": "贝叶斯后验更新"})
    assert response.json["topic"]["study_order"]["stale"] is True
    generation.assert_called_once()


def test_release_workspace_comparison_and_personal_account(client, monkeypatch):
    ids = ["business-246", "business-245"]
    row = client.post("/api/profile/preference", json={"operation": "choose", "ids": ids, "preferred": ids[1]})
    assert row.json["preferences"][0]["id"] == ids[1]
    saved = client.put("/api/profile", json={"direction": "指数追踪", "terms": "优化"}).json
    assert saved["preferences"] == row.json["preferences"]
    assert client.post("/api/profile/preference", json={"operation": "remove", "group": sorted(ids)}).json["preferences"] == []
    compare = Mock(return_value={"summary": "建议", "choices": []})
    monkeypatch.setattr(site, "compare_conclusion", compare)
    assert client.post("/api/comparison/conclusion", json={"ids": ids}).json["summary"] == "建议"
    assert len(client.post("/api/lectures/rank", json={"ids": ids}).json["ids"]) == 2

    created = client.post("/api/topics", json={"name": "会删除的课题"}).json["topic"]
    second = client.post("/api/topics", json={"name": "第二个课题"}).json["topic"]
    monkeypatch.setattr(site, "ask_model", Mock(return_value={
        "summary": "共同方向", "themes": [{"title": "信息设计", "ids": ["T1", "T2", "invented"]}]
    }))
    overview = client.post("/api/topics/overview").json
    assert overview["themes"][0]["ids"] == [created["id"], second["id"]]
    assert client.post(f"/api/topics/{created['id']}", json={"operation": "delete"}).json["deleted"] == created["id"]
    assert client.post(f"/api/topics/{second['id']}", json={"operation": "delete"}).json["deleted"] == second["id"]
    assert not client.get("/api/topics").json["topics"]
    qq = Mock(return_value=[])
    monkeypatch.setattr(site, "sync_qq", qq)
    assert client.post("/api/mail/connect", json={
        "provider": "qq", "address": "123@qq.com", "code": "fake-test-code", "verify_only": True
    }).json["connected"]
    qq.assert_called_once_with("123@qq.com", "fake-test-code", check_only=True)


def test_hosted_session_state_isolated(tmp_path, monkeypatch):
    from cloud_storage import BrowserStorage
    monkeypatch.setenv("RADAR_HOSTED", "1")
    monkeypatch.setenv("RADAR_SESSION_SECRET", "sandbox" * 9)
    monkeypatch.setenv("KV_REST_API_URL", "https://example.invalid")
    monkeypatch.setenv("KV_REST_API_TOKEN", "fake")
    records = {}

    def fake_redis(_, command):
        if command[0] == "GET":
            return records.get(command[1])
        _, _, _, key, before, value, _ = command
        if records.get(key, "") != before:
            return 0
        records[key] = value
        return 1

    monkeypatch.setattr(BrowserStorage, "execute", fake_redis)
    application = site.create_app(tmp_path)
    first = application.test_client()
    second = application.test_client()
    host = "https://radar.example"
    landing = first.get("/", base_url=host)
    assert landing.status_code == 302 and landing.location == "/account"
    assert b'id="account-name"' in first.get("/account", base_url=host).data
    assert first.get("/?guest=1", base_url=host).status_code == 200
    assert second.get("/?guest=1", base_url=host).status_code == 200
    assert first.post("/api/topics", base_url=host, headers={"Origin": "https://another.example"},
                      json={"name": "不允许"}).status_code == 403
    assert first.post("/api/topics", base_url=host, headers={"Origin": host}, json={"name": "隔离课题"}).status_code == 201
    assert first.get("/api/topics", base_url=host).json["topics"][0]["name"] == "隔离课题"
    assert not second.get("/api/topics", base_url=host).json["topics"]
    assert all("隔离课题" not in value for value in records.values())


def test_hosted_ai_request_skips_the_usage_quota(tmp_path, monkeypatch):
    from cloud_storage import BrowserStorage

    monkeypatch.setenv("RADAR_HOSTED", "1")
    monkeypatch.setenv("RADAR_SESSION_SECRET", "sandbox" * 9)
    monkeypatch.setenv("UPSTASH_REDIS_REST_URL", "https://example.invalid")
    monkeypatch.setenv("UPSTASH_REDIS_REST_TOKEN", "fake")
    quota = Mock(side_effect=site.ServiceError("体验额度已用完。", 429))
    monkeypatch.setattr(BrowserStorage, "consume", quota)
    monkeypatch.setattr(site, "ask_model", Mock(return_value={"question": "排队信息如何影响选择？"}))

    hosted = site.create_app(tmp_path).test_client()
    host = "https://radar.example"
    response = hosted.post("/api/topics/suggest-question", base_url=host, headers={"Origin": host},
                           json={"name": "排队与信息设计"})

    assert response.status_code == 200
    assert response.json["question"] == "排队信息如何影响选择？"
    quota.assert_not_called()


def test_account_migrates_guest_and_syncs_across_browsers(tmp_path, monkeypatch):
    from account_access import REGISTER
    from cloud_storage import BrowserStorage

    monkeypatch.setenv("RADAR_HOSTED", "1")
    monkeypatch.setenv("RADAR_SESSION_SECRET", "sandbox" * 9)
    monkeypatch.setenv("UPSTASH_REDIS_REST_URL", "https://example.invalid")
    monkeypatch.setenv("UPSTASH_REDIS_REST_TOKEN", "fake")
    records = {}
    expirations = {}

    def fake_redis(_, command):
        operation, *arguments = command
        if operation == "GET":
            return records.get(arguments[0])
        if operation == "SET":
            key, value, _, seconds = arguments
            records[key] = value
            expirations[key] = int(seconds)
            return "OK"
        if operation == "DEL":
            return int(records.pop(arguments[0], None) is not None)
        script, count, *items = arguments
        keys, values = items[:int(count)], items[int(count):]
        if script == REGISTER:
            account_key, session_key, *indexes = keys[:4]
            encrypted, workspace, seconds, *versions = values
            if account_key in records:
                return 0
            if [hashlib.sha1(records.get(key, "").encode()).hexdigest() for key in indexes] != versions:
                return -1
            records[account_key], records[session_key] = encrypted, workspace
            expirations[session_key] = int(seconds)
            for before, after in zip(keys[4::2], keys[5::2]):
                if before in records:
                    records[after] = records.pop(before)
                    expirations.pop(before, None)
            return 1
        key, = keys
        if "INCR" in script:
            records[key] = records.get(key, 0) + 1
            return records[key]
        before, value, seconds = values
        if records.get(key, "") != before:
            return 0
        records[key] = value
        if int(seconds):
            expirations[key] = int(seconds)
        else:
            expirations.pop(key, None)
        return 1

    monkeypatch.setattr(BrowserStorage, "execute", fake_redis)
    application = site.create_app(tmp_path)
    host = "https://radar.example"
    first, second, visitor = (application.test_client() for _ in range(3))
    password = "correct-test-password"

    def submit_form(client, path, data):
        form = BeautifulSoup(client.get(path, base_url=host).text, "html.parser")
        token = form.select_one('input[name="csrf_token"]')["value"]
        return client.post(path, base_url=host, data={**data, "csrf_token": token})

    assert first.post("/api/topics", base_url=host, headers={"Origin": host},
                      json={"name": "访客课题"}).status_code == 201
    invalid = first.post("/account?mode=register", base_url=host,
                         data={"username": "researcher", "password": password, "confirm_password": password})
    assert invalid.status_code == 403
    assert submit_form(first, "/account?mode=register", {
        "username": "Researcher", "password": password, "confirm_password": password,
    }).status_code == 303
    assert submit_form(visitor, "/account?mode=register", {
        "username": "researcher", "password": password, "confirm_password": password,
    }).status_code == 409
    assert submit_form(second, "/account", {"username": "researcher", "password": "wrong"}).status_code == 401
    assert submit_form(second, "/account", {"username": "RESEARCHER", "password": password}).status_code == 303
    assert b'data-guide="pending"' in first.get("/", base_url=host).data
    assert first.post("/api/guide", base_url=host, headers={"Origin": host}).json == {"seen": True}
    assert b'data-guide="manual"' in second.get("/", base_url=host).data
    assert visitor.post("/api/guide", base_url=host, headers={"Origin": host}).status_code == 401
    assert second.get("/api/topics", base_url=host).json["topics"][0]["name"] == "访客课题"
    assert first.post("/api/topics", base_url=host, headers={"Origin": host},
                      json={"name": "新建课题"}).status_code == 201
    assert len(second.get("/api/topics", base_url=host).json["topics"]) == 2
    assert not visitor.get("/api/topics", base_url=host).json["topics"]

    old_session = first.get_cookie("session", domain="radar.example").value
    form = BeautifulSoup(first.get("/", base_url=host).text, "html.parser")
    token = form.select_one('input[name="csrf_token"]')["value"]
    assert first.post("/account/logout", base_url=host, data={"csrf_token": token}).status_code == 303
    first.set_cookie("session", old_session, domain="radar.example")
    assert not first.get("/api/topics", base_url=host).json["topics"]
    assert len(second.get("/api/topics", base_url=host).json["topics"]) == 2
    assert password not in records["radar:account:researcher"]
    assert all(not key.endswith(":research_topics.json") for key in expirations)


def test_topic_example_can_be_loaded_once_and_keeps_its_links(client):
    created = client.post("/api/topics/example", json={})
    assert created.status_code == 201
    topic = created.json["topic"]
    assert topic["example"] and topic["lectures"][0]["id"] == "business-241"
    assert topic["papers"][0]["url"] == "https://doi.org/10.1257/aer.101.6.2590"
    nodes = {node["id"]: node for node in topic["nodes"]}
    assert {task["status"] for task in topic["tasks"]} == {"done", "todo"}
    assert all(nodes[task["node_id"]]["refs"] for task in topic["tasks"])
    reused = client.post("/api/topics/example", json={})
    assert reused.status_code == 200 and reused.json["topic"] == topic
    assert len(client.get("/api/topics").json["topics"]) == 1


def test_saved_mailboxes_are_private_and_sync_from_the_signed_scheduler(tmp_path, monkeypatch):
    import base64
    import time

    import jwt
    from PIL import Image

    from cloud_storage import BrowserStorage, MAIL_DUE_INDEX
    from mail_connections import CONNECTIONS_FILE

    key = "test-signing-key" * 3
    for name, value in {
        "RADAR_HOSTED": "1", "RADAR_SESSION_SECRET": "sandbox" * 9,
        "UPSTASH_REDIS_REST_URL": "https://example.invalid", "UPSTASH_REDIS_REST_TOKEN": "fake",
        "QSTASH_CURRENT_SIGNING_KEY": key, "QSTASH_NEXT_SIGNING_KEY": key,
    }.items():
        monkeypatch.setenv(name, value)
    records = {"radar:login:owner-device": "owned", "radar:login:other-device": "isolated"}
    due = {}

    def fake_redis(_, command):
        if command[0] == "GET":
            return records.get(command[1])
        if command[0] == "ZRANGEBYSCORE":
            assert command[1] == MAIL_DUE_INDEX
            return [workspace for workspace, score in due.items() if score <= int(command[3])]
        _, script, count, *items = command
        keys, args = items[:int(count)], items[int(count):]
        name = keys[0]
        if "INCR" in script:
            records[name] = records.get(name, 0) + 1
            return records[name]
        if records.get(name, "") != args[0]:
            return 0
        records[name] = args[1]
        if len(keys) == 2:
            score, workspace = int(args[3]), args[4]
            if score:
                due[workspace] = score
            else:
                due.pop(workspace, None)
        return 1

    monkeypatch.setattr(BrowserStorage, "execute", fake_redis)
    image = io.BytesIO()
    Image.new("RGB", (240, 360), "navy").save(image, format="PNG")
    qq = Mock(return_value=[services.read_message(eml(poster=image.getvalue()))])
    campus = Mock(return_value=[services.read_message(eml("学术讲座：平台市场与拍卖", message_id="campus-lecture",
                                                         poster=image.getvalue()))])
    monkeypatch.setattr(site, "sync_qq", qq)
    monkeypatch.setattr(site, "sync_sustech", campus)
    application = site.create_app(tmp_path)
    host = "https://radar.example"
    owner, other = application.test_client(), application.test_client()
    for client, name, workspace in ((owner, "owner", "owned"), (other, "other", "isolated")):
        with client.session_transaction(base_url=host) as session:
            session.update(account=name, workspace=workspace, login_token=f"{name}-device")
    headers = {"Origin": host}
    options = {"base_url": host, "headers": headers}
    connect = "/api/mail/connect"
    get_path = "/api/mail/connections"
    assert owner.post(connect, json={"provider": "qq", "address": "123@qq.com", "code": "test-qq-code",
                                     "remember": True}, **options).json["added"] == 1
    assert owner.post(connect, json={"provider": "sustech", "address": "user@mail.sustech.edu.cn",
                                     "code": "test-campus-code", "remember": True}, **options).status_code == 200
    rows = owner.get(get_path, base_url=host).json["connections"]
    assert {row["address"] for row in rows} == {"123@qq.com", "user@mail.sustech.edu.cn"}
    assert all("code" not in row for row in rows)
    key_name = f"radar:owned:{CONNECTIONS_FILE}"
    encrypted = records[key_name]
    assert "test-qq-code" not in encrypted and "123@qq.com" not in encrypted
    mailbox_id = next(row["id"] for row in rows if row["provider"] == "qq")
    edit = f"{get_path}/{mailbox_id}"
    assert not other.get(get_path, base_url=host).json["connections"]
    assert other.post(edit, json={"operation": "sync"}, **options).status_code == 404
    assert owner.post(edit, json={"operation": "sync"}, **options).json["added"] == 0
    assert owner.post(edit, json={"operation": "automatic", "enabled": True}, **options).status_code == 200
    assert due["owned"] > time.time()

    storage = application.extensions["radar_storage"]
    data = storage.decode(records[key_name])
    next(row for row in data if row["id"] == mailbox_id)["next_sync_at"] = 1
    records[key_name] = storage.encode(data)
    due["owned"] = 1
    route = "/api/mail/automatic"
    assert other.post(route, data="{}", base_url=host).status_code == 401
    stamp = int(time.time())
    digest = base64.urlsafe_b64encode(hashlib.sha256(b"{}").digest()).decode().rstrip("=")
    signature = jwt.encode({"iss": "Upstash", "sub": host + route, "nbf": stamp - 3, "exp": stamp + 30,
                            "body": digest}, key, algorithm="HS256")
    scheduler_headers = {"Upstash-Signature": signature}
    assert other.post(route, data="{}", headers=scheduler_headers, base_url=host).json["synced"] == 1
    assert other.post(route, data="{}", headers=scheduler_headers, base_url=host).json["synced"] == 0
    assert qq.call_count == 3 and campus.call_count == 1
    assert owner.post(edit, json={"operation": "disconnect"}, **options).status_code == 200
    assert "owned" not in due
    notices = owner.get("/api/mail", base_url=host).json
    assert len(notices) == 2

    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-only")
    card = {**services.AI_TEXT_FIELDS, "steps": ["读公告"], "questions": ["有哪些可验证假设？"]}
    model = Mock(return_value=(card, {}))
    lookup = Mock()
    monkeypatch.setattr(services, "request_model_json", model)
    monkeypatch.setattr(site, "find_papers", lookup)
    for notice in notices:
        route = f"/api/prepare/mail-{notice['id']}"
        assert other.post(route, json={"generate": True}, **options).status_code == 404
        reply = owner.post(route, json={"generate": True}, **options)
        assert reply.status_code == 200 and reply.json["poster_sent"]
        assert reply.json["card"]["steps"] == ["读公告"]
        content = model.call_args.args[-1]
        assert "商学院558" in content[0]["text"]
        assert content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
        assert owner.post(route, json={"generate": True}, **options).json["cached"]
    lookup.assert_not_called()
    assert model.call_count == 2


def test_date_only_stays_date_only():
    assert timestamp("2026年12月5日") == "2026-12-05"
    assert timestamp("2026-02-31 15:00") is None


def test_research_keywords_do_not_override_talk_relevance():
    words = title_terms("Robust enhanced index tracking portfolio selection under distributional uncertainty")
    assert paper_score("Distributionally Robust Index Tracking", words) > 0
    assert paper_score("全球人工智能治理差距", words) == 0


def test_poster_detail():
    soup = BeautifulSoup(
        '<div class="recruit_detail"><p class="detail_title">题目</p><p class="detail_date">2026-11-12</p>'
        '<p>正文<img src="http://business.sustech.edu.cn/userfiles/poster.jpg"></p></div>', "html.parser",
    )
    data = parse_detail(soup)
    assert data["notice_text"] == "正文"
    assert data["poster_urls"] == ["https://business.sustech.edu.cn/userfiles/poster.jpg"]
    assert official_asset("https://example.com/userfiles/poster.jpg", "/userfiles/") is None


def test_profile_round_trip(client, tmp_path):
    path = tmp_path / "runtime" / "profile.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps({"direction": "原研究方向", "terms": "拍卖", "minutes": 20}), encoding="utf-8")
    assert client.get("/api/profile").json == {"direction": "原研究方向", "terms": "拍卖"}
    assert client.put("/api/profile", json={"direction": "拍卖", "terms": True}).status_code == 400
    profile = {"direction": "拍卖机制", "terms": "机制设计, 拍卖"}
    assert client.put("/api/profile", json=profile).json == profile
    assert client.get("/api/profile").json == profile
    assert "minutes" not in json.loads(path.read_text(encoding="utf-8"))


def test_lookup_does_not_require_api_key(client, monkeypatch):
    monkeypatch.setattr(site, "find_papers", lambda *_: [{"id": "P1", "title": "Paper"}])
    assert client.post("/api/prepare/business-246", json={"generate": True}).status_code == 409
    reply = client.post("/api/prepare/business-246", json={"generate": False})
    assert reply.json["mode"] == "sources" and reply.json["papers"][0]["id"] == "P1"


def test_discovery_catalog_and_pending_source(client):
    catalog = client.get("/api/lectures").json
    assert catalog["events"][0]["source_id"] == "sustech-business"
    source = next(source for source in catalog["sources"] if source["id"] == "cuhksz-sme")
    assert source["connected"] is False and source["count"] == 0
    assert "运筹优化与决策" in client.get("/api/discovery/options").json["topics"]["运筹与工业工程"]
    pending = client.post("/api/discovery/search", json={"sources": [source["id"]], "period": "all"})
    assert pending.json == {"mode": "filters", "matches": [], "eligible_count": 0,
                            "unavailable": [source["id"]], "keyword_filter": False}


def test_local_discovery_returns_all_matches_without_placeholder_reasons(client):
    query = {"sources": ["sustech-business"], "period": "all"}
    result = client.post("/api/discovery/search", json=query).json
    assert len(result["matches"]) == result["eligible_count"] >= 30
    assert result["keyword_filter"] is False and all(not row["reason"] for row in result["matches"])
    narrowed = client.post("/api/discovery/search", json={**query, "question": "portfolio"}).json
    assert 0 < len(narrowed["matches"]) < narrowed["eligible_count"]
    assert all(row["reason"].startswith("匹配词：") for row in narrowed["matches"])
    assert any("portfolio" in row["reason"] for row in narrowed["matches"])


def test_discovery_keyword_fallback_and_invalid_topic(client):
    query = {"sources": ["sustech-business"], "period": "all", "question": "想听稳健优化的讲座", "use_model": True}
    result = client.post("/api/discovery/search", json=query).json
    assert result["mode"] == "filters"
    assert any(row["event"]["id"] == "business-246" for row in result["matches"])
    invalid = client.post("/api/discovery/search", json={**query, "discipline": "经济与管理", "topic": "运筹优化与决策"})
    assert invalid.status_code == 400


def test_discovery_checks_dates_and_uses_only_candidate_ids(client, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-value")
    monkeypatch.setattr(site, "now", lambda: "2026-11-13T00:00:00+08:00")
    model = Mock(return_value=([
        {"id": "invented", "reason": "不存在"},
        {"id": "business-246", "reason": "题名涉及稳健投资组合", "title": "模型生成的标题"},
        {"id": "business-246", "reason": "重复"},
    ], {"total_tokens": 200}))
    monkeypatch.setattr(site, "recommend_lectures", model)
    result = client.post("/api/discovery/search", json={
        "sources": ["sustech-business"], "period": "7", "question": "想听投资组合", "use_model": True,
    }).json
    assert result["mode"] == "model" and len(result["matches"]) == 1
    assert result["matches"][0]["event"]["title"].startswith("Robust enhanced index tracking")
    candidates = model.call_args.args[3]
    assert all("2026-11-13" <= item["starts_at"][:10] <= "2026-11-19" for item in candidates)


def test_structure_and_vision(monkeypatch):
    fields = {field: value for field, value in services.AI_TEXT_FIELDS.items()}
    mock_response = Mock(status_code=200)
    mock_response.json.return_value = {"choices": [{"message": {"content": json.dumps({
        **fields, "steps": ["读公告"], "questions": ["什么假设"],
        "readings": [{"id": "P1", "reason": "方法相近"}, {"id": "P9", "reason": "不存在"}],
    })}}], "usage": {"total_tokens": 200}}
    post = Mock(return_value=mock_response)
    monkeypatch.setattr(services.requests, "post", post)
    result = services.deepseek_response(
        "https://api.deepseek.com/chat/completions", "test-value", "deepseek-flash",
        {"title": "讲座", "poster_urls": ["https://business.sustech.edu.cn/userfiles/poster.jpg"]},
        "优化", [{"id": "P1"}], True,
    )
    body = post.call_args.kwargs["json"]
    assert body["response_format"] == {"type": "json_object"}
    assert body["messages"][1]["content"][1]["type"] == "image_url"
    assert "准备分钟" not in body["messages"][1]["content"][0]["text"]
    assert result["card"]["readings"] == [{"id": "P1", "reason": "方法相近"}]


def test_model_result_cache(client, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-value")
    monkeypatch.setattr(site, "find_papers", lambda *_: [])
    model = Mock(return_value={"mode": "model", "card": {}})
    monkeypatch.setattr(site, "deepseek_response", model)
    assert client.post("/api/prepare/business-246", json={"generate": True}).status_code == 200
    assert client.post("/api/prepare/business-246", json={"generate": True}).json["cached"]
    assert model.call_count == 1


def test_prepare_uses_mail_text_when_model_rejects_the_poster(monkeypatch):
    fields = {**services.AI_TEXT_FIELDS, "steps": ["读公告"], "questions": ["什么假设？"]}
    model = Mock(side_effect=[services.ServiceError("图片不可用", upstream_status=400), (fields, {})])
    monkeypatch.setattr(services, "request_model_json", model)
    poster = {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,test"}}
    result = services.deepseek_response("https://api.deepseek.com/chat/completions", "test-only", "deepseek-flash",
                                       {"title": "信息设计", "notice_text": "欢迎阅读讲座预告"}, "经济学", [], True,
                                       mail_posters=[poster])
    assert model.call_args_list[0].args[-1][1] == poster
    assert "欢迎阅读讲座预告" in model.call_args_list[1].args[-1]
    assert not result["poster_sent"] and result["card"]["steps"] == ["读公告"]


def test_mail_import_deduplicates(client, monkeypatch):
    for count in (1, 0):
        reply = client.post("/api/mail/import", data={"mail": (io.BytesIO(eml()), "sample.eml")})
        assert reply.json["added"] == count
    rows = client.get("/api/mail").json
    assert len(rows) == 1
    assert rows[0]["related_lecture"] == "business-246"
    assert "商学院558" in rows[0]["notice_text"]
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-value")
    model = Mock(return_value={"poster_sent": False, "card": {}})
    monkeypatch.setattr(site, "deepseek_response", model)
    assert client.post(f"/api/prepare/mail-{rows[0]['id']}", json={"generate": True}).status_code == 200
    assert "商学院558" in model.call_args.args[3]["notice_text"]


def test_campus_mail_sync_feeds_local_search(client, monkeypatch):
    assert client.post("/api/mail/sustech/sync").status_code == 409
    monkeypatch.setenv("LECTURE_SUSTECH_ADDRESS", "student@mail.sustech.edu.cn")
    monkeypatch.setenv("LECTURE_SUSTECH_IMAP_CODE", "test-only")
    notice = services.read_message(eml("学术讲座：平台拍卖规则"))
    monkeypatch.setattr(site, "sync_sustech", Mock(return_value=[notice]))
    assert client.post("/api/mail/sustech/sync").json == {"matched": 1, "added": 1}
    assert client.post("/api/mail/sustech/sync").json["added"] == 0
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-value")
    model = Mock()
    monkeypatch.setattr(site, "recommend_lectures", model)
    result = client.post("/api/discovery/search", json={
        "sources": ["private-mail"], "period": "all", "question": "拍卖", "use_model": True,
    }).json
    assert result["mode"] == "filters"
    event = result["matches"][0]["event"]
    assert event["starts_at"] == "2026-11-13T16:00+08:00" and event["location"] == "商学院558"
    model.assert_not_called()
    card = {**services.AI_TEXT_FIELDS, "steps": ["了解拍卖规则"], "questions": ["规则如何影响竞价？"]}
    prepare_model = Mock(return_value=(card, {}))
    monkeypatch.setattr(services, "request_model_json", prepare_model)
    prepared = client.post(f"/api/prepare/{event['id']}", json={"generate": True})
    assert prepared.status_code == 200
    assert not prepared.json["poster_sent"] and prepared.json["papers"] == []
    assert prepared.json["card"]["steps"] == ["了解拍卖规则"]
    assert "商学院558" in prepare_model.call_args.args[-1]


def test_qq_reads_only_matching_subjects(monkeypatch):
    sample = eml()
    mailbox = Mock()
    mailbox.__enter__ = Mock(return_value=mailbox)
    mailbox.__exit__ = Mock(return_value=False)
    mailbox.select.return_value = ("OK", [b"2"])

    def fake_uid(command, *args):
        if command == "SEARCH":
            return "OK", [b" ".join(str(uid).encode() for uid in range(1, 78))]
        uid, query = args
        if "HEADER" in query:
            if uid.startswith(b"1,"):
                return "OK", [(b'1 (UID 1 INTERNALDATE " 7-Dec-2026 20:20:47 +0800" {100}',
                               sample.split(b"\n\n", 1)[0])]
            return "OK", [
                (b'77 (UID 77 INTERNALDATE " 6-Dec-2026 08:00:00 +0800" {20}', b"Subject: Other\r\n\r\n"),
                (b'76 (UID 76 INTERNALDATE " 6-Dec-2026 07:00:00 +0800" {20}',
                 b"Subject: Recall: Lecture notice\r\n\r\n"),
            ]
        assert uid == b"1"
        assert query.startswith("(BODY.PEEK[]")
        return "OK", [(b"body", sample)]

    mailbox.uid.side_effect = fake_uid
    monkeypatch.setattr(services.imaplib, "IMAP4_SSL", Mock(return_value=mailbox))
    date_range = site.date(2026, 12, 6), site.date(2026, 12, 7)
    assert services.sync_qq("test@example.com", "test-only", date_range=date_range)[0]["subject"] == MAIL_SUBJECT
    assert mailbox.uid.call_args_list[0].args == ("SEARCH", None, "SINCE", "06-Dec-2026", "BEFORE", "08-Dec-2026")
    mailbox.select.assert_called_once_with("INBOX", readonly=True)
    mailbox.uid.reset_mock()
    assert services.sync_qq("test@example.com", "test-only", known_ids={services.read_message(sample)["id"]}) == []
    assert all("BODY.PEEK[]" not in str(call.args) for call in mailbox.uid.call_args_list)


def test_sustech_login_check_opens_inbox_without_fetching_messages(monkeypatch):
    mailbox = Mock()
    mailbox.__enter__ = Mock(return_value=mailbox)
    mailbox.__exit__ = Mock(return_value=False)
    mailbox.select.return_value = ("OK", [b"2"])
    connect = Mock(return_value=mailbox)
    monkeypatch.setattr(services.imaplib, "IMAP4_SSL", connect)
    services.sync_sustech("student@mail.sustech.edu.cn", "test-only", check_only=True)
    assert connect.call_args.args == ("imap.exmail.qq.com", 993)
    mailbox.login.assert_called_once_with("student@mail.sustech.edu.cn", "test-only")
    mailbox.select.assert_called_once_with("INBOX", readonly=True)
    mailbox.uid.assert_not_called()


def test_mail_cleanup_recall_and_custom_range(client, monkeypatch):
    raw = eml("学术讲座：优化 &amp; 机制").replace(b"2026-11-13 16:00", b"2026-11-13&nbsp;16:00")
    response = client.post("/api/mail/import", data={"mail": (io.BytesIO(raw), "sample.eml")})
    assert response.json["added"] == 1
    notice = client.get("/api/mail").json[0]
    assert "&nbsp" not in notice["notice_text"]
    assert notice["schedule"]["starts_at"] == "2026-11-13T16:00+08:00"
    assert client.post("/api/mail/import", data={
        "mail": (io.BytesIO(eml("【发件人已撤回邮件】学术讲座：优化")), "recall.eml"),
    }).json["ignored"]
    monkeypatch.setenv("LECTURE_QQ_ADDRESS", "test@qq.com")
    monkeypatch.setenv("LECTURE_QQ_IMAP_CODE", "test-only")
    sync = Mock(return_value=[])
    monkeypatch.setattr(site, "sync_qq", sync)
    path = "/api/mail/sync"
    assert client.post(path, json={"start_date": "2026-12-02", "end_date": "2026-12-01"}).status_code == 400
    assert client.post(path, json={"start_date": "2026-12-01", "end_date": "2026-12-02"}).status_code == 200
    assert tuple(day.isoformat() for day in sync.call_args.kwargs["date_range"]) == ("2026-12-01", "2026-12-02")


def test_mail_normalizes_only_broken_time_range_separators():
    text = "Time: 14:30�C17:00 and 9:00â€“10:10. The label �C is unknown."
    assert services.clean_mail_text(text) == "Time: 14:30–17:00 and 9:00–10:10. The label �C is unknown."


def test_batch_trash_restore_and_empty_ai_recommendations(client, monkeypatch):
    path = "/api/lecture-trash"
    ids = [event["id"] for event in client.get("/api/lectures").json["events"][:2]]
    assert client.post(path, json={"operation": "trash", "ids": ids}).json["changed"] == 2
    assert {event["id"] for event in client.get(path).json["events"]} == set(ids)
    assert all(event["id"] not in ids for event in client.get("/api/lectures").json["events"])
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-value")
    model = Mock(return_value=([], {}))
    monkeypatch.setattr(site, "recommend_lectures", model)
    request = {"sources": ["sustech-business"], "period": "all", "question": "复杂系统", "use_model": True}
    result = client.post("/api/discovery/search", json=request).json
    assert len(result["alternatives"]) == 3 and result["alternative_scope"] == "selected"
    assert all(entry["event"]["id"] not in ids for entry in result["alternatives"])
    monkeypatch.setattr(site, "now", lambda: "2080-01-01T09:00:00+08:00")
    outside = client.post("/api/discovery/search", json={**request, "period": "7"}).json
    assert outside["alternative_scope"] == "other-dates" and len(outside["alternatives"]) == 3
    other = client.post("/api/discovery/search", json={**request, "sources": ["cuhksz-sme"]}).json
    assert other["alternative_scope"] == "other-sources" and len(other["alternatives"]) == 3
    assert model.call_count == 1
    assert client.post(path, json={"operation": "restore", "ids": ids}).json["changed"] == 2
    assert all(event_id in {event["id"] for event in client.get("/api/lectures").json["events"]} for event_id in ids)


def test_ai_date_only_sends_excerpt_and_caches_it(client, monkeypatch):
    mail = EmailMessage()
    mail["Subject"] = "学术讲座：平台治理"
    mail.set_content("报名截止 2026-12-10\n欢迎来听 2026年12月14日 15:30 的这一场讲座。\n不相关的私有附注。")
    client.post("/api/mail/import", data={"mail": (io.BytesIO(mail.as_bytes()), "sample.eml")})
    notice = client.get("/api/mail").json[0]
    assert notice["schedule"] is None
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-value")
    model = Mock(return_value=({"starts_at": "2026-12-14T15:30", "evidence": "2026年12月14日 15:30"}, {}))
    monkeypatch.setattr(services, "request_model_json", model)
    route = f"/api/mail/{notice['id']}/schedule"
    assert client.post(route).json["schedule"]["starts_at"] == "2026-12-14T15:30+08:00"
    assert client.post(route).json["cached"]
    model.assert_called_once()
    assert model.call_args.kwargs["max_tokens"] == 180
    assert "不相关的私有附注" not in model.call_args.args[-1]
    stored = client.get("/api/lectures").json["events"]
    assert any(event["id"] == f"mail-{notice['id']}" and event["starts_at"] == "2026-12-14T15:30+08:00" for event in stored)


def test_mail_lecture_extracts_fields_preserves_lines_and_keeps_poster(client, monkeypatch):
    from PIL import Image

    mail = EmailMessage()
    mail["Subject"] = "南方科技大学学术讲座：技术人的选择"
    address = "https://example.test/register"
    mail.set_content(f"<p>讲者：张老师</p><p>活动时间：2026-12-14 19:00</p><p>地点：学习书坊</p><p>报名方式：{address}</p>", subtype="html")
    image = io.BytesIO()
    Image.new("RGB", (200, 340), "teal").save(image, format="PNG")
    mail.add_attachment(image.getvalue(), maintype="image", subtype="png", filename="registration.png")
    imported = client.post("/api/mail/import", data={"mail": (io.BytesIO(mail.as_bytes()), "lecture.eml")})
    assert imported.json["added"] == 1
    notice = client.get("/api/mail").json[0]
    assert "讲者：张老师\n活动时间" in notice["notice_text"]
    media = notice["images"][0]
    assert "qr_codes" not in media
    assert notice["lecture_info"]["registration"] == address
    assert "data" not in media
    response = client.get(f"/api/mail/{notice['id']}/images/{media['id']}")
    assert response.status_code == 200 and response.mimetype == "image/jpeg"
    assert response.data.startswith(b"\xff\xd8")

    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-value")
    model = Mock(return_value=({"school": "南方科技大学", "discipline": "计算机与职业发展", "event_type": "学术讲座",
                               "speaker": "张老师", "starts_at": "2026-12-14T19:00", "location": "学习书坊",
                               "organizer": "南科大讲座组", "registration": "https://example.test/wrong"}, {}))
    monkeypatch.setattr(services, "request_model_json", model)
    route = f"/api/mail/{notice['id']}/lecture-info"
    result = client.post(route).json["notice"]
    assert result["lecture_info"]["discipline"] == "计算机与职业发展"
    assert result["lecture_info"]["registration"] == address
    assert result["schedule"]["starts_at"] == "2026-12-14T19:00+08:00"
    assert client.post(route).json["notice"]["lecture_info"] == result["lecture_info"]
    model.assert_called_once()
    assert model.call_args.args[-1][1]["image_url"]["url"].startswith("data:image/jpeg;base64,")


def test_forwarded_copies_group_and_keep_repeated_sessions(client):
    def import_copy(message_id, title, at, suffix=""):
        message = EmailMessage()
        message["Message-ID"] = f"<{message_id}@example.test>"
        message["Subject"] = title
        message.set_content(f"讲座时间：2026-12-20 {at}\n地点：教学楼 A205\n欢迎参加关于平台治理与机制设计的讲座。{suffix}")
        return client.post("/api/mail/import", data={"mail": (io.BytesIO(message.as_bytes()), "lecture.eml")})

    title = "学术讲座：平台治理与机制设计"
    assert import_copy("original", title, "15:00").json["added"] == 1
    first_id = client.get("/api/mail").json[0]["id"]
    assert import_copy("forward", f"【转发】 Fwd: {title}", "15:00", "\n请留意时间。 ").json["added"] == 1
    assert import_copy("another", title, "19:00").json["added"] == 1
    notices = client.get("/api/mail").json
    assert sorted(row["copy_count"] for row in notices) == [1, 2]
    assert next(row["id"] for row in notices if row["copy_count"] == 2) == first_id
    catalog = client.get("/api/lectures").json["events"]
    assert len([event for event in catalog if event["source_id"] == "private-mail"]) == 2


def test_lecture_cards_keep_source_title_and_expose_searchable_keywords(client, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-only")
    draft = {"topic_title": "模型给出的另一个题名", "speaker": "张教授", "location": "东楼报告厅",
             "keywords": ["机制设计", "机制设计", "讲座", "实验经济学", "平台政策", "行为模型", "竞价", "实证研究"]}
    model = Mock(return_value=(draft, {}))
    monkeypatch.setattr(services, "request_model_json", model)
    message = EmailMessage()
    message["Subject"] = "【学术论坛第18期】12月10日 16:00 张教授"
    message.set_content("题目：实验室中的市场行为\n时间：2026-12-10 16:00\n地点：东楼报告厅")
    response = client.post("/api/mail/import", data={"mail": (io.BytesIO(message.as_bytes()), "lecture.eml")}).json
    assert response["enrichment"]["processed"] == 1
    notice = client.get("/api/mail").json[0]
    assert notice["display_title"] == "实验室中的市场行为"
    assert notice["subject"] == str(message["Subject"])
    assert notice["keywords"] == ["机制设计", "实验经济学", "平台政策", "行为模型", "竞价"]
    found = client.post("/api/discovery/search", json={"period": "all", "sources": ["private-mail"], "question": "行为模型"}).json
    assert found["matches"][0]["event"]["topic_title"] == "实验室中的市场行为"
    assert found["matches"][0]["event"]["title"] == str(message["Subject"])
    assert client.post(f"/api/mail/{notice['id']}/lecture-info").json["analyzed"] is False
    model.assert_called_once()


def test_mail_reads_nested_inline_images_and_legacy_images(client, monkeypatch, tmp_path):
    import base64
    from PIL import Image

    content = io.BytesIO()
    Image.new("RGB", (96, 160), "white").save(content, format="PNG")
    encoded = base64.b64encode(content.getvalue()).decode()
    mail = EmailMessage()
    mail["Message-ID"] = "<declared-nested@example.test>"
    mail["Subject"] = "学术讲座：邮件图片测试"
    mail.set_content("讲座海报见邮件。")
    mail.add_alternative(f'<img data-src="data:image/png;base64, {encoded}"><img data-original="https://example.test/p.png">', subtype="html")
    raw = mail.as_bytes()
    decoded = services.read_message(raw)
    assert len(decoded["_images"]) == 1 and decoded["image_urls"] == ["https://example.test/p.png"]

    client.post("/api/mail/import", data={"mail": (io.BytesIO(raw), "lecture.eml")})
    notices = client.get("/api/mail").json
    route = f"/api/mail/{notices[0]['id']}/lecture-info"
    path = tmp_path / "runtime" / "mail.json"
    records = json.loads(path.read_text(encoding="utf-8"))
    records[0].update(images=[], image_urls=[], media_version=0, media_checked=True)
    path.write_text(json.dumps(records), encoding="utf-8")
    recover = Mock(return_value={"images": decoded["_images"], "image_urls": decoded["image_urls"]})
    monkeypatch.setattr(site, "recover_mail_images", recover)
    result = client.post(route).json["notice"]
    recover.assert_called_once()
    assert result["image_urls"] == decoded["image_urls"]
    assert client.get(f"/api/mail/{result['id']}/images/{result['images'][0]['id']}").status_code == 200
    client.post(route)
    recover.assert_called_once()


def test_mail_accepts_typeless_mime_cid_image():
    from PIL import Image

    content = io.BytesIO()
    Image.new("RGB", (96, 160), "white").save(content, format="PNG")
    mail = EmailMessage()
    mail.set_content("<html><body><img src='cid:primary'></body></html>", subtype="html")
    mail.add_related(content.getvalue(), maintype="application", subtype="octet-stream", cid="<primary>")
    assert len(services.read_message(mail.as_bytes())["_images"]) == 1


def test_loopback_and_same_origin(client):
    assert client.post("/api/mail/sync").status_code == 409
    assert client.get("/api/mail", headers={"Host": "example.com"}).status_code == 403
    assert client.post("/api/mail/sync", headers={"Origin": "https://example.com"}).status_code == 403


def test_cuhksz_listing_and_field_labelled_detail():
    url = SOURCES[CUHK][2]
    page = BeautifulSoup('<div class="list-item"><div class="title"><a href="/event/123">AI and finance</a></div>'
                         '<div class="time">2026-12-15 星期二 12:00 - 13:30</div></div><a href="?page=1" rel="next">下页</a>',
                         "html.parser")
    rows, next_page, _ = parse_listing(CUHK, page, url)
    assert next_page == f"{url}?page=1"
    assert rows[0]["starts_at"] == "2026-12-15T12:00+08:00" and not rows[0]["published_on"]
    detail = BeautifulSoup('<article class="node--type-event"><div class="page-signs"><span>2026-12-15</span><span>金融</span></div>'
                           '<div class="field-body"><table><tr><td>主讲人</td><td>李教授</td></tr>'
                           '<tr><td>日期和时间</td><td>2026 年 12 月 15 日 1 2 : 00</td></tr>'
                           '<tr><td>地点</td><td>教学楼 D904</td></tr></table></div></article>', "html.parser")
    record = parse_event_detail(detail, rows[0], CUHK)
    assert record["starts_at"] == "2026-12-15T12:00+08:00" and record["speaker"] == "李教授"
    assert record["discipline"] == "金融" and record["location"] == "教学楼 D904"
    date_field = next(row for row in record["notice_fields"] if row["label"] == "日期和时间")
    assert date_field["value"] == "2026-12-15 星期二 12:00 - 13:30" and "\n1\n2\n" not in record["notice_text"]


def test_shenzhen_university_external_notice_keeps_publication_separate():
    page = BeautifulSoup('<ul class="lt16"><li><a href="https://mp.weixin.qq.com/s/test">'
                         '<h4 class="l1">学术讲座：研究方法</h4><h6 class="h6s1">2026-12-07</h6></a></li>'
                         '<li><a href="../info/1055/333.htm"><h4 class="l1">讲座成功举办</h4></a></li></ul>', "html.parser")
    records, _, _ = parse_listing(SZU, page, SOURCES[SZU][2])
    assert len(records) == 1 and records[0]["detail_status"] == "external"
    assert records[0]["starts_at"] is None and records[0]["published_on"] == "2026-12-07"


def test_tsinghua_month_day_and_poster_notice():
    page = BeautifulSoup('<div class="news_wz"><div class="news_title"><a href="/2026/1228/c7810a123/page.htm">'
                         '（1月3日）学术论坛</a></div><div class="news_date">2026-12-28</div></div>', "html.parser")
    events, _, _ = parse_listing(SIGS, page, SOURCES[SIGS][2])
    assert events[0]["starts_at"] == "2027-01-03" and events[0]["published_on"] == "2026-12-28"
    detail = BeautifulSoup('<div class="wp_articlecontent"><img src="/_upload/article/images/poster.jpg"></div>', "html.parser")
    fields = parse_event_detail(detail, events[0], SIGS)
    assert fields["poster_urls"] == ["https://www.sigs.tsinghua.edu.cn/_upload/article/images/poster.jpg"]
    assert academic_poster({"source_id": SIGS}, fields["poster_urls"][0]) == fields["poster_urls"][0]
    assert academic_poster({"source_id": SIGS}, "https://example.test/poster.jpg") is None


def test_wechat_reads_public_article_blocks_and_respects_verification():
    event = {"source_url": "https://mp.weixin.qq.com/s/public", "published_on": "2026-12-05"}
    session = Mock()
    session.get.return_value = Mock(is_redirect=True, headers={"Location": "/mp/wappoc_appmsgcaptcha"})
    assert read_wechat_article(session, event, SZU) == {"detail_status": "external_blocked"}
    assert session.get.call_args.kwargs["allow_redirects"] is False
    html = '<div id="js_content"><section><span>讲座时间：</span><span>2026年12月10日 14:00</span></section>' + \
           '<p>地点：明德楼</p><img data-src="https://mmbiz.qpic.cn/a.png"></div>'
    session.get.return_value = Mock(is_redirect=False, content=html.encode())
    pulled = read_wechat_article(session, event, SZU)
    assert pulled["starts_at"] == "2026-12-10T14:00+08:00" and pulled["location"] == "明德楼"
    assert len(pulled["notice_paragraphs"]) == 2 and pulled["poster_urls"] == ["https://mmbiz.qpic.cn/a.png"]


def test_mail_sort_uses_received_or_lecture_time(client):
    for day, event_day, label in ((8, 10, "学术讲座：研究甲"), (7, 11, "学术讲座：研究乙")):
        message = EmailMessage()
        message["Subject"] = label
        message["Date"] = f"{day} Dec 2026 11:00:00 +0800"
        message.set_content(f"时间：2026-12-{event_day} 10:00")
        assert client.post("/api/mail/import", data={"mail": (io.BytesIO(message.as_bytes()), "lecture.eml")}).status_code == 200
    assert client.get("/api/mail?sort=received").json[0]["subject"].endswith("研究甲")
    assert client.get("/api/mail?sort=lecture").json[0]["subject"].endswith("研究乙")


def test_mail_sync_enriches_before_list_and_uses_cache(client, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-only")
    monkeypatch.setenv("LECTURE_QQ_ADDRESS", "test@qq.com")
    monkeypatch.setenv("LECTURE_QQ_IMAP_CODE", "test-only")
    notice = services.read_message(eml("学术讲座：自动整理样例"))
    monkeypatch.setattr(site, "sync_qq", Mock(return_value=[notice]))
    model = Mock(return_value=({"school": "样例高校", "speaker": "李教授", "starts_at": "2026-12-10T14:00+08:00"}, {}))
    monkeypatch.setattr(site, "extract_mail_lecture", model)
    response = client.post("/api/mail/sync")
    assert response.json["enrichment"]["processed"] == 1
    assert client.get("/api/mail").json[0]["lecture_info"]["speaker"] == "李教授"
    assert client.post("/api/mail/refresh-info").json["enrichment"]["processed"] == 0
    model.assert_called_once()


def test_public_refresh_enriches_poster_and_keeps_source_date(client, tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-only")
    poster = "https://www.sigs.tsinghua.edu.cn/_upload/article/images/test.png"
    snapshot = {"events": [{"id": "sig-test", "title": "学术论坛", "source_url": SOURCES[SIGS][2],
                           "starts_at": "2026-12-09", "poster_urls": [poster]}]}
    (tmp_path / "data" / SOURCES[SIGS][3]).write_text(json.dumps(snapshot), encoding="utf-8")
    monkeypatch.setattr(site, "refresh_web_sources", Mock(return_value=[{"id": SIGS, "ok": True, "refreshed_count": 1}]))
    model = Mock(return_value=({"speaker": "王教授", "starts_at": "2026-12-09T14:00+08:00", "location": "报告厅"}, {}))
    monkeypatch.setattr(site, "extract_mail_lecture", model)
    response = client.post("/api/refresh").json
    row = next(event for event in response["events"] if event["id"] == "sig-test")
    assert row["starts_at"] == "2026-12-09T14:00+08:00" and row["speaker"] == "王教授"
    assert model.call_args.kwargs["poster_urls"] == [poster]
    assert client.post("/api/refresh").json["enrichment"]["processed"] == 0
    model.assert_called_once()


def test_opening_public_poster_enriches_and_reuses_result(client, tmp_path, monkeypatch):
    from PIL import Image

    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-only")
    image_url = "https://www.sigs.tsinghua.edu.cn/_upload/article/images/test.png"
    event = {"id": "sig-modal-test", "title": "学术论坛", "source_url": SOURCES[SIGS][2],
             "starts_at": "2026-12-09", "poster_urls": [image_url]}
    (tmp_path / "data" / SOURCES[SIGS][3]).write_text(json.dumps({"events": [event]}), encoding="utf-8")
    image = io.BytesIO()
    Image.new("RGB", (300, 600), "white").save(image, format="PNG")
    response = Mock(status_code=200)
    response.iter_content.return_value = [image.getvalue()]
    network = Mock()
    network.return_value.__enter__ = Mock(return_value=response)
    network.return_value.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(services.requests, "get", network)
    model = Mock(return_value=({"speaker": "X. Wang", "starts_at": "2026-12-09T14:00", "location": "报告厅"}, {}))
    monkeypatch.setattr(services, "request_model_json", model)

    path = "/api/lectures/sig-modal-test/poster-info"
    result = client.post(path).json
    assert result["event"]["starts_at"] == "2026-12-09T14:00+08:00"
    assert result["event"]["speaker"] == "X. Wang" and not result["cached"]
    assert model.call_args.args[-1][1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert network.call_args.args == (image_url,) and network.call_args.kwargs["allow_redirects"] is False
    assert client.post(path).json["cached"]
    model.assert_called_once()


def test_defense_poster_reuses_official_url_when_server_cannot_download_it(client, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-only")
    url = "https://business.sustech.edu.cn/userfiles/editor/202610261453599886.png"
    download = Mock(side_effect=services.requests.Timeout)
    model = Mock(return_value=({
        "poster_readable": True, "event_type": "博士学位论文答辩", "speaker": "唐若皓", "advisor": "周皓",
        "starts_at": "2026-10-29T16:00", "time_text": "2026年10月29日 16:00–18:00", "location": "商学院558会议室",
    }, {}))
    monkeypatch.setattr(services, "poster_image_block", download)
    monkeypatch.setattr(services, "request_model_json", model)

    path = "/api/lectures/business-243/lecture-info"
    response = client.post(path)
    assert response.status_code == 200
    event = response.json["event"]
    assert event["speaker"] == "唐若皓" and event["advisor"] == "周皓"
    assert event["event_type"] == "博士学位论文答辩" and event["poster_read"]
    assert event["starts_at"] == "2026-10-29T16:00+08:00"
    assert event["time_text"] == "2026年10月29日 16:00–18:00"
    download.assert_called_once_with(url)
    assert model.call_args.args[-1][1]["image_url"]["url"] == url
    assert client.post(path).json["cached"]
    model.assert_called_once()


def test_rejected_remote_poster_still_extracts_available_text(monkeypatch):
    monkeypatch.setattr(services, "poster_image_block", Mock(side_effect=services.requests.Timeout))
    model = Mock(side_effect=[services.ServiceError("图片不可读", upstream_status=400), ({"speaker": "金老师"}, {})])
    monkeypatch.setattr(services, "request_model_json", model)
    info, _ = services.extract_mail_lecture("https://api.deepseek.com/chat/completions", "test-only", "deepseek-flash",
                                          {"subject": "学术讲座", "notice_text": "主讲人：金老师"}, [],
                                          poster_urls=["https://business.sustech.edu.cn/userfiles/editor/test.png"])
    assert info["speaker"] == "金老师" and info["poster_read"] is False
    assert isinstance(model.call_args.args[-1], str)


def test_pasted_wechat_announcement_updates_basic_info_without_model(client, tmp_path):
    event = {"id": "szu-push-test", "title": "经济学讲座", "source_url": "https://mp.weixin.qq.com/s/sample",
             "detail_status": "external_blocked", "published_on": "2026-12-07"}
    (tmp_path / "data" / SOURCES[SZU][3]).write_text(json.dumps({"events": [event]}), encoding="utf-8")
    result = client.post("/api/lectures/szu-push-test/push-text", json={
        "text": "讲座时间：2026年12月12日（周六）14:00\n主讲人：金老师\n地点：教学楼"}).json
    assert result["event"]["pasted_notice"] and result["enrichment"] is None
    assert result["event"]["starts_at"] == "2026-12-12T14:00+08:00"
    assert result["event"]["location"] == "教学楼" and result["event"]["speaker"] == "金老师"


def test_lecture_topic_keywords_and_time_use_actual_notice(client):
    message = EmailMessage()
    message["Subject"] = "【讲座通知】医学院大讲堂第430期：心血管疾病诊疗新进展"
    message["Date"] = "8 Dec 2026 10:00:00 +0800"
    message.set_content("报名截止：2026年12月10日\n日期：12月12日\n时间：下午 2:30–4:30\n地点：报告厅")
    assert client.post("/api/mail/import", data={"mail": (io.BytesIO(message.as_bytes()), "lecture.eml")}).status_code == 200
    result = client.post("/api/discovery/search", json={
        "period": "all", "sources": ["private-mail"], "question": "心血管疾病",
    }).json
    event = result["matches"][0]["event"]
    assert event["topic_title"] == "心血管疾病诊疗新进展"
    assert event["starts_at"] == "2026-12-12T14:30+08:00"
    assert "心血管疾病" in event["keywords"]
    assert notice_time("Registration deadline: December 10, 2026") == (None, "")
    assert notice_time("Time: 2:30 p.m.–4:30 p.m., December 12, 2026")[0] == "2026-12-12T14:30+08:00"


def test_wechat_poster_upload_enriches_catalog_and_is_cached(client, tmp_path, monkeypatch):
    from PIL import Image

    event_id = "szu-push-image"
    event = {"id": event_id, "title": "学术活动｜数字经济论坛", "source_url": "https://mp.weixin.qq.com/s/image",
             "detail_status": "external_blocked", "published_on": "2026-12-02"}
    (tmp_path / "data" / SOURCES[SZU][3]).write_text(json.dumps({"events": [event]}), encoding="utf-8")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-only")
    model = Mock(return_value=({
        "topic_title": "【讲座通知】明德讲坛第10期：数字价值与平台治理", "starts_at": "2026-12-12T14:30",
        "time_text": "12月12日14:30–16:00", "speaker": "王老师", "location": "明德楼",
        "registration": "向主办方邮件报名", "keywords": ["平台治理"],
    }, {}))
    monkeypatch.setattr(services, "request_model_json", model)
    screenshot = io.BytesIO()
    Image.new("RGB", (320, 500), "white").save(screenshot, format="PNG")
    screenshot.seek(0)
    route = f"/api/lectures/{event_id}"
    assert client.post(f"{route}/push-text", data={"images": (io.BytesIO(b"fake"), "fake.png")}).status_code == 400
    response = client.post(f"{route}/push-text", data={"images": (screenshot, "announcement.png")})
    assert response.status_code == 200
    assert response.json["enrichment"]["processed"] == 1
    result = response.json["event"]
    assert result["topic_title"] == "数字价值与平台治理"
    assert result["starts_at"] == "2026-12-12T14:30+08:00"
    assert result["registration"] == "向主办方邮件报名"
    assert result["keywords"][0] == "平台治理"
    assert result["location"] == "明德楼" and result["speaker"] == "王老师"
    download = client.get(f"{route}/push-images/{result['push_images'][0]['id']}")
    assert download.status_code == 200 and download.mimetype == "image/jpeg"
    assert client.post(f"{route}/poster-info").json["cached"]
    assert model.call_args.args[-1][1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    model.assert_called_once()


def test_szu_professional_notice_splits_two_topics_and_keeps_source():
    source = "https://eco.szu.edu.cn/zyssjyzx/info/1039/4079.htm"
    lines = ["演讲人：隆武华",
             "时间地点：2026年11月21日18:00-20:00 四方楼南座313（第一百零四讲）",
             "2026年11月28日18:00-20:00 四方楼南座313（第一百零五讲）",
             "讲座主题：全球金融稳定性与金融危机预测展望（第一百零四讲）",
             "全球通货膨胀和通货紧缩的理论与实践的诠释（第一百零五讲）"]
    event = {"id": "szu-economics-4079", "source_url": source, "published_on": "2026-11-18",
             "notice_paragraphs": lines, "notice_text": "\n".join(lines), "speaker": "隆武华"}
    sessions = professional_sessions(event)
    assert len({row["id"] for row in sessions}) == 2
    assert [(row["topic_title"], row["starts_at"]) for row in sessions] == [
        ("全球金融稳定性与金融危机预测展望", "2026-11-21T18:00+08:00"),
        ("全球通货膨胀和通货紧缩的理论与实践的诠释", "2026-11-28T18:00+08:00"),
    ]
    assert all(row["source_url"] == source and row["location"] == "四方楼南座313" for row in sessions)


def test_szu_lihu_notice_matches_wechat_without_duplicate():
    title = "【深圳大学明德书院系列讲座-第十七期】How Certifications Reorient Technological Search"
    html = f"""<ul class="picture2">
      <li><a href="../info/1012/3252.htm"><p class="title">{title}</p><p class="date">2026-11-18</p></a></li>
      <li><a href="../info/1012/3300.htm"><p class="title">药学院学术讲座：中国药学研究</p></a></li>
    </ul><span class="p_next"><a href="xsjz/17.htm">下页</a></span>"""
    found, following, ok = parse_lihu_listing(BeautifulSoup(html, "html.parser"), SZU_LIHU)
    assert ok and following == "https://lihu.szu.edu.cn/xwtz/xsjz/17.htm"
    assert len(found) == 1 and found[0]["title"] == title
    found[0].update(starts_at="2026-11-20T14:00+08:00", topic_title="How Certifications Reorient Technological Search")
    old = {"id": "szu-push", "title": title, "source_url": "https://mp.weixin.qq.com/s/example", "published_on": "2026-11-17"}
    records = {old["id"]: old}
    merge_szu_public_notices(records, {}, found)
    assert list(records) == [old["id"]]
    assert records[old["id"]]["source_url"] == old["source_url"]
    assert records[old["id"]]["source_evidence_url"] == found[0]["source_url"]
    assert records[old["id"]]["starts_at"] == "2026-11-20T14:00+08:00"
