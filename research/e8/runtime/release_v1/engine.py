from release_v1 import _base
from proofroutine.compat import ExperienceWorkspace
def __getattr__(name):
    return getattr(_base,name)
