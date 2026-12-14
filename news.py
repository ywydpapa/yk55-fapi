from __future__ import annotations

from datetime import date
import html
from html.parser import HTMLParser
from io import BytesIO
from pathlib import Path
import re
import secrets
from typing import Any
from urllib.parse import quote

from fastapi import Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from PIL import Image, UnidentifiedImageError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


ACTIVE_ATTRIB = "1000010000"
DELETED_ATTRIB = "XXXUPXXXUP"
VALID_NEWS_STATUSES = {"DRAFT", "PUBLISHED"}

NEWS_CATEGORIES: tuple[str, ...] = (
    "지구소식",
    "클럽소식",
    "봉사활동",
    "국제본부",
    "행사안내",
    "언론보도",
)

BASE_DIR = Path(__file__).resolve().parent
NEWS_IMAGE_DIR = BASE_DIR / "static" / "img" / "news"
NEWS_MAX_IMAGE_SIZE = 10 * 1024 * 1024
NEWS_IMAGE_CHUNK_SIZE = 1024 * 1024


def _clean_text(value: Any, max_len: int = 255) -> str:
    if value is None:
        return ""
    s = str(value).strip()
    if s.lower() == "none":
        return ""
    return s[:max_len]


def _clean_optional_text(value: Any, max_len: int = 500) -> str | None:
    cleaned = _clean_text(value, max_len)
    return cleaned or None


def _is_safe_http_or_relative_url(url: str, *, allow_mailto_tel: bool = False) -> bool:
    s = (url or "").strip()
    if not s or any(ch.isspace() for ch in s):
        return False
    lower = s.lower()
    if lower.startswith(("https://", "http://")):
        return True
    if allow_mailto_tel and lower.startswith(("mailto:", "tel:")):
        return True
    if s.startswith("/") and not s.startswith("//"):
        return True
    return False


def _clean_external_url(value: Any) -> str | None:
    raw = _clean_text(value, 500)
    if not raw:
        return None
    if raw.lower().startswith(("https://", "http://")):
        return raw
    return None


def _clean_thumbnail_url(value: Any) -> str | None:
    raw = _clean_text(value, 500)
    if not raw:
        return None
    if _is_safe_http_or_relative_url(raw):
        return raw
    return None


def _normalize_published_date(value: Any) -> str:
    raw = _clean_text(value, 20)
    if raw and re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
        return raw
    return date.today().isoformat()


def _format_dt(dt_val: Any) -> str:
    if dt_val is None:
        return ""
    if hasattr(dt_val, "strftime"):
        return dt_val.strftime("%Y-%m-%d %H:%M")
    return str(dt_val)


def _sanitize_inline_style(style: str) -> str:
    allowed_props = {
        "text-align",
        "margin-left",
        "padding-left",
        "font-weight",
        "max-width",
        "color",
        "background-color",
    }
    cleaned: list[str] = []
    for item in style.split(";"):
        if ":" not in item:
            continue
        prop, val = item.split(":", 1)
        p = prop.strip().lower()
        v = val.strip()
        if p in allowed_props and re.fullmatch(r"[a-zA-Z0-9\s#%(),.-]+", v):
            cleaned.append(f"{p}: {v}")
    return "; ".join(cleaned)


class _NewsHtmlSanitizer(HTMLParser):
    ALLOWED_TAGS = {
        "div", "p", "br", "hr",
        "h1", "h2", "h3", "h4", "h5", "h6",
        "strong", "b", "em", "i", "u", "s", "span",
        "ul", "ol", "li", "blockquote",
        "table", "thead", "tbody", "tfoot", "tr", "th", "td",
        "figure", "figcaption", "img", "a",
    }
    VOID_TAGS = {"br", "hr", "img"}
    SKIP_CONTENT_TAGS = {"script", "style", "iframe", "object", "embed", "noscript"}
    ALLOWED_ATTRS = {"class", "colspan", "rowspan", "align", "alt", "width", "height"}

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
                if _is_safe_http_or_relative_url(v):
                    clean_attrs.append(f'src="{html.escape(v.strip(), quote=True)}"')
            elif key == "href" and t == "a" and v:
                if _is_safe_http_or_relative_url(v, allow_mailto_tel=True):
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


def sanitize_news_html(raw_html: str) -> str:
    if not raw_html:
        return ""
    parser = _NewsHtmlSanitizer()
    parser.feed(raw_html)
    parser.close()
    return "".join(parser.parts).strip()


def extract_first_image_src(content_html: str) -> str | None:
    if not content_html:
        return None
    m = re.search(r'<img[^>]+src="([^"]+)"', content_html, flags=re.IGNORECASE)
    if not m:
        return None
    candidate = html.unescape(m.group(1)).strip()
    return candidate if _is_safe_http_or_relative_url(candidate) else None


def extract_plain_summary(content_html: str, max_len: int = 160) -> str:
    if not content_html:
        return ""
    plain = re.sub(r"<[^>]+>", " ", content_html)
    plain = html.unescape(plain).replace("\xa0", " ")
    plain = re.sub(r"\s+", " ", plain).strip()
    if len(plain) <= max_len:
        return plain
    return plain[: max_len - 1].rstrip() + "…"


def _has_visible_content(content_html: str) -> bool:
    if not content_html:
        return False
    if extract_plain_summary(content_html, max_len=10):
        return True
    return "<img " in content_html.lower()


async def _read_image_upload(upload: UploadFile, max_size: int = NEWS_MAX_IMAGE_SIZE) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await upload.read(NEWS_IMAGE_CHUNK_SIZE)
        if not chunk:
            break
        total += len(chunk)
        if total > max_size:
            raise HTTPException(status_code=413, detail="이미지 크기는 최대 10MB까지 업로드할 수 있습니다.")
        chunks.append(chunk)
    return b"".join(chunks)


async def _save_uploaded_news_image(upload: UploadFile, *, max_dim: int = 2400) -> str:
    data = await _read_image_upload(upload)
    if not data:
        raise HTTPException(status_code=400, detail="비어 있는 이미지 파일입니다.")
    try:
        with Image.open(BytesIO(data)) as uploaded_image:
            if uploaded_image.format not in {"PNG", "JPEG", "GIF", "WEBP"}:
                raise HTTPException(status_code=400, detail="PNG, JPG, GIF, WEBP 이미지만 업로드할 수 있습니다.")
            if uploaded_image.width * uploaded_image.height > 12_000_000:
                raise HTTPException(status_code=400, detail="이미지 해상도가 너무 큽니다.")
            uploaded_image.verify()
        with Image.open(BytesIO(data)) as uploaded_image:
            image_data = uploaded_image.convert("RGBA")
            image_data.thumbnail((max_dim, max_dim))
            normalized_image = BytesIO()
            image_data.save(normalized_image, format="PNG", optimize=True)
    except HTTPException:
        raise
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError, SyntaxError) as exc:
        raise HTTPException(status_code=400, detail="유효한 이미지 파일이 아닙니다.") from exc

    NEWS_IMAGE_DIR.mkdir(parents=True, exist_ok=True)
    stored_name = f"{secrets.token_hex(16)}.png"
    (NEWS_IMAGE_DIR / stored_name).write_bytes(normalized_image.getvalue())
    return f"/api/news/media/{stored_name}"


def _serialize_news_row(row_mapping: Any, *, include_content: bool = False) -> dict[str, Any]:
    d = dict(row_mapping)
    content_html = sanitize_news_html(d.get("contentHtml") or "") if include_content else None
    summary = _clean_optional_text(d.get("summary"), 500)
    if not summary and content_html:
        summary = extract_plain_summary(content_html) or None

    item: dict[str, Any] = {
        "newsNo": int(d["newsNo"]),
        "category": _clean_text(d.get("category"), 50) or "지구소식",
        "title": _clean_text(d.get("title"), 255),
        "summary": summary,
        "thumbnailUrl": _clean_thumbnail_url(d.get("thumbnailUrl")),
        "sourceName": _clean_optional_text(d.get("sourceName"), 120),
        "sourceUrl": _clean_external_url(d.get("sourceUrl")),
        "publishedDate": _clean_text(d.get("publishedDate"), 20),
        "isPinned": bool(int(d.get("isPinned") or 0)),
        "status": _clean_text(d.get("status"), 20) or "PUBLISHED",
        "viewCount": int(d.get("viewCount") or 0),
        "authorName": _clean_optional_text(d.get("authorName"), 100),
        "regDate": _format_dt(d.get("regDate")),
        "modDate": _format_dt(d.get("modDate")),
    }
    if include_content:
        item["contentHtml"] = content_html or ""
    return item


async def get_news_list(
    db: AsyncSession,
    *,
    category: str | None = None,
    query_text: str | None = None,
    include_drafts: bool = False,
) -> list[dict[str, Any]]:
    status_clause = "" if include_drafts else "AND n.status = 'PUBLISHED'"
    params: dict[str, Any] = {"attrib": ACTIVE_ATTRIB}
    filters: list[str] = []

    clean_cat = _clean_text(category, 50)
    if clean_cat and clean_cat != "전체":
        filters.append("AND n.category = :category")
        params["category"] = clean_cat

    clean_q = _clean_text(query_text, 100)
    if clean_q:
        filters.append("AND (n.title LIKE :q OR COALESCE(n.summary, '') LIKE :q OR COALESCE(n.sourceName, '') LIKE :q)")
        params["q"] = f"%{clean_q}%"

    filter_sql = "\n              ".join(filters)
    res = await db.execute(
        text(f"""
            SELECT n.newsNo,
                   n.category,
                   n.title,
                   n.summary,
                   n.thumbnailUrl,
                   n.sourceName,
                   n.sourceUrl,
                   n.publishedDate,
                   n.isPinned,
                   n.status,
                   n.viewCount,
                   COALESCE(u.userName, '') AS authorName,
                   n.regDate,
                   n.modDate
            FROM yk_news n
            LEFT JOIN yk_user u ON n.createdBy = u.userNo
            WHERE n.attrib = :attrib
              {status_clause}
              {filter_sql}
            ORDER BY n.isPinned DESC, n.publishedDate DESC, n.newsNo DESC
        """),
        params,
    )
    return [_serialize_news_row(row) for row in res.mappings().all()]


async def get_news_detail(
    news_no: int,
    db: AsyncSession,
    *,
    include_drafts: bool = False,
    increment_view: bool = False,
) -> dict[str, Any]:
    status_clause = "" if include_drafts else "AND n.status = 'PUBLISHED'"
    res = await db.execute(
        text(f"""
            SELECT n.newsNo,
                   n.category,
                   n.title,
                   n.summary,
                   n.contentHtml,
                   n.thumbnailUrl,
                   n.sourceName,
                   n.sourceUrl,
                   n.publishedDate,
                   n.isPinned,
                   n.status,
                   n.viewCount,
                   COALESCE(u.userName, '') AS authorName,
                   n.regDate,
                   n.modDate
            FROM yk_news n
            LEFT JOIN yk_user u ON n.createdBy = u.userNo
            WHERE n.newsNo = :newsNo
              AND n.attrib = :attrib
              {status_clause}
            LIMIT 1
        """),
        {"newsNo": news_no, "attrib": ACTIVE_ATTRIB},
    )
    row = res.mappings().first()
    if row is None:
        raise HTTPException(status_code=404, detail="뉴스를 찾을 수 없습니다.")

    item = _serialize_news_row(row, include_content=True)
    if increment_view and item["status"] == "PUBLISHED":
        await db.execute(
            text("UPDATE yk_news SET viewCount = viewCount + 1 WHERE newsNo = :newsNo AND attrib = :attrib"),
            {"newsNo": news_no, "attrib": ACTIVE_ATTRIB},
        )
        await db.commit()
        item["viewCount"] = int(item["viewCount"]) + 1
    return item


async def create_news_item(
    *,
    category: str,
    title: str,
    summary: str | None,
    content_html: str,
    thumbnail_url: str | None,
    source_name: str | None,
    source_url: str | None,
    published_date: str | None,
    is_pinned: bool,
    status: str,
    user_no: int | None,
    db: AsyncSession,
) -> int:
    clean_title = _clean_text(title, 255)
    if not clean_title:
        raise HTTPException(status_code=400, detail="뉴스 제목을 입력해 주세요.")

    clean_html = sanitize_news_html(content_html)
    if not _has_visible_content(clean_html):
        raise HTTPException(status_code=400, detail="뉴스 본문을 입력해 주세요.")

    clean_category = _clean_text(category, 50) or "지구소식"
    clean_status = status.strip().upper() if status else "PUBLISHED"
    if clean_status not in VALID_NEWS_STATUSES:
        clean_status = "PUBLISHED"

    clean_summary = _clean_optional_text(summary, 500) or (extract_plain_summary(clean_html) or None)
    clean_thumb = _clean_thumbnail_url(thumbnail_url) or extract_first_image_src(clean_html)

    res = await db.execute(
        text("""
            INSERT INTO yk_news (
                category, title, summary, contentHtml, thumbnailUrl,
                sourceName, sourceUrl, publishedDate, isPinned, status, createdBy, attrib
            )
            VALUES (
                :category, :title, :summary, :contentHtml, :thumbnailUrl,
                :sourceName, :sourceUrl, :publishedDate, :isPinned, :status, :createdBy, :attrib
            )
        """),
        {
            "category": clean_category,
            "title": clean_title,
            "summary": clean_summary,
            "contentHtml": clean_html,
            "thumbnailUrl": clean_thumb,
            "sourceName": _clean_optional_text(source_name, 120),
            "sourceUrl": _clean_external_url(source_url),
            "publishedDate": _normalize_published_date(published_date),
            "isPinned": 1 if is_pinned else 0,
            "status": clean_status,
            "createdBy": user_no,
            "attrib": ACTIVE_ATTRIB,
        },
    )
    new_id = int(res.lastrowid)
    await db.commit()
    return new_id


async def update_news_item(
    *,
    news_no: int,
    category: str,
    title: str,
    summary: str | None,
    content_html: str,
    thumbnail_url: str | None,
    source_name: str | None,
    source_url: str | None,
    published_date: str | None,
    is_pinned: bool,
    status: str,
    db: AsyncSession,
) -> None:
    existing = await db.execute(
        text("SELECT newsNo FROM yk_news WHERE newsNo = :newsNo AND attrib = :attrib"),
        {"newsNo": news_no, "attrib": ACTIVE_ATTRIB},
    )
    if existing.fetchone() is None:
        raise HTTPException(status_code=404, detail="수정할 뉴스를 찾을 수 없습니다.")

    clean_title = _clean_text(title, 255)
    if not clean_title:
        raise HTTPException(status_code=400, detail="뉴스 제목을 입력해 주세요.")

    clean_html = sanitize_news_html(content_html)
    if not _has_visible_content(clean_html):
        raise HTTPException(status_code=400, detail="뉴스 본문을 입력해 주세요.")

    clean_category = _clean_text(category, 50) or "지구소식"
    clean_status = status.strip().upper() if status else "PUBLISHED"
    if clean_status not in VALID_NEWS_STATUSES:
        clean_status = "PUBLISHED"

    clean_summary = _clean_optional_text(summary, 500) or (extract_plain_summary(clean_html) or None)
    clean_thumb = _clean_thumbnail_url(thumbnail_url) or extract_first_image_src(clean_html)

    await db.execute(
        text("""
            UPDATE yk_news
            SET category = :category,
                title = :title,
                summary = :summary,
                contentHtml = :contentHtml,
                thumbnailUrl = :thumbnailUrl,
                sourceName = :sourceName,
                sourceUrl = :sourceUrl,
                publishedDate = :publishedDate,
                isPinned = :isPinned,
                status = :status,
                modDate = NOW()
            WHERE newsNo = :newsNo AND attrib = :attrib
        """),
        {
            "newsNo": news_no,
            "category": clean_category,
            "title": clean_title,
            "summary": clean_summary,
            "contentHtml": clean_html,
            "thumbnailUrl": clean_thumb,
            "sourceName": _clean_optional_text(source_name, 120),
            "sourceUrl": _clean_external_url(source_url),
            "publishedDate": _normalize_published_date(published_date),
            "isPinned": 1 if is_pinned else 0,
            "status": clean_status,
            "attrib": ACTIVE_ATTRIB,
        },
    )
    await db.commit()


async def toggle_news_status(news_no: int, db: AsyncSession) -> str:
    res = await db.execute(
        text("SELECT status FROM yk_news WHERE newsNo = :newsNo AND attrib = :attrib"),
        {"newsNo": news_no, "attrib": ACTIVE_ATTRIB},
    )
    row = res.fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="뉴스를 찾을 수 없습니다.")
    next_status = "DRAFT" if str(row[0]) == "PUBLISHED" else "PUBLISHED"
    await db.execute(
        text("UPDATE yk_news SET status = :status, modDate = NOW() WHERE newsNo = :newsNo AND attrib = :attrib"),
        {"status": next_status, "newsNo": news_no, "attrib": ACTIVE_ATTRIB},
    )
    await db.commit()
    return next_status


async def delete_news_item(news_no: int, db: AsyncSession) -> None:
    await db.execute(
        text("UPDATE yk_news SET attrib = :deleted, modDate = NOW() WHERE newsNo = :newsNo"),
        {"deleted": DELETED_ATTRIB, "newsNo": news_no},
    )
    await db.commit()


def register_news_routes(app, templates, get_db, get_current_user, require_admin) -> None:
    # ==========================================
    # Public JSON APIs for Flutter App (Chapter 9)
    # ==========================================
    @app.get("/api/yk55/news")
    async def api_yk55_news_list(
        category: str | None = Query(None),
        q: str | None = Query(None),
        db: AsyncSession = Depends(get_db),
    ):
        return await get_news_list(
            db,
            category=category,
            query_text=q,
            include_drafts=False,
        )

    @app.get("/api/yk55/news/{news_no:int}")
    async def api_yk55_news_detail(
        news_no: int,
        db: AsyncSession = Depends(get_db),
    ):
        return await get_news_detail(
            news_no,
            db,
            include_drafts=False,
            increment_view=True,
        )

    @app.get("/api/news/media/{filename}")
    async def api_news_media_get(filename: str):
        if not re.fullmatch(r"[a-f0-9]{32}\.png", filename):
            raise HTTPException(status_code=404, detail="이미지를 찾을 수 없습니다.")
        image_path = NEWS_IMAGE_DIR / filename
        if not image_path.is_file():
            raise HTTPException(status_code=404, detail="이미지를 찾을 수 없습니다.")
        return FileResponse(image_path, media_type="image/png")

    if templates is None or get_current_user is None:
        return

    # ==========================================
    # Admin Web Pages (/yk55news)
    # ==========================================
    @app.get("/yk55news", response_class=HTMLResponse)
    async def yk55news_list(
        request: Request,
        category: str | None = Query(None),
        q: str | None = Query(None),
        db: AsyncSession = Depends(get_db),
        user_no: int = Depends(get_current_user),
    ):
        is_admin = request.session.get("user_Role") == "ADMIN"
        items = await get_news_list(
            db,
            category=category,
            query_text=q,
            include_drafts=is_admin,
        )
        return templates.TemplateResponse(
            "yk55/yk55_news_list.html",
            {
                "request": request,
                "session": dict(request.session),
                "news_items": items,
                "categories": NEWS_CATEGORIES,
                "selected_category": _clean_text(category, 50) or "전체",
                "search_query": _clean_text(q, 100),
            },
        )

    @app.get("/yk55news/new", response_class=HTMLResponse)
    async def yk55news_new_page(
        request: Request,
        user_no: int = Depends(require_admin),
    ):
        return templates.TemplateResponse(
            "yk55/yk55_news_form.html",
            {
                "request": request,
                "session": dict(request.session),
                "edit_mode": False,
                "categories": NEWS_CATEGORIES,
                "news": {
                    "category": NEWS_CATEGORIES[0],
                    "title": "",
                    "summary": "",
                    "contentHtml": "",
                    "thumbnailUrl": "",
                    "sourceName": "",
                    "sourceUrl": "",
                    "publishedDate": date.today().isoformat(),
                    "isPinned": False,
                    "status": "PUBLISHED",
                },
                "form_action": "/yk55news/new",
            },
        )

    @app.post("/yk55news/images", response_class=JSONResponse)
    async def yk55news_image_upload(
        image: UploadFile = File(...),
        user_no: int = Depends(require_admin),
    ):
        url = await _save_uploaded_news_image(image, max_dim=2400)
        return {"url": url}

    @app.post("/yk55news/new")
    async def yk55news_create(
        category: str = Form("지구소식"),
        title: str = Form(...),
        summary: str | None = Form(None),
        contentHtml: str = Form(""),
        thumbnailUrl: str | None = Form(None),
        thumbnailFile: UploadFile | None = File(None),
        sourceName: str | None = Form(None),
        sourceUrl: str | None = Form(None),
        publishedDate: str | None = Form(None),
        isPinned: str | None = Form(None),
        status: str = Form("PUBLISHED"),
        db: AsyncSession = Depends(get_db),
        user_no: int = Depends(require_admin),
    ):
        try:
            resolved_thumb = thumbnailUrl
            if thumbnailFile is not None and (thumbnailFile.filename or "").strip():
                resolved_thumb = await _save_uploaded_news_image(thumbnailFile, max_dim=1600)

            new_id = await create_news_item(
                category=category,
                title=title,
                summary=summary,
                content_html=contentHtml,
                thumbnail_url=resolved_thumb,
                source_name=sourceName,
                source_url=sourceUrl,
                published_date=publishedDate,
                is_pinned=(isPinned == "1"),
                status=status,
                user_no=user_no,
                db=db,
            )
        except HTTPException as exc:
            return RedirectResponse(
                f"/yk55news/new?error={quote(str(exc.detail))}",
                status_code=303,
            )
        return RedirectResponse(f"/yk55news/{new_id}?saved=1", status_code=303)

    @app.get("/yk55news/{news_no:int}", response_class=HTMLResponse)
    async def yk55news_detail_page(
        request: Request,
        news_no: int,
        db: AsyncSession = Depends(get_db),
        user_no: int = Depends(get_current_user),
    ):
        is_admin = request.session.get("user_Role") == "ADMIN"
        item = await get_news_detail(
            news_no,
            db,
            include_drafts=is_admin,
            increment_view=False,
        )
        return templates.TemplateResponse(
            "yk55/yk55_news_detail.html",
            {
                "request": request,
                "session": dict(request.session),
                "news": item,
            },
        )

    @app.get("/yk55news/{news_no:int}/edit", response_class=HTMLResponse)
    async def yk55news_edit_page(
        request: Request,
        news_no: int,
        db: AsyncSession = Depends(get_db),
        user_no: int = Depends(require_admin),
    ):
        item = await get_news_detail(
            news_no,
            db,
            include_drafts=True,
            increment_view=False,
        )
        return templates.TemplateResponse(
            "yk55/yk55_news_form.html",
            {
                "request": request,
                "session": dict(request.session),
                "edit_mode": True,
                "categories": NEWS_CATEGORIES,
                "news": item,
                "form_action": f"/yk55news/{news_no}/edit",
            },
        )

    @app.post("/yk55news/{news_no:int}/edit")
    async def yk55news_edit_submit(
        news_no: int,
        category: str = Form("지구소식"),
        title: str = Form(...),
        summary: str | None = Form(None),
        contentHtml: str = Form(""),
        thumbnailUrl: str | None = Form(None),
        removeThumbnail: str | None = Form(None),
        thumbnailFile: UploadFile | None = File(None),
        sourceName: str | None = Form(None),
        sourceUrl: str | None = Form(None),
        publishedDate: str | None = Form(None),
        isPinned: str | None = Form(None),
        status: str = Form("PUBLISHED"),
        db: AsyncSession = Depends(get_db),
        user_no: int = Depends(require_admin),
    ):
        try:
            resolved_thumb = None if removeThumbnail == "1" else thumbnailUrl
            if thumbnailFile is not None and (thumbnailFile.filename or "").strip():
                resolved_thumb = await _save_uploaded_news_image(thumbnailFile, max_dim=1600)

            await update_news_item(
                news_no=news_no,
                category=category,
                title=title,
                summary=summary,
                content_html=contentHtml,
                thumbnail_url=resolved_thumb,
                source_name=sourceName,
                source_url=sourceUrl,
                published_date=publishedDate,
                is_pinned=(isPinned == "1"),
                status=status,
                db=db,
            )
        except HTTPException as exc:
            if exc.status_code == 404:
                raise
            return RedirectResponse(
                f"/yk55news/{news_no}/edit?error={quote(str(exc.detail))}",
                status_code=303,
            )
        return RedirectResponse(f"/yk55news/{news_no}?saved=1", status_code=303)

    @app.post("/yk55news/{news_no:int}/toggle-status")
    async def yk55news_toggle_status(
        news_no: int,
        db: AsyncSession = Depends(get_db),
        user_no: int = Depends(require_admin),
    ):
        await toggle_news_status(news_no, db)
        return RedirectResponse("/yk55news?toggled=1", status_code=303)

    @app.post("/yk55news/{news_no:int}/delete")
    async def yk55news_delete(
        news_no: int,
        db: AsyncSession = Depends(get_db),
        user_no: int = Depends(require_admin),
    ):
        await delete_news_item(news_no, db)
        return RedirectResponse("/yk55news?deleted=1", status_code=303)
