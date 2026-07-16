"""Allow ``python -m epd_benchmark`` to run the benchmark CLI."""

from .cli import main


if __name__ == "__main__":
    raise SystemExit(main())
