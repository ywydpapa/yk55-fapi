from __future__ import annotations

import asyncio
import concurrent.futures
from datetime import date
import html
from html.parser import HTMLParser
import re
from typing import Any
from urllib.parse import quote
import urllib.request

from fastapi import Depends, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


ACTIVE_ATTRIB = "1000010000"
DELETED_ATTRIB = "XXXUPXXXUP"
VALID_VERSION_STATUSES = {"DRAFT", "PUBLISHED", "ARCHIVED"}

ENCYCLOPEDIA_CATEGORIES: list[str] = [
    "국제협회",
    "조직·임무",
    "대회·행사",
    "국제재단(LCIF)",
    "홍보·미디어",
    "용어·안내",
]

DEFAULT_ENCYCLOPEDIA_DOCS: list[dict[str, Any]] = [
    {"sortNo": 1, "docCategory": "국제협회", "docTitle": "국제라이온스협회"},
    {"sortNo": 2, "docCategory": "조직·임무", "docTitle": "라이온스의 조직과 임무"},
    {"sortNo": 3, "docCategory": "대회·행사", "docTitle": "라이온스 각종대회"},
    {"sortNo": 4, "docCategory": "국제재단(LCIF)", "docTitle": "국제라이온스 재단"},
    {"sortNo": 5, "docCategory": "홍보·미디어", "docTitle": "공식어판 라이온지"},
    {"sortNo": 6, "docCategory": "홍보·미디어", "docTitle": "라이온스 인터넷 홈페이지"},
    {"sortNo": 7, "docCategory": "대회·행사", "docTitle": "UN과 라이온스의 날"},
    {"sortNo": 8, "docCategory": "용어·안내", "docTitle": "라이온스 관계 용어"},
]


def _clean_text(value: Any, max_len: int = 255) -> str:
    if value is None:
        return ""
    return str(value).strip()[:max_len]


def _is_safe_src(src: str) -> bool:
    s = src.strip()
    if not s or any(ch.isspace() for ch in s):
        return False
    lower = s.lower()
    return lower.startswith("/static/") or lower.startswith("https://") or lower.startswith("http://")


def _sanitize_inline_style(style: str) -> str:
    allowed_props = {"text-align", "margin-left", "padding-left", "font-weight", "max-width"}
    cleaned: list[str] = []
    for item in style.split(";"):
        if ":" not in item:
            continue
        prop, val = item.split(":", 1)
        p = prop.strip().lower()
        v = val.strip()
        if p in allowed_props and re.fullmatch(r"[a-zA-Z0-9\s%pxem.-]+", v):
            cleaned.append(f"{p}: {v}")
    return "; ".join(cleaned)


class _EncyclopediaHtmlSanitizer(HTMLParser):
    ALLOWED_TAGS = {
        "div", "dl", "dt", "dd", "p", "br", "hr",
        "h1", "h2", "h3", "h4", "h5", "h6",
        "strong", "b", "em", "i", "u", "span",
        "ul", "ol", "li", "blockquote",
        "table", "thead", "tbody", "tfoot", "tr", "th", "td",
        "img", "a",
    }
    VOID_TAGS = {"br", "hr", "img"}
    SKIP_CONTENT_TAGS = {"script", "style", "iframe", "object", "embed", "noscript"}
    ALLOWED_ATTRS = {"class", "colspan", "rowspan", "align", "type", "alt", "width", "height"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in self.SKIP_CONTENT_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0 or t not in self.ALLOWED_TAGS:
            return
        clean_attrs: list[str] = []
        has_safe_href = False
        for k, v in attrs:
            key = k.lower()
            if key == "style" and v:
                safe_style = _sanitize_inline_style(v)
                if safe_style:
                    clean_attrs.append(f'style="{html.escape(safe_style, quote=True)}"')
            elif key == "src" and t == "img" and v:
                if _is_safe_src(v):
                    clean_attrs.append(f'src="{html.escape(v.strip(), quote=True)}"')
            elif key == "href" and t == "a" and v:
                if _is_safe_src(v):
                    has_safe_href = True
                    clean_attrs.append(f'href="{html.escape(v.strip(), quote=True)}"')
            elif key == "target" and t == "a" and v == "_blank":
                clean_attrs.append('target="_blank"')
            elif key in self.ALLOWED_ATTRS and v is not None:
                clean_attrs.append(f'{key}="{html.escape(v, quote=True)}"')
        if t == "a" and has_safe_href:
            clean_attrs.append('rel="noopener noreferrer"')
        attr_str = (" " + " ".join(clean_attrs)) if clean_attrs else ""
        self.parts.append(f"<{t}{attr_str}>")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self.SKIP_CONTENT_TAGS:
            if self._skip_depth > 0:
                self._skip_depth -= 1
            return
        if self._skip_depth > 0 or t not in self.ALLOWED_TAGS or t in self.VOID_TAGS:
            return
        self.parts.append(f"</{t}>")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            self.parts.append(html.escape(data))

    def handle_entityref(self, name: str) -> None:
        if self._skip_depth == 0:
            self.parts.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        if self._skip_depth == 0:
            self.parts.append(f"&#{name};")


def sanitize_encyclopedia_html(raw_html: str) -> str:
    if not raw_html:
        return ""
    parser = _EncyclopediaHtmlSanitizer()
    parser.feed(raw_html)
    parser.close()
    return "".join(parser.parts).strip()


def parse_encyclopedia_toc(content_html: str) -> list[dict[str, str]]:
    """Extract hierarchical Table of Contents from encyclopedia HTML."""
    toc: list[dict[str, str]] = []
    if not content_html:
        return toc

    for match in re.finditer(r"<(dt|h2|h3|h4)[^>]*>(.*?)</\1>", content_html, flags=re.IGNORECASE | re.DOTALL):
        tag = match.group(1).lower()
        text_val = re.sub(r"<[^>]+>", "", match.group(2))
        text_val = re.sub(r"\s+", " ", html.unescape(text_val).replace("\xa0", " ")).strip()
        if not text_val:
            continue
        if tag in {"dt", "h2"}:
            toc.append({"type": "chapter", "title": text_val})
        elif tag == "h3":
            toc.append({"type": "section", "title": text_val})
        elif tag == "h4":
            toc.append({"type": "article", "title": text_val})
    return toc


def _strip_tags_clean(fragment: str) -> str:
    cleaned = re.sub(r"<br\s*/?>", "\n", fragment, flags=re.IGNORECASE)
    cleaned = re.sub(r"<[^>]+>", "", cleaned)
    cleaned = html.unescape(cleaned).replace("\xa0", " ")
    return re.sub(r"\s+", " ", cleaned).strip()


def convert_korealions_lcif_intro_html(
    raw_html: str,
    committee_groups: list[tuple[str, list[str]]] | None = None,
    org_chart_src: str = "/static/img/encyclopedia/lcif_org_chart.jpg",
) -> str:
    """Convert korealionsclubs.org /html/sub03/04_1.asp content into <div class='charter'><dl>...</dl></div>."""
    start_marker = "<!-- 내용부분 시작 -->"
    end_marker = "<!-- 내용부분 끝 -->"
    working = raw_html
    if start_marker in working:
        working = working.split(start_marker, 1)[1]
    if end_marker in working:
        working = working.split(end_marker, 1)[0]

    def _find_paragraph_after(heading_keyword: str) -> str:
        pat = re.compile(
            rf"{re.escape(heading_keyword)}.*?<p[^>]*>(.*?)</p>",
            flags=re.IGNORECASE | re.DOTALL,
        )
        m = pat.search(working)
        return _strip_tags_clean(m.group(1)) if m else ""

    # 1) Intro paragraph (first <p class=" text-justify"> before 국제재단이사장)
    intro_match = re.search(r'<p\s+class="[^"]*text-justify[^"]*"[^>]*>(.*?)</p>', working, flags=re.IGNORECASE | re.DOTALL)
    intro_text = _strip_tags_clean(intro_match.group(1)) if intro_match else ""
    chair_text = _find_paragraph_after("국제재단이사장")
    officers_text = _find_paragraph_after("국제재단 임원")
    board_text = _find_paragraph_after("국제재단이사회")
    award_text = _find_paragraph_after("인도주의상")

    # 2) Executive Committee bullets and table
    exec_bullets: list[str] = []
    exec_section_match = re.search(
        r"국제재단 집행위원회(.*?)<table[^>]*>(.*?)</table>",
        working,
        flags=re.IGNORECASE | re.DOTALL,
    )
    exec_rows: list[tuple[str, str, str]] = []
    if exec_section_match:
        bullet_block = exec_section_match.group(1)
        for li_m in re.finditer(r"<li[^>]*>(.*?)</li>", bullet_block, flags=re.IGNORECASE | re.DOTALL):
            val = _strip_tags_clean(li_m.group(1))
            if val:
                exec_bullets.append(val)

        table_block = exec_section_match.group(2)
        current_role = ""
        for tr_m in re.finditer(r"<tr[^>]*>(.*?)</tr>", table_block, flags=re.IGNORECASE | re.DOTALL):
            row_html = tr_m.group(1)
            if "<th" in row_html.lower():
                continue
            cells = [
                _strip_tags_clean(td_m.group(1))
                for td_m in re.finditer(r"<td[^>]*>(.*?)</td>", row_html, flags=re.IGNORECASE | re.DOTALL)
            ]
            if len(cells) == 3:
                current_role = cells[0]
                exec_rows.append((cells[0], cells[1], cells[2]))
            elif len(cells) == 2:
                exec_rows.append((current_role or "위원", cells[0], cells[1]))

    # 3) Milestones (1968~2020)
    milestones: list[tuple[str, list[str]]] = []
    milestone_match = re.search(r"주요 성과(.*)", working, flags=re.IGNORECASE | re.DOTALL)
    if milestone_match:
        m_block = milestone_match.group(1)
        year_pat = re.compile(
            r'<h3[^>]*class="zblack[^"]*"[^>]*>(.*?)</h3>\s*</div>\s*<div[^>]*>\s*(?:<p>\s*)?<ul[^>]*>(.*?)</ul>',
            flags=re.IGNORECASE | re.DOTALL,
        )
        for ym in year_pat.finditer(m_block):
            year_label = _strip_tags_clean(ym.group(1))
            items = [
                _strip_tags_clean(li.group(1))
                for li in re.finditer(r"<li[^>]*>(.*?)</li>", ym.group(2), flags=re.IGNORECASE | re.DOTALL)
            ]
            items = [item for item in items if item]
            if year_label and items:
                milestones.append((year_label, items))

    parts: list[str] = ['<div class="charter">', "<dl>"]

    # Section 1: 개요 및 재단 임원
    parts.append("<dt>개요 및 재단 임원</dt>")
    parts.append('<dd class="rich-body">')
    if intro_text:
        parts.append('<div class="charter-article">')
        parts.append('<h3 class="article-title">국제라이온스재단 (LCIF) 소개</h3>')
        parts.append(f"<p>{html.escape(intro_text)}</p>")
        parts.append("</div>")
    if chair_text:
        parts.append('<div class="charter-article">')
        parts.append('<h3 class="article-title">국제재단이사장</h3>')
        parts.append(f"<p>{html.escape(chair_text)}</p>")
        parts.append("</div>")
    if officers_text:
        parts.append('<div class="charter-article">')
        parts.append('<h3 class="article-title">국제재단 임원</h3>')
        parts.append(f"<p>{html.escape(officers_text)}</p>")
        parts.append("</div>")
    parts.append("</dd>")

    # Section 2: 국제재단 집행위원회 (2026-2027)
    if exec_bullets or exec_rows:
        parts.append("<dt>국제재단 집행위원회 (2026-2027)</dt>")
        parts.append('<dd class="rich-body">')
        parts.append('<div class="charter-article">')
        parts.append('<h3 class="article-title">2026-2027 국제재단 집행위원회</h3>')
        if exec_bullets:
            parts.append("<ul>")
            for b in exec_bullets:
                parts.append(f"<li>{html.escape(b)}</li>")
            parts.append("</ul>")
        if exec_rows:
            parts.append("<table>")
            parts.append("<thead><tr><th>구분</th><th>성명</th><th>직책</th></tr></thead>")
            parts.append("<tbody>")
            for role, name, title in exec_rows:
                parts.append(
                    f"<tr><td>{html.escape(role)}</td>"
                    f"<td><strong>{html.escape(name)}</strong></td>"
                    f"<td>{html.escape(title)}</td></tr>"
                )
            parts.append("</tbody>")
            parts.append("</table>")
        parts.append("</div>")
        parts.append("</dd>")

    # Section 3: 국제재단이사회 및 위원회
    if board_text or committee_groups:
        parts.append("<dt>국제재단이사회 및 위원회</dt>")
        parts.append('<dd class="rich-body">')
        if board_text:
            parts.append('<div class="charter-article">')
            parts.append('<h3 class="article-title">국제재단이사회</h3>')
            parts.append(f"<p>{html.escape(board_text)}</p>")
            parts.append("</div>")
        if committee_groups:
            parts.append('<div class="charter-article">')
            parts.append('<h3 class="article-title">2026-2027 국제라이온스재단 이사회 위원회</h3>')
            for group_title, members in committee_groups:
                parts.append(f'<h4 class="clause-title">{html.escape(group_title)}</h4>')
                parts.append("<ul>")
                for member in members:
                    parts.append(f"<li>{html.escape(member)}</li>")
                parts.append("</ul>")
            parts.append("</div>")
        parts.append("</dd>")

    # Section 4: 국제재단 조직도
    if org_chart_src:
        parts.append("<dt>국제재단 조직도</dt>")
        parts.append('<dd class="rich-body">')
        parts.append('<div class="charter-article">')
        parts.append('<h3 class="article-title">국제재단 조직도</h3>')
        parts.append(
            f'<p><img src="{html.escape(org_chart_src, quote=True)}" alt="국제라이온스재단 조직도"></p>'
        )
        parts.append("</div>")
        parts.append("</dd>")

    # Section 5: 인도주의상
    if award_text:
        parts.append("<dt>인도주의상</dt>")
        parts.append('<dd class="rich-body">')
        parts.append('<div class="charter-article">')
        parts.append('<h3 class="article-title">국제재단이사장 인도주의상</h3>')
        parts.append(f"<p>{html.escape(award_text)}</p>")
        parts.append("</div>")
        parts.append("</dd>")

    # Section 6: 국제재단의 주요 성과
    if milestones:
        parts.append("<dt>국제재단의 주요 성과 (1968~2020)</dt>")
        parts.append('<dd class="rich-body">')
        parts.append('<div class="charter-article">')
        parts.append('<h3 class="article-title">국제재단의 주요 성과</h3>')
        for year_label, items in milestones:
            parts.append(f'<h4 class="clause-title">{html.escape(year_label)}</h4>')
            parts.append("<ul>")
            for item in items:
                parts.append(f"<li>{html.escape(item)}</li>")
            parts.append("</ul>")
        parts.append("</div>")
        parts.append("</dd>")

    parts.append("</dl>")
    parts.append("</div>")
    return sanitize_encyclopedia_html("\n".join(parts))


def _fetch_lionpress_page(path: str) -> str:
    url = "http://www.lionpress.co.kr" + path
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    raw = urllib.request.urlopen(req, timeout=15).read()
    for enc in ("cp949", "euc-kr", "utf-8"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("cp949", errors="replace")


def fetch_lionpress_archive(max_pages: int = 10) -> tuple[str, list[tuple[str, str]], list[dict[str, Any]]]:
    """Fetch Korean LION Magazine committee info and monthly PDF/E-BOOK archive from lionpress.co.kr."""
    main_html = _fetch_lionpress_page("/main.php")
    period_match = re.search(r"라이온지 한국어판위원회\s*<span>\(([^)]+)\)</span>", main_html)
    period_label = _strip_tags_clean(period_match.group(1)) if period_match else "2026-2027"

    committee_rows: list[tuple[str, str]] = []
    comm_block = re.search(r'<div class="lion">.*?<tbody>(.*?)</tbody>', main_html, flags=re.IGNORECASE | re.DOTALL)
    if comm_block:
        for tr_m in re.finditer(r"<tr[^>]*>(.*?)</tr>", comm_block.group(1), flags=re.IGNORECASE | re.DOTALL):
            row_html = tr_m.group(1)
            th_m = re.search(r"<th[^>]*>(.*?)</th>", row_html, flags=re.IGNORECASE | re.DOTALL)
            td_m = re.search(r"<td[^>]*>(.*?)</td>", row_html, flags=re.IGNORECASE | re.DOTALL)
            if th_m and td_m:
                role = _strip_tags_clean(th_m.group(1))
                names_raw = re.sub(r"<br\s*/?>", "\n", td_m.group(1), flags=re.IGNORECASE)
                names_raw = re.sub(r"<[^>]+>", "", names_raw)
                names = ", ".join(line.strip() for line in html.unescape(names_raw).splitlines() if line.strip())
                if role and names:
                    committee_rows.append((role, names))

    entries: list[dict[str, str]] = []
    seen_idx: set[str] = set()
    for page in range(1, max_pages + 1):
        list_html = _fetch_lionpress_page(f"/05notice/notice.php?endcode=P001001&category=&page={page}")
        rows = re.findall(
            r"<TR[^>]*>\s*<TD[^>]*>(\d+)</TD>.*?ViewDisplay\((\d+),\d+\);\"\s*>\s*([^<]+)</a>.*?(\d{4}-\d{2}-\d{2})",
            list_html,
            flags=re.DOTALL,
        )
        found_pdf_on_page = False
        for _, idx, title, pub_date in rows:
            clean_t = _strip_tags_clean(title)
            if ("pdf" in clean_t.lower() or "월호" in clean_t) and idx not in seen_idx:
                seen_idx.add(idx)
                entries.append({"idx": idx, "title": clean_t, "date": pub_date})
                found_pdf_on_page = True
        if not found_pdf_on_page and page > 1:
            break

    def _fetch_issue(entry: dict[str, str]) -> dict[str, Any]:
        idx = entry["idx"]
        view_html = _fetch_lionpress_page(
            f"/05notice/notice_view.php?category=&endcode=P001001&rmode=view&board_idx={idx}&page=1"
        )
        pdf_m = re.search(r'href="(/data_file/MIRAE_BOARD/[^"]+\.pdf)"', view_html, flags=re.IGNORECASE)
        ebook_m = re.search(r'href="(https?://[^"]*?/ebook/[^"]+)"', view_html, flags=re.IGNORECASE)
        clean_title = re.sub(r"^\[PDF\]\s*", "", entry["title"], flags=re.IGNORECASE).strip()
        clean_title = re.sub(r"(\d{4})년\s*(\d{1,2})월호", r"\1년 \2월호", clean_title)
        ym = re.search(r"(\d{4})년\s*(\d{1,2})월호", clean_title)
        year = int(ym.group(1)) if ym else 0
        month = int(ym.group(2)) if ym else 0
        pdf_path = re.sub(r"\s+", "", pdf_m.group(1)) if pdf_m else ""
        ebook_url = re.sub(r"\s+", "", ebook_m.group(1)) if ebook_m else ""
        return {
            "idx": idx,
            "title": clean_title,
            "year": year,
            "month": month,
            "date": entry["date"],
            "pdfUrl": f"http://www.lionpress.co.kr{pdf_path}" if pdf_path else "",
            "ebookUrl": ebook_url,
            "postUrl": f"http://www.lionpress.co.kr/05notice/notice_view.php?category=&endcode=P001001&rmode=view&board_idx={idx}&page=1",
        }

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
        issues = list(executor.map(_fetch_issue, entries))

    issues = [it for it in issues if it.get("pdfUrl") or it.get("ebookUrl")]
    issues.sort(key=lambda x: (x["year"], x["month"], x["date"]), reverse=True)
    return period_label, committee_rows, issues


def build_lionpress_encyclopedia_html(
    period_label: str,
    committee_rows: list[tuple[str, str]],
    issues: list[dict[str, Any]],
) -> str:
    """Build <div class='charter'><dl>...</dl></div> HTML for 공식어판 라이온지."""
    parts: list[str] = ['<div class="charter">', "<dl>"]

    # Section 1: 소개 및 한국어판위원회
    parts.append(f"<dt>라이온지 소개 · 위원회 ({html.escape(period_label)})</dt>")
    parts.append('<dd class="rich-body">')
    parts.append('<div class="charter-article">')
    parts.append('<h3 class="article-title">국제라이온스협회 공식어판 라이온지</h3>')
    parts.append(
        "<p>라이온지(LION Magazine Korean Edition)는 국제라이온스협회 공식 기관지 한국어판으로, "
        "매월 국제협회 및 한국 라이온스의 주요 소식과 봉사활동을 E-BOOK 및 PDF 형태로 발행하고 있습니다.</p>"
    )
    parts.append(
        '<p>공식 홈페이지: <a href="http://www.lionpress.co.kr/" target="_blank">http://www.lionpress.co.kr/</a>'
        ' · <a href="http://www.lionpress.co.kr/04news/ebook.php" target="_blank">E-BOOK 지난 호 보기</a></p>'
    )
    parts.append("</div>")

    if committee_rows:
        parts.append('<div class="charter-article">')
        parts.append(f'<h3 class="article-title">라이온지 한국어판위원회 ({html.escape(period_label)})</h3>')
        parts.append("<table>")
        parts.append("<thead><tr><th>직책</th><th>성명</th></tr></thead>")
        parts.append("<tbody>")
        for role, names in committee_rows:
            parts.append(
                f"<tr><td><strong>{html.escape(role)}</strong></td>"
                f"<td>{html.escape(names)}</td></tr>"
            )
        parts.append("</tbody>")
        parts.append("</table>")
        parts.append("</div>")
    parts.append("</dd>")

    # Group issues by year (2026, 2025, ..., 2020, 2018~2019)
    grouped: dict[str, list[dict[str, Any]]] = {}
    for issue in issues:
        yr = int(issue.get("year") or 0)
        if yr >= 2020:
            label = f"{yr}년 라이온지 (PDF)"
        elif yr > 0:
            label = "2018~2019년 라이온지 (PDF)"
        else:
            label = "기타 호수 (PDF)"
        grouped.setdefault(label, []).append(issue)

    for section_title, year_issues in grouped.items():
        parts.append(f"<dt>{html.escape(section_title)}</dt>")
        parts.append('<dd class="rich-body">')
        parts.append('<div class="charter-article">')
        parts.append(f'<h3 class="article-title">{html.escape(section_title)} ({len(year_issues)}건)</h3>')
        parts.append("<table>")
        parts.append("<thead><tr><th>호수</th><th>발행일</th><th>PDF</th><th>E-BOOK</th></tr></thead>")
        parts.append("<tbody>")
        for it in year_issues:
            title_txt = html.escape(it.get("title") or "")
            date_txt = html.escape(it.get("date") or "-")
            pdf_url = it.get("pdfUrl") or ""
            ebook_url = it.get("ebookUrl") or ""
            pdf_cell = (
                f'<a href="{html.escape(pdf_url, quote=True)}" target="_blank">PDF 보기</a>'
                if pdf_url
                else "-"
            )
            ebook_cell = (
                f'<a href="{html.escape(ebook_url, quote=True)}" target="_blank">E-BOOK</a>'
                if ebook_url
                else "-"
            )
            parts.append(
                f"<tr><td><strong>{title_txt}</strong></td>"
                f"<td>{date_txt}</td>"
                f"<td>{pdf_cell}</td>"
                f"<td>{ebook_cell}</td></tr>"
            )
        parts.append("</tbody>")
        parts.append("</table>")
        parts.append("</div>")
        parts.append("</dd>")

    parts.append("</dl>")
    parts.append("</div>")
    return sanitize_encyclopedia_html("\n".join(parts))


def build_lionsclubs_website_encyclopedia_html() -> str:
    """Build <div class='charter'><dl>...</dl></div> HTML for 라이온스 인터넷 홈페이지 (lionsclubs.org/ko)."""
    main_menus = [
        (
            "소개",
            "협회 역사 타임라인",
            "1917년 멜빈 존스 창립 이후 국제라이온스협회의 주요 연혁과 발자취",
            "https://www.lionsclubs.org/ko/discover-our-clubs/interactive-timeline",
        ),
        (
            "소개",
            "국제라이온스재단 (LCIF)",
            "전 세계 인도주의 봉사사업 및 재해 구호를 지원하는 재단 안내",
            "https://www.lionsclubs.org/ko/lcif",
        ),
        (
            "참여",
            "가까운 클럽 찾기",
            "거주지·활동 지역 주변의 라이온스 클럽 검색",
            "https://www.lionsclubs.org/ko/start-our-approach/club-locator",
        ),
        (
            "참여",
            "회원 가입 신청 안내",
            "라이온스 클럽 가입 절차 및 온라인 가입 문의 양식",
            "https://www.lionsclubs.org/ko/join/membership-form",
        ),
        (
            "참여",
            "재단 기부하기",
            "LCIF 온라인 기부 및 인도주의 기금 참여",
            "https://www.lionsclubs.org/ko/donate",
        ),
        (
            "참여",
            "표창 프로그램",
            "멜빈 존스 펠로우(MJF/PMJF), 유산 소사이어티 등 기부 표창 안내",
            "https://www.lionsclubs.org/ko/give-how-to-give/recognition-programs",
        ),
        (
            "봉사",
            "LCIF 교부금 유형 안내",
            "긴급자금(재해 구호), 지정교부금, 우리지역 임팩트 교부금 안내",
            "https://www.lionsclubs.org/ko/start-our-approach/grant-types",
        ),
        (
            "봉사",
            "교부금 툴킷",
            "교부금 신청서 양식 및 신청 절차 안내 자료",
            "https://www.lionsclubs.org/ko/grantstoolkit",
        ),
        (
            "봉사",
            "봉사활동 보고 안내",
            "클럽 및 지구의 봉사활동 실적 보고 가이드",
            "https://www.lionsclubs.org/ko/service-reporting",
        ),
        (
            "소식",
            "라이온지 (LION Magazine)",
            "국제라이온스협회 공식 기관지 안내",
            "https://www.lionsclubs.org/ko/footer/lion-magazine",
        ),
        (
            "소식",
            "보도자료 센터",
            "국제협회 공식 뉴스 및 보도자료 확인",
            "https://www.lionsclubs.org/ko/footer/lions-press-center",
        ),
    ]

    member_resources = [
        (
            "라이온 포털 안내 및 교육",
            "Lion Portal 계정 생성, 회원·임원 보고, 학습센터 이용 안내",
            "https://www.lionsclubs.org/ko/resources-for-members/digital-products/portal-updates",
        ),
        (
            "이사회 방침서",
            "클럽 및 지구 운영 시 준수해야 할 국제이사회 공식 방침 (총 26장)",
            "https://www.lionsclubs.org/ko/resources-for-members/resource-center/board-policy-manual",
        ),
        (
            "클럽 회장·제1부회장 자료",
            "클럽 임원 직무 수행 e-Book 및 GAT 클럽위원장 활용 자료",
            "https://www.lionsclubs.org/ko/resources-for-members/resource-center/club-president-vice-president",
        ),
        (
            "브랜드 지침 및 키트",
            "라이온스 공식 로고, 엠블럼 사용 규정 및 홍보 디자인 키트",
            "https://www.lionsclubs.org/ko/resources-for-members/brand-guidelines",
        ),
        (
            "GAT 성공 사례 장려금",
            "글로벌 액션 팀(GAT) 우수 사례 및 장려금 신청 정보",
            "https://www.lionsclubs.org/ko/resources-for-members/resource-center/global-action-team/gat-success-story-funding",
        ),
        (
            "개혁의 목소리 (New Voices)",
            "다양성과 포용성 확대를 위한 New Voices 이니셔티브 안내",
            "https://www.lionsclubs.org/ko/resources-for-members/resource-center/new-voices",
        ),
        (
            "국제회장상 및 이니셔티브",
            "국제회장 포상 프로그램 및 스페셜티 클럽 이니셔티브 안내",
            "https://www.lionsclubs.org/ko/resources-for-members/presidential-awards-initiatives",
        ),
    ]

    related_sites = [
        (
            "국제라이온스협회 한국어 홈페이지",
            "국제본부 공식 한국어 사이트 (소개·참여·봉사·자료실·포털)",
            "https://www.lionsclubs.org/ko",
        ),
        (
            "라이온 포털 (Lion Portal)",
            "회원 관리, 임원·봉사 실적 보고, 온라인 학습센터 통합 포털",
            "https://portal.lionsclubs.org",
        ),
        (
            "국제라이온스협회 한국연합회",
            "한국 내 3개 복합지구(354·355·356) 및 21개 지구 사무처 공식 홈페이지",
            "http://www.korealionsclubs.org/",
        ),
        (
            "국제라이온스협회 355-A(부산)지구",
            "355-A(부산)지구 총재 인사말, 지구 임원, 행사일정, 클럽 소식 안내",
            "http://www.lc355a.or.kr/",
        ),
        (
            "공식어판 라이온지 홈페이지",
            "라이온지 한국어판 E-BOOK 및 월간 PDF 아카이브 제공",
            "http://www.lionpress.co.kr/",
        ),
    ]

    parts: list[str] = ['<div class="charter">', "<dl>"]

    # Section 1: 국제협회 공식 한국어 홈페이지
    parts.append("<dt>국제협회 공식 한국어 홈페이지</dt>")
    parts.append('<dd class="rich-body">')
    parts.append('<div class="charter-article">')
    parts.append('<h3 class="article-title">국제라이온스협회 (Lions Clubs International) 공식 홈페이지</h3>')
    parts.append(
        '<p><strong>공식 한국어 홈페이지:</strong> '
        '<a href="https://www.lionsclubs.org/ko" target="_blank">https://www.lionsclubs.org/ko</a></p>'
    )
    parts.append(
        "<p>1917년 6월 7일 멜빈 존스(Melvin Jones)가 설립하고 미국 일리노이주 오크브룩(Oak Brook)에 "
        "국제본부를 둔 국제라이온스협회의 공식 한국어 웹사이트입니다. 공식 표어인 "
        "<strong>“우리는 봉사한다(We Serve)”</strong> 아래 시력 보호, 당뇨병 예방, 기아 구호, 환경 보호, "
        "소아암 지원, 재해 구호, 청소년(레오클럽), 인도주의 활동 등 협회의 주요 사업과 회원 포털, "
        "각종 운영 자료를 한국어로 제공하고 있습니다.</p>"
    )
    parts.append("<table>")
    parts.append("<thead><tr><th>구분</th><th>안내 내용</th></tr></thead>")
    parts.append("<tbody>")
    parts.append(
        '<tr><td><strong>공식 홈페이지</strong></td>'
        '<td><a href="https://www.lionsclubs.org/ko" target="_blank">https://www.lionsclubs.org/ko</a> '
        '(영문: <a href="https://www.lionsclubs.org" target="_blank">https://www.lionsclubs.org</a>)</td></tr>'
    )
    parts.append(
        "<tr><td><strong>국제본부 주소</strong></td>"
        "<td>300 W. 22nd Street, Oak Brook, IL 60523-8842, USA</td></tr>"
    )
    parts.append(
        "<tr><td><strong>대표 전화</strong></td>"
        "<td>+1 (630) 571-5466</td></tr>"
    )
    parts.append(
        "<tr><td><strong>회원·포털 지원</strong></td>"
        "<td>lionssupport@lionsclubs.org / +1 (630) 468-6900 (온라인 학습 문의: elearning@lionsclubs.org)</td></tr>"
    )
    parts.append("</tbody>")
    parts.append("</table>")
    parts.append("</div>")
    parts.append("</dd>")

    # Section 2: 주요 메뉴 및 바로가기
    parts.append("<dt>주요 메뉴 및 바로가기 (lionsclubs.org/ko)</dt>")
    parts.append('<dd class="rich-body">')
    parts.append('<div class="charter-article">')
    parts.append('<h3 class="article-title">한국어 홈페이지 주요 메뉴 안내</h3>')
    parts.append("<table>")
    parts.append("<thead><tr><th>구분</th><th>메뉴명</th><th>주요 내용</th><th>바로가기</th></tr></thead>")
    parts.append("<tbody>")
    for category, name, desc, url in main_menus:
        parts.append(
            f"<tr><td><strong>{html.escape(category)}</strong></td>"
            f"<td>{html.escape(name)}</td>"
            f"<td>{html.escape(desc)}</td>"
            f'<td><a href="{html.escape(url, quote=True)}" target="_blank">열기</a></td></tr>'
        )
    parts.append("</tbody>")
    parts.append("</table>")
    parts.append("</div>")
    parts.append("</dd>")

    # Section 3: 라이온 포털 및 회원 자료실
    parts.append("<dt>라이온 포털 (Lion Portal) 및 회원 자료실</dt>")
    parts.append('<dd class="rich-body">')
    parts.append('<div class="charter-article">')
    parts.append('<h3 class="article-title">라이온 포털 (Lion Portal)</h3>')
    parts.append(
        '<p><strong>포털 접속 주소:</strong> '
        '<a href="https://portal.lionsclubs.org" target="_blank">https://portal.lionsclubs.org</a></p>'
    )
    parts.append(
        "<p>기존의 MyLion, MyLCI, Insights 시스템을 하나로 통합한 국제라이온스협회 공식 디지털 포털입니다. "
        "클럽 임원이 회원을 보고한 뒤 개인 고유 이메일로 계정을 생성해 로그인할 수 있습니다.</p>"
    )
    parts.append("<ul>")
    parts.append("<li><strong>봉사활동 보고:</strong> 봉사사업명, 일자, 주력사업 분야, 수혜자 수, 참여 인원·시간, 모금·기부액 등록</li>")
    parts.append("<li><strong>회원 및 클럽 관리:</strong> 클럽·지구 프로필 관리, 신입·퇴회 회원 명단, 클럽·레오클럽 임원 및 대의원 보고</li>")
    parts.append("<li><strong>라이온스 학습센터(LLC):</strong> 포털 내 Learn 메뉴에서 직책별·주제별 온라인 교육 수강</li>")
    parts.append("</ul>")
    parts.append("</div>")

    parts.append('<div class="charter-article">')
    parts.append('<h3 class="article-title">회원 자료실 주요 문서 및 가이드</h3>')
    parts.append("<table>")
    parts.append("<thead><tr><th>자료명</th><th>설명</th><th>바로가기</th></tr></thead>")
    parts.append("<tbody>")
    for name, desc, url in member_resources:
        parts.append(
            f"<tr><td><strong>{html.escape(name)}</strong></td>"
            f"<td>{html.escape(desc)}</td>"
            f'<td><a href="{html.escape(url, quote=True)}" target="_blank">열기</a></td></tr>'
        )
    parts.append("</tbody>")
    parts.append("</table>")
    parts.append("</div>")
    parts.append("</dd>")

    # Section 4: 관련 공식 사이트
    parts.append("<dt>관련 공식 사이트 (한국연합회 · 355-A지구 · 라이온지)</dt>")
    parts.append('<dd class="rich-body">')
    parts.append('<div class="charter-article">')
    parts.append('<h3 class="article-title">함께 이용하는 라이온스 공식 사이트</h3>')
    parts.append("<table>")
    parts.append("<thead><tr><th>기관 / 사이트</th><th>안내</th><th>바로가기</th></tr></thead>")
    parts.append("<tbody>")
    for name, desc, url in related_sites:
        parts.append(
            f"<tr><td><strong>{html.escape(name)}</strong></td>"
            f"<td>{html.escape(desc)}</td>"
            f'<td><a href="{html.escape(url, quote=True)}" target="_blank">방문</a></td></tr>'
        )
    parts.append("</tbody>")
    parts.append("</table>")
    parts.append("</div>")
    parts.append("</dd>")

    parts.append("</dl>")
    parts.append("</div>")
    return sanitize_encyclopedia_html("\n".join(parts))


def build_lions_day_un_encyclopedia_html() -> str:
    """Build <div class='charter'><dl>...</dl></div> HTML for UN과 라이온스의 날."""
    un_agencies = [
        ("ECOSOC", "유엔 경제사회이사회", "1947년 이래 공식 자문 지위(Consultative Status) NGO로 활동"),
        ("UNICEF", "유엔아동기금", "아동 보건·교육·영양 및 시력 보호 인도주의 사업 협력"),
        ("WHO", "세계보건기구", "실명 예방(SightFirst), 당뇨병 및 공중보건 증진 협력"),
        ("UNESCO", "유엔교육과학문화기구", "청소년 교육·문화 교류 및 평화 가치 확산 협력"),
        ("UNEP", "유엔환경계획", "지속가능한 환경 보호 및 레오(Leo) 유엔 대표 협력"),
        ("WFP", "세계식량계획", "기아 구호 및 취약계층 식량 지원 프로그램 협력"),
        ("UNODC", "유엔마약범죄사무소", "청소년 약물 오남용 예방 및 라이온스 퀘스트 연계 협력"),
    ]

    recent_events = [
        (
            "제48회 (2026년)",
            "2026년 3월 20일 (뉴욕 유엔 본부) / 2026년 4월 29일 (오스트리아 비엔나 국제 센터)",
            "평화와 존엄성 수호 (Protecting Peace & Dignity)",
            "전 세계 라이온·레오 회원과 유엔 외교관·국제 지도자들이 참여하여 유엔 기구와의 오랜 파트너십을 바탕으로 글로벌 과제 및 지역사회 봉사를 논의",
        ),
        (
            "제46회 (2024년)",
            "2024년 3월 1일 (뉴욕 유엔 본부)",
            "세계 평화와 환경 관리 (World Peace and Environmental Stewardship)",
            "정부·기업·비영리 부문 지도자들과 함께 유엔 지속가능발전목표(SDGs) 2030 어젠다 협력 및 WFP·UNEP 유엔 프로그램 레오대표직 소개",
        ),
    ]

    parts: list[str] = ['<div class="charter">', "<dl>"]

    # Section 1: UN과 라이온스의 날 개요
    parts.append("<dt>UN과 라이온스의 날 (LDUN) 개요</dt>")
    parts.append('<dd class="rich-body">')
    parts.append('<div class="charter-article">')
    parts.append('<h3 class="article-title">UN과 라이온스의 날 (Lions Day with the United Nations)</h3>')
    parts.append(
        '<p><strong>공식 페이지:</strong> '
        '<a href="https://www.lionsclubs.org/ko/start-our-approach/lions-advocacy/lions-day-united-nations" target="_blank">'
        "https://www.lionsclubs.org/ko/start-our-approach/lions-advocacy/lions-day-united-nations</a>"
        ' (단축 주소: <a href="https://www.lionsclubs.org/ldun" target="_blank">lionsclubs.org/ldun</a>)</p>'
    )
    parts.append(
        "<p><strong>UN과 라이온스의 날(LDUN)</strong>은 1945년 유엔(UN) 설립 때부터 이어져 온 국제라이온스협회와 유엔의 "
        "오랜 파트너십을 기념하고, 유엔의 지속가능발전목표(SDGs) 달성과 인류가 직면한 글로벌 과제에 대한 "
        "공동 해결 방안을 모색하기 위해 매년 열리는 국제 옹호(Advocacy) 행사입니다.</p>"
    )
    parts.append(
        "<p>매년 2~4월경 미국 뉴욕 유엔 본부를 중심으로 개최되며, 해에 따라 오스트리아 비엔나, 스위스 제네바, "
        "케냐 나이로비 등 주요 유엔 사무국 거점에서도 병행 개최됩니다. 행사에는 전 세계 라이온·레오(청년 회원), "
        "유엔 외교관, 각국 정부 및 국제기구 인사들이 함께 참석합니다.</p>"
    )
    parts.append("</div>")
    parts.append("</dd>")

    # Section 2: 1945년 유엔헌장과 협력 역사
    parts.append("<dt>1945년 유엔헌장과 협력 역사</dt>")
    parts.append('<dd class="rich-body">')
    parts.append('<div class="charter-article">')
    parts.append('<h3 class="article-title">유엔 창설 초기부터 이어진 동반자 관계</h3>')
    parts.append(
        "<p>국제라이온스협회와 유엔의 인연은 제2차 세계대전 직후인 <strong>1945년 미국 샌프란시스코에서 열린 "
        "유엔헌장회의</strong>에서 시작되었습니다. 당시 국제라이온스협회 창설자 <strong>멜빈 존스(Melvin Jones)</strong>와 "
        "전 국제회장 <strong>프레드 W. 스미스(Fred W. Smith)</strong>, <strong>D. A. 스킨(D. A. Skeen)</strong> 등 "
        "라이온스 지도자들은 유엔 비정부기구(NGO) 헌장 부문 초안을 작성하고 개발하는 데 핵심적인 자문 역할을 수행했습니다.</p>"
    )
    parts.append(
        "<p>이후 국제라이온스협회는 <strong>1947년부터 유엔 경제사회이사회(ECOSOC)의 공식 자문 지위 NGO</strong>로 활동하며, "
        "유엔 산하 주요 전문기구들과 긴밀한 협력 및 제휴 관계를 유지하고 있습니다.</p>"
    )
    parts.append("<table>")
    parts.append("<thead><tr><th>유엔 기구</th><th>기관명</th><th>주요 협력 분야</th></tr></thead>")
    parts.append("<tbody>")
    for code, name, role in un_agencies:
        parts.append(
            f"<tr><td><strong>{html.escape(code)}</strong></td>"
            f"<td>{html.escape(name)}</td>"
            f"<td>{html.escape(role)}</td></tr>"
        )
    parts.append("</tbody>")
    parts.append("</table>")
    parts.append("</div>")
    parts.append("</dd>")

    # Section 3: 주요 프로그램 및 평화포스터 시상
    parts.append("<dt>주요 프로그램 및 국제 평화포스터 시상</dt>")
    parts.append('<dd class="rich-body">')
    parts.append('<div class="charter-article">')
    parts.append('<h3 class="article-title">LDUN 연례 주요 프로그램</h3>')
    parts.append("<ul>")
    parts.append(
        "<li><strong>글로벌 현안 패널 토론 및 강연:</strong> 유엔 외교관·고위 관계자·인도주의 리더들이 참여해 "
        "건강, 교육, 세계 평화, 기아 구호, 환경 보전, 유엔 지속가능발전목표(SDGs)와 연계한 지역사회 봉사 방안을 논의합니다.</li>"
    )
    parts.append(
        "<li><strong>국제 평화포스터·평화 에세이 경연대회 시상:</strong> 전 세계 청소년들이 참여하는 "
        "국제라이온스 평화포스터 및 평화 에세이 경연대회의 대상 수상자를 발표하고 공식 시상식을 진행합니다.</li>"
    )
    parts.append(
        "<li><strong>유엔 프로그램 라이온·레오 대표 교류:</strong> 유엔에 임명된 라이온스 및 레오 대표들이 "
        "WFP·UNEP 등 유엔 기구 임원들과 교류하며 글로벌 옹호활동과 봉사 네트워크를 확대합니다.</li>"
    )
    parts.append("</ul>")
    parts.append("</div>")

    parts.append('<div class="charter-article">')
    parts.append('<h3 class="article-title">국제이사회 방침서 및 옹호활동(Advocacy)</h3>')
    parts.append(
        "<p>국제라이온스협회 국제이사회 방침서 제13장(국제 관계)에서는 모든 라이온이 유엔의 인도주의적 목적과 "
        "유엔 기관의 활동을 이해하고 지지할 것을 명시하고 있으며, 매년 <strong>10월 24일 ‘유엔의 날’</strong> 기념과 "
        "유엔 대표 임명, ‘UN과 라이온스의 날’ 프로그램 운영 규정을 두고 있습니다.</p>"
    )
    parts.append("</div>")
    parts.append("</dd>")

    # Section 4: 최근 주요 개최 현황
    parts.append("<dt>최근 주요 개최 현황 (2024 · 2026)</dt>")
    parts.append('<dd class="rich-body">')
    parts.append('<div class="charter-article">')
    parts.append('<h3 class="article-title">최근 UN과 라이온스의 날 개최 기록</h3>')
    parts.append("<table>")
    parts.append("<thead><tr><th>회차 / 연도</th><th>일정 및 장소</th><th>주제</th><th>주요 내용</th></tr></thead>")
    parts.append("<tbody>")
    for edition, when_where, theme, summary in recent_events:
        parts.append(
            f"<tr><td><strong>{html.escape(edition)}</strong></td>"
            f"<td>{html.escape(when_where)}</td>"
            f"<td>{html.escape(theme)}</td>"
            f"<td>{html.escape(summary)}</td></tr>"
        )
    parts.append("</tbody>")
    parts.append("</table>")
    parts.append(
        '<p><strong>자세히 보기:</strong> '
        '<a href="https://www.lionsclubs.org/ko/start-our-approach/lions-advocacy/lions-day-united-nations" target="_blank">'
        "국제라이온스협회 UN과 라이온스의 날 공식 페이지 열기</a></p>"
    )
    parts.append("</div>")
    parts.append("</dd>")

    parts.append("</dl>")
    parts.append("</div>")
    return sanitize_encyclopedia_html("\n".join(parts))


def _format_dt(dt_val: Any) -> str:
    if dt_val is None:
        return ""
    if hasattr(dt_val, "strftime"):
        return dt_val.strftime("%Y-%m-%d %H:%M")
    return str(dt_val)


async def ensure_default_encyclopedia_docs(db: AsyncSession) -> int:
    """Seed the 8 Chapter 6 topics if missing. Returns count of newly inserted rows."""
    res = await db.execute(
        text("SELECT docTitle FROM yk_encyclopedia_doc WHERE attrib = :attrib"),
        {"attrib": ACTIVE_ATTRIB},
    )
    existing_titles = {str(r[0]).strip() for r in res.fetchall()}
    inserted = 0
    for item in DEFAULT_ENCYCLOPEDIA_DOCS:
        if item["docTitle"] in existing_titles:
            continue
        await db.execute(
            text("""
                INSERT INTO yk_encyclopedia_doc (sortNo, docCategory, docTitle, attrib)
                VALUES (:sortNo, :docCategory, :docTitle, :attrib)
            """),
            {
                "sortNo": item["sortNo"],
                "docCategory": item["docCategory"],
                "docTitle": item["docTitle"],
                "attrib": ACTIVE_ATTRIB,
            },
        )
        inserted += 1
    if inserted > 0:
        await db.commit()
    return inserted


async def get_encyclopedia_docs_list(db: AsyncSession) -> list[dict[str, Any]]:
    res = await db.execute(
        text("""
            SELECT d.docNo,
                   d.sortNo,
                   d.docCategory,
                   d.docTitle,
                   d.currentVersionNo,
                   d.regDate,
                   d.modDate,
                   v.versionLabel,
                   v.revisionDate,
                   (SELECT COUNT(*)
                    FROM yk_encyclopedia_version cv
                    WHERE cv.docNo = d.docNo AND cv.attrib = :attrib) AS versionCount
            FROM yk_encyclopedia_doc d
            LEFT JOIN yk_encyclopedia_version v
              ON d.currentVersionNo = v.versionNo AND v.attrib = :attrib
            WHERE d.attrib = :attrib
            ORDER BY d.sortNo ASC, d.docNo ASC
        """),
        {"attrib": ACTIVE_ATTRIB},
    )
    items: list[dict[str, Any]] = []
    for row in res.fetchall():
        d = dict(row._mapping)
        d["docNo"] = int(d["docNo"])
        d["sortNo"] = int(d.get("sortNo") or 0)
        d["currentVersionNo"] = int(d["currentVersionNo"]) if d.get("currentVersionNo") else None
        d["versionCount"] = int(d.get("versionCount") or 0)
        d["hasContent"] = d["currentVersionNo"] is not None
        d["regDate"] = _format_dt(d.get("regDate"))
        d["modDate"] = _format_dt(d.get("modDate"))
        items.append(d)
    return items


async def get_encyclopedia_doc_detail(
    doc_no: int,
    db: AsyncSession,
    version_no: int | None = None,
    include_drafts: bool = False,
) -> dict[str, Any]:
    doc_res = await db.execute(
        text("""
            SELECT docNo, sortNo, docCategory, docTitle, currentVersionNo, regDate, modDate
            FROM yk_encyclopedia_doc
            WHERE docNo = :docNo AND attrib = :attrib
        """),
        {"docNo": doc_no, "attrib": ACTIVE_ATTRIB},
    )
    doc_row = doc_res.fetchone()
    if doc_row is None:
        raise HTTPException(status_code=404, detail="백과 항목을 찾을 수 없습니다.")
    doc = dict(doc_row._mapping)

    status_filter_sql = "" if include_drafts else "AND v.status != 'DRAFT'"
    versions_res = await db.execute(
        text(f"""
            SELECT v.versionNo,
                   v.docNo,
                   v.versionLabel,
                   v.revisionDate,
                   v.revisionHistoryText,
                   v.revisionNote,
                   v.status,
                   v.createdBy,
                   COALESCE(u.userName, '') AS authorName,
                   v.regDate,
                   v.modDate
            FROM yk_encyclopedia_version v
            LEFT JOIN yk_user u ON v.createdBy = u.userNo
            WHERE v.docNo = :docNo AND v.attrib = :attrib {status_filter_sql}
            ORDER BY (v.versionNo = :currentVer) DESC, v.versionNo DESC
        """),
        {
            "docNo": doc_no,
            "attrib": ACTIVE_ATTRIB,
            "currentVer": doc.get("currentVersionNo") or 0,
        },
    )
    versions: list[dict[str, Any]] = []
    for r in versions_res.fetchall():
        v = dict(r._mapping)
        v["versionNo"] = int(v["versionNo"])
        v["docNo"] = int(v["docNo"])
        v["isCurrent"] = v["versionNo"] == doc.get("currentVersionNo")
        v["regDate"] = _format_dt(v.get("regDate"))
        v["modDate"] = _format_dt(v.get("modDate"))
        versions.append(v)

    target_version_no = version_no or doc.get("currentVersionNo")
    active_version: dict[str, Any] | None = None
    if target_version_no:
        active_res = await db.execute(
            text("""
                SELECT v.versionNo,
                       v.docNo,
                       v.versionLabel,
                       v.revisionDate,
                       v.revisionHistoryText,
                       v.revisionNote,
                       v.contentHtml,
                       v.status,
                       v.createdBy,
                       COALESCE(u.userName, '') AS authorName,
                       v.regDate,
                       v.modDate
                FROM yk_encyclopedia_version v
                LEFT JOIN yk_user u ON v.createdBy = u.userNo
                WHERE v.docNo = :docNo AND v.versionNo = :versionNo AND v.attrib = :attrib
            """),
            {"docNo": doc_no, "versionNo": target_version_no, "attrib": ACTIVE_ATTRIB},
        )
        row = active_res.fetchone()
        if row is not None:
            active_version = dict(row._mapping)
            active_version["versionNo"] = int(active_version["versionNo"])
            active_version["regDate"] = _format_dt(active_version.get("regDate"))
            active_version["modDate"] = _format_dt(active_version.get("modDate"))
            if not include_drafts and active_version.get("status") == "DRAFT":
                active_version = None

    if active_version is None and versions:
        fallback_ver_no = versions[0]["versionNo"]
        active_res = await db.execute(
            text("""
                SELECT v.versionNo,
                       v.docNo,
                       v.versionLabel,
                       v.revisionDate,
                       v.revisionHistoryText,
                       v.revisionNote,
                       v.contentHtml,
                       v.status,
                       v.createdBy,
                       COALESCE(u.userName, '') AS authorName,
                       v.regDate,
                       v.modDate
                FROM yk_encyclopedia_version v
                LEFT JOIN yk_user u ON v.createdBy = u.userNo
                WHERE v.docNo = :docNo AND v.versionNo = :versionNo AND v.attrib = :attrib
            """),
            {"docNo": doc_no, "versionNo": fallback_ver_no, "attrib": ACTIVE_ATTRIB},
        )
        row = active_res.fetchone()
        if row is not None:
            active_version = dict(row._mapping)
            active_version["versionNo"] = int(active_version["versionNo"])
            active_version["regDate"] = _format_dt(active_version.get("regDate"))
            active_version["modDate"] = _format_dt(active_version.get("modDate"))

    content_html = active_version.get("contentHtml", "") if active_version else ""
    toc = parse_encyclopedia_toc(content_html)

    return {
        "docNo": int(doc["docNo"]),
        "sortNo": int(doc.get("sortNo") or 0),
        "docCategory": doc.get("docCategory") or "",
        "docTitle": doc.get("docTitle") or "",
        "currentVersionNo": int(doc["currentVersionNo"]) if doc.get("currentVersionNo") else None,
        "regDate": _format_dt(doc.get("regDate")),
        "modDate": _format_dt(doc.get("modDate")),
        "activeVersion": active_version,
        "toc": toc,
        "versions": versions,
    }


async def save_encyclopedia_version(
    *,
    doc_no: int,
    save_mode: str,
    version_label: str,
    revision_date: str | None,
    revision_history_text: str | None,
    revision_note: str | None,
    content_html: str,
    user_no: int | None,
    db: AsyncSession,
    target_version_no: int | None = None,
) -> int:
    mode = save_mode.strip().lower()
    if mode not in {"new_version", "draft", "overwrite"}:
        raise HTTPException(status_code=400, detail="올바른 저장 방식이 아닙니다.")

    doc_res = await db.execute(
        text("SELECT docNo, currentVersionNo FROM yk_encyclopedia_doc WHERE docNo = :docNo AND attrib = :attrib"),
        {"docNo": doc_no, "attrib": ACTIVE_ATTRIB},
    )
    if doc_res.fetchone() is None:
        raise HTTPException(status_code=404, detail="백과 항목을 찾을 수 없습니다.")

    clean_label = _clean_text(version_label, 80)
    if not clean_label:
        raise HTTPException(status_code=400, detail="버전명을 입력해 주세요.")
    clean_html = sanitize_encyclopedia_html(content_html)
    if not clean_html:
        raise HTTPException(status_code=400, detail="본문 내용을 입력해 주세요.")

    clean_rev_date = _clean_text(revision_date, 50) or None
    clean_rev_history = (revision_history_text or "").strip() or None
    clean_rev_note = _clean_text(revision_note, 500) or None

    if mode == "overwrite" and target_version_no:
        existing_res = await db.execute(
            text("""
                SELECT versionNo FROM yk_encyclopedia_version
                WHERE versionNo = :versionNo AND docNo = :docNo AND attrib = :attrib
            """),
            {"versionNo": target_version_no, "docNo": doc_no, "attrib": ACTIVE_ATTRIB},
        )
        if existing_res.fetchone() is None:
            raise HTTPException(status_code=404, detail="수정할 버전을 찾을 수 없습니다.")
        await db.execute(
            text("""
                UPDATE yk_encyclopedia_version
                SET versionLabel = :versionLabel,
                    revisionDate = :revisionDate,
                    revisionHistoryText = :revisionHistoryText,
                    revisionNote = :revisionNote,
                    contentHtml = :contentHtml,
                    modDate = NOW()
                WHERE versionNo = :versionNo AND docNo = :docNo AND attrib = :attrib
            """),
            {
                "versionNo": target_version_no,
                "docNo": doc_no,
                "versionLabel": clean_label,
                "revisionDate": clean_rev_date,
                "revisionHistoryText": clean_rev_history,
                "revisionNote": clean_rev_note,
                "contentHtml": clean_html,
                "attrib": ACTIVE_ATTRIB,
            },
        )
        await db.execute(
            text("UPDATE yk_encyclopedia_doc SET modDate = NOW() WHERE docNo = :docNo"),
            {"docNo": doc_no},
        )
        await db.commit()
        return int(target_version_no)

    target_status = "DRAFT" if mode == "draft" else "PUBLISHED"
    if target_status == "PUBLISHED":
        await db.execute(
            text("""
                UPDATE yk_encyclopedia_version
                SET status = 'ARCHIVED', modDate = NOW()
                WHERE docNo = :docNo AND status = 'PUBLISHED' AND attrib = :attrib
            """),
            {"docNo": doc_no, "attrib": ACTIVE_ATTRIB},
        )

    insert_res = await db.execute(
        text("""
            INSERT INTO yk_encyclopedia_version
            (docNo, versionLabel, revisionDate, revisionHistoryText, revisionNote, contentHtml, status, createdBy, attrib)
            VALUES (:docNo, :versionLabel, :revisionDate, :revisionHistoryText, :revisionNote, :contentHtml, :status, :createdBy, :attrib)
        """),
        {
            "docNo": doc_no,
            "versionLabel": clean_label,
            "revisionDate": clean_rev_date,
            "revisionHistoryText": clean_rev_history,
            "revisionNote": clean_rev_note,
            "contentHtml": clean_html,
            "status": target_status,
            "createdBy": user_no,
            "attrib": ACTIVE_ATTRIB,
        },
    )
    new_ver_no = int(insert_res.lastrowid)

    if target_status == "PUBLISHED":
        await db.execute(
            text("""
                UPDATE yk_encyclopedia_doc
                SET currentVersionNo = :versionNo, modDate = NOW()
                WHERE docNo = :docNo
            """),
            {"versionNo": new_ver_no, "docNo": doc_no},
        )

    await db.commit()
    return new_ver_no


async def publish_encyclopedia_version(doc_no: int, version_no: int, db: AsyncSession) -> None:
    res = await db.execute(
        text("""
            SELECT versionNo FROM yk_encyclopedia_version
            WHERE versionNo = :versionNo AND docNo = :docNo AND attrib = :attrib
        """),
        {"versionNo": version_no, "docNo": doc_no, "attrib": ACTIVE_ATTRIB},
    )
    if res.fetchone() is None:
        raise HTTPException(status_code=404, detail="게시할 버전을 찾을 수 없습니다.")

    await db.execute(
        text("""
            UPDATE yk_encyclopedia_version
            SET status = 'ARCHIVED', modDate = NOW()
            WHERE docNo = :docNo AND status = 'PUBLISHED' AND attrib = :attrib
        """),
        {"docNo": doc_no, "attrib": ACTIVE_ATTRIB},
    )
    await db.execute(
        text("""
            UPDATE yk_encyclopedia_version
            SET status = 'PUBLISHED', modDate = NOW()
            WHERE versionNo = :versionNo AND docNo = :docNo AND attrib = :attrib
        """),
        {"versionNo": version_no, "docNo": doc_no, "attrib": ACTIVE_ATTRIB},
    )
    await db.execute(
        text("""
            UPDATE yk_encyclopedia_doc
            SET currentVersionNo = :versionNo, modDate = NOW()
            WHERE docNo = :docNo
        """),
        {"versionNo": version_no, "docNo": doc_no},
    )
    await db.commit()


def register_encyclopedia_routes(app, templates, get_db, get_current_user, require_admin) -> None:
    # ==========================================
    # Public JSON APIs for Flutter App (Chapter 6)
    # ==========================================
    @app.get("/api/yk55/encyclopedia")
    async def api_yk55_encyclopedia_list(db: AsyncSession = Depends(get_db)):
        return await get_encyclopedia_docs_list(db)

    @app.get("/api/yk55/encyclopedia/{doc_no:int}")
    async def api_yk55_encyclopedia_detail(
        doc_no: int,
        version_no: int | None = Query(None),
        db: AsyncSession = Depends(get_db),
    ):
        return await get_encyclopedia_doc_detail(
            doc_no,
            db,
            version_no=version_no,
            include_drafts=False,
        )

    @app.get("/api/yk55/encyclopedia/{doc_no:int}/versions/{version_no:int}")
    async def api_yk55_encyclopedia_version_detail(
        doc_no: int,
        version_no: int,
        db: AsyncSession = Depends(get_db),
    ):
        return await get_encyclopedia_doc_detail(
            doc_no,
            db,
            version_no=version_no,
            include_drafts=False,
        )

    # ==========================================
    # Admin Web Pages (/yk55encyclopedia)
    # ==========================================
    @app.get("/yk55encyclopedia", response_class=HTMLResponse)
    async def yk55encyclopedia_list(
        request: Request,
        db: AsyncSession = Depends(get_db),
        user_no: int = Depends(get_current_user),
    ):
        docs = await get_encyclopedia_docs_list(db)
        return templates.TemplateResponse(
            "yk55/yk55_encyclopedia_list.html",
            {
                "request": request,
                "session": dict(request.session),
                "docs": docs,
                "categories": ENCYCLOPEDIA_CATEGORIES,
            },
        )

    @app.post("/yk55encyclopedia/seed-defaults")
    async def yk55encyclopedia_seed_defaults(
        db: AsyncSession = Depends(get_db),
        user_no: int = Depends(require_admin),
    ):
        inserted = await ensure_default_encyclopedia_docs(db)
        return RedirectResponse(f"/yk55encyclopedia?seeded={inserted}", status_code=303)

    @app.post("/yk55encyclopedia/docs/add")
    async def yk55encyclopedia_doc_add(
        sortNo: int = Form(0),
        docCategory: str = Form("국제협회"),
        docTitle: str = Form(...),
        db: AsyncSession = Depends(get_db),
        user_no: int = Depends(require_admin),
    ):
        clean_title = _clean_text(docTitle, 255)
        if not clean_title:
            raise HTTPException(status_code=400, detail="항목명을 입력해 주세요.")
        clean_cat = _clean_text(docCategory, 50) or "국제협회"
        res = await db.execute(
            text("""
                INSERT INTO yk_encyclopedia_doc (sortNo, docCategory, docTitle, attrib)
                VALUES (:sortNo, :docCategory, :docTitle, :attrib)
            """),
            {
                "sortNo": sortNo,
                "docCategory": clean_cat,
                "docTitle": clean_title,
                "attrib": ACTIVE_ATTRIB,
            },
        )
        new_doc_no = int(res.lastrowid)
        await db.commit()
        return RedirectResponse(f"/yk55encyclopedia/docs/{new_doc_no}?created=1", status_code=303)

    @app.post("/yk55encyclopedia/docs/{doc_no:int}/update")
    async def yk55encyclopedia_doc_update(
        doc_no: int,
        sortNo: int = Form(0),
        docCategory: str = Form("국제협회"),
        docTitle: str = Form(...),
        db: AsyncSession = Depends(get_db),
        user_no: int = Depends(require_admin),
    ):
        clean_title = _clean_text(docTitle, 255)
        if not clean_title:
            raise HTTPException(status_code=400, detail="항목명을 입력해 주세요.")
        await db.execute(
            text("""
                UPDATE yk_encyclopedia_doc
                SET sortNo = :sortNo,
                    docCategory = :docCategory,
                    docTitle = :docTitle,
                    modDate = NOW()
                WHERE docNo = :docNo AND attrib = :attrib
            """),
            {
                "docNo": doc_no,
                "sortNo": sortNo,
                "docCategory": _clean_text(docCategory, 50) or "국제협회",
                "docTitle": clean_title,
                "attrib": ACTIVE_ATTRIB,
            },
        )
        await db.commit()
        return RedirectResponse(f"/yk55encyclopedia/docs/{doc_no}?meta_saved=1", status_code=303)

    @app.post("/yk55encyclopedia/docs/{doc_no:int}/delete")
    async def yk55encyclopedia_doc_delete(
        doc_no: int,
        db: AsyncSession = Depends(get_db),
        user_no: int = Depends(require_admin),
    ):
        await db.execute(
            text("""
                UPDATE yk_encyclopedia_doc
                SET attrib = :deleted, modDate = NOW()
                WHERE docNo = :docNo
            """),
            {"deleted": DELETED_ATTRIB, "docNo": doc_no},
        )
        await db.commit()
        return RedirectResponse("/yk55encyclopedia?deleted=1", status_code=303)

    @app.get("/yk55encyclopedia/docs/{doc_no:int}", response_class=HTMLResponse)
    async def yk55encyclopedia_doc_detail_page(
        request: Request,
        doc_no: int,
        version_no: int | None = Query(None),
        db: AsyncSession = Depends(get_db),
        user_no: int = Depends(get_current_user),
    ):
        detail = await get_encyclopedia_doc_detail(
            doc_no,
            db,
            version_no=version_no,
            include_drafts=True,
        )
        versions_with_content_res = await db.execute(
            text("""
                SELECT versionNo, versionLabel, revisionDate, status, contentHtml
                FROM yk_encyclopedia_version
                WHERE docNo = :docNo AND attrib = :attrib
                ORDER BY versionNo DESC
            """),
            {"docNo": doc_no, "attrib": ACTIVE_ATTRIB},
        )
        version_contents = {
            int(r._mapping["versionNo"]): r._mapping["contentHtml"]
            for r in versions_with_content_res.fetchall()
        }
        return templates.TemplateResponse(
            "yk55/yk55_encyclopedia_detail.html",
            {
                "request": request,
                "session": dict(request.session),
                "doc": detail,
                "categories": ENCYCLOPEDIA_CATEGORIES,
                "version_contents": version_contents,
            },
        )

    @app.post("/yk55encyclopedia/docs/{doc_no:int}/versions/save")
    async def yk55encyclopedia_version_save(
        request: Request,
        doc_no: int,
        save_mode: str = Form("new_version"),
        targetVersionNo: str = Form(""),
        versionLabel: str = Form(...),
        revisionDate: str = Form(""),
        revisionHistoryText: str = Form(""),
        revisionNote: str = Form(""),
        contentHtml: str = Form(""),
        db: AsyncSession = Depends(get_db),
        user_no: int = Depends(require_admin),
    ):
        parsed_target = int(targetVersionNo) if targetVersionNo.strip().isdigit() else None
        try:
            saved_ver_no = await save_encyclopedia_version(
                doc_no=doc_no,
                save_mode=save_mode,
                version_label=versionLabel,
                revision_date=revisionDate,
                revision_history_text=revisionHistoryText,
                revision_note=revisionNote,
                content_html=contentHtml,
                user_no=request.session.get("user_No"),
                db=db,
                target_version_no=parsed_target,
            )
        except HTTPException as exc:
            return RedirectResponse(
                f"/yk55encyclopedia/docs/{doc_no}?error={quote(str(exc.detail))}",
                status_code=303,
            )
        return RedirectResponse(
            f"/yk55encyclopedia/docs/{doc_no}?version_no={saved_ver_no}&saved=1",
            status_code=303,
        )

    @app.post("/yk55encyclopedia/docs/{doc_no:int}/versions/{version_no:int}/publish")
    async def yk55encyclopedia_version_publish(
        doc_no: int,
        version_no: int,
        db: AsyncSession = Depends(get_db),
        user_no: int = Depends(require_admin),
    ):
        await publish_encyclopedia_version(doc_no, version_no, db)
        return RedirectResponse(
            f"/yk55encyclopedia/docs/{doc_no}?version_no={version_no}&published=1",
            status_code=303,
        )

    @app.post("/yk55encyclopedia/docs/{doc_no:int}/versions/{version_no:int}/delete")
    async def yk55encyclopedia_version_delete(
        doc_no: int,
        version_no: int,
        db: AsyncSession = Depends(get_db),
        user_no: int = Depends(require_admin),
    ):
        doc_res = await db.execute(
            text("SELECT currentVersionNo FROM yk_encyclopedia_doc WHERE docNo = :docNo AND attrib = :attrib"),
            {"docNo": doc_no, "attrib": ACTIVE_ATTRIB},
        )
        doc_row = doc_res.fetchone()
        if doc_row is not None and doc_row[0] == version_no:
            return RedirectResponse(
                f"/yk55encyclopedia/docs/{doc_no}?error={quote('현재 게시중인 버전은 삭제할 수 없습니다.')}",
                status_code=303,
            )
        await db.execute(
            text("""
                UPDATE yk_encyclopedia_version
                SET attrib = :deleted, modDate = NOW()
                WHERE versionNo = :versionNo AND docNo = :docNo
            """),
            {"deleted": DELETED_ATTRIB, "versionNo": version_no, "docNo": doc_no},
        )
        await db.commit()
        return RedirectResponse(f"/yk55encyclopedia/docs/{doc_no}?deleted=1", status_code=303)

    @app.post("/yk55encyclopedia/docs/{doc_no:int}/sync-lionpress")
    async def yk55encyclopedia_sync_lionpress(
        request: Request,
        doc_no: int,
        db: AsyncSession = Depends(get_db),
        user_no: int = Depends(require_admin),
    ):
        try:
            period_label, committee_rows, issues = await asyncio.to_thread(fetch_lionpress_archive, 10)
            if not issues:
                raise ValueError("라이온지 PDF 목록을 가져오지 못했습니다.")
            content_html = build_lionpress_encyclopedia_html(period_label, committee_rows, issues)
            latest = issues[0]
            oldest = issues[-1]
            today_str = date.today().isoformat()
            saved_ver_no = await save_encyclopedia_version(
                doc_no=doc_no,
                save_mode="new_version",
                version_label=f"{latest['title']} 기준 ({today_str})",
                revision_date=latest.get("date") or today_str,
                revision_history_text=(
                    "출처: 공식어판 라이온지 홈페이지 (http://www.lionpress.co.kr/)\n"
                    f"수록 범위: {oldest['title']} ~ {latest['title']} (총 {len(issues)}호)"
                ),
                revision_note=f"라이온지 월간 PDF 자동 동기화 ({len(issues)}호)",
                content_html=content_html,
                user_no=request.session.get("user_No"),
                db=db,
            )
        except Exception as exc:
            return RedirectResponse(
                f"/yk55encyclopedia/docs/{doc_no}?error={quote(f'라이온지 동기화 실패: {exc}')}",
                status_code=303,
            )
        return RedirectResponse(
            f"/yk55encyclopedia/docs/{doc_no}?version_no={saved_ver_no}&saved=1",
            status_code=303,
        )
