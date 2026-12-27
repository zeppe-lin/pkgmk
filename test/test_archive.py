"""Exercise pkgmk's archive publication and cache contract in an isolated recipe."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


PKGMK = Path(os.environ.get(
    "PKGMK_TEST_SCRIPT", Path(__file__).resolve().parents[1] / "src/pkgmk.in"
)).resolve()


@unittest.skipUnless(shutil.which("bsdtar") and shutil.which("pkginfo"),
                     "requires bsdtar and pkginfo")
class ArchiveTests(unittest.TestCase):
    """Use real archives and footprints; inject failures only where needed."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="pkgmk-test-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.recipe = self.root / "module"
        self.cache = self.root / "packages"
        self.bin = self.root / "bin"
        for directory in (self.recipe, self.cache, self.bin):
            directory.mkdir()
        self.target = self.cache / "module#1-1.pkg.tar.gz"
        self.rejected = self.cache / (self.target.name + ".rejected")
        self.footprint = self.recipe / ".footprint"
        self.layout = self.recipe / "layout"
        self.builds = self.recipe / "builds"
        self.layout.write_text("5.40\n")
        (self.recipe / "Pkgfile").write_text('''name=module
version=1
release=1
source=""
build() {
    printf x >> "$PKGMK_ROOT/builds"
    [ "${FAIL_BUILD:-no}" != yes ] || return 42
    v=$(cat "$PKGMK_ROOT/layout")
    d="$PKG/usr/lib/perl5/site_perl/$v/File/ShareDir"
    mkdir -p "$d"
    printf 'module\n' > "$d/Install.pm"
}
''')
        self.config = self.root / "pkgmk.conf"
        self.config.write_text(f'''PKGMK_SOURCE_DIR="{self.recipe}"
PKGMK_PACKAGE_DIR="{self.cache}"
PKGMK_WORK_DIR="{self.root / 'work'}"
''')
        self.env = dict(os.environ, PATH=str(self.bin) + ":" + os.environ["PATH"])

    def run_pkgmk(self, *args, status=0, **env):
        result = subprocess.run(
            ["sh", str(PKGMK), "-cf", str(self.config), "-im", "-ns", *args],
            cwd=self.recipe, env=dict(self.env, **env), text=True,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30,
        )
        self.assertEqual(result.returncode, status, result.stdout)
        self.assertFalse(list(self.cache.glob(".pkgmk.*")), result.stdout)
        self.assertFalse(list(self.recipe.glob(".footprint.*")), result.stdout)
        return result.stdout

    def paths(self, archive=None):
        return subprocess.check_output(
            ["bsdtar", "-tf", str(archive or self.target)], text=True
        )

    def wrap(self, name, body):
        path = self.bin / name
        path.write_text("#!/bin/sh\n" + body + "\n")
        path.chmod(0o755)
        return path

    def test_success_and_cache_hit(self):
        """A valid package is published and later reused without a build."""
        self.run_pkgmk()
        self.assertIn("/5.40/", self.paths())
        self.assertTrue(self.footprint.is_file())
        original = self.target.read_bytes()
        self.run_pkgmk()
        self.assertEqual(self.builds.read_text(), "x")
        self.assertEqual(self.target.read_bytes(), original)

    def test_compression_override(self):
        """Both option forms override the configured mode for one run."""
        config = self.config.read_text() + 'PKGMK_COMPRESSION_MODE="bz2"\n'
        self.config.write_text(config)
        for args, mode, signature in [
            (("--compression-mode", "xz"), "xz", b"\xfd7zXZ\x00"),
            (("--compression-mode=gz",), "gz", b"\x1f\x8b"),
            ((), "bz2", b"BZh"),
        ]:
            with self.subTest(mode=mode):
                self.run_pkgmk(*args)
                archive = self.target.with_suffix("." + mode)
                self.assertTrue(archive.read_bytes().startswith(signature))
                self.assertIn("/5.40/", self.paths(archive))
        self.assertEqual(self.config.read_text(), config)

    def test_invalid_compression_override(self):
        for args in [("--compression-mode",), ("--compression-mode=",),
                     ("--compression-mode", "zip")]:
            with self.subTest(args=args):
                self.run_pkgmk(*args, status=1)
        self.assertFalse(self.builds.exists())

    def test_failed_footprint_is_not_installable(self):
        """A failed footprint cannot become a successful next invocation."""
        self.run_pkgmk()
        self.target.unlink()
        self.layout.write_text("5.38\n")
        for _ in range(2):
            self.run_pkgmk(status=7)
            self.assertFalse(self.target.exists())
            self.assertIn("/5.38/", self.paths(self.rejected))
        self.layout.write_text("5.40\n")
        self.run_pkgmk()
        self.assertIn("/5.40/", self.paths())
        self.assertFalse(self.rejected.exists())

    def test_legacy_cache_rebuilt(self):
        """Reproduce the stale Perl archive without changing Pkgfile mtime."""
        self.run_pkgmk()
        self.layout.write_text("5.38\n")
        self.run_pkgmk("-f", "-if")
        self.assertIn("/5.38/", self.paths())
        self.layout.write_text("5.40\n")
        self.assertIn("is not up to date", self.run_pkgmk("-utd"))
        self.run_pkgmk()
        self.assertIn("/5.40/", self.paths())
        self.assertEqual(self.builds.read_text(), "xxx")

    def test_explicit_acceptance(self):
        """-uf still accepts the last rejected build, but only explicitly."""
        self.run_pkgmk()
        old = self.target.read_bytes()
        self.layout.write_text("5.38\n")
        self.run_pkgmk("-f", status=7)
        self.assertEqual(self.target.read_bytes(), old)
        candidate = (self.rejected.read_bytes(), self.rejected.stat().st_mtime_ns)
        self.run_pkgmk("-uf")
        self.assertEqual((self.target.read_bytes(), self.target.stat().st_mtime_ns),
                         candidate)
        self.assertIn("/5.38/", self.paths())
        self.assertIn("/5.38/", self.footprint.read_text())
        self.assertFalse(self.rejected.exists())
        self.run_pkgmk()
        self.assertEqual(self.builds.read_text(), "xx")

    def test_accept_new_version_without_rebuilding(self):
        """A version bump may be accepted even when no published target exists."""
        self.run_pkgmk()
        recipe = self.recipe / "Pkgfile"
        recipe.write_text(recipe.read_text().replace("version=1", "version=2"))
        self.target = self.cache / "module#2-1.pkg.tar.gz"
        self.rejected = self.cache / (self.target.name + ".rejected")
        self.layout.write_text("5.38\n")
        self.run_pkgmk(status=7)
        self.assertFalse(self.target.exists())
        candidate = (self.rejected.read_bytes(), self.rejected.stat().st_mtime_ns)
        # Editing the manifest itself must not invalidate a completed build.
        self.footprint.write_text(self.footprint.read_text().replace("5.40", "5.38"))
        self.run_pkgmk("-uf")
        self.assertEqual((self.target.read_bytes(), self.target.stat().st_mtime_ns),
                         candidate)
        self.assertFalse(self.rejected.exists())
        self.run_pkgmk()
        self.assertEqual(self.builds.read_text(), "xx")

    def test_refresh_published_footprint_without_rebuilding(self):
        """-uf may regenerate a manifest for an unchanged published archive."""
        self.run_pkgmk()
        original = (self.target.read_bytes(), self.target.stat().st_mtime_ns)
        expected = self.footprint.read_bytes()
        self.footprint.unlink()
        self.run_pkgmk("-uf")
        self.assertEqual(self.footprint.read_bytes(), expected)
        self.assertEqual((self.target.read_bytes(), self.target.stat().st_mtime_ns),
                         original)
        self.run_pkgmk()
        self.assertEqual(self.builds.read_text(), "x")

    def assert_stale_acceptance(self, archive, changed_input, *, equal=False):
        """Reject before changing either archive, manifest, or build count.

        Control mtimes explicitly rather than relying on filesystem resolution
        or sleeps. A newer published archive must not mask a stale candidate.
        """
        stamp = 1_700_000_000_000_000_000
        recipe = self.recipe / "Pkgfile"
        os.utime(recipe, ns=(stamp - 2_000_000_000,) * 2)
        os.utime(archive, ns=(stamp, stamp))
        changed_stamp = stamp if equal else stamp + 1_000_000_000
        os.utime(changed_input, ns=(changed_stamp, changed_stamp))
        if archive != self.target and self.target.exists():
            os.utime(self.target, ns=(stamp + 2_000_000_000,) * 2)
        paths = (self.target, self.rejected, self.footprint, self.builds)
        def snapshot():
            return [(p.read_bytes(), p.stat().st_mtime_ns) if p.exists() else None
                    for p in paths]
        before = snapshot()
        out = self.run_pkgmk("-uf", status=1)
        self.assertIn("is not up to date", out)
        self.assertEqual(snapshot(), before)

    def test_reject_stale_candidate_after_recipe_edit(self):
        """Do not accept a rejected archive after Pkgfile has been changed."""
        self.run_pkgmk()
        self.layout.write_text("5.38\n")
        self.run_pkgmk("-f", status=7)
        recipe = self.recipe / "Pkgfile"
        with recipe.open("a") as f:
            f.write("\n# recipe changed after build\n")
        self.assert_stale_acceptance(self.rejected, recipe)
        self.target.unlink()
        self.assert_stale_acceptance(self.rejected, recipe)
        self.run_pkgmk(status=7)
        self.run_pkgmk("-uf")
        self.assertFalse(self.rejected.exists())
        self.assertEqual(self.builds.read_text(), "xxx")

    def test_reject_stale_published_archive(self):
        """Without a rejected archive, -uf must still reject stale output."""
        self.run_pkgmk()
        recipe = self.recipe / "Pkgfile"
        with recipe.open("a") as f:
            f.write("\n# recipe changed after build\n")
        self.assert_stale_acceptance(self.target, recipe, equal=True)
        self.assert_stale_acceptance(self.target, recipe)

    def check_candidate_after_source_edit(self, filename):
        """Check source timestamps, including resolved download-cache paths."""
        recipe = self.recipe / "Pkgfile"
        recipe.write_text(recipe.read_text().replace(
            'source=""', 'source="patch.txt https://example.invalid/dist.txt"'))
        local = self.recipe / "patch.txt"
        remote = self.recipe / "dist.txt"
        for path in (local, remote):
            path.write_text("original\n")
        self.run_pkgmk()
        self.layout.write_text("5.38\n")
        self.run_pkgmk("-f", status=7)
        changed = self.recipe / filename
        changed.write_text("changed\n")
        other = remote if changed == local else local
        os.utime(other, ns=(1_699_999_999_000_000_000,) * 2)
        self.assert_stale_acceptance(self.rejected, changed)

    def test_reject_candidate_after_local_source_edit(self):
        """An edited local patch makes the previous build stale."""
        self.check_candidate_after_source_edit("patch.txt")

    def test_reject_candidate_after_cached_source_edit(self):
        """A changed downloaded source also makes the previous build stale."""
        self.check_candidate_after_source_edit("dist.txt")

    def test_failed_forced_build_preserves_previous_archive(self):
        """A build-function failure cannot damage a previously good archive."""
        self.run_pkgmk()
        original = (self.target.read_bytes(), self.target.stat().st_mtime_ns)
        self.run_pkgmk("-f", status=8, FAIL_BUILD="yes")
        self.assertEqual((self.target.read_bytes(), self.target.stat().st_mtime_ns), original)

    def test_archive_creation_failure(self):
        """An archiver that writes partial output then fails cannot publish it."""
        self.run_pkgmk()
        old = self.target.read_bytes()
        real = shutil.which("bsdtar")
        self.wrap("bsdtar", f'''for arg do
    if [ "$arg" = -c ]; then
        while [ "$1" != -f ]; do shift; done
        printf partial > "$2"
        exit 1
    fi
done
exec "{real}" "$@"''')
        self.run_pkgmk("-f", status=8)
        self.assertEqual(self.target.read_bytes(), old)
        self.target.unlink()
        self.run_pkgmk(status=8)
        self.assertFalse(self.target.exists())

    def test_validator_failure(self):
        """A failed footprint command or diff must not be treated as equality."""
        self.run_pkgmk()
        old = self.target.read_bytes()
        self.wrap("pkginfo", 'exit 1')
        self.run_pkgmk("-f", status=7)
        self.assertEqual(self.target.read_bytes(), old)
        self.assertFalse(self.rejected.exists())
        (self.bin / "pkginfo").unlink()
        self.wrap("diff", 'exit 2')
        self.run_pkgmk("-f", status=7)
        self.assertEqual(self.target.read_bytes(), old)
        self.assertFalse(self.rejected.exists())

    def test_interruption(self):
        """A signal during archive creation cleans staging, not the old cache."""
        self.run_pkgmk()
        old = self.target.read_bytes()
        real = shutil.which("bsdtar")
        self.wrap("bsdtar", f'''for arg do
    if [ "$arg" = -c ]; then
        while [ "$1" != -f ]; do shift; done
        printf partial > "$2"
        kill -TERM "$PPID"
        exit 1
    fi
done
exec "{real}" "$@"''')
        self.run_pkgmk("-f", status=130)
        self.assertEqual(self.target.read_bytes(), old)

    def test_corrupt_cache(self):
        """A file with the correct name and fresh mtime is not necessarily a package."""
        self.run_pkgmk()
        self.target.write_bytes(b"not an archive\n")
        self.run_pkgmk()
        self.assertIn("/5.40/", self.paths())

    def test_clean_removes_rejected_archive(self):
        """The explicit clean operation removes both forms of build output."""
        self.run_pkgmk()
        self.layout.write_text("5.38\n")
        self.run_pkgmk("-f", status=7)
        self.run_pkgmk("-c")
        self.assertFalse(self.target.exists())
        self.assertFalse(self.rejected.exists())


if __name__ == "__main__":
    unittest.main()
