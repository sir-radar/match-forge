"""Validate and list the official source seed catalog without contacting publishers."""

from football.product.official_source_catalog import CATALOG_PATH, load_catalog, main

__all__ = ["CATALOG_PATH", "load_catalog", "main"]

if __name__ == "__main__":
    raise SystemExit(main())
