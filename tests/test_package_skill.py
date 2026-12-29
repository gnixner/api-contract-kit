"""Offline packaging regression suite. Only writes inside disposable fixture directories."""
import hashlib
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile


class Packaging(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        base = Path(__file__).resolve().parents[1]
        for item in ("skills", "scripts"):
            shutil.copytree(base / item, self.root / item)
        self.source = self.root / "skills/api-contract-kit"
        self.dist = self.root / "dist"
        self.version = (self.source / "VERSION").read_text().strip()
        self.release = self.dist / self.version

    def build(self, *flags, ok=True):
        result = subprocess.run([sys.executable, "scripts/package_skill.py", *flags],
                                cwd=self.root, capture_output=True, text=True)
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        self.assertFalse(list(self.dist.glob(".build-*")))

    def snapshot(self):
        return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.release.iterdir()}

    def test_repeat_no_write_and_shared_files(self):
        self.build()
        before = self.snapshot()
        self.build()
        self.assertEqual(before, self.snapshot())
        entries = (self.release / "SHA256SUMS").read_text().splitlines()
        self.assertEqual(len(entries), 1)
        archives = []
        for entry in entries:
            digest, name = entry.split()
            path = self.release / name
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), digest)
            with ZipFile(path) as z:
                archives.append({n:z.read(n) for n in z.namelist()})
        plain, = archives
        self.assertFalse(any("/profiles/" in n for n in plain))
        self.assertIn("api-contract-kit/README.md", plain)
        self.assertNotIn("api-contract-kit/defaults.json", plain)
        self.assertIn("api-contract-kit/scripts/profile_tool.py", plain)
        self.assertIn("api-contract-kit/scripts/author.py", plain)
        self.assertIn("api-contract-kit/references/author.md", plain)

    def test_changed_content_preserved_and_preview_separate(self):
        self.build()
        original = self.snapshot()
        (self.source / "docs/prompts.md").write_text("changed")
        self.build(ok=False)
        self.build("--candidate")
        self.assertEqual(original, self.snapshot())
        self.assertEqual(len(list(self.dist.glob("*-preview-*"))), 1)

    def test_failed_core_no_partial_output(self):
        (self.source / "docs/usage.md").unlink()
        self.build(ok=False)
        self.assertFalse(self.release.exists())

    def test_broken_document_reference_preserves_release(self):
        self.build()
        original = self.snapshot()
        (self.source / "docs/usage.md").write_text("[broken](none.md)")
        self.build("--candidate", ok=False)
        self.assertEqual(original, self.snapshot())

    def test_private_content_rejected(self):
        (self.source / "docs/prompts.md").write_text("/Users/" + "private")
        self.build(ok=False)
        self.assertFalse(self.release.exists())

    def test_existing_incomplete_release_refused(self):
        self.release.mkdir(parents=True)
        (self.release / "SHA256SUMS").write_text("other")
        self.build(ok=False)
        self.assertEqual((self.release / "SHA256SUMS").read_text(), "other")

    def test_legacy_version_protected(self):
        self.dist.mkdir()
        old = self.dist / f"api-contract-kit-{self.version}.zip"
        old.write_bytes(b"existing")
        self.build(ok=False)
        self.assertEqual(old.read_bytes(), b"existing")


if __name__ == "__main__":
    unittest.main()
