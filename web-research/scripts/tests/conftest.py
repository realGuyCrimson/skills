import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))  # scripts/ -> wscore

import wscore.registry  # noqa: E402,F401  (loads every provider module so the fake can patch them)
from wscore.testing import fixtures, make_args  # noqa: E402,F401

fake_http = fixtures()
