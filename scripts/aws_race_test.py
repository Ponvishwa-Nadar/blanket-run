import runpy
import sys
from pathlib import Path

if __name__ == "__main__":
    sys.argv.extend(["--suite", "race"])
    integration_test = Path(__file__).with_name("aws_integration_test.py")
    runpy.run_path(str(integration_test), run_name="__main__")

