"""The version of this package."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("dualeai")
except PackageNotFoundError:
    # Such as a program that was packed into one file without what pip knows of its packages.
    __version__ = "0.0.0-unknown"
