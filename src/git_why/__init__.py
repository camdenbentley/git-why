"""Collect evidence from Git history about why code looks the way it does."""

__version__ = "0.2.0"

from .analyze import analyze
from .gitio import WhyError
from .render import render

__all__ = ["analyze", "render", "WhyError", "__version__"]
