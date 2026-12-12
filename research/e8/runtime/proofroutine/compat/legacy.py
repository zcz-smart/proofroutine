"""In the standalone distribution the original engines live behind the public shims."""

from importlib.util import find_spec

if find_spec("release_v1._base") is not None:
    from release_v1 import _base as v1
    from release_v11 import _base as v11
else:
    from release_v1 import engine as v1
    from release_v11 import engine as v11

__all__ = ["v1", "v11"]
