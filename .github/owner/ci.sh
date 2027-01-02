set -euo pipefail
git ls-files -z -- '*.py' | xargs -0 -r python3 -m py_compile
