import asyncio
import os
import unittest

os.environ.setdefault("dburl", "mysql+asyncmy://test:test@localhost/test")
os.environ.setdefault("cperiod", "56")

from fastapi import HTTPException

import charters
import main


class FakeRow:
    def __init__(self, data):
        if isinstance(data, dict):
            self._mapping = data
            self._tuple = tuple(data.values())
        else:
            self._mapping = {}
            self._tuple = tuple(data)

    def __getitem__(self, idx):
        return self._tuple[idx]


class FakeResult:
    def __init__(self, rows=None, lastrowid=0):
        self._rows = [FakeRow(r) for r in (rows or [])]
        self.lastrowid = lastrowid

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


class ChartersUnitTests(unittest.TestCase):
    def test_extract_charter_from_lc355a_html_separates_revisions_and_sanitizes(self):
        raw = """
        <div class="charter">
            <div style="text-align: right;">
                1982년 4월 14일 개정 <br>
                2022년 3월 26일 개정 <br>
            </div>
            <script>alert('xss')</script>
            <dl>
                <dt onclick="bad()">제 1 장 총칙</dt>
                <dd class="a_list"><p>제1조 명 칭</p>&nbsp;&nbsp;내용입니다.<br></dd>
            </dl>
        </div>
        """
        rev_text, body_html = charters.extract_charter_from_lc355a_html(raw)
        self.assertEqual(rev_text, "1982년 4월 14일 개정\n2022년 3월 26일 개정")
        self.assertIn("<dt>제 1 장 총칙</dt>", body_html)
        self.assertIn("<p>제1조 명 칭</p>", body_html)
        self.assertNotIn("<script>", body_html)
        self.assertNotIn("onclick", body_html)

    def test_text_to_charter_html_and_parse_toc(self):
        sample = (
            "제 1 장 총칙\n"
            "제1조 명칭\n"
            "이 조직의 명칭은 355-A지구라 한다.\n"
            "제 4 장 대회 및 위원\n"
            "제 1 절 연차대회\n"
            "제19조 연차대회\n"
            "매년 개최한다.\n"
            "부 칙\n"
            "제1조 시행일\n"
            "즉시 시행한다.\n"
        )
        converted = charters.text_to_charter_html(sample)
        toc = charters.parse_charter_toc(converted)
        self.assertEqual(
            toc,
            [
                {"type": "chapter", "title": "제 1 장 총칙"},
                {"type": "article", "title": "제1조 명칭"},
                {"type": "chapter", "title": "제 4 장 대회 및 위원"},
                {"type": "section", "title": "제 1 절 연차대회"},
                {"type": "article", "title": "제19조 연차대회"},
                {"type": "chapter", "title": "부 칙"},
                {"type": "article", "title": "제1조 시행일"},
            ],
        )

    def test_save_charter_version_new_version_archives_previous_and_publishes(self):
        db = RecordingFakeDB([
            [{"docNo": 9, "currentVersionNo": 1}],  # doc lookup
            [],  # archive previous published
            FakeResult([], lastrowid=2),  # insert new version
            [],  # update doc currentVersionNo
        ])
        new_ver = asyncio.run(
            charters.save_charter_version(
                doc_no=9,
                save_mode="new_version",
                version_label="2026.03.28 개정",
                revision_date="2026-03-28",
                revision_history_text="1982년 4월 14일 개정\n2026년 3월 28일 개정",
                revision_note="정기총회 개정",
                content_html="<dl><dt>제 1 장 총칙</dt><dd><p>제1조 명칭</p>본문</dd></dl>",
                user_no=1,
                db=db,
            )
        )
        self.assertEqual(new_ver, 2)
        self.assertTrue(db.committed)
        self.assertIn("SET status = 'ARCHIVED'", db.queries[1][0])
        self.assertEqual(db.queries[2][1]["status"], "PUBLISHED")
        self.assertIn("SET currentVersionNo = :versionNo", db.queries[3][0])

    def test_save_charter_version_draft_does_not_overwrite_published(self):
        db = RecordingFakeDB([
            [{"docNo": 9, "currentVersionNo": 1}],
            FakeResult([], lastrowid=3),
        ])
        draft_ver = asyncio.run(
            charters.save_charter_version(
                doc_no=9,
                save_mode="draft",
                version_label="초안",
                revision_date="",
                revision_history_text="",
                revision_note="검토중",
                content_html="<dl><dt>제 1 장</dt><dd>내용</dd></dl>",
                user_no=1,
                db=db,
            )
        )
        self.assertEqual(draft_ver, 3)
        self.assertEqual(len(db.queries), 2)
        self.assertEqual(db.queries[1][1]["status"], "DRAFT")

    def test_publish_charter_version_switches_active_version(self):
        db = RecordingFakeDB([
            [{"versionNo": 1}],
            [],
            [],
            [],
        ])
        asyncio.run(charters.publish_charter_version(9, 1, db))
        self.assertTrue(db.committed)
        self.assertIn("SET status = 'ARCHIVED'", db.queries[1][0])
        self.assertIn("SET status = 'PUBLISHED'", db.queries[2][0])
        self.assertEqual(db.queries[3][1]["versionNo"], 1)

        missing_db = RecordingFakeDB([[]])
        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(charters.publish_charter_version(9, 999, missing_db))
        self.assertEqual(ctx.exception.status_code, 404)

    def test_charter_routes_registered_on_main_app(self):
        route_paths = {route.path for route in main.app.routes}
        self.assertIn("/api/yk55/charters", route_paths)
        self.assertIn("/api/yk55/charters/{doc_no:int}", route_paths)
        self.assertIn("/api/yk55/charters/{doc_no:int}/versions/{version_no:int}", route_paths)
        self.assertIn("/yk55charter", route_paths)
        self.assertIn("/yk55charter/docs/{doc_no:int}", route_paths)
        self.assertIn("/yk55charter/docs/{doc_no:int}/versions/save", route_paths)
        self.assertIn("/yk55charter/docs/{doc_no:int}/versions/{version_no:int}/publish", route_paths)

    def test_charter_html_templates_render_without_missing_includes(self):
        from starlette.requests import Request

        scope = {
            "type": "http",
            "method": "GET",
            "path": "/yk55charter",
            "headers": [],
            "query_string": b"",
            "app": main.app,
            "router": main.app.router,
        }
        request = Request(scope)

        list_resp = main.templates.TemplateResponse(
            "yk55/yk55_charter_list.html",
            {
                "request": request,
                "session": {"user_Role": "ADMIN", "user_Name": "관리자"},
                "docs": [
                    {
                        "docNo": 9,
                        "sortNo": 9,
                        "docCategory": "355-A지구 헌장",
                        "docTitle": "355-A지구 헌장 및 부칙",
                        "versionLabel": "2022.03.26 개정",
                        "revisionDate": "2022-03-26",
                        "versionCount": 1,
                    }
                ],
                "categories": charters.CHARTER_CATEGORIES,
            },
        )
        self.assertIn("355-A지구 헌장 및 부칙", list_resp.body.decode("utf-8"))

        detail_resp = main.templates.TemplateResponse(
            "yk55/yk55_charter_detail.html",
            {
                "request": request,
                "session": {"user_Role": "ADMIN", "user_Name": "관리자"},
                "doc": {
                    "docNo": 9,
                    "sortNo": 9,
                    "docCategory": "355-A지구 헌장",
                    "docTitle": "355-A지구 헌장 및 부칙",
                    "currentVersionNo": 1,
                    "activeVersion": {
                        "versionNo": 1,
                        "versionLabel": "2022.03.26 개정",
                        "revisionDate": "2022-03-26",
                        "revisionHistoryText": "1982년 4월 14일 개정",
                        "revisionNote": "초기 등록",
                        "contentHtml": "<dl><dt>제 1 장 총칙</dt><dd><p>제1조 명칭</p>본문</dd></dl>",
                        "status": "PUBLISHED",
                    },
                    "versions": [
                        {
                            "versionNo": 1,
                            "versionLabel": "2022.03.26 개정",
                            "revisionDate": "2022-03-26",
                            "status": "PUBLISHED",
                            "isCurrent": True,
                            "revisionNote": "초기 등록",
                            "regDate": "2026-12-04 23:15",
                        }
                    ],
                },
                "categories": charters.CHARTER_CATEGORIES,
                "version_contents": {1: "<dl><dt>제 1 장 총칙</dt></dl>"},
            },
        )
        self.assertIn("새 버전으로 저장 및 게시", detail_resp.body.decode("utf-8"))

    def test_convert_international_charter_html_preserves_sections_tables_and_toc(self):
        sample_html = """
        <main>
          <section id="intro" class="card">
            <h3 class="article-title">국제라이온스협회 목적 · 소망서 · 임무서</h3>
            <p>본문 설명</p>
          </section>
          <section id="const-1" class="card">
            <h3 class="article-title">제1조 - 명칭</h3>
            <ol type="a"><li>항목</li></ol>
          </section>
          <section id="bylaw-12" class="card bylaws-card">
            <h3 class="article-title">제12조 - 회비</h3>
            <table><thead><tr><th>시기</th><th>회비</th></tr></thead><tbody><tr><td>현행</td><td>US$25.00</td></tr></tbody></table>
          </section>
        </main>
        """
        converted = charters.convert_international_charter_html(sample_html)
        self.assertIn("<dt>개요 · 목적 및 임원진</dt>", converted)
        self.assertIn("<dt>제1부 국제 헌장 (제1조~제9조)</dt>", converted)
        self.assertIn("<dt>제2부 부칙 (제8조~제14조)</dt>", converted)
        self.assertIn('<ol type="a">', converted)
        self.assertIn("US$25.00", converted)

        toc = charters.parse_charter_toc(converted)
        self.assertIn({"type": "chapter", "title": "제2부 부칙 (제8조~제14조)"}, toc)
        self.assertIn({"type": "article", "title": "제12조 - 회비"}, toc)
        self.assertIn({"type": "section", "title": "국제라이온스협회 목적 · 소망서 · 임무서"}, toc)


if __name__ == "__main__":
    unittest.main()
