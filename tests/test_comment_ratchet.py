import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))
import comment_ratchet


class CommentRatchetTests(unittest.TestCase):
    def _make_tree(self, files: dict[str, str], ratchet: dict[str, object] | None = None) -> Path:
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: self._cleanup(tmp))
        for rel, content in files.items():
            p = tmp / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
        if ratchet is not None:
            (tmp / ".comment-ratchet.json").write_text(json.dumps(ratchet), encoding="utf-8")
        return tmp

    @staticmethod
    def _cleanup(path: Path) -> None:
        import shutil
        shutil.rmtree(path, ignore_errors=True)

    def test_rejects_new_comments_in_unlisted_files(self) -> None:
        tmp = self._make_tree(
            {
                "a.py": "x = 1  # stray\n",
                "b.js": "// stray\nconst x = 1;\n",
                "c.css": "/* stray */\nbody { color: black; }\n",
                "d.html": "<!-- stray -->\n<div>hi</div>\n",
            },
            {"files": {}},
        )
        errors = comment_ratchet.check_repo(tmp)
        self.assertEqual(len(errors), 8)
        for name in ("a.py", "b.js", "c.css", "d.html"):
            self.assertTrue(any(e.startswith(f"{name}:") for e in errors), name)

    def test_rejects_exceeding_comment_count_or_line_budget(self) -> None:
        tmp = self._make_tree(
            {
                "count.py": "# one\n# two\nx = 1\n",
                "lines.js": "/* line one\n   line two */\nconst x = 1;\n",
            },
            {"files": {"count.py": 1, "lines.js": 1}},
        )
        errors = comment_ratchet.check_repo(tmp)
        self.assertTrue(any("count.py: 2 non-directive comment(s) exceed ratchet limit 1" in e for e in errors))
        self.assertTrue(any("lines.js: 2 non-directive comment line(s) exceed ratchet limit 1" in e for e in errors))

    def test_accepts_directives_and_literals(self) -> None:
        tmp = self._make_tree(
            {
                "script.py": "#!/usr/bin/env python3\n# noqa: E501\n# type: ignore\nurl = 'https://example.com/#frag'\n",
                "app.js": "/* eslint-disable no-console */\nconst u = 'https://a.test//b';\nconst r = /foo\\/bar/;\nconst t = `a ${1 /* @ts-ignore */} // not a comment`;\n",
                "site.css": "/* SPDX-License-Identifier: MIT */\n.x { background: url(\"https://a.test/x/*y*/\"); }\n",
            },
            {"files": {}},
        )
        self.assertEqual(comment_ratchet.check_repo(tmp), [])

    def test_accepts_files_within_or_below_ratchet(self) -> None:
        tmp = self._make_tree(
            {
                "at_limit.py": "# invariant\nx = 1\n",
                "below_limit.js": "const x = 1;\n",
            },
            {"files": {"at_limit.py": 1, "below_limit.js": 2}},
        )
        self.assertEqual(comment_ratchet.check_repo(tmp), [])

    def test_tighten_reduces_ratchet_downward(self) -> None:
        tmp = self._make_tree(
            {
                "a.py": "# one\nx = 1\n",
                "b.py": "x = 2\n",
            },
            {"files": {"a.py": 3, "b.py": 1}},
        )
        payload = comment_ratchet.tighten_ratchet(tmp)
        self.assertEqual(payload["files"], {"a.py": 1})
        self.assertEqual(comment_ratchet.check_repo(tmp), [])

    def test_repository_meets_comment_ratchet(self) -> None:
        self.assertEqual(comment_ratchet.check_repo(REPO), [])


if __name__ == "__main__":
    unittest.main()
