"""Run package verification inside the build venv."""
import sys
from build import verify

if __name__ == "__main__":
    verify(sys.argv[1], sys.argv[2] == "1")
