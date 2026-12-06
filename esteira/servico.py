"""Orquestra o Runner do ADK e o armazenamento dos pedidos.

- Sessões e eventos do ADK ficam em SQLite (DatabaseSessionService): é isso que faz
  um pedido parado esperando resposta humana sobreviver a um reinício da API.
- Pedidos, pendências, acessos e trilha ficam em var/esteira.db (esteira/db.py).
"""

import asyncio
import logging
import uuid
from typing import Any

from google.adk.runners import Runner
from google.adk.sessions import DatabaseSessionService
from google.adk.workflow.utils._workflow_hitl_utils import create_request_input_response
from google.genai import types

from esteira import db
from esteira.config import APP_NAME, DB_SESSOES_URL, USER_ID
from esteira.fluxo import workflow

log = logging.getLogger("esteira")


class PedidoInexistente(Exception):
    pass


class PendenciaInexistente(Exception):
    """Não há pendência aberta com esse id neste pedido (HTTP 409)."""


class RespostaInvalida(Exception):
    """A resposta não tem o formato que a pendência espera (HTTP 422)."""


class Esteira:
    def __init__(self) -> None:
        db.iniciar()
        self.sessoes = DatabaseSessionService(db_url=DB_SESSOES_URL)
        self.runner = Runner(node=workflow, app_name=APP_NAME, session_service=self.sessoes)
        self._travas: dict[str, asyncio.Lock] = {}

    # ---------- Casos de uso ----------

    async def abrir(self, texto: str) -> dict[str, Any]:
        pedido_id = str(uuid.uuid4())
        db.criar_pedido(pedido_id, texto)
        db.registrar_trilha(pedido_id, "pedido_recebido", {"texto": texto})
        await self.sessoes.create_session(
            app_name=APP_NAME, user_id=USER_ID, session_id=pedido_id, state={"pedido_id": pedido_id}
        )
        mensagem = types.Content(role="user", parts=[types.Part(text=texto)])
        await self._executar(pedido_id, mensagem)
        return self.visao(pedido_id)

    async def responder(self, pedido_id: str, pendencia_id: str, resposta: dict[str, Any]) -> dict[str, Any]:
        if db.obter_pedido(pedido_id) is None:
            raise PedidoInexistente(pedido_id)
        pendencia = db.pendencia_aberta(pedido_id)
        if pendencia is None or pendencia["id"] != pendencia_id:
            raise PendenciaInexistente(pendencia_id)

        if pendencia["tipo"] == "aprovacao":
            if not isinstance(resposta.get("aprovado"), bool):
                raise RespostaInvalida("a resposta de uma aprovação é {\"aprovado\": true|false}")
            conteudo = {"aprovado": resposta["aprovado"]}
        else:
            if not isinstance(resposta.get("texto"), str) or not resposta["texto"].strip():
                raise RespostaInvalida("a resposta de um dado faltante é {\"texto\": \"...\"}")
            conteudo = {"texto": resposta["texto"]}

        # Fecha antes de retomar: uma segunda resposta ao mesmo id recebe 409 e não executa nada.
        if not db.fechar_pendencia(pedido_id, pendencia_id):
            raise PendenciaInexistente(pendencia_id)
        db.atualizar_pedido(pedido_id, situacao="em_andamento")
        mensagem = types.Content(
            role="user", parts=[create_request_input_response(pendencia_id, conteudo)]
        )
        await self._executar(pedido_id, mensagem)
        return self.visao(pedido_id)

    # ---------- Execução ----------

    async def _executar(self, pedido_id: str, mensagem: types.Content) -> None:
        trava = self._travas.setdefault(pedido_id, asyncio.Lock())
        async with trava:
            try:
                async for _evento in self.runner.run_async(
                    user_id=USER_ID, session_id=pedido_id, new_message=mensagem
                ):
                    pass
            except Exception as erro:  # noqa: BLE001
                log.exception("workflow do pedido %s falhou", pedido_id)
                db.atualizar_pedido(pedido_id, situacao="falhou", erro=str(erro))
                db.registrar_trilha(pedido_id, "erro", {"erro": str(erro)})
                return
            self._assentar(pedido_id)

    @staticmethod
    def _assentar(pedido_id: str) -> None:
        """Depois que o workflow para: concluído, aguardando alguém ou falhou."""
        pedido = db.obter_pedido(pedido_id)
        if pedido["situacao"] == "concluido":
            return
        if db.pendencia_aberta(pedido_id):
            db.atualizar_pedido(pedido_id, situacao="aguardando_resposta")
        else:
            db.atualizar_pedido(pedido_id, situacao="falhou", erro="o workflow terminou sem concluir")
            db.registrar_trilha(pedido_id, "erro", {"erro": "o workflow terminou sem concluir"})

    # ---------- Consultas ----------

    def visao(self, pedido_id: str) -> dict[str, Any]:
        pedido = db.obter_pedido(pedido_id)
        if pedido is None:
            raise PedidoInexistente(pedido_id)
        pendencia = None
        aberta = db.pendencia_aberta(pedido_id)
        if aberta and pedido["situacao"] == "aguardando_resposta":
            pendencia = {"id": aberta["id"], "tipo": aberta["tipo"], "mensagem": aberta["mensagem"]}
            if aberta["tipo"] == "aprovacao":
                pendencia["gestor"] = aberta["dados"]["gestor"]
                pendencia["acessos_sensiveis"] = aberta["dados"]["acessos_sensiveis"]
        return {
            "pedido_id": pedido_id,
            "situacao": pedido["situacao"],
            "pendencia": pendencia,
            "pedido": {k: pedido[k] for k in ("tipo", "pessoa", "time", "cargo", "nivel")},
            "acessos": {
                "criados": db.listar_acessos(pedido_id, "criado"),
                "revogados": db.listar_acessos(pedido_id, "revogado"),
            },
        }

    def trilha(self, pedido_id: str) -> list[dict[str, Any]]:
        if db.obter_pedido(pedido_id) is None:
            raise PedidoInexistente(pedido_id)
        return db.listar_trilha(pedido_id)
