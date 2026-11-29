"""No package may import from a layer above itself.

This is the structural rule that keeps the two-writer bug from coming back.
`coverage` cannot reach for `campaign`, so there is no way to grow a second
digest writer "just for the tick path" — a tick must call the one below it.
"""

from __future__ import annotations

import ast
from pathlib import Path

#: Lower number = lower layer. A module may import its own layer or below.
LAYERS = {
    "utils": 0,
    "config": 1,
    "coverage": 2,
    "build": 3,
    "corpus": 3,
    # report renders coverage data and nothing else, so it sits below the
    # campaign loop that updates a progress page while a run is in flight.
    "report": 3,
    "campaign": 4,
    "cli": 6,
    "tests": 99,   # tests may import anything
}

PKG = Path(__file__).resolve().parents[1]


def _package_of(path: Path) -> str | None:
    rel = path.relative_to(PKG)
    return rel.parts[0] if len(rel.parts) > 1 else None


def _imported_packages(tree: ast.AST, own: str) -> set[str]:
    """Sibling packages this module imports, via relative imports."""
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.level == 2 and node.module:        # from ..other import x
                found.add(node.module.split(".")[0])
            elif node.level == 1 and node.module:      # from .sibling import x
                pass                                   # same package, fine
        elif isinstance(node, ast.Import):
            for alias in node.names:
                parts = alias.name.split(".")
                if parts[0] == "ossfuzz_manager" and len(parts) > 1:
                    found.add(parts[1])
    found.discard(own)
    return found


def main() -> None:
    violations: list[str] = []
    checked = 0
    for path in sorted(PKG.rglob("*.py")):
        own = _package_of(path)
        if own is None or own not in LAYERS:
            continue
        checked += 1
        tree = ast.parse(path.read_text())
        for imported in _imported_packages(tree, own):
            if imported not in LAYERS:
                violations.append(f"{path.name}: unknown package {imported!r}")
                continue
            if LAYERS[imported] > LAYERS[own]:
                violations.append(
                    f"{path.relative_to(PKG)}: {own} (layer {LAYERS[own]}) "
                    f"imports {imported} (layer {LAYERS[imported]})"
                )
    if violations:
        for v in violations:
            print("  VIOLATION " + v)
        raise AssertionError(f"{len(violations)} layering violation(s)")
    print(f"  checked {checked} modules across {len(LAYERS)} packages")
    print("\nLAYERING TEST PASSED — no package imports above its layer")


if __name__ == "__main__":
    main()
