"""Pages subclass CTkFrame. Its internals live on ``self._name`` and it calls
``self._draw()`` while constructing, so a page that reuses one of those names
breaks the frame. An inpainting handler once named ``_draw`` made the page
impossible to construct, and no headless test noticed because the pages import Tk.
"""
import importlib.util
import re
from pathlib import Path

import pytest

PAGES = Path(__file__).parent.parent / "app" / "ui" / "pages"
# Single-underscore names only; overriding __init__ and friends is normal.
NAME = re.compile(r"(?:def\s+(_(?!_)\w+)\s*\(|self\.(_(?!_)\w+)\s*(?:=|\+=))")


def _names(*sources):
    return {method or attribute for method, attribute in NAME.findall("".join(sources))}


def _ctkframe_internals():
    """Names CTkFrame defines for itself, read from its source without importing
    Tk (so this also runs on a headless CI runner). The files move between
    customtkinter versions, so find them by the classes they define."""
    spec = importlib.util.find_spec("customtkinter")
    if spec is None or spec.origin is None:
        pytest.skip("customtkinter is not installed")
    widgets = Path(spec.origin).parent / "windows" / "widgets"
    sources = [text for path in widgets.rglob("*.py")
               if re.search(r"^class (CTkFrame|CTkBaseClass)\b", text := path.read_text(), re.MULTILINE)]
    assert len(sources) == 2, f"expected one CTkFrame and one CTkBaseClass source, found {len(sources)}"
    return _names(*sources)


@pytest.mark.parametrize("module", sorted(p for p in PAGES.glob("*.py") if p.name != "__init__.py"),
                         ids=lambda p: p.stem)
def test_page_does_not_shadow_ctkframe_internals(module):
    collisions = sorted(_names(module.read_text()) & _ctkframe_internals())

    assert not collisions, f"{module.name} overrides CTkFrame internals: {', '.join(collisions)}"
