"""python -m proofroutine.compat [--v11] --workspace PATH ..."""

import sys
import release_v1
import release_v11
from release_v1.server import main
from . import ExperienceWorkspace, ScopedWorkspace

if __name__ == "__main__":
    scoped = sys.argv[1:2] == ["--v11"]
    main(
        sys.argv[2 if scoped else 1 :],
        factory=ScopedWorkspace if scoped else ExperienceWorkspace,
        version=(release_v11 if scoped else release_v1).__version__,
        scoped=scoped,
    )
