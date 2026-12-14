from __future__ import annotations

from datetime import date, datetime
from typing import Any

from fastapi import Depends, HTTPException
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession


ACTIVE_ATTRIB = "1000010000"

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
    """Return district officers produced by this club."""
    query = text("""
        SELECT d.periodNo,
               COALESCE(p.periodTitle2, p.periodTitle) AS periodTitle,
               r.rankTitle,
               m.memberNo,
               m.memberName
        FROM yk_distStaff d
        LEFT JOIN yk_period p ON d.periodNo = p.periodNo
        LEFT JOIN yk_rank r ON d.rankNo = r.rankNo
        LEFT JOIN yk_members m ON d.memberNo = m.memberNo
        WHERE d.clubNo = :clubNo
          AND d.attrib = :attrib
        ORDER BY d.periodNo DESC, r.sortNo ASC
    """)
    rows = (await db.execute(query, {"clubNo": club_no, "attrib": ACTIVE_ATTRIB})).mappings().all()
    return [
        {
            "periodNo": int(r["periodNo"]),
            "periodTitle": _clean_str(r["periodTitle"]) or f"제{int(r['periodNo'])}회기",
            "rankTitle": _clean_str(r["rankTitle"]) or "",
            "memberNo": int(r["memberNo"]) if r["memberNo"] else None,
            "memberName": _clean_str(r["memberName"]) or "",
        }
        for r in rows
    ]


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


def register_club_routes(app, get_db) -> None:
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
