from __future__ import annotations

from io import BytesIO
from pathlib import Path
import re
import secrets
from typing import Any
from urllib.parse import quote
from zipfile import BadZipFile

from fastapi import Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, StreamingResponse
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils.exceptions import InvalidFileException
from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


ACTIVE_ATTRIB = "1000010000"
DELETED_ATTRIB = "XXXUPXXXUP"
MAX_IMPORT_ROWS = 5000
MAX_PHOTO_SIZE = 15 * 1024 * 1024
MAX_PHOTOS_PER_CONVENTION = 30
CONVENTION_MEDIA_DIR = Path(__file__).resolve().parent / "uploads" / "conventions"

HONOR_DONOR_TYPES: dict[str, dict[str, Any]] = {
    "LIFE": {
        "label": "평생회원 명단",
        "shortLabel": "평생회원",
        "currency": "KRW",
        "hasAmount": False,
    },
    "MJF": {
        "label": "멜빈존스펠로우 명단",
        "shortLabel": "멜빈존스펠로우(MJF)",
        "currency": "USD",
        "hasAmount": True,
    },
    "HALL": {
        "label": "회관운영기금 기탁자 명단",
        "shortLabel": "회관운영기금",
        "currency": "KRW",
        "hasAmount": True,
    },
    "SCHOLAR": {
        "label": "장학기금 기탁자 명단",
        "shortLabel": "장학기금",
        "currency": "KRW",
        "hasAmount": True,
    },
    "WORLD": {
        "label": "세계대회기금 기탁자 명단",
        "shortLabel": "세계대회기금",
        "currency": "KRW",
        "hasAmount": True,
    },
}

CONVENTION_TYPES: dict[str, dict[str, Any]] = {
    "INTL": {
        "label": "국제대회 참석자 명단 및 스케치",
        "shortLabel": "국제대회",
    },
    "OSEAL": {
        "label": "동양 및 동남아 라이온스대회 참가자 명단 및 스케치",
        "shortLabel": "동양·동남아 대회",
    },
}


class HonorImportError(ValueError):
    pass


def _parse_int_amount(value: Any) -> int:
    if value is None:
        return 0
    if isinstance(value, bool):
        raise HonorImportError("금액은 0 이상의 숫자여야 합니다.")
    if isinstance(value, (int, float)):
        amount = int(round(value))
    else:
        cleaned = (
            str(value)
            .strip()
            .replace(",", "")
            .replace("$", "")
            .replace("원", "")
            .replace("USD", "")
            .replace("KRW", "")
            .strip()
        )
        if not cleaned:
            return 0
        try:
            amount = int(round(float(cleaned)))
        except ValueError as exc:
            raise HonorImportError(f"올바른 금액 형식이 아닙니다: {value}") from exc
    if amount < 0:
        raise HonorImportError("금액은 0 이상이어야 합니다.")
    return amount


def _clean_text(value: Any, max_len: int = 200) -> str:
    if value is None:
        return ""
    return str(value).strip()[:max_len]


def build_donor_template_bytes(donor_type: str) -> bytes:
    meta = HONOR_DONOR_TYPES[donor_type]
    workbook = Workbook()
    ws = workbook.active
    ws.title = "명단"

    if meta["hasAmount"]:
        amount_header = "기부금액($)" if meta["currency"] == "USD" else "기부금액(원)"
        headers = ["클럽명", "회원명", amount_header, "비고"]
        widths = (26, 20, 18, 36)
    else:
        headers = ["클럽명", "회원명", "비고"]
        widths = (26, 20, 36)

    ws.append(headers)
    ws.freeze_panes = "A2"
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1E3E62")
    for col, width in zip("ABCD", widths):
        ws.column_dimensions[col].width = width

    guide = workbook.create_sheet("안내")
    guide.append(["항목", "작성 안내"])
    guide.append(["구분", meta["label"]])
    guide.append(["클럽명", "소속 클럽명을 입력합니다. (예: 부산클럽)"])
    guide.append(["회원명", "필수. 회원 성명을 입력합니다."])
    if meta["hasAmount"]:
        unit = "달러($, 숫자만)" if meta["currency"] == "USD" else "원(숫자만)"
        guide.append(["기부금액", f"개인별 기부금액을 {unit} 형식으로 입력합니다."])
    guide.append(["비고", "선택. PMJF, 기탁구좌, 비고 등을 입력합니다."])
    guide.column_dimensions["A"].width = 18
    guide.column_dimensions["B"].width = 64

    output = BytesIO()
    workbook.save(output)
    workbook.close()
    return output.getvalue()


def parse_donor_workbook(contents: bytes, donor_type: str) -> list[dict[str, Any]]:
    meta = HONOR_DONOR_TYPES[donor_type]
    try:
        workbook = load_workbook(BytesIO(contents), read_only=True, data_only=True)
    except (BadZipFile, InvalidFileException, OSError, ValueError) as exc:
        raise HonorImportError("올바른 .xlsx 엑셀 파일을 업로드해 주세요.") from exc

    try:
        ws = workbook.active
        header_cells = next(ws.iter_rows(min_row=1, max_row=1, values_only=True), ())
        headers = [str(v).strip() if v is not None else "" for v in header_cells]

        def find_col(candidates: tuple[str, ...]) -> int | None:
            for idx, h in enumerate(headers):
                normalized = h.replace(" ", "")
                for c in candidates:
                    if normalized == c or normalized.startswith(c):
                        return idx
            return None

        club_idx = find_col(("클럽명", "소속클럽", "클럽"))
        member_idx = find_col(("회원명", "성명", "이름"))
        amount_idx = find_col(("기부금액", "기탁금액", "금액"))
        memo_idx = find_col(("비고", "메모", "구좌"))

        if member_idx is None:
            raise HonorImportError("필수 열이 없습니다: 회원명")

        rows: list[dict[str, Any]] = []
        for row_num, values in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
            if not any(v is not None and str(v).strip() for v in values):
                continue
            if len(rows) >= MAX_IMPORT_ROWS:
                raise HonorImportError(f"한 번에 최대 {MAX_IMPORT_ROWS}행까지 업로드할 수 있습니다.")

            def val_at(index: int | None) -> Any:
                if index is None or index >= len(values):
                    return None
                return values[index]

            member_name = _clean_text(val_at(member_idx), 100)
            if not member_name:
                raise HonorImportError(f"{row_num}행: 회원명이 비어 있습니다.")

            club_name = _clean_text(val_at(club_idx), 100) or "미지정"
            amount = _parse_int_amount(val_at(amount_idx)) if meta["hasAmount"] else 0
            memo = _clean_text(val_at(memo_idx), 500) or None

            rows.append({
                "clubName": club_name,
                "memberName": member_name,
                "amount": amount,
                "currency": meta["currency"],
                "memo": memo,
            })

        if not rows:
            raise HonorImportError("업로드할 명단 행이 없습니다.")
        return rows
    finally:
        workbook.close()


def build_convention_member_template_bytes() -> bytes:
    workbook = Workbook()
    ws = workbook.active
    ws.title = "참가자명단"
    ws.append(["클럽명", "회원명", "직책/비고"])
    ws.freeze_panes = "A2"
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1E3E62")
    for col, width in zip("ABC", (26, 20, 32)):
        ws.column_dimensions[col].width = width
    output = BytesIO()
    workbook.save(output)
    workbook.close()
    return output.getvalue()


def parse_convention_member_workbook(contents: bytes) -> list[dict[str, Any]]:
    try:
        workbook = load_workbook(BytesIO(contents), read_only=True, data_only=True)
    except (BadZipFile, InvalidFileException, OSError, ValueError) as exc:
        raise HonorImportError("올바른 .xlsx 엑셀 파일을 업로드해 주세요.") from exc

    try:
        ws = workbook.active
        header_cells = next(ws.iter_rows(min_row=1, max_row=1, values_only=True), ())
        headers = [str(v).strip() if v is not None else "" for v in header_cells]

        def find_col(candidates: tuple[str, ...]) -> int | None:
            for idx, h in enumerate(headers):
                normalized = h.replace(" ", "")
                for c in candidates:
                    if normalized == c or normalized.startswith(c):
                        return idx
            return None

        club_idx = find_col(("클럽명", "소속클럽", "클럽"))
        member_idx = find_col(("회원명", "성명", "이름", "참가자"))
        role_idx = find_col(("직책", "비고", "메모"))

        if member_idx is None:
            raise HonorImportError("필수 열이 없습니다: 회원명")

        rows: list[dict[str, Any]] = []
        for row_num, values in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
            if not any(v is not None and str(v).strip() for v in values):
                continue
            if len(rows) >= MAX_IMPORT_ROWS:
                raise HonorImportError(f"한 번에 최대 {MAX_IMPORT_ROWS}행까지 업로드할 수 있습니다.")

            def val_at(index: int | None) -> Any:
                if index is None or index >= len(values):
                    return None
                return values[index]

            member_name = _clean_text(val_at(member_idx), 100)
            if not member_name:
                raise HonorImportError(f"{row_num}행: 회원명이 비어 있습니다.")

            club_name = _clean_text(val_at(club_idx), 100)
            role_title = _clean_text(val_at(role_idx), 100) or None

            rows.append({
                "clubName": club_name,
                "memberName": member_name,
                "roleTitle": role_title,
            })

        if not rows:
            raise HonorImportError("업로드할 참가자 행이 없습니다.")
        return rows
    finally:
        workbook.close()


def normalize_convention_photo(data: bytes) -> bytes:
    if len(data) > MAX_PHOTO_SIZE:
        raise HTTPException(status_code=400, detail="사진 파일은 15MB 이하만 업로드할 수 있습니다.")
    try:
        with Image.open(BytesIO(data)) as img:
            img.verify()
        with Image.open(BytesIO(data)) as img:
            img = ImageOps.exif_transpose(img)
            if img.mode in ("RGBA", "P", "LA"):
                bg = Image.new("RGB", img.size, (255, 255, 255))
                converted = img.convert("RGBA")
                bg.paste(converted, mask=converted.split()[-1])
                img = bg
            elif img.mode != "RGB":
                img = img.convert("RGB")
            img.thumbnail((1920, 1920))
            out = BytesIO()
            img.save(out, format="JPEG", quality=85, optimize=True)
            return out.getvalue()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError, SyntaxError) as exc:
        raise HTTPException(status_code=400, detail="유효한 이미지 파일이 아닙니다.") from exc


async def get_honor_donors_grouped(donor_type: str, db: AsyncSession) -> dict[str, Any]:
    dtype = donor_type.upper()
    if dtype not in HONOR_DONOR_TYPES:
        raise HTTPException(status_code=404, detail="지원하지 않는 명단 구분입니다.")
    meta = HONOR_DONOR_TYPES[dtype]

    query = text("""
        SELECT d.donorNo,
               d.donorType,
               d.clubNo,
               COALESCE(NULLIF(TRIM(d.clubName), ''), NULLIF(TRIM(c.clubName), ''), '미지정') AS clubName,
               d.memberNo,
               d.memberName,
               d.amount,
               d.currency,
               d.memo,
               d.sortNo,
               COALESCE(c.clubCno, 999999) AS clubOrder
        FROM yk_honor_donor d
        LEFT JOIN yk_club c
            ON (d.clubNo IS NOT NULL AND d.clubNo = c.clubNo)
            OR (d.clubNo IS NULL AND TRIM(d.clubName) = TRIM(c.clubName) AND c.attrib = :attrib AND c.clubNo > 0)
        WHERE d.attrib = :attrib
          AND d.donorType = :donorType
        ORDER BY clubOrder, clubName, d.sortNo, d.amount DESC, d.memberName
    """)
    result = await db.execute(query, {"attrib": ACTIVE_ATTRIB, "donorType": dtype})
    rows = [dict(r._mapping) for r in result.fetchall()]

    clubs_map: dict[str, dict[str, Any]] = {}
    total_amount = 0
    for row in rows:
        club_name = row["clubName"]
        amount = int(row.get("amount") or 0)
        total_amount += amount
        if club_name not in clubs_map:
            clubs_map[club_name] = {
                "clubName": club_name,
                "memberCount": 0,
                "totalAmount": 0,
                "members": [],
            }
        club_entry = clubs_map[club_name]
        club_entry["memberCount"] += 1
        club_entry["totalAmount"] += amount
        club_entry["members"].append({
            "donorNo": int(row["donorNo"]),
            "clubName": club_name,
            "memberName": row["memberName"],
            "amount": amount,
            "currency": row.get("currency") or meta["currency"],
            "memo": row.get("memo") or "",
            "sortNo": int(row.get("sortNo") or 0),
        })

    clubs_list = list(clubs_map.values())
    return {
        "donorType": dtype,
        "title": meta["label"],
        "currency": meta["currency"],
        "hasAmount": meta["hasAmount"],
        "totalMembers": len(rows),
        "totalClubs": len(clubs_list),
        "totalAmount": total_amount,
        "clubs": clubs_list,
    }


async def get_conventions_list(conv_type: str, db: AsyncSession) -> list[dict[str, Any]]:
    ctype = conv_type.upper()
    if ctype not in CONVENTION_TYPES:
        raise HTTPException(status_code=404, detail="지원하지 않는 대회 구분입니다.")

    query = text("""
        SELECT c.convNo,
               c.convType,
               c.roundNo,
               c.roundTitle,
               c.eventYear,
               c.location,
               c.sketchContent,
               COALESCE(m.memberCount, 0) AS memberCount,
               COALESCE(p.photoCount, 0) AS photoCount,
               fp.fileName AS thumbnailFile
        FROM yk_convention c
        LEFT JOIN (
            SELECT convNo, COUNT(*) AS memberCount
            FROM yk_convention_member
            WHERE attrib = :attrib
            GROUP BY convNo
        ) m ON c.convNo = m.convNo
        LEFT JOIN (
            SELECT convNo, COUNT(*) AS photoCount, MIN(photoNo) AS firstPhotoNo
            FROM yk_convention_photo
            WHERE attrib = :attrib
            GROUP BY convNo
        ) p ON c.convNo = p.convNo
        LEFT JOIN yk_convention_photo fp
            ON p.firstPhotoNo = fp.photoNo
        WHERE c.attrib = :attrib
          AND c.convType = :convType
        ORDER BY c.roundNo DESC, c.convNo DESC
    """)
    result = await db.execute(query, {"attrib": ACTIVE_ATTRIB, "convType": ctype})
    items = []
    for row in result.fetchall():
        d = dict(row._mapping)
        thumb = d.pop("thumbnailFile", None)
        d["thumbnailUrl"] = f"/api/yk55/convention-media/{thumb}" if thumb else None
        d["memberCount"] = int(d.get("memberCount") or 0)
        d["photoCount"] = int(d.get("photoCount") or 0)
        items.append(d)
    return items


async def get_convention_detail(conv_no: int, db: AsyncSession) -> dict[str, Any]:
    conv_res = await db.execute(
        text("""
            SELECT convNo, convType, roundNo, roundTitle, eventYear, location, sketchContent
            FROM yk_convention
            WHERE convNo = :convNo AND attrib = :attrib
        """),
        {"convNo": conv_no, "attrib": ACTIVE_ATTRIB},
    )
    conv_row = conv_res.fetchone()
    if conv_row is None:
        raise HTTPException(status_code=404, detail="대회 정보를 찾을 수 없습니다.")
    conv = dict(conv_row._mapping)

    members_res = await db.execute(
        text("""
            SELECT cmNo, convNo, clubNo, clubName, memberNo, memberName, roleTitle, sortNo
            FROM yk_convention_member
            WHERE convNo = :convNo AND attrib = :attrib
            ORDER BY sortNo, clubName, memberName
        """),
        {"convNo": conv_no, "attrib": ACTIVE_ATTRIB},
    )
    members = [dict(r._mapping) for r in members_res.fetchall()]

    photos_res = await db.execute(
        text("""
            SELECT photoNo, convNo, fileName, caption, sortNo
            FROM yk_convention_photo
            WHERE convNo = :convNo AND attrib = :attrib
            ORDER BY sortNo, photoNo
        """),
        {"convNo": conv_no, "attrib": ACTIVE_ATTRIB},
    )
    photos = []
    for r in photos_res.fetchall():
        p = dict(r._mapping)
        p["url"] = f"/api/yk55/convention-media/{p['fileName']}"
        photos.append(p)

    conv["members"] = members
    conv["photos"] = photos
    conv["memberCount"] = len(members)
    conv["photoCount"] = len(photos)
    return conv


def register_honor_routes(app, templates, get_db, get_current_user, require_admin) -> None:
    # ==========================================
    # Public JSON APIs for Flutter App (Chapter 5)
    # ==========================================
    @app.get("/api/yk55/honors/{donor_type}")
    async def api_yk55_honors(donor_type: str, db: AsyncSession = Depends(get_db)):
        return await get_honor_donors_grouped(donor_type, db)

    @app.get("/api/yk55/conventions/{conv_type}")
    async def api_yk55_conventions(conv_type: str, db: AsyncSession = Depends(get_db)):
        return await get_conventions_list(conv_type, db)

    @app.get("/api/yk55/conventions/detail/{conv_no:int}")
    async def api_yk55_convention_detail(conv_no: int, db: AsyncSession = Depends(get_db)):
        return await get_convention_detail(conv_no, db)

    @app.get("/api/yk55/convention-media/{filename}")
    async def api_yk55_convention_media(filename: str):
        if not re.fullmatch(r"[a-f0-9]{32}\.jpg", filename):
            raise HTTPException(status_code=404, detail="이미지를 찾을 수 없습니다.")
        image_path = CONVENTION_MEDIA_DIR / filename
        if not image_path.is_file():
            raise HTTPException(status_code=404, detail="이미지를 찾을 수 없습니다.")
        return FileResponse(image_path, media_type="image/jpeg")

    # ==========================================
    # Admin Web Pages (/yk55mjfhist)
    # ==========================================
    @app.get("/yk55mjfhist", response_class=HTMLResponse)
    async def yk55mjfhist_admin(
        request: Request,
        tab: str = Query("LIFE"),
        db: AsyncSession = Depends(get_db),
        user_no: int = Depends(get_current_user),
    ):
        active_tab = tab.upper()
        if active_tab not in HONOR_DONOR_TYPES and active_tab not in CONVENTION_TYPES:
            active_tab = "LIFE"

        donor_data = None
        conventions = None
        if active_tab in HONOR_DONOR_TYPES:
            donor_data = await get_honor_donors_grouped(active_tab, db)
        else:
            conventions = await get_conventions_list(active_tab, db)

        return templates.TemplateResponse(
            "yk55/yk55_mjfhist.html",
            {
                "request": request,
                "session": dict(request.session),
                "active_tab": active_tab,
                "donor_types": HONOR_DONOR_TYPES,
                "convention_types": CONVENTION_TYPES,
                "donor_data": donor_data,
                "conventions": conventions,
            },
        )

    @app.get("/yk55mjfhist/donors/{donor_type}/template")
    async def yk55mjfhist_donor_template(
        donor_type: str,
        user_no: int = Depends(require_admin),
    ):
        dtype = donor_type.upper()
        if dtype not in HONOR_DONOR_TYPES:
            raise HTTPException(status_code=404, detail="지원하지 않는 명단 구분입니다.")
        content = build_donor_template_bytes(dtype)
        filename = quote(f"yk55_{dtype.lower()}_template.xlsx")
        return StreamingResponse(
            BytesIO(content),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"},
        )

    @app.post("/yk55mjfhist/donors/{donor_type}/add")
    async def yk55mjfhist_donor_add(
        donor_type: str,
        clubName: str = Form(""),
        memberName: str = Form(...),
        amount: str = Form("0"),
        memo: str = Form(""),
        db: AsyncSession = Depends(get_db),
        user_no: int = Depends(require_admin),
    ):
        dtype = donor_type.upper()
        if dtype not in HONOR_DONOR_TYPES:
            raise HTTPException(status_code=404, detail="지원하지 않는 명단 구분입니다.")
        meta = HONOR_DONOR_TYPES[dtype]
        clean_member = _clean_text(memberName, 100)
        if not clean_member:
            raise HTTPException(status_code=400, detail="회원명을 입력해 주세요.")
        clean_club = _clean_text(clubName, 100) or "미지정"
        clean_memo = _clean_text(memo, 500) or None
        parsed_amount = _parse_int_amount(amount) if meta["hasAmount"] else 0

        await db.execute(
            text("""
                INSERT INTO yk_honor_donor
                (donorType, clubName, memberName, amount, currency, memo, attrib)
                VALUES (:donorType, :clubName, :memberName, :amount, :currency, :memo, :attrib)
            """),
            {
                "donorType": dtype,
                "clubName": clean_club,
                "memberName": clean_member,
                "amount": parsed_amount,
                "currency": meta["currency"],
                "memo": clean_memo,
                "attrib": ACTIVE_ATTRIB,
            },
        )
        await db.commit()
        return RedirectResponse(f"/yk55mjfhist?tab={dtype}&saved=1", status_code=303)

    @app.post("/yk55mjfhist/donors/{donor_type}/import")
    async def yk55mjfhist_donor_import(
        donor_type: str,
        file: UploadFile = File(...),
        replace_existing: str = Form("0"),
        db: AsyncSession = Depends(get_db),
        user_no: int = Depends(require_admin),
    ):
        dtype = donor_type.upper()
        if dtype not in HONOR_DONOR_TYPES:
            raise HTTPException(status_code=404, detail="지원하지 않는 명단 구분입니다.")
        contents = await file.read()
        try:
            rows = parse_donor_workbook(contents, dtype)
        except HonorImportError as exc:
            return RedirectResponse(
                f"/yk55mjfhist?tab={dtype}&error={quote(str(exc))}",
                status_code=303,
            )

        async with db.begin():
            if replace_existing == "1":
                await db.execute(
                    text("""
                        UPDATE yk_honor_donor
                        SET attrib = :deleted, modDate = NOW()
                        WHERE donorType = :donorType AND attrib = :attrib
                    """),
                    {"deleted": DELETED_ATTRIB, "donorType": dtype, "attrib": ACTIVE_ATTRIB},
                )
            for idx, row in enumerate(rows, start=1):
                await db.execute(
                    text("""
                        INSERT INTO yk_honor_donor
                        (donorType, clubName, memberName, amount, currency, memo, sortNo, attrib)
                        VALUES (:donorType, :clubName, :memberName, :amount, :currency, :memo, :sortNo, :attrib)
                    """),
                    {
                        "donorType": dtype,
                        "clubName": row["clubName"],
                        "memberName": row["memberName"],
                        "amount": row["amount"],
                        "currency": row["currency"],
                        "memo": row["memo"],
                        "sortNo": idx,
                        "attrib": ACTIVE_ATTRIB,
                    },
                )
        return RedirectResponse(
            f"/yk55mjfhist?tab={dtype}&imported={len(rows)}",
            status_code=303,
        )

    @app.post("/yk55mjfhist/donors/{donor_no:int}/delete")
    async def yk55mjfhist_donor_delete(
        donor_no: int,
        tab: str = Form("LIFE"),
        db: AsyncSession = Depends(get_db),
        user_no: int = Depends(require_admin),
    ):
        await db.execute(
            text("""
                UPDATE yk_honor_donor
                SET attrib = :deleted, modDate = NOW()
                WHERE donorNo = :donorNo
            """),
            {"deleted": DELETED_ATTRIB, "donorNo": donor_no},
        )
        await db.commit()
        return RedirectResponse(f"/yk55mjfhist?tab={tab.upper()}&deleted=1", status_code=303)

    # ==========================================
    # Conventions Admin Routes
    # ==========================================
    @app.post("/yk55mjfhist/conventions/{conv_type}/add")
    async def yk55mjfhist_convention_add(
        conv_type: str,
        roundNo: int = Form(0),
        roundTitle: str = Form(...),
        eventYear: str = Form(""),
        location: str = Form(""),
        sketchContent: str = Form(""),
        db: AsyncSession = Depends(get_db),
        user_no: int = Depends(require_admin),
    ):
        ctype = conv_type.upper()
        if ctype not in CONVENTION_TYPES:
            raise HTTPException(status_code=404, detail="지원하지 않는 대회 구분입니다.")
        clean_title = _clean_text(roundTitle, 150)
        if not clean_title:
            raise HTTPException(status_code=400, detail="회차/대회명을 입력해 주세요.")

        await db.execute(
            text("""
                INSERT INTO yk_convention
                (convType, roundNo, roundTitle, eventYear, location, sketchContent, attrib)
                VALUES (:convType, :roundNo, :roundTitle, :eventYear, :location, :sketchContent, :attrib)
            """),
            {
                "convType": ctype,
                "roundNo": roundNo,
                "roundTitle": clean_title,
                "eventYear": _clean_text(eventYear, 50) or None,
                "location": _clean_text(location, 200) or None,
                "sketchContent": sketchContent.strip() or None,
                "attrib": ACTIVE_ATTRIB,
            },
        )
        await db.commit()
        return RedirectResponse(f"/yk55mjfhist?tab={ctype}&saved=1", status_code=303)

    @app.get("/yk55mjfhist/conventions/detail/{conv_no:int}", response_class=HTMLResponse)
    async def yk55mjfhist_convention_detail_page(
        request: Request,
        conv_no: int,
        db: AsyncSession = Depends(get_db),
        user_no: int = Depends(get_current_user),
    ):
        detail = await get_convention_detail(conv_no, db)
        conv_meta = CONVENTION_TYPES.get(detail["convType"], {"label": "대회 상세"})
        return templates.TemplateResponse(
            "yk55/yk55_convention_detail.html",
            {
                "request": request,
                "session": dict(request.session),
                "conv": detail,
                "conv_meta": conv_meta,
            },
        )

    @app.post("/yk55mjfhist/conventions/{conv_no:int}/update")
    async def yk55mjfhist_convention_update(
        conv_no: int,
        roundNo: int = Form(0),
        roundTitle: str = Form(...),
        eventYear: str = Form(""),
        location: str = Form(""),
        sketchContent: str = Form(""),
        db: AsyncSession = Depends(get_db),
        user_no: int = Depends(require_admin),
    ):
        await db.execute(
            text("""
                UPDATE yk_convention
                SET roundNo = :roundNo,
                    roundTitle = :roundTitle,
                    eventYear = :eventYear,
                    location = :location,
                    sketchContent = :sketchContent,
                    modDate = NOW()
                WHERE convNo = :convNo AND attrib = :attrib
            """),
            {
                "convNo": conv_no,
                "roundNo": roundNo,
                "roundTitle": _clean_text(roundTitle, 150),
                "eventYear": _clean_text(eventYear, 50) or None,
                "location": _clean_text(location, 200) or None,
                "sketchContent": sketchContent.strip() or None,
                "attrib": ACTIVE_ATTRIB,
            },
        )
        await db.commit()
        return RedirectResponse(f"/yk55mjfhist/conventions/detail/{conv_no}?saved=1", status_code=303)

    @app.post("/yk55mjfhist/conventions/{conv_no:int}/delete")
    async def yk55mjfhist_convention_delete(
        conv_no: int,
        convType: str = Form("INTL"),
        db: AsyncSession = Depends(get_db),
        user_no: int = Depends(require_admin),
    ):
        await db.execute(
            text("""
                UPDATE yk_convention
                SET attrib = :deleted, modDate = NOW()
                WHERE convNo = :convNo
            """),
            {"deleted": DELETED_ATTRIB, "convNo": conv_no},
        )
        await db.commit()
        return RedirectResponse(f"/yk55mjfhist?tab={convType.upper()}&deleted=1", status_code=303)

    @app.post("/yk55mjfhist/conventions/{conv_no:int}/photos/upload")
    async def yk55mjfhist_convention_photos_upload(
        conv_no: int,
        files: list[UploadFile] = File(...),
        caption: str = Form(""),
        db: AsyncSession = Depends(get_db),
        user_no: int = Depends(require_admin),
    ):
        cnt_res = await db.execute(
            text("SELECT COUNT(*) FROM yk_convention_photo WHERE convNo = :convNo AND attrib = :attrib"),
            {"convNo": conv_no, "attrib": ACTIVE_ATTRIB},
        )
        existing_count = int(cnt_res.fetchone()[0] or 0)
        if existing_count + len(files) > MAX_PHOTOS_PER_CONVENTION:
            return RedirectResponse(
                f"/yk55mjfhist/conventions/detail/{conv_no}?error={quote(f'사진은 회차당 최대 {MAX_PHOTOS_PER_CONVENTION}장까지 등록할 수 있습니다.')}",
                status_code=303,
            )

        CONVENTION_MEDIA_DIR.mkdir(parents=True, exist_ok=True)
        clean_caption = _clean_text(caption, 300) or None
        uploaded = 0
        for idx, file in enumerate(files, start=1):
            raw = await file.read()
            if not raw:
                continue
            normalized = normalize_convention_photo(raw)
            stored_name = f"{secrets.token_hex(16)}.jpg"
            (CONVENTION_MEDIA_DIR / stored_name).write_bytes(normalized)
            await db.execute(
                text("""
                    INSERT INTO yk_convention_photo
                    (convNo, fileName, caption, sortNo, attrib)
                    VALUES (:convNo, :fileName, :caption, :sortNo, :attrib)
                """),
                {
                    "convNo": conv_no,
                    "fileName": stored_name,
                    "caption": clean_caption,
                    "sortNo": existing_count + idx,
                    "attrib": ACTIVE_ATTRIB,
                },
            )
            uploaded += 1
        await db.commit()
        return RedirectResponse(
            f"/yk55mjfhist/conventions/detail/{conv_no}?photos_uploaded={uploaded}",
            status_code=303,
        )

    @app.post("/yk55mjfhist/conventions/photos/{photo_no:int}/delete")
    async def yk55mjfhist_convention_photo_delete(
        photo_no: int,
        convNo: int = Form(...),
        db: AsyncSession = Depends(get_db),
        user_no: int = Depends(require_admin),
    ):
        await db.execute(
            text("UPDATE yk_convention_photo SET attrib = :deleted WHERE photoNo = :photoNo"),
            {"deleted": DELETED_ATTRIB, "photoNo": photo_no},
        )
        await db.commit()
        return RedirectResponse(f"/yk55mjfhist/conventions/detail/{convNo}?deleted=1", status_code=303)

    @app.get("/yk55mjfhist/conventions/members/template")
    async def yk55mjfhist_convention_member_template(
        user_no: int = Depends(require_admin),
    ):
        content = build_convention_member_template_bytes()
        return StreamingResponse(
            BytesIO(content),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": "attachment; filename=yk55_convention_members_template.xlsx"},
        )

    @app.post("/yk55mjfhist/conventions/{conv_no:int}/members/add")
    async def yk55mjfhist_convention_member_add(
        conv_no: int,
        clubName: str = Form(""),
        memberName: str = Form(...),
        roleTitle: str = Form(""),
        db: AsyncSession = Depends(get_db),
        user_no: int = Depends(require_admin),
    ):
        clean_member = _clean_text(memberName, 100)
        if not clean_member:
            raise HTTPException(status_code=400, detail="회원명을 입력해 주세요.")
        await db.execute(
            text("""
                INSERT INTO yk_convention_member
                (convNo, clubName, memberName, roleTitle, attrib)
                VALUES (:convNo, :clubName, :memberName, :roleTitle, :attrib)
            """),
            {
                "convNo": conv_no,
                "clubName": _clean_text(clubName, 100),
                "memberName": clean_member,
                "roleTitle": _clean_text(roleTitle, 100) or None,
                "attrib": ACTIVE_ATTRIB,
            },
        )
        await db.commit()
        return RedirectResponse(f"/yk55mjfhist/conventions/detail/{conv_no}?saved=1", status_code=303)

    @app.post("/yk55mjfhist/conventions/{conv_no:int}/members/import")
    async def yk55mjfhist_convention_member_import(
        conv_no: int,
        file: UploadFile = File(...),
        replace_existing: str = Form("0"),
        db: AsyncSession = Depends(get_db),
        user_no: int = Depends(require_admin),
    ):
        contents = await file.read()
        try:
            rows = parse_convention_member_workbook(contents)
        except HonorImportError as exc:
            return RedirectResponse(
                f"/yk55mjfhist/conventions/detail/{conv_no}?error={quote(str(exc))}",
                status_code=303,
            )

        async with db.begin():
            if replace_existing == "1":
                await db.execute(
                    text("""
                        UPDATE yk_convention_member
                        SET attrib = :deleted, modDate = NOW()
                        WHERE convNo = :convNo AND attrib = :attrib
                    """),
                    {"deleted": DELETED_ATTRIB, "convNo": conv_no, "attrib": ACTIVE_ATTRIB},
                )
            for idx, row in enumerate(rows, start=1):
                await db.execute(
                    text("""
                        INSERT INTO yk_convention_member
                        (convNo, clubName, memberName, roleTitle, sortNo, attrib)
                        VALUES (:convNo, :clubName, :memberName, :roleTitle, :sortNo, :attrib)
                    """),
                    {
                        "convNo": conv_no,
                        "clubName": row["clubName"],
                        "memberName": row["memberName"],
                        "roleTitle": row["roleTitle"],
                        "sortNo": idx,
                        "attrib": ACTIVE_ATTRIB,
                    },
                )
        return RedirectResponse(
            f"/yk55mjfhist/conventions/detail/{conv_no}?imported={len(rows)}",
            status_code=303,
        )

    @app.post("/yk55mjfhist/conventions/members/{cm_no:int}/delete")
    async def yk55mjfhist_convention_member_delete(
        cm_no: int,
        convNo: int = Form(...),
        db: AsyncSession = Depends(get_db),
        user_no: int = Depends(require_admin),
    ):
        await db.execute(
            text("""
                UPDATE yk_convention_member
                SET attrib = :deleted, modDate = NOW()
                WHERE cmNo = :cmNo
            """),
            {"deleted": DELETED_ATTRIB, "cmNo": cm_no},
        )
        await db.commit()
        return RedirectResponse(f"/yk55mjfhist/conventions/detail/{convNo}?deleted=1", status_code=303)
