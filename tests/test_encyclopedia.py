import asyncio
import os
import unittest

os.environ.setdefault("dburl", "mysql+asyncmy://test:test@localhost/test")
os.environ.setdefault("cperiod", "56")

import encyclopedia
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


class EncyclopediaUnitTests(unittest.TestCase):
    def test_sanitize_encyclopedia_html_allows_safe_images_and_strips_xss(self):
        raw = """
        <div class="charter">
            <script>alert('xss')</script>
            <dl>
                <dt onclick="bad()">국제재단 조직도</dt>
                <dd class="rich-body">
                    <img src="/static/img/encyclopedia/lcif_org_chart.jpg" alt="조직도" onerror="alert(1)">
                    <img src="javascript:alert(2)" alt="bad">
                </dd>
            </dl>
        </div>
        """
        cleaned = encyclopedia.sanitize_encyclopedia_html(raw)
        self.assertIn('src="/static/img/encyclopedia/lcif_org_chart.jpg"', cleaned)
        self.assertNotIn("<script>", cleaned)
        self.assertNotIn("onclick", cleaned)
        self.assertNotIn("onerror", cleaned)
        self.assertNotIn("javascript:", cleaned)

    def test_convert_korealions_lcif_intro_html_and_parse_toc(self):
        sample = """
        <!-- 내용부분 시작 -->
        <p class=" text-justify">국제라이온스재단은 1968년에 설립되었다.</p>
        <h3>국제재단이사장</h3>
        <p class=" text-justify">세계 각 지역을 방문한다.</p>
        <h3>국제재단 집행위원회</h3>
        <ul><li>핵심 역할을 한다.</li></ul>
        <table>
            <tr><th>구분</th><th>성명</th><th>직책</th></tr>
            <tr><td>위원장</td><td>A.P. Singh</td><td>국제재단 이사장</td></tr>
            <tr><td rowspan="2">위원</td><td>Mark S. Lyon</td><td>국제회장</td></tr>
            <tr><td>Dr. Manoj Shah</td><td>국제1부회장</td></tr>
        </table>
        <h3>국제재단이사회</h3>
        <p class=" text-justify">최종 책임을 갖는다.</p>
        <h3>국제재단 임원</h3>
        <p class=" text-justify">자원봉사자들이다.</p>
        <h3>인도주의상</h3>
        <p class=" text-justify">최고 US$250,000 교부금을 지급한다.</p>
        <h3>주요 성과</h3>
        <div><h3 class="zblack font-weight5">1968</h3></div>
        <div><p><ul><li>국제재단(LCIF) 설립.</li></ul></p></div>
        <!-- 내용부분 끝 -->
        """
        converted = encyclopedia.convert_korealions_lcif_intro_html(
            sample,
            committee_groups=[("(1) 집행위원회", ["A.P. Singh 국제재단 이사장"])],
        )
        self.assertIn("A.P. Singh", converted)
        self.assertIn("Dr. Manoj Shah", converted)
        self.assertIn("/static/img/encyclopedia/lcif_org_chart.jpg", converted)
        self.assertIn("1968", converted)

        toc = encyclopedia.parse_encyclopedia_toc(converted)
        chapter_titles = [e["title"] for e in toc if e["type"] == "chapter"]
        self.assertEqual(
            chapter_titles,
            [
                "개요 및 재단 임원",
                "국제재단 집행위원회 (2026-2027)",
                "국제재단이사회 및 위원회",
                "국제재단 조직도",
                "인도주의상",
                "국제재단의 주요 성과 (1968~2020)",
            ],
        )

    def test_save_encyclopedia_version_publishes_new_version(self):
        db = RecordingFakeDB([
            [{"docNo": 4, "currentVersionNo": None}],
            [],
            FakeResult([], lastrowid=1),
            [],
        ])
        new_ver = asyncio.run(
            encyclopedia.save_encyclopedia_version(
                doc_no=4,
                save_mode="new_version",
                version_label="2026-2027",
                revision_date="2026-12-05",
                revision_history_text="출처: 한국연합회",
                revision_note="초기 등록",
                content_html='<div class="charter"><dl><dt>개요</dt><dd class="rich-body"><p>본문</p></dd></dl></div>',
                user_no=1,
                db=db,
            )
        )
        self.assertEqual(new_ver, 1)
        self.assertTrue(db.committed)

    def test_encyclopedia_routes_registered(self):
        route_paths = {route.path for route in main.app.routes}
        self.assertIn("/api/yk55/encyclopedia", route_paths)
        self.assertIn("/api/yk55/encyclopedia/{doc_no:int}", route_paths)
        self.assertIn("/api/yk55/encyclopedia/{doc_no:int}/versions/{version_no:int}", route_paths)
        self.assertIn("/yk55encyclopedia", route_paths)
        self.assertIn("/yk55encyclopedia/docs/{doc_no:int}", route_paths)
        self.assertIn("/yk55encyclopedia/docs/{doc_no:int}/sync-lionpress", route_paths)

    def test_sanitize_encyclopedia_html_allows_safe_links_and_blocks_unsafe_href(self):
        raw = """
        <div class="charter">
            <dl>
                <dt>라이온지</dt>
                <dd class="rich-body">
                    <a href="http://www.lionpress.co.kr/data_file/MIRAE_BOARD/1795675626.pdf" target="_blank" onclick="xss()">PDF 보기</a>
                    <a href="javascript:alert(1)">위험 링크</a>
                </dd>
            </dl>
        </div>
        """
        cleaned = encyclopedia.sanitize_encyclopedia_html(raw)
        self.assertIn('href="http://www.lionpress.co.kr/data_file/MIRAE_BOARD/1795675626.pdf"', cleaned)
        self.assertIn('rel="noopener noreferrer"', cleaned)
        self.assertNotIn("onclick", cleaned)
        self.assertNotIn("javascript:", cleaned)

    def test_build_lionpress_encyclopedia_html_groups_by_year_and_parses_toc(self):
        html_out = encyclopedia.build_lionpress_encyclopedia_html(
            "2026-2027",
            [("발행인 | 직권위원", "최순탁(2025-2027 국제이사)")],
            [
                {
                    "idx": "19791",
                    "title": "2026년 12월호",
                    "year": 2026,
                    "month": 12,
                    "date": "2026-11-26",
                    "pdfUrl": "http://www.lionpress.co.kr/data_file/MIRAE_BOARD/1795675626.pdf",
                    "ebookUrl": "http://www.lionpress.co.kr/ebook/202612/index.html",
                },
                {
                    "idx": "19286",
                    "title": "2018년 10월호",
                    "year": 2018,
                    "month": 10,
                    "date": "2018-11-06",
                    "pdfUrl": "http://www.lionpress.co.kr/data_file/MIRAE_BOARD/1542071675.pdf",
                    "ebookUrl": "",
                },
            ],
        )
        self.assertIn("최순탁(2025-2027 국제이사)", html_out)
        self.assertIn("2026년 12월호", html_out)
        self.assertIn("1795675626.pdf", html_out)
        toc = encyclopedia.parse_encyclopedia_toc(html_out)
        chapters = [t["title"] for t in toc if t["type"] == "chapter"]
        self.assertEqual(
            chapters,
            [
                "라이온지 소개 · 위원회 (2026-2027)",
                "2026년 라이온지 (PDF)",
                "2018~2019년 라이온지 (PDF)",
            ],
        )

    def test_build_lionsclubs_website_encyclopedia_html_and_toc(self):
        html_out = encyclopedia.build_lionsclubs_website_encyclopedia_html()
        self.assertIn("https://www.lionsclubs.org/ko", html_out)
        self.assertIn("https://portal.lionsclubs.org", html_out)
        self.assertIn("http://www.lc355a.or.kr/", html_out)
        toc = encyclopedia.parse_encyclopedia_toc(html_out)
        chapters = [t["title"] for t in toc if t["type"] == "chapter"]
        self.assertEqual(
            chapters,
            [
                "국제협회 공식 한국어 홈페이지",
                "주요 메뉴 및 바로가기 (lionsclubs.org/ko)",
                "라이온 포털 (Lion Portal) 및 회원 자료실",
                "관련 공식 사이트 (한국연합회 · 355-A지구 · 라이온지)",
            ],
        )

    def test_build_lions_day_un_encyclopedia_html_and_toc(self):
        html_out = encyclopedia.build_lions_day_un_encyclopedia_html()
        self.assertIn(
            "https://www.lionsclubs.org/ko/start-our-approach/lions-advocacy/lions-day-united-nations",
            html_out,
        )
        self.assertIn("1945", html_out)
        self.assertIn("ECOSOC", html_out)
        toc = encyclopedia.parse_encyclopedia_toc(html_out)
        chapters = [t["title"] for t in toc if t["type"] == "chapter"]
        self.assertEqual(
            chapters,
            [
                "UN과 라이온스의 날 (LDUN) 개요",
                "1945년 유엔헌장과 협력 역사",
                "주요 프로그램 및 국제 평화포스터 시상",
                "최근 주요 개최 현황 (2024 · 2026)",
            ],
        )

    def test_encyclopedia_html_templates_render_without_missing_includes(self):
        from starlette.requests import Request

        scope = {
            "type": "http",
            "method": "GET",
            "path": "/yk55encyclopedia",
            "headers": [],
            "query_string": b"",
            "app": main.app,
            "router": main.app.router,
        }
        request = Request(scope)

        list_resp = main.templates.TemplateResponse(
            "yk55/yk55_encyclopedia_list.html",
            {
                "request": request,
                "session": {"user_Role": "ADMIN", "user_Name": "관리자"},
                "docs": [
                    {
                        "docNo": 4,
                        "sortNo": 4,
                        "docCategory": "국제재단(LCIF)",
                        "docTitle": "국제라이온스 재단",
                        "versionLabel": "2026-2027",
                        "revisionDate": "2026-12-05",
                        "versionCount": 1,
                    }
                ],
                "categories": encyclopedia.ENCYCLOPEDIA_CATEGORIES,
            },
        )
        self.assertIn("국제라이온스 재단", list_resp.body.decode("utf-8"))

        detail_resp = main.templates.TemplateResponse(
            "yk55/yk55_encyclopedia_detail.html",
            {
                "request": request,
                "session": {"user_Role": "ADMIN", "user_Name": "관리자"},
                "doc": {
                    "docNo": 4,
                    "sortNo": 4,
                    "docCategory": "국제재단(LCIF)",
                    "docTitle": "국제라이온스 재단",
                    "currentVersionNo": 1,
                    "activeVersion": {
                        "versionNo": 1,
                        "versionLabel": "2026-2027",
                        "revisionDate": "2026-12-05",
                        "revisionHistoryText": "출처: 한국연합회",
                        "revisionNote": "LCIF 소개",
                        "contentHtml": "<dl><dt>개요</dt><dd class='rich-body'><p>본문</p></dd></dl>",
                        "status": "PUBLISHED",
                    },
                    "versions": [
                        {
                            "versionNo": 1,
                            "versionLabel": "2026-2027",
                            "revisionDate": "2026-12-05",
                            "status": "PUBLISHED",
                            "isCurrent": True,
                            "revisionNote": "LCIF 소개",
                            "regDate": "2026-12-05 00:20",
                        }
                    ],
                },
                "categories": encyclopedia.ENCYCLOPEDIA_CATEGORIES,
                "version_contents": {1: "<dl><dt>개요</dt></dl>"},
            },
        )
        self.assertIn("새 버전으로 저장 및 게시", detail_resp.body.decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
