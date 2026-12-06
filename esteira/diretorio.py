"""Cliente do diretório da Nimbus: SEMPRE pelo servidor MCP, nunca lendo o JSON.

Também resolve texto livre (time, cargo, nível, pessoa) para valores do diretório.
"""

import json
import re
import unicodedata
from contextlib import asynccontextmanager
from typing import Any

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from esteira.config import DIRETORIO_URL, DOMINIO_EMAIL


def normalizar(texto: str) -> str:
    decomposto = unicodedata.normalize("NFKD", (texto or "").strip().casefold())
    return "".join(c for c in decomposto if not unicodedata.combining(c))


@asynccontextmanager
async def _sessao():
    async with streamablehttp_client(DIRETORIO_URL) as (leitura, escrita, _):
        async with ClientSession(leitura, escrita) as sessao:
            await sessao.initialize()
            yield sessao


def _extrair(resultado: Any) -> dict[str, Any]:
    dados = getattr(resultado, "structuredContent", None)
    if dados is None:
        texto = next((c.text for c in resultado.content if hasattr(c, "text")), "{}")
        dados = json.loads(texto)
    if isinstance(dados, dict) and set(dados) == {"result"} and isinstance(dados["result"], dict):
        dados = dados["result"]
    return dados


async def _chamar(ferramenta: str, argumentos: dict[str, Any]) -> dict[str, Any]:
    async with _sessao() as sessao:
        resultado = await sessao.call_tool(ferramenta, argumentos)
    if getattr(resultado, "isError", False):
        raise RuntimeError(f"erro na ferramenta MCP {ferramenta}")
    return _extrair(resultado)


async def listar_times() -> list[dict[str, Any]]:
    return (await _chamar("listar_times", {}))["times"]


async def consultar_time(nome_ou_id: str) -> dict[str, Any]:
    return await _chamar("consultar_time", {"nome_ou_id": nome_ou_id})


async def listar_cargos() -> dict[str, Any]:
    return await _chamar("listar_cargos", {})


async def consultar_colaborador(nome_ou_email: str) -> dict[str, Any]:
    return await _chamar("consultar_colaborador", {"nome_ou_email": nome_ou_email})


def _contem(texto_normalizado: str, termo: str) -> bool:
    termo = normalizar(termo)
    return bool(termo) and re.search(rf"(?<![a-z0-9]){re.escape(termo)}(?![a-z0-9])", texto_normalizado) is not None


def _flexionar(texto_normalizado: str) -> str:
    """Trata o feminino mais comum ('engenheira' -> 'engenheiro')."""
    return re.sub(r"\bengenheira\b", "engenheiro", texto_normalizado)


async def resolver_time(texto: str | None) -> dict[str, Any] | None:
    if not texto:
        return None
    alvo = normalizar(texto)
    for time in await listar_times():
        if _contem(alvo, time["id"]) or _contem(alvo, time["nome"]):
            confirmado = await consultar_time(time["id"])
            return confirmado if confirmado.get("encontrado") else None
    return None


async def resolver_cargo(texto: str | None) -> str | None:
    if not texto:
        return None
    alvo = _flexionar(normalizar(texto))
    for cargo in (await listar_cargos())["cargos"]:
        if _contem(alvo, cargo["id"]) or _contem(alvo, cargo["nome"]):
            return cargo["id"]
    return None


async def resolver_nivel(texto: str | None) -> str | None:
    if not texto:
        return None
    alvo = normalizar(texto)
    for nivel in (await listar_cargos())["niveis"]:
        if _contem(alvo, nivel):
            return nivel
    return None


def nome_valido(texto: str | None) -> bool:
    return bool(texto) and len(texto.split()) >= 2


def email_corporativo(nome: str) -> str:
    """Primeiro nome + último sobrenome, minúsculas, sem acentos, com ponto."""
    partes = [re.sub(r"[^a-z0-9]", "", normalizar(p)) for p in nome.split()]
    partes = [p for p in partes if p]
    return f"{partes[0]}.{partes[-1]}@{DOMINIO_EMAIL}"
