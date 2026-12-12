"""Dependency checks have no network side effects. Models are never installed or invoked implicitly."""

from importlib.metadata import version, PackageNotFoundError

OPTIONAL = {
    "signatures": {"cryptography": "46.0.7"},
    "mcp": {"mcp": "2.3.0"},
    "langgraph": {"langgraph": "1.0.5", "langchain-core": "1.9.4"},
    "llamaindex": {"llama-index-core": "0.14.26"},
    "release": {"sigstore": "3.6.7", "pypi-attestations": "0.0.27"},
}


def available():
    result = {"core": True, "online-model": False}
    for extension, deps in OPTIONAL.items():
        try:
            result[extension] = all(version(name) == v for name, v in deps.items())
        except PackageNotFoundError:
            result[extension] = False
    return result


def require(name):
    if not available().get(name):
        raise RuntimeError("missing or incompatible extension: " + name)


if __name__ == "__main__":
    print(available())
