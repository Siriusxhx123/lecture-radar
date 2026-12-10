"""Public website adapters for CUHK-Shenzhen, Shenzhen University and Tsinghua SIGS."""

import hashlib
import os
import re
import subprocess
import time
import unicodedata
from datetime import date, datetime
from urllib.parse import urljoin, urlsplit

import requests
from bs4 import BeautifulSoup

from lecture_discovery import SOURCES
from lecture_fields import TIME_LABELS, TOPIC_LABELS, clean_topic, labeled_field, notice_topic
from lecture_sources import ACAD_USER_AGENT, CST, DATE, now


CUHK = "cuhksz-sme"
SZU = "szu-economics"
SIGS = "tsinghua-sigs"
WECHAT = "mp.weixin.qq.com"
WECHAT_IMAGE_HOSTS = {"mmbiz.qpic.cn", "mmbiz.qlogo.cn"}
SZU_PROFESSIONAL = "https://eco.szu.edu.cn/zyssjyzx/zxdong_ta.htm"
SZU_LIHU = "https://lihu.szu.edu.cn/xwtz/xsjz.htm"
SZU_PART = re.compile(r"[（(]\s*第?[一二三四五六七八九十百零〇\d]+讲\s*[）)]\s*$")
RECAP = re.compile(r"活动回顾|讲座回顾|简讯[：:]|顺利举行|成功举行|成功举办|圆满结束|圆满落幕|圆满举行|顺利举办")
NON_EVENT = re.compile(r"招聘|提名申报|征稿|征文|招生|开放日|大赛|展览|奖学金|工作会议|会议纪要")
ACADEMIC = re.compile(r"讲座|论坛|讲堂|讲坛|报告|会议|研讨|沙龙|工作[坊营]|seminar|forum|workshop|conference|colloquium", re.I)
MONTH_DAY = re.compile(r"(\d{1,2})月(\d{1,2})日")
CLOCK = re.compile(r"(?<!\d)([01]?\d|2[0-3])\s*[:：]\s*([0-5]\d)(?!\d)")
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December")
MONTH_NAME = r"(?:" + "|".join(rf"{month[:3]}(?:{month[3:]})?" if len(month) > 3 else month for month in MONTHS) + r"|Sept)"
ENGLISH_DATE = re.compile(
    rf"\b(?:(?P<m1>{MONTH_NAME})\.?\s+(?P<d1>\d{{1,2}})|(?P<d2>\d{{1,2}})(?:st|nd|rd|th)?\s+(?P<m2>{MONTH_NAME})\.?)"
    r"(?:,?\s+(?P<year>20\d{2}))?\b", re.I,
)


def clean(value):
    return " ".join(value.replace("\u00a0", " ").split())


def node_text(root, selector):
    node = root.select_one(selector)
    return clean(node.get_text(" ", strip=True)) if node else ""


def https_url(base, href, hosts):
    if not href:
        return None
    parts = urlsplit(urljoin(base, href))
    if parts.scheme not in ("http", "https") or parts.netloc not in hosts:
        return None
    return parts._replace(scheme="https", fragment="").geturl()


def academic_poster(event, href):
    source = SOURCES.get(event.get("source_id"))
    if source is None or event["source_id"] not in {CUHK, SZU, SIGS}:
        return None
    index_url = source[2]
    hosts = {urlsplit(index_url).netloc}
    if event["source_id"] == SZU:
        hosts.add(urlsplit(SZU_LIHU).netloc)
    if urlsplit(event.get("source_url", "")).hostname == WECHAT:
        hosts |= WECHAT_IMAGE_HOSTS
    return https_url(index_url, href, hosts)


def fetch_html(session, url):
    try:
        response = session.get(url, timeout=(5, 9), allow_redirects=False)
        response.raise_for_status()
        if response.is_redirect:
            raise ValueError("来源返回了跳转。")
        content = response.content
    except requests.exceptions.SSLError:
        if urlsplit(url).hostname != "sme.cuhk.edu.cn":
            raise
        # On Windows the OS curl TLS stack can negotiate this school's server.
        try:
            content = subprocess.run(
                ["curl.exe" if os.name == "nt" else "curl", "--fail", "--silent", "--show-error",
                 "--proto", "=https", "--max-time", "10", url],
                capture_output=True, timeout=12, check=True,
            ).stdout
        except (OSError, subprocess.SubprocessError) as error:
            raise ValueError("港中大（深圳）官网 TLS 连接失败。") from error
    return BeautifulSoup(content.decode("utf-8-sig", errors="replace"), "html.parser")


def event_start(text, reference=None):
    text = re.sub(r"\s*([年月日])\s*", r"\1", text)
    exact = DATE.search(text)
    if exact:
        try:
            day = date(int(exact["year"]), int(exact["month"]), int(exact["day"]))
        except ValueError:
            return None
        clock = event_clock(text[exact.start():])
    else:
        match = MONTH_DAY.search(text)
        english = ENGLISH_DATE.search(text)
        if not match and not english:
            return None
        if match:
            month, day_number = int(match[1]), int(match[2])
            clock = event_clock(text[match.end():])
        else:
            month_name = english["m1"] or english["m2"]
            month = next(i for i, name in enumerate(MONTHS, 1) if name[:3].lower() == month_name[:3].lower())
            day_number = int(english["d1"] or english["d2"])
            clock = event_clock(text)
            if english["year"]:
                try:
                    return date_with_clock(date(int(english["year"]), month, day_number), clock)
                except ValueError:
                    return None
        if not reference:
            return None
        try:
            anchor = date.fromisoformat(reference[:10])
        except ValueError:
            return None
        choices = []
        for year in (anchor.year - 1, anchor.year, anchor.year + 1):
            try:
                choices.append(date(year, month, day_number))
            except ValueError:
                continue
        if not choices:
            return None
        day = min(choices, key=lambda item: abs(item - anchor))
        if abs((day - anchor).days) > 90:
            return None
    return date_with_clock(day, clock)


def event_clock(text):
    clock = CLOCK.search(text)
    if clock:
        hour = int(clock[1])
        suffix = re.match(r"\s*([ap])\.?m\.?", text[clock.end():], re.I)
        if suffix and 1 <= hour <= 12:
            hour = hour % 12 + (12 if suffix[1].lower() == "p" else 0)
        elif re.search(r"下午|晚上|晚间", text[:clock.start()]) and 1 <= hour < 12:
            hour += 12
        return hour, int(clock[2])
    return None


def date_with_clock(day, clock):
    if clock:
        return datetime(day.year, day.month, day.day, *clock, tzinfo=CST).isoformat(timespec="minutes")
    return day.isoformat()


def notice_time(body, reference=None):
    text = labeled_field(body, TIME_LABELS)
    if not text:
        unpunctuated = re.search(rf"^\s*(?:\d{{1,2}}[.、．]\s*)?(?:{TIME_LABELS})[ \t]+([^\n]+)", body, re.I | re.M)
        text = unpunctuated[1].strip() if unpunctuated else ""
    date_text = labeled_field(body, r"讲座日期|活动日期|报告日期|日期|date")
    if date_text and (not text or not (DATE.search(text) or MONTH_DAY.search(text) or ENGLISH_DATE.search(text))):
        text = " ".join(filter(None, (date_text, text)))
    if not text:
        # A single announcement sentence often supplies the date in WeChat text.
        sentences = re.split(r"[。！？\n]", body)
        text = next((line for line in sentences
                     if re.search(r"(?:讲座|报告|论坛|活动|研讨会)\s*(?:定于|将于|拟于)|(?:定于|将于|拟于).{0,75}(?:举行|举办|开讲|开幕)", line)
                     and not re.search(r"报名|注册|截止|往期|上期", line)
                     and (DATE.search(line) or MONTH_DAY.search(line))), "")
    # Preserve the event time if the same line continues with a registration deadline.
    text = re.split(r"报名截止|注册截止|报名时间|registration deadline|rsvp by", text, maxsplit=1, flags=re.I)[0].strip(" ，,；;")
    if len(list(DATE.finditer(text))) > 1:
        return None, ""
    starts = event_start(text, reference)
    if starts and re.search(r"签到|入场|check[ -]?in|doors open", text, re.I):
        starts = starts[:10]
    return starts, text


def event_type(title, source_id):
    if source_id == CUHK:
        return "学术讲座"
    for pattern, label in ((r"会议|conference", "学术会议"), (r"论坛|forum", "学术论坛"),
                           (r"研讨|工作坊|workshop", "研讨会"), (r"讲座|讲堂|讲坛|报告|seminar", "学术讲座")):
        if re.search(pattern, title, re.I):
            return label
    return "学术活动"


def parse_listing(source_id, document, url):
    selectors = {CUHK: (".list-item", ".title a[href]"), SZU: (".lt16 > li", "a:has(.l1)"),
                 SIGS: (".news_wz", ".news_title a[href]")}
    host = urlsplit(url).netloc
    row_selector, link_selector = selectors[source_id]
    rows = document.select(row_selector)
    events = []
    for row in rows:
        link = row.select_one(link_selector)
        if link is None:
            continue
        detail = https_url(url, link.get("href"), {host, WECHAT} if source_id != CUHK else {host})
        if not detail or detail == url:
            continue
        title = node_text(link, ".l1") if source_id == SZU else clean(link.get_text(" ", strip=True))
        if not title or RECAP.search(title) or NON_EVENT.search(title) or source_id == SIGS and not ACADEMIC.search(title):
            continue
        published = node_text(row, ".h6s1, .news_date")
        publication = DATE.fullmatch(published)
        if publication:
            published = event_start(published) or ""
        else:
            published = ""
        time_text = node_text(row, ".time") if source_id == CUHK else ""
        if source_id == SIGS:
            prefix = re.match(r"^[（(]\s*\d{1,2}月\d{1,2}日\s*[）)]", title)
            full = DATE.search(title)
            time_text = full[0] if full else prefix[0] if prefix else ""
        path = urlsplit(detail).path
        if source_id == CUHK and not re.fullmatch(r"/(?:zh-hans/)?event/\d+", path):
            continue
        official_id = re.search(r"(?:/event/|/info/\d+/|a)(\d+)(?:/page\.htm|\.htm)?$", path)
        key = official_id[1] if official_id and urlsplit(detail).hostname != WECHAT else hashlib.sha256(detail.encode()).hexdigest()[:14]
        events.append({
            "id": f"{source_id}-{key}", "title": title, "source_url": detail,
            "event_type": event_type(title, source_id), "published_on": published,
            "time_text": time_text, "starts_at": event_start(time_text, published or None),
            "location": node_text(row, ".place") if source_id == CUHK else "",
            "detail_status": "external" if urlsplit(detail).hostname == WECHAT else "listed",
        })
    next_link = document.select_one('a[rel="next"]') if source_id == CUHK else next(
        (link for link in document.select("a[href]") if link.get_text(strip=True) in {"下页", "下一页>>"}), None,
    )
    return events, https_url(url, next_link.get("href"), {host}) if next_link else None, bool(rows)


def inline_text(element):
    value = clean(element.get_text(" ", strip=True))
    value = re.sub(r"(?<=\d)\s+(?=[年月日])|(?<=[年月])\s+(?=\d)", "", value)
    value = re.sub(r"(?<!\d)([012])\s+(\d)\s*[:：]\s*([0-5]\d)(?!\d)", r"\1\2:\3", value)
    return re.sub(r"(?<=\d)\s*[:：]\s*(?=\d{2})", ":", value)


def parse_event_detail(document, event, source_id):
    selectors = {CUHK: "article.node--type-event .field-body", SZU: "#vsb_content, .v_news_content",
                 SIGS: ".wp_articlecontent"}
    wechat = urlsplit(event["source_url"]).hostname == WECHAT
    body = document.select_one("#js_content" if wechat else selectors[source_id])
    if body is None:
        raise ValueError("官网详情格式未识别。")
    for element in body.select("script,style"):
        element.decompose()
    fields, table, paragraphs = {}, [], []
    for row in body.select("tr"):
        cells = row.find_all(["th", "td"], recursive=False)
        if len(cells) == 2:
            label, value = inline_text(cells[0]), inline_text(cells[1])
            if label and value:
                fields[label.casefold()] = value
                table.append({"label": label[:100], "value": value[:2600]})
    blocks = ("p", "li", "div", "section", "blockquote", "h2", "h3", "h4")
    for element in body.find_all(blocks):
        if element.find_parent("table") or element.find(blocks):
            continue
        value = inline_text(element)
        if value:
            paragraphs.append(value)
        parts = re.split(r"[:：]", value, maxsplit=1)
        if len(parts) == 2 and len(parts[0]) <= 16:
            fields.setdefault(parts[0].strip().casefold(), parts[1].strip())
    if not table and not paragraphs and inline_text(body):
        paragraphs.append(inline_text(body))
    for anchor in body.select("a[href]"):
        label = inline_text(anchor)
        if not re.search(r"报名|注册|\bregister\b|\brsvp\b", label, re.I):
            continue
        try:
            url = urljoin(event["source_url"], anchor["href"])
            parts = urlsplit(url)
        except ValueError:
            continue
        if parts.scheme == "https" and parts.hostname and not parts.username and not parts.password:
            table.append({"label": "报名链接", "value": url})

    def field(*labels):
        return next((fields[label] for label in labels if fields.get(label)), "")

    notice_text = "\n".join([*(f"{row['label']}：{row['value']}" for row in table), *paragraphs])[:6500]
    starts, time_text = notice_time(notice_text, event.get("published_on") or None)
    if source_id == CUHK and len(event.get("starts_at") or "") > 10:
        starts, time_text = event["starts_at"], event["time_text"]
        for row in table:
            if row["label"] in {"日期和时间", "讲座时间", "时间"}:
                row["value"] = time_text
    if starts and event.get("starts_at") and len(starts) == 10 and event["starts_at"].startswith(starts):
        starts = event["starts_at"]
        time_text = event["time_text"]
    host = urlsplit(event["source_url"]).netloc
    hosts = WECHAT_IMAGE_HOSTS | {WECHAT} if wechat else {host}
    posters = list(dict.fromkeys(filter(None, (
        https_url(event["source_url"], image.get("data-src") or image.get("data-original") or image.get("src"), hosts)
        for image in body.select("img")
    ))))[:5]
    result = {
        "notice_text": notice_text,
        "notice_fields": table[:16], "notice_paragraphs": [line[:1600] for line in paragraphs[:32]], "poster_urls": posters,
        "detail_fetched": True, "detail_status": "read",
        "speaker": field("主讲人", "主讲嘉宾", "报告人", "演讲人", "讲者", "speaker"),
        "location": field("讲座地点", "活动地点", "报告地点", "会议地点", "地点", "venue", "location"),
        "organizer": field("邀请人", "主办单位", "主办方", "主办", "host", "organizer"),
    }
    if starts:
        result.update(starts_at=starts, time_text=time_text)
    if source_id == CUHK:
        signs = document.select("article .page-signs span")
        if len(signs) > 1:
            result["discipline"] = clean(signs[1].get_text(" ", strip=True))
    return result


def read_wechat_article(session, event, source_id):
    response = session.get(event["source_url"], timeout=(4, 8), allow_redirects=False)
    if response.is_redirect:
        location = urlsplit(response.headers.get("Location", ""))
        if "captcha" in location.path.lower() or "verify" in location.path.lower():
            return {"detail_status": "external_blocked"}
        return {"detail_status": "external"}
    response.raise_for_status()
    document = BeautifulSoup(response.content, "html.parser")
    if not document.select_one("#js_content"):
        challenge = document.select_one("#js_verify, .weui-msg") or "异常访问" in document.get_text()
        return {"detail_status": "external_blocked" if challenge else "external"}
    detail = parse_event_detail(document, event, source_id)
    heading = node_text(document, "#activity-name")
    if heading:
        detail["article_title"] = heading[:350]
    return detail if detail["notice_text"] or detail["poster_urls"] else {"detail_status": "external"}


def parse_lihu_listing(document, url):
    rows = document.select("ul.picture2 > li > a[href]")
    events = []
    host = urlsplit(SZU_LIHU).netloc
    for link in rows:
        title = node_text(link, ".title")
        intro = node_text(link, ".info")
        related = (re.search(r"明德书院|经济学院|证券市场前沿与实务", title) or
                   re.search(r"讲座地点[：:]\s*(?:经院叶宇筠楼|(?:丽湖校区\s*)?明德楼)", intro))
        if not related or RECAP.search(title) or NON_EVENT.search(title):
            continue
        detail = https_url(url, link["href"], {host})
        match = re.fullmatch(r"/info/\d+/(\d+)\.htm", urlsplit(detail or "").path)
        if match:
            events.append({"id": f"{SZU}-lihu-{match[1]}", "source_url": detail, "title": title,
                           "published_on": event_start(node_text(link, ".date")) or "",
                           "event_type": event_type(title, SZU), "detail_status": "listed"})
    next_link = document.select_one(".p_next a[href]")
    return events, https_url(url, next_link["href"], {host}) if next_link else None, bool(rows)


def professional_sessions(event):
    """Read date/venue pairs and split an announcement with explicitly paired topics."""
    lines = event.get("notice_paragraphs", [])
    schedule_index = next((i for i, line in enumerate(lines) if re.match(r"^时间地点\s*[：:]", line)), None)
    if schedule_index is None:
        return [event]
    time_lines = [re.split(r"[：:]", lines[schedule_index], maxsplit=1)[1].strip()]
    for line in lines[schedule_index + 1:]:
        if not re.match(r"^20\d{2}|^\d{1,2}月", line):
            break
        time_lines.append(line)
    sessions = []
    for text in re.split(r"[；;]", "；".join(time_lines)):
        text = text.strip()
        starts = event_start(text, event.get("published_on"))
        clock = list(CLOCK.finditer(text))
        if not starts and sessions and clock:
            starts = event_start(f"{sessions[-1][0][:10]} {text}")
        if not starts:
            continue
        time_text = SZU_PART.sub("", text[:clock[-1].end()] if clock else text)
        venue = SZU_PART.sub("", text[clock[-1].end():]).strip(" ，,；;") if clock else ""
        sessions.append((starts, time_text, venue))
    if len(sessions) <= 1:
        if sessions:
            starts, time_text, venue = sessions[0]
            event.update(starts_at=starts, time_text=time_text, location=venue or event.get("location"))
        return [event]
    topic_index = next((i for i, line in enumerate(lines) if re.match(rf"^(?:{TOPIC_LABELS})\s*[：:]", line)), None)
    topics = re.split(r"[；;]", re.split(r"[：:]", lines[topic_index], 1)[1]) if topic_index is not None else []
    if len(topics) == 1 and SZU_PART.search(topics[0]) and topic_index is not None:
        for line in lines[topic_index + 1:]:
            if not SZU_PART.search(line):
                break
            topics.append(line)
    if len(topics) != len(sessions):
        return [{**event, "starts_at": None, "time_text": "；".join(item[1] for item in sessions),
                 "multiple_sessions": True}]
    return [
        {**event, "id": f"{event['id']}-{index}", "topic_title": clean_topic(SZU_PART.sub("", topic).strip()),
         "starts_at": starts, "time_text": time_text, "location": venue,
         "notice_text": f"讲座题目：{SZU_PART.sub('', topic).strip()}\n讲座时间：{time_text}\n地点：{venue}\n讲者：{event.get('speaker') or ''}\n\n{event['notice_text']}"}
        for index, (topic, (starts, time_text, venue)) in enumerate(zip(topics, sessions), start=1)
    ]


def fetch_szu_public_notices(session, pages, detail_limit):
    notices, warnings = [], []
    if not detail_limit:
        return notices, warnings
    for name, start in (("专业硕士教育中心", SZU_PROFESSIONAL), ("丽湖校区学术讲座", SZU_LIHU)):
        url, candidates = start, []
        for _ in range(pages):
            try:
                document = fetch_html(session, url)
                found, next_url, ok = (parse_listing(SZU, document, url) if start == SZU_PROFESSIONAL
                                       else parse_lihu_listing(document, url))
                if not ok:
                    raise ValueError("列表结构未识别")
            except (ValueError, requests.RequestException):
                warnings.append(f"深大{name}列表暂不可读")
                break
            candidates.extend(event for event in found if (start == SZU_LIHU or ACADEMIC.search(event["title"])) and
                              urlsplit(event["source_url"]).netloc == urlsplit(start).netloc)
            if not next_url or next_url == url:
                break
            url = next_url
        for event in list({event["id"]: event for event in candidates}.values())[:detail_limit]:
            try:
                event.update(parse_event_detail(fetch_html(session, event["source_url"]), event, SZU))
            except (ValueError, requests.RequestException):
                warnings.append(f"深大{name}详情暂不可读 · {event['id']}")
                continue
            if not event.get("notice_text") and not event.get("poster_urls"):
                continue
            economic = start == SZU_PROFESSIONAL or any(
                line in {"经济学院", "深圳大学经济学院"} for line in event.get("notice_paragraphs", [])
            )
            organizer = "深圳大学经济学院" if economic else "深圳大学明德书院" if "明德书院" in event["title"] else ""
            event.update(szu_channel=name, organizer=event.get("organizer") or organizer,
                         topic_title=notice_topic(event.get("notice_text", "")))
            notices.extend(professional_sessions(event) if start == SZU_PROFESSIONAL else [event])
    return notices, warnings


def merge_szu_public_notices(records, saved, notices):
    def title_key(title):
        return re.sub(r"[^\w\u4e00-\u9fff]", "", unicodedata.normalize("NFKC", clean_topic(title)).casefold())

    def near_date(left, right):
        try:
            return abs((date.fromisoformat(left["published_on"]) - date.fromisoformat(right["published_on"])).days) <= 14
        except (ValueError, KeyError, TypeError):
            return False

    for notice in notices:
        key = title_key(notice.get("topic_title") or notice["title"])
        matches = [
            row for row in {**saved, **records}.values()
            if urlsplit(row["source_url"]).hostname == WECHAT and len(key) >= 9
            and title_key(row.get("topic_title") or row["title"]) == key and near_date(row, notice)
            and (not row.get("starts_at") or not notice.get("starts_at") or row["starts_at"][:10] == notice["starts_at"][:10])
        ]
        if len(matches) == 1:
            original = matches[0]
            records[original["id"]] = {**original, **{field: value for field, value in notice.items() if value},
                                       "id": original["id"], "title": original["title"], "source_url": original["source_url"],
                                       "source_evidence_url": notice["source_url"], "published_on": original["published_on"]}
        else:
            records[notice["id"]] = {**saved.get(notice["id"], {}), **notice}


def collect_academic(source_id, pages, detail_limit, previous=()):
    url = SOURCES[source_id][2]
    records = {}
    saved = {event["id"]: event for event in previous}
    warnings, fetched_pages = [], 0
    with requests.Session() as session:
        session.headers["User-Agent"] = ACAD_USER_AGENT
        page_url = url
        while page_url and fetched_pages < pages:
            try:
                found, following, recognized = parse_listing(source_id, fetch_html(session, page_url), page_url)
                if not recognized:
                    raise ValueError("列表结构未识别。")
            except (ValueError, requests.RequestException):
                if not fetched_pages and source_id != SZU:
                    raise
                warnings.append(f"第 {fetched_pages + 1} 页暂不可读。")
                break
            for event in found:
                old = saved.get(event["id"], {})
                merged = {**event, **old}
                merged.update(title=event["title"], source_url=event["source_url"], event_type=event["event_type"])
                if event["published_on"]:
                    merged["published_on"] = event["published_on"]
                listed_start = event.get("starts_at")
                old_start = old.get("starts_at") or ""
                if listed_start and (len(listed_start) > 10 or listed_start != old_start[:10]):
                    merged.update(starts_at=listed_start, time_text=event["time_text"])
                records[event["id"]] = merged
            fetched_pages += 1
            page_url = following if following != page_url else None
            time.sleep(0.15)
        native = [event for event in records.values() if urlsplit(event["source_url"]).hostname != WECHAT]
        for event in native[:detail_limit]:
            try:
                detail = parse_event_detail(fetch_html(session, event["source_url"]), event, source_id)
                event.update({key: value for key, value in detail.items() if value or key in {"detail_fetched", "detail_status"}})
            except (ValueError, requests.RequestException):
                warnings.append(f"详情暂不可读 · {event['id']}")
            time.sleep(0.15)
        if source_id == SZU:
            notices, extra_warnings = fetch_szu_public_notices(session, pages, detail_limit)
            warnings.extend(extra_warnings)
            merge_szu_public_notices(records, saved, notices)
        if not records:
            raise ValueError("官网没有返回可识别的学术活动。")
        external = [event for event in records.values() if urlsplit(event["source_url"]).hostname == WECHAT]
        external.sort(key=lambda event: (event.get("detail_fetched", False), event.get("push_checked_at", "")))
        for event in external[:min(detail_limit, 4)]:
            if event.get("source_evidence_url"):
                continue
            try:
                detail = read_wechat_article(session, event, source_id)
                if detail.get("detail_fetched") or not event.get("detail_fetched"):
                    event.update(detail)
            except requests.RequestException:
                pass
            event["push_checked_at"] = now()
    return {"source": url, "fetched_at": now(), "pages": fetched_pages, "refreshed_count": len(records), "warnings": warnings,
            "events": sorted({**saved, **records}.values(), key=lambda event: event.get("starts_at") or event.get("published_on") or "", reverse=True)}
