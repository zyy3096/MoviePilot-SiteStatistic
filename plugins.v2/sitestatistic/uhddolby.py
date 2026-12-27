"""仅为缺少 MP 索引器的 UHDDolby 读取已登录用户的统计。"""
import re
from datetime import datetime
from decimal import Decimal
from threading import Lock

from lxml import etree

HOSTS = {"uhddolby.com", "www.uhddolby.com"}
URL = "https://www.uhddolby.com/"
_guard = Lock()
SIZE = r"([\d,]+(?:\.\d+)?)\s*([KMGTPE]?)i?B\b"


def _bytes(match):
    return int(Decimal(match[1].replace(",", "")) * 1024 ** " KMGTPE".index(match[2].upper()))


def account(html):
    root = etree.HTML(html) if html else None
    if root is None or root.xpath('//input[@type="password"]'):
        raise ValueError("未取得登录后的首页，请检查 MP 站点登录状态")
    for td in root.xpath('//td[contains(concat(" ",normalize-space(@class)," ")," bottom ")]'):
        text = " ".join(td.itertext())
        links = td.xpath('.//a[contains(@href,"userdetails.php?id=")]')
        if len(links) != 1 or "分享率" not in text:
            continue
        uid = re.search(r"userdetails\.php\?id=(\d+)(?:&|$)", links[0].get("href"))
        name = "".join(links[0].itertext()).strip()
        up = re.search(r"上传量\s*[:：]\s*" + SIZE, text, re.I)
        down = re.search(r"下载量\s*[:：]\s*" + SIZE, text, re.I)
        ratio = re.search(r"分享率\s*[:：]\s*(\d+(?:\.\d+)?)", text)
        bonus = re.search(r"做种积分\s*[:：]\s*([\d,.]+)", text)
        if not (uid and name and up and down and ratio and _bytes(up) and _bytes(down)):
            continue
        data = dict(userid=uid[1], username=name, upload=_bytes(up), download=_bytes(down),
                    ratio=float(ratio[1]))
        if bonus:
            data["bonus"] = float(bonus[1].replace(",", ""))
        return data
    raise ValueError("缺少杜比本人账号栏或流量字段")


def totals(html):
    root = etree.HTML(html) if html else None
    if root is None or root.xpath('//input[@type="password"]'):
        raise ValueError("未取得做种汇总")
    prefix = " ".join(root.xpath('//text()[not(ancestor::script or ancestor::style)]'))[:350]
    match = re.search(r"([\d,]+)\s*条记录\s*(?:[|｜]\s*)?Total\s*[:：]\s*", prefix, re.I)
    size = re.match(SIZE, prefix[match.end():], re.I) if match else None
    if not size or not _bytes(size) or not int(match[1].replace(",", "")):
        raise ValueError("做种列表未返回有效 Total 合计")
    return int(match[1].replace(",", "")), _bytes(size)


def read(fetch):
    data = account(fetch(""))
    uid = data["userid"]
    html = fetch(f"userdetails.php?id={uid}")
    if account(html)["userid"] != uid:
        raise ValueError("个人页登录账号已变化")
    root = etree.HTML(html)
    for label, field in (("等级", "user_level"), ("加入日期", "join_at")):
        cells = root.xpath('//td[normalize-space(.)=$label]/following-sibling::td[1]', label=label)
        if len(cells) == 1:
            value = "".join(cells[0].itertext()).strip()
            if field == "user_level":
                value = cells[0].xpath("string(.//img/@title)") or value
            if value:
                data[field] = value[:64]
    data["seeding"], data["seeding_size"] = totals(fetch(f"getusertorrentlistajax.php?userid={uid}&type=seeding"))
    return data


def refresh(plugin):
    from app.db.site_oper import SiteOper
    from app.helper.sites import SitesHelper
    from app.modules.indexer.parser.nexus_php import NexusPhpSiteUserInfo
    if not plugin or not plugin._enabled or not plugin._writeback:
        return ""
    from app.schemas import SiteUserData
    op = SiteOper()
    sites = [s for s in op.list_active() if s.url.rstrip("/") + "/" == URL]
    if len(sites) != 1:
        return ""
    site = sites[0]
    if site.domain not in HOSTS:
        return "站点域名键与地址不符"
    if SitesHelper().get_indexer(site.domain):
        return "已由 MP 索引器接管"
    if not site.cookie:
        return "站点未登录"
    with _guard:
        reader = NexusPhpSiteUserInfo(site_name=site.name, url=URL, site_cookie=site.cookie,
                                     apikey=None, token=None, ua=site.ua, proxy=site.proxy)
        try:
            data = read(lambda path: reader._get_page_content(url=URL + path))
        except ValueError as exc:
            return str(exc) if type(exc) is ValueError and str(exc).startswith(
                ("未取得", "缺少杜比", "个人页", "做种列表")) else "账号字段格式异常"
        finally:
            reader.close()
        day = datetime.now().strftime("%Y-%m-%d")
        records = op.get_userdata_by_domain(site.domain, day)
        if len(records) > 1 or any(str(r.userid or "") != data["userid"] for r in records):
            return "已有其他账号或多份记录，跳过写入"
        if not plugin._enabled or not plugin._writeback or not any(
            s.id == site.id and s.url == site.url and s.cookie == site.cookie for s in SiteOper().list_active()
        ):
            return "配置已变化，跳过写入"
        # ORM 默认空字典不符合 /userdata/latest 的列表类型。先按宿主接口校验。
        data["seeding_info"] = []
        payload = SiteUserData(**data).model_dump(exclude_unset=True)
        op.update_userdata(domain=site.domain, name=site.name, payload=payload)
        rows = SiteOper().get_userdata_by_domain(site.domain, day)
        if len(rows) != 1 or not isinstance(rows[0].seeding_info, list) or any(getattr(rows[0], k) != data[k] for k in ("userid", "upload", "download", "seeding", "seeding_size")):
            return "当日快照复核失败"
        return (f"已复核上传 {data['upload']/2**40:.3f} TB、下载 {data['download']/2**40:.3f} TB，"
                f"{data['seeding']} 个，{data['seeding_size']/2**40:.3f} TB")
