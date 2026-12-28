"""Offline AI quality evaluation suite and versioned synthetic Golden Dataset.

This package is strictly isolated from automated CI (``task test``) and from the
production Docker image. Execute manually against live LLM/embedding APIs via
``task eval`` (``uv --directory backend run --group eval pytest evals/``).
"""
