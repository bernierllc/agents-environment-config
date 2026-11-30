"""The pinned requirements files are the dependency input the Security Scan lane audits.

pyproject.toml declares ranges, and the scan driver (osv-scanner) reads lockfiles and
requirements*.txt, so the committed pins are what keeps the lane from reporting
`not-applicable` and leaving the real dependency set unaudited.

What is enforced: CI installs with the matching pin file as a pip constraint on every matrix
Python (so the audited set is the installed set), the package NAMES pinned equal the closure
CI installs on that Python (a constraint cannot cover a package the file omits), every direct
dependency's pin satisfies its declared range (a pyproject range the pins no longer meet fails
CI install, the signal to run `scripts/pin-requirements.sh`), and the files cover the CI matrix.
Versions move only when the pins are regenerated, with `scripts/pin-requirements.sh --upgrade`
or a Dependabot bump followed by a re-pin.
"""
import importlib.metadata
import importlib.util
import re
import sys
from pathlib import Path

import pytest
import yaml
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.9 and 3.10
    import tomli as tomllib

ROOT = Path(__file__).resolve().parent.parent
SCAN_PY = ROOT / ".claude" / "skills" / "nevar-security-review" / "templates" / "security-scan" / "scan.py"
CI_WORKFLOW = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())
EXTRAS = ("dev", "org-configs")

# Keep in step with the CI matrix: one file per Python version CI tests.
PIN_FILES = {"3.9": "requirements-ci-py3.9.txt", "3.12": "requirements-ci-py3.12.txt"}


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


def _closure(root, extras, requires=importlib.metadata.requires):
    """Canonical names of every distribution pip installs for root[extras], root excluded.

    Extras accumulate per package until a fixed point: a package first reached bare and later
    requested with an extra (bridge -> shared[feature]) is walked again with that extra.
    """
    root_key = canonicalize_name(root)
    names, active, queue = {root_key: root}, {root_key: set(extras)}, [root_key]
    while queue:
        key = queue.pop()
        for raw in requires(names[key]) or []:
            req = Requirement(raw)
            if req.marker and not any(req.marker.evaluate({"extra": e}) for e in (*active[key], "")):
                continue
            dep = canonicalize_name(req.name)
            names.setdefault(dep, req.name)
            known = active.get(dep)
            if known is None or not set(req.extras) <= known:
                active[dep] = (known or set()) | set(req.extras)
                queue.append(dep)
    return set(active) - {root_key}


def test_closure_follows_extras_requested_after_first_sight_and_ignores_cycles():
    graph = {
        "aec": ["bridge", "shared"],
        "bridge": ["shared[feature]", "aec"],
        "shared": ['extra-only; extra == "feature"', 'never; extra == "other"'],
        "extra-only": [],
    }
    assert _closure("aec", (), graph.__getitem__) == {"bridge", "shared", "extra-only"}


def test_ci_matrix_is_a_plain_python_version_list_covered_by_pin_files():
    # include/exclude would change which Pythons run without the list showing it, so a matrix
    # using them must be handled deliberately rather than silently bypass this check.
    versions = set()
    for job in CI_WORKFLOW["jobs"].values():
        matrix = job.get("strategy", {}).get("matrix", {})
        assert not {"include", "exclude"} & set(matrix), "matrix include/exclude: extend this test to evaluate it"
        versions |= {str(v) for v in matrix.get("python-version", [])}
    assert versions == set(PIN_FILES), f"CI tests {sorted(versions)} but pin files cover {sorted(PIN_FILES)}"


def test_ci_installs_with_the_pin_file_as_a_constraint_on_every_matrix_python():
    # Without -c the pins are only an audited snapshot: CI would resolve fresh versions from
    # pyproject ranges and the lane could report `passed` on a set CI never installs.
    constraint = re.compile(r"-c\s+(requirements-ci-py\$\{\{ matrix\.python-version \}\}\.txt)(?:\s|$)")
    checked = 0
    for name, job in CI_WORKFLOW["jobs"].items():
        versions = {str(v) for v in job.get("strategy", {}).get("matrix", {}).get("python-version", [])}
        if not versions:
            continue
        installs = [
            line
            for step in job["steps"]
            for line in step.get("run", "").splitlines()
            if "pip install" in line and not line.lstrip().startswith("#") and "-e" in line.split()
        ]
        assert installs, f"job {name} installs the package from no `pip install -e` line"
        for line in installs:
            found = constraint.search(line)
            assert found, f"job {name}: {line.strip()!r} lacks -c requirements-ci-py<matrix version>.txt"
            for version in versions:
                path = found.group(1).replace("${{ matrix.python-version }}", version)
                assert path == PIN_FILES[version] and (ROOT / path).is_file(), f"{name}: no pin file {path}"
                checked += 1
    assert checked, "no CI job with a python-version matrix installs the package"


def test_pins_name_exactly_the_packages_ci_installs():
    # Direct-range checks alone pass when a transitive package (cffi, packaging, ...) is dropped
    # from the file, leaving it installed by CI but never audited. Runs on whichever matrix
    # Python executes the suite; the other file is covered by that Python's CI job.
    here = f"{sys.version_info.major}.{sys.version_info.minor}"
    if here not in PIN_FILES:
        pytest.skip(f"no pin file for Python {here}")
    try:
        importlib.metadata.version("aec")
    except importlib.metadata.PackageNotFoundError:
        pytest.skip("aec is not installed; CI installs it with pip install -e")
    pinned = set(_pins(ROOT / PIN_FILES[here]))
    installed = _closure("aec", EXTRAS)
    assert pinned == installed, (
        f"{PIN_FILES[here]} missing {sorted(installed - pinned)}, extra {sorted(pinned - installed)}; "
        "run scripts/pin-requirements.sh"
    )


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
