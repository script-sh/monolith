from __future__ import annotations

import ast
from pathlib import Path

from importlinter.cli import lint_imports

ROOT = Path(__file__).resolve().parents[3]
PROCESS = ROOT / "src" / "app" / "assistant"
OWN = "src.app.assistant"


def imported_modules(path: Path) -> set[str]:
    modules: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            modules.add(node.module)
    return modules


def test_the_process_imports_nothing_of_ours_outside_itself() -> None:
    offending = {
        f"{path.name}: {module}"
        for path in PROCESS.rglob("*.py")
        for module in imported_modules(path)
        if (module == "src" or module.startswith("src.")) and not module.startswith(OWN)
    }

    assert offending == set()


def test_no_other_package_imports_the_process() -> None:
    offending = {
        str(path.relative_to(ROOT))
        for path in (ROOT / "src").rglob("*.py")
        if PROCESS not in path.parents
        and any(module.startswith(OWN) for module in imported_modules(path))
    }

    assert offending == set()


def test_import_linter_keeps_every_contract() -> None:
    assert lint_imports(config_filename=str(ROOT / "pyproject.toml")) == 0
