"""Run ProofRoutine v1.1 over stdio or as a Python command."""

from release_v1.server import main
from release_v11 import __version__
from release_v11.engine import ScopedWorkspace


if __name__ == "__main__":
    main(factory=ScopedWorkspace, version=__version__, scoped=True)
