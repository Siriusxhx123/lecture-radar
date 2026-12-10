"""Public lecture collection and paper lookup."""

import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urljoin, urlsplit

import requests
from bs4 import BeautifulSoup

CST = timezone(timedelta(hours=8))
HOST = "business.sustech.edu.cn"
INDEX_URL = f"https://{HOST}/web/academic_lecture.php"
DATE = re.compile(r"(?P<year>\d{4})[-/.年](?P<month>\d{1,2})[-/.月](?P<day>\d{1,2})日?(?:\s+(?P<hour>\d{1,2})[:：](?P<minute>\d{2}))?")
ACAD_USER_AGENT = "SUSTech-Lecture-Prep/0.1 (student project; public lecture notices)"


def now():
    return datetime.now(CST).isoformat(timespec="seconds")


def timestamp(value):
    match = DATE.search(value)
    if not match:
        return None
    fields = {key: int(value or 0) for key, value in match.groupdict().items()}
    try:
        dt = datetime(**fields, tzinfo=CST)
    except ValueError:
        return None
    return dt.isoformat(timespec="minutes") if match["hour"] else dt.date().isoformat()


def official_asset(url, prefix):
    if not url:
        return None
    candidate = urlsplit(urljoin(INDEX_URL, url))
    if candidate.netloc == HOST and candidate.scheme in {"http", "https"} and candidate.path.startswith(prefix):
        return candidate._replace(scheme="https", fragment="").geturl()
    return None


def html(session, url):
    response = session.get(url, timeout=(5, 12), allow_redirects=False)
    if response.is_redirect:
        raise ValueError("学校网站返回了跳转，原数据已保留。")
    response.raise_for_status()
    return BeautifulSoup(response.content.decode("utf-8-sig"), "html.parser")


def parse_list(soup):
    events = []
    for entry in soup.select(".lecture_box .lecture_detail"):
        title, link = entry.select_one(".lecture_title"), entry.select_one("a[href]")
        if not title or not link:
            continue
        detail_url = official_asset(link["href"], "/web/academicl_detail.php")
        if not detail_url:
            continue
        lecture_id = parse_qs(urlsplit(detail_url).query).get("id", [""])[0]
        if not re.fullmatch(r"[0-9]+", lecture_id):
            continue
        fields = {}
        for paragraph in entry.find_all("p", recursive=False):
            field = re.split(r"[:：]", paragraph.get_text(" ", strip=True), maxsplit=1)
            if len(field) == 2:
                fields[field[0].strip()] = field[1].strip()
        poster = entry.parent.select_one(".lecture_img img")
        events.append({
            "id": f"business-{lecture_id}",
            "source_url": detail_url,
            "title": title.get_text(" ", strip=True),
            "speaker": fields.get("讲座嘉宾", fields.get("演讲人", "")),
            "organizer": fields.get("邀请人", ""),
            "time_text": fields.get("时间", ""),
            "starts_at": timestamp(fields.get("时间", "")),
            "location": fields.get("地点", ""),
            "thumbnail_url": official_asset(poster.get("src"), "/userfiles/") if poster else None,
        })
    return events


def parse_detail(soup):
    body = soup.select_one(".recruit_detail")
    if not body:
        raise ValueError("讲座详情页结构有变化。")
    title, date = body.select_one(".detail_title"), body.select_one(".detail_date")
    published_on = date.get_text(strip=True) if date else ""
    images = [official_asset(image.get("src"), "/userfiles/") for image in body.select("img[src]")]
    for heading in (title, date, *body.select("script,style")):
        if heading:
            heading.decompose()
    return {
        "detail_fetched": True,
        "published_on": published_on,
        "notice_text": body.get_text(" ", strip=True)[:6000],
        "poster_urls": list(dict.fromkeys(image for image in images if image))[:5],
    }


def collect(pages=3, detail_limit=30, previous=()):
    previous_by_id = {item["id"]: item for item in previous}
    records = {}
    warnings = []
    with requests.Session() as session:
        session.headers["User-Agent"] = ACAD_USER_AGENT
        for number in range(1, pages + 1):
            time.sleep(0.18)
            url = INDEX_URL if number == 1 else f"{INDEX_URL}?page={number}"
            page = parse_list(html(session, url))
            if not page:
                raise ValueError(f"第 {number} 页未发现可识别的讲座条目，已保留原快照。")
            for event in page:
                records[event["id"]] = {**previous_by_id.get(event["id"], {}), **event}
        for event in list(records.values())[:detail_limit]:
            time.sleep(0.26)
            try:
                event.update(parse_detail(html(session, event["source_url"])))
            except (requests.RequestException, ValueError):
                warnings.append(f"详情暂不可读 · {event['id']}")
    merged = {**previous_by_id, **records}
    return {
        "source": INDEX_URL,
        "fetched_at": now(),
        "pages": pages,
        "refreshed_count": len(records),
        "events": sorted(merged.values(), key=lambda row: row.get("starts_at") or "", reverse=True),
        "warnings": warnings,
    }


def title_terms(title):
    common = {"the", "of", "for", "a", "an", "on", "in", "and", "with", "to", "from", "under", "based"}
    english = set(re.findall(r"[a-z]{2,}", title.casefold())) - common
    chinese = {
        part[i:i + 2] for part in re.findall(r"[\u4e00-\u9fff]+", title) for i in range(len(part) - 1)
    }
    return english | chinese


def paper_score(title, topic_words):
    overlap = len(title_terms(title) & topic_words)
    return overlap if overlap >= max(2, len(topic_words) * 0.18) else 0


def find_papers(event, terms):
    """Search by the talk title first, then prioritize relevant, real DOI records."""
    query = (event.get("topic_title") or event["title"])[:200]
    topic_words = title_terms(query)
    response = requests.get(
        "https://api.crossref.org/works",
        params={"query.title": query, "rows": 14, "select": "DOI,title,author,published,abstract"},
        headers={"User-Agent": ACAD_USER_AGENT},
        timeout=(5, 13),
    )
    response.raise_for_status()
    ranked = []
    for work in response.json()["message"]["items"]:
        doi = work.get("DOI", "")
        titles = work.get("title", [])
        if not titles or not re.fullmatch(r"10\.\d{4,9}/\S+", doi):
            continue
        title = titles[0]
        score = paper_score(title, topic_words)
        if not score:
            continue
        authors = [
            " ".join(part for part in (author.get("given"), author.get("family")) if part)
            for author in work.get("author", [])[:4]
        ]
        year_parts = work.get("published", {}).get("date-parts", [[None]])
        research_matches = sum(term.casefold() in title.casefold() for term in terms)
        ranked.append((score, research_matches, {
            "title": title,
            "authors": "、".join(filter(None, authors)),
            "year": year_parts[0][0] if year_parts and year_parts[0] else None,
            "url": f"https://doi.org/{doi}",
            "abstract": BeautifulSoup(work.get("abstract") or "", "html.parser").get_text(" ", strip=True)[:1300],
        }))
    ordered = sorted(ranked, key=lambda entry: entry[:2], reverse=True)[:5]
    return [{"id": f"P{index}", **entry[2]} for index, entry in enumerate(ordered, 1)]
