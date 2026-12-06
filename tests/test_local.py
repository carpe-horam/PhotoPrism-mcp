import tempfile
import unittest
from pathlib import Path

from photoprism_mcp.client import (
    _allocate_path,
    classify_media,
    place_matches,
    safe_filename,
    shot_matches,
)


class RulesTest(unittest.TestCase):
    def test_live_requires_original_still_and_video(self) -> None:
        files = [
            {"Root": "sidecar", "Mime": "image/jpeg", "FileType": "jpg"},
            {"Root": "/", "Mime": "image/heic", "FileType": "heic"},
            {"Root": "/", "Mime": 'video/mp4; codecs="hvc1"', "FileType": "mov"},
        ]
        self.assertEqual(classify_media(files, "video"), "live")

    def test_sidecar_preview_alone_is_not_live(self) -> None:
        files = [
            {"Root": "sidecar", "Mime": "image/jpeg", "FileType": "jpg"},
            {"Root": "/", "Mime": "video/mp4", "FileType": "mov"},
        ]
        self.assertEqual(classify_media(files, "video"), "video")

    def test_kyoto_alias(self) -> None:
        self.assertTrue(place_matches("京都", "Kyoto, 京都府, Japan"))
        self.assertTrue(place_matches("Kyoto", "京都市, 京都府, Japan"))
        self.assertFalse(place_matches("京都", "Fieschertal, Valais, Switzerland"))

    def test_shot_is_in_caption(self) -> None:
        self.assertTrue(shot_matches("远景", "远景坡道上散着行人", ""))
        self.assertFalse(shot_matches("近景", "远景坡道", "标题"))

    def test_filename_strips_directories(self) -> None:
        self.assertEqual(safe_filename("F/../../etc/passwd"), "passwd")
        with self.assertRaises(Exception):
            safe_filename("..")

    def test_download_path_stays_in_dest(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            dest = Path(raw)
            path = _allocate_path(dest, "photo.heic", "abc")
            self.assertEqual(path.parent, dest.resolve())
            path.write_bytes(b"x")
            second = _allocate_path(dest, "photo.heic", "abc")
            self.assertIn("__abc", second.name)


if __name__ == "__main__":
    unittest.main()
