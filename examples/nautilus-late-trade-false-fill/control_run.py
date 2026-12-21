"""Replay one case in whatever NautilusTrader this interpreter has; print JSON.

Usage: <python> control_run.py case.json delays.json positive.json 1.231.0
The last argument is the version this interpreter must report; the script
exits before any replay if it does not. The notebook calls it with the Python
of a second venv (nautilus_trader==1.231.0).
"""
import json
import platform
import sys
from importlib import metadata

import nautilus_trader as nt

if __name__ == "__main__":
    if nt.__version__ != sys.argv[4]:
        sys.exit(f"expected NautilusTrader {sys.argv[4]}, found {nt.__version__}")
    import replay
    case, delays, positive = (json.load(open(path)) for path in sys.argv[1:4])
    print(json.dumps({"version": nt.__version__, "python": platform.python_version(),
                      "requires_python": metadata.metadata("nautilus_trader")["Requires-Python"],
                      "settings": replay.settings(), "orderings": replay.orderings(case, delays),
                      "positive": replay.orderings(positive, delays)}))
