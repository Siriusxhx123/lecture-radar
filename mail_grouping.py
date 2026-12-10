"""Group copies of one notice while preserving distinct sessions and original records."""

import re
import unicodedata
from collections import defaultdict

from lecture_services import labeled_mail_field, mail_received_at


FORWARD_PREFIX = re.compile(r"^\s*(?:\[\s*(?:fwd?|re|转发|回复|external|外部邮件)\s*\]|"
                            r"【\s*(?:转发|回复|外部邮件)\s*】|(?:fwd?|re|转发|回复|fw)\s*[:：])\s*", re.I)
FORWARD_HEADER = re.compile(r"^\s*(?:[- ]*(?:原始邮件|转发邮件|forwarded message|original message)[- ]*|"
                            r"(?:发件人|发送时间|发送日期|收件人|抄送|主题|from|sent|to|cc|subject)\s*[:：].*)$", re.I)


def comparable(value):
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", value).casefold())


def subject_key(value):
    while match := FORWARD_PREFIX.match(value):
        value = value[match.end():]
    return comparable(value)


def fingerprint(notice):
    body = notice["notice_text"]
    contents = comparable("\n".join(line for line in body.splitlines() if not FORWARD_HEADER.match(line)))
    when = (notice.get("schedule") or {}).get("starts_at") or ""
    place = comparable((notice.get("lecture_info") or {}).get("location") or
                       labeled_mail_field(body, r"地点|讲座地点|活动地点|报告地点|venue|location"))
    return contents, when, place


def same_session(left, right):
    text_a, time_a, location_a = left
    text_b, time_b, location_b = right
    if time_a and time_b:
        if time_a[:10] != time_b[:10] or len(time_a) > 10 and len(time_b) > 10 and time_a[:16] != time_b[:16]:
            return False
    if location_a and location_b and location_a not in location_b and location_b not in location_a:
        return False
    if len(text_a) >= 22 and text_a == text_b:
        return True
    short, long = sorted((text_a, text_b), key=len)
    if len(short) >= 85 and short in long:
        return True
    return len(time_a) > 10 and len(time_b) > 10 and time_a[:16] == time_b[:16] and bool(location_a and location_b)


def group_notices(notices):
    """Use the earliest stored copy as the stable ID and retain media from each copy."""
    by_title, groups = defaultdict(list), []
    for notice in reversed(notices):
        subject = subject_key(notice["subject"])
        features = fingerprint(notice)
        match = next((group for group in by_title[subject] if len(subject) >= 7 and
                      all(same_session(features, known) for _, known in group)), None)
        if match is None:
            match = []
            groups.append(match)
            by_title[subject].append(match)
        match.append((notice, features))
    merged = []
    for group in groups:
        originals = [notice for notice, _ in group]
        first = originals[0]
        richest = max(originals, key=lambda row: len(row["notice_text"]))
        latest = originals[-1]
        best_dates = sorted((row["schedule"] for row in originals if row.get("schedule")),
                            key=lambda value: len(value["starts_at"]), reverse=True)
        images = {image["id"]: image for row in originals for image in row.get("images", [])}
        urls = list(dict.fromkeys(url for row in originals for url in row.get("image_urls", [])))
        recognized = next((row for row in originals if row.get("presentation_ready")), None)
        model_info = recognized["lecture_info"] if recognized else next((row["lecture_info"] for row in originals if row.get("lecture_info")), {})
        merged.append({**first, "notice_text": richest["notice_text"], "schedule": best_dates[0] if best_dates else None,
                       "lecture_info": model_info, "presentation_ready": bool(recognized),
                       "images": list(images.values()), "image_urls": urls,
                       "copy_ids": [row["id"] for row in originals], "copy_count": len(originals),
                       "last_imported_at": latest.get("imported_at"),
                       "last_received_at": max((mail_received_at(row) for row in originals), default=""),
                       "media_unavailable": any(row.get("media_unavailable") for row in originals) and not images})
    return sorted(merged, key=lambda row: row.get("last_imported_at") or "", reverse=True)
