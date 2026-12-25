"""InternPilot. A name in any script (Tamil, Hindi ...) must never stop a command: a letter that the
terminal or a file it writes to cannot show becomes "?"."""

import sys

for _out in (sys.stdout, sys.stderr):
    if hasattr(_out, "reconfigure"):        # pythonw has none
        _out.reconfigure(errors="replace")
