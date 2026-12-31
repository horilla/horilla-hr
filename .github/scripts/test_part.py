#!/usr/bin/env python3
"""Print the test modules of one part of the test suite.

    test_part.py PART PARTS APP [APP ...]

The whole suite takes longer than one CI job may run, so unit-tests.yml runs it
in parts side by side. Every test module of the given apps is in exactly one
part, also a module that is added later: nothing has to be registered here. The
modules are dealt out in turn, so each part gets some of every app.
"""

import sys
from pathlib import Path


def modules(apps):
    """Every test module of ``apps``, as the test runner would find it."""
    found = set()
    for app in apps:
        for path in Path(app).rglob("test*.py"):
            packages = path.relative_to(".").parents
            if all((p / "__init__.py").exists() for p in packages if p != Path(".")):
                found.add(".".join(path.with_suffix("").parts))
    return sorted(found)


def main():
    part, parts, apps = int(sys.argv[1]), int(sys.argv[2]), sys.argv[3:]
    if not 1 <= part <= parts:
        sys.exit(f"part {part} of {parts} does not exist")
    missing = [app for app in apps if not Path(app).is_dir()]
    if missing:
        sys.exit(f"no such app: {', '.join(missing)}")
    chosen = modules(apps)[part - 1 :: parts]
    if not chosen:
        sys.exit("no test modules found")
    print(" ".join(chosen))


if __name__ == "__main__":
    main()
