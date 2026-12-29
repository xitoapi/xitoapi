<p align="center">
    <img src="https://raw.githubusercontent.com/xitoapi/xitoapi/main/art/logo.svg" alt="XitoAPI" width="72" height="72">
</p>

<p align="center">
    <a href="https://github.com/xitoapi/xitoapi/blob/main/pyproject.toml"><img src="https://img.shields.io/badge/python-%3E%3D3.11-3776AB.svg" alt="Python 3.11+"></a>
    <a href="https://github.com/xitoapi/xitoapi"><img src="https://img.shields.io/badge/status-in%20development-orange.svg" alt="In Development"></a>
    <a href="https://github.com/xitoapi/xitoapi/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue.svg" alt="License"></a>
</p>

## Introduction

XitoAPI is an async web framework with the API of [FastAPI](https://fastapi.tiangolo.com/), built on [Xito](https://github.com/fastapi-startkit/xito) and compiled to a native binary with [Codon](https://docs.exaloop.io/).

`xito build` compiles `app.py` with Codon into a standalone native binary that includes its own HTTP/1.1 server — supporting Codon's standard library, native C libraries, and compiled Xito packages — and you run the binary directly with no Python runtime needed.

## Installation

```bash
pip install xitoapi
```

Compile and run an application as a native binary:

```bash
xito build app.py
./build/app
```

## Official Documentation

Documentation for XitoAPI is available on the [XitoAPI website](https://xitoapi.github.io/).

- [Example application](https://github.com/xitoapi/xitoapi/blob/main/examples/shop.py)
- [Benchmark method and raw results](https://github.com/xitoapi/xitoapi-benchmark)

## Contributing

Contributions are welcome. Please open an issue to discuss a change before sending a pull request.

## Code of Conduct

In order to ensure that the XitoAPI community is welcoming to all, please treat fellow contributors with respect and maintain constructive, inclusive discussions across issues, pull requests, and community channels.

## Security Vulnerabilities

If you discover a security vulnerability within XitoAPI, please report it privately via [GitHub Security Advisories](https://github.com/xitoapi/xitoapi/security/advisories/new) rather than opening a public issue. All security vulnerabilities will be promptly addressed.

## License

XitoAPI is open-sourced software licensed under the [MIT license](https://github.com/xitoapi/xitoapi/blob/main/LICENSE).
