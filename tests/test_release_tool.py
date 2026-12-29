"""Release provenance, hostile archives and cleanup recovery boundaries."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sys
import subprocess
import tempfile
import unittest
from fixtures import create_profile
from unittest.mock import patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import release_tool as tool
import build_site


class ReleaseTool(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.patch = patch.multiple(tool.pkg, root=self.root, out=self.root / 'dist')
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.dist = self.root / 'dist'
        self.dist.mkdir()
        self.archive = self.dist / 'site.zip'
        site = self.root / 'stage' / 'api-contract-kit'
        file = site / 'core/1.0.0/core.zip'
        file.parent.mkdir(parents=True)
        file.write_bytes(b'original immutable core')
        reg = {'schemaVersion': 1, 'name': 'api-contract-kit', 'profiles': {},
               'core': {'latest': '1.0.0', 'versions': {'1.0.0': {
                   'url': 'core/1.0.0/core.zip', 'sha256': tool.sha(file.read_bytes())}}}}
        (site / 'registry.json').write_text(json.dumps(reg))
        (site / 'SHA256SUMS').write_bytes(build_site.verify(site)[1])
        build_site.deploy_zip(site, self.archive)
        self.record = self.root / 'releases/site-one.json'
        tool.create_record(argparse.Namespace(id='site-one', archive=self.archive,
                                             legacy=True, previous_record=None))

    def test_history_acceptance_requires_original_client(self):
        import acceptance
        with self.assertRaisesRegex(ValueError, "1.4.0"):
            acceptance.verify_baseline(self.record, self.archive)

    def test_exact_archive_and_baseline_restore(self):
        _, files = tool.verify_record(self.record, self.archive)
        with tool.baseline(self.record, self.archive) as folder:
            self.assertEqual((folder / 'core/1.0.0/core.zip').read_bytes(), b'original immutable core')
            self.assertEqual(len(files), 3)
        self.assertFalse(folder.exists())

    def test_archive_byte_drift_is_rejected(self):
        self.archive.write_bytes(self.archive.read_bytes() + b'drift')
        with self.assertRaises(Exception):
            tool.verify_record(self.record, self.archive)

    def test_paths_duplicates_and_symlinks_are_rejected(self):
        for member in ('../escape', 'api-contract-kit/../../escape', 'api-contract-kit\\escape'):
            bad = self.root / 'bad.zip'
            with ZipFile(bad, 'w') as z:
                z.writestr(member, b'payload')
            with self.assertRaises(Exception):
                tool.inspect_archive(bad)
        from zipfile import ZipInfo
        with ZipFile(bad, 'w') as z:
            info = ZipInfo('api-contract-kit/link')
            info.create_system = 3
            info.external_attr = 0o120777 << 16
            z.writestr(info, b'/tmp')
        with self.assertRaises(Exception):
            tool.inspect_archive(bad)

    def test_record_cannot_be_overwritten(self):
        with self.assertRaises(FileExistsError):
            tool.create_record(argparse.Namespace(id='site-one', archive=self.archive,
                                                 legacy=True, previous_record=None))

    def test_history_inventory_cannot_be_removed(self):
        doc = json.loads(self.record.read_text())
        doc['packages']['profiles/old/1.0.0/old.zip'] = '0' * 64
        self.record.write_text(json.dumps(doc))
        with self.assertRaises(Exception):
            tool.create_record(argparse.Namespace(id='site-two', archive=self.archive,
                                                 legacy=True, previous_record=self.record))
        self.assertFalse((self.root / 'releases/site-two.json').exists())

    def test_temporary_cleanup_is_explicit_and_preserves_archives(self):
        candidate = self.dist / '1.0.0-preview-0123456789ab'
        candidate.mkdir()
        (candidate / 'test').write_text('candidate')
        handoff = self.dist / 'handoff.zip'
        handoff.write_bytes(b'unknown handoff')
        args = argparse.Namespace(all=False, apply=False)
        tool.clean(args)
        self.assertTrue(candidate.exists())
        args.apply = True
        tool.clean(args)
        self.assertFalse(candidate.exists())
        self.assertTrue(handoff.exists())
        self.assertTrue(self.archive.exists())

    def test_cleanup_refuses_possible_active_build(self):
        staging = self.dist / '.build-active'
        staging.mkdir()
        with self.assertRaisesRegex(ValueError, 'Build staging'):
            tool.clean(argparse.Namespace(all=False, apply=True))
        self.assertTrue(staging.exists())
        self.assertTrue(self.archive.exists())

    def test_full_cleanup_requires_exact_external_backup(self):
        backup = self.root / 'backup'
        backup.mkdir()
        args = argparse.Namespace(all=True, apply=True, backup_dir=backup)
        with self.assertRaises(Exception):
            tool.clean(args)
        self.assertTrue(self.archive.exists())
        shutil.copytree(self.dist, backup, dirs_exist_ok=True)
        tool.clean(args)
        self.assertEqual(list(self.dist.iterdir()), [])
        self.assertTrue((backup / 'site.zip').exists())

    def test_cleanup_rejects_symlink_and_internal_backup(self):
        args = argparse.Namespace(all=True, apply=True, backup_dir=self.dist)
        with self.assertRaises(Exception):
            tool.clean(args)
        link = self.dist / 'linked'
        link.symlink_to(self.root / 'stage', target_is_directory=True)
        with self.assertRaises(Exception):
            tool.clean(argparse.Namespace(all=False, apply=True))
        self.assertTrue(self.archive.exists())

    def test_checksum_mismatch_and_duplicate_members(self):
        bad = self.root / 'bad.zip'
        with ZipFile(self.archive) as src, ZipFile(bad, 'w') as dst:
            for item in src.infolist():
                data = src.read(item)
                dst.writestr(item, b'changed' if item.filename.endswith('core.zip') else data)
        with self.assertRaisesRegex(ValueError, 'checksum'):
            tool.inspect_archive(bad)
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter('ignore', UserWarning)
            with ZipFile(bad, 'w') as dst:
                dst.writestr('api-contract-kit/file', b'a')
                dst.writestr('api-contract-kit/file', b'b')
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            tool.inspect_archive(bad)

    def test_core_payload_validation_checks_inventory_manifest_and_duplicates(self):
        expected = self.root / 'expected-core.zip'
        published = self.root / 'published-core.zip'
        payload = {'api-contract-kit/README.md': b'source',
                   'api-contract-kit/manifest.json': b'{"files": {}}'}
        with ZipFile(expected, 'w') as z:
            for name, data in payload.items():
                z.writestr(name, data)
        with ZipFile(published, 'w') as z:
            for name, data in reversed(list(payload.items())):
                z.writestr(name, data)
            z.comment = b'ZIP packaging metadata'
        self.assertTrue(build_site.same_core_contents(expected, published))
        for label, changed in (
            ('missing', {'api-contract-kit/README.md': b'source'}),
            ('extra', {**payload, 'api-contract-kit/extra.md': b'extra'}),
            ('source', {**payload, 'api-contract-kit/README.md': b'changed'}),
            ('manifest', {**payload, 'api-contract-kit/manifest.json': b'{"files":null}'}),
        ):
            with self.subTest(label=label):
                with ZipFile(published, 'w') as z:
                    for name, data in changed.items():
                        z.writestr(name, data)
                self.assertFalse(build_site.same_core_contents(expected, published))
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter('ignore', UserWarning)
            with ZipFile(published, 'w') as z:
                for name, data in payload.items():
                    z.writestr(name, data)
                z.writestr('api-contract-kit/README.md', b'source')
        self.assertFalse(build_site.same_core_contents(expected, published))

    def test_build_from_record_after_dist_removal_and_reject_changed_core(self):
        self.exercise_recovery()

    def test_recovery_preserves_original_core_with_different_zip_metadata(self):
        self.exercise_recovery(alternate_metadata=True)

    def exercise_recovery(self, alternate_metadata=False):
        origin = Path(__file__).resolve().parents[1]
        workspace = self.root / 'workspace'
        workspace.mkdir()
        for name in ('scripts', 'skills'):
            shutil.copytree(origin / name, workspace / name)
        create_profile(workspace / "profiles/fiction-api", "fiction-api")
        def run(*args):
            return subprocess.run([sys.executable, '-B', *map(str, args)], cwd=workspace,
                                  capture_output=True, text=True, timeout=30)
        packager = workspace / 'scripts/package_skill.py'
        original_script = packager.read_text()
        if alternate_metadata:
            from zipfile import ZipInfo
            other_system = 0 if ZipInfo().create_system == 3 else 3
            # Simulate an original release packaged on the other platform.
            packager.write_text(original_script.replace(
                'info.external_attr =', f'info.create_system = {other_system}\n            info.external_attr =').replace(
                'manifest.external_attr =', f'manifest.create_system = {other_system}\n        manifest.external_attr ='))
        self.assertEqual(run('scripts/package_skill.py').returncode, 0)
        original_core = next((workspace / 'dist' / tool.pkg.version).glob('*.zip')).read_bytes()
        packager.write_text(original_script)
        if alternate_metadata:
            self.assertEqual(run('scripts/package_skill.py', '--candidate').returncode, 0)
            rebuilt = next((workspace / 'dist').glob('*-preview-*/*.zip')).read_bytes()
            self.assertNotEqual(original_core, rebuilt)
            import io
            with ZipFile(io.BytesIO(original_core)) as a, ZipFile(io.BytesIO(rebuilt)) as b:
                self.assertEqual({n: a.read(n) for n in a.namelist()},
                                 {n: b.read(n) for n in b.namelist()})
        result = run('scripts/build_site.py', '--initial', '--profile-dir', 'profiles/fiction-api')
        self.assertEqual(result.returncode, 0, result.stderr)
        archive = next((workspace / 'dist').glob('*-site-*.zip'))
        saved = self.root / archive.name
        saved.write_bytes(archive.read_bytes())
        result = run('scripts/release_tool.py', 'record', '--id', 'test-baseline',
                     '--archive', saved, '--legacy')
        self.assertEqual(result.returncode, 0, result.stderr)
        shutil.rmtree(workspace / 'dist')
        args = ('scripts/build_site.py', '--previous-release', 'releases/test-baseline.json',
                '--previous-zip', saved, '--profile-dir', 'profiles/fiction-api')
        result = run(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((workspace / 'dist' / saved.name).read_bytes(), saved.read_bytes())
        self.assertEqual(next((workspace / 'dist' / tool.pkg.version).glob('*.zip')).read_bytes(), original_core)
        source = workspace / 'skills/api-contract-kit/references/consumer.md'
        source.write_bytes(source.read_bytes() + b'\nChanged without a version bump\n')
        result = run(*args)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Bump VERSION', result.stderr)
        shutil.rmtree(workspace / 'dist')
        result = run(*args)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Bump VERSION', result.stderr)


if __name__ == '__main__':
    unittest.main()
