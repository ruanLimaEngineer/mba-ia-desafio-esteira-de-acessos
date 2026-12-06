"""Armazenamento do que precisa sobreviver a um reinício: pedidos, pendências,
acessos e a trilha de auditoria. SQLite em var/esteira.db."""

import json
import sqlite3
from datetime import datetime, timezone
from typing import Any

from esteira.config import DB_PEDIDOS

ESQUEMA = """
CREATE TABLE IF NOT EXISTS pedidos (
    id TEXT PRIMARY KEY,
    texto TEXT NOT NULL,
    tipo TEXT, pessoa TEXT, time TEXT, cargo TEXT, nivel TEXT,
    situacao TEXT NOT NULL DEFAULT 'em_andamento',
    erro TEXT,
    criado_em TEXT NOT NULL, atualizado_em TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pendencias (
    pedido_id TEXT NOT NULL, id TEXT NOT NULL, tipo TEXT NOT NULL,
    mensagem TEXT NOT NULL, dados TEXT, aberta INTEGER NOT NULL DEFAULT 1,
    criada_em TEXT NOT NULL,
    PRIMARY KEY (pedido_id, id)
);
CREATE TABLE IF NOT EXISTS acessos (
    pedido_id TEXT NOT NULL, tipo TEXT NOT NULL, recurso TEXT NOT NULL,
    PRIMARY KEY (pedido_id, tipo, recurso)
);
CREATE TABLE IF NOT EXISTS trilha (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pedido_id TEXT NOT NULL, horario TEXT NOT NULL, etapa TEXT NOT NULL,
    detalhe TEXT, chave TEXT,
    UNIQUE (pedido_id, chave)
);
"""


def agora() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _conectar() -> sqlite3.Connection:
    conexao = sqlite3.connect(DB_PEDIDOS, timeout=30)
    conexao.row_factory = sqlite3.Row
    return conexao


def iniciar() -> None:
    with _conectar() as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript(ESQUEMA)


def _executar(sql: str, parametros: tuple = ()) -> None:
    with _conectar() as c:
        c.execute(sql, parametros)


def _consultar(sql: str, parametros: tuple = ()) -> list[sqlite3.Row]:
    with _conectar() as c:
        return c.execute(sql, parametros).fetchall()


# Pedidos


def criar_pedido(pedido_id: str, texto: str) -> None:
    _executar(
        "INSERT INTO pedidos (id, texto, criado_em, atualizado_em) VALUES (?, ?, ?, ?)",
        (pedido_id, texto, agora(), agora()),
    )


def atualizar_pedido(pedido_id: str, **campos: Any) -> None:
    if not campos:
        return
    colunas = ", ".join(f"{k} = ?" for k in campos)
    _executar(
        f"UPDATE pedidos SET {colunas}, atualizado_em = ? WHERE id = ?",
        (*campos.values(), agora(), pedido_id),
    )


def obter_pedido(pedido_id: str) -> dict[str, Any] | None:
    linhas = _consultar("SELECT * FROM pedidos WHERE id = ?", (pedido_id,))
    return dict(linhas[0]) if linhas else None


# Pendências


def abrir_pendencia(pedido_id: str, pendencia_id: str, tipo: str, mensagem: str, dados: dict | None) -> None:
    _executar(
        "INSERT OR IGNORE INTO pendencias (pedido_id, id, tipo, mensagem, dados, criada_em) VALUES (?, ?, ?, ?, ?, ?)",
        (pedido_id, pendencia_id, tipo, mensagem, json.dumps(dados or {}, ensure_ascii=False), agora()),
    )


def pendencia_aberta(pedido_id: str) -> dict[str, Any] | None:
    linhas = _consultar(
        "SELECT * FROM pendencias WHERE pedido_id = ? AND aberta = 1 ORDER BY criada_em DESC LIMIT 1",
        (pedido_id,),
    )
    if not linhas:
        return None
    pendencia = dict(linhas[0])
    pendencia["dados"] = json.loads(pendencia["dados"] or "{}")
    return pendencia


def fechar_pendencia(pedido_id: str, pendencia_id: str) -> bool:
    """Marca a pendência como respondida. False se não existir aberta (resposta repetida)."""
    with _conectar() as c:
        cursor = c.execute(
            "UPDATE pendencias SET aberta = 0 WHERE pedido_id = ? AND id = ? AND aberta = 1",
            (pedido_id, pendencia_id),
        )
        return cursor.rowcount == 1


# Acessos


def registrar_acesso(pedido_id: str, tipo: str, recurso: str) -> None:
    _executar("INSERT OR IGNORE INTO acessos (pedido_id, tipo, recurso) VALUES (?, ?, ?)", (pedido_id, tipo, recurso))


def listar_acessos(pedido_id: str, tipo: str) -> list[str]:
    linhas = _consultar("SELECT recurso FROM acessos WHERE pedido_id = ? AND tipo = ? ORDER BY rowid", (pedido_id, tipo))
    return [linha["recurso"] for linha in linhas]


# Trilha


def registrar_trilha(pedido_id: str, etapa: str, detalhe: Any = None, chave: str | None = None) -> None:
    """Acrescenta um item à trilha. Com `chave`, o mesmo item não é gravado duas vezes
    (necessário porque nós do workflow podem ser reexecutados na retomada)."""
    _executar(
        "INSERT OR IGNORE INTO trilha (pedido_id, horario, etapa, detalhe, chave) VALUES (?, ?, ?, ?, ?)",
        (pedido_id, agora(), etapa, json.dumps(detalhe, ensure_ascii=False, default=str), chave),
    )


def listar_trilha(pedido_id: str) -> list[dict[str, Any]]:
    linhas = _consultar("SELECT horario, etapa, detalhe FROM trilha WHERE pedido_id = ? ORDER BY id", (pedido_id,))
    return [
        {"horario": l["horario"], "etapa": l["etapa"], "detalhe": json.loads(l["detalhe"]) if l["detalhe"] else None}
        for l in linhas
    ]
