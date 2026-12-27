"""MoviePilot V2 站点做种汇总字段补读。"""
import re
from decimal import Decimal
from functools import wraps
from threading import RLock

from lxml import etree

_lock = RLock()


def read_summary(text):
    """只读当前做种和做种大小，保种上传属于累计流量。"""
    root = etree.HTML(text) if text else None
    if root is None:
        return None, None
    icons = root.xpath('//img[@title="当前做种" or @alt="Torrents seeding"]')
    cells = root.xpath('//td[normalize-space(.)="做种大小"]/following-sibling::td[1]')
    count = size = None
    if len(icons) == 1:
        match = re.fullmatch(r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)", (icons[0].tail or "").strip())
        if match:
            count = int(match[0].replace(",", ""))
    if len(cells) == 1:
        value = "".join(cells[0].itertext()).strip()
        match = re.fullmatch(r"([0-9]+(?:[.][0-9]+)?)\s*([KMGTPE])I?B", value.upper())
        if match:
            size = int(Decimal(match[1]) * 1024 ** (" KMGTPE".index(match[2])))
    return count, size


SUMMARY_HOSTS = {"hdtime.org", "www.qingwapt.com", "cspt.top", "ubits.club", "zmpt.cc", "crabpt.vip", "azusa.wiki",
                 "carpt.net", "pt.hdclone.top", "pt.luckpt.de", "www.tangpt.top"}
CAT = {"pterclub.net", "www.pterclub.net"}
HOSTS = SUMMARY_HOSTS | CAT | {"www.haidan.cc", "hdarea.club"}


def read_list(text, host):
    """仅读取做种响应顶部的合计。海胆必须整表行数吻合才汇总。"""
    if not isinstance(text, str) or not text:
        return None, None
    root = etree.HTML(text)
    if root is None or root.xpath('//input[@type="password"]'):
        return None, None
    prefix = " ".join(root.xpath('//text()[not(ancestor::script or ancestor::style)]'))[:500]
    match = re.search(r"(?<![\d,])(\d{1,3}(?:,\d{3})+|\d+)\s*条记录\s*[|｜]\s*总大小\s*[:：]\s*"
                      r"(\d+(?:\.\d+)?)\s*([KMGTPE])I?B\b", prefix, re.I)
    if match and host in SUMMARY_HOSTS:
        return int(match[1].replace(",", "")), int(Decimal(match[2]) * 1024 ** " KMGTPE".index(match[3].upper()))
    if host == "www.haidan.cc":
        count = re.search(r"(\d+)\s*条记录", prefix)
        for table in root.xpath('//table[.//img[@alt="size"]]'):
            rows = table.xpath('./tr|./tbody/tr|./thead/tr')
            if not count or len(rows) != int(count[1]) + 1:
                continue
            cols = rows[0].xpath('./td[.//img[@alt="size"]]|./th[.//img[@alt="size"]]')
            if len(cols) != 1:
                continue
            index = len(cols[0].xpath('preceding-sibling::*'))
            total = Decimal(0)
            for row in rows[1:]:
                cells = row.xpath('./td')
                if len(cells) <= index:
                    return None, None
                size = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([KMGTPE])I?B",
                                    "".join(cells[index].itertext()).strip(), re.I)
                if not size:
                    return None, None
                total += Decimal(size[1]) * 1024 ** " KMGTPE".index(size[2].upper())
            return int(count[1]), int(total)
    return None, None


def install(parser, log):
    """使用已有响应；不另发请求，不修改站点凭据或历史记录。"""
    with _lock:
        original = parser._parse_user_detail_info
        if getattr(original, "_site_stat_summary", False):
            return None
        page = parser._parse_user_torrent_seeding_info
        pages = parser._parse_seeding_pages
        inherited = "_parse_seeding_pages" not in vars(parser)

        def host(obj):
            return (getattr(obj, "_site_domain", "") or "").lower()

        @wraps(original)
        def detail(obj, html_text):
            result = original(obj, html_text)
            if host(obj) in HOSTS:
                try:
                    count, size = read_summary(html_text)
                    obj._stat_profile = (count, size if host(obj) in CAT else None)
                    obj._stat_list = (None, None)
                except Exception as exc:
                    log.warning(f"个人页补读失败 ({type(exc).__name__})")
            return result

        @wraps(page)
        def listing(obj, html_text, multi_page=False):
            if not multi_page and host(obj) in HOSTS - CAT:
                try:
                    obj._stat_list = read_list(html_text, host(obj))
                except Exception as exc:
                    log.warning(f"做种汇总补读失败 ({type(exc).__name__})")
            return page(obj, html_text, multi_page=multi_page)

        @wraps(pages)
        def complete(obj, *args, **kwargs):
            value = pages(obj, *args, **kwargs)
            if host(obj) not in HOSTS or obj.seeding_size:
                return value
            count, size = getattr(obj, "_stat_profile", (None, None))
            n, total = getattr(obj, "_stat_list", (None, None))
            if n and total and (count is None or count == n):
                count, size = n, total
            if count and (not obj.seeding or obj.seeding == count or
                          (obj.seeding < count and not obj.seeding_info)):
                obj.seeding = count
                if size:
                    obj.seeding_size = size
                    log.info(f"{host(obj)} 已按站点汇总补全做种统计")
            return value

        detail._site_stat_summary = True
        parser._parse_user_detail_info = detail
        parser._parse_user_torrent_seeding_info = listing
        parser._parse_seeding_pages = complete

        def restore():
            """保留之后由其他扩展安装的方法。"""
            with _lock:
                if parser._parse_user_detail_info is detail:
                    parser._parse_user_detail_info = original
                if parser._parse_user_torrent_seeding_info is listing:
                    parser._parse_user_torrent_seeding_info = page
                if parser._parse_seeding_pages is complete:
                    if inherited:
                        del parser._parse_seeding_pages
                    else:
                        parser._parse_seeding_pages = pages
        return restore


def missing_report(active, latest, lookup):
    """只诊断没有记录的启用站点，避免把缺失当成零流量。"""
    known = {row.domain for row in latest if row}
    notes = []
    for site in active:
        if site.domain in known:
            continue
        indexer = lookup(site.domain)
        reason = "无采集记录"
        if not indexer:
            reason = "MP 未找到索引器，请核对站点库和域名"
        elif indexer.get("schema") == "HDDolby" and not (indexer.get("apikey") or indexer.get("token")):
            reason = "请检查杜比 API 凭据"
        notes.append(f"{site.name}（{reason}）")
    return "、".join(notes)
