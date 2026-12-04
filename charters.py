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

CHARTER_CATEGORIES: list[str] = [
    "국제·표준헌장",
    "연합회·복합지구",
    "355-A지구 헌장",
    "장학회",
    "355-A지구 규정",
]

DEFAULT_CHARTER_DOCS: list[dict[str, Any]] = [
    {"sortNo": 1, "docCategory": "국제·표준헌장", "docTitle": "국제라이온스협회 헌장 및 부칙"},
    {"sortNo": 2, "docCategory": "국제·표준헌장", "docTitle": "표준 지구헌장 및 부칙"},
    {"sortNo": 3, "docCategory": "국제·표준헌장", "docTitle": "국제협회 표준클럽 헌장 및 부칙"},
    {"sortNo": 4, "docCategory": "국제·표준헌장", "docTitle": "표준 레오클럽 헌장"},
    {"sortNo": 5, "docCategory": "연합회·복합지구", "docTitle": "국제라이온스협회 한국연합회 정관"},
    {"sortNo": 6, "docCategory": "연합회·복합지구", "docTitle": "한국시력보존센타 회칙"},
    {"sortNo": 7, "docCategory": "연합회·복합지구", "docTitle": "355복합지구 헌장 및 부칙"},
    {"sortNo": 8, "docCategory": "연합회·복합지구", "docTitle": "355복합지구 총재협의회 의장선거관리 규정"},
    {"sortNo": 9, "docCategory": "355-A지구 헌장", "docTitle": "355-A지구 헌장 및 부칙"},
    {"sortNo": 10, "docCategory": "355-A지구 규정", "docTitle": "355-A지구 총재·지구 제1,2부총재 선거관리 규정"},
    {"sortNo": 11, "docCategory": "355-A지구 규정", "docTitle": "355-A지구 총재·지구 제1,2부총재 선거관리 규정 시행세칙"},
    {"sortNo": 12, "docCategory": "355-A지구 규정", "docTitle": "355-A지구 조의규정"},
    {"sortNo": 13, "docCategory": "355-A지구 규정", "docTitle": "355-A지구 표창규정"},
    {"sortNo": 14, "docCategory": "355-A지구 규정", "docTitle": "355-A지구 회관관리 운영위원회 규정"},
    {"sortNo": 15, "docCategory": "355-A지구 규정", "docTitle": "355-A (부산)지구 라이온스 회관 재건축 추진위원회 규정"},
    {"sortNo": 16, "docCategory": "장학회", "docTitle": "재단법인 국제라이온스협회 부산지구 장학회 정관"},
    {"sortNo": 17, "docCategory": "장학회", "docTitle": "재단법인 국제라이온스협회 부산지구 장학회 정관 시행세칙"},
    {"sortNo": 18, "docCategory": "355-A지구 규정", "docTitle": "355-A지구 처무규정"},
    {"sortNo": 19, "docCategory": "355-A지구 규정", "docTitle": "355-A지구 인사 규정"},
    {"sortNo": 20, "docCategory": "355-A지구 규정", "docTitle": "355-A지구 문서규정"},
    {"sortNo": 21, "docCategory": "355-A지구 규정", "docTitle": "355-A지구 재무·회계 규정"},
    {"sortNo": 22, "docCategory": "355-A지구 규정", "docTitle": "355-A지구 위임전결 규정"},
    {"sortNo": 23, "docCategory": "355-A지구 규정", "docTitle": "355-A지구 감사규정"},
    {"sortNo": 24, "docCategory": "355-A지구 규정", "docTitle": "355-A지구 연수원규정"},
    {"sortNo": 25, "docCategory": "355-A지구 규정", "docTitle": "355-A지구 운영위원회 규정"},
    {"sortNo": 26, "docCategory": "355-A지구 규정", "docTitle": "355-A지구 인사위원회 규정"},
    {"sortNo": 27, "docCategory": "355-A지구 규정", "docTitle": "355-A지구 중, 장기 발전위원회 규정"},
    {"sortNo": 28, "docCategory": "355-A지구 규정", "docTitle": "355-A지구 윤리위원회 규정"},
]


def _clean_text(value: Any, max_len: int = 255) -> str:
    if value is None:
        return ""
    return str(value).strip()[:max_len]


class _CharterHtmlSanitizer(HTMLParser):
    ALLOWED_TAGS = {
        "div", "dl", "dt", "dd", "p", "br", "hr",
        "h1", "h2", "h3", "h4", "h5", "h6",
        "strong", "b", "em", "i", "u", "span",
        "ul", "ol", "li", "blockquote",
        "table", "thead", "tbody", "tfoot", "tr", "th", "td",
    }
    VOID_TAGS = {"br", "hr"}
    SKIP_CONTENT_TAGS = {"script", "style", "iframe", "object", "embed", "noscript"}
    ALLOWED_ATTRS = {"class", "colspan", "rowspan", "align", "type"}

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


def _sanitize_inline_style(style: str) -> str:
    allowed_props = {"text-align", "margin-left", "padding-left", "font-weight"}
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


def sanitize_charter_html(raw_html: str) -> str:
    if not raw_html:
        return ""
    parser = _CharterHtmlSanitizer()
    parser.feed(raw_html)
    parser.close()
    return "".join(parser.parts).strip()


def text_to_charter_html(plain_text: str) -> str:
    """Convert plain-text Korean charter/regulation text into <div class="charter"><dl>...</dl></div> HTML."""
    lines = [line.rstrip() for line in plain_text.replace("\r\n", "\n").split("\n")]
    out: list[str] = ['<div class="charter">', "<dl>"]
    in_dd = False
    chapter_re = re.compile(r"^(제\s*\d+\s*장(?:\s+.*)?|부\s*칙(?:\s+.*)?)$")
    article_re = re.compile(r"^(제\s*\d+\s*절(?:\s+.*)?|제\s*\d+\s*조(?:\s+.*)?)$")

    def ensure_dd() -> None:
        nonlocal in_dd
        if not in_dd:
            out.append('<dt>본 문</dt>')
            out.append('<dd class="a_list">')
            in_dd = True

    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped:
            continue
        if chapter_re.match(stripped):
            if in_dd:
                out.append("</dd>")
            out.append(f"<dt>{html.escape(stripped)}</dt>")
            out.append('<dd class="a_list">')
            in_dd = True
        elif article_re.match(stripped):
            ensure_dd()
            out.append(f"<p>{html.escape(stripped)}</p>")
        else:
            ensure_dd()
            leading_spaces = len(raw_line) - len(raw_line.lstrip(" "))
            indent = "&nbsp;" * min(leading_spaces, 12)
            if not indent:
                indent = "&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;"
            out.append(f"{indent}{html.escape(stripped)}<br>")

    if in_dd:
        out.append("</dd>")
    out.append("</dl>")
    out.append("</div>")
    return "\n".join(out)


def extract_charter_from_lc355a_html(raw_html: str) -> tuple[str, str]:
    """Extract (revision_history_text, charter_body_html) from an lc355a.or.kr charter HTML snippet."""
    working = raw_html.strip()
    start = working.find('<div class="charter">')
    if start != -1:
        working = working[start:]
        end_comment = working.find("<!--//charter-->")
        if end_comment != -1:
            working = working[: end_comment + len("<!--//charter-->")]

    revision_lines: list[str] = []
    rev_match = re.search(
        r'<div[^>]*text-align:\s*right[^>]*>(.*?)</div>',
        working,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if rev_match:
        rev_inner = re.sub(r"<br\s*/?>", "\n", rev_match.group(1), flags=re.IGNORECASE)
        rev_inner = re.sub(r"<[^>]+>", "", rev_inner)
        revision_lines = [line.strip() for line in html.unescape(rev_inner).splitlines() if line.strip()]
        working = working[: rev_match.start()] + working[rev_match.end() :]

    return "\n".join(revision_lines), sanitize_charter_html(working)


def convert_international_charter_html(raw_html: str) -> str:
    """Convert standalone Lions International Constitution & By-Laws HTML into <div class='charter'><dl>...</dl></div>."""
    main_match = re.search(r"<main[^>]*>(.*?)</main>", raw_html, flags=re.IGNORECASE | re.DOTALL)
    body = main_match.group(1) if main_match else raw_html

    section_pattern = re.compile(
        r'<section\s+id="([^"]+)"[^>]*>(.*?)</section>',
        flags=re.IGNORECASE | re.DOTALL,
    )
    sections_by_id: dict[str, str] = {}
    for m in section_pattern.finditer(body):
        sec_id = m.group(1).strip()
        sec_inner = m.group(2).strip()
        sec_inner = re.sub(
            r'(<div\s+class="officer-item"[^>]*>\s*<strong>.*?</strong>)\s*(<span>)',
            r"\1<br>\2",
            sec_inner,
            flags=re.IGNORECASE | re.DOTALL,
        )
        sections_by_id[sec_id] = f'<div class="charter-article">\n{sec_inner}\n</div>'

    if not sections_by_id:
        return sanitize_charter_html(body)

    groups: list[tuple[str, list[str]]] = [
        ("개요 · 목적 및 임원진", ["intro", "officers"]),
        ("제1부 국제 헌장 (제1조~제9조)", [f"const-{i}" for i in range(1, 10)]),
        ("제2부 부칙 (제1조~제7조)", [f"bylaw-{i}" for i in range(1, 8)]),
        ("제2부 부칙 (제8조~제14조)", [f"bylaw-{i}" for i in range(8, 15)]),
        ("첨부 A · B (회원분류)", ["appendix-a", "appendix-b"]),
        ("국제협회 윤리강령", ["ethics"]),
    ]

    parts: list[str] = ['<div class="charter">', "<dl>"]
    used_ids: set[str] = set()
    for title, id_list in groups:
        chunk = [sections_by_id[sid] for sid in id_list if sid in sections_by_id]
        used_ids.update(id_list)
        if chunk:
            parts.append(f"<dt>{html.escape(title)}</dt>")
            parts.append('<dd class="rich-body">')
            parts.extend(chunk)
            parts.append("</dd>")

    leftovers = [v for k, v in sections_by_id.items() if k not in used_ids]
    if leftovers:
        parts.append("<dt>기타</dt>")
        parts.append('<dd class="rich-body">')
        parts.extend(leftovers)
        parts.append("</dd>")

    parts.append("</dl>")
    parts.append("</div>")
    return sanitize_charter_html("\n".join(parts))


def parse_charter_toc(content_html: str) -> list[dict[str, str]]:
    """Extract hierarchical Table of Contents (chapters, sections, articles) from charter HTML."""
    toc: list[dict[str, str]] = []
    if not content_html:
        return toc

    for match in re.finditer(r"<(dt|p|h2|h3|h4)[^>]*>(.*?)</\1>", content_html, flags=re.IGNORECASE | re.DOTALL):
        tag = match.group(1).lower()
        text_val = re.sub(r"<[^>]+>", "", match.group(2))
        text_val = re.sub(r"\s+", " ", html.unescape(text_val).replace("\xa0", " ")).strip()
        if not text_val:
            continue
        if tag in {"dt", "h2"}:
            toc.append({"type": "chapter", "title": text_val})
        elif tag == "h3":
            if re.match(r"^제\s*\d+\s*조", text_val):
                toc.append({"type": "article", "title": text_val})
            else:
                toc.append({"type": "section", "title": text_val})
        elif re.match(r"^제\s*\d+\s*절", text_val):
            toc.append({"type": "section", "title": text_val})
        elif re.match(r"^제\s*\d+\s*조", text_val) and len(text_val) <= 60 and not text_val.endswith("."):
            toc.append({"type": "article", "title": text_val})
    return toc


def _format_dt(dt_val: Any) -> str:
    if dt_val is None:
        return ""
    if hasattr(dt_val, "strftime"):
        return dt_val.strftime("%Y-%m-%d %H:%M")
    return str(dt_val)


async def ensure_default_charter_docs(db: AsyncSession) -> int:
    """Seed the 28 Chapter 7 titles if missing. Returns count of newly inserted rows."""
    res = await db.execute(
        text("SELECT docTitle FROM yk_charter_doc WHERE attrib = :attrib"),
        {"attrib": ACTIVE_ATTRIB},
    )
    existing_titles = {str(r[0]).strip() for r in res.fetchall()}
    inserted = 0
    for item in DEFAULT_CHARTER_DOCS:
        if item["docTitle"] in existing_titles:
            continue
        await db.execute(
            text("""
                INSERT INTO yk_charter_doc (sortNo, docCategory, docTitle, attrib)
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
    if inserted:
        await db.commit()
    return inserted


async def get_charter_docs_list(db: AsyncSession) -> list[dict[str, Any]]:
    query = text("""
        SELECT d.docNo,
               d.sortNo,
               d.docCategory,
               d.docTitle,
               d.currentVersionNo,
               d.regDate,
               d.modDate,
               v.versionLabel,
               v.revisionDate,
               v.revisionNote,
               v.status AS currentStatus,
               v.regDate AS versionRegDate,
               CASE WHEN v.versionNo IS NOT NULL AND CHAR_LENGTH(TRIM(v.contentHtml)) > 0 THEN 1 ELSE 0 END AS hasContent,
               COALESCE(vc.versionCount, 0) AS versionCount
        FROM yk_charter_doc d
        LEFT JOIN yk_charter_version v
            ON d.currentVersionNo = v.versionNo
            AND v.attrib = :attrib
        LEFT JOIN (
            SELECT docNo, COUNT(*) AS versionCount
            FROM yk_charter_version
            WHERE attrib = :attrib
            GROUP BY docNo
        ) vc ON d.docNo = vc.docNo
        WHERE d.attrib = :attrib
        ORDER BY d.sortNo ASC, d.docNo ASC
    """)
    result = await db.execute(query, {"attrib": ACTIVE_ATTRIB})
    items: list[dict[str, Any]] = []
    for row in result.fetchall():
        d = dict(row._mapping)
        d["docNo"] = int(d["docNo"])
        d["sortNo"] = int(d.get("sortNo") or 0)
        d["currentVersionNo"] = int(d["currentVersionNo"]) if d.get("currentVersionNo") else None
        d["hasContent"] = bool(d.get("hasContent"))
        d["versionCount"] = int(d.get("versionCount") or 0)
        d["regDate"] = _format_dt(d.get("regDate"))
        d["modDate"] = _format_dt(d.get("modDate"))
        d["versionRegDate"] = _format_dt(d.get("versionRegDate"))
        items.append(d)
    return items


async def get_charter_doc_detail(
    doc_no: int,
    db: AsyncSession,
    version_no: int | None = None,
    include_drafts: bool = False,
) -> dict[str, Any]:
    doc_res = await db.execute(
        text("""
            SELECT docNo, sortNo, docCategory, docTitle, currentVersionNo, regDate, modDate
            FROM yk_charter_doc
            WHERE docNo = :docNo AND attrib = :attrib
        """),
        {"docNo": doc_no, "attrib": ACTIVE_ATTRIB},
    )
    doc_row = doc_res.fetchone()
    if doc_row is None:
        raise HTTPException(status_code=404, detail="헌장/규정 문서를 찾을 수 없습니다.")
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
            FROM yk_charter_version v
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
                FROM yk_charter_version v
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
        # Fall back to first available non-draft version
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
                FROM yk_charter_version v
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
    toc = parse_charter_toc(content_html)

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


async def save_charter_version(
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
    """Save a charter/regulation version under one of: 'new_version', 'draft', 'overwrite'."""
    mode = save_mode.strip().lower()
    if mode not in {"new_version", "draft", "overwrite"}:
        raise HTTPException(status_code=400, detail="올바른 저장 방식이 아닙니다.")

    doc_res = await db.execute(
        text("SELECT docNo, currentVersionNo FROM yk_charter_doc WHERE docNo = :docNo AND attrib = :attrib"),
        {"docNo": doc_no, "attrib": ACTIVE_ATTRIB},
    )
    doc_row = doc_res.fetchone()
    if doc_row is None:
        raise HTTPException(status_code=404, detail="헌장/규정 문서를 찾을 수 없습니다.")

    clean_label = _clean_text(version_label, 80)
    if not clean_label:
        raise HTTPException(status_code=400, detail="버전명을 입력해 주세요.")
    clean_html = sanitize_charter_html(content_html)
    if not clean_html:
        raise HTTPException(status_code=400, detail="헌장/규정 본문을 입력해 주세요.")

    clean_rev_date = _clean_text(revision_date, 50) or None
    clean_rev_history = (revision_history_text or "").strip() or None
    clean_rev_note = _clean_text(revision_note, 500) or None

    if mode == "overwrite" and target_version_no:
        existing_res = await db.execute(
            text("""
                SELECT versionNo FROM yk_charter_version
                WHERE versionNo = :versionNo AND docNo = :docNo AND attrib = :attrib
            """),
            {"versionNo": target_version_no, "docNo": doc_no, "attrib": ACTIVE_ATTRIB},
        )
        if existing_res.fetchone() is None:
            raise HTTPException(status_code=404, detail="수정할 버전을 찾을 수 없습니다.")
        await db.execute(
            text("""
                UPDATE yk_charter_version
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
            text("UPDATE yk_charter_doc SET modDate = NOW() WHERE docNo = :docNo"),
            {"docNo": doc_no},
        )
        await db.commit()
        return int(target_version_no)

    target_status = "DRAFT" if mode == "draft" else "PUBLISHED"
    if target_status == "PUBLISHED":
        await db.execute(
            text("""
                UPDATE yk_charter_version
                SET status = 'ARCHIVED', modDate = NOW()
                WHERE docNo = :docNo AND status = 'PUBLISHED' AND attrib = :attrib
            """),
            {"docNo": doc_no, "attrib": ACTIVE_ATTRIB},
        )

    insert_res = await db.execute(
        text("""
            INSERT INTO yk_charter_version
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
                UPDATE yk_charter_doc
                SET currentVersionNo = :versionNo, modDate = NOW()
                WHERE docNo = :docNo
            """),
            {"versionNo": new_ver_no, "docNo": doc_no},
        )

    await db.commit()
    return new_ver_no


async def publish_charter_version(doc_no: int, version_no: int, db: AsyncSession) -> None:
    res = await db.execute(
        text("""
            SELECT versionNo FROM yk_charter_version
            WHERE versionNo = :versionNo AND docNo = :docNo AND attrib = :attrib
        """),
        {"versionNo": version_no, "docNo": doc_no, "attrib": ACTIVE_ATTRIB},
    )
    if res.fetchone() is None:
        raise HTTPException(status_code=404, detail="게시할 버전을 찾을 수 없습니다.")

    await db.execute(
        text("""
            UPDATE yk_charter_version
            SET status = 'ARCHIVED', modDate = NOW()
            WHERE docNo = :docNo AND status = 'PUBLISHED' AND attrib = :attrib
        """),
        {"docNo": doc_no, "attrib": ACTIVE_ATTRIB},
    )
    await db.execute(
        text("""
            UPDATE yk_charter_version
            SET status = 'PUBLISHED', modDate = NOW()
            WHERE versionNo = :versionNo AND docNo = :docNo AND attrib = :attrib
        """),
        {"versionNo": version_no, "docNo": doc_no, "attrib": ACTIVE_ATTRIB},
    )
    await db.execute(
        text("""
            UPDATE yk_charter_doc
            SET currentVersionNo = :versionNo, modDate = NOW()
            WHERE docNo = :docNo
        """),
        {"versionNo": version_no, "docNo": doc_no},
    )
    await db.commit()


def register_charter_routes(app, templates, get_db, get_current_user, require_admin) -> None:
    # ==========================================
    # Public JSON APIs for Flutter App (Chapter 7)
    # ==========================================
    @app.get("/api/yk55/charters")
    async def api_yk55_charters_list(db: AsyncSession = Depends(get_db)):
        return await get_charter_docs_list(db)

    @app.get("/api/yk55/charters/{doc_no:int}")
    async def api_yk55_charter_detail(
        doc_no: int,
        version_no: int | None = Query(None),
        db: AsyncSession = Depends(get_db),
    ):
        return await get_charter_doc_detail(
            doc_no,
            db,
            version_no=version_no,
            include_drafts=False,
        )

    @app.get("/api/yk55/charters/{doc_no:int}/versions/{version_no:int}")
    async def api_yk55_charter_version_detail(
        doc_no: int,
        version_no: int,
        db: AsyncSession = Depends(get_db),
    ):
        return await get_charter_doc_detail(
            doc_no,
            db,
            version_no=version_no,
            include_drafts=False,
        )

    # ==========================================
    # Admin Web Pages (/yk55charter)
    # ==========================================
    @app.get("/yk55charter", response_class=HTMLResponse)
    async def yk55charter_list(
        request: Request,
        db: AsyncSession = Depends(get_db),
        user_no: int = Depends(get_current_user),
    ):
        docs = await get_charter_docs_list(db)
        return templates.TemplateResponse(
            "yk55/yk55_charter_list.html",
            {
                "request": request,
                "session": dict(request.session),
                "docs": docs,
                "categories": CHARTER_CATEGORIES,
            },
        )

    @app.post("/yk55charter/seed-defaults")
    async def yk55charter_seed_defaults(
        db: AsyncSession = Depends(get_db),
        user_no: int = Depends(require_admin),
    ):
        inserted = await ensure_default_charter_docs(db)
        return RedirectResponse(f"/yk55charter?seeded={inserted}", status_code=303)

    @app.post("/yk55charter/docs/add")
    async def yk55charter_doc_add(
        sortNo: int = Form(0),
        docCategory: str = Form("355-A지구 규정"),
        docTitle: str = Form(...),
        db: AsyncSession = Depends(get_db),
        user_no: int = Depends(require_admin),
    ):
        clean_title = _clean_text(docTitle, 255)
        if not clean_title:
            raise HTTPException(status_code=400, detail="문서 제목을 입력해 주세요.")
        clean_cat = _clean_text(docCategory, 50) or "355-A지구 규정"
        res = await db.execute(
            text("""
                INSERT INTO yk_charter_doc (sortNo, docCategory, docTitle, attrib)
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
        return RedirectResponse(f"/yk55charter/docs/{new_doc_no}?created=1", status_code=303)

    @app.post("/yk55charter/docs/{doc_no:int}/update")
    async def yk55charter_doc_update(
        doc_no: int,
        sortNo: int = Form(0),
        docCategory: str = Form("355-A지구 규정"),
        docTitle: str = Form(...),
        db: AsyncSession = Depends(get_db),
        user_no: int = Depends(require_admin),
    ):
        clean_title = _clean_text(docTitle, 255)
        if not clean_title:
            raise HTTPException(status_code=400, detail="문서 제목을 입력해 주세요.")
        await db.execute(
            text("""
                UPDATE yk_charter_doc
                SET sortNo = :sortNo,
                    docCategory = :docCategory,
                    docTitle = :docTitle,
                    modDate = NOW()
                WHERE docNo = :docNo AND attrib = :attrib
            """),
            {
                "docNo": doc_no,
                "sortNo": sortNo,
                "docCategory": _clean_text(docCategory, 50) or "355-A지구 규정",
                "docTitle": clean_title,
                "attrib": ACTIVE_ATTRIB,
            },
        )
        await db.commit()
        return RedirectResponse(f"/yk55charter/docs/{doc_no}?meta_saved=1", status_code=303)

    @app.post("/yk55charter/docs/{doc_no:int}/delete")
    async def yk55charter_doc_delete(
        doc_no: int,
        db: AsyncSession = Depends(get_db),
        user_no: int = Depends(require_admin),
    ):
        await db.execute(
            text("""
                UPDATE yk_charter_doc
                SET attrib = :deleted, modDate = NOW()
                WHERE docNo = :docNo
            """),
            {"deleted": DELETED_ATTRIB, "docNo": doc_no},
        )
        await db.commit()
        return RedirectResponse("/yk55charter?deleted=1", status_code=303)

    @app.get("/yk55charter/docs/{doc_no:int}", response_class=HTMLResponse)
    async def yk55charter_doc_detail_page(
        request: Request,
        doc_no: int,
        version_no: int | None = Query(None),
        db: AsyncSession = Depends(get_db),
        user_no: int = Depends(get_current_user),
    ):
        detail = await get_charter_doc_detail(
            doc_no,
            db,
            version_no=version_no,
            include_drafts=True,
        )
        versions_with_content_res = await db.execute(
            text("""
                SELECT versionNo, versionLabel, revisionDate, status, contentHtml
                FROM yk_charter_version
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
            "yk55/yk55_charter_detail.html",
            {
                "request": request,
                "session": dict(request.session),
                "doc": detail,
                "categories": CHARTER_CATEGORIES,
                "version_contents": version_contents,
            },
        )

    @app.post("/yk55charter/docs/{doc_no:int}/versions/save")
    async def yk55charter_version_save(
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
            saved_ver_no = await save_charter_version(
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
                f"/yk55charter/docs/{doc_no}?error={quote(str(exc.detail))}",
                status_code=303,
            )
        return RedirectResponse(
            f"/yk55charter/docs/{doc_no}?version_no={saved_ver_no}&saved=1",
            status_code=303,
        )

    @app.post("/yk55charter/docs/{doc_no:int}/versions/{version_no:int}/publish")
    async def yk55charter_version_publish(
        doc_no: int,
        version_no: int,
        db: AsyncSession = Depends(get_db),
        user_no: int = Depends(require_admin),
    ):
        await publish_charter_version(doc_no, version_no, db)
        return RedirectResponse(
            f"/yk55charter/docs/{doc_no}?version_no={version_no}&published=1",
            status_code=303,
        )

    @app.post("/yk55charter/docs/{doc_no:int}/versions/{version_no:int}/delete")
    async def yk55charter_version_delete(
        doc_no: int,
        version_no: int,
        db: AsyncSession = Depends(get_db),
        user_no: int = Depends(require_admin),
    ):
        doc_res = await db.execute(
            text("SELECT currentVersionNo FROM yk_charter_doc WHERE docNo = :docNo AND attrib = :attrib"),
            {"docNo": doc_no, "attrib": ACTIVE_ATTRIB},
        )
        doc_row = doc_res.fetchone()
        if doc_row is not None and doc_row[0] == version_no:
            return RedirectResponse(
                f"/yk55charter/docs/{doc_no}?error={quote('현재 게시중인 버전은 삭제할 수 없습니다.')}",
                status_code=303,
            )
        await db.execute(
            text("""
                UPDATE yk_charter_version
                SET attrib = :deleted, modDate = NOW()
                WHERE versionNo = :versionNo AND docNo = :docNo
            """),
            {"deleted": DELETED_ATTRIB, "versionNo": version_no, "docNo": doc_no},
        )
        await db.commit()
        return RedirectResponse(f"/yk55charter/docs/{doc_no}?deleted=1", status_code=303)
