"""Extract and index lecture fields that can be grounded in source text."""

import re
from html import unescape
from urllib.parse import urlsplit

from lecture_discovery import TOPICS


ANNOUNCEMENT = r"(?:学术(?:活动|讲座|报告)(?:通知|预告)?|(?:讲座|报告|会议|活动|论坛)(?:通知|预告|报名|邀请|海报)|活动报名)"
SERIES = r"(?:第\s*)?[0-9一二三四五六七八九十百零〇两]+\s*[期讲届场]"
TOPIC_LABELS = r"讲题|题目|标题|主题|讲座题目|报告题目|报告题名|演讲题目|分享主题|讲座主题|报告主题|title|topic|talk title|lecture title|seminar title"
REGISTRATION_LABELS = r"报名(?:方式|链接|入口|须知)?|注册(?:方式|链接)|RSVP|registration(?: link| method)?|how to register"
TIME_LABELS = r"(?:举办|讲座|讲课|活动|报告|会议|开始|举行)时间|日期和时间|时间|date and time|date/time|time|when"
EMPTY_TOPIC = re.compile(rf"^(?:(?:[【\[〖][^】\]〗]+[】\]〗]\s*)+|[^：:｜|]{{0,85}}(?:{SERIES}|学术讲座|学术报告|学术论坛|系列论坛|系列讲座|学术沙龙|公开讲座)|(?:测试)?通知[\d一二三四五六七八九十]*)$", re.I)


def labeled_field(body, labels):
    match = re.search(
        rf"^[ \t]*(?:[#*]+[ \t]*|\d{{1,2}}[.、．][ \t]*)?"
        rf"(?:(?:【[ \t]*(?:{labels})[ \t]*】)[ \t]*[:：]?[ \t]*|"
        rf"(?:{labels})[ \t]*[:：][ \t]*)(?:\n[ \t]*)?([^\n]+)",
        body, re.I | re.M,
    )
    return match[1].strip(" *") if match else ""


def clean_topic(value):
    text = re.sub(r"\s+", " ", unescape(value)).strip()
    text = re.sub(r"^#{1,6}\s*|[ \t]+20\d{2}年\d{1,2}月\d{1,2}日$", "", text)
    while True:
        reduced = re.sub(rf"^(?:【|\[|〖){ANNOUNCEMENT}(?:】|\]|〗)\s*", "", text, flags=re.I)
        reduced = re.sub(rf"^{ANNOUNCEMENT}\s*[-—:：｜|·]\s*", "", reduced, flags=re.I)
        if text == reduced:
            break
        text = reduced
    text = re.sub(r"^[（(]\s*\d{1,2}月\d{1,2}日\s*[）)]\s*", "", text)
    text = re.sub(
        rf"^(?:[【\[〖][^】\]〗]{{0,75}}(?:讲|论坛|沙龙|{SERIES})[^】\]〗]*[】\]〗]\s*(?:[：:｜|·]\s*)?"
        rf"|[^：:｜|]{{0,65}}(?:{SERIES}|学术讲座|学术报告|主题讲座|专家讲坛)\s*(?:[：:｜|]|——)\s*)",
        "", text, count=1,
    )
    text = re.sub(r"^(?:[^：:｜|]{2,42}(?:教授|研究员|博士))\s*[—–-]{1,2}\s*", "", text)
    text = text.strip(" 　：:｜|*")
    if text.startswith("《") and text.endswith("》"):
        text = text[1:-1]
    if (not text or EMPTY_TOPIC.fullmatch(text) or re.match(r"^(?:\d{1,2}月\d{1,2}日|\d{1,2}/\d{1,2}|\d{1,2}:\d{2})", text)
            or len(text) > 180):
        return ""
    return text


def notice_topic(body):
    return clean_topic(labeled_field(body, TOPIC_LABELS))


def registration_text(body):
    value = labeled_field(body, REGISTRATION_LABELS)
    if not value:
        match = re.search(
            r"无需(?:提前)?(?:报名|注册)|(?:请|须|需)(?:提前)?(?:扫码|扫描海报|扫描二维码|点击[^，。\n]{1,20})(?:进行)?报名"
            r"|(?:请|须)于[^。\n]{1,85}(?:完成报名|报名|登记)",
            body, re.I,
        )
        value = match[0] if match else ""
    return clean_registration(value, body)


def clean_registration(value, source):
    if not value or value.strip(" 。.").casefold() in {"无", "未说明", "待定", "不详", "暂无", "not specified", "none", "n/a"}:
        return ""
    for match in re.finditer(r"https?://[^\s，。；<>]+", value, re.I):
        url = match[0].rstrip(").]")
        try:
            parts = urlsplit(url)
            if parts.scheme == "https" and parts.hostname and not parts.username and not parts.password and url in source:
                continue
        except ValueError:
            pass
        value = value.replace(match[0], "原公告中的报名入口")
    return value[:280]


SPECIAL_TERMS = (
    "心血管疾病", "心血管诊疗", "精准医学", "健康工程", "生物材料", "生物医学工程", "转化医学", "药物研发",
    "强化学习", "深度学习", "生成式人工智能", "开源社区", "团队绩效", "区块链", "孔多塞陪审团定理",
    "回归分析", "控制变量", "纵向数据", "高维混杂", "处理效应", "异质性", "分位数", "统计学习", "多模态数据",
    "案例研究", "贸易合规", "海关执法", "出口管制", "低空经济", "股票交易", "气候行动", "碳排放",
    "公司治理", "盈余管理", "信用评级", "信用风险", "区域经济", "颠覆性创新", "平台设计", "资源配置",
    "投资者", "信息披露", "消费者需求", "供应链金融", "数字经济", "交通数据", "智慧决策", "计算社会科学",
    "未来人居", "知识产权", "专利培育", "诊疗", "高维统计", "随机贴现因子", "绿色偏好", "减碳政策",
    "平台经济", "外卖平台", "餐饮评分", "概率时空场域", "行人交互", "车辆交互",
    "ESG", "credit ratings", "credit risk", "corporate governance", "generative AI", "firm valuation",
    "natural language processing", "statistical learning", "multimodal data", "precision medicine", "resource allocation",
    "earnings management", "consumer demand", "talent diffusion", "stock market", "reinforcement learning",
)
TERM_LIST = tuple(dict.fromkeys((*SPECIAL_TERMS, *(
    term for group in TOPICS.values() for label, aliases in group.items() for term in (label, *aliases)
))))
TERM_MAP = {term.casefold(): term for term in TERM_LIST}
TERM_RE = re.compile("|".join(
    (rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])" if term.isascii() else re.escape(term))
    for term in sorted(TERM_LIST, key=len, reverse=True)
), re.I)
TAG_STOP = {"讲座", "学术讲座", "报告", "活动", "seminar", "lecture", "研究", "发展", "通知", "不详", "无"}
ENGLISH_STOP = set("a an the and how from with of to for into on through via its in by when what why is are their that as between using evidence analysis study based".split())


def lecture_keywords(topic, body="", original_title="", existing=()):
    explicit = labeled_field(body, r"关键词|关键字|keywords?")
    tags = [*existing, *re.split(r"[，、,；;|]", explicit)]
    for source in (topic, original_title, body[:2400]):
        tags.extend(TERM_MAP[match[0].casefold()] for match in TERM_RE.finditer(source))
    # Source wording fills gaps for subjects outside the term list.
    if topic:
        phrases = re.split(r"\s*[：:，,。；;、与和及｜|]|——|\s+[—–-]+\s+", topic)
        for phrase in phrases:
            phrase = re.sub(r"^(?:面向|基于|关于|探讨|浅谈|从)", "", phrase).strip(" .!?？《》")
            if re.search(r"[\u4e00-\u9fff]", phrase) and 3 <= len(phrase) <= 16:
                tags.append(phrase)
        words = re.findall(r"[a-z][a-z0-9-]+", topic, re.I)
        tags.extend(word for word in words if len(word) >= 4 and word.casefold() not in ENGLISH_STOP)
    distinct = {}
    for raw in tags:
        tag = raw.strip(" #，,；;·")
        if 2 <= len(tag) <= 28 and tag.casefold() not in TAG_STOP:
            distinct.setdefault(tag.casefold(), tag)
    return list(distinct.values())[:5]
