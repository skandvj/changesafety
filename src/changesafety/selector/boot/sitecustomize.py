"""Start recording before any project code is imported, in pytest and its children."""
import os
import sys

if os.environ.get("SEL_ROOT"):
    try:
        import sel_core

        sel_core.boot()
    except Exception as exc:  # never break the program being observed
        sys.stderr.write(f"sel: recorder disabled: {exc!r}\n")
