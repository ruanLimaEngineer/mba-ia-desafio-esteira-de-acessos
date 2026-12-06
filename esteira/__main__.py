"""Sobe a API: `uv run python -m esteira` (ou `uv run esteira-api`)."""

import uvicorn

from esteira.config import HOST_API, PORTA_API


def main() -> None:
    print(f"Esteira de acessos em http://localhost:{PORTA_API}")
    uvicorn.run("esteira.api:app", host=HOST_API, port=PORTA_API)


if __name__ == "__main__":
    main()
