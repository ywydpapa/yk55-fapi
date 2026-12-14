import asyncio
from datetime import datetime
import os
import unittest

os.environ.setdefault("dburl", "mysql+asyncmy://test:test@localhost/test")
os.environ.setdefault("cperiod", "56")

import main
import news


class FakeMappingsResult:
    def __init__(self, rows):
        self._rows = list(rows)

    def first(self):
        return self._rows[0] if self._rows else None

    def all(self):
        return self._rows


class FakeResult:
    def __init__(self, rows=None, lastrowid=0, rowcount=1):
        self._dicts = [dict(r) for r in (rows or [])]
        self._rows = [tuple(r.values()) for r in self._dicts]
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


class NewsUnitTests(unittest.TestCase):
    def test_news_routes_registered_on_main_app(self):
        route_paths = {route.path for route in main.app.routes}
        self.assertIn("/api/yk55/news", route_paths)
        self.assertIn("/api/yk55/news/{news_no:int}", route_paths)
        self.assertIn("/api/news/media/{filename}", route_paths)
        self.assertIn("/yk55news", route_paths)
        self.assertIn("/yk55news/new", route_paths)
        self.assertIn("/yk55news/{news_no:int}", route_paths)
        self.assertIn("/yk55news/{news_no:int}/edit", route_paths)
        self.assertIn("/yk55news/images", route_paths)

    def test_sanitize_news_html_strips_xss_and_keeps_safe_media_and_links(self):
        dirty = (
            '<p onclick="alert(1)">55주년 기념대회 안내</p>'
            '<script>alert("xss")</script>'
            '<img src="/api/news/media/0123456789abcdef0123456789abcdef.png" onerror="x()">'
            '<img src="javascript:alert(1)">'
            '<a href="https://www.lionsclubs.org/ko" target="_blank">원문</a>'
            '<a href="javascript:evil()">악성링크</a>'
        )
        cleaned = news.sanitize_news_html(dirty)
        self.assertNotIn("<script", cleaned)
        self.assertNotIn("onclick", cleaned)
        self.assertNotIn("onerror", cleaned)
        self.assertNotIn("javascript:", cleaned)
        self.assertIn('/api/news/media/0123456789abcdef0123456789abcdef.png', cleaned)
        self.assertIn('href="https://www.lionsclubs.org/ko"', cleaned)
        self.assertIn('rel="noopener noreferrer"', cleaned)

    def test_create_news_item_auto_summarizes_and_extracts_first_image(self):
        db = RecordingFakeDB([FakeResult([], lastrowid=7)])
        new_id = asyncio.run(
            news.create_news_item(
                category="지구소식",
                title="제55회 지구연차대회 개최 안내",
                summary=None,
                content_html=(
                    '<p>국제라이온스협회 355-A지구 연차대회가 열립니다.</p>'
                    '<img src="/api/news/media/abcdef0123456789abcdef0123456789.png">'
                ),
                thumbnail_url=None,
                source_name="355-A지구 사무국",
                source_url="https://yk55.lc355a.kr",
                published_date="2026-12-14",
                is_pinned=True,
                status="PUBLISHED",
                user_no=1,
                db=db,
            )
        )
        self.assertEqual(new_id, 7)
        self.assertTrue(db.committed)
        insert_params = db.queries[0][1]
        self.assertEqual(insert_params["isPinned"], 1)
        self.assertEqual(
            insert_params["thumbnailUrl"],
            "/api/news/media/abcdef0123456789abcdef0123456789.png",
        )
        self.assertIn("연차대회가 열립니다.", insert_params["summary"])

    def test_get_news_list_and_detail_increment_view(self):
        sample_row = {
            "newsNo": 1,
            "category": "지구소식",
            "title": "창립 55주년 기념사업 소식",
            "summary": "기념 봉사활동 진행",
            "contentHtml": "<p>상세 본문</p>",
            "thumbnailUrl": "/api/news/media/0123456789abcdef0123456789abcdef.png",
            "sourceName": "홍보분과",
            "sourceUrl": "https://www.lionsclubs.org/ko",
            "publishedDate": "2026-12-14",
            "isPinned": 1,
            "status": "PUBLISHED",
            "viewCount": 5,
            "authorName": "관리자",
            "regDate": datetime(2026, 12, 14, 15, 0),
            "modDate": None,
        }
        list_db = RecordingFakeDB([[sample_row]])
        items = asyncio.run(news.get_news_list(list_db, category="지구소식"))
        self.assertEqual(len(items), 1)
        self.assertTrue(items[0]["isPinned"])
        self.assertEqual(items[0]["viewCount"], 5)

        detail_db = RecordingFakeDB([[sample_row], FakeResult([])])
        detail = asyncio.run(news.get_news_detail(1, detail_db, increment_view=True))
        self.assertEqual(detail["viewCount"], 6)
        self.assertIn("<p>상세 본문</p>", detail["contentHtml"])
        self.assertTrue(detail_db.committed)

    def test_news_html_templates_render_without_missing_includes(self):
        from starlette.requests import Request

        scope = {
            "type": "http",
            "method": "GET",
            "path": "/yk55news",
            "headers": [],
            "query_string": b"",
            "app": main.app,
            "router": main.app.router,
        }
        request = Request(scope)
        sample_news = {
            "newsNo": 1,
            "category": "지구소식",
            "title": "테스트 뉴스",
            "summary": "요약",
            "contentHtml": "<p>본문</p>",
            "thumbnailUrl": None,
            "sourceName": "355-A지구",
            "sourceUrl": None,
            "publishedDate": "2026-12-14",
            "isPinned": True,
            "status": "PUBLISHED",
            "viewCount": 3,
        }

        list_resp = main.templates.TemplateResponse(
            "yk55/yk55_news_list.html",
            {
                "request": request,
                "session": {"user_Role": "ADMIN", "user_Name": "관리자"},
                "news_items": [sample_news],
                "categories": news.NEWS_CATEGORIES,
                "selected_category": "전체",
                "search_query": "",
            },
        )
        self.assertIn("제9장 최신뉴스 관리", list_resp.body.decode("utf-8"))

        form_resp = main.templates.TemplateResponse(
            "yk55/yk55_news_form.html",
            {
                "request": request,
                "session": {"user_Role": "ADMIN", "user_Name": "관리자"},
                "edit_mode": False,
                "categories": news.NEWS_CATEGORIES,
                "news": sample_news,
                "form_action": "/yk55news/new",
            },
        )
        self.assertIn("새 최신뉴스 작성", form_resp.body.decode("utf-8"))

        detail_resp = main.templates.TemplateResponse(
            "yk55/yk55_news_detail.html",
            {
                "request": request,
                "session": {"user_Role": "ADMIN", "user_Name": "관리자"},
                "news": sample_news,
            },
        )
        self.assertIn("테스트 뉴스", detail_resp.body.decode("utf-8"))

    def test_admin_and_non_admin_news_endpoints(self):
        from fastapi import HTTPException
        from starlette.requests import Request

        def find_endpoint(path: str, method: str):
            for route in main.app.routes:
                if getattr(route, "path", None) == path and method in getattr(route, "methods", set()):
                    return route.endpoint
            raise AssertionError(f"Route not found: {method} {path}")

        list_endpoint = find_endpoint("/yk55news", "GET")
        create_endpoint = find_endpoint("/yk55news/new", "POST")
        media_endpoint = find_endpoint("/api/news/media/{filename}", "GET")

        # Non-admin (CUSER) only queries PUBLISHED items
        cuser_req = Request(
            {
                "type": "http",
                "method": "GET",
                "path": "/yk55news",
                "headers": [],
                "query_string": b"",
                "app": main.app,
                "router": main.app.router,
                "session": {"user_Role": "CUSER", "user_Name": "클럽사용자"},
            }
        )
        cuser_db = RecordingFakeDB([[]])
        asyncio.run(list_endpoint(cuser_req, category=None, q=None, db=cuser_db, user_no=2))
        self.assertIn("n.status = 'PUBLISHED'", cuser_db.queries[0][0])

        # ADMIN sees drafts as well
        admin_req = Request(
            {
                "type": "http",
                "method": "GET",
                "path": "/yk55news",
                "headers": [],
                "query_string": b"",
                "app": main.app,
                "router": main.app.router,
                "session": {"user_Role": "ADMIN", "user_Name": "관리자"},
            }
        )
        admin_db = RecordingFakeDB([[]])
        asyncio.run(list_endpoint(admin_req, category=None, q=None, db=admin_db, user_no=1))
        self.assertNotIn("n.status = 'PUBLISHED'", admin_db.queries[0][0])

        # Invalid/empty form redirects back to /yk55news/new?error=...
        create_db = RecordingFakeDB([])
        resp = asyncio.run(
            create_endpoint(
                category="지구소식",
                title="제목만 있고 본문 없음",
                summary=None,
                contentHtml="<script>alert(1)</script>",
                thumbnailUrl=None,
                thumbnailFile=None,
                sourceName=None,
                sourceUrl=None,
                publishedDate="2026-12-14",
                isPinned=None,
                status="PUBLISHED",
                db=create_db,
                user_no=1,
            )
        )
        self.assertEqual(resp.status_code, 303)
        self.assertIn("/yk55news/new?error=", resp.headers["location"])

        # Media endpoint rejects invalid filename / path traversal
        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(media_endpoint("../etc/passwd"))
        self.assertEqual(ctx.exception.status_code, 404)


if __name__ == "__main__":
    unittest.main()
