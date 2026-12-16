import json
import sys

from backend.aios.cosmo_native import policy

if __name__ == "__main__":
    print(json.dumps(policy.train(), indent=2))
    sys.exit(0)
