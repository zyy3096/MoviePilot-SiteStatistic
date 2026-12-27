"""修复 1.12.0 首次采集时 MP ORM 为列表字段生成的空对象。"""


def repair_empty_info():
    from app.db import db_update
    from app.db.models.siteuserdata import SiteUserData
    from app.db.site_oper import SiteOper
    from app.schemas import SiteUserData as ResponseData

    active = SiteOper().list_active()

    @db_update
    def normalize(db):
        for site in active:
            if (site.domain not in {"uhddolby.com", "www.uhddolby.com"}
                    or site.url.rstrip("/") != "https://www.uhddolby.com"):
                continue
            for row in db.query(SiteUserData).filter(SiteUserData.domain == site.domain).all():
                if row.seeding_info == {} and row.userid and row.seeding_size:
                    ResponseData(**{**row.to_dict(), "seeding_info": []})
                    row.seeding_info = []

    normalize(None)
