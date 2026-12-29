<p align="center">
    <img src="art/logo.svg" alt="XitoAPI" width="72" height="72">
</p>

<p align="center">
    <a href="pyproject.toml"><img src="https://img.shields.io/badge/python-%3E%3D3.11-3776AB.svg" alt="Python 3.11+"></a>
    <a href="https://github.com/xitoapi/xitoapi"><img src="https://img.shields.io/badge/status-in%20development-orange.svg" alt="In Development"></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue.svg" alt="License"></a>
</p>

## Introduction

XitoAPI is an async web framework with the API of [FastAPI](https://fastapi.tiangolo.com/), built on [Xito](https://github.com/fastapi-startkit/xito) and compiled to a native binary with [Codon](https://docs.exaloop.io/).

During development, the same `app.py` runs on Python with FastAPI and Uvicorn, giving you reload on save and full access to Python tooling. For release, `xito build` compiles the app to a standalone native binary with Codon — supporting Codon's standard library, native C libraries, and compiled Xito packages — with no Python runtime needed at deploy time. Python packages that depend on the CPython runtime are not compiled into the standalone binary.

## Official Documentation

Documentation for XitoAPI is available on the [XitoAPI website](https://xitoapi.github.io/).

- [Example application](examples/shop.py)
- [Benchmark method and raw results](https://github.com/xitoapi/xitoapi-benchmark)

## Quick Start

XitoAPI is not published on PyPI yet. Install it from a clone using [uv](https://docs.astral.sh/uv/) and Python 3.11 or later:

```bash
git clone https://github.com/xitoapi/xitoapi.git
cd xitoapi
uv sync --extra dev
```

Run the example app during development (served by FastAPI and Uvicorn, with reload):

```bash
uv run python examples/shop.py
```

Check and compile it to a native binary for release:

```bash
uv run xito check examples/shop.py    # reports what would stop a build
uv run xito build examples/shop.py    # creates build/shop
build/shop
```

## Development

This requires [uv](https://docs.astral.sh/uv/).

```bash
scripts/test.sh                   # builds and runs every test
uv run tests/fastapi_compat.py    # compares the binary with FastAPI
```

## Contributing

Contributions are welcome. Please open an issue to discuss a change before sending a pull request.

## Code of Conduct

In order to ensure that the XitoAPI community is welcoming to all, please treat fellow contributors with respect and maintain constructive, inclusive discussions across issues, pull requests, and community channels.

## Security Vulnerabilities

If you discover a security vulnerability within XitoAPI, please report it privately via [GitHub Security Advisories](https://github.com/xitoapi/xitoapi/security/advisories/new) rather than opening a public issue. All security vulnerabilities will be promptly addressed.

## License

XitoAPI is open-sourced software licensed under the [MIT license](LICENSE).
