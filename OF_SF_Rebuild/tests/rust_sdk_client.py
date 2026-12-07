"""Exercise the original retail wire against the test-only synthetic issuer."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys

legacy = Path(sys.argv[1])
sys.path[:0] = [str(legacy / path) for path in ("app", "app/upstream", "tests", "vendor/common", "vendor/win64")]
from test_online_identity import attempt

port = int(sys.argv[2])
attempt(port, "19372", "bad")
attempt(port, "invalid/name", "synthetic-invalid/name")
with ThreadPoolExecutor(max_workers=2) as workers:
    first, second = list(workers.map(lambda uid: attempt(port, uid, "synthetic-" + uid, expect=True),
                                     ("19372", "19373")))
assert first[0] != second[0] and first[1] != second[1]
assert attempt(port, "19372", "synthetic-19372", expect=True) == first
print("original 1001/1003/1005 accepted two isolated SDK accounts and resumed the first")
