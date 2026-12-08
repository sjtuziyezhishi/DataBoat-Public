"""Allow unittest discovery to coexist with the production report_agent package.

`python -m unittest discover -s tests` imports this directory as `report_agent`.
Extend that package path to the production directory so its submodules remain
resolvable during whole-repository discovery.
"""

from pathlib import Path

_production_package = Path(__file__).resolve().parents[2] / "report_agent"
if str(_production_package) not in __path__:
    __path__.append(str(_production_package))
