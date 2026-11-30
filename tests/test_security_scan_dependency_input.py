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


MATRIX_PYTHON = "${{ matrix.python-version }}"
INSTALL_STEP = ("ci.yml", "test", "Install dependencies")
# Anything that could install or steer Python packages. Outside INSTALL_STEP none of it may appear.
PACKAGE_TOOL = re.compile(r"\b(pip3?(\.[0-9]+)?|pipx|uv|poetry|conda|PIP_[A-Z_]+)\b", re.IGNORECASE)
WORKFLOWS = {
    path.name: yaml.safe_load(path.read_text())
    for path in sorted((ROOT / ".github" / "workflows").iterdir())
    if path.suffix in (".yml", ".yaml")
}


def _commands(script):
    """The commands of a run script: continuations joined, comments and blank lines dropped."""
    joined = re.sub(r"\\\n\s*", " ", script)
    lines = [" ".join(line.split()) for line in joined.splitlines()]
    return [line for line in lines if line and not line.startswith("#")]


def _expected_install_commands(version):
    pin = PIN_FILES[version]
    return [
        "python -m pip install --upgrade pip",
        f'pip install -c {pin} --build-constraint {pin} -e ".[{",".join(EXTRAS)}]"',
    ]


def _strings(node):
    """Every key and scalar in a parsed YAML value, one per string (never a repr, which hides newlines)."""
    if isinstance(node, dict):
        for key, value in node.items():
            yield from _strings(key)
            yield from _strings(value)
    elif isinstance(node, (list, tuple)):
        for item in node:
            yield from _strings(item)
    else:
        yield str(node)


def _mentions_package_tool(node):
    return any(PACKAGE_TOOL.search(text) for text in _strings(node))


def _unaudited_installers(workflows):
    """Where a workflow could install Python packages without going through INSTALL_STEP.

    The audited install is pinned as exact text rather than discovered inside shell, so there is no
    parser to bypass. Reported: any other mention of a package tool (in a script, an env value, a
    `with` input), any `defaults` block (it can move the audited step's shell or working directory),
    any setting on the audited step beyond its name and run, and any step or job
    that runs code this test cannot read (a local action, a reusable workflow, a remote action
    outside the GitHub-owned `actions/` namespace).
    """
    found = []
    for workflow, document in workflows.items():
        if _mentions_package_tool(document.get("env", "")):
            found.append(f"{workflow}: top-level env")
        if "defaults" in document:  # run.shell / run.working-directory reach the audited step
            found.append(f"{workflow}: top-level defaults")
        for name, job in document["jobs"].items():
            if "uses" in job:
                found.append(f"{workflow}:{name}: reusable workflow {job['uses']}")
            if "defaults" in job:
                found.append(f"{workflow}:{name}: job defaults")
            for key in ("env", "container", "services"):
                if _mentions_package_tool(job.get(key, "")):
                    found.append(f"{workflow}:{name}: job {key}")
            for step in job.get("steps", []):
                where = f"{workflow}:{name}:{step.get('name', step.get('uses', '?'))}"
                uses = str(step.get("uses", ""))
                if uses and not uses.startswith("actions/"):
                    found.append(f"{where}: unreviewed action {uses}")
                if (workflow, name, step.get("name")) == INSTALL_STEP:
                    if set(step) != {"name", "run"}:
                        found.append(f"{where}: audited step carries {sorted(set(step) - {'name', 'run'})}")
                elif _mentions_package_tool(step):
                    found.append(f"{where}: mentions a package tool")
    return found


def _one_step_workflow(step):
    return {"a.yml": {"jobs": {"test": {"steps": [step]}}}}


def test_unaudited_installers_are_found_in_any_shape():
    assert _unaudited_installers(_one_step_workflow({"name": "x", "run": "echo hi"})) == []
    assert _unaudited_installers(_one_step_workflow({"uses": "actions/checkout@v7", "with": {"submodules": True}})) == []
    for step in (
        {"name": "x", "run": "pip3.12 install requests"},
        {"name": "x", "run": "echo preparing\npip3.12 install requests"},
        {"name": "x", "run": "echo preparing\npython -m pip install -r extra.txt"},
        {"name": "x", "run": "uv pip install requests"},
        {"name": "x", "run": "bash scripts/install.sh", "env": {"PIP_INDEX_URL": "https://example.invalid"}},
        {"name": "x", "uses": "./.github/actions/install-extra"},
        {"name": "x", "uses": "py-actions/py-dependency-install@v4", "with": {"path": "extra.txt"}},
        {"name": "x", "uses": "actions/setup-python@v7", "with": {"pip-install": "requests"}},
    ):
        assert _unaudited_installers(_one_step_workflow(step)), step
    assert _unaudited_installers({"a.yml": {"jobs": {"test": {"uses": "./.github/workflows/x.yml"}}}})
    assert _unaudited_installers({"a.yml": {"env": {"PIP_CONSTRAINT": ""}, "jobs": {}}})


def test_the_audited_step_may_carry_nothing_but_its_name_and_script():
    # PIP_REQUIREMENT, PIP_INDEX_URL and friends in step env, or a shell or working-directory
    # override, would change what the exact-text install does without changing its text.
    name = INSTALL_STEP[2]
    workflow = {INSTALL_STEP[0]: {"jobs": {INSTALL_STEP[1]: {"steps": [{"name": name, "run": "echo hi"}]}}}}
    assert _unaudited_installers(workflow) == []
    for extra in ({"env": {"PIP_REQUIREMENT": "extra.txt"}}, {"shell": "bash"}, {"working-directory": "sub"}):
        workflow[INSTALL_STEP[0]]["jobs"][INSTALL_STEP[1]]["steps"][0] = {"name": name, "run": "echo hi", **extra}
        assert _unaudited_installers(workflow), extra
    workflow[INSTALL_STEP[0]]["jobs"][INSTALL_STEP[1]]["steps"][0] = {"name": name, "run": "echo hi"}
    defaults = {"run": {"working-directory": "alternate"}}
    for scope in (workflow[INSTALL_STEP[0]], workflow[INSTALL_STEP[0]]["jobs"][INSTALL_STEP[1]]):
        scope["defaults"] = defaults
        assert _unaudited_installers(workflow), scope
        del scope["defaults"]


def test_ci_installs_only_through_the_audited_step_with_the_pins_as_constraints():
    # Without -c the pins are only an audited snapshot: CI would resolve fresh versions from
    # pyproject ranges and the lane could report `passed` on a set CI never installs. -c does not
    # reach pip's isolated build environment (setuptools, setuptools-scm run there), so the same
    # file is also passed as --build-constraint. The install step is pinned as exact text for every
    # matrix Python, and nothing else in any workflow may install packages (see _unaudited_installers).
    workflow, job_name, step_name = INSTALL_STEP
    job = WORKFLOWS[workflow]["jobs"][job_name]
    assert job["strategy"]["matrix"]["python-version"], "no python-version matrix"
    steps = [step for step in job["steps"] if step.get("name") == step_name]
    assert len(steps) == 1, f"{workflow}:{job_name} needs exactly one step named {step_name!r}"
    for version, pin in PIN_FILES.items():
        assert (ROOT / pin).is_file(), f"no pin file {pin}"
        script = steps[0]["run"].replace(MATRIX_PYTHON, version)
        assert _commands(script) == _expected_install_commands(version), (
            f"{step_name}: install must be exactly {_expected_install_commands(version)} (change this test "
            "together with the step, keeping -c and --build-constraint on the pin file)"
        )
    assert not _unaudited_installers(WORKFLOWS)


def test_install_commands_ignore_comments_and_join_continuations():
    script = "# pip install nothing\npython -m pip install --upgrade pip\n\npip install -c a \\\n  --build-constraint a\n"
    assert _commands(script) == ["python -m pip install --upgrade pip", "pip install -c a --build-constraint a"]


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
