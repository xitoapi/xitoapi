# XitoAPI

XitoAPI is an async web framework with the API of [FastAPI](https://fastapi.tiangolo.com/), built on [Xito](https://github.com/fastapi-startkit/xito). The same `app.py` runs on FastAPI and Uvicorn during development and compiles to a native binary for release:

```bash
python app.py        # development, with reload
xito check app.py    # reports what would stop a build
xito build app.py    # makes build/app
```

[examples/shop.py](examples/shop.py) is an example app.

## Development

This needs [uv](https://docs.astral.sh/uv/).

```bash
scripts/test.sh                   # builds and runs every test
uv run tests/fastapi_compat.py    # compares the binary with FastAPI
```

## License

XitoAPI is open-sourced software licensed under the [MIT license](LICENSE).
