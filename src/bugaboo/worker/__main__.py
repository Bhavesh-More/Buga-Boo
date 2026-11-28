import sys

from bugaboo.worker.main import is_healthy, main

if len(sys.argv) > 1 and sys.argv[1] == "health":
    sys.exit(0 if is_healthy() else 1)
main()
