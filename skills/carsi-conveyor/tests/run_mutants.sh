#!/bin/bash
# Every planted defect must make the suite fail; the real scripts stay byte-identical.
exec /usr/bin/python3 "$(dirname "$0")/mutants.py"
