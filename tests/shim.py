"""Build the startup shim and check each of its three fixes.

The shim is preloaded ahead of tests/fake_resolver.c, which stands in for the
C library's resolver, so the host name and what it resolves to are fixed by
the test rather than by the machine running it.  Python's socket module is
the client: socket.getaddrinfo() goes through getaddrinfo() and
socket.gethostbyname_ex() through gethostbyname_r(), the two entry points
Wine uses.
"""

from pathlib import Path
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest


REPO = Path(__file__).resolve().parents[1]
SHIM = REPO / "fix" / "pscad_shim.c"
FAKE = Path(__file__).resolve().parent / "fake_resolver.c"
LOOPBACK = "127.0.1.1"

CLIENT = r'''
import json, socket, sys
node, flags = sys.argv[1], int(sys.argv[2])
out = {}
try:
    ai = socket.getaddrinfo(node, None, socket.AF_INET, socket.SOCK_STREAM, 0, flags)[0]
    out["canonname"], out["address"] = ai[3], ai[4][0]
except socket.gaierror as e:
    out["gai_error"] = e.errno
try:
    name, aliases, addrs = socket.gethostbyname_ex(node)
    out["h_name"], out["h_addrs"] = name, addrs
except OSError as e:
    out["h_error"] = str(e)
print(json.dumps(out))
'''


def outward_address():
    """What the shim's outward_addr() should come up with, or None offline."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("1.1.1.1", 9))
            addr = s.getsockname()[0]
    except OSError:
        return None
    return None if addr.startswith("127.") else addr


@unittest.skipUnless(shutil.which("gcc"), "gcc is needed to build the shim")
class Shim(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="pscad-shim-test-")
        cls.root = Path(cls.tmp.name)
        cls.shim = cls.root / "pscad_shim.so"
        cls.fake = cls.root / "fake_resolver.so"
        # Exactly the installer's build command, plus -Werror.
        for src, out in ((SHIM, cls.shim), (FAKE, cls.fake)):
            subprocess.run(["gcc", "-shared", "-fPIC", "-O2", "-Wall", "-Werror",
                            "-o", str(out), str(src), "-ldl"], check=True)
        cls.client = cls.root / "client.py"
        cls.client.write_text(CLIENT)
        cls.lan = outward_address()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def lookup(self, node="pscadbox", flags=0, shim=True, **env):
        preload = [str(self.shim)] if shim else []
        preload.append(str(self.fake))
        full_env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("PSCAD_", "FAKE_"))}
        full_env.update(env, LD_PRELOAD=":".join(preload))
        result = subprocess.run([sys.executable, "-I", str(self.client), node, str(flags)],
                                env=full_env, text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout), result.stderr

    def need_lan(self):
        if not self.lan:
            self.skipTest("no non-loopback route to 1.1.1.1")

    def test_embedded_copy_matches_fix_directory(self):
        script = (REPO / "install-pscad.sh").read_text()
        embedded = script.split("<<'SHIM'\n", 1)[1].split("\nSHIM\n", 1)[0] + "\n"
        self.assertEqual(embedded, SHIM.read_text(),
                         "install-pscad.sh and fix/pscad_shim.c have drifted apart")

    def test_fake_resolver_alone_reproduces_the_problems(self):
        # The baseline the fixes are measured against.
        out, _ = self.lookup(shim=False)
        self.assertEqual(out["canonname"], "")
        self.assertEqual(out["address"], LOOPBACK)

    # Fix 1: AI_CANONNAME is always requested.
    def test_canonname_filled_without_ai_canonname(self):
        out, _ = self.lookup("otherhost")
        self.assertEqual(out["canonname"], "otherhost.corp.example")

    def test_null_node_lookup_still_works(self):
        # AI_CANONNAME with a NULL node is EAI_BADFLAGS; the shim must not add it.
        # The fake resolver refuses NULL, so call through to the real libc.
        env = {k: v for k, v in os.environ.items() if not k.startswith("PSCAD_")}
        env["LD_PRELOAD"] = str(self.shim)
        code = ("import socket; print(socket.getaddrinfo(None, 80, socket.AF_INET, "
                "socket.SOCK_STREAM, 0, socket.AI_PASSIVE)[0][4][0])")
        result = subprocess.run([sys.executable, "-I", "-c", code], env=env,
                                text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "0.0.0.0")

    # Fix 2: our own canonical name is cut to the short host name.
    def test_own_canonname_truncated(self):
        out, _ = self.lookup(flags=socket.AI_CANONNAME, PSCAD_KEEP_LOOPBACK="1")
        self.assertEqual(out["canonname"], "pscadbox")

    def test_configured_fqdn_hostname_still_matches(self):
        out, _ = self.lookup(FAKE_HOSTNAME="pscadbox.lan.example", PSCAD_KEEP_LOOPBACK="1")
        self.assertEqual(out["canonname"], "pscadbox")

    def test_keep_fqdn_disables_truncation(self):
        out, _ = self.lookup(PSCAD_KEEP_FQDN="1", PSCAD_KEEP_LOOPBACK="1")
        self.assertEqual(out["canonname"], "pscadbox.corp.example")

    def test_other_hosts_untouched(self):
        out, _ = self.lookup("otherhost")
        self.assertEqual(out["canonname"], "otherhost.corp.example")
        self.assertEqual(out["address"], LOOPBACK)
        self.assertEqual(out["h_addrs"], [LOOPBACK])

    def test_prefix_of_hostname_is_not_ours(self):
        # "pscadbox2" starts with "pscadbox" but is a different machine.
        out, _ = self.lookup("pscadbox2")
        self.assertEqual(out["canonname"], "pscadbox2.corp.example")
        self.assertEqual(out["address"], LOOPBACK)

    # Fix 3: a loopback answer for our own name becomes the LAN address.
    def test_getaddrinfo_loopback_replaced(self):
        self.need_lan()
        out, _ = self.lookup()
        self.assertEqual(out["address"], self.lan)

    def test_gethostbyname_r_loopback_replaced(self):
        self.need_lan()
        out, _ = self.lookup()
        self.assertEqual(out["h_addrs"], [self.lan])

    def test_keep_loopback_disables_replacement(self):
        out, _ = self.lookup(PSCAD_KEEP_LOOPBACK="1")
        self.assertEqual(out["address"], LOOPBACK)
        self.assertEqual(out["h_addrs"], [LOOPBACK])

    def test_lm_server_picks_the_route(self):
        # Routing towards a loopback "server" yields a loopback source address,
        # which the shim refuses to use, so the answer is left alone.
        out, _ = self.lookup(PSCAD_LM_SERVER="127.0.0.1")
        self.assertEqual(out["address"], LOOPBACK)

    def test_non_loopback_answer_untouched(self):
        out, _ = self.lookup(FAKE_ADDR="192.0.2.10")
        self.assertEqual(out["address"], "192.0.2.10")
        self.assertEqual(out["h_addrs"], ["192.0.2.10"])

    def test_debug_traces_both_fixes(self):
        self.need_lan()
        _, err = self.lookup(flags=socket.AI_CANONNAME, PSCAD_SHIM_DEBUG="1")
        self.assertIn("[pscad-shim] canonname pscadbox.corp.example -> pscadbox", err)
        self.assertIn(f"[pscad-shim] address {LOOPBACK} -> {self.lan}", err)
        self.assertIn(f"[pscad-shim] hostent {LOOPBACK} -> {self.lan}", err)


if __name__ == "__main__":
    unittest.main()
