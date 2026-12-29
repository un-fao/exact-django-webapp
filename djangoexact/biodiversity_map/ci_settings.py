from djangoexact.settings import *  # noqa: F403
from djangoexact.settings import DATABASES

# Build the test tables from the models: applying every migration to an empty database takes many minutes.
DATABASES["default"].setdefault("TEST", {})["MIGRATE"] = False
