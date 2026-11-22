"""Test adapter: makes the 13.0.0 package look like the old single-file program.

Your older tests (Security & Testing/*.py) load one .py file as a module and
read or replace names in it (m._cookies_import(...), m._run_ytdlp = fake).
Point them at THIS file instead of 12.x.py (for example with
YTM_PROGRAM=.../tests/compat_single_module.py where a test reads that):
  - reading a name finds it in whichever ytmusic_cli module defines it;
  - replacing a name replaces it in EVERY module that holds it, so code in
    other modules sees the replacement too (as in the single file);
  - running this file as a program runs 13.0.0's main().
Test use only; the program never imports this. It finds ytmusic_cli/ next to
this file or one folder up; or set YTM_PACKAGE_DIR to the folder that holds it.
"""
import importlib
import os
import sys
import types
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_DIR = Path(os.environ.get("YTM_PACKAGE_DIR",
                           _HERE if (_HERE / "ytmusic_cli").is_dir() else _HERE.parent))
if str(_DIR) not in sys.path:
    sys.path.insert(0, str(_DIR))
if __name__ == "ytmusic_cli":
    # Some old suites (test_play_false_positive, test_ytm_12_0_4) load the
    # program under the name "ytmusic_cli", the package's own name. Make this
    # module act as that package, so `ytmusic_cli.<module>` still finds the
    # real files in the ytmusic_cli folder.
    __path__ = [str(_DIR / "ytmusic_cli")]
    if __spec__ is not None:
        __spec__.submodule_search_locations = __path__
# Every module of the package, found in its folder (13.0.0 split some modules further).
_ORDER = sorted(p.stem for p in (_DIR / "ytmusic_cli").glob("*.py") if p.stem != "__init__")
_MODS = [importlib.import_module(f"ytmusic_cli.{name}") for name in _ORDER]


class _Facade(types.ModuleType):
    """Reads come from the defining module; writes go to every module holding the name."""

    def __getattr__(self, name):
        for mod in reversed(_MODS):
            if name in vars(mod):
                return vars(mod)[name]
        raise AttributeError(name)

    def __setattr__(self, name, value):
        holders = [mod for mod in _MODS if name in vars(mod)]
        for mod in holders:
            setattr(mod, name, value)
        if not holders:
            super().__setattr__(name, value)


if __name__ == "__main__":
    from ytmusic_cli.cli import main
    sys.exit(main())
sys.modules[__name__].__class__ = _Facade
