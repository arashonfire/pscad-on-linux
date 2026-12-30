"""Exercise the installer's prerequisite step against mocked distributions.

The step's functions are cut out of install-pscad.sh and run with PATH holding
nothing but stub commands, so the package managers, the tools already
"installed" and sudo are all under the test's control, and nothing on the host
running the tests (its own pacman or apt, say) can leak in.
"""

from pathlib import Path
import os
import shutil
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "install-pscad.sh"
SECTION = SCRIPT.read_text().split("\ndetect_pkg_manager() {", 1)[1]
SECTION = "detect_pkg_manager() {" + SECTION.split('\nif [ "$SKIP_DEPS" -eq 0 ]; then', 1)[0]
SECTION = SECTION.replace("/etc/os-release", "$OS_RELEASE")

HARNESS = r'''
set -euo pipefail
info() { echo "info: $*"; }
warn() { echo "warning: $*" >&2; }
die() { echo "error: $*" >&2; exit 1; }
PKG_MANAGER=$(detect_pkg_manager)
echo "detected: ${PKG_MANAGER}"
[ -z "$PKG_MANAGER" ] || install_deps "$PKG_MANAGER"
'''

# A stub logs its name and arguments, then fails if that command line starts
# with one of the lines in FAIL, and succeeds otherwise.
STUB = '''#!/bin/sh
cmd="${0##*/} $*"
echo "$cmd" >> "$CALLS"
printf '%s\\n' "$FAIL" | while IFS= read -r f; do
    if [ -n "$f" ]; then case "$cmd" in "$f"*) exit 1 ;; esac; fi
done || exit 1
exit 0
'''

TOOLS = ("wine", "winetricks", "curl", "gcc", "python3")


class DepsStep(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="pscad-deps-test-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.calls = self.root / "calls"
        self.harness = self.root / "step.sh"
        self.harness.write_text(SECTION + "\n" + HARNESS)

    def stub(self, *names, body=STUB):
        for name in names:
            path = self.bin / name
            path.write_text(body)
            path.chmod(0o755)

    def run_step(self, os_id, like="", managers=(), have=(), uid=1000,
                 wine32=False, winetricks_pkg=True, fail="", success=True):
        (self.root / "os-release").write_text(
            f'NAME="Test"\nID={os_id}\nID_LIKE="{like}"\n' if os_id else "")
        self.stub(*managers, *have)
        if "apt-get" in managers:
            self.stub("dpkg")
            status = "install ok installed" if wine32 else "unknown ok not-installed"
            self.stub("dpkg-query", body=f"#!/bin/sh\nprintf '%s' '{status}'\n")
            candidate = "20250102-1" if winetricks_pkg else "(none)"
            self.stub("apt-cache", body=f"#!/bin/sh\necho 'winetricks:'\necho '  Candidate: {candidate}'\n")
        if not winetricks_pkg:
            fail = "\n".join(filter(None, [fail, "pacman -Si winetricks", "dnf -q info winetricks",
                                            "zypper --non-interactive --quiet search"]))
        self.stub("install", "rm")
        # The real sed, which pkg_available uses to read apt-cache's answer.
        if not (self.bin / "sed").exists():
            (self.bin / "sed").symlink_to(shutil.which("sed"))
        self.stub("id", body=f"#!/bin/sh\necho {uid}\n")
        self.stub("sudo", body='#!/bin/sh\necho "sudo $*" >> "$CALLS"\nexec "$@"\n')
        env = {"PATH": str(self.bin), "CALLS": str(self.calls), "FAIL": fail,
               "OS_RELEASE": str(self.root / "os-release"), "HOME": str(self.root)}
        result = subprocess.run(["/bin/bash", str(self.harness)], env=env,
                                text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)
        return result

    def installs(self):
        """The calls made through sudo, i.e. the package manager commands."""
        if not self.calls.exists():
            return []
        return [l[5:] for l in self.calls.read_text().splitlines() if l.startswith("sudo ")]

    def assertDetected(self, result, manager):
        self.assertIn(f"detected: {manager}\n", result.stdout)

    # --- choosing the package manager ------------------------------------

    def test_detection_follows_os_release(self):
        cases = [
            ("ubuntu", "debian", "apt"),
            ("linuxmint", "ubuntu debian", "apt"),
            ("debian", "", "apt"),
            ("arch", "", "pacman"),
            ("cachyos", "arch", "pacman"),
            ("endeavouros", "arch", "pacman"),
            ("fedora", "", "dnf"),
            ("nobara", "fedora", "dnf"),
            ("rocky", "rhel centos fedora", "dnf"),
            ("opensuse-tumbleweed", "suse opensuse", "zypper"),
            ("opensuse-leap", "suse opensuse", "zypper"),
        ]
        # Every manager is "installed", so only os-release can decide.
        managers = ("apt-get", "pacman", "dnf", "zypper")
        for os_id, like, expected in cases:
            with self.subTest(os_id=os_id):
                result = self.run_step(os_id, like, managers=managers, have=TOOLS, wine32=True)
                self.assertDetected(result, expected)

    def test_unknown_distribution_falls_back_to_installed_manager(self):
        result = self.run_step("void", managers=("zypper",), have=TOOLS)
        self.assertDetected(result, "zypper")

    def test_missing_os_release_falls_back_to_installed_manager(self):
        result = self.run_step("", managers=("dnf",), have=TOOLS)
        self.assertDetected(result, "dnf")

    def test_os_release_without_its_manager_falls_back(self):
        # Says Ubuntu, but only pacman is there: trust what can actually run.
        result = self.run_step("ubuntu", "debian", managers=("pacman",), have=TOOLS)
        self.assertDetected(result, "pacman")

    def test_no_manager_installs_nothing(self):
        result = self.run_step("void", have=())
        self.assertDetected(result, "")
        self.assertEqual(self.installs(), [])

    # --- what each manager is asked for ----------------------------------

    def test_apt_installs_everything_with_i386(self):
        self.run_step("ubuntu", "debian", managers=("apt-get",))
        self.assertEqual(self.installs(), [
            "dpkg --add-architecture i386",
            "apt-get update",
            "apt-get install -y wine wine64 curl gcc python3 wine32 winetricks",
        ])

    def test_apt_adds_missing_wine32_alone(self):
        self.run_step("ubuntu", "debian", managers=("apt-get",), have=TOOLS)
        self.assertEqual(self.installs()[-1], "apt-get install -y wine32")

    def test_apt_with_everything_present_does_nothing(self):
        result = self.run_step("ubuntu", "debian", managers=("apt-get",), have=TOOLS, wine32=True)
        self.assertEqual(self.installs(), [])
        self.assertIn("already installed", result.stdout)

    def test_pacman_uses_python_and_no_refresh(self):
        self.run_step("cachyos", "arch", managers=("pacman",))
        self.assertEqual(self.installs(), [
            "pacman -S --needed --noconfirm wine curl gcc python winetricks",
        ])

    def test_existing_wine_is_kept(self):
        # e.g. wine-cachyos already provides wine.
        self.run_step("cachyos", "arch", managers=("pacman",), have=("wine",))
        self.assertEqual(self.installs(), [
            "pacman -S --needed --noconfirm curl gcc python winetricks",
        ])

    def test_dnf(self):
        self.run_step("fedora", managers=("dnf",), have=("curl",))
        self.assertEqual(self.installs(), [
            "dnf -q info winetricks",
            "dnf install -y wine gcc python3 winetricks",
        ])

    def test_zypper_tries_32bit_separately(self):
        self.run_step("opensuse-tumbleweed", "suse opensuse", managers=("zypper",))
        self.assertEqual(self.installs(), [
            "zypper --non-interactive install wine curl gcc python3 winetricks",
            "zypper --non-interactive install wine-32bit",
        ])

    def test_zypper_32bit_failure_is_only_a_warning(self):
        result = self.run_step("opensuse-tumbleweed", "suse opensuse", managers=("zypper",),
                               fail="zypper --non-interactive install wine-32bit")
        self.assertEqual(len(self.installs()), 2)
        self.assertIn("Could not install wine-32bit", result.stderr)

    # --- no winetricks package: upstream's script instead -----------------

    def test_debian_without_contrib_fetches_upstream_winetricks(self):
        self.run_step("debian", managers=("apt-get",), have=("curl",), winetricks_pkg=False)
        self.assertEqual(self.installs()[:3], [
            "dpkg --add-architecture i386",
            "apt-get update",
            "apt-get install -y wine wine64 gcc python3 wine32 cabextract unzip",
        ])
        calls = self.calls.read_text()
        self.assertIn("curl -fsSL --retry 3 -o /tmp/winetricks.", calls)
        self.assertIn("raw.githubusercontent.com/Winetricks/winetricks/master/src/winetricks", calls)
        self.assertRegex(self.installs()[-1],
                         r"^install -m 0755 /tmp/winetricks\.\d+ /usr/local/bin/winetricks$")

    def test_rhel_without_epel_fetches_upstream_winetricks(self):
        self.run_step("rocky", "rhel centos fedora", managers=("dnf",),
                      have=TOOLS[:1] + TOOLS[2:], winetricks_pkg=False)
        self.assertEqual(self.installs()[:2], [
            "dnf -q info winetricks",
            "dnf install -y cabextract unzip",
        ])
        self.assertIn("/usr/local/bin/winetricks", self.installs()[-1])

    def test_fallback_skips_cabextract_and_unzip_already_present(self):
        self.run_step("cachyos", "arch", managers=("pacman",),
                      have=TOOLS[:1] + TOOLS[2:] + ("cabextract", "unzip"), winetricks_pkg=False)
        self.assertEqual(len(self.installs()), 1)
        self.assertIn("/usr/local/bin/winetricks", self.installs()[0])

    def test_winetricks_download_failure_stops(self):
        result = self.run_step("debian", managers=("apt-get",), have=TOOLS[:1] + TOOLS[2:],
                               wine32=True, winetricks_pkg=False, fail="curl", success=False)
        self.assertIn("Could not download winetricks", result.stderr)
        self.assertFalse(any("/usr/local/bin" in c for c in self.installs()))

    def test_required_install_failure_stops(self):
        self.run_step("fedora", managers=("dnf",), fail="dnf install", success=False)

    def test_root_does_not_use_sudo(self):
        self.run_step("fedora", managers=("dnf",), uid=0)
        self.assertEqual(self.installs(), [])
        self.assertIn("dnf install -y wine curl gcc python3 winetricks",
                      self.calls.read_text())


if __name__ == "__main__":
    unittest.main()
