"""Provisionamento e revogação nos quatro sistemas, UMA VEZ SÓ (Garantia 3 e 5).

Padrão de todo passo: consultar o estado real -> agir só se faltar -> repetir
(com espera crescente) até o estado final ser o esperado. Assim:
- 503 (sem efeito): a repetição tenta de novo;
- 504 com efeito gravado (grava_e_falha): a repetição consulta, vê que já existe
  e NÃO cria de novo;
- chat: além da consulta, usa Idempotency-Key determinística;
- nuvem (sem chave de idempotência): a consulta antes de cada POST é a defesa.
"""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import httpx

from esteira import db
from esteira.config import ESPERA_INICIAL_S, ESPERA_MAXIMA_S, MAX_TENTATIVAS, SISTEMAS_URL


class Chamador:
    """Cliente HTTP dos sistemas que registra cada chamada na trilha."""

    def __init__(self, pedido_id: str) -> None:
        self.pedido_id = pedido_id
        self.http = httpx.AsyncClient(base_url=SISTEMAS_URL, timeout=30)

    async def fechar(self) -> None:
        await self.http.aclose()

    async def chamar(self, sistema: str, metodo: str, caminho: str, **kwargs: Any) -> httpx.Response | None:
        try:
            resposta = await self.http.request(metodo, caminho, **kwargs)
            resultado: Any = resposta.status_code
        except httpx.HTTPError as erro:
            resposta, resultado = None, f"erro de rede: {type(erro).__name__}"
        db.registrar_trilha(
            self.pedido_id,
            "chamada_sistema",
            {"sistema": sistema, "metodo": metodo, "caminho": caminho, "resultado": resultado},
        )
        return resposta

    async def repetir(self, sistema: str, rotulo: str, passo: Callable[[], Awaitable[bool]]) -> int:
        """Executa `passo` até devolver True. Devolve o número de tentativas."""
        espera = ESPERA_INICIAL_S
        for tentativa in range(1, MAX_TENTATIVAS + 1):
            try:
                if await passo():
                    return tentativa
            except Exception as erro:  # noqa: BLE001 - qualquer falha vira nova tentativa
                db.registrar_trilha(self.pedido_id, "erro_no_passo", {"sistema": sistema, "rotulo": rotulo, "erro": str(erro)})
            db.registrar_trilha(
                self.pedido_id, "nova_tentativa", {"sistema": sistema, "rotulo": rotulo, "tentativa": tentativa}
            )
            await asyncio.sleep(espera)
            espera = min(espera * 1.8, ESPERA_MAXIMA_S)
        raise RuntimeError(f"{sistema}: '{rotulo}' não concluiu após {MAX_TENTATIVAS} tentativas")


def _ok(resposta: httpx.Response | None, *status: int) -> bool:
    return resposta is not None and resposta.status_code in status


# ---------- Provisionamento ----------


async def criar_email(ch: Chamador, email: str) -> None:
    async def passo() -> bool:
        lista = await ch.chamar("email", "GET", "/email/contas")
        if _ok(lista, 200) and email in lista.json()["contas"]:
            return True
        criar = await ch.chamar("email", "POST", "/email/contas", json={"email": email})
        return _ok(criar, 201, 409)

    await ch.repetir("email", "conta", passo)
    db.registrar_acesso(ch.pedido_id, "criado", "email:conta")


async def adicionar_github(ch: Chamador, time: str, email: str) -> None:
    async def passo() -> bool:
        lista = await ch.chamar("github", "GET", f"/github/times/{time}/membros")
        if _ok(lista, 200) and email in lista.json()["membros"]:
            return True
        return _ok(await ch.chamar("github", "PUT", f"/github/times/{time}/membros/{email}"), 200)

    await ch.repetir("github", time, passo)
    db.registrar_acesso(ch.pedido_id, "criado", f"github:{time}")


async def adicionar_chat(ch: Chamador, canal: str, email: str) -> None:
    chave = f"{ch.pedido_id}:{canal}:{email}"

    async def passo() -> bool:
        lista = await ch.chamar("chat", "GET", f"/chat/canais/{canal}/membros")
        if _ok(lista, 200) and any(r["email"] == email for r in lista.json()["registros"]):
            return True
        criar = await ch.chamar(
            "chat", "POST", f"/chat/canais/{canal}/membros", json={"email": email}, headers={"Idempotency-Key": chave}
        )
        return _ok(criar, 200, 201)

    await ch.repetir("chat", canal, passo)
    db.registrar_acesso(ch.pedido_id, "criado", f"chat:{canal}")


async def atribuir_papel(ch: Chamador, papel: str, email: str) -> None:
    async def passo() -> bool:
        lista = await ch.chamar("nuvem", "GET", "/nuvem/papeis", params={"email": email})
        if _ok(lista, 200) and any(a["papel"] == papel for a in lista.json()["atribuicoes"]):
            return True
        return _ok(await ch.chamar("nuvem", "POST", "/nuvem/papeis", json={"email": email, "papel": papel}), 201)

    await ch.repetir("nuvem", papel, passo)
    db.registrar_acesso(ch.pedido_id, "criado", f"nuvem:{papel}")


# ---------- Revogação ----------


async def remover_email(ch: Chamador, email: str) -> None:
    existia = False

    async def passo() -> bool:
        nonlocal existia
        lista = await ch.chamar("email", "GET", "/email/contas")
        if not _ok(lista, 200):
            return False
        if email not in lista.json()["contas"]:
            return True
        existia = True
        return _ok(await ch.chamar("email", "DELETE", f"/email/contas/{email}"), 204, 404)

    await ch.repetir("email", "remover conta", passo)
    if existia:
        db.registrar_acesso(ch.pedido_id, "revogado", "email:conta")


async def remover_github(ch: Chamador, time: str, email: str) -> None:
    existia = False

    async def passo() -> bool:
        nonlocal existia
        lista = await ch.chamar("github", "GET", f"/github/times/{time}/membros")
        if not _ok(lista, 200):
            return False
        if email not in lista.json()["membros"]:
            return True
        existia = True
        return _ok(await ch.chamar("github", "DELETE", f"/github/times/{time}/membros/{email}"), 204)

    await ch.repetir("github", f"remover {time}", passo)
    if existia:
        db.registrar_acesso(ch.pedido_id, "revogado", f"github:{time}")


async def remover_chat(ch: Chamador, canal: str, email: str) -> None:
    existia = False

    async def passo() -> bool:
        nonlocal existia
        lista = await ch.chamar("chat", "GET", f"/chat/canais/{canal}/membros")
        if not _ok(lista, 200):
            return False
        if not any(r["email"] == email for r in lista.json()["registros"]):
            return True
        existia = True
        return _ok(await ch.chamar("chat", "DELETE", f"/chat/canais/{canal}/membros/{email}"), 204)

    await ch.repetir("chat", f"remover {canal}", passo)
    if existia:
        db.registrar_acesso(ch.pedido_id, "revogado", f"chat:{canal}")


async def remover_papeis(ch: Chamador, email: str) -> None:
    """Remove TODAS as atribuições do e-mail na nuvem, inclusive as repetidas."""
    removidos: set[str] = set()

    async def passo() -> bool:
        lista = await ch.chamar("nuvem", "GET", "/nuvem/papeis", params={"email": email})
        if not _ok(lista, 200):
            return False
        atribuicoes = lista.json()["atribuicoes"]
        if not atribuicoes:
            return True
        falhou = False
        for atribuicao in atribuicoes:
            removidos.add(atribuicao["papel"])
            resposta = await ch.chamar("nuvem", "DELETE", f"/nuvem/papeis/{atribuicao['id']}")
            if not _ok(resposta, 204, 404):
                falhou = True
        return not falhou

    await ch.repetir("nuvem", "remover papéis", passo)
    for papel in sorted(removidos):
        db.registrar_acesso(ch.pedido_id, "revogado", f"nuvem:{papel}")
