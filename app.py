"""Local academic lecture assistant. Run python app.py --help."""

import argparse
import base64
import hashlib
import io
import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit
from tempfile import NamedTemporaryFile

import requests
from dotenv import load_dotenv
from flask import Flask, abort, g, jsonify, redirect, render_template, request, send_file, send_from_directory, session, url_for

import account_access
from academic_web_sources import WECHAT, academic_poster, collect_academic, notice_time
from lecture_discovery import MAX_CANDIDATES, MAX_RESULTS, SEARCH_DAYS, SOURCES, TOPICS, load_catalog, select_candidates
from lecture_fields import clean_topic, lecture_keywords, notice_topic, registration_text
from lecture_services import (IMAP_HOST, LECTURE_INFO_VERSION, LECTURE_SUBJECT, MAIL_MAX_BYTES, SUSTECH_IMAP_HOST, ServiceError,
                              clean_mail_text, compact_mail_subject, deepseek_response, extract_mail_lecture, labeled_mail_field,
                              mail_received_at, model_mail_schedule, notice_schedule, read_message, recalled_mail, recover_mail_images,
                              recommend_lectures, sync_qq, sync_sustech)
from lecture_sources import INDEX_URL, collect, find_papers, now, official_asset
from mail_grouping import group_notices
from mail_connections import MailConnections
from mail_media import IMAGE_SIZE_LIMIT, download_public_images, model_image_block, validated_images
from research_features import ask_model, compare_conclusion, lecture_context, lookup_papers, rank_lectures
from cloud_storage import MAIL_DUE_INDEX, cloud_path, create_storage, start_browser_workspace
from topic_workspace import (
    AI_PLAN_VERSION, EXAMPLE_TOPIC_ID, add_materials, ai_plan, change_topic, example_topic, find_item,
    local_plan, merge_plan, new_topic, study_order, study_order_key, update_study_order_staleness,
)

ROOT = Path(__file__).resolve().parent
MAIL_SOURCE = "private-mail"
BUSINESS_SOURCE = "sustech-business"
MAIL_INTERVAL = 900
MAIL_MEDIA_VERSION = 2
WEB_ENRICH_LIMIT = 8
MAIL_ENRICH_LIMIT = 10
ENRICH_WORKERS = 3
DEFAULT_DIRECTION = "AI 决策、运筹优化、博弈论与机制设计"
DEFAULT_TERMS = "人工智能,AI,优化,博弈,机制设计,随机,optimization,game theory"
load_dotenv(ROOT / ".env")


def read_json(path, default):
    if cloud := cloud_path(path):
        return cloud[0].read(cloud[1], default)
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def save_json(path, data):
    if cloud := cloud_path(path):
        cloud[0].write(cloud[1], data)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, suffix=".tmp", delete=False) as output:
            temporary = Path(output.name)
            json.dump(data, output, ensure_ascii=False, indent=2)
            output.write("\n")
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def refresh_web_sources(project_root, source_ids, pages, detail_limit):
    def refresh_one(source_id):
        school, department, _, filename = SOURCES[source_id]
        path = project_root / "data" / filename
        label = f"{school} · {department}"
        try:
            previous = read_json(path, {}).get("events", [])
            if source_id == BUSINESS_SOURCE:
                result = collect(pages=pages, detail_limit=detail_limit, previous=previous)
            else:
                result = collect_academic(source_id, pages=pages, detail_limit=detail_limit, previous=previous)
            save_json(path, result)
        except (OSError, ValueError, requests.RequestException) as error:
            return {"id": source_id, "label": label, "ok": False, "error": str(error)}
        return {"id": source_id, "label": label, "ok": True, "pages": result["pages"],
                "refreshed_count": result["refreshed_count"], "total": len(result["events"]), "warnings": result["warnings"]}

    with ThreadPoolExecutor(max_workers=min(4, len(source_ids))) as pool:
        return list(pool.map(refresh_one, source_ids))


def terms_of(profile):
    return [term.strip() for term in re.split(r"[,，、;；\n]", profile["terms"]) if term.strip()][:15]


def normalize(value):
    return re.sub(r"[^\w\u4e00-\u9fff]", "", value.casefold())


def campus_credentials():
    return (os.getenv("LECTURE_SUSTECH_ADDRESS", "").strip(), os.getenv("LECTURE_SUSTECH_IMAP_CODE", "").strip())


def related_lecture(subject, events):
    cleaned = normalize(subject)
    for event in events:
        title = normalize(event["title"])
        if len(title) >= 12 and title in cleaned:
            return event["id"]
    return None


def mail_event(notice):
    body = notice["notice_text"]
    schedule = notice.get("schedule") or {}
    info = notice.get("lecture_info") or {}
    return {
        "id": f"mail-{notice['id']}", "source_id": MAIL_SOURCE, "school": "我的邮箱", "department": "邮件通知",
        "topic_title": notice["topic_title"], "display_title": notice["display_title"], "keywords": notice["keywords"],
        "presentation_ready": notice["presentation_ready"], "host_school": info.get("school"),
        "summary": info.get("summary"),
        "title": notice["subject"], "notice_text": body, "time_text": info.get("time_text") or schedule.get("starts_at"),
        "starts_at": schedule.get("starts_at"), "mail_notice_id": notice["id"], "mail_copy_ids": notice["copy_ids"],
        "registration": info.get("registration"),
        "location": info.get("location") or labeled_mail_field(body, r"地点|讲座地点|报告地点|venue|location|where"),
        "speaker": info.get("speaker") or labeled_mail_field(body, r"主讲人|讲者|报告人|speaker"),
    }


def mail_events(notices, public):
    return [mail_event(notice) for notice in notices
            if LECTURE_SUBJECT.search(notice["subject"]) and not related_lecture(notice["subject"], public)]


def selected_mail_range():
    data = request.get_json(silent=True)
    if data is None:
        return None
    if not isinstance(data, dict):
        raise ServiceError("请提供有效的收信日期范围。", 400)
    start, end = data.get("start_date"), data.get("end_date")
    if not start and not end:
        return None
    try:
        if not all(isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) for value in (start, end)):
            raise ValueError
        first, last = date.fromisoformat(start), date.fromisoformat(end)
        if first > last or last == date.max:
            raise ValueError
    except ValueError as error:
        raise ServiceError("请选择有效的开始和结束日期，结束日期应在开始日期当天或之后。", 400) from error
    return first, last


def create_app(project_root=ROOT):
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = MAIL_MAX_BYTES + 65536
    snapshot_path = project_root / "data" / "business_lectures.json"
    runtime = project_root / "runtime"
    cloud = create_storage(app, runtime)
    connections = MailConnections(cloud) if cloud else None
    if cloud:
        app.config["MAX_CONTENT_LENGTH"] = 4_400_000
    profile_path = runtime / "profile.json"
    mail_path = runtime / "mail.json"
    cards_path = runtime / "cards.json"
    schedule_path = runtime / "mail_schedule.json"
    info_path = runtime / "mail_lecture_info.json"
    web_info_path = runtime / "web_lecture_info.json"
    push_text_path = runtime / "push_text.json"
    image_dir = runtime / "mail_images"
    push_image_dir = runtime / "push_images"
    trash_path = runtime / "lecture_trash.json"
    topics_path = runtime / "research_topics.json"
    guide_path = runtime / "guide_seen.json"
    account_files = [path.name for path in (
        profile_path, mail_path, cards_path, schedule_path, info_path,
        web_info_path, push_text_path, trash_path, topics_path,
    )]
    crawl_lock, store_lock, generation_lock = threading.Lock(), threading.Lock(), threading.Lock()
    mail_lock = threading.Lock()
    topic_generation_lock = threading.Lock()
    campus_sync = {"last_sync": None, "error": None, "added": 0}

    def snapshot():
        return read_json(snapshot_path, {"events": [], "warnings": [], "source": INDEX_URL})

    def mail_notices():
        checked = read_json(schedule_path, {})
        enriched = read_json(info_path, {})
        notices = []
        for notice in read_json(mail_path, []):
            body = clean_mail_text(notice["notice_text"])
            if recalled_mail(notice["subject"], body):
                continue
            reference = notice["id"]
            result = enriched.get(reference, {})
            info = dict(result.get("info", {}))
            info["registration"] = registration_text(body) or info.get("registration", "")
            local = notice_schedule(body, mail_received_at(notice))
            parsed = info.get("starts_at") or ""
            schedule = local or checked.get(reference)
            if parsed and (not local or len(local["starts_at"]) == 10 and parsed.startswith(local["starts_at"]) and len(parsed) > 10):
                schedule = {"starts_at": parsed, "basis": "AI 整理", "evidence": info.get("time_text", "")}
            images = [{key: value for key, value in image.items() if key != "qr_codes"} for image in notice.get("images", [])]
            notices.append({**notice, "notice_text": body, "schedule": schedule, "images": images,
                            "schedule_checked": reference in checked, "lecture_info": info,
                            "presentation_ready": result.get("version") == LECTURE_INFO_VERSION})
        grouped = group_notices(notices)
        for notice in grouped:
            info = notice["lecture_info"]
            body = notice["notice_text"]
            title = notice_topic(body) or clean_topic(info.get("topic_title", "")) or clean_topic(notice["subject"])
            notice.update(topic_title=title, display_title=title or compact_mail_subject(notice["subject"]),
                          keywords=lecture_keywords(title, body, notice["subject"], info.get("keywords") or []))
        return grouped

    def find_notice(notice_id):
        return next((row for row in mail_notices() if notice_id in row["copy_ids"]), None)

    def web_catalog(business=None):
        def load_snapshot(filename):
            if filename == snapshot_path.name and business is not None:
                return business
            return read_json(project_root / "data" / filename, {})

        sources, public = load_catalog(load_snapshot)
        transcripts = read_json(push_text_path, {})
        for event in public:
            supplement = transcripts.get(event["id"], {})
            if isinstance(supplement, str):
                supplement = {"text": supplement}
            if supplement.get("text"):
                body = "\n\n".join(filter(None, (event.get("notice_text"), supplement["text"])))
                event.update(notice_text=body, pasted_notice=True)
                event["pasted_text"] = supplement["text"]
            if supplement.get("images"):
                event["push_images"] = supplement["images"]
            body = event.get("notice_text") or ""
            starts, time_text = notice_time(body, event.get("published_on") or None) if not event.get("multiple_sessions") else (None, "")
            base = event.get("starts_at") or ""
            if starts and (not base or len(base) == 10 and starts.startswith(base) and len(starts) > 10):
                event.update(starts_at=starts, time_text=time_text)
            for field, labels in (("speaker", r"讲者|报告人|主讲人|主讲嘉宾|主讲|speaker"),
                                  ("location", r"地点|活动地点|讲座地点|venue|location"),
                                  ("organizer", r"主办|主办方|邀请人|主办单位|organizer|host")):
                if not event.get(field):
                    event[field] = labeled_mail_field(body, labels)
            event["topic_title"] = "" if event.get("multiple_sessions") else notice_topic(body) or event.get("topic_title") or ""
            event["registration"] = registration_text(body)
        return sources, public

    def catalog(business=None, *, include_trashed=False):
        sources, public = web_catalog(business)
        enriched = read_json(web_info_path, {})
        public = [merge_web_info(event, enriched.get(event["id"], {})) for event in public]
        notices = mail_events(mail_notices(), public)
        trashed = set() if include_trashed else read_json(trash_path, {})
        events = [event for event in public + notices if event["id"] not in trashed
                  and not any(f"mail-{copy_id}" in trashed for copy_id in event.get("mail_copy_ids", []))]
        counts = {}
        for event in events:
            source_id = event["source_id"]
            counts[source_id] = counts.get(source_id, 0) + 1
        sources.append({"id": MAIL_SOURCE, "school": "我的邮箱", "department": "邮件通知", "url": None,
                        "connected": bool(notices) or all(campus_credentials())})
        for source in sources:
            source["count"] = counts.get(source["id"], 0)
        return sources, sorted(events, key=lambda row: row.get("starts_at") or "", reverse=True)

    def lecture_feed(data):
        sources, events = catalog(data) if snapshot_path.exists() else catalog()
        return {**data, "sources": sources, "events": events}

    def profile():
        stored = read_json(profile_path, {})
        result = {"direction": stored.get("direction", "" if cloud else DEFAULT_DIRECTION),
                  "terms": stored.get("terms", "" if cloud else DEFAULT_TERMS)}
        if stored.get("preferences"):
            result["preferences"] = stored["preferences"]
        return result

    def model_config():
        return (
            os.getenv("LECTURE_MODEL_ENDPOINT", "https://api.deepseek.com/chat/completions").strip(),
            os.getenv("DEEPSEEK_API_KEY", "").strip() if not cloud or cloud.configured else "",
            os.getenv("LECTURE_MODEL", "deepseek-flash").strip() or "deepseek-flash",
            os.getenv("LECTURE_MODEL_VISION", "1") == "1",
        )

    def web_material(event, vision):
        poster_urls = event.get("poster_urls") or [event.get("thumbnail_url")]
        posters = [official_asset(url, "/userfiles/") or academic_poster(event, url)
                   for url in poster_urls if url] if vision else []
        facts = {field: event[field] for field in ("topic_title", "school", "discipline", "event_type", "speaker", "time_text", "location", "organizer", "registration")
                 if event.get(field)}
        return {"subject": event["title"], "notice_text": event.get("notice_text") or "", "source_facts": facts}, list(filter(None, posters))[:2]

    def merge_web_info(event, record):
        info = record.get("info", {})
        result = dict(event, presentation_ready=record.get("version") == LECTURE_INFO_VERSION)
        title = (event.get("topic_title") or clean_topic(info.get("topic_title", ""))
                 or clean_topic(event.get("article_title") or "") or clean_topic(event["title"]))
        result.update(topic_title=title, keywords=lecture_keywords(title, event.get("notice_text") or "",
                                                                   event["title"], info.get("keywords") or []))
        if not info:
            return result
        result["info_basis"] = "AI 根据原公告整理"
        for field in ("discipline", "event_type", "speaker", "advisor", "location", "organizer", "registration", "summary", "poster_note"):
            if not result.get(field) and info.get(field):
                result[field] = info[field]
        if "poster_read" in info:
            result["poster_read"] = info["poster_read"]
        base, parsed = event.get("starts_at") or "", info.get("starts_at") or ""
        if parsed and (not base or len(base) == 10 and len(parsed) > 10 and parsed.startswith(base)):
            result.update(starts_at=parsed, time_text=info.get("time_text") or parsed[:16].replace("T", " "))
        elif parsed == base and info.get("poster_read") and info.get("time_text"):
            result["time_text"] = info["time_text"]
        elif not result.get("time_text") and info.get("time_text") and (not parsed or parsed == base):
            result["time_text"] = info["time_text"]
        return result

    def fill_web_info(source_ids=None, event_ids=None, *, retry=False):
        endpoint, key, model, vision = model_config()
        if not key:
            return None
        with generation_lock:
            _, events = web_catalog()
            existing = read_json(web_info_path, {})
            pending = []
            for event in events:
                if (source_ids is not None and event["source_id"] not in source_ids or
                        event_ids is not None and event["id"] not in event_ids or event.get("multiple_sessions")):
                    continue
                material, posters = web_material(event, vision)
                images = [push_image_dir / f"{image['id']}.{image['kind']}" for image in event.get("push_images", [])] if vision else []
                if not (len(material["notice_text"].strip()) >= 15 or posters or images):
                    continue
                signature = hashlib.sha256(json.dumps([LECTURE_INFO_VERSION, endpoint, model, material, posters,
                                                        [image.name for image in images]], ensure_ascii=False, sort_keys=True).encode()).hexdigest()
                previous = existing.get(event["id"], {})
                if retry or previous.get("fingerprint") != signature:
                    priority = (previous.get("attempted_fingerprint") != signature,
                                not bool(event.get("starts_at")), bool(posters or images),
                                event.get("published_on") or event.get("starts_at") or "")
                    pending.append((priority, event["id"], signature, material, posters, images))
            pending.sort(key=lambda row: row[0], reverse=True)

            def extract(item):
                _, event_id, signature, material, posters, images = item
                try:
                    info, usage = extract_mail_lecture(endpoint, key, model, material, images, poster_urls=posters)
                    return event_id, {"fingerprint": signature, "info": info, "usage": usage, "version": LECTURE_INFO_VERSION}, None
                except ServiceError as error:
                    return event_id, {**existing.get(event_id, {}), "attempted_fingerprint": signature}, str(error)

            selected = pending[:WEB_ENRICH_LIMIT]
            if cloud:
                # Vercel stores uploaded screenshots in Redis, not in the
                # process filesystem. Resolve them before entering a worker.
                selected = [
                    (*item[:-1], [io.BytesIO(base64.b64decode(raw)) for path in item[-1]
                                 if (raw := read_json(path, ""))])
                    for item in selected
                ]
            with ThreadPoolExecutor(max_workers=ENRICH_WORKERS) as pool:
                results = list(pool.map(extract, selected))
            updates = {event_id: data for event_id, data, _ in results}
            if updates:
                with store_lock:
                    save_json(web_info_path, {**read_json(web_info_path, {}), **updates})
            errors = {event_id: error for event_id, _, error in results if error}
            return {"processed": len(updates) - len(errors), "failed": len(errors), "pending": len(pending) - len(selected), "errors": errors}

    def add_mail(notices):
        with store_lock:
            stored = read_json(mail_path, [])
            existing = {notice["id"]: notice for notice in stored}
            additions = []
            updated = False
            for notice in notices:
                if recalled_mail(notice["subject"], notice["notice_text"]):
                    continue
                record = {key: value for key, value in notice.items() if key != "_images"}
                current = existing.get(notice["id"])
                if current is None:
                    record.update(imported_at=now(), images=save_mail_images(notice.get("_images", [])),
                                  media_version=MAIL_MEDIA_VERSION)
                    additions.append(record)
                    existing[notice["id"]] = record
                else:
                    changes = merge_mail_media(current, notice.get("_images", []), record.get("image_urls", []))
                    if changes:
                        current.update(changes, media_version=MAIL_MEDIA_VERSION, media_unavailable=False,
                                       public_media_checked=False)
                        updated = True
            if additions or updated:
                save_json(mail_path, additions + stored)
        return len(additions)

    def save_mail_images(images, folder=image_dir):
        if cloud:
            for item in images:
                path = folder / f"{item['id']}.{item['kind']}"
                if not read_json(path, ""):
                    save_json(path, base64.b64encode(item["data"]).decode())
            return [{key: value for key, value in item.items() if key != "data"} for item in images]
        if images:
            folder.mkdir(parents=True, exist_ok=True)
        metadata = []
        for image in images:
            path = folder / f"{image['id']}.{image['kind']}"
            if not path.exists():
                with NamedTemporaryFile(dir=folder, suffix=".tmp", delete=False) as output:
                    output.write(image["data"])
                    temporary = Path(output.name)
                try:
                    os.replace(temporary, path)
                finally:
                    temporary.unlink(missing_ok=True)
            metadata.append({key: value for key, value in image.items() if key != "data"})
        return metadata

    def merge_mail_media(notice, images, urls):
        existing = {image["id"]: image for image in notice.get("images", [])}
        added = [image for image in images if image["id"] not in existing]
        links = list(dict.fromkeys([*notice.get("image_urls", []), *urls]))
        changes = {}
        if added:
            changes["images"] = [*existing.values(), *save_mail_images(added)]
        if links != notice.get("image_urls", []):
            changes["image_urls"] = links
        return changes

    def refresh_mail_media(notice, retry):
        ids = set(notice["copy_ids"])
        accounts = [(SUSTECH_IMAP_HOST, *campus_credentials()),
                    (IMAP_HOST, os.getenv("LECTURE_QQ_ADDRESS", ""), os.getenv("LECTURE_QQ_IMAP_CODE", ""))]
        for row in read_json(mail_path, []):
            if row["id"] not in ids:
                continue
            old = row.get("media_version", 0) < MAIL_MEDIA_VERSION
            if not old and not retry and (not row.get("image_urls") or row.get("public_media_checked")):
                continue
            recovered = recover_mail_images(row, accounts) if old or retry and row.get("media_unavailable") else None
            urls = list(dict.fromkeys([*row.get("image_urls", []), *((recovered or {}).get("image_urls", []))]))
            images = (recovered or {}).get("images", []) + download_public_images(urls)
            with store_lock:
                saved = read_json(mail_path, [])
                current = next(item for item in saved if item["id"] == row["id"])
                current.update(merge_mail_media(current, images, urls), media_version=MAIL_MEDIA_VERSION,
                               public_media_checked=bool(urls),
                               media_unavailable=bool((old or current.get("media_unavailable")) and recovered is None))
                save_json(mail_path, saved)
        return find_notice(notice["id"])

    def mail_fingerprint(notice, model, vision):
        data = [LECTURE_INFO_VERSION, model, vision, notice["subject"], notice["notice_text"],
                [image["id"] for image in notice.get("images", [])]]
        return hashlib.sha256(json.dumps(data, ensure_ascii=False).encode()).hexdigest()

    def analyze_mail(notice, config, retry=False):
        if cloud:
            return notice, False, None
        endpoint, key, model, vision = config
        notice = refresh_mail_media(notice, retry=retry)
        notice_id = notice["id"]
        fingerprint = mail_fingerprint(notice, model, vision)
        cached = read_json(info_path, {}).get(notice_id, {})
        if not key or cached.get("fingerprint") == fingerprint:
            return notice, False, None
        files = [image_dir / f"{image['id']}.{image['kind']}" for image in notice.get("images", [])] if vision else []
        try:
            info, _ = extract_mail_lecture(endpoint, key, model, notice, [path for path in files if path.is_file()])
        except ServiceError as failure:
            return notice, False, str(failure)
        with store_lock:
            all_info = read_json(info_path, {})
            all_info[notice_id] = {"fingerprint": fingerprint, "info": info, "version": LECTURE_INFO_VERSION}
            save_json(info_path, all_info)
        return find_notice(notice_id), True, None

    def fill_mail_info(new_ids=None):
        if cloud:
            return None
        config = model_config()
        _, key, model, vision = config
        if not key:
            return None
        with generation_lock:
            cached = read_json(info_path, {})
            pending = [row for row in mail_notices() if LECTURE_SUBJECT.search(row["subject"])
                       and (new_ids is None or new_ids.intersection(row["copy_ids"]))
                       and cached.get(row["id"], {}).get("fingerprint") != mail_fingerprint(row, model, vision)]
            selected = pending[:MAIL_ENRICH_LIMIT]
            with ThreadPoolExecutor(max_workers=ENRICH_WORKERS) as pool:
                results = list(pool.map(lambda row: analyze_mail(row, config), selected))
            return {"processed": sum(done for _, done, _ in results), "failed": sum(bool(error) for _, _, error in results),
                    "pending": len(pending) - len(selected)}

    def known_mail_ids():
        return {notice["id"] for notice in read_json(mail_path, [])}

    def sync_campus(date_range=None):
        if not all(campus_credentials()):
            raise ServiceError("请先配置南科大邮箱地址和客户端专用密码，再重启应用。", 409)
        with mail_lock:
            try:
                notices = sync_sustech(*campus_credentials(), known_ids=known_mail_ids(), date_range=date_range)
                added = add_mail(notices)
            except ServiceError as error:
                campus_sync["error"] = str(error)
                raise
            campus_sync.update(last_sync=now(), error=None, added=added)
        result = {"matched": len(notices), "added": added}
        ai = fill_mail_info({notice["id"] for notice in notices}) if added else None
        return {**result, "enrichment": ai} if ai is not None else result

    def poll_campus():
        while True:
            try:
                sync_campus()
            except ServiceError as error:
                if error.status in {400, 409}:
                    return
            time.sleep(MAIL_INTERVAL)

    app.extensions["start_campus_sync"] = lambda: threading.Thread(target=poll_campus, daemon=True).start() if all(campus_credentials()) else None

    @app.before_request
    def keep_preview_local():
        if not cloud and urlsplit(request.host_url).hostname not in {"localhost", "127.0.0.1", "::1"}:
            abort(403, "此开发版仅从本机地址访问。")
        if request.endpoint in {"static", "run_automatic_mail"}:
            return
        if cloud:
            account_access.verify_session(cloud)
            start_browser_workspace()
        if request.method in {"POST", "PUT", "DELETE", "PATCH"}:
            if request.endpoint in {"account_page", "account_logout"}:
                return  # Account forms use a session-bound CSRF token.
            origin = request.headers.get("Origin")
            expected = f"https://{request.host}" if cloud and app.config["SESSION_COOKIE_SECURE"] else request.host_url.rstrip("/")
            if (cloud or origin) and origin != expected:
                abort(403, "请求须由本页面发起。")

    def workspace_image(folder, image):
        filename = f"{image['id']}.{image['kind']}"
        if cloud:
            stored = read_json(folder / filename, "")
            if not stored:
                abort(404)
            typ = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "webp": "image/webp"}.get(image["kind"])
            return send_file(io.BytesIO(base64.b64decode(stored)), mimetype=typ, max_age=0)
        return send_from_directory(folder, filename, max_age=0)

    def preparation_mail_posters(notice):
        posters = []
        for image in notice.get("images", []):
            path = image_dir / f"{image['id']}.{image['kind']}"
            try:
                source = io.BytesIO(base64.b64decode(read_json(path, ""))) if cloud else path
                posters.append(model_image_block(source, size=(1600, 2200), quality=90))
            except (OSError, ValueError):
                continue
            if len(posters) == 2:
                return posters
        for image in download_public_images(notice.get("image_urls", []))[:2 - len(posters)]:
            try:
                posters.append(model_image_block(io.BytesIO(image["data"]), size=(1600, 2200), quality=90))
            except (OSError, ValueError):
                continue
        return posters

    @app.errorhandler(ServiceError)
    def service_failed(error):
        return jsonify(error=str(error)), error.status

    @app.errorhandler(413)
    def upload_too_large(_error):
        return jsonify(error="邮件文件大小上限为 8 MB。"), 413

    @app.after_request
    def private_cache(response):
        if request.path.startswith("/api/") or cloud and request.endpoint != "static":
            response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.get("/")
    def index():
        account = session.get("account")
        if cloud and not account and request.args.get("guest") != "1":
            return redirect(url_for("account_page"))
        workspace_key = hashlib.sha256(session["workspace"].encode()).hexdigest()[:20] if cloud else ""
        return render_template("index.html", hosted=bool(cloud), workspace_key=workspace_key,
                               account=account, guide_pending=bool(account) and not read_json(guide_path, False),
                               account_csrf=account_access.csrf_token() if account else "")

    @app.post("/api/guide")
    def mark_guide_seen():
        if not session.get("account"):
            raise ServiceError("请先登录。", 401)
        try:
            if not read_json(guide_path, False):
                save_json(guide_path, True)
        except ServiceError as failure:
            if failure.status != 409 or not read_json(guide_path, False):
                raise
        return jsonify(seen=True)

    @app.route("/account", methods=["GET", "POST"])
    def account_page():
        if not cloud:
            return redirect(url_for("index"), code=303)
        if session.get("account"):
            return redirect(url_for("index"), code=303)
        registering = request.args.get("mode") == "register"
        entered_name, error, status_code = "", "", 200
        if request.method == "POST":
            entered_name = request.form.get("username", "")[:32]
            try:
                account_access.check_csrf()
                if not cloud.configured:
                    raise ServiceError("账号服务暂时不可用，请稍后重试。", 503)
                username, password = account_access.account_fields(registering)
                account_access.limit_auth(cloud, registering)
                if registering:
                    account_access.register(cloud, username, password, account_files)
                else:
                    account_access.authenticate(cloud, username, password)
                return redirect(url_for("index"), code=303)
            except ServiceError as failure:
                error, status_code = str(failure), failure.status
        return render_template("account.html", registering=registering, entered_name=entered_name,
                               error=error, configured=cloud.configured,
                               csrf=account_access.csrf_token()), status_code

    @app.post("/account/logout")
    def account_logout():
        if cloud:
            account_access.check_csrf()
            account_access.sign_out(cloud)
        return redirect(url_for("account_page"), code=303)

    @app.get("/api/status")
    def status():
        _, key, model, vision = model_config()
        return jsonify(model=model, model_configured=bool(key), model_vision=vision,
                       hosted=bool(cloud), storage_configured=not cloud or cloud.configured,
                       sustech_configured=not cloud and all(campus_credentials()), sustech_sync=campus_sync,
                       qq_configured=not cloud and bool(os.getenv("LECTURE_QQ_ADDRESS") and os.getenv("LECTURE_QQ_IMAP_CODE")))

    @app.get("/api/lectures")
    def lectures():
        return jsonify(lecture_feed(snapshot()))

    @app.route("/api/lecture-trash", methods=["GET", "POST"])
    def lecture_trash():
        if request.method == "GET":
            return jsonify(events=list(read_json(trash_path, {}).values()))
        data = request.get_json(silent=True)
        ids = data.get("ids") if isinstance(data, dict) else None
        operation = data.get("operation") if isinstance(data, dict) else None
        if (operation not in ("trash", "restore") or not isinstance(ids, list) or not ids
                or any(not isinstance(value, str) for value in ids)):
            raise ServiceError("请选择要移动的讲座。", 400)
        with store_lock:
            trash = read_json(trash_path, {})
            if operation == "trash":
                items = {event["id"]: event for event in catalog(include_trashed=True)[1]}
                if any(event_id not in items and event_id not in trash for event_id in ids):
                    raise ServiceError("有讲座已无法找到，请刷新列表。", 404)
                additions = {event_id: {**items[event_id], "trashed_at": now()}
                             for event_id in set(ids) if event_id not in trash}
                changed = len(additions)
                trash.update(additions)
            else:
                changed = sum(trash.pop(event_id, None) is not None for event_id in set(ids))
            if changed:
                save_json(trash_path, trash)
        return jsonify(changed=changed)

    @app.get("/api/discovery/options")
    def discovery_options():
        return jsonify(topics={discipline: list(fields) for discipline, fields in TOPICS.items()})

    @app.post("/api/discovery/search")
    def discovery_search():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            raise ServiceError("请提交查询条件。", 400)
        allowed_sources = {*SOURCES, MAIL_SOURCE}
        source_ids = data.get("sources", [*SOURCES, MAIL_SOURCE])
        if (not isinstance(source_ids, list) or not source_ids or len(source_ids) > len(allowed_sources)
                or any(not isinstance(item, str) or item not in allowed_sources for item in source_ids)):
            raise ServiceError("请至少选择一个已登记的高校来源。", 400)
        period, discipline, topic, question = (data.get(key, "") for key in ("period", "discipline", "topic", "question"))
        if (not all(isinstance(value, str) for value in (period, discipline, topic, question))
                or period not in SEARCH_DAYS or (discipline and discipline not in TOPICS)
                or (topic and topic not in TOPICS.get(discipline, {})) or len(question) > 500):
            raise ServiceError("请核对时间范围、学科方向和提问长度。", 400)
        question = question.strip()
        sources, events = catalog()
        unavailable = [source["id"] for source in sources if source["id"] in source_ids and not source["connected"]]
        today = date.fromisoformat(now()[:10])
        selected_profile = profile()
        topic_terms = (topic, *TOPICS[discipline][topic]) if topic else tuple(
            word for label, aliases in TOPICS.get(discipline, {}).items() for word in (label, *aliases)
        )
        terms = terms_of(selected_profile) if not (discipline or question) else []
        eligible = select_candidates(events, source_ids, SEARCH_DAYS[period], today, topic_terms, terms, question)
        output = {"mode": "filters", "matches": [], "eligible_count": len(eligible), "unavailable": unavailable}
        use_model = data.get("use_model") is True
        endpoint, key, model, _ = model_config()
        public = [event for event, _ in eligible if event["source_id"] != MAIL_SOURCE]
        keyword_filter = bool(question or discipline)
        local = [{"event": event, "reason": f"匹配词：{'、'.join(hits[:6])}" if keyword_filter and hits else ""}
                 for event, hits in eligible if hits or not keyword_filter]
        output["keyword_filter"] = keyword_filter
        if public and key and use_model and (question or discipline or selected_profile["direction"]):
            candidates = {event["id"]: event for event in public[:MAX_CANDIDATES]}
            matches, usage = recommend_lectures(
                endpoint, key, model, list(candidates.values()), question,
                {"学科": discipline, "方向": topic, "已保存兴趣": selected_profile["direction"]}, today,
            )
            seen = set()
            for match in matches:
                if not isinstance(match, dict) or not isinstance(match.get("id"), str):
                    continue
                event_id, reason = match["id"], match.get("reason")
                if event_id in candidates and event_id not in seen and isinstance(reason, str) and reason.strip():
                    output["matches"].append({"event": candidates[event_id], "reason": reason.strip()[:350]})
                    seen.add(event_id)
                    if len(seen) == MAX_RESULTS:
                        break
            output.update(mode="model", model=model, usage=usage, evaluated_count=len(candidates), model_match_count=len(seen))
            output["matches"].extend(row for row in local[:MAX_RESULTS] if row["event"]["source_id"] == MAIL_SOURCE)
        else:
            output["matches"] = local
        if use_model and not output["matches"]:
            saved_terms = terms_of(selected_profile)
            alternatives = select_candidates(events, source_ids, SEARCH_DAYS[period] if eligible else None,
                                             today, topic_terms, saved_terms, question)
            scope = "selected" if eligible else "other-dates"
            if not alternatives:
                other_sources = allowed_sources.difference(source_ids)
                alternatives = select_candidates(events, other_sources, SEARCH_DAYS[period],
                                                 today, topic_terms, saved_terms, question)
                scope = "other-sources"
                if not alternatives:
                    alternatives = select_candidates(events, other_sources, None, today, topic_terms, saved_terms, question)
                    scope = "other-sources-and-dates"
            output["alternatives"] = [
                {"event": event, "reason": f"相关关键词：{'、'.join(hits[:4])}" if hits else "可浏览的讲座"}
                for event, hits in alternatives[:3]
            ]
            output["alternative_scope"] = scope
        return jsonify(output)

    @app.post("/api/refresh")
    def refresh():
        if cloud:
            raise ServiceError("公开站使用已审核的官网快照，由项目维护者更新。", 409)
        if not crawl_lock.acquire(blocking=False):
            return jsonify(error="正在刷新，请稍候。"), 409
        try:
            results = refresh_web_sources(project_root, list(SOURCES), pages=2, detail_limit=7)
            updated = [result for result in results if result["ok"]]
            if not updated:
                return jsonify(error="各官网暂未刷新成功，已保留本地数据。", refresh_results=results), 502
            ai = fill_web_info({result["id"] for result in updated})
            return jsonify({**lecture_feed(snapshot()), "refresh_results": results,
                            "enrichment": ai,
                            "refreshed_count": sum(result["refreshed_count"] for result in updated)})
        finally:
            crawl_lock.release()

    @app.post("/api/lectures/<event_id>/push-text")
    def save_push_text(event_id):
        _, events = web_catalog()
        event = next((row for row in events if row["id"] == event_id), None)
        if not event or urlsplit(event["source_url"]).hostname != WECHAT or event_id in read_json(trash_path, {}):
            raise ServiceError("找不到对应的公众号公告。", 404)
        data = request.get_json(silent=True) if request.is_json else request.form
        raw = data.get("text", "") if hasattr(data, "get") else ""
        if not isinstance(raw, str) or len(raw.strip()) > 12000:
            raise ServiceError("公告正文最多 12000 字符。", 400)
        body = clean_mail_text(raw)
        uploads = [file for file in request.files.getlist("images") if file.filename]
        if len(uploads) > 2:
            raise ServiceError("每次最多上传 2 张海报或截图。", 400)
        images = validated_images((file.read(IMAGE_SIZE_LIMIT + 1), file.filename) for file in uploads)
        if uploads and not images:
            raise ServiceError("请上传 4 MB 以内、可正常打开的 JPEG、PNG 或 WebP 图片。", 400)
        if not body and not images:
            raise ServiceError("请粘贴通知正文或选择海报、截图。", 400)
        with store_lock:
            transcripts = read_json(push_text_path, {})
            supplement = transcripts.get(event_id, {})
            if isinstance(supplement, str):
                supplement = {"text": supplement}
            if body:
                supplement["text"] = body
            if images:
                supplement["images"] = save_mail_images(images, push_image_dir)
            transcripts[event_id] = supplement
            save_json(push_text_path, transcripts)
        ai = fill_web_info(event_ids={event_id})
        event = next((row for row in catalog()[1] if row["id"] == event_id), None)
        return jsonify(event=event, enrichment=ai, analysis_error=(ai or {}).get("errors", {}).get(event_id))

    @app.get("/api/lectures/<event_id>/push-images/<image_id>")
    def push_image(event_id, image_id):
        supplement = read_json(push_text_path, {}).get(event_id)
        images = supplement.get("images", []) if isinstance(supplement, dict) else []
        image = next((row for row in images if row["id"] == image_id), None)
        if not image:
            abort(404)
        return workspace_image(push_image_dir, image)

    @app.post("/api/lectures/<event_id>/poster-info")
    @app.post("/api/lectures/<event_id>/lecture-info")
    def public_lecture_info(event_id):
        event = next((row for row in catalog()[1] if row["id"] == event_id and row["source_id"] != MAIL_SOURCE), None)
        if not event:
            raise ServiceError("找不到这条官网讲座。", 404)
        _, key, _, vision = model_config()
        if not key:
            raise ServiceError("请先在本机配置模型 API Key。", 409)
        if request.path.endswith("/poster-info"):
            if not vision:
                raise ServiceError("请先在本机配置支持图片识别的模型。", 409)
            if not (web_material(event, vision)[1] or event.get("push_images")):
                raise ServiceError("这条讲座没有可读的海报或截图。", 409)
        data = request.get_json(silent=True)
        retry = isinstance(data, dict) and data.get("retry") is True
        report = fill_web_info(event_ids={event_id}, retry=retry)
        if report["failed"]:
            raise ServiceError(report["errors"][event_id])
        updated = next((row for row in catalog()[1] if row["id"] == event_id), None)
        return jsonify(event=updated, cached=report["processed"] == 0)

    @app.get("/api/profile")
    def get_profile():
        return jsonify(profile())

    @app.put("/api/profile")
    def set_profile():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            raise ServiceError("请填写研究方向。", 400)
        direction, terms = data.get("direction"), data.get("terms")
        if not isinstance(direction, str) or not direction.strip() or len(direction) > 300:
            raise ServiceError("研究方向需要填写，最多 300 字。", 400)
        if not isinstance(terms, str) or len(terms) > 300:
            raise ServiceError("关键词最多 300 字。", 400)
        selected = {"direction": direction.strip(), "terms": terms.strip()}
        with store_lock:
            selected = {**profile(), **selected}
            save_json(profile_path, selected)
        return jsonify(selected)

    def selected_lectures(data, minimum, maximum):
        ids = data.get("ids")
        if (not isinstance(ids, list) or not minimum <= len(ids) <= maximum
                or any(not isinstance(ident, str) for ident in ids) or len(set(ids)) != len(ids)):
            raise ServiceError("请选择有效的讲座。", 400)
        catalogued = {row["id"]: row for row in catalog()[1]}
        if any(ident not in catalogued for ident in ids):
            raise ServiceError("讲座列表已更新，请刷新重试。", 409)
        return [catalogued[ident] for ident in ids]

    @app.post("/api/comparison/conclusion")
    def compare_lectures_ai():
        events = selected_lectures(topic_input(), 2, 3)
        if any(event["source_id"] == MAIL_SOURCE for event in events):
            raise ServiceError("含邮件讲座时使用表格对比。AI 对比仅接收公开讲座。", 400)
        selected = profile()
        return jsonify(compare_conclusion(events, {"direction": selected["direction"], "terms": selected["terms"],
                                                    "today": now()[:10]}, model_config()))

    @app.post("/api/profile/preference")
    def update_preference():
        data = topic_input()
        operation = data.get("operation")
        with store_lock:
            selected = profile()
            preferences = selected.get("preferences", [])
            if operation == "choose":
                events = selected_lectures(data, 2, 3)
                chosen = find_item(events, data.get("preferred"))
                group = sorted(event["id"] for event in events)
                preferences = [item for item in preferences if item["group"] != group]
                card = lecture_context(chosen)
                preferences.append({"group": group, "id": card["id"], "title": card["title"],
                                    "keywords": card["keywords"][:5], "note": ""})
            elif operation in ("edit", "remove"):
                target = next((item for item in preferences if item["group"] == data.get("group")), None)
                if target is None:
                    raise ServiceError("找不到这个偏好。", 404)
                if operation == "edit":
                    note = data.get("note")
                    if not isinstance(note, str) or len(note) > 180:
                        raise ServiceError("偏好说明最多 180 字。", 400)
                    target["note"] = note.strip()
                else:
                    preferences.remove(target)
            else:
                raise ServiceError("请选择有效的偏好操作。", 400)
            selected["preferences"] = preferences[-20:]
            save_json(profile_path, selected)
        return jsonify(selected)

    @app.post("/api/lectures/rank")
    def relevance_order():
        data = topic_input()
        events = selected_lectures(data, 1, 500)
        selected = profile()
        preferences = [word for item in selected.get("preferences", []) for word in item["keywords"]]
        terms = terms_of(selected) + preferences
        if data.get("question") and isinstance(data["question"], str):
            question = data["question"][:500]
        else:
            question = ""
        ranked = select_candidates(events, {event["source_id"] for event in events}, None,
                                   date.fromisoformat(now()[:10]), (), terms, question)
        local_ids = [event["id"] for event, _ in ranked]
        candidates = [event for event, _ in ranked if event["source_id"] != MAIL_SOURCE][:28]
        config = model_config()
        if len(candidates) < 2 or not config[1]:
            return jsonify(ids=local_ids, ai_count=0)
        ordered = rank_lectures(candidates, {"direction": selected["direction"], "terms": terms[:35],
                                "question": question}, config)
        return jsonify(ids=list(dict.fromkeys(ordered + local_ids)), ai_count=len(ordered))

    @app.post("/api/papers/lookup")
    def identify_paper():
        query = request.form.get("query", "")
        if not query.strip() and not request.files.get("paper"):
            topic = find_item(read_json(topics_path, []), request.form.get("topic_id"))
            query = topic["name"]
            config = model_config()
            if config[1]:
                terms = ask_model(config, "提取与课题有关的英文文献检索词。返回 query，最多八个词。",
                                  {"name": topic["name"], "question": topic["description"]}, 120)
                if isinstance(terms.get("query"), str) and terms["query"].strip():
                    query = terms["query"]
        return jsonify(papers=lookup_papers(query, request.files.get("paper"), model_config()))

    @app.post("/api/topics/suggest-question")
    def suggest_topic_question():
        data = topic_input()
        name = data.get("name")
        if not isinstance(name, str) or not 2 <= len(name.strip()) <= 80:
            raise ServiceError("请先填写课题名称。", 400)
        result = ask_model(model_config(), "根据课题名称拟一个具体、可研究的中文问题。返回 question，限 100 字。",
                           {"title": name.strip()}, 160)
        question = result.get("question")
        return jsonify(question=question[:160] if isinstance(question, str) else "")

    @app.post("/api/topics/overview")
    def topic_overview():
        topics = read_json(topics_path, [])[:32]
        if len(topics) < 2:
            raise ServiceError("至少需要两个课题。", 400)
        names = {f"T{i}": item["id"] for i, item in enumerate(topics, 1)}
        context = [{"id": ident, "title": item["name"], "question": item["description"][:260],
                    "keywords": list(dict.fromkeys(word for row in item["lectures"] for word in row["keywords"]))[:12]}
                   for ident, item in zip(names, topics)]
        result = ask_model(model_config(),
            "归纳这些已存在的课题反映的研究兴趣。返回 summary 和 themes，每个方向含 title 和 ids，"
            "只能引用原课题 id，分开明显不同的方向，不推断用户背景或未阅读资料。", context, 650)
        themes = []
        for entry in result.get("themes", []) if isinstance(result.get("themes"), list) else []:
            if not isinstance(entry, dict) or not isinstance(entry.get("ids"), list) or not isinstance(entry.get("title"), str):
                continue
            ids = list(dict.fromkeys(names[ident] for ident in entry["ids"] if isinstance(ident, str) and ident in names))
            if ids and entry["title"].strip():
                themes.append({"title": entry["title"].strip()[:55], "ids": ids})
        summary = result.get("summary")
        if not themes:
            raise ServiceError("暂未得到可回指课题的研究方向。", 502)
        return jsonify(themes=themes[:8], summary=summary[:280] if isinstance(summary, str) else "")

    @app.post("/api/prepare/<event_id>")
    def prepare(event_id):
        notice = None
        if event_id.startswith("mail-"):
            notice = find_notice(event_id.removeprefix("mail-"))
            trashed = read_json(trash_path, {})
            if not notice or any(f"mail-{copy_id}" in trashed for copy_id in notice["copy_ids"]):
                raise ServiceError("找不到这条邮件讲座。", 404)
            event = mail_event(notice)
            event_id = event["id"]
        else:
            event = next((row for row in catalog()[1] if row["id"] == event_id), None)
        if not event:
            raise ServiceError("找不到这条讲座。", 404)
        request_data = request.get_json(silent=True)
        generate = isinstance(request_data, dict) and request_data.get("generate") is True
        endpoint, key, model, vision = model_config()
        if generate and not key:
            raise ServiceError("请在本地 .env 填写模型 API Key，重启后再生成。", 409)
        if generate and (urlsplit(endpoint).scheme != "https" or not urlsplit(endpoint).hostname):
            raise ServiceError("模型 API 地址需要是有效的 HTTPS 地址。", 400)
        selected_profile = profile()
        inputs = {
            "event": {key: value for key, value in event.items() if key not in {"source_id", "school", "department"}},
            "profile": selected_profile, "model": model, "endpoint": endpoint,
            "vision": vision, "generation": 1,
        }
        mail_has_poster = bool(notice and (notice.get("images") or notice.get("image_urls") or notice.get("media_unavailable")))
        if notice:
            inputs["mail_media"] = [notice.get("images", []), notice.get("image_urls", []), notice.get("media_unavailable", False)]
        fingerprint = hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()
        with generation_lock:
            cached = read_json(cards_path, {}).get(event_id)
            retry_posters = vision and mail_has_poster and cached and not cached["result"].get("poster_sent")
            if generate and cached and cached["fingerprint"] == fingerprint and not retry_posters:
                return jsonify({**cached["result"], "cached": True})
            output = {"mode": "sources", "papers": []}
            if notice is None:
                try:
                    output["papers"] = find_papers(event, terms_of(selected_profile))
                    output["lookup"] = "Crossref 提供 DOI 和出版记录。请根据题目和作者核对候选是否对应本场报告。"
                except (requests.RequestException, KeyError, TypeError, ValueError):
                    output["lookup"] = "Crossref 暂未返回结果，可以稍后重试资料检索。"
            if generate:
                mail_posters = preparation_mail_posters(notice) if vision and mail_has_poster else []
                result = deepseek_response(
                    endpoint, key, model, event, selected_profile["direction"],
                    output["papers"], vision, mail_posters=mail_posters,
                )
                output.update(result)
                if mail_has_poster and not result["poster_sent"]:
                    output["material_note"] = "海报暂不可用，准备卡根据邮件中可读的文字生成。"
                output["generated_at"] = now()
                with store_lock:
                    cards = read_json(cards_path, {})
                    cards[event_id] = {"fingerprint": fingerprint, "result": output}
                    save_json(cards_path, cards)
        return jsonify(output)

    def topic_input():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            raise ServiceError("课题数据格式有误。", 400)
        return data

    def topic_materials(topic, data):
        event, card = None, None
        if data.get("lecture_id"):
            event = find_item(catalog()[1], data["lecture_id"])
            stored = read_json(cards_path, {}).get(event["id"], {})
            card = stored.get("result", {}).get("card")
        add_materials(topic, event, card, data.get("paper"))

    @app.route("/api/topics", methods=["GET", "POST"])
    def research_topics():
        if request.method == "GET":
            return jsonify(topics=read_json(topics_path, []))
        data = topic_input()
        topic = new_topic(data)
        with store_lock:
            topic_materials(topic, data)
            topics = read_json(topics_path, [])
            topics.append(topic)
            save_json(topics_path, topics)
        return jsonify(topic=topic), 201

    @app.post("/api/topics/example")
    def create_example_topic():
        with store_lock:
            topics = read_json(topics_path, [])
            existing = next((topic for topic in topics if topic["id"] == EXAMPLE_TOPIC_ID), None)
            if existing:
                return jsonify(topic=existing)
            event = next((row for row in snapshot()["events"] if row["id"] == "business-241"), None)
            topic = example_topic(event)
            save_json(topics_path, [*topics, topic])
        return jsonify(topic=topic), 201

    @app.post("/api/topics/<topic_id>")
    def edit_research_topic(topic_id):
        data = topic_input()
        with store_lock:
            topics = read_json(topics_path, [])
            topic = find_item(topics, topic_id)
            if data.get("operation") == "delete":
                topics.remove(topic)
                save_json(topics_path, topics)
                return jsonify(deleted=topic_id)
            if data.get("operation") == "materials.add":
                topic_materials(topic, data)
            else:
                change_topic(topic, data)
            update_study_order_staleness(topic)
            topic["revision"] += 1
            save_json(topics_path, topics)
        return jsonify(topic=topic)

    @app.post("/api/topics/<topic_id>/generate")
    def generate_research_topic(topic_id):
        data = topic_input()
        mode = data.get("mode")
        if mode not in ("local", "ai"):
            raise ServiceError("请选择生成初稿或 AI 整理。", 400)
        with topic_generation_lock:
            return save_topic_plan(topic_id, mode)

    def save_topic_plan(topic_id, mode):
        topic = find_item(read_json(topics_path, []), topic_id)
        if not topic["lectures"] and not topic["papers"]:
            raise ServiceError("请至少添加一份讲座或论文资料。", 400)
        fingerprint = hashlib.sha256(json.dumps(
            [AI_PLAN_VERSION, *(topic[k] for k in ("name", "description", "lectures", "papers"))], sort_keys=True,
        ).encode()).hexdigest()
        if mode == "ai" and topic.get("ai_material_key") == fingerprint:
            return jsonify(topic=topic, added={"nodes": 0, "tasks": 0}, reused=True)
        usage = None
        if mode == "ai":
            plan, usage = ai_plan(topic, model_config())
        else:
            plan = local_plan(topic)
        with store_lock:
            topics = read_json(topics_path, [])
            current = find_item(topics, topic_id)
            if current["revision"] != topic["revision"]:
                raise ServiceError("生成期间课题已更新，请重新打开工作台后再生成。", 409)
            added = merge_plan(current, plan, mode)
            update_study_order_staleness(current)
            if mode == "ai":
                current["ai_material_key"] = fingerprint
            current["revision"] += 1
            save_json(topics_path, topics)
        return jsonify(topic=current, added=added, usage=usage)

    @app.post("/api/topics/<topic_id>/study-order")
    def order_topic_study(topic_id):
        with topic_generation_lock:
            topic = find_item(read_json(topics_path, []), topic_id)
            existing = topic.get("study_order", {})
            fingerprint = study_order_key(topic)
            if existing.get("input_key") == fingerprint:
                return jsonify(topic=topic, reused=True)
            order = study_order(topic, model_config())
            with store_lock:
                topics = read_json(topics_path, [])
                current = find_item(topics, topic_id)
                if study_order_key(current) != fingerprint:
                    raise ServiceError("排序期间导图有更新，请重试。", 409)
                current["study_order"] = order
                current["revision"] += 1
                save_json(topics_path, topics)
        return jsonify(topic=current, reused=False)

    @app.get("/api/mail")
    def mail_list():
        _, events = catalog()
        public = [event for event in events if event["source_id"] != MAIL_SOURCE]
        notices = mail_notices()
        if request.args.get("sort") == "lecture":
            notices.sort(key=lambda row: ((row.get("schedule") or {}).get("starts_at") or "", row["last_received_at"]), reverse=True)
        else:
            notices.sort(key=lambda row: row["last_received_at"], reverse=True)
        return jsonify([
            {**notice, "related_lecture": related_lecture(notice["subject"], public)}
            for notice in notices
        ])

    @app.post("/api/mail/refresh-info")
    def refresh_mail_info():
        return jsonify(enrichment=fill_mail_info())

    @app.get("/api/mail/<notice_id>/images/<image_id>")
    def mail_image(notice_id, image_id):
        notice = find_notice(notice_id)
        image = next((item for item in (notice or {}).get("images", []) if item["id"] == image_id), None)
        if image is None:
            abort(404)
        return workspace_image(image_dir, image)

    @app.post("/api/mail/<notice_id>/lecture-info")
    def mail_lecture_info(notice_id):
        with generation_lock:
            notice = find_notice(notice_id)
            if not notice:
                raise ServiceError("找不到这封邮件。", 404)
            data = request.get_json(silent=True)
            config = model_config()
            notice, analyzed, error = analyze_mail(notice, config, retry=isinstance(data, dict) and data.get("retry_media") is True)
        return jsonify(notice=notice, analyzed=analyzed, analysis_error=error, model_configured=not cloud and bool(config[1]))

    @app.post("/api/mail/<notice_id>/schedule")
    def confirm_mail_schedule(notice_id):
        if cloud:
            raise ServiceError("公开站在本机规则中提取邮件日期。请核对邮件通知原文。", 409)
        with generation_lock:
            notice = find_notice(notice_id)
            if not notice:
                raise ServiceError("找不到这封邮件。", 404)
            notice_id = notice["id"]
            if notice["schedule"] or notice["schedule_checked"]:
                return jsonify(schedule=notice["schedule"], cached=True)
            endpoint, key, model, _ = model_config()
            if not key:
                raise ServiceError("配置模型 API Key 后可以识别这封邮件的活动日期。", 409)
            result = model_mail_schedule(endpoint, key, model, notice["notice_text"], notice["received_header"])
            with store_lock:
                checked = read_json(schedule_path, {})
                checked[notice_id] = result
                save_json(schedule_path, checked)
        return jsonify(schedule=result, cached=False)

    @app.post("/api/mail/import")
    def import_mail():
        file = request.files.get("mail")
        if not file or not file.filename or not file.filename.lower().endswith(".eml"):
            raise ServiceError("请选择一个 .eml 文件。", 400)
        raw = file.read(MAIL_MAX_BYTES + 1)
        if not raw or len(raw) > MAIL_MAX_BYTES:
            raise ServiceError("请选择大小在 8 MB 以内的邮件。", 400)
        notice = read_message(raw)
        if notice["subject"] == "无主题" and not notice["sender"]:
            raise ServiceError("这份文件未识别出可用的邮件头。", 400)
        if recalled_mail(notice["subject"], notice["notice_text"]):
            return jsonify(added=0, ignored=True)
        added = add_mail([notice])
        ai = fill_mail_info({notice["id"]}) if added else None
        return jsonify(added=added, enrichment=ai) if ai is not None else jsonify(added=added)

    @app.post("/api/mail/sync")
    def sync_mail():
        if cloud:
            raise ServiceError("请在邮件通知填写你自己的 QQ 邮箱和客户端授权码。", 409)
        address = os.getenv("LECTURE_QQ_ADDRESS", "").strip()
        code = os.getenv("LECTURE_QQ_IMAP_CODE", "").strip()
        if not address or not code:
            raise ServiceError("请在本地配置 QQ 邮箱地址和客户端授权码，再重启应用。", 409)
        notices = sync_qq(address, code, known_ids=known_mail_ids(), date_range=selected_mail_range())
        added = add_mail(notices)
        ai = fill_mail_info({notice["id"] for notice in notices}) if added else None
        result = {"matched": len(notices), "added": added}
        return jsonify({**result, "enrichment": ai} if ai is not None else result)

    @app.post("/api/mail/sustech/sync")
    def sync_campus_mail():
        if cloud:
            raise ServiceError("请在邮件通知填写你自己的南科大邮箱和客户端授权码。", 409)
        return jsonify(sync_campus(selected_mail_range()))

    def receive_connected_mail(connection, date_range):
        provider = sync_sustech if connection["provider"] == "sustech" else sync_qq
        notices = provider(connection["address"], connection["code"],
                           known_ids=known_mail_ids(), date_range=date_range)
        return {"added": add_mail(notices), "matched": len(notices)}

    def require_mail_account():
        if not connections or not session.get("account"):
            raise ServiceError("请登录后管理已连接的邮箱。", 401)

    def scheduler_keys():
        return os.getenv("QSTASH_CURRENT_SIGNING_KEY", ""), os.getenv("QSTASH_NEXT_SIGNING_KEY", "")

    @app.get("/api/mail/connections")
    def connected_mail():
        require_mail_account()
        return jsonify(connections=connections.public(), automatic_available=all(scheduler_keys()))

    @app.post("/api/mail/connections/<mailbox_id>")
    def update_mail_connection(mailbox_id):
        require_mail_account()
        data = topic_input()
        operation = data.get("operation")
        result = {}
        if operation == "sync":
            date_range = selected_mail_range()
            cloud.consume("imap:" + session["workspace"], 10)
            cloud.consume("site:imap", 80)
            result = connections.sync(mailbox_id, receive_connected_mail, date_range)
        elif operation == "automatic" and isinstance(data.get("enabled"), bool):
            if data["enabled"] and not all(scheduler_keys()):
                raise ServiceError("自动同步服务暂不可用。可以先手动同步。", 503)
            connections.set_automatic(mailbox_id, data["enabled"])
        elif operation == "disconnect":
            connections.disconnect(mailbox_id)
        else:
            raise ServiceError("请选择有效的邮箱操作。", 400)
        return jsonify(connections=connections.public(), **result)

    @app.post("/api/mail/automatic")
    def run_automatic_mail():
        keys = scheduler_keys()
        if not cloud or not all(keys):
            abort(404)
        from qstash import Receiver
        from qstash.errors import SignatureError

        try:
            Receiver(current_signing_key=keys[0], next_signing_key=keys[1]).verify(
                signature=request.headers.get("Upstash-Signature", ""),
                body=request.get_data(as_text=True), url=f"https://{request.host}{request.path}",
            )
        except (SignatureError, ValueError):
            abort(401)

        due = cloud.execute(["ZRANGEBYSCORE", MAIL_DUE_INDEX, "0", str(int(time.time())), "LIMIT", "0", "12"])

        def sync_workspace(workspace):
            with app.test_request_context():
                g.mail_worker_workspace = workspace
                g.storage_versions = {}
                count = 0
                for row in connections.read():
                    if row["automatic"] and row["next_sync_at"] <= time.time():
                        try:
                            count += connections.sync(row["id"], receive_connected_mail, automatic=True) is not None
                        except ServiceError:
                            continue  # A mailbox failure is recorded in the owner's workspace.
                return count

        with ThreadPoolExecutor(max_workers=4) as pool:
            return jsonify(synced=sum(pool.map(sync_workspace, due)))

    @app.post("/api/mail/connect")
    def connect_personal_mail():
        data = topic_input()
        account, address, code = (data.get(key) for key in ("provider", "address", "code"))
        domains = {"qq": ("qq.com", "foxmail.com"), "sustech": ("mail.sustech.edu.cn", "sustech.edu.cn")}
        if (not isinstance(account, str) or account not in domains or not isinstance(address, str)
                or not re.fullmatch(r"[A-Za-z0-9_.+\-]{1,70}@[A-Za-z0-9.\-]+", address.strip())
                or address.lower().strip().rsplit("@", 1)[1] not in domains[account]
                or not isinstance(code, str) or not 4 <= len(code.strip()) <= 160
                or "\n" in code or "\r" in code):
            raise ServiceError("请核对邮箱类型、完整地址和客户端授权码。", 400)
        remember = data.get("remember") is True and data.get("verify_only") is not True
        if remember:
            require_mail_account()
        if cloud:
            cloud.consume("imap:" + session["workspace"], 10)
            cloud.consume("site:imap", 80)
        provider = sync_sustech if account == "sustech" else sync_qq
        validate_only = data.get("verify_only") is True
        if validate_only:
            provider(address.strip(), code.strip(), check_only=True)
            return jsonify(connected=True)
        connection = {"provider": account, "address": address.strip(), "code": code.strip()}
        result = receive_connected_mail(connection, selected_mail_range())
        if remember:
            connections.remember(**connection, added=result["added"])
        return jsonify(connected=True, **result)

    return app


app = create_app()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action")
    serve = actions.add_parser("serve")
    serve.add_argument("--port", type=int, default=8768)
    update = actions.add_parser("sync")
    update.add_argument("--source", choices=["all", *SOURCES], default=BUSINESS_SOURCE)
    update.add_argument("--pages", type=int, choices=range(1, 7), default=3)
    update.add_argument("--details", type=int, choices=range(0, 61), default=30, metavar="0–60")
    actions.add_parser("check-model")
    actions.add_parser("check-campus-mail", help="验证南科大邮箱的只读 IMAP 登录")
    args = parser.parse_args()
    if args.action == "sync":
        selected = list(SOURCES) if args.source == "all" else [args.source]
        results = refresh_web_sources(ROOT, selected, args.pages, args.details)
        for result in results:
            if result["ok"]:
                print(f"{result['label']} · {result['pages']} 页 · 刷新 {result['refreshed_count']} 条 · 共 {result['total']} 条")
                for warning in result["warnings"]:
                    print(f"  {warning}")
            else:
                print(f"{result['label']} · 刷新失败，保留原数据 · {result['error']}")
        if not all(result["ok"] for result in results):
            return 1
    elif args.action == "check-model":
        key = os.getenv("DEEPSEEK_API_KEY", "").strip()
        if not key:
            parser.exit(1, "请先在 .env 中配置 DeepSeek API Key。\n")
        result = requests.get("https://api.deepseek.com/user/balance",
                              headers={"Authorization": f"Bearer {key}"}, timeout=12, allow_redirects=False)
        if result.status_code != 200:
            parser.exit(1, f"DeepSeek 返回 HTTP {result.status_code}。\n")
        if result.json().get("is_available"):
            print("DeepSeek API Key 已通过校验，账户余额可用。")
        else:
            parser.exit(1, "DeepSeek API Key 已通过校验，账户当前无可用余额。\n")
    elif args.action == "check-campus-mail":
        address, code = campus_credentials()
        if not address or not code:
            parser.exit(1, "请先在 .env 填写南科大邮箱地址和客户端专用密码。\n")
        try:
            sync_sustech(address, code, check_only=True)
        except ServiceError as error:
            parser.exit(1, f"{error}\n")
        print("南科大邮箱登录成功，已验证可只读打开收件箱。")
    else:
        app.extensions["start_campus_sync"]()
        app.run(host="127.0.0.1", port=getattr(args, "port", 8768), threaded=True)


if __name__ == "__main__":
    raise SystemExit(main())
