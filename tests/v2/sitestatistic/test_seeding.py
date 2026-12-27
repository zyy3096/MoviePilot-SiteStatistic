from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from app.plugins.sitestatistic.seeding import SUMMARY_HOSTS, install, missing_report, read_list, read_summary


class Parser:
    """模拟 MP 按个人页、做种列表、分页结束的顺序调用。"""
    seeding = seeding_size = 0
    seeding_info = ()
    _site_domain = "pterclub.net"
    response = ""

    def _parse_user_detail_info(self, html_text):
        return True

    def _parse_user_torrent_seeding_info(self, html_text, multi_page=False):
        return None

    def _parse_seeding_pages(self):
        self._parse_user_torrent_seeding_info(self.response)


@pytest.fixture
def parser():
    undo = install(Parser, Mock())
    try:
        yield Parser()
    finally:
        undo()


def profile(n=123):
    return f'<img title="当前做种"> {n} <img><table><tr><td>做种大小</td><td>2.125 TB</td></tr></table>'


def test_cat(parser):
    assert parser._parse_user_detail_info(profile("1,234"))
    parser._parse_seeding_pages()
    assert (parser.seeding, parser.seeding_size) == (1234, 2176 * 1024**3)


@pytest.mark.parametrize("domain", sorted(SUMMARY_HOSTS))
def test_summary(parser, domain):
    parser._site_domain = domain
    parser._parse_user_detail_info(profile())
    parser.response = "<div>123 条记录 | 总大小：<b>512.5 GB</b> 查看列表</div>"
    parser._parse_seeding_pages()
    assert (parser.seeding, parser.seeding_size) == (123, 1025 * 1024**3 // 2)


@pytest.mark.parametrize("host", ["notpterclub.net", "pterclub.net.evil", ""])
def test_unrelated(parser, host):
    parser._site_domain = host
    parser._parse_user_detail_info(profile())
    parser._parse_seeding_pages()
    assert not parser.seeding and not parser.seeding_size


def test_preserve(parser):
    parser.seeding_size = 456
    parser.seeding = 3
    parser._parse_user_detail_info(profile())
    parser._parse_seeding_pages()
    assert (parser.seeding, parser.seeding_size) == (3, 456)


def test_mismatch(parser):
    parser._site_domain = "ubits.club"
    parser._parse_user_detail_info(profile())
    parser.response = "125 条记录 | 总大小：12 TB"
    parser._parse_seeding_pages()
    assert not parser.seeding_size


def test_haidan():
    html = '2条记录<table><tr><td>标题</td><td><img alt="size"></td></tr>' \
           '<tr><td>A</td><td>1 GB</td></tr><tr><td>B</td><td>512MB</td></tr></table>'
    assert read_list(html, "www.haidan.cc") == (2, 1536 * 1024**2)
    assert read_list(html.replace("2条", "3条"), "www.haidan.cc") == (None, None)


def test_invalid():
    assert read_summary(profile().replace("做种大小", "保种上传")) == (123, None)
    assert read_list('<input type="password">5 条记录 | 总大小：8 TB', 'ubits.club') == (None, None)
    assert read_summary("") == (None, None)


def test_restore():
    original = Parser._parse_user_detail_info
    undo = install(Parser, Mock())
    assert install(Parser, Mock()) is None
    undo()
    undo()
    assert Parser._parse_user_detail_info is original


def test_missing():
    sites = [NS(domain="example.org", name="杜比")]
    assert "索引器" in missing_report(sites, [], lambda _: None)
    assert "凭据" in missing_report(sites, [], lambda _: {"schema": "HDDolby"})
    assert not missing_report(sites, sites, lambda _: None)


def test_cat_profile_identity_and_snapshot(monkeypatch):
    from app.plugins.sitestatistic import profile_summary as ps
    html = "<title>用户详情 - example PTerClub</title>" + profile(111)
    assert ps.profile_values(html, 'other')[0] is None
    assert ps.profile_values('', 'example')[1] is None
    count, size, error = ps.profile_values(html, 'example')
    assert count == 111 and size == 2176 * 1024**3 and not error
    row = NS(domain="pterclub.net", username="example", userid="10", updated_day="2026-12-28",
             updated_time="00:01:02", seeding=0, seeding_size=0, upload=3456, download=222)
    monkeypatch.setattr(ps, "_cache", {row.domain: (ps.key(row), count, size)})
    current = ps.supplement(row)
    assert current.seeding == 111 and current.seeding_size == size
    assert current.upload == 3456 and current.download == 222 and row.seeding_size == 0
    row.updated_time = "00:04:05"
    assert ps.supplement(row) is row


def test_supplement_preserves_increment_chart_contract():
    from app.plugins.sitestatistic.profile_summary import SupplementedRow
    original = dict(seeding=0, seeding_size=0, upload=1000, download=240, name='test')
    row = NS(**original, to_dict=lambda: original)
    view = SupplementedRow(row, 33, 41000)
    assert view.to_dict() == dict(original, seeding=33, seeding_size=41000)
    assert view.name == row.name and view.upload == 1000 and original["seeding_size"] == 0


def test_hhan_total_over_partial_page(monkeypatch):
    from app.plugins.sitestatistic import profile_summary as ps
    html = '<title>用户详情 - test - club</title><span id="torrent_total_count">498</span>' \
           '<span id="torrent_total_size">23.027 TB</span><span>保官种体积：20 TB</span>'
    count, size, err = ps.profile_values(html, "test", True)
    assert count == 498 and size == 23027 * 1024**4 // 1000 and not err
    row = NS(domain="hhanclub.net", username="test", userid="9", updated_day="2026-12-28",
             updated_time="00:01:02", seeding=250, seeding_size=100, upload=123, download=456)
    monkeypatch.setattr(ps, "_cache", {row.domain: (ps.key(row), count, size)})
    view = ps.supplement(row)
    assert view.seeding == 498 and view.seeding_size == size and row.seeding == 250
    assert view.upload == 123 and view.download == 456
    assert ps.profile_values(html.replace("498", ""), "test", True)[0] is None


def test_hhan_account_totals():
    import json
    from app.plugins.sitestatistic.profile_summary import hhan_total
    body = dict(ret=0, uid=12, username="test", total_count=498, total_size="23.027 TB",
                total_official_size="20.154 TB", total_official_count=349)
    assert hhan_total(json.dumps(body), "12", "test") == (498, 23027*1024**4//1000, "")
    for bad in [dict(uid=13), dict(username="other"), dict(data=[], total_count=50), dict(total_size="")]:
        assert hhan_total(json.dumps(dict(body, **bad)), "12", "test")[0] is None
    assert hhan_total("<html>login</html>", "12", "test")[0] is None


def test_hdarea_pages():
    from app.plugins.sitestatistic.profile_summary import hdarea_total
    def page(i):
        rows = ''.join(f'<tr><td><a href="details.php?id={x}">a</a></td><td>1 GB</td></tr>'
                       for x in range(i * 100, min((i+1) * 100, 101)))
        return '<table class="torrents utl-detail-table"><thead><tr><td>标题</td><td>大小</td></tr></thead>' \
               f'<tbody>{rows}</tbody></table><div id="ajax_data_meta" data-count="101" ' \
               f'data-current="{i}" data-perpage="100"></div>'
    assert hdarea_total(page) == (101, 101 * 1024**3, "")
    assert not hdarea_total(lambda i: page(0))[0]
    assert not hdarea_total(lambda i: page(i).replace("id=100", "id=0"))[0]
    assert not hdarea_total(lambda i: page(i) if i == 0 else "")[0]


def test_azusa_count():
    assert read_list("<br/><b>425</b> 条记录 | 总大小：572.56 GB 查看列表", "azusa.wiki") == (
        425, 57256 * 1024**3 // 100)


@pytest.mark.parametrize("scenario", ["ok", "moved", "duplicate", "stale", "error", "rollback", "user", "race"])
def test_database_pair_only(scenario):
    from datetime import date
    from sqlalchemy import Column, Integer, String, Float, create_engine
    from sqlalchemy.orm import declarative_base, Session
    from app.plugins.sitestatistic.writeback import update_pair
    Base = declarative_base()

    class Snapshot(Base):
        __tablename__ = "snapshot"
        id = Column(Integer, primary_key=True)
        domain, name, userid, username, updated_day, updated_time, err_msg = [Column(String) for _ in range(7)]
        upload, download, seeding, seeding_size = [Column(Float) for _ in range(4)]

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    src = dict(id=1, domain="pterclub.net", name="account", userid="44", username="test",
               updated_day=str(date.today()), updated_time="13:30:30", err_msg="", upload=12345, download=55,
               seeding=1, seeding_size=20)
    if scenario == "error":
        src["err_msg"] = "expired"
    if scenario == "stale":
        src["updated_day"] = "2000-01-01"
    with Session(engine) as db:
        db.add(Snapshot(**src))
        if scenario == "duplicate":
            db.add(Snapshot(**dict(src, id=2)))
        db.commit()
        row = NS(**src)
        if scenario == "moved":
            row.updated_time = "12:22:01"
        if scenario == "user":
            row.userid = "45"
        if scenario == "race":
            row.seeding_size = 123
        assert update_pair(db, Snapshot, row, 555, 1024000) == (scenario in ("ok", "rollback"))
        if scenario == "rollback":
            db.rollback()
        else:
            db.commit()
        actual = db.get(Snapshot, 1)
        if scenario == "ok":
            src.update(seeding=555, seeding_size=1024000)
        assert all(getattr(actual, k) == v for k, v in src.items())


def test_uhd_account_and_total():
    from app.plugins.sitestatistic.uhddolby import read
    home = ('<table><tr><td class="bottom"><a href="userdetails.php?id=42"><b>demo</b></a>'
            '分享率： 2.0 上传量： 4.4 TB 下载量： 2.2 TB 做种积分: 1,234.0</td></tr>'
            '<tr><td>等级</td><td><img title="会员"></td></tr></table>')
    result = read(lambda path: '<b>123条记录 Total: 4.25 TB</b>' if 'seeding' in path else home)
    assert result['user_level'] == '会员' and result['username'] == 'demo'
    assert result['upload'] == int(4.4 * 2**40) and result['bonus'] == 1234
    assert result['seeding'] == 123 and result['seeding_size'] == 4.25 * 2**40


def test_uhd_reject_login_and_incomplete_data():
    import pytest
    from app.plugins.sitestatistic.uhddolby import account, totals
    for fn, text in [(account, '<input type="password">'), (account, '上传量： 2 TB'),
                     (totals, 'Total: 2 TB'), (totals, '1条记录 Total: 0 TB')]:
        with pytest.raises(ValueError):
            fn(text)


def test_colapt_billed_traffic():
    from app.plugins.sitestatistic.colapt import parse
    data = dict(user={"id": 7, "username": "demo"}, joined_at="2026-01-01T00:00:00Z",
                seeding=7, seeding_bytes="8096", billed_uploaded_bytes="9023", raw_uploaded_bytes="1",
                billed_downloaded_bytes="100", ratio="90.23", leeching=0, points_balance="9.1000", unread_messages=0)
    r = parse(data, None)
    assert (r["upload"], r["download"], r["seeding"], r["seeding_size"]) == (9023, 100, 7, 8096)
    assert r["seeding_info"] == [] and r["userid"] == "7" and r["bonus"] == 9.1
    data.update(ratio=None, billed_downloaded_bytes="0", seeding=0, seeding_bytes="0")
    assert parse(data, None)["seeding_size"] == 0


def test_colapt_pagination():
    import pytest
    from app.plugins.sitestatistic.colapt import InvalidStats, live_totals
    pages = [dict(page=i, total=2, total_pages=2, items=[dict(id=i, size_bytes=str(i*100))]) for i in (1, 2)]
    def fetch(path):
        return pages[0 if "page=1&" in path else 1]
    assert live_totals(fetch) == (2, 300)
    pages[1]["items"][0]["id"] = 1
    with pytest.raises(InvalidStats):
        live_totals(fetch)
    pages[1]["items"].clear()
    with pytest.raises(InvalidStats):
        live_totals(fetch)


def test_colapt_errors_no_secrets(monkeypatch):
    import sys
    from unittest.mock import MagicMock
    import pytest
    from app.plugins.sitestatistic.colapt import InvalidStats, read
    req = MagicMock()
    monkeypatch.setitem(sys.modules, "requests", req)
    session = req.Session.return_value.__enter__.return_value
    for code in (301, 401, 403, 429, 503):
        session.get.return_value.status_code = code
        with pytest.raises(InvalidStats) as err:
            read("fake-secret")
        assert "fake-secret" not in str(err.value)
        assert session.get.call_args.kwargs["allow_redirects"] is False
        assert session.get.call_args.args[0] == "https://www.colapt.com/api/v1/me/stats"
        assert set(session.get.call_args.kwargs["headers"]) == {"X-API-Key", "Accept"}


def test_cola_one_switch(monkeypatch):
    from unittest.mock import MagicMock
    from app.plugins.sitestatistic import SiteStatistic, colapt, profile_summary
    p = SiteStatistic()
    values = {}
    p.get_data = values.get
    p.save_data = values.__setitem__
    monkeypatch.setattr(colapt, "schedule", MagicMock())
    monkeypatch.setattr(profile_summary, "schedule", MagicMock())
    register = MagicMock()
    monkeypatch.setattr(colapt, "register", register)
    p.init_plugin({"enabled": True, "cola_stats": True, "cola_add": False})
    p.init_plugin({"enabled": True, "cola_stats": True})
    assert register.call_count == 1
    assert "cola_add" not in str(p.get_form())
    p.init_plugin({"enabled": True, "cola_stats": False})
    p.init_plugin({"enabled": True, "cola_stats": True})
    assert register.call_count == 2
