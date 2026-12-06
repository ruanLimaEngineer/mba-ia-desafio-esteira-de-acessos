"""API da esteira de acessos (contrato do enunciado). Responde em http://localhost:8000."""

from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from esteira.servico import (
    Esteira,
    PedidoInexistente,
    PendenciaInexistente,
    RespostaInvalida,
)


class NovoPedido(BaseModel):
    texto: str = Field(min_length=1)


class RespostaPendencia(BaseModel):
    pendencia_id: str
    resposta: dict[str, Any]


@asynccontextmanager
async def ciclo_de_vida(app: FastAPI):
    app.state.esteira = Esteira()
    yield


app = FastAPI(title="Esteira de acessos da Nimbus", lifespan=ciclo_de_vida)


@app.exception_handler(PedidoInexistente)
async def pedido_inexistente(_requisicao, _erro) -> JSONResponse:
    return JSONResponse(status_code=404, content={"erro": "pedido não encontrado"})


@app.post("/pedidos", status_code=201)
async def abrir_pedido(corpo: NovoPedido) -> dict[str, Any]:
    return await app.state.esteira.abrir(corpo.texto)


@app.post("/pedidos/{pedido_id}/respostas")
async def responder_pendencia(pedido_id: str, corpo: RespostaPendencia) -> dict[str, Any]:
    try:
        return await app.state.esteira.responder(pedido_id, corpo.pendencia_id, corpo.resposta)
    except PendenciaInexistente:
        raise HTTPException(status_code=409, detail="não existe pendência com esse id nesse pedido")
    except RespostaInvalida as erro:
        raise HTTPException(status_code=422, detail=str(erro))


@app.get("/pedidos/{pedido_id}")
async def consultar_pedido(pedido_id: str) -> dict[str, Any]:
    return app.state.esteira.visao(pedido_id)


@app.get("/pedidos/{pedido_id}/trilha")
async def consultar_trilha(pedido_id: str) -> list[dict[str, Any]]:
    return app.state.esteira.trilha(pedido_id)
