"""Política de acessos aplicada EM CÓDIGO (Garantia 1).

O modelo nunca escolhe acesso: a lista sai de dados/politica.json somando o
bloco `todos`, o bloco do time e o bloco do nível. Nada aqui importa `nimbus/`.
"""

import json
from typing import Any

from esteira.config import CAMINHO_POLITICA

CHAVES = ("times_github", "canais", "papeis_nuvem")


def carregar() -> dict[str, Any]:
    with CAMINHO_POLITICA.open(encoding="utf-8") as arquivo:
        return json.load(arquivo)


def _sem_repetir(itens: list[str]) -> list[str]:
    return list(dict.fromkeys(itens))


def calcular(time: str, nivel: str, politica: dict[str, Any] | None = None) -> dict[str, Any]:
    """Acessos previstos para um time e um nível (soma dos três blocos)."""
    politica = politica or carregar()
    camadas = (
        politica.get("todos", {}),
        politica.get("por_time", {}).get(time, {}),
        politica.get("por_nivel", {}).get(nivel, {}),
    )
    acessos: dict[str, Any] = {"email": any(c.get("email", False) for c in camadas)}
    for chave in CHAVES:
        acessos[chave] = _sem_repetir([x for c in camadas for x in c.get(chave, [])])
    return acessos


def dividir_sensiveis(acessos: dict[str, Any], politica: dict[str, Any] | None = None):
    """Separa os acessos em (comuns, sensíveis) conforme o bloco `sensiveis`."""
    politica = politica or carregar()
    sensiveis_politica = politica.get("sensiveis", {})
    comuns: dict[str, Any] = {"email": acessos["email"]}
    sensiveis: dict[str, Any] = {"email": False}
    for chave in CHAVES:
        marcados = set(sensiveis_politica.get(chave, []))
        comuns[chave] = [a for a in acessos[chave] if a not in marcados]
        sensiveis[chave] = [a for a in acessos[chave] if a in marcados]
    return comuns, sensiveis


def tem_sensivel(sensiveis: dict[str, Any]) -> bool:
    return any(sensiveis[c] for c in CHAVES)


def universo(politica: dict[str, Any] | None = None) -> dict[str, list[str]]:
    """Todos os times, canais e papéis que aparecem em qualquer bloco da política."""
    politica = politica or carregar()
    blocos = [politica.get("todos", {}), politica.get("sensiveis", {})]
    blocos += list(politica.get("por_time", {}).values())
    blocos += list(politica.get("por_nivel", {}).values())
    return {c: _sem_repetir([x for b in blocos for x in b.get(c, [])]) for c in CHAVES}


def listar_recursos(acessos: dict[str, Any]) -> list[str]:
    """Nomes legíveis dos acessos, ex.: github:risco, chat:geral."""
    itens = []
    if acessos.get("email"):
        itens.append("email:conta")
    itens += [f"github:{t}" for t in acessos.get("times_github", [])]
    itens += [f"chat:{c}" for c in acessos.get("canais", [])]
    itens += [f"nuvem:{p}" for p in acessos.get("papeis_nuvem", [])]
    return itens
