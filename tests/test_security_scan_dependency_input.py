"""The pinned requirements files are the dependency input the Security Scan lane audits.

pyproject.toml declares ranges, and the scan driver (osv-scanner) reads lockfiles and
requirements*.txt, so the committed pins are what keeps the lane from reporting
`not-applicable` and leaving the real dependency set unaudited.
"""
import importlib.util
import re
import sys
from pathlib import Path

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.9 and 3.10
    import tomli as tomllib

ROOT = Path(__file__).resolve().parent.parent
SCAN_PY = ROOT / ".claude" / "skills" / "nevar-security-review" / "templates" / "security-scan" / "scan.py"
CI_WORKFLOW = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
EXTRAS = ("dev", "org-configs")

# Keep in step with the CI matrix: one file per Python version CI tests.
PIN_FILES = {"3.9": "requirements-ci-py39.txt", "3.12": "requirements-ci-py312.txt"}


def _pins(path):
    pins = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        assert "==" in line and ";" not in line, f"{path.name}: not a marker-free pin: {line!r}"
        name, version = line.split("==")
        pins[canonicalize_name(name)] = Version(version)
    return pins


def _declared(python_version):
    data = tomllib.loads((ROOT / "pyproject.toml").read_text())
    specs = list(data["project"]["dependencies"])
    for extra in EXTRAS:
        specs += data["project"]["optional-dependencies"][extra]
    env = {"python_version": python_version, "extra": ""}
    reqs = [Requirement(s) for s in specs]
    return [r for r in reqs if r.marker is None or r.marker.evaluate(env)]


def test_pin_files_cover_every_python_ci_tests():
    matrix = re.search(r"python-version:\s*\[([^\]]*)\]", CI_WORKFLOW).group(1)
    tested = set(re.findall(r'"([\d.]+)"', matrix))
    assert tested == set(PIN_FILES), f"CI tests {sorted(tested)} but pin files cover {sorted(PIN_FILES)}"


@pytest.mark.parametrize("python_version,filename", PIN_FILES.items())
def test_pins_satisfy_every_declared_dependency(python_version, filename):
    pins = _pins(ROOT / filename)
    for req in _declared(python_version):
        name = canonicalize_name(req.name)
        assert name in pins, f"{filename} does not pin {req.name}; run scripts/pin-requirements.sh"
        assert req.specifier.contains(pins[name], prereleases=True), (
            f"{filename} pins {req.name}=={pins[name]}, outside declared {req.specifier}; "
            "run scripts/pin-requirements.sh"
        )


@pytest.mark.skipif(not SCAN_PY.exists(), reason="skills submodule not populated")
@pytest.mark.parametrize("filename", PIN_FILES.values())
def test_scan_driver_recognises_the_pin_files_as_dependency_input(filename):
    # osv-scanner only reads what the driver's is_dependency_file accepts; a rename that
    # drops "requirements" or ".txt" would silently turn the lane into not-applicable.
    spec = importlib.util.spec_from_file_location("security_scan_driver", SCAN_PY)
    driver = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = driver
    try:
        spec.loader.exec_module(driver)
    finally:
        sys.modules.pop(spec.name, None)
    assert driver.is_dependency_file(filename)
