import os
import unittest
from unittest.mock import AsyncMock, patch

from starlette.requests import Request

os.environ.setdefault("dburl", "mysql+asyncmy://test:test@localhost/test")
os.environ.setdefault("cperiod", "56")
import funchub
import main


def make_request(path, session=None):
    return Request({
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [],
        "client": ("test", 1),
        "server": ("test", 80),
        "session": session or {},
    })


class EventScheduleRouteTests(unittest.IsolatedAsyncioTestCase):
    async def test_events_route_redirects_district_user_to_district_schedule(self):
        response = await main.events_home(make_request(
            "/events",
            {"user_No": 1, "user_Role": "DUSER"},
        ))

        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/events/district")

    async def test_events_route_redirects_club_user_to_club_schedule(self):
        response = await main.events_home(make_request(
            "/events",
            {"user_No": 1, "user_Role": "CUSER", "user_Clubno": 9},
        ))

        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/events/club")

    async def test_events_route_sends_unauthenticated_user_to_login(self):
        response = await main.events_home(make_request("/events"))

        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/")

    async def test_district_schedule_opens_existing_calendar_and_list(self):
        response = await main.district_events_home(make_request(
            "/events/district",
            {"user_No": 1},
        ))

        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/dist_eventlist")

    async def test_club_schedule_uses_the_logged_in_users_club(self):
        response = await main.club_events_home(make_request(
            "/events/club",
            {"user_No": 1, "user_Role": "CUSER", "user_Clubno": 9},
        ))

        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/club_eventlist/9")


class ClubMonthlyEventsQueryTests(unittest.IsolatedAsyncioTestCase):
    async def test_monthly_club_events_query_is_scoped_to_the_requested_club(self):
        db = type("FakeDB", (), {
            "execute": AsyncMock(return_value=type("Result", (), {"fetchall": lambda self: []})())
        })()

        await funchub.get_clubeventsthismonth(9, 56, db)

        query = str(db.execute.await_args.args[0])
        params = db.execute.await_args.args[1]
        self.assertIn("a.clubNo = :clubno", query)
        self.assertEqual(params["clubno"], 9)
        self.assertEqual(params["periodno"], 56)

