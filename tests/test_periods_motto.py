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


if __name__ == "__main__":
    unittest.main()
