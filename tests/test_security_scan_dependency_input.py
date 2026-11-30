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
import shlex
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
PUNCTUATION = set(";()<>|&")  # the characters shlex lexes as operators with punctuation_chars=True
PIP_NAMES = ("pip", "pip3")
BOOTSTRAP = (["--upgrade", "pip"], ["-U", "pip"])
WORKFLOWS = {
    path.name: yaml.safe_load(path.read_text()) for path in sorted((ROOT / ".github" / "workflows").glob("*.yml"))
}


def _installs_in(line):
    lexer = shlex.shlex(line, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        words = [*lexer]
    except ValueError as error:
        # A line shlex cannot lex (heredoc prose, an apostrophe) is fine unless it could be pip.
        assert "pip" not in line, f"cannot lex a line that mentions pip ({error}); extend this guard: {line!r}"
        return []
    installs, command = [], []
    for word in [*words, ";"]:
        # shortcut: a quoted ";" or "&&" lexes the same as the operator, so it splits the command;
        # that only hides an argument from a pip install the workflow author wrote on purpose.
        if not set(word) <= PUNCTUATION:  # an operator run such as ";(" or "&&" ends the command
            command.append(word)
            continue
        if any(Path(w).name in PIP_NAMES for w in command):
            if Path(command[0]).name in PIP_NAMES and command[1:2] == ["install"]:
                installs.append(command[2:])
            elif Path(command[0]).name.startswith("python") and command[1:3] == ["-m", "pip"] and command[3:4] == ["install"]:
                installs.append(command[4:])
            else:
                raise AssertionError(f"pip used in a shape this guard does not parse; extend it: {command}")
        command = []
    return installs


def _check_matrix_is_literal(where, matrix):
    # `matrix: ${{ fromJSON(...) }}` is a string only the runner can evaluate.
    assert isinstance(matrix, dict), f"{where}: matrix is not a literal mapping ({matrix!r}); extend this test"
    return matrix


def _pip_installs(script, version):
    """Argument lists of every `pip install` a workflow run script executes for one matrix Python.

    Shell-lexed, so a flag inside a comment or a quoted string is not an argument, and backslash
    continuations are joined. Anything the guard cannot read with confidence fails loudly instead
    of passing: a comment ending in a backslash (the shell ends the comment at the newline, a
    naive join would not), and pip behind a prefix (`env X=1 pip`, `if ...; then pip`) or with
    options before `install`.
    """
    installs, pending = [], ""
    for raw in script.replace(MATRIX_PYTHON, version).splitlines():
        line = pending + raw
        pending = ""
        if raw.endswith("\\"):
            assert "#" not in raw, f"a comment ending in a backslash hides the next line: {raw!r}"
            pending = line[:-1] + " "
        else:
            installs += _installs_in(line)
    return installs + _installs_in(pending)


def test_pip_installs_reads_arguments_not_comments_or_continuations():
    script = (
        'python -m pip install --upgrade pip && pip install -c a.txt \\\n'
        '  --build-constraint a.txt -e ".[dev]" # pip install -c ignored.txt\n'
        "# pip install --upgrade pytest\n"
        "pip3 install requests\n"
    )
    assert _pip_installs(script, "3.9") == [
        ["--upgrade", "pip"],
        ["-c", "a.txt", "--build-constraint", "a.txt", "-e", ".[dev]"],
        ["requests"],
    ]


def test_pip_installs_sees_through_quoting_and_grouped_operators():
    # Each of these is an install the constraint test must be able to reject: a quoted executable
    # name is still pip, and `;(` or `)` ends a command like `;` does instead of folding into it.
    assert _pip_installs('p""ip install requests', "3.9") == [["requests"]]
    assert _pip_installs("pip install -e . ;(pip install requests)", "3.9") == [["-e", "."], ["requests"]]
    assert _pip_installs("(pip install a) && (pip install b)", "3.9") == [["a"], ["b"]]


def test_ci_guard_rejects_a_matrix_it_cannot_evaluate():
    with pytest.raises(AssertionError, match="literal mapping"):
        _check_matrix_is_literal("test", "${{ fromJSON(needs.plan.outputs.matrix) }}")


@pytest.mark.parametrize(
    "script",
    [
        "pip install -e . # note \\\npip install requests",
        "env X=1 pip install requests",
        "pip --disable-pip-version-check install requests",
        "if true; then pip install requests; fi",
        "echo pip install nothing",
        "cat <<EOF\npip isn't needed\nEOF",
    ],
)
def test_pip_installs_refuses_shapes_it_cannot_read(script):
    with pytest.raises(AssertionError):
        _pip_installs(script, "3.9")


def test_ci_installs_with_the_pin_file_as_a_constraint_on_every_matrix_python():
    # Without -c the pins are only an audited snapshot: CI would resolve fresh versions from
    # pyproject ranges and the lane could report `passed` on a set CI never installs. -c does not
    # reach pip's isolated build environment (setuptools, setuptools-scm run there), so the same
    # file must also be passed as --build-constraint. Every install in every workflow is held to
    # this; only the `--upgrade pip` bootstrap is exempt (pip is the installer, not a project
    # dependency). An install in a job without a Python matrix has no pin file to name, so it fails.
    checked = 0
    for workflow, document in WORKFLOWS.items():
        for name, job in document["jobs"].items():
            where = f"{workflow}:{name}"
            matrix = _check_matrix_is_literal(where, job.get("strategy", {}).get("matrix", {}))
            versions = {str(v) for v in matrix.get("python-version", [])}
            for version in sorted(versions) or [""]:
                installs = [
                    args
                    for step in job.get("steps", [])
                    for args in _pip_installs(step.get("run", ""), version)
                    if args not in BOOTSTRAP
                ]
                if not versions:
                    assert not installs, f"{where}: pip install in a job with no python matrix has no pin file"
                    continue
                pin = PIN_FILES[version]
                assert (ROOT / pin).is_file(), f"{where}: no pin file {pin}"
                assert any("-e" in args for args in installs), f"{where} py{version}: no `pip install -e` step"
                for args in installs:
                    for flag in ("-c", "--build-constraint"):
                        assert [flag, pin] in [args[i : i + 2] for i in range(len(args))], (
                            f"{where} py{version}: `pip install {' '.join(args)}` lacks `{flag} {pin}`"
                        )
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
