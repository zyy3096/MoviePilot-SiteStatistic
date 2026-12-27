"""按 MP 当前账户读取猫站与憨憨个人页，补读结果与当前快照绑定。"""
import re
import json
import time
from decimal import Decimal
from datetime import datetime
from threading import Lock, Timer
from urllib.parse import urlsplit

from lxml import etree

from .seeding import CAT, read_summary, read_list

HH = {"hhanclub.net", "www.hhanclub.net"}
SITES = {"pterclub.net": (CAT, "猫站"), "hhanclub.net": (HH, "憨憨")}
LISTS = {
    "hdarea.club": ("hdarea.club", "高清视界"),
    "zmpt.cc": ("zmpt.cc", "织梦"), "hdtime.org": ("hdtime.org", "高清时间"),
    "qingwapt.com": ("www.qingwapt.com", "青蛙"), "cspt.top": ("cspt.top", "财神"),
    "azusa.wiki": ("azusa.wiki", "梓喵"), "haidan.cc": ("www.haidan.cc", "海胆之家"),
    "luckpt.de": ("pt.luckpt.de", "LuckPT"), "tangpt.top": ("www.tangpt.top", "躺平"),
    "hdclone.top": ("pt.hdclone.top", "HDClone"), "ubits.club": ("ubits.club", "UBits"),
    "crabpt.vip": ("crabpt.vip", "蟹黄堡"), "carpt.net": ("carpt.net", "CARPT"),
}
SITES["uhddolby.com"] = ({"uhddolby.com", "www.uhddolby.com"}, "高清杜比")
SITES.update({k: ({k, host}, label) for k, (host, label) in LISTS.items()})
_hosts = {host for group, _ in SITES.values() for host in group}
_guards = {name: Lock() for name in SITES}
_cache = {}
_status = {}
_timers = {}


def key(row):
    return (row.domain, row.username, row.userid, row.updated_day, row.updated_time)


def profile_values(html, username, hhan=False):
    """要求详情页标题属于当前账户，不解析登录页或他人资料。"""
    root = etree.HTML(html) if html else None
    if root is None:
        return None, None, "详情页响应为空"
    title = root.xpath('string(//title)')
    if not username or not re.search(r'(?<!\w)' + re.escape(username) + r'(?!\w)', title, re.I):
        return None, None, "未确认个人页账户，请检查 MP 登录状态"
    if hhan:
        counts = root.xpath('//*[@id="torrent_total_count"]')
        sizes = root.xpath('//*[@id="torrent_total_size"]')
        if len(counts) != 1 or len(sizes) != 1:
            return None, None, "未返回保种合计"
        n = "".join(counts[0].itertext()).strip().replace(",", "")
        m = re.fullmatch(r"([\d]+(?:\.\d+)?)\s*([KMGTPE])I?B", "".join(sizes[0].itertext()).strip(), re.I)
        if not n.isdigit() or not m or not int(n) or not Decimal(m[1]):
            return None, None, "保种合计为空或需动态加载"
        return int(n), int(Decimal(m[1]) * 1024 ** " KMGTPE".index(m[2].upper())), ""
    count, size = read_summary(html)
    if not size:
        return None, None, "个人页未返回做种大小"
    if not count:
        return None, None, "个人页未返回当前做种数"
    return count, size, ""


def supplement(row):
    """不改动 ORM 对象，只为同一条新鲜快照补充两个字段。"""
    domain = getattr(row, "domain", "")
    if domain not in _hosts or (domain in CAT and row.seeding_size):
        return row
    saved = _cache.get(domain)
    if not saved or saved[0] != key(row) or (domain in CAT and row.seeding not in (None, 0, saved[1])):
        return row
    return SupplementedRow(row, saved[1], saved[2])


class SupplementedRow:
    """保留 MP 原始行的字段和序列化契约，不修改持久化对象。"""

    def __init__(self, row, count, size):
        self._row = row
        self.seeding = count
        self.seeding_size = size

    def __getattr__(self, name):
        return getattr(self._row, name)

    def to_dict(self):
        return {**self._row.to_dict(), "seeding": self.seeding, "seeding_size": self.seeding_size}


def status():
    main = [SITES[k][1] + "统计：" + _status[k] for k in SITES if k not in LISTS and _status.get(k)]
    verified = [SITES[k][1] for k in LISTS if _status.get(k, "").startswith("站点补读成功")]
    if verified:
        main.append("列表合计已核对：" + "、".join(verified))
    return "；".join(main)


def hhan_total(body, uid, username):
    """独立统计响应中的 total_count 是全量；分页响应的同名字段仅表示当页。"""
    try:
        obj = json.loads(body)
    except (TypeError, ValueError):
        return None, None, "保种汇总响应不可用"
    if (not isinstance(obj, dict) or obj.get("ret") != 0 or str(obj.get("uid")) != str(uid)
            or obj.get("username") != username or "data" in obj):
        return None, None, "未确认汇总账户或返回了分页数据"
    count = str(obj.get("total_count", ""))
    size = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([KMGTPE])I?B", str(obj.get("total_size", "")).strip(), re.I)
    if not count.isdigit() or not int(count) or not size or not Decimal(size[1]):
        return None, None, "缺少有效的保种数量或体积"
    return int(count), int(Decimal(size[1])*1024**" KMGTPE".index(size[2].upper())), ""


def hdarea_total(fetch):
    """检查页码、分页大小与明细唯一性；不完整的分页不能显示为总计。"""
    seen = set()
    total = Decimal(0)
    count = None
    for page in range(20):
        body = fetch(page)
        root = etree.HTML(body) if body else None
        if root is None:
            return None, None, "未取到完整分页"
        meta = root.xpath('//*[@id="ajax_data_meta"]')
        tables = root.xpath('//table[contains(@class,"utl-detail-table")]')
        if len(meta) != 1 or len(tables) != 1:
            return None, None, "缺少分页元数据"
        info = meta[0]
        if page == 0:
            count = int(info.get("data-count", "0"))
        if not 0 < count <= 2000 or info.get("data-count") != str(count) or \
                info.get("data-current") != str(page) or info.get("data-perpage") != "100":
            return None, None, "页码或总数发生变化"
        headers = tables[0].xpath('./thead/tr[1]/*')
        cols = [i for i, h in enumerate(headers) if "大小" in "".join(h.itertext())]
        rows = tables[0].xpath('./tbody/tr')
        if len(cols) != 1 or len(rows) != min(100, count - len(seen)):
            return None, None, "大小列或行数异常"
        for tr in rows:
            links = tr.xpath('.//a[contains(@href,"details.php?id=")]/@href')
            item = re.search(r"details\.php\?id=(\d+)", links[0]) if links else None
            cells = tr.xpath('./td')
            if not item or item[1] in seen or len(cells) <= cols[0]:
                return None, None, "重复或缺失记录"
            seen.add(item[1])
            size = re.fullmatch(r"([\d.]+)\s*([KMGTPE])I?B",
                                "".join(cells[cols[0]].itertext()).strip(), re.I)
            if not size:
                return None, None, "大小单位无法识别"
            total += Decimal(size[1])*1024**" KMGTPE".index(size[2].upper())
        if len(seen) == count:
            return count, int(total), ""
    return None, None, "超出分页范围"


def collect(log, name, plugin=None):
    """复用 MP 的站点请求器，仅请求已配置站点的同源个人页。"""
    hosts, label = SITES[name]
    _guard = _guards[name]
    if not _guard.acquire(False):
        return
    try:
        from app.db.site_oper import SiteOper
        from app.helper.sites import SitesHelper
        from app.modules.indexer.parser.nexus_php import NexusPhpSiteUserInfo
        if name == "uhddolby.com":
            from .uhddolby import refresh
            _status[name] = refresh(plugin)
            return
        row = next((r for r in SiteOper().get_userdata_latest() if r.domain in hosts), None)
        if not row or (row.seeding_size and row.domain in CAT) or not row.username:
            _status[name] = ""
            return
        if row.updated_day != datetime.now().strftime("%Y-%m-%d"):
            _status[name] = "等待今天的站点快照"
            return
        if name in LISTS and row.seeding_size and row.seeding and int(row.seeding) % 100:
            _status[name] = ""
            return
        site = SitesHelper().get_indexer(row.domain)
        if not site or not site.get("is_active", True) or not site.get("cookie"):
            _status[name] = "未找到启用的站点登录配置"
            return
        url = urlsplit(site.get("url") or "")
        if url.scheme != "https" or url.netloc not in hosts:
            _status[name] = "站点地址不匹配"
            return
        _status[name] = "正在读取个人页"
        reader = NexusPhpSiteUserInfo(site_name=site.get("name"), url=site["url"],
                                     site_cookie=site["cookie"], apikey=None, token=None,
                                     ua=site.get("ua"), proxy=site.get("proxy"))
        try:
            uid = str(row.userid or "")
            if not re.fullmatch("[0-9]+", uid):
                home = reader._get_page_content(url=site["url"])
                root = etree.HTML(home) if home else None
                if root is not None:
                    for a in root.xpath('//a[contains(@href,"userdetails.php?id=")]'):
                        match = re.search(r'userdetails\.php\?id=(\d+)', a.get("href"))
                        if match and "".join(a.itertext()).strip() == row.username:
                            uid = match[1]
                            break
            if not re.fullmatch("[0-9]+", uid):
                _status[name] = "缺少本人用户编号"
                return
            path = (f"getusertorrentlistajax.php?type=size&userid={uid}" if row.domain in HH
                    else f"userdetails.php?id={uid}")
            if name in LISTS:
                endpoint = "getusertorrentlist_ajax.php" if name == "azusa.wiki" else "getusertorrentlistajax.php"
                path = f"{endpoint}?userid={uid}&type=seeding"

            def fetch(page=None):
                suffix = "" if page is None else f"&page={page}&perpage=100&cat=0&fstate=all&q="
                for attempt in range(2 if name in LISTS else 3):
                    if attempt:
                        _status[name] = f"响应为空，正在重试 {attempt}"
                        time.sleep(4 * attempt)
                    html = reader._get_page_content(url=f"https://{url.netloc}/{path}{suffix}")
                    if html:
                        return html
                return ""

            if name == "hdarea.club":
                count, size, error = hdarea_total(fetch)
            elif name in LISTS:
                count, size = read_list(fetch(), LISTS[name][0])
                error = "" if count and size and count >= (row.seeding or 0) else "没有可核实的完整列表合计"
            elif row.domain in HH:
                count, size, error = hhan_total(fetch(), uid, row.username)
            else:
                count, size, error = profile_values(fetch(), row.username)
            if error:
                _status[name] = error
                return
            _cache[row.domain] = (key(row), count, size)
            _status[name] = f"站点补读成功（{datetime.now():%H:%M:%S}），{count} 个，{size / 1024**4:.3f} TB"
            if plugin and plugin._writeback:
                try:
                    from .writeback import persist
                    _status[name] += "，" + persist(plugin, row, count, size)
                except Exception as exc:
                    _status[name] += "，写回异常 " + type(exc).__name__
        finally:
            reader.close()
    except Exception as exc:
        _status[name] = "补读异常 " + type(exc).__name__
    finally:
        if _status.get(name):
            log.info(label + "统计：" + _status[name])
        _guard.release()


def schedule(log, site_id=None, plugin=None):
    """每站单独调度，避免一个站点超时阻塞另一个站点。"""
    from app.helper.sites import SitesHelper
    targets = list(SITES)
    if site_id == "*":
        targets = ["uhddolby.com"]
    elif site_id is not None:
        matches = [site for site in SitesHelper().get_indexers() if str(site.get("id")) == str(site_id)]
        if not matches:
            from app.db.site_oper import SiteOper
            matches = [{"url": s.url} for s in SiteOper().list_active() if str(s.id) == str(site_id)
                       and s.domain in SITES["uhddolby.com"][0]]
        if not matches:
            return
        hostname = urlsplit(matches[0].get("url") or "").hostname
        targets = [name for name in SITES if hostname in SITES[name][0]]
    for i, name in enumerate(targets):
        if name in _timers:
            _timers[name].cancel()
        timer = Timer(5 + i * 4, collect, args=(log, name, plugin))
        timer.daemon = True
        _timers[name] = timer
        timer.start()


def cancel():
    for timer in list(_timers.values()):
        timer.cancel()
