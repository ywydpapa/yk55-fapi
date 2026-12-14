from __future__ import annotations

import os
from datetime import date, datetime
from typing import Any
from urllib.parse import quote

from fastapi import Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession


ACTIVE_ATTRIB = "1000010000"
DELETED_ATTRIB = "XXXUPXXXUP"
CLUB_HISTORY_CATEGORIES: tuple[str, ...] = (
    "창립·초기",
    "주요이력",
    "봉사·기부",
    "수상·표창",
    "회관·시설",
    "기타",
)

EXECUTIVE_ROLE_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("chairmanNo", "chairmanName", "회장"),
    ("vice1stNo", "vice1stName", "1부회장"),
    ("vice2ndNo", "vice2ndName", "2부회장"),
    ("vice3rdNo", "vice3rdName", "3부회장"),
    ("secretaryNo", "secretaryName", "총무"),
    ("treasureNo", "treasureName", "재무"),
    ("lionsteamerNo", "lionsteamerName", "L.T"),
    ("tailtNo", "tailtName", "T.T"),
)

# 전직·명예 직책(다년 반복 표기되는 직책)은 클럽별 주요 지구임원 목록에서 제외한다.
EXCLUDED_PAST_DISTRICT_RANK_NOS: tuple[int, ...] = (12, 14, 18, 19, 25)
EXCLUDED_PAST_DISTRICT_RANK_TITLES: frozenset[str] = frozenset({
    "전지구총재",
    "전총재",
    "직전지구총재",
    "직전총재",
    "전총장",
    "전감사",
    "전국제회장",
})


def _iso_str(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M")
    if isinstance(value, date):
        return value.isoformat()
    s = str(value).strip()
    return s or None


def _clean_str(value: Any) -> str | None:
    if value is None:
        return None
    s = str(value).strip()
    return s or None


def _current_photo_period() -> int:
    raw = os.getenv("cperiod", "56")
    try:
        val = int(str(raw).strip())
        return val if val > 0 else 56
    except (TypeError, ValueError):
        return 56


async def get_club_summary(club_no: int, db: AsyncSession) -> dict[str, Any]:
    """Fetch basic club profile information."""
    query = text("""
        SELECT c.clubNo,
               c.clubCno,
               c.clubName,
               c.clubNameEng,
               c.clubNameCn,
               c.clubEstdate,
               c.clubAddr,
               c.clubTel,
               c.clubFax,
               c.clubEmail,
               c.clubSNS,
               c.clubSponser AS sponsorClubNo,
               sp.clubName AS sponsorClubName,
               (
                   SELECT COUNT(*)
                   FROM yk_members m
                   WHERE m.clubNo = c.clubNo
                     AND m.attrib = :attrib
                     AND m.memberStatus = 'ACTIV'
               ) AS memberCount
        FROM yk_club c
        LEFT JOIN yk_club sp ON c.clubSponser = sp.clubNo AND sp.attrib = :attrib
        WHERE c.clubNo = :clubNo
          AND c.attrib = :attrib
          AND c.clubNo > 0
        LIMIT 1
    """)
    row = (await db.execute(query, {"clubNo": club_no, "attrib": ACTIVE_ATTRIB})).mappings().first()
    if row is None:
        raise HTTPException(status_code=404, detail="클럽 정보를 찾을 수 없습니다.")

    return {
        "clubNo": int(row["clubNo"]),
        "clubCno": int(row["clubCno"] or 0),
        "clubName": _clean_str(row["clubName"]) or "",
        "clubNameEng": _clean_str(row["clubNameEng"]),
        "clubNameCn": _clean_str(row["clubNameCn"]),
        "clubEstdate": _iso_str(row["clubEstdate"]),
        "clubAddr": _clean_str(row["clubAddr"]),
        "clubTel": _clean_str(row["clubTel"]),
        "clubFax": _clean_str(row["clubFax"]),
        "clubEmail": _clean_str(row["clubEmail"]),
        "clubSNS": _clean_str(row["clubSNS"]),
        "sponsorClubNo": int(row["sponsorClubNo"]) if row["sponsorClubNo"] else None,
        "sponsorClubName": _clean_str(row["sponsorClubName"]),
        "memberCount": int(row["memberCount"] or 0),
    }


def _staff_row_to_officers(row: dict[str, Any], period_no: int) -> list[dict[str, Any]]:
    officers: list[dict[str, Any]] = []
    for id_col, name_col, role_label in EXECUTIVE_ROLE_FIELDS:
        member_no = row.get(id_col)
        member_name = _clean_str(row.get(name_col))
        if not member_no and not member_name:
            continue
        officers.append({
            "role": role_label,
            "memberNo": int(member_no) if member_no else None,
            "memberName": member_name or "",
            "photoUrl": f"/api/member_photo/{int(member_no)}/{period_no}" if member_no else None,
        })
    return officers


async def get_club_executive_55(club_no: int, db: AsyncSession) -> dict[str, Any] | None:
    """Return the 55th-anniversary (periodNo=55) club president and executive board,
    falling back to the latest recorded period <= 55 (or latest overall) if period 55 is absent.
    """
    query = text("""
        SELECT s.cstaffNo,
               s.periodNo,
               p.periodTitle,
               p.periodTitle2,
               s.slogan,
               s.chairmanNo, b1.memberName AS chairmanName,
               s.vice1stNo, b2.memberName AS vice1stName,
               s.vice2ndNo, b3.memberName AS vice2ndName,
               s.vice3rdNo, b4.memberName AS vice3rdName,
               s.secretaryNo, b5.memberName AS secretaryName,
               s.treasureNo, b6.memberName AS treasureName,
               s.lionsteamerNo, b7.memberName AS lionsteamerName,
               s.tailtNo, b8.memberName AS tailtName
        FROM yk_clubStaff s
        LEFT JOIN yk_period p ON s.periodNo = p.periodNo
        LEFT JOIN yk_members b1 ON s.chairmanNo = b1.memberNo
        LEFT JOIN yk_members b2 ON s.vice1stNo = b2.memberNo
        LEFT JOIN yk_members b3 ON s.vice2ndNo = b3.memberNo
        LEFT JOIN yk_members b4 ON s.vice3rdNo = b4.memberNo
        LEFT JOIN yk_members b5 ON s.secretaryNo = b5.memberNo
        LEFT JOIN yk_members b6 ON s.treasureNo = b6.memberNo
        LEFT JOIN yk_members b7 ON s.lionsteamerNo = b7.memberNo
        LEFT JOIN yk_members b8 ON s.tailtNo = b8.memberNo
        WHERE s.clubNo = :clubNo
          AND s.attrib = :attrib
        ORDER BY
            CASE WHEN s.periodNo = 55 THEN 0 WHEN s.periodNo < 55 THEN 1 ELSE 2 END,
            s.periodNo DESC
        LIMIT 1
    """)
    row = (await db.execute(query, {"clubNo": club_no, "attrib": ACTIVE_ATTRIB})).mappings().first()
    if row is None:
        return None

    row_dict = dict(row)
    period_no = int(row_dict["periodNo"])
    return {
        "periodNo": period_no,
        "periodTitle": _clean_str(row_dict.get("periodTitle2")) or _clean_str(row_dict.get("periodTitle")) or f"제{period_no}회기",
        "isExact55": period_no == 55,
        "slogan": _clean_str(row_dict.get("slogan")),
        "officers": _staff_row_to_officers(row_dict, period_no),
    }


async def get_club_members_list(club_no: int, db: AsyncSession) -> list[dict[str, Any]]:
    """Return active members for a club with their 55th-period role (if any)."""
    query = text("""
        SELECT m.memberNo,
               m.memberName,
               m.memberNameEng,
               m.memberNameCn,
               m.memberEntdate,
               m.memberStatus
        FROM yk_members m
        WHERE m.clubNo = :clubNo
          AND m.attrib = :attrib
          AND m.memberStatus = 'ACTIV'
        ORDER BY
            CASE WHEN m.memberEntdate IS NULL THEN 1 ELSE 0 END,
            m.memberEntdate ASC,
            m.memberName ASC
    """)
    rows = (await db.execute(query, {"clubNo": club_no, "attrib": ACTIVE_ATTRIB})).mappings().all()

    exec_55 = await get_club_executive_55(club_no, db)
    role_map: dict[int, list[str]] = {}
    if exec_55:
        for officer in exec_55["officers"]:
            mno = officer.get("memberNo")
            if mno:
                role_map.setdefault(mno, []).append(officer["role"])

    photo_period = _current_photo_period()
    result: list[dict[str, Any]] = []
    for r in rows:
        mno = int(r["memberNo"])
        roles = role_map.get(mno)
        result.append({
            "memberNo": mno,
            "memberName": _clean_str(r["memberName"]) or "",
            "memberNameEng": _clean_str(r["memberNameEng"]),
            "memberNameCn": _clean_str(r["memberNameCn"]),
            "memberEntdate": _iso_str(r["memberEntdate"]),
            "memberStatus": _clean_str(r["memberStatus"]) or "ACTIV",
            "role55": "/".join(roles) if roles else None,
            "photoUrl": f"/api/member_photo/{mno}/{photo_period}",
        })
    return result


async def get_club_services_list(club_no: int, db: AsyncSession) -> list[dict[str, Any]]:
    """Return club service/event records from yk_event."""
    query = text("""
        SELECT e.eventNo,
               e.periodNo,
               COALESCE(p.periodTitle2, p.periodTitle) AS periodTitle,
               e.eventTitle,
               e.eventTitleEng,
               e.eventType,
               e.eventFrom,
               e.eventTo,
               e.eventCost,
               l.locationTitle AS locationName
        FROM yk_event e
        LEFT JOIN yk_period p ON e.periodNo = p.periodNo
        LEFT JOIN yk_location l ON e.locationNo = l.locationNo
        WHERE e.clubNo = :clubNo
          AND e.attrib = :attrib
        ORDER BY e.eventFrom DESC, e.eventNo DESC
    """)
    rows = (await db.execute(query, {"clubNo": club_no, "attrib": ACTIVE_ATTRIB})).mappings().all()
    return [
        {
            "eventNo": int(r["eventNo"]),
            "periodNo": int(r["periodNo"]) if r["periodNo"] is not None else None,
            "periodTitle": _clean_str(r["periodTitle"]),
            "eventTitle": _clean_str(r["eventTitle"]) or "",
            "eventTitleEng": _clean_str(r["eventTitleEng"]),
            "eventType": _clean_str(r["eventType"]) or "CLUBE",
            "eventFrom": _iso_str(r["eventFrom"]),
            "eventTo": _iso_str(r["eventTo"]),
            "eventCost": int(r["eventCost"] or 0),
            "locationName": _clean_str(r["locationName"]),
        }
        for r in rows
    ]


async def get_club_histories_list(club_no: int, db: AsyncSession) -> list[dict[str, Any]]:
    """Return major club history records from yk_club_history."""
    query = text("""
        SELECT h.historyNo,
               h.clubNo,
               h.periodNo,
               COALESCE(p.periodTitle2, p.periodTitle) AS periodTitle,
               h.historyDate,
               h.category,
               h.title,
               h.content,
               h.sortNo
        FROM yk_club_history h
        LEFT JOIN yk_period p ON h.periodNo = p.periodNo
        WHERE h.clubNo = :clubNo
          AND h.attrib = :attrib
        ORDER BY h.sortNo ASC, h.historyDate DESC, h.historyNo DESC
    """)
    try:
        rows = (await db.execute(query, {"clubNo": club_no, "attrib": ACTIVE_ATTRIB})).mappings().all()
    except SQLAlchemyError:
        return []

    return [
        {
            "historyNo": int(r["historyNo"]),
            "clubNo": int(r["clubNo"]),
            "periodNo": int(r["periodNo"]) if r["periodNo"] is not None else None,
            "periodTitle": _clean_str(r["periodTitle"]),
            "historyDate": _clean_str(r["historyDate"]),
            "category": _clean_str(r["category"]) or "주요이력",
            "title": _clean_str(r["title"]) or "",
            "content": _clean_str(r["content"]),
        }
        for r in rows
    ]


async def get_club_staff_history(club_no: int, db: AsyncSession) -> list[dict[str, Any]]:
    """Return historical club presidents & executives across periods."""
    query = text("""
        SELECT s.periodNo,
               COALESCE(p.periodTitle2, p.periodTitle) AS periodTitle,
               s.slogan,
               b1.memberName AS chairmanName,
               b2.memberName AS vice1stName,
               b3.memberName AS vice2ndName,
               b4.memberName AS vice3rdName,
               b5.memberName AS secretaryName,
               b6.memberName AS treasureName,
               b7.memberName AS lionsteamerName,
               b8.memberName AS tailtName
        FROM yk_clubStaff s
        LEFT JOIN yk_period p ON s.periodNo = p.periodNo
        LEFT JOIN yk_members b1 ON s.chairmanNo = b1.memberNo
        LEFT JOIN yk_members b2 ON s.vice1stNo = b2.memberNo
        LEFT JOIN yk_members b3 ON s.vice2ndNo = b3.memberNo
        LEFT JOIN yk_members b4 ON s.vice3rdNo = b4.memberNo
        LEFT JOIN yk_members b5 ON s.secretaryNo = b5.memberNo
        LEFT JOIN yk_members b6 ON s.treasureNo = b6.memberNo
        LEFT JOIN yk_members b7 ON s.lionsteamerNo = b7.memberNo
        LEFT JOIN yk_members b8 ON s.tailtNo = b8.memberNo
        WHERE s.clubNo = :clubNo
          AND s.attrib = :attrib
        ORDER BY s.periodNo DESC
    """)
    rows = (await db.execute(query, {"clubNo": club_no, "attrib": ACTIVE_ATTRIB})).mappings().all()
    return [
        {
            "periodNo": int(r["periodNo"]),
            "periodTitle": _clean_str(r["periodTitle"]) or f"제{int(r['periodNo'])}회기",
            "slogan": _clean_str(r["slogan"]),
            "chairmanName": _clean_str(r["chairmanName"]),
            "vice1stName": _clean_str(r["vice1stName"]),
            "vice2ndName": _clean_str(r["vice2ndName"]),
            "vice3rdName": _clean_str(r["vice3rdName"]),
            "secretaryName": _clean_str(r["secretaryName"]),
            "treasureName": _clean_str(r["treasureName"]),
            "lionsteamerName": _clean_str(r["lionsteamerName"]),
            "tailtName": _clean_str(r["tailtName"]),
        }
        for r in rows
    ]


async def get_club_district_officers(club_no: int, db: AsyncSession) -> list[dict[str, Any]]:
    """Return substantive year-specific district officers produced by this club.

    Excludes carry-over/former-title ranks (e.g. 전지구총재, 직전지구총재, 전총장, 전감사)
    so each officer appears only for the periods they actually served in an active role.
    """
    excluded_nos_sql = ", ".join(str(no) for no in EXCLUDED_PAST_DISTRICT_RANK_NOS)
    excluded_titles_sql = ", ".join(f"'{title}'" for title in sorted(EXCLUDED_PAST_DISTRICT_RANK_TITLES))
    query = text(f"""
        SELECT d.periodNo,
               COALESCE(p.periodTitle2, p.periodTitle) AS periodTitle,
               d.rankNo,
               r.rankTitle,
               m.memberNo,
               m.memberName
        FROM yk_distStaff d
        LEFT JOIN yk_period p ON d.periodNo = p.periodNo
        LEFT JOIN yk_rank r ON d.rankNo = r.rankNo
        LEFT JOIN yk_members m ON d.memberNo = m.memberNo
        WHERE d.clubNo = :clubNo
          AND d.attrib = :attrib
          AND (d.rankNo IS NULL OR d.rankNo NOT IN ({excluded_nos_sql}))
          AND (r.rankTitle IS NULL OR r.rankTitle NOT IN ({excluded_titles_sql}))
        ORDER BY d.periodNo DESC, r.sortNo ASC
    """)
    rows = (await db.execute(query, {"clubNo": club_no, "attrib": ACTIVE_ATTRIB})).mappings().all()
    items: list[dict[str, Any]] = []
    seen: set[tuple[int, str, int | None, str]] = set()
    for r in rows:
        rank_no = r.get("rankNo")
        if rank_no is not None and int(rank_no) in EXCLUDED_PAST_DISTRICT_RANK_NOS:
            continue
        rank_title = _clean_str(r.get("rankTitle")) or ""
        if rank_title in EXCLUDED_PAST_DISTRICT_RANK_TITLES:
            continue
        period_no = int(r["periodNo"])
        member_no = int(r["memberNo"]) if r.get("memberNo") else None
        member_name = _clean_str(r.get("memberName")) or ""
        dedup_key = (period_no, rank_title, member_no, member_name)
        if dedup_key in seen:
            continue
        seen.add(dedup_key)
        items.append({
            "periodNo": period_no,
            "periodTitle": _clean_str(r.get("periodTitle")) or f"제{period_no}회기",
            "rankTitle": rank_title,
            "memberNo": member_no,
            "memberName": member_name,
            "photoUrl": f"/api/member_photo/{member_no}/{period_no}" if member_no else None,
        })
    return items


async def get_club_detail_bundle(club_no: int, db: AsyncSession) -> dict[str, Any]:
    """Return full club detail bundle for the mobile app."""
    club = await get_club_summary(club_no, db)
    executive55 = await get_club_executive_55(club_no, db)
    members = await get_club_members_list(club_no, db)
    services = await get_club_services_list(club_no, db)
    histories = await get_club_histories_list(club_no, db)
    staff_history = await get_club_staff_history(club_no, db)
    district_officers = await get_club_district_officers(club_no, db)
    return {
        "club": club,
        "executive55": executive55,
        "members": members,
        "services": services,
        "histories": histories,
        "staffHistory": staff_history,
        "districtOfficers": district_officers,
    }


async def get_yk55_clubs_admin_list(db: AsyncSession) -> list[dict[str, Any]]:
    """Return active clubs with summary counts for Chapter 8 admin page."""
    excluded_nos_sql = ", ".join(str(no) for no in EXCLUDED_PAST_DISTRICT_RANK_NOS)
    excluded_titles_sql = ", ".join(f"'{title}'" for title in sorted(EXCLUDED_PAST_DISTRICT_RANK_TITLES))
    query = text(f"""
        SELECT c.clubNo,
               c.clubCno,
               c.clubName,
               c.clubNameEng,
               c.clubEstdate,
               c.clubTel,
               (
                   SELECT COUNT(*)
                   FROM yk_members m
                   WHERE m.clubNo = c.clubNo
                     AND m.attrib = :attrib
                     AND m.memberStatus = 'ACTIV'
               ) AS memberCount,
               (
                   SELECT COUNT(*)
                   FROM yk_clubStaff s
                   WHERE s.clubNo = c.clubNo
                     AND s.periodNo = 55
                     AND s.attrib = :attrib
               ) AS has55Staff,
               (
                   SELECT COUNT(*)
                   FROM yk_clubStaff s
                   WHERE s.clubNo = c.clubNo
                     AND s.attrib = :attrib
               ) AS staffHistoryCount,
               (
                   SELECT COUNT(*)
                   FROM yk_event e
                   WHERE e.clubNo = c.clubNo
                     AND e.attrib = :attrib
               ) AS serviceCount,
               (
                   SELECT COUNT(*)
                   FROM yk_distStaff d
                   LEFT JOIN yk_rank r ON d.rankNo = r.rankNo
                   WHERE d.clubNo = c.clubNo
                     AND d.attrib = :attrib
                     AND (d.rankNo IS NULL OR d.rankNo NOT IN ({excluded_nos_sql}))
                     AND (r.rankTitle IS NULL OR r.rankTitle NOT IN ({excluded_titles_sql}))
               ) AS districtOfficerCount
        FROM yk_club c
        WHERE c.attrib = :attrib
          AND c.clubNo > 0
        ORDER BY c.clubCno ASC, c.clubNo ASC
    """)
    rows = (await db.execute(query, {"attrib": ACTIVE_ATTRIB})).mappings().all()

    history_counts: dict[int, int] = {}
    try:
        hist_rows = (
            await db.execute(
                text("""
                    SELECT clubNo, COUNT(*) AS cnt
                    FROM yk_club_history
                    WHERE attrib = :attrib
                    GROUP BY clubNo
                """),
                {"attrib": ACTIVE_ATTRIB},
            )
        ).fetchall()
        for r in hist_rows:
            history_counts[int(r[0])] = int(r[1])
    except SQLAlchemyError:
        history_counts = {}

    items: list[dict[str, Any]] = []
    for r in rows:
        club_no = int(r["clubNo"])
        club_cno = int(r["clubCno"] or 0)
        items.append({
            "clubNo": club_no,
            "clubCno": club_cno,
            "displayNumber": club_cno if club_cno > 0 else club_no,
            "clubName": _clean_str(r["clubName"]) or "",
            "clubNameEng": _clean_str(r["clubNameEng"]),
            "clubEstdate": _iso_str(r["clubEstdate"]),
            "clubTel": _clean_str(r["clubTel"]),
            "memberCount": int(r["memberCount"] or 0),
            "has55Staff": int(r["has55Staff"] or 0) > 0,
            "staffHistoryCount": int(r["staffHistoryCount"] or 0),
            "serviceCount": int(r["serviceCount"] or 0),
            "districtOfficerCount": int(r["districtOfficerCount"] or 0),
            "historyCount": history_counts.get(club_no, 0),
        })
    return items


async def get_all_periods_desc(db: AsyncSession) -> list[dict[str, Any]]:
    rows = (
        await db.execute(
            text("""
                SELECT periodNo, periodTitle, periodTitle2
                FROM yk_period
                WHERE attrib = :attrib
                ORDER BY periodNo DESC
            """),
            {"attrib": ACTIVE_ATTRIB},
        )
    ).mappings().all()
    return [
        {
            "periodNo": int(r["periodNo"]),
            "periodTitle": _clean_str(r["periodTitle"]) or "",
            "periodTitle2": _clean_str(r["periodTitle2"]) or _clean_str(r["periodTitle"]) or f"제{int(r['periodNo'])}회기",
        }
        for r in rows
    ]


async def get_sponsor_club_options(db: AsyncSession, exclude_club_no: int | None = None) -> list[dict[str, Any]]:
    rows = (
        await db.execute(
            text("""
                SELECT clubNo, clubCno, clubName
                FROM yk_club
                WHERE attrib = :attrib AND clubNo > 0
                ORDER BY clubCno ASC, clubNo ASC
            """),
            {"attrib": ACTIVE_ATTRIB},
        )
    ).mappings().all()
    return [
        {
            "clubNo": int(r["clubNo"]),
            "clubName": _clean_str(r["clubName"]) or "",
        }
        for r in rows
        if exclude_club_no is None or int(r["clubNo"]) != exclude_club_no
    ]


def _can_manage_club(session: dict[str, Any], club_no: int) -> bool:
    role = str(session.get("user_Role") or "").upper()
    if role == "ADMIN":
        return True
    if role == "CUSER":
        try:
            user_club = int(session.get("user_Clubno") or 0)
        except (TypeError, ValueError):
            user_club = 0
        return user_club > 0 and user_club == club_no
    return False


def _ensure_club_manager(request: Request, club_no: int) -> None:
    if not _can_manage_club(dict(request.session), club_no):
        raise HTTPException(status_code=403, detail="해당 클럽의 관리 권한이 없습니다.")


def _clean_opt_int(value: Any) -> int | None:
    if value is None:
        return None
    s = str(value).strip()
    if not s or s == "0":
        return None
    try:
        val = int(s)
        return val if val > 0 else None
    except ValueError:
        return None


async def update_club_basic_info(
    *,
    club_no: int,
    club_name: str,
    club_name_eng: str | None,
    club_name_cn: str | None,
    club_estdate: str | None,
    club_cno: int,
    club_addr: str | None,
    club_tel: str | None,
    club_fax: str | None,
    club_email: str | None,
    club_sns: str | None,
    sponsor_club_no: int | None,
    db: AsyncSession,
) -> None:
    clean_name = _clean_str(club_name)
    if not clean_name:
        raise HTTPException(status_code=400, detail="클럽명을 입력해 주세요.")
    clean_date = _clean_str(club_estdate) or None
    await db.execute(
        text("""
            UPDATE yk_club
            SET clubName = :clubName,
                clubNameEng = :clubNameEng,
                clubNameCn = :clubNameCn,
                clubEstdate = :clubEstdate,
                clubCno = :clubCno,
                clubAddr = :clubAddr,
                clubTel = :clubTel,
                clubFax = :clubFax,
                clubEmail = :clubEmail,
                clubSNS = :clubSNS,
                clubSponser = :clubSponser,
                modDate = NOW()
            WHERE clubNo = :clubNo AND attrib = :attrib
        """),
        {
            "clubNo": club_no,
            "clubName": clean_name[:100],
            "clubNameEng": (_clean_str(club_name_eng) or "")[:100] or None,
            "clubNameCn": (_clean_str(club_name_cn) or "")[:100] or None,
            "clubEstdate": clean_date,
            "clubCno": max(0, club_cno),
            "clubAddr": (_clean_str(club_addr) or "")[:200] or None,
            "clubTel": (_clean_str(club_tel) or "")[:16] or None,
            "clubFax": (_clean_str(club_fax) or "")[:16] or None,
            "clubEmail": (_clean_str(club_email) or "")[:100] or None,
            "clubSNS": (_clean_str(club_sns) or "")[:100] or None,
            "clubSponser": sponsor_club_no,
            "attrib": ACTIVE_ATTRIB,
        },
    )
    await db.commit()


async def upsert_club_staff_record(
    *,
    club_no: int,
    period_no: int,
    slogan: str | None,
    chairman_no: int | None,
    vice1st_no: int | None,
    vice2nd_no: int | None,
    vice3rd_no: int | None,
    secretary_no: int | None,
    treasure_no: int | None,
    lionsteamer_no: int | None,
    tailt_no: int | None,
    db: AsyncSession,
) -> None:
    if period_no <= 0:
        raise HTTPException(status_code=400, detail="올바른 회기를 선택해 주세요.")
    existing = (
        await db.execute(
            text("""
                SELECT cstaffNo
                FROM yk_clubStaff
                WHERE clubNo = :clubNo AND periodNo = :periodNo AND attrib = :attrib
                LIMIT 1
            """),
            {"clubNo": club_no, "periodNo": period_no, "attrib": ACTIVE_ATTRIB},
        )
    ).fetchone()
    params = {
        "clubNo": club_no,
        "periodNo": period_no,
        "slogan": (_clean_str(slogan) or "")[:200] or None,
        "chairmanNo": chairman_no,
        "vice1stNo": vice1st_no,
        "vice2ndNo": vice2nd_no,
        "vice3rdNo": vice3rd_no,
        "secretaryNo": secretary_no,
        "treasureNo": treasure_no,
        "lionsteamerNo": lionsteamer_no,
        "tailtNo": tailt_no,
        "attrib": ACTIVE_ATTRIB,
    }
    if existing is not None:
        params["cstaffNo"] = int(existing[0])
        await db.execute(
            text("""
                UPDATE yk_clubStaff
                SET slogan = :slogan,
                    chairmanNo = :chairmanNo,
                    vice1stNo = :vice1stNo,
                    vice2ndNo = :vice2ndNo,
                    vice3rdNo = :vice3rdNo,
                    secretaryNo = :secretaryNo,
                    treasureNo = :treasureNo,
                    lionsteamerNo = :lionsteamerNo,
                    tailtNo = :tailtNo,
                    modDate = NOW()
                WHERE cstaffNo = :cstaffNo
            """),
            params,
        )
    else:
        await db.execute(
            text("""
                INSERT INTO yk_clubStaff
                (periodNo, clubNo, chairmanNo, vice1stNo, vice2ndNo, vice3rdNo,
                 secretaryNo, treasureNo, lionsteamerNo, tailtNo, slogan, regDate, attrib)
                VALUES
                (:periodNo, :clubNo, :chairmanNo, :vice1stNo, :vice2ndNo, :vice3rdNo,
                 :secretaryNo, :treasureNo, :lionsteamerNo, :tailtNo, :slogan, NOW(), :attrib)
            """),
            params,
        )
    await db.commit()


async def add_club_history_item(
    *,
    club_no: int,
    period_no: int | None,
    history_date: str | None,
    category: str,
    title: str,
    content: str | None,
    sort_no: int,
    db: AsyncSession,
) -> int:
    clean_title = _clean_str(title)
    if not clean_title:
        raise HTTPException(status_code=400, detail="연혁 제목을 입력해 주세요.")
    clean_cat = (_clean_str(category) or "주요이력")[:40]
    res = await db.execute(
        text("""
            INSERT INTO yk_club_history
            (clubNo, periodNo, historyDate, category, title, content, sortNo, attrib)
            VALUES (:clubNo, :periodNo, :historyDate, :category, :title, :content, :sortNo, :attrib)
        """),
        {
            "clubNo": club_no,
            "periodNo": period_no,
            "historyDate": (_clean_str(history_date) or "")[:20] or None,
            "category": clean_cat,
            "title": clean_title[:200],
            "content": _clean_str(content),
            "sortNo": sort_no,
            "attrib": ACTIVE_ATTRIB,
        },
    )
    new_id = int(res.lastrowid)
    await db.commit()
    return new_id


async def update_club_history_item(
    *,
    club_no: int,
    history_no: int,
    period_no: int | None,
    history_date: str | None,
    category: str,
    title: str,
    content: str | None,
    sort_no: int,
    db: AsyncSession,
) -> None:
    clean_title = _clean_str(title)
    if not clean_title:
        raise HTTPException(status_code=400, detail="연혁 제목을 입력해 주세요.")
    res = await db.execute(
        text("""
            UPDATE yk_club_history
            SET periodNo = :periodNo,
                historyDate = :historyDate,
                category = :category,
                title = :title,
                content = :content,
                sortNo = :sortNo,
                modDate = NOW()
            WHERE historyNo = :historyNo AND clubNo = :clubNo AND attrib = :attrib
        """),
        {
            "historyNo": history_no,
            "clubNo": club_no,
            "periodNo": period_no,
            "historyDate": (_clean_str(history_date) or "")[:20] or None,
            "category": (_clean_str(category) or "주요이력")[:40],
            "title": clean_title[:200],
            "content": _clean_str(content),
            "sortNo": sort_no,
            "attrib": ACTIVE_ATTRIB,
        },
    )
    if res.rowcount == 0:
        raise HTTPException(status_code=404, detail="수정할 연혁을 찾을 수 없습니다.")
    await db.commit()


async def delete_club_history_item(club_no: int, history_no: int, db: AsyncSession) -> None:
    await db.execute(
        text("""
            UPDATE yk_club_history
            SET attrib = :deleted, modDate = NOW()
            WHERE historyNo = :historyNo AND clubNo = :clubNo
        """),
        {"deleted": DELETED_ATTRIB, "historyNo": history_no, "clubNo": club_no},
    )
    await db.commit()


def register_club_routes(app, get_db, templates=None, get_current_user=None) -> None:
    @app.get("/api/yk55/clubs/{clubno}")
    async def api_yk55_club_detail(clubno: int, db: AsyncSession = Depends(get_db)):
        return await get_club_detail_bundle(clubno, db)

    @app.get("/api/yk55/clubs/{clubno}/members")
    async def api_yk55_club_members(clubno: int, db: AsyncSession = Depends(get_db)):
        club = await get_club_summary(clubno, db)
        members = await get_club_members_list(clubno, db)
        return {"clubNo": club["clubNo"], "clubName": club["clubName"], "members": members}

    @app.get("/api/yk55/clubs/{clubno}/services")
    async def api_yk55_club_services(clubno: int, db: AsyncSession = Depends(get_db)):
        club = await get_club_summary(clubno, db)
        services = await get_club_services_list(clubno, db)
        return {"clubNo": club["clubNo"], "clubName": club["clubName"], "services": services}

    @app.get("/api/yk55/clubs/{clubno}/histories")
    async def api_yk55_club_histories(clubno: int, db: AsyncSession = Depends(get_db)):
        club = await get_club_summary(clubno, db)
        histories = await get_club_histories_list(clubno, db)
        staff_history = await get_club_staff_history(clubno, db)
        district_officers = await get_club_district_officers(clubno, db)
        return {
            "clubNo": club["clubNo"],
            "clubName": club["clubName"],
            "histories": histories,
            "staffHistory": staff_history,
            "districtOfficers": district_officers,
        }

    if templates is None or get_current_user is None:
        return

    @app.get("/yk55clubs", response_class=HTMLResponse)
    async def yk55clubs_list(
        request: Request,
        db: AsyncSession = Depends(get_db),
        user_no: int = Depends(get_current_user),
    ):
        clubs = await get_yk55_clubs_admin_list(db)
        total_members = sum(c["memberCount"] for c in clubs)
        return templates.TemplateResponse(
            "yk55/yk55_clubs_list.html",
            {
                "request": request,
                "session": dict(request.session),
                "clubs": clubs,
                "total_members": total_members,
            },
        )

    @app.get("/yk55clubs/{clubno:int}", response_class=HTMLResponse)
    async def yk55clubs_detail(
        request: Request,
        clubno: int,
        db: AsyncSession = Depends(get_db),
        user_no: int = Depends(get_current_user),
    ):
        bundle = await get_club_detail_bundle(clubno, db)
        periods = await get_all_periods_desc(db)
        sponsor_options = await get_sponsor_club_options(db, exclude_club_no=clubno)
        can_edit = _can_manage_club(dict(request.session), clubno)

        # Fetch raw IDs for 55th (or selected) staff row to pre-fill dropdowns
        staff55_ids: dict[str, Any] = {}
        staff_row = (
            await db.execute(
                text("""
                    SELECT periodNo, slogan, chairmanNo, vice1stNo, vice2ndNo, vice3rdNo,
                           secretaryNo, treasureNo, lionsteamerNo, tailtNo
                    FROM yk_clubStaff
                    WHERE clubNo = :clubNo AND periodNo = 55 AND attrib = :attrib
                    LIMIT 1
                """),
                {"clubNo": clubno, "attrib": ACTIVE_ATTRIB},
            )
        ).mappings().first()
        if staff_row is not None:
            staff55_ids = dict(staff_row)

        # Also fetch sortNo for histories
        raw_histories = []
        try:
            h_rows = (
                await db.execute(
                    text("""
                        SELECT h.historyNo, h.clubNo, h.periodNo,
                               COALESCE(p.periodTitle2, p.periodTitle) AS periodTitle,
                               h.historyDate, h.category, h.title, h.content, h.sortNo
                        FROM yk_club_history h
                        LEFT JOIN yk_period p ON h.periodNo = p.periodNo
                        WHERE h.clubNo = :clubNo AND h.attrib = :attrib
                        ORDER BY h.sortNo ASC, h.historyDate DESC, h.historyNo DESC
                    """),
                    {"clubNo": clubno, "attrib": ACTIVE_ATTRIB},
                )
            ).mappings().all()
            raw_histories = [dict(r) for r in h_rows]
        except SQLAlchemyError:
            raw_histories = bundle["histories"]

        return templates.TemplateResponse(
            "yk55/yk55_club_detail.html",
            {
                "request": request,
                "session": dict(request.session),
                "bundle": bundle,
                "histories": raw_histories,
                "periods": periods,
                "sponsor_options": sponsor_options,
                "staff55_ids": staff55_ids,
                "history_categories": CLUB_HISTORY_CATEGORIES,
                "can_edit": can_edit,
            },
        )

    @app.post("/yk55clubs/{clubno:int}/info")
    async def yk55clubs_update_info(
        request: Request,
        clubno: int,
        clubName: str = Form(...),
        clubNameEng: str = Form(""),
        clubNameCn: str = Form(""),
        clubEstdate: str = Form(""),
        clubCno: int = Form(0),
        clubAddr: str = Form(""),
        clubTel: str = Form(""),
        clubFax: str = Form(""),
        clubEmail: str = Form(""),
        clubSNS: str = Form(""),
        sponsorClubNo: str = Form(""),
        db: AsyncSession = Depends(get_db),
        user_no: int = Depends(get_current_user),
    ):
        _ensure_club_manager(request, clubno)
        try:
            await update_club_basic_info(
                club_no=clubno,
                club_name=clubName,
                club_name_eng=clubNameEng,
                club_name_cn=clubNameCn,
                club_estdate=clubEstdate,
                club_cno=clubCno,
                club_addr=clubAddr,
                club_tel=clubTel,
                club_fax=clubFax,
                club_email=clubEmail,
                club_sns=clubSNS,
                sponsor_club_no=_clean_opt_int(sponsorClubNo),
                db=db,
            )
        except HTTPException as exc:
            return RedirectResponse(
                f"/yk55clubs/{clubno}?error={quote(str(exc.detail))}",
                status_code=303,
            )
        return RedirectResponse(f"/yk55clubs/{clubno}?saved=info", status_code=303)

    @app.post("/yk55clubs/{clubno:int}/staff")
    async def yk55clubs_update_staff(
        request: Request,
        clubno: int,
        periodNo: int = Form(55),
        slogan: str = Form(""),
        chairmanNo: str = Form(""),
        vice1stNo: str = Form(""),
        vice2ndNo: str = Form(""),
        vice3rdNo: str = Form(""),
        secretaryNo: str = Form(""),
        treasureNo: str = Form(""),
        lionsteamerNo: str = Form(""),
        tailtNo: str = Form(""),
        db: AsyncSession = Depends(get_db),
        user_no: int = Depends(get_current_user),
    ):
        _ensure_club_manager(request, clubno)
        try:
            await upsert_club_staff_record(
                club_no=clubno,
                period_no=periodNo,
                slogan=slogan,
                chairman_no=_clean_opt_int(chairmanNo),
                vice1st_no=_clean_opt_int(vice1stNo),
                vice2nd_no=_clean_opt_int(vice2ndNo),
                vice3rd_no=_clean_opt_int(vice3rdNo),
                secretary_no=_clean_opt_int(secretaryNo),
                treasure_no=_clean_opt_int(treasureNo),
                lionsteamer_no=_clean_opt_int(lionsteamerNo),
                tailt_no=_clean_opt_int(tailtNo),
                db=db,
            )
        except HTTPException as exc:
            return RedirectResponse(
                f"/yk55clubs/{clubno}?error={quote(str(exc.detail))}",
                status_code=303,
            )
        return RedirectResponse(f"/yk55clubs/{clubno}?saved=staff", status_code=303)

    @app.post("/yk55clubs/{clubno:int}/histories/add")
    async def yk55clubs_history_add(
        request: Request,
        clubno: int,
        periodNo: str = Form(""),
        historyDate: str = Form(""),
        category: str = Form("주요이력"),
        title: str = Form(...),
        content: str = Form(""),
        sortNo: int = Form(0),
        db: AsyncSession = Depends(get_db),
        user_no: int = Depends(get_current_user),
    ):
        _ensure_club_manager(request, clubno)
        try:
            await add_club_history_item(
                club_no=clubno,
                period_no=_clean_opt_int(periodNo),
                history_date=historyDate,
                category=category,
                title=title,
                content=content,
                sort_no=sortNo,
                db=db,
            )
        except HTTPException as exc:
            return RedirectResponse(
                f"/yk55clubs/{clubno}?error={quote(str(exc.detail))}",
                status_code=303,
            )
        return RedirectResponse(f"/yk55clubs/{clubno}?saved=history", status_code=303)

    @app.post("/yk55clubs/{clubno:int}/histories/{history_no:int}/update")
    async def yk55clubs_history_update(
        request: Request,
        clubno: int,
        history_no: int,
        periodNo: str = Form(""),
        historyDate: str = Form(""),
        category: str = Form("주요이력"),
        title: str = Form(...),
        content: str = Form(""),
        sortNo: int = Form(0),
        db: AsyncSession = Depends(get_db),
        user_no: int = Depends(get_current_user),
    ):
        _ensure_club_manager(request, clubno)
        try:
            await update_club_history_item(
                club_no=clubno,
                history_no=history_no,
                period_no=_clean_opt_int(periodNo),
                history_date=historyDate,
                category=category,
                title=title,
                content=content,
                sort_no=sortNo,
                db=db,
            )
        except HTTPException as exc:
            return RedirectResponse(
                f"/yk55clubs/{clubno}?error={quote(str(exc.detail))}",
                status_code=303,
            )
        return RedirectResponse(f"/yk55clubs/{clubno}?saved=history", status_code=303)

    @app.post("/yk55clubs/{clubno:int}/histories/{history_no:int}/delete")
    async def yk55clubs_history_delete(
        request: Request,
        clubno: int,
        history_no: int,
        db: AsyncSession = Depends(get_db),
        user_no: int = Depends(get_current_user),
    ):
        _ensure_club_manager(request, clubno)
        await delete_club_history_item(clubno, history_no, db)
        return RedirectResponse(f"/yk55clubs/{clubno}?deleted=1", status_code=303)
