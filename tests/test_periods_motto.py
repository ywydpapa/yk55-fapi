import asyncio
import os
import unittest

os.environ.setdefault("dburl", "mysql+asyncmy://test:test@localhost/test")
os.environ.setdefault("cperiod", "56")

import main


class FakeRow:
    def __init__(self, data):
        self._mapping = data


class FakeResult:
    def __init__(self, rows):
        self._rows = [FakeRow(row) for row in rows]

    def fetchall(self):
        return self._rows


class FakePeriodsDB:
    def __init__(self, rows):
        self.rows = rows
        self.last_query = None
        self.last_params = None

    async def execute(self, statement, params=None):
        self.last_query = str(statement)
        self.last_params = params
        return FakeResult(self.rows)


class PeriodsMottoApiTests(unittest.TestCase):
    def test_api_yk55_periods_includes_governor_and_motto(self):
        sample_rows = [
            {
                "periodNo": 1,
                "yearFr": "1971-07-01",
                "yearTo": "1972-06-30",
                "periodTitle": "1주년",
                "periodTitle2": "1971-1972",
                "governorName": "강재호",
                "governorClub": "남부산클럽",
                "governorSlogan": "아름다운 지구의 전통을 수립하자",
            }
        ]
        db = FakePeriodsDB(sample_rows)

        result = asyncio.run(main.api_yk55_periods(db=db))

        self.assertEqual(result, sample_rows)
        self.assertIn("yk_serveHist", db.last_query)
        self.assertIn("serveType = 'MOTTO'", db.last_query)
        self.assertIn("governorSlogan", db.last_query)
        self.assertEqual(db.last_params, {"xapp": "1000010000"})

    def test_api_yk55_district_officers_returns_all_officers_with_photo_url(self):
        sample_rows = [
            {
                "dstaffNo": 101,
                "periodNo": 55,
                "memberNo": 208,
                "memberName": "김용권",
                "clubName": "동백클럽",
                "rankTitle": "지구총재",
                "rankNo": 1,
                "sortNo": 50,
            },
            {
                "dstaffNo": 202,
                "periodNo": 55,
                "memberNo": 999,
                "memberName": "홍길동",
                "clubName": "부산클럽",
                "rankTitle": "전총재",
                "rankNo": 10,
                "sortNo": 60,
            },
        ]
        db = FakePeriodsDB(sample_rows)

        result = asyncio.run(main.api_yk55_district_officers(periodno=55, db=db))

        self.assertEqual(len(result), 2)
        self.assertEqual(result[0]["photoUrl"], "/api/member_photo/208/55")
        self.assertEqual(result[1]["photoUrl"], "/api/member_photo/999/55")
        self.assertIn("yk_distStaff", db.last_query)
        self.assertEqual(db.last_params, {"xapp": "1000010000", "pno": 55})

    def test_api_yk55_clubs_excludes_club_zero(self):
        sample_rows = [
            {
                "clubNo": 1,
                "clubCno": 1,
                "clubName": "부산클럽",
                "clubNameEng": "BUSAN LIONS CLUB",
                "clubEstdate": "1960-06-01",
                "clubAddr": "부산 중구 중앙대로 124",
                "clubTel": "051-645-0882",
                "memberCount": 59,
            }
        ]
        db = FakePeriodsDB(sample_rows)

        result = asyncio.run(main.api_yk55_clubs(db=db))

        self.assertEqual(result, sample_rows)
        self.assertIn("yk_club", db.last_query)
        self.assertIn("a.clubNo > 0", db.last_query)
        self.assertEqual(db.last_params, {"xapp": "1000010000"})


if __name__ == "__main__":
    unittest.main()
