"""
Root conftest.py — ensures project root is on sys.path for all pytest runs.
Sits at project root alongside pytest.ini.
Works whether pytest is invoked from /app, /app/tests, or any subdirectory.
"""
import sys
import os

# Walk up from this file's directory until we find app/ package
_here = os.path.dirname(os.path.abspath(__file__))
if _here not in sys.path:
    sys.path.insert(0, _here)

# Also handle case where pytest is invoked from inside /app/tests/
_parent = os.path.dirname(_here)
if os.path.isdir(os.path.join(_parent, "app")) and _parent not in sys.path:
    sys.path.insert(0, _parent)
