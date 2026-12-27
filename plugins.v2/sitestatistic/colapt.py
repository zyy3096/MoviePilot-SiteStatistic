"""ColaPT 只读账号统计。官方契约 https://www.colapt.com/api-docs 。"""
import math
import re
from datetime import datetime
from threading import Lock, Timer

URL = "https://www.colapt.com/"
DOMAIN = "colapt.com"
NAME = "可乐PT"
_guard = Lock()
_timer = None
status = ""


class InvalidStats(ValueError):
    """仅含固定诊断信息，不能包含账号响应或密钥。"""


def number(value):
    if not re.fullmatch(r"[0-9]{1,20}", str(value)):
        raise InvalidStats("计数或字节字段不完整")
    return int(value)


def live_totals(fetch):
    """缺失 seeding_bytes 时只在所有页完整且种子 ID 唯一时求和。"""
    seen = set()
    size = 0
    for page in range(1, 101):
        data = fetch(f"me/seeding?page={page}&page_size=50")
        if page == 1:
            total = number(data.get("total"))
            pages = number(data.get("total_pages"))
        if (data.get("page") != page or data.get("total") != total or data.get("total_pages") != pages
                or not isinstance(data.get("items"), list) or pages > 100):
            break
        for item in data["items"]:
            uid = number(item.get("id"))
            if uid in seen:
                raise InvalidStats("做种分页有重复，保留原记录")
            seen.add(uid)
            size += number(item.get("size_bytes"))
        if page >= pages:
            if len(seen) == total:
                return total, size
            break
    raise InvalidStats("做种分页不完整，保留原记录")


def parse(data, fetch):
    user = data.get("user") or {}
    uid = number(user.get("id"))
    name = user.get("username")
    if not uid or not isinstance(name, str) or not name.strip():
        raise InvalidStats("未取得有效账号")
    count = number(data.get("seeding"))
    if data.get("seeding_bytes") is None:
        count, size = live_totals(fetch)
    else:
        size = number(data["seeding_bytes"])
    if bool(size) != bool(count):
        raise InvalidStats("做种数量与体积不一致")
    up = number(data.get("billed_uploaded_bytes"))
    down = number(data.get("billed_downloaded_bytes"))
    ratio = float(data["ratio"]) if data.get("ratio") is not None else (up / down if down else 0)
    points = float(data["points_balance"])
    if not math.isfinite(points) or not math.isfinite(ratio) or ratio < 0:
        raise InvalidStats("分享率或积分格式不正确")
    joined = datetime.fromisoformat(data["joined_at"].replace("Z", "+00:00")).astimezone()
    return dict(userid=str(uid), username=name.strip(), user_level=data.get("class_name") or "",
                join_at=joined.strftime("%Y-%m-%d %H:%M:%S"), upload=up, download=down, ratio=ratio,
                bonus=points, seeding=count, seeding_size=size, seeding_info=[],
                leeching=number(data.get("leeching")), message_unread=number(data.get("unread_messages")),
                message_unread_contents=[])


def read(key):
    import requests
    with requests.Session() as session:
        session.trust_env = False

        def fetch(path):
            session.cookies.clear()
            res = session.get(URL + "api/v1/" + path, headers={"X-API-Key": key, "Accept": "application/json"},
                              timeout=(6, 18), allow_redirects=False)
            if res.status_code != 200:
                reason = {401: "密钥无效", 403: "检查读取权限", 429: "达到请求频率限制"}.get(
                    res.status_code, "未获得有效响应")
                raise InvalidStats(f"HTTP {res.status_code}，{reason}")
            body = res.json()
            if not isinstance(body, dict):
                raise InvalidStats("响应结构异常")
            return body
        return parse(fetch("me/stats"), fetch)


def register():
    from app.db.site_oper import SiteOper
    op = SiteOper()
    if any(s.domain in {DOMAIN, "www." + DOMAIN} or s.name == NAME for s in op.list()):
        return
    op.add(name=NAME, domain=DOMAIN, url=URL, is_active=True, pri=0, proxy=0, public=0,
           timeout=20, render=0)


def configured(op):
    return next((s for s in op.list_active() if s.domain in {DOMAIN, "www." + DOMAIN}
                 and s.url.rstrip("/") == URL.rstrip("/")), None)


def refresh(plugin):
    from app.db.site_oper import SiteOper
    from app.schemas import SiteUserData
    site = configured(SiteOper())
    if not site:
        return "请在站点管理检查地址和启用状态"
    key = (site.apikey or site.token or "").strip()
    if not key:
        return "请在站点管理编辑可乐PT，填写 API Key 后保存"
    payload = SiteUserData(**read(key)).model_dump(exclude_unset=True)
    op = SiteOper()
    current = configured(op)
    if (not plugin._enabled or not plugin._cola or not current or current.id != site.id
            or (current.apikey or current.token or "").strip() != key):
        return "配置变更，跳过写入"
    day = datetime.now().strftime("%Y-%m-%d")
    rows = op.get_userdata_by_domain(current.domain, day)
    if len(rows) > 1 or any(str(r.userid) != payload["userid"] for r in rows):
        return "账号不一致，已保留原记录"
    if rows and any((getattr(rows[0], k) or 0) > payload[k] for k in ("upload", "download")):
        return "累计流量回退，保留原记录"
    op.update_userdata(domain=current.domain, name=current.name, payload=payload.copy())
    rows = SiteOper().get_userdata_by_domain(current.domain, day)
    if len(rows) != 1 or any(getattr(rows[0], k) != payload[k] for k in
                             ("userid", "upload", "download", "seeding", "seeding_size")):
        return "写入后复核失败"
    return f"已复核（{datetime.now():%H:%M:%S}），{payload['seeding']} 个，{payload['seeding_size']/2**40:.3f} TiB"


def collect(plugin, log):
    global status
    if not _guard.acquire(False):
        return
    try:
        if plugin._enabled and plugin._cola:
            status = refresh(plugin)
    except InvalidStats as exc:
        status = str(exc)
    except Exception as exc:
        status = "读取异常 " + type(exc).__name__
    finally:
        _guard.release()
    log.info("可乐PT统计：" + status)


def cancel():
    global _timer
    if _timer:
        _timer.cancel()
        _timer = None


def schedule(plugin, log):
    global _timer
    cancel()
    _timer = Timer(2, collect, args=(plugin, log))
    _timer.daemon = True
    _timer.start()
