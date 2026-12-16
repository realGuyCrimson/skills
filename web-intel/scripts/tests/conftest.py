import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))                                        # scripts/ -> wintel and wscore

import wintel.registry  # noqa: E402,F401  (loads every i_ module so the fake can patch them)
import wscore.registry  # noqa: E402,F401
from wscore.testing import fixtures, make_args  # noqa: E402,F401

fake_http = fixtures()
