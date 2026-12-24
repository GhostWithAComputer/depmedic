# depmedic

One command updates your Python dependencies, one at a time. It runs your tests
after each update, keeps what passes and rolls back what breaks.

A real run, shortened:

```
$ depmedic
Checking 5 pinned packages...
Tests pass before any changes (0.8s).

[1/5] flask 2.2.0
  3.1.3: rolled back, 'Markup' is no longer available from 'flask'
  2.3.3: passed, keeping it, with werkzeug 3.1.9

[2/5] requests 2.28.0
  2.34.2: passed, keeping it

[5/5] numpy 2.1.0
  2.5.5: rolled back, 'numpy.in1d' no longer exists
  2.1.3: passed, keeping it

Final check: clean install of the new versions...
Clean install passes.
```

## Install

Needs Python 3.9 or newer. From this folder:

```
pip install .
```

## Use

Run these in your project folder:

```
depmedic                  update everything that passes your tests
depmedic --check          only list outdated and risky packages
depmedic --dry-run        full run, but leave your files alone
depmedic --undo           take back the last run
depmedic --level minor    no major version jumps (or: patch)
depmedic --skip numpy     leave a package alone
depmedic --only flask     update just this one
depmedic --test "COMMAND" use your own test command instead of pytest
```

`depmedic --help` lists the rest. `--check` exits with 1 when a pinned package
has a known security hole, so you can use it in CI.

## How it works

1. Copies your project to a temporary folder with its own virtual environment.
   Your project and environment are never used for experiments.
2. Runs your tests on the current versions. If they already fail, it stops.
3. Looks up newer versions, and known security holes from PyPI. Risky packages
   go first.
4. For each package, tries the newest version. If that breaks, it tries the
   newest without a major jump, then the newest bug-fix release. If there is a
   security fix, the smallest update that includes it is tried too.
5. When packages only work as a set, it moves them together.
6. Reinstalls the result from scratch and tests once more.
7. Only then changes the version numbers in your files. Comments and layout
   stay as they were.

## What it reads

- `requirements*.txt` and `requirements/*.txt`, including files they pull in
- `pyproject.toml` with a `[project]` section, including extras named `test`,
  `tests`, `testing` or `dev`

It updates exact pins like `flask==3.0.0`. Ranges like `flask>=3` are left as
they are.

## Limits

- It is only as good as your tests. It cannot see a break they do not cover.
- A test that fails at random can get a good update rolled back.
- Results apply to the Python version and system you ran it on.
- Tests run with your normal permissions and settings. If yours touch a real
  database or service, they will here too, once per update.
- Not supported yet: Poetry, Pipenv, `--hash` pins, and local packages outside
  the project folder.
- Security data comes from PyPI, so the names and versions of your packages are
  sent there. Packages it could not check are listed, never called safe.

## Development

```
pip install -e ".[dev]"
pytest
```

The tests build tiny fake packages and run without the internet.

## License

MIT
