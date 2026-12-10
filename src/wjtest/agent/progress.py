"""Progress from inside a guest, shown in wjtest's UI on this VM's row and page. In the check bundle next to the project's runner:

    from progress import report
    report(30, "C3: music playback")      # percent (0-100, or None: under way) and status
    report(status="building")             # status only
    report()                              # clear

It posts to http://10.0.2.100/, which wjtest's QEMU guests forward to the daemon as this VM's.
In a container (`wjtest test`) WJTEST_PROGRESS_FILE names a file instead, which the CLI
reads and passes on as that target's. Elsewhere (a real computer, without the endpoint) it quietly
does nothing: the first failure turns it off. WJTEST_PROGRESS_URL overrides the address (""
turns it off).
"""

import json
import os
import urllib.request

FILE = os.environ.get("WJTEST_PROGRESS_FILE", "")
URL = "" if FILE else os.environ.get("WJTEST_PROGRESS_URL", "http://10.0.2.100/")
_off = [not URL and not FILE]


def report(progress=None, status=""):
    if _off[0]:
        return False
    body = json.dumps({"progress": progress, "status": status} if progress is not None or status else {})
    if FILE:
        # Whole or not at all: the reader never sees half a file.
        try:
            with open(FILE + ".tmp", "w") as f:
                f.write(body)
            os.replace(FILE + ".tmp", FILE)
            return True
        except OSError:
            _off[0] = True
            return False
    req = urllib.request.Request(URL, data=body.encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=2):
            return True
    except OSError:
        _off[0] = True
        return False
