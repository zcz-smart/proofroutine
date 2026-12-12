from release_v11 import _base
from proofroutine.compat import ScopedWorkspace
def __getattr__(name):
    return getattr(_base,name)
