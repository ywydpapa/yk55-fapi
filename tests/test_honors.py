import asyncio
from io import BytesIO
import os
import unittest

os.environ.setdefault("dburl", "mysql+asyncmy://test:test@localhost/test")
os.environ.setdefault("cperiod", "56")

from fastapi import HTTPException
from openpyxl import Workbook
from PIL import Image

import honors
import main


class FakeRow:
    def __init__(self, data):
        self._mapping = data


class FakeResult:
    def __init__(self, rows):
        self._rows = [FakeRow(row) for row in rows]

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


class SequenceFakeDB:
    def __init__(self, responses):
        self.responses = list(responses)
        self.queries = []

    async def execute(self, statement, params=None):
        self.queries.append((str(statement), params))
        rows = self.responses.pop(0) if self.responses else []
        return FakeResult(rows)


def _make_workbook_bytes(headers, rows):
    wb = Workbook()
    ws = wb.active
    ws.append(headers)
    for r in rows:
        ws.append(r)
    buf = BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


class HonorsUnitTests(unittest.TestCase):
    def test_donor_template_and_parse_mjf_usd(self):
        template_bytes = honors.build_donor_template_bytes("MJF")
        self.assertGreater(len(template_bytes), 100)

        xlsx = _make_workbook_bytes(
            ["클럽명", "회원명", "기부금액($)", "비고"],
            [
                ["부산클럽", "홍길동", "$1,000", "PMJF"],
                ["동백클럽", "김라이온", 2000, "2구좌"],
            ],
        )
        parsed = honors.parse_donor_workbook(xlsx, "MJF")
        self.assertEqual(len(parsed), 2)
        self.assertEqual(parsed[0]["clubName"], "부산클럽")
        self.assertEqual(parsed[0]["memberName"], "홍길동")
        self.assertEqual(parsed[0]["amount"], 1000)
        self.assertEqual(parsed[0]["currency"], "USD")
        self.assertEqual(parsed[0]["memo"], "PMJF")
        self.assertEqual(parsed[1]["amount"], 2000)

    def test_donor_template_and_parse_life_no_amount(self):
        template_bytes = honors.build_donor_template_bytes("LIFE")
        self.assertGreater(len(template_bytes), 100)

        xlsx = _make_workbook_bytes(
            ["클럽명", "회원명", "비고"],
            [
                ["남부산클럽", "이봉사", "평생회원"],
                ["", "박회원", None],
            ],
        )
        parsed = honors.parse_donor_workbook(xlsx, "LIFE")
        self.assertEqual(len(parsed), 2)
        self.assertEqual(parsed[0]["amount"], 0)
        self.assertEqual(parsed[1]["clubName"], "미지정")

    def test_donor_parse_hall_krw(self):
        xlsx = _make_workbook_bytes(
            ["클럽명", "회원명", "기부금액(원)", "비고"],
            [["부산클럽", "최기탁", "5,000,000원", ""]],
        )
        parsed = honors.parse_donor_workbook(xlsx, "HALL")
        self.assertEqual(parsed[0]["amount"], 5000000)
        self.assertEqual(parsed[0]["currency"], "KRW")

    def test_convention_member_template_and_parse(self):
        template_bytes = honors.build_convention_member_template_bytes()
        self.assertGreater(len(template_bytes), 100)

        xlsx = _make_workbook_bytes(
            ["클럽명", "회원명", "직책/비고"],
            [
                ["부산클럽", "김총재", "지구총재"],
                ["동백클럽", "이회원", ""],
            ],
        )
        parsed = honors.parse_convention_member_workbook(xlsx)
        self.assertEqual(len(parsed), 2)
        self.assertEqual(parsed[0]["roleTitle"], "지구총재")
        self.assertIsNone(parsed[1]["roleTitle"])

    def test_normalize_convention_photo_valid_and_invalid(self):
        img = Image.new("RGBA", (2400, 1200), (20, 40, 80, 200))
        raw = BytesIO()
        img.save(raw, format="PNG")
        normalized = honors.normalize_convention_photo(raw.getvalue())
        with Image.open(BytesIO(normalized)) as out_img:
            self.assertEqual(out_img.format, "JPEG")
            self.assertLessEqual(out_img.width, 1920)
            self.assertLessEqual(out_img.height, 1920)

        with self.assertRaises(HTTPException) as ctx:
            honors.normalize_convention_photo(b"not-an-image")
        self.assertEqual(ctx.exception.status_code, 400)

    def test_get_honor_donors_grouped_calculates_totals(self):
        rows = [
            {
                "donorNo": 1,
                "donorType": "MJF",
                "clubNo": 1,
                "clubName": "부산클럽",
                "memberNo": None,
                "memberName": "홍길동",
                "amount": 1000,
                "currency": "USD",
                "memo": "MJF",
                "sortNo": 1,
                "clubOrder": 1,
            },
            {
                "donorNo": 2,
                "donorType": "MJF",
                "clubNo": 1,
                "clubName": "부산클럽",
                "memberNo": None,
                "memberName": "김철수",
                "amount": 3000,
                "currency": "USD",
                "memo": "PMJF",
                "sortNo": 2,
                "clubOrder": 1,
            },
            {
                "donorNo": 3,
                "donorType": "MJF",
                "clubNo": 2,
                "clubName": "남부산클럽",
                "memberNo": None,
                "memberName": "이영희",
                "amount": 2000,
                "currency": "USD",
                "memo": "",
                "sortNo": 1,
                "clubOrder": 2,
            },
        ]
        db = SequenceFakeDB([rows])
        result = asyncio.run(honors.get_honor_donors_grouped("MJF", db))
        self.assertEqual(result["donorType"], "MJF")
        self.assertEqual(result["currency"], "USD")
        self.assertTrue(result["hasAmount"])
        self.assertEqual(result["totalClubs"], 2)
        self.assertEqual(result["totalMembers"], 3)
        self.assertEqual(result["totalAmount"], 6000)
        self.assertEqual(result["clubs"][0]["clubName"], "부산클럽")
        self.assertEqual(result["clubs"][0]["totalAmount"], 4000)
        self.assertEqual(result["clubs"][0]["memberCount"], 2)

    def test_get_conventions_list_and_detail(self):
        list_db = SequenceFakeDB([
            [
                {
                    "convNo": 10,
                    "convType": "INTL",
                    "roundNo": 106,
                    "roundTitle": "제106차 멜버른 국제대회",
                    "eventYear": "2024",
                    "location": "호주 멜버른",
                    "sketchContent": "성대한 국제대회 스케치",
                    "memberCount": 12,
                    "photoCount": 10,
                    "thumbnailFile": "abcdef0123456789abcdef0123456789.jpg",
                }
            ]
        ])
        items = asyncio.run(honors.get_conventions_list("INTL", list_db))
        self.assertEqual(len(items), 1)
        self.assertEqual(
            items[0]["thumbnailUrl"],
            "/api/yk55/convention-media/abcdef0123456789abcdef0123456789.jpg",
        )
        self.assertEqual(items[0]["photoCount"], 10)

        detail_db = SequenceFakeDB([
            [
                {
                    "convNo": 10,
                    "convType": "INTL",
                    "roundNo": 106,
                    "roundTitle": "제106차 멜버른 국제대회",
                    "eventYear": "2024",
                    "location": "호주 멜버른",
                    "sketchContent": "<p>스케치 본문</p>",
                }
            ],
            [
                {
                    "cmNo": 1,
                    "convNo": 10,
                    "clubNo": None,
                    "clubName": "부산클럽",
                    "memberNo": None,
                    "memberName": "홍길동",
                    "roleTitle": "지구총재",
                    "sortNo": 1,
                }
            ],
            [
                {
                    "photoNo": 5,
                    "convNo": 10,
                    "fileName": "abcdef0123456789abcdef0123456789.jpg",
                    "caption": "개회식",
                    "sortNo": 1,
                }
            ],
        ])
        detail = asyncio.run(honors.get_convention_detail(10, detail_db))
        self.assertEqual(detail["memberCount"], 1)
        self.assertEqual(detail["photoCount"], 1)
        self.assertEqual(
            detail["photos"][0]["url"],
            "/api/yk55/convention-media/abcdef0123456789abcdef0123456789.jpg",
        )

    def test_routes_registered_on_main_app(self):
        route_paths = {route.path for route in main.app.routes}
        self.assertIn("/api/yk55/honors/{donor_type}", route_paths)
        self.assertIn("/api/yk55/conventions/{conv_type}", route_paths)
        self.assertIn("/api/yk55/conventions/detail/{conv_no:int}", route_paths)
        self.assertIn("/api/yk55/convention-media/{filename}", route_paths)
        self.assertIn("/yk55mjfhist", route_paths)
        self.assertIn("/yk55mjfhist/conventions/{conv_no:int}/photos/upload", route_paths)


if __name__ == "__main__":
    unittest.main()
