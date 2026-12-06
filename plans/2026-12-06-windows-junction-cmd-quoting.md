# Windows junctions without `cmd /c`

Status: proposed. Split out of #241's round 8 review, which fixed the same defect in `remove_symlink`.

## Root cause

`aec/lib/filesystem.py` still runs two `cmd /c` commands with a path as an argument:

- `_create_windows_link`: `["cmd", "/c", "mklink", "/J", target, source]`;
- `get_symlink_target`'s fallback: `["cmd", "/c", "dir", "/al", path.parent]`.

Python's `subprocess.list2cmdline` quotes only arguments that contain spaces or tabs. `cmd` then parses the line again, so a path containing `&`, `^`, `|`, `<`, `>` or `%` (for example a home of `C:\Users\Dev&QA`) splits the command. `mklink` creates a junction at a truncated path or fails, and the second half runs as its own command. `dir`'s output is also parsed by matching the name in free text, which is fragile on its own.

## Correct fix

- Create junctions with `_winapi.CreateJunction(source, target)` (CPython on Windows, used by its own test suite), with no shell.
- Drop the `dir /al` fallback: `os.readlink` reads junctions on every supported Python (3.9+, `requires-python`), and a junction it cannot read is reported as unreadable, not guessed.
- Remove the `subprocess` import from `filesystem.py` if nothing else uses it.

## Affected surfaces

`create_symlink` and every caller (install, agent-tools setup, skills and rules install), `get_symlink_target` (doctor, install cleanup messages).

## Tests

Windows CI job (or a `windows-latest` matrix entry for `tests/test_filesystem.py`): create, read and remove a junction under a directory named `Dev&QA`, and assert nothing runs through `cmd`.
