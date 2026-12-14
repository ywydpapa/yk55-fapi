import asyncio
from datetime import date
import os
import unittest

os.environ.setdefault("dburl", "mysql+asyncmy://test:test@localhost/test")
os.environ.setdefault("cperiod", "56")

import clubs
import main


class FakeMappingsResult:
    def __init__(self, rows):
        self._rows = list(rows)

    def first(self):
        return self._rows[0] if self._rows else None

    def all(self):
        return self._rows


class FakeRow:
    def __init__(self, data):
        self._mapping = dict(data)
        self._tuple = tuple(self._mapping.values())

    def __getitem__(self, idx):
        return self._tuple[idx]


class FakeResult:
    def __init__(self, rows=None, lastrowid=0, rowcount=1):
        self._dicts = [dict(r) for r in (rows or [])]
        self._rows = [FakeRow(r) for r in self._dicts]
        self.lastrowid = lastrowid
        self.rowcount = rowcount

    def mappings(self):
        return FakeMappingsResult(self._dicts)

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


class RecordingFakeDB:
    def __init__(self, responses):
        self.responses = list(responses)
        self.queries = []
        self.committed = False

    async def execute(self, statement, params=None):
        self.queries.append((str(statement), params))
        if not self.responses:
            return FakeResult([])
        item = self.responses.pop(0)
        if isinstance(item, FakeResult):
            return item
        return FakeResult(item)

    async def commit(self):
        self.committed = True


class ClubsUnitTests(unittest.TestCase):
    def test_club_routes_registered_on_main_app(self):
        route_paths = {route.path for route in main.app.routes}
        self.assertIn("/api/yk55/clubs", route_paths)
        self.assertIn("/api/yk55/clubs/{clubno}", route_paths)
        self.assertIn("/api/yk55/clubs/{clubno}/members", route_paths)
        self.assertIn("/api/yk55/clubs/{clubno}/services", route_paths)
        self.assertIn("/api/yk55/clubs/{clubno}/histories", route_paths)
        self.assertIn("/yk55clubs", route_paths)
        self.assertIn("/yk55clubs/{clubno:int}", route_paths)
        self.assertIn("/yk55clubs/{clubno:int}/histories/add", route_paths)

    def test_can_manage_club_permissions(self):
        self.assertTrue(clubs._can_manage_club({"user_Role": "ADMIN"}, 1))
        self.assertTrue(clubs._can_manage_club({"user_Role": "CUSER", "user_Clubno": 7}, 7))
        self.assertFalse(clubs._can_manage_club({"user_Role": "CUSER", "user_Clubno": 7}, 8))
        self.assertFalse(clubs._can_manage_club({}, 1))

    def test_get_club_detail_bundle_aggregates_all_sections(self):
        db = RecordingFakeDB([
            # 1. get_club_summary
            [{
                "clubNo": 1,
                "clubCno": 1,
                "clubName": "부산클럽",
                "clubNameEng": "BUSAN LIONS CLUB",
                "clubNameCn": "釜山",
                "clubEstdate": date(1960, 6, 1),
                "clubAddr": "부산시 동구",
                "clubTel": "051-123-4567",
                "clubFax": None,
                "clubEmail": None,
                "clubSNS": None,
                "sponsorClubNo": None,
                "sponsorClubName": None,
                "memberCount": 42,
            }],
            # 2. get_club_executive_55
            [{
                "cstaffNo": 10,
                "periodNo": 55,
                "periodTitle": "55주년",
                "periodTitle2": "2025-2026",
                "slogan": "우리는 봉사한다",
                "chairmanNo": 101, "chairmanName": "김회장",
                "vice1stNo": 102, "vice1stName": "이부회장",
                "vice2ndNo": None, "vice2ndName": None,
                "vice3rdNo": None, "vice3rdName": None,
                "secretaryNo": 103, "secretaryName": "박총무",
                "treasureNo": None, "treasureName": None,
                "lionsteamerNo": None, "lionsteamerName": None,
                "tailtNo": None, "tailtName": None,
            }],
            # 3. get_club_members_list -> members query
            [{
                "memberNo": 101,
                "memberName": "김회장",
                "memberNameEng": "KIM",
                "memberNameCn": None,
                "memberEntdate": date(2015, 3, 1),
                "memberStatus": "ACTIV",
            }],
            # 4. get_club_members_list -> internal get_club_executive_55 call
            [{
                "cstaffNo": 10,
                "periodNo": 55,
                "periodTitle": "55주년",
                "periodTitle2": "2025-2026",
                "slogan": "우리는 봉사한다",
                "chairmanNo": 101, "chairmanName": "김회장",
                "vice1stNo": None, "vice1stName": None,
                "vice2ndNo": None, "vice2ndName": None,
                "vice3rdNo": None, "vice3rdName": None,
                "secretaryNo": None, "secretaryName": None,
                "treasureNo": None, "treasureName": None,
                "lionsteamerNo": None, "lionsteamerName": None,
                "tailtNo": None, "tailtName": None,
            }],
            # 5. get_club_services_list
            [{
                "eventNo": 200,
                "periodNo": 55,
                "periodTitle": "2025-2026",
                "eventTitle": "사랑의 연탄 나눔",
                "eventTitleEng": None,
                "eventType": "CLUBE",
                "eventFrom": date(2025, 11, 10),
                "eventTo": date(2025, 11, 10),
                "eventCost": 3000000,
                "locationName": "부산 동구",
            }],
            # 6. get_club_histories_list
            [{
                "historyNo": 1,
                "clubNo": 1,
                "periodNo": 1,
                "periodTitle": "1960-1961",
                "historyDate": "1960-06-01",
                "category": "창립·초기",
                "title": "부산라이온스클럽 창립",
                "content": "지구 최초 클럽으로 창립",
                "sortNo": 1,
            }],
            # 7. get_club_staff_history
            [{
                "periodNo": 55,
                "periodTitle": "2025-2026",
                "slogan": "우리는 봉사한다",
                "chairmanName": "김회장",
                "vice1stName": "이부회장",
                "vice2ndName": None,
                "vice3rdName": None,
                "secretaryName": "박총무",
                "treasureName": None,
                "lionsteamerName": None,
                "tailtName": None,
            }],
            # 8. get_club_district_officers
            [{
                "periodNo": 55,
                "periodTitle": "2025-2026",
                "rankTitle": "지역위원장",
                "memberNo": 101,
                "memberName": "김회장",
            }],
        ])
        bundle = asyncio.run(clubs.get_club_detail_bundle(1, db))
        self.assertEqual(bundle["club"]["clubName"], "부산클럽")
        self.assertTrue(bundle["executive55"]["isExact55"])
        self.assertEqual(len(bundle["executive55"]["officers"]), 3)
        self.assertEqual(bundle["members"][0]["role55"], "회장")
        self.assertEqual(bundle["members"][0]["photoUrl"], "/api/member_photo/101/56")
        self.assertEqual(bundle["services"][0]["eventCost"], 3000000)
        self.assertEqual(bundle["histories"][0]["title"], "부산라이온스클럽 창립")
        self.assertEqual(bundle["districtOfficers"][0]["rankTitle"], "지역위원장")
        self.assertEqual(bundle["districtOfficers"][0]["photoUrl"], "/api/member_photo/101/55")

    def test_add_club_history_item_inserts_and_commits(self):
        db = RecordingFakeDB([FakeResult([], lastrowid=12)])
        new_id = asyncio.run(
            clubs.add_club_history_item(
                club_no=1,
                period_no=55,
                history_date="2025-07-01",
                category="주요이력",
                title="55주년 기념사업",
                content="기념 봉사 전개",
                sort_no=1,
                db=db,
            )
        )
        self.assertEqual(new_id, 12)
        self.assertTrue(db.committed)

    def test_club_html_templates_render_without_missing_includes(self):
        from starlette.requests import Request

        scope = {
            "type": "http",
            "method": "GET",
            "path": "/yk55clubs",
            "headers": [],
            "query_string": b"",
            "app": main.app,
            "router": main.app.router,
        }
        request = Request(scope)

        list_resp = main.templates.TemplateResponse(
            "yk55/yk55_clubs_list.html",
            {
                "request": request,
                "session": {"user_Role": "ADMIN", "user_Name": "관리자"},
                "clubs": [{
                    "clubNo": 1,
                    "clubCno": 1,
                    "displayNumber": 1,
                    "clubName": "부산클럽",
                    "clubNameEng": "BUSAN",
                    "clubEstdate": "1960-06-01",
                    "memberCount": 42,
                    "has55Staff": True,
                    "serviceCount": 2,
                    "historyCount": 1,
                }],
                "total_members": 42,
            },
        )
        self.assertIn("부산클럽", list_resp.body.decode("utf-8"))

        detail_resp = main.templates.TemplateResponse(
            "yk55/yk55_club_detail.html",
            {
                "request": request,
                "session": {"user_Role": "ADMIN", "user_Name": "관리자"},
                "bundle": {
                    "club": {
                        "clubNo": 1,
                        "clubCno": 1,
                        "clubName": "부산클럽",
                        "clubNameEng": "BUSAN",
                        "clubNameCn": "釜山",
                        "clubEstdate": "1960-06-01",
                        "clubAddr": "부산시 동구",
                        "clubTel": "051-123-4567",
                        "clubFax": "",
                        "clubEmail": "",
                        "clubSNS": "",
                        "sponsorClubNo": None,
                        "sponsorClubName": None,
                        "memberCount": 42,
                    },
                    "executive55": {
                        "periodNo": 55,
                        "periodTitle": "2025-2026",
                        "isExact55": True,
                        "slogan": "우리는 봉사한다",
                        "officers": [],
                    },
                    "members": [],
                    "services": [],
                    "histories": [],
                    "staffHistory": [],
                    "districtOfficers": [],
                },
                "histories": [],
                "periods": [{"periodNo": 55, "periodTitle": "55주년", "periodTitle2": "2025-2026"}],
                "sponsor_options": [],
                "staff55_ids": {},
                "history_categories": clubs.CLUB_HISTORY_CATEGORIES,
                "can_edit": True,
            },
        )
        detail_body = detail_resp.body.decode("utf-8")
        self.assertIn("55주년(2025-2026) 클럽 집행부 등록·수정", detail_body)
        self.assertIn("4. 주요 지구임원 (0건)", detail_body)

    def test_get_club_district_officers_excludes_past_and_honorary_ranks(self):
        db = RecordingFakeDB([[
            {"periodNo": 56, "periodTitle": "2026-2027", "rankNo": 14, "rankTitle": "전지구총재", "memberNo": 1, "memberName": "홍총재"},
            {"periodNo": 55, "periodTitle": "2025-2026", "rankNo": 14, "rankTitle": "전총재", "memberNo": 1, "memberName": "홍총재"},
            {"periodNo": 55, "periodTitle": "2025-2026", "rankNo": 19, "rankTitle": "전총장", "memberNo": 2, "memberName": "김총장"},
            {"periodNo": 55, "periodTitle": "2025-2026", "rankNo": 18, "rankTitle": "전감사", "memberNo": 3, "memberName": "박감사"},
            {"periodNo": 55, "periodTitle": "2025-2026", "rankNo": 25, "rankTitle": "전국제회장", "memberNo": 4, "memberName": "이회장"},
            {"periodNo": 55, "periodTitle": "2025-2026", "rankNo": 31, "rankTitle": "지역위원장", "memberNo": 5, "memberName": "최위원장"},
            {"periodNo": 55, "periodTitle": "2025-2026", "rankNo": 31, "rankTitle": "지역위원장", "memberNo": 5, "memberName": "최위원장"},
            {"periodNo": 54, "periodTitle": "2024-2025", "rankNo": 12, "rankTitle": "직전지구총재", "memberNo": 1, "memberName": "홍총재"},
            {"periodNo": 54, "periodTitle": "2024-2025", "rankNo": None, "rankTitle": "직전총재", "memberNo": 1, "memberName": "홍총재"},
            {"periodNo": 53, "periodTitle": "2023-2024", "rankNo": 1, "rankTitle": "지구총재", "memberNo": 1, "memberName": "홍총재"},
            {"periodNo": 52, "periodTitle": "2022-2023", "rankNo": 4, "rankTitle": "사무총장", "memberNo": 2, "memberName": "김총장"},
        ]])

        officers = asyncio.run(clubs.get_club_district_officers(42, db))
        self.assertEqual(
            [(o["periodNo"], o["rankTitle"], o["memberName"], o["photoUrl"]) for o in officers],
            [
                (55, "지역위원장", "최위원장", "/api/member_photo/5/55"),
                (53, "지구총재", "홍총재", "/api/member_photo/1/53"),
                (52, "사무총장", "김총장", "/api/member_photo/2/52"),
            ],
        )
        sql_text = db.queries[0][0]
        self.assertIn("d.rankNo NOT IN (12, 14, 18, 19, 25)", sql_text)
        self.assertIn("전지구총재", sql_text)
        self.assertIn("직전총재", sql_text)
        self.assertIn("전총장", sql_text)


if __name__ == "__main__":
    unittest.main()
