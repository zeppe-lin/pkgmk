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
        self.run_pkgmk("-uf")
        self.assertIn("/5.38/", self.paths())
        self.assertIn("/5.38/", self.footprint.read_text())
        self.assertFalse(self.rejected.exists())
        self.run_pkgmk()
        self.assertEqual(self.builds.read_text(), "xx")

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
