"""Tie collected tests to the needs in JOURNEYS.md.

Every test names what it protects with ``@pytest.mark.story("slug", ...)``: a
story defined in JOURNEYS.md, or one of the reserved labels ``pin`` (exists only
because today's implementation does) and ``implementation`` (an internal check
with no user-facing need). Collection fails on a missing marker, an unknown slug,
a slug defined twice, or a ``lathe:<slug>`` citation in JOURNEYS.md, another
root Markdown file or a test module that the map does not define. The preview
wrapper's Node tests (``preview-wrapper/test/*.test.js``) cite stories with a
``// lathe:<slug>, lathe:<slug>`` line directly above each ``test(`` call.
"""

import re
from collections import Counter
from pathlib import Path

import pytest

JOURNEYS = Path(__file__).with_name("JOURNEYS.md")
RESERVED = {"pin", "implementation"}
_DEFINITION = re.compile(r"^- \*\*([a-z0-9-]+)\*\*", re.MULTILINE)
_CITATION = re.compile(r"(?<![\w-])lathe:([a-z0-9-]+)")


def journey_slugs(text: str, citing: list[Path]) -> set[str]:
    """Return defined slugs, failing on duplicates or dangling citations."""
    defined = _DEFINITION.findall(text)
    repeated = sorted(slug for slug, count in Counter(defined).items() if count > 1)
    cited = set(_CITATION.findall(text))
    for path in citing:
        cited |= set(_CITATION.findall(path.read_text()))
    dangling = sorted(cited - set(defined))
    problems = [f"defined twice: {', '.join(repeated)}"] if repeated else []
    problems += [f"cited but undefined: {', '.join(dangling)}"] if dangling else []
    if problems:
        raise pytest.UsageError(f"{JOURNEYS.name}: " + "; ".join(problems))
    return set(defined)


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "story(*slugs): JOURNEYS.md stories this test protects, or 'pin'/'implementation'",
    )


def uncited_js_tests(path: Path) -> list[str]:
    """Node test() call sites lacking a `// lathe:<slug>` line directly above."""
    lines = path.read_text().splitlines()
    return [f"{path.name}:{n + 1}: no // lathe: citation above test()"
            for n, line in enumerate(lines)
            if re.match(r"\s*test\(", line) and not (n and re.match(r"\s*// lathe:", lines[n - 1]))]


def pytest_collection_modifyitems(config, items):
    root = JOURNEYS.parent
    js_tests = sorted((root / "preview-wrapper" / "test").glob("*.test.js"))
    citing = [p for p in sorted(root.glob("*.md")) + sorted(root.glob("test_*.py")) + js_tests
              if p != JOURNEYS]
    known = journey_slugs(JOURNEYS.read_text(), citing) | RESERVED
    problems = [problem for path in js_tests for problem in uncited_js_tests(path)]
    for item in items:
        slugs = [slug for mark in item.iter_markers("story") for slug in mark.args]
        if not slugs:
            problems.append(f"{item.nodeid}: no @pytest.mark.story")
        problems += [f"{item.nodeid}: unknown story {slug!r}" for slug in slugs if slug not in known]
    if problems:
        # One line per test function, not per parametrized case.
        unique = list(dict.fromkeys(re.sub(r"\[.*?\]", "", p) for p in problems))
        raise pytest.UsageError("Story citations (see JOURNEYS.md section 8):\n  " + "\n  ".join(unique))
