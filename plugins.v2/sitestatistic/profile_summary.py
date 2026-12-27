"""按 MP 当前账户读取猫站个人页，结果仅用于同一快照的展示。"""
import re
from datetime import datetime
from threading import Lock, Timer
from urllib.parse import urlsplit

from lxml import etree

from .seeding import CAT, read_summary

_guard = Lock()
_cache = None
_status = ""
_timer = None


def key(row):
    return (row.domain, row.username, row.userid, row.updated_day, row.updated_time)


def profile_values(html, username):
    """要求详情页标题属于当前账户，不解析登录页或他人资料。"""
    root = etree.HTML(html) if html else None
    if root is None:
        return None, None, "详情页响应为空"
    title = root.xpath('string(//title)')
    if not username or not re.search(r'(?<!\w)' + re.escape(username) + r'(?!\w)', title, re.I):
        return None, None, "未确认个人页账户，请检查 MP 登录状态"
    count, size = read_summary(html)
    if not size:
        return None, None, "个人页未返回做种大小"
    if not count:
        return None, None, "个人页未返回当前做种数"
    return count, size, ""


def supplement(row):
    """不改动 ORM 对象，只为同一条新鲜快照补充两个字段。"""
    if getattr(row, "domain", "") not in CAT or row.seeding_size:
        return row
    saved = _cache
    if not saved or saved[0] != key(row) or row.seeding not in (None, 0, saved[1]):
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
    return _status


def collect(log):
    """复用 MP 的站点请求器，仅请求已配置猫站的同源个人页。"""
    global _cache, _status
    if not _guard.acquire(False):
        return
    try:
        from app.db.site_oper import SiteOper
        from app.helper.sites import SitesHelper
        from app.modules.indexer.parser.nexus_php import NexusPhpSiteUserInfo
        row = next((r for r in SiteOper().get_userdata_latest() if r.domain in CAT), None)
        if not row or row.seeding_size or not row.username:
            _status = ""
            return
        if row.updated_day != datetime.now().strftime("%Y-%m-%d"):
            _status = "等待今天的站点快照"
            return
        site = SitesHelper().get_indexer(row.domain)
        if not site or not site.get("is_active", True) or not site.get("cookie"):
            _status = "未找到启用的猫站登录配置"
            return
        url = urlsplit(site.get("url") or "")
        if url.scheme != "https" or url.netloc not in CAT:
            _status = "站点地址不匹配"
            return
        _status = "正在读取个人页"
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
                _status = "缺少本人用户编号"
                return
            html = reader._get_page_content(url=f"https://{url.netloc}/userdetails.php?id={uid}")
            count, size, error = profile_values(html, row.username)
            if error:
                _status = error
                return
            _cache = (key(row), count, size)
            _status = f"个人页补读成功（{datetime.now():%H:%M:%S}），{count} 个，{size / 1024**4:.3f} TB"
        finally:
            reader.close()
    except Exception as exc:
        _status = "补读异常 " + type(exc).__name__
    finally:
        if _status:
            log.info("猫站统计：" + _status)
        _guard.release()


def schedule(log, site_id=None):
    """合并插件重载与单站刷新事件。"""
    global _timer
    if site_id is not None:
        from app.helper.sites import SitesHelper
        site = SitesHelper().get_indexer("pterclub.net")
        if not site or str(site.get("id")) != str(site_id):
            return
    cancel()
    _timer = Timer(4, collect, args=(log,))
    _timer.daemon = True
    _timer.start()


def cancel():
    if _timer:
        _timer.cancel()
