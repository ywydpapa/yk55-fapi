from __future__ import annotations

import html
from html.parser import HTMLParser
import re
from typing import Any
from urllib.parse import quote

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
        "img",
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
        for k, v in attrs:
            key = k.lower()
            if key == "style" and v:
                safe_style = _sanitize_inline_style(v)
                if safe_style:
                    clean_attrs.append(f'style="{html.escape(safe_style, quote=True)}"')
            elif key == "src" and t == "img" and v:
                if _is_safe_src(v):
                    clean_attrs.append(f'src="{html.escape(v.strip(), quote=True)}"')
            elif key in self.ALLOWED_ATTRS and v is not None:
                clean_attrs.append(f'{key}="{html.escape(v, quote=True)}"')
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
