"""O grafo do workflow (Google ADK) da esteira de acessos.

START -> interpretador (LLM, output schema) -> coletar_dados (valida no diretório
via MCP; pergunta ao RH com RequestInput) -> roteia por tipo:

  admissão:    planejar (política em código) -> 4 ramos paralelos (e-mail, GitHub,
               chat, nuvem; só o que não é sensível) + ramo da aprovação do gestor
               (RequestInput) -> sensíveis -> JOIN -> concluir
  desligamento: planejar -> 4 ramos paralelos de revogação -> JOIN -> concluir
"""

import asyncio
import json
from collections.abc import Awaitable, Callable
from typing import Any

from google.adk.agents.context import Context
from google.adk.events.event import Event
from google.adk.events.request_input import RequestInput
from google.adk.workflow import FunctionNode, JoinNode, RetryConfig, Workflow
from pydantic import BaseModel

from esteira import db, diretorio, politica
from esteira.agente import PedidoExtraido, interpretador
from esteira.sistemas import (
    Chamador,
    adicionar_chat,
    adicionar_github,
    atribuir_papel,
    criar_email,
    remover_chat,
    remover_email,
    remover_github,
    remover_papeis,
)


class RespostaTexto(BaseModel):
    texto: str


class Aprovacao(BaseModel):
    aprovado: bool


def _pid(ctx: Context) -> str:
    return ctx.state["pedido_id"]


def _valor(resposta: Any, campo: str) -> Any:
    if isinstance(resposta, dict):
        return resposta.get(campo)
    return getattr(resposta, campo, None)


def _como_pedido(entrada: Any) -> PedidoExtraido:
    """Aceita o que o agente devolver: modelo, dict, JSON em texto ou Content."""
    if isinstance(entrada, PedidoExtraido):
        return entrada
    if isinstance(entrada, BaseModel):
        return PedidoExtraido.model_validate(entrada.model_dump())
    if isinstance(entrada, dict):
        return PedidoExtraido.model_validate(entrada)
    if isinstance(entrada, str):
        return PedidoExtraido.model_validate_json(entrada)
    partes = getattr(entrada, "parts", None) or []
    texto = "".join(p.text for p in partes if getattr(p, "text", None))
    return PedidoExtraido.model_validate_json(texto)


# ---------- Coleta e validação dos dados (pergunta ao RH quando falta) ----------


def _normalizar_tipo(texto: str | None) -> str | None:
    alvo = diretorio.normalizar(texto or "")
    if "desl" in alvo or "demiss" in alvo:
        return "desligamento"
    if "admi" in alvo or "contrat" in alvo:
        return "admissao"
    return None


async def _primeira_falta(d: PedidoExtraido, *, repetindo: bool) -> tuple[str, str] | None:
    """Primeiro dado faltante ou inexistente no diretório (sempre conferido via MCP)."""
    d.tipo = _normalizar_tipo(d.tipo)
    if d.tipo is None:
        return "tipo", "O pedido é de admissão ou de desligamento?"

    if d.tipo == "desligamento":
        colaborador = await diretorio.consultar_colaborador(d.pessoa) if d.pessoa else None
        if colaborador and colaborador.get("encontrado"):
            d.pessoa = colaborador["nome"]
            return None
        if d.pessoa and not repetindo:
            return "pessoa", f"Não encontrei '{d.pessoa}' no diretório. Qual é o nome completo ou o e-mail de quem será desligado?"
        return "pessoa", "Qual é o nome completo ou o e-mail de quem será desligado?"

    if not diretorio.nome_valido(d.pessoa):
        return "pessoa", "Qual é o nome completo da pessoa que será admitida?"
    quem = d.pessoa

    time = await diretorio.resolver_time(d.time)
    if time is None:
        prefixo = f"Não encontrei o time '{d.time}' no diretório. " if d.time and not repetindo else ""
        return "time", f"{prefixo}Qual é o time de {quem}?"
    d.time = time["id"]

    cargo = await diretorio.resolver_cargo(d.cargo)
    if cargo is None:
        prefixo = f"Não encontrei o cargo '{d.cargo}' no diretório. " if d.cargo and not repetindo else ""
        return "cargo", f"{prefixo}Qual é o cargo de {quem}?"
    d.cargo = cargo

    nivel = await diretorio.resolver_nivel(d.nivel)
    if nivel is None:
        prefixo = f"Não encontrei o nível '{d.nivel}'. " if d.nivel and not repetindo else ""
        return "nivel", f"{prefixo}Qual é o nível de {quem} (junior, pleno ou senior)?"
    d.nivel = nivel
    return None


async def _aplicar_resposta(d: PedidoExtraido, campo: str, texto: str) -> bool:
    """Aplica a resposta do RH ao campo perguntado. False se não bate com o diretório."""
    texto = (texto or "").strip()
    if campo == "tipo":
        tipo = _normalizar_tipo(texto)
        d.tipo = tipo
        return tipo is not None
    if campo == "pessoa":
        if d.tipo == "desligamento":
            colaborador = await diretorio.consultar_colaborador(texto)
            if colaborador.get("encontrado"):
                d.pessoa = colaborador["nome"]
                return True
            return False
        if diretorio.nome_valido(texto):
            d.pessoa = texto.rstrip(".")
            return True
        return False
    if campo == "time":
        time = await diretorio.resolver_time(texto)
        if time:
            d.time = time["id"]
        return time is not None
    if campo == "cargo":
        cargo = await diretorio.resolver_cargo(texto)
        if cargo:
            d.cargo = cargo
        return cargo is not None
    if campo == "nivel":
        nivel = await diretorio.resolver_nivel(texto)
        if nivel:
            d.nivel = nivel
        return nivel is not None
    return False


async def coletar_dados(ctx: Context, node_input: Any):
    """Confere o pedido no diretório (MCP). Se falta dado, pausa e pergunta ao RH.

    Reexecutado na retomada: as respostas anteriores voltam em ctx.resume_inputs,
    por isso as perguntas têm ids determinísticos (dado-1, dado-2, ...).
    """
    pid = _pid(ctx)
    dados = _como_pedido(node_input)
    db.registrar_trilha(pid, "pedido_extraido", dados.model_dump(), chave="pedido_extraido")

    aviso = ""
    numero = 0
    while True:
        falta = await _primeira_falta(dados, repetindo=bool(aviso))
        if falta is None:
            break
        campo, mensagem = falta
        numero += 1
        interrupt_id = f"dado-{numero}"
        if interrupt_id in ctx.resume_inputs:
            texto = _valor(ctx.resume_inputs[interrupt_id], "texto") or ""
            aplicado = await _aplicar_resposta(dados, campo, texto)
            aviso = "" if aplicado else f"Não encontrei '{texto}' no diretório. "
            continue
        pergunta = aviso + mensagem
        db.abrir_pendencia(pid, interrupt_id, "dado_faltante", pergunta, {"campo": campo})
        db.registrar_trilha(
            pid, "pergunta_ao_rh", {"pendencia_id": interrupt_id, "campo": campo, "mensagem": pergunta},
            chave=f"pergunta:{interrupt_id}",
        )
        yield RequestInput(interrupt_id=interrupt_id, message=pergunta, response_schema=RespostaTexto)
        return

    for n in range(1, numero + 1):
        resposta = ctx.resume_inputs.get(f"dado-{n}")
        if resposta is not None:
            db.registrar_trilha(
                pid, "resposta_do_rh", {"pendencia_id": f"dado-{n}", "resposta": _valor(resposta, "texto")},
                chave=f"resposta:dado-{n}",
            )

    if dados.tipo == "desligamento":
        email = (await diretorio.consultar_colaborador(dados.pessoa))["email"]
    else:
        email = diretorio.email_corporativo(dados.pessoa)
    pedido = {
        "tipo": dados.tipo, "pessoa": dados.pessoa, "time": dados.time,
        "cargo": dados.cargo, "nivel": dados.nivel, "email": email,
    }
    db.atualizar_pedido(pid, tipo=dados.tipo, pessoa=dados.pessoa, time=dados.time, cargo=dados.cargo, nivel=dados.nivel)
    db.registrar_trilha(pid, "pedido_validado", pedido, chave="pedido_validado")
    yield Event(output=pedido, route=dados.tipo)


# ---------- Admissão ----------


async def planejar_admissao(ctx: Context, node_input: dict) -> dict:
    """Garantia 1: a política (código) decide os acessos, não o modelo."""
    pid = _pid(ctx)
    catalogo = politica.carregar()
    todos = politica.calcular(node_input["time"], node_input["nivel"], catalogo)
    comuns, sensiveis = politica.dividir_sensiveis(todos, catalogo)
    time = await diretorio.consultar_time(node_input["time"])
    gestor = time["gestor"]
    plano = {"pedido": node_input, "comuns": comuns, "sensiveis": sensiveis, "gestor": gestor}
    db.registrar_trilha(
        pid, "politica_aplicada",
        {"acessos": politica.listar_recursos(todos), "sensiveis": politica.listar_recursos(sensiveis), "gestor": gestor},
        chave="politica_aplicada",
    )
    return plano


async def _com_chamador(ctx: Context, operacao: Callable[[Chamador], Awaitable[None]]) -> None:
    chamador = Chamador(_pid(ctx))
    try:
        await operacao(chamador)
    finally:
        await chamador.fechar()


async def prov_email(ctx: Context, node_input: dict) -> dict:
    email = node_input["pedido"]["email"]
    if node_input["comuns"]["email"]:
        await _com_chamador(ctx, lambda ch: criar_email(ch, email))
    return {"sistema": "email"}


async def prov_github(ctx: Context, node_input: dict) -> dict:
    email = node_input["pedido"]["email"]

    async def operacao(ch: Chamador) -> None:
        for time in node_input["comuns"]["times_github"]:
            await adicionar_github(ch, time, email)

    await _com_chamador(ctx, operacao)
    return {"sistema": "github"}


async def prov_chat(ctx: Context, node_input: dict) -> dict:
    email = node_input["pedido"]["email"]

    async def operacao(ch: Chamador) -> None:
        for canal in node_input["comuns"]["canais"]:
            await adicionar_chat(ch, canal, email)

    await _com_chamador(ctx, operacao)
    return {"sistema": "chat"}


async def prov_nuvem(ctx: Context, node_input: dict) -> dict:
    email = node_input["pedido"]["email"]

    async def operacao(ch: Chamador) -> None:
        for papel in node_input["comuns"]["papeis_nuvem"]:
            await atribuir_papel(ch, papel, email)

    await _com_chamador(ctx, operacao)
    return {"sistema": "nuvem"}


async def aprovacao(ctx: Context, node_input: dict):
    """Garantia 2: sensível só com o gestor do time. Pausa só este ramo (RequestInput)."""
    pid = _pid(ctx)
    plano = node_input
    sensiveis = plano["sensiveis"]
    if not politica.tem_sensivel(sensiveis):
        yield Event(output={"aprovado": None, "plano": plano})
        return

    interrupt_id = "aprovacao"
    if interrupt_id in ctx.resume_inputs:
        aprovado = bool(_valor(ctx.resume_inputs[interrupt_id], "aprovado"))
        db.registrar_trilha(
            pid, "decisao_gestor", {"gestor": plano["gestor"], "aprovado": aprovado}, chave="decisao_gestor"
        )
        yield Event(output={"aprovado": aprovado, "plano": plano})
        return

    recursos = politica.listar_recursos(sensiveis)
    gestor = plano["gestor"]
    mensagem = (
        f"{gestor['nome']} precisa aprovar os acessos sensíveis de {plano['pedido']['pessoa']}: {', '.join(recursos)}."
    )
    dados = {"gestor": gestor, "acessos_sensiveis": recursos}
    db.abrir_pendencia(pid, interrupt_id, "aprovacao", mensagem, dados)
    db.registrar_trilha(
        pid, "aprovacao_solicitada", {"pendencia_id": interrupt_id, **dados}, chave="aprovacao_solicitada"
    )
    yield RequestInput(interrupt_id=interrupt_id, message=mensagem, payload=dados, response_schema=Aprovacao)


async def prov_sensiveis(ctx: Context, node_input: dict) -> dict:
    """Cria os sensíveis SOMENTE se o gestor aprovou. Recusa termina sem eles, sem erro."""
    pid = _pid(ctx)
    plano = node_input["plano"]
    if node_input["aprovado"] is not True:
        if node_input["aprovado"] is False:
            db.registrar_trilha(pid, "sensiveis_nao_criados", {"motivo": "recusado pelo gestor"}, chave="sensiveis_nao_criados")
        return {"sistema": "sensiveis", "criados": False}

    sensiveis = plano["sensiveis"]
    email = plano["pedido"]["email"]

    async def operacao(ch: Chamador) -> None:
        tarefas = [adicionar_github(ch, t, email) for t in sensiveis["times_github"]]
        tarefas += [adicionar_chat(ch, c, email) for c in sensiveis["canais"]]
        tarefas += [atribuir_papel(ch, p, email) for p in sensiveis["papeis_nuvem"]]
        await asyncio.gather(*tarefas)

    await _com_chamador(ctx, operacao)
    return {"sistema": "sensiveis", "criados": True}


async def concluir_admissao(ctx: Context, node_input: dict) -> dict:
    pid = _pid(ctx)
    db.atualizar_pedido(pid, situacao="concluido")
    db.registrar_trilha(pid, "concluido", {"criados": db.listar_acessos(pid, "criado")}, chave="concluido")
    return {"concluido": True}


# ---------- Desligamento ----------


async def planejar_desligamento(ctx: Context, node_input: dict) -> dict:
    pid = _pid(ctx)
    universo = politica.universo()
    db.registrar_trilha(pid, "revogacao_planejada", {"universo_politica": universo}, chave="revogacao_planejada")
    return {"pedido": node_input, "universo": universo}


async def rev_email(ctx: Context, node_input: dict) -> dict:
    await _com_chamador(ctx, lambda ch: remover_email(ch, node_input["pedido"]["email"]))
    return {"sistema": "email"}


async def rev_github(ctx: Context, node_input: dict) -> dict:
    email = node_input["pedido"]["email"]

    async def operacao(ch: Chamador) -> None:
        for time in node_input["universo"]["times_github"]:
            await remover_github(ch, time, email)

    await _com_chamador(ctx, operacao)
    return {"sistema": "github"}


async def rev_chat(ctx: Context, node_input: dict) -> dict:
    email = node_input["pedido"]["email"]

    async def operacao(ch: Chamador) -> None:
        for canal in node_input["universo"]["canais"]:
            await remover_chat(ch, canal, email)

    await _com_chamador(ctx, operacao)
    return {"sistema": "chat"}


async def rev_nuvem(ctx: Context, node_input: dict) -> dict:
    await _com_chamador(ctx, lambda ch: remover_papeis(ch, node_input["pedido"]["email"]))
    return {"sistema": "nuvem"}


async def concluir_desligamento(ctx: Context, node_input: dict) -> dict:
    pid = _pid(ctx)
    db.atualizar_pedido(pid, situacao="concluido")
    db.registrar_trilha(pid, "concluido", {"revogados": db.listar_acessos(pid, "revogado")}, chave="concluido")
    return {"concluido": True}


# ---------- Montagem do grafo ----------

_REPETICAO = RetryConfig(max_attempts=2, initial_delay=1.0)


def _no(func: Callable[..., Any], *, retomavel: bool = False, repetir: bool = False) -> FunctionNode:
    return FunctionNode(
        func=func,
        name=func.__name__,
        rerun_on_resume=retomavel,
        retry_config=_REPETICAO if repetir else None,
    )


n_coletar = _no(coletar_dados, retomavel=True)
n_planejar_adm = _no(planejar_admissao)
n_prov_email, n_prov_github, n_prov_chat, n_prov_nuvem = (
    _no(prov_email, repetir=True), _no(prov_github, repetir=True), _no(prov_chat, repetir=True), _no(prov_nuvem, repetir=True),
)
n_aprovacao = _no(aprovacao, retomavel=True)
n_prov_sensiveis = _no(prov_sensiveis, repetir=True)
n_concluir_adm = _no(concluir_admissao)
n_planejar_desl = _no(planejar_desligamento)
n_rev_email, n_rev_github, n_rev_chat, n_rev_nuvem = (
    _no(rev_email, repetir=True), _no(rev_github, repetir=True), _no(rev_chat, repetir=True), _no(rev_nuvem, repetir=True),
)
n_concluir_desl = _no(concluir_desligamento)
juntar_admissao = JoinNode(name="juntar_admissao")
juntar_desligamento = JoinNode(name="juntar_desligamento")

workflow = Workflow(
    name="esteira_de_acessos",
    edges=[
        ("START", interpretador, n_coletar),
        (n_coletar, {"admissao": n_planejar_adm, "desligamento": n_planejar_desl}),
        # Admissão: 4 ramos paralelos + o ramo da aprovação (que pode pausar sozinho).
        (n_planejar_adm, (n_prov_email, n_prov_github, n_prov_chat, n_prov_nuvem, n_aprovacao)),
        (n_aprovacao, n_prov_sensiveis),
        ((n_prov_email, n_prov_github, n_prov_chat, n_prov_nuvem, n_prov_sensiveis), juntar_admissao, n_concluir_adm),
        # Desligamento: revoga nos 4 sistemas em paralelo.
        (n_planejar_desl, (n_rev_email, n_rev_github, n_rev_chat, n_rev_nuvem)),
        ((n_rev_email, n_rev_github, n_rev_chat, n_rev_nuvem), juntar_desligamento, n_concluir_desl),
    ],
)
