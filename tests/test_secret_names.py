"""secret-names prints names only. Fake doppler/railway binaries on PATH emit a canary value."""
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "secret-names.py"
CANARY = "CANARY-VALUE-DO-NOT-PRINT"


def _fake(bindir: Path, name: str, stdout: str, code: int = 0):
    p = bindir / name
    p.write_text(f"#!/bin/sh\ncat <<'EOF'\n{stdout}\nEOF\necho {CANARY} >&2\nexit {code}\n")
    p.chmod(p.stat().st_mode | stat.S_IEXEC)


def _run(bindir, *args):
    env = {**os.environ, "PATH": f"{bindir}:/usr/bin:/bin"}
    return subprocess.run([sys.executable, "-I", str(SCRIPT), *args], capture_output=True, text=True, env=env)


class SecretNames(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.bin = Path(self.d.name)

    def tearDown(self):
        self.d.cleanup()

    def test_railway_keys_only(self):
        _fake(self.bin, "railway", json.dumps({"B_KEY": CANARY, "A_KEY": CANARY}))
        r = _run(self.bin, "railway", "-s", "svc", "-e", "env")
        self.assertEqual((r.returncode, r.stdout), (0, "A_KEY\nB_KEY\n"))
        self.assertNotIn(CANARY, r.stdout + r.stderr)

    def test_doppler_list_and_object_shapes(self):
        _fake(self.bin, "doppler", json.dumps(["Z", "A"]))
        self.assertEqual(_run(self.bin, "doppler", "-p", "p", "-c", "c").stdout, "A\nZ\n")
        _fake(self.bin, "doppler", json.dumps({"Z": {"computed": CANARY}, "A": {}}))
        r = _run(self.bin, "doppler", "-p", "p", "-c", "c")
        self.assertEqual(r.stdout, "A\nZ\n")
        self.assertNotIn(CANARY, r.stdout + r.stderr)

    def test_cli_failure_withholds_output(self):
        _fake(self.bin, "railway", CANARY, code=3)
        r = _run(self.bin, "railway", "-s", "s", "-e", "e")
        self.assertEqual(r.returncode, 1)
        self.assertNotIn(CANARY, r.stdout + r.stderr)

    def test_non_json_withholds_output(self):
        _fake(self.bin, "railway", f"KEY={CANARY}")
        r = _run(self.bin, "railway", "-s", "s", "-e", "e")
        self.assertEqual(r.returncode, 1)
        self.assertNotIn(CANARY, r.stdout + r.stderr)

    def test_missing_args(self):
        self.assertEqual(_run(self.bin, "railway").returncode, 2)


if __name__ == "__main__":
    unittest.main()
