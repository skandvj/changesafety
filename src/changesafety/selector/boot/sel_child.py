"""Load the recorder in child processes that ignore PYTHONPATH, such as python -E."""
import os
import sys

if os.environ.get("SEL_ROOT") and os.environ.get("SEL_BOOT"):
    boot = os.environ["SEL_BOOT"]
    if boot not in sys.path:
        sys.path.insert(0, boot)
    try:
        import sel_core

        sel_core.boot()
    except Exception as exc:
        sys.stderr.write(f"sel: recorder disabled: {exc!r}\n")
