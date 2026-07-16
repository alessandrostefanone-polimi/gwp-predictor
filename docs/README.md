# EPD PDF Indicator Extractor

This repository contains a deterministic pipeline for extracting EN 15804 lifecycle indicator
values from Environmental Product Declaration (EPD) PDF documents. PDF layout analysis is
performed by Docling; labels are mapped to the authoritative ILCD+EPD catalogs and returned as
structured JSON.

The extractor supports EN 15804+A1 and EN 15804+A2 EF 3.0/3.1 metadata, impact and inventory
indicators, row- or column-oriented tables, lifecycle scenarios, and ILCD missing-value states.
Product-name resolution is intentionally outside the current pipeline.

## Installation

```powershell
python -m pip install -e .
```

## Command line

```powershell
epd-extract dataset/docs/08.pdf --pretty
epd-extract document.pdf --output result.json
epd-extract document.pdf --profile en15804-a2-ef31 --ocr on
python -m epd_extractor document.pdf --pretty
```

Useful options are `--profile`, `--ocr`, `--no-fallback`, and `--debug-dir`. JSON is written to
stdout unless `--output` is supplied. Exit code `0` means indicators were extracted; `2`
indicates invalid input, `3` a conversion failure, and `4` a valid conversion without results.

## Python API

```python
from epd_extractor import extract_epd

result = extract_epd(
    "dataset/docs/08.pdf",
    profile="en15804-a2-ef30",
    ocr="off",
)
print(result.model_dump_json(indent=2))
```

See [PIPELINE.md](PIPELINE.md) for the architecture, matching rules, output semantics, and known
limitations.

## Development

```powershell
python -m pytest -q

$env:RUN_PDF_TESTS = "1"
python -m pytest -m pdf -q
```

Production code lives under `src/epd_extractor`; notebooks are examples and experiments.

## Automated evaluation

The repository also contains `epd-benchmark`, a resumable evaluator that downloads paired digital
records and official source PDFs, runs `epd-extractor`, compares every indicator/module using
configurable numeric tolerances, and generates aggregate and record-level HTML diffs.

```powershell
epd-benchmark run --source epditaly --limit 10 --workspace benchmark-data
```

The initial adapter uses only EPD Italy's public soda4LCA endpoint and official PDF links. Source
artifacts remain local and are excluded from Git. See [BENCHMARKING.md](BENCHMARKING.md) for legal
use, tolerance semantics, report outputs, and guidance for scaling the experiment.

## Indicator data source

The packaged catalogs are derived from the Apache-2.0 licensed
[InDataWG ILCD-EPD Data Format v1.3](https://github.com/InDataWG/ILCD-EPD-Data-Format), including
its authoritative EN 15804+A1 and EN 15804+A2 EF 3.0/3.1 UUID lists.
