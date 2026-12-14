import os
import unittest
from unittest.mock import patch

os.environ["dburl"] = "mysql+asyncmy://test:test@localhost/test"
os.environ.setdefault("cperiod", "56")
import main


class MemberPhotoTests(unittest.IsolatedAsyncioTestCase):
    async def test_uses_requested_period_photo_when_available(self):
        expected_path = "static/img/members/mphoto_101_h56.png"
        with (
            patch.object(main.os.path, "exists", side_effect=lambda path: path == expected_path),
            patch.object(main, "FileResponse", side_effect=lambda path: path),
        ):
            result = await main.get_member_photo(101, 56)

        self.assertEqual(result, expected_path)

    async def test_uses_latest_previous_period_photo_before_base_photo(self):
        latest_previous_path = "static/img/members/mphoto_101_h54.png"
        existing_paths = {
            "static/img/members/mphoto_101_h54.png",
            "static/img/members/mphoto_101_h52.png",
            "static/img/members/mphoto_101.png",
        }
        with (
            patch.object(main.os.path, "exists", side_effect=lambda path: path in existing_paths),
            patch.object(main, "FileResponse", side_effect=lambda path: path),
        ):
            result = await main.get_member_photo(101, 56)

        self.assertEqual(result, latest_previous_path)

    async def test_uses_base_photo_when_no_versioned_photo_exists(self):
        base_path = "static/img/members/mphoto_101.png"
        with (
            patch.object(main.os.path, "exists", side_effect=lambda path: path == base_path),
            patch.object(main, "FileResponse", side_effect=lambda path: path),
        ):
            result = await main.get_member_photo(101, 56)

        self.assertEqual(result, base_path)

    async def test_uses_latest_later_period_photo_before_default_when_older_missing(self):
        later_path = "static/img/members/mphoto_101_h56.png"
        with (
            patch.object(main.os.path, "exists", side_effect=lambda path: path == later_path),
            patch.object(main, "FileResponse", side_effect=lambda path: path),
        ):
            result = await main.get_member_photo(101, 55)

        self.assertEqual(result, later_path)

    async def test_uses_global_default_when_member_photos_are_missing(self):
        with (
            patch.object(main.os.path, "exists", return_value=False),
            patch.object(main, "FileResponse", side_effect=lambda path: path),
        ):
            result = await main.get_member_photo(101, 56)

        self.assertEqual(result, "static/img/defaultphoto.png")
