"""MP V2 当日做种合计的条件更新。避免整行覆盖或新增快照。"""
from datetime import datetime
from threading import Lock

_lock = Lock()


def update_pair(db, model, row, count, size):
    """在同一事务中检查原快照；只有完全匹配的现有记录才更新两列。"""
    if row.updated_day != datetime.now().strftime("%Y-%m-%d") or row.err_msg:
        return False
    query = db.query(model).filter_by(domain=row.domain, updated_day=row.updated_day)
    if query.count() != 1:
        return False
    fields = ("id", "name", "userid", "username", "updated_time", "err_msg",
              "upload", "download", "seeding", "seeding_size")
    query = query.filter_by(**{k: getattr(row, k) for k in fields})
    return query.update({"seeding": count, "seeding_size": size}, synchronize_session=False) == 1


def persist(plugin, row, count, size):
    """先验证备份可读，再用 MP 的事务装饰器提交并从新会话复核。"""
    from app.db import db_update
    from app.db.models.siteuserdata import SiteUserData
    from app.db.site_oper import SiteOper
    from .profile_summary import _hosts

    if (row.domain not in _hosts or not row.username or not row.userid or row.err_msg
            or not str(row.userid).isdigit() or not row.updated_time or not row.id
            or row.updated_day != datetime.now().strftime("%Y-%m-%d")
            or not isinstance(count, int) or not isinstance(size, int)
            or not 0 < count <= 10**7 or not 0 < size < 2**53
            or count < (row.seeding or 0) or size < (row.seeding_size or 0)):
        return "跳过无效、冲突或非当日记录"
    if (row.seeding, row.seeding_size) == (count, size):
        return "原始记录已一致"
    with _lock:
        if not plugin._enabled or not plugin._writeback:
            return "写回关闭"
        stamp = row.updated_day.replace("-", "") + str(row.updated_time).replace(":", "")
        token = f"seed_before_{row.id}_{stamp}"
        backup = dict(id=row.id, domain=row.domain, day=row.updated_day, time=row.updated_time,
                      before=[row.seeding, row.seeding_size], after=[count, size])
        prev = plugin.get_data(token)
        if prev is None:
            plugin.save_data(token, backup)
        if plugin.get_data(token) != backup:
            return "备份校验失败或快照已变化"
        if not db_update(update_pair)(None, SiteUserData, row, count, size):
            return "快照已改变，未写入"
        records = SiteOper().get_userdata_by_domain(row.domain, row.updated_day)
        if len(records) == 1 and records[0].id == row.id and (
                records[0].seeding, records[0].seeding_size) == (count, size):
            return "MP 已写回并复核"
        return "提交后读数已变化"


def raw_report():
    """在详情页按蜂巢 3.1.10 的名称、日期规则计算本地值；不调用外部接口。"""
    from app.db.site_oper import SiteOper
    from app.helper.sites import SitesHelper
    names = {x.get("name") for x in SitesHelper().get_indexers() if x.get("name")}
    rows = {}
    for r in SiteOper().get_userdata():
        if r.name in names and (r.name not in rows or r.updated_day >= rows[r.name].updated_day):
            rows[r.name] = r
    selected = sorted(rows.values(), key=lambda r: r.updated_day, reverse=True)[:200]
    count = sum(max(0, int(r.seeding or 0)) for r in selected)
    size = sum(max(0, int(r.seeding_size or 0)) for r in selected)
    detail = "，".join(f"{r.name} {int(r.seeding or 0)} 个、{(r.seeding_size or 0)/1024**4:.3f} TiB"
                      for r in selected if r.domain in {"pterclub.net", "hhanclub.net"})
    return f"MP 数据库（按蜂巢本地取数规则，未上报） {len(selected)} 站，{count} 个，{size/1024**4:.2f} TiB。{detail}"
