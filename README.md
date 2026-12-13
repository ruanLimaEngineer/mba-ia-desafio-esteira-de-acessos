# Acesso na medida: a esteira de acessos da Nimbus

Um pedido do RH em texto livre vira **exatamente** os acessos previstos na política, criados **uma única vez**, nos quatro sistemas (e-mail, GitHub, chat e nuvem), com aprovação do gestor para o que é sensível.

> O modelo lê o pedido, a política decide o acesso e o código garante que ele aconteça uma vez só.

Construído com **Google ADK 2.16.0** (série 2), Python 3.12 e `uv`. O enunciado original está no repositório base: https://github.com/devfullcycle/mba-ia-desafio-esteira-de-acessos

## Arquitetura

```
POST /pedidos ─► Runner (ADK) ─► Workflow "esteira_de_acessos"

START
  └─► interpretador          LlmAgent (Gemini) com output schema: só EXTRAI tipo, pessoa, time, cargo, nível
        └─► coletar_dados    valida tudo no diretório via MCP; se falta/não existe, pausa (RequestInput) e pergunta ao RH
              ├─ admissao ─► planejar_admissao     aplica dados/politica.json em código e separa os sensíveis
              │               ├─► prov_email   ┐
              │               ├─► prov_github  │ 4 ramos PARALELOS (só o que não é sensível)
              │               ├─► prov_chat    │
              │               ├─► prov_nuvem   ┘
              │               └─► aprovacao ─► prov_sensiveis   ramo do gestor (RequestInput); pausa só ele
              │                      todos ─► JOIN (juntar_admissao) ─► concluir_admissao
              └─ desligamento ─► planejar_desligamento
                                  └─► rev_email | rev_github | rev_chat | rev_nuvem  (4 ramos paralelos)
                                         └─► JOIN (juntar_desligamento) ─► concluir_desligamento
```

| Nó | Tipo | Por quê |
|---|---|---|
| `interpretador` | agente (`LlmAgent`, `output_schema=PedidoExtraido`) | É a única parte que precisa de linguagem natural. Ele não decide nada: devolve campos tipados. |
| `coletar_dados` | nó de código | Confere time, cargo, nível e pessoa **no diretório pelo MCP**. Sem dado ou com dado inexistente, pausa e pergunta, sem inventar valor e sem criar nada. |
| `planejar_*` | nó de código | Calcula os acessos pela política (determinístico). |
| `prov_*` / `rev_*` | nós de código em paralelo | Um ramo por sistema; cada um é idempotente (ver Garantia 3). |
| `aprovacao` | nó de código com `RequestInput` | Pede o aval do gestor do time. Só este ramo pausa; os irmãos seguem até o fim. |
| `juntar_*` | `JoinNode` | O pedido só conclui quando todos os ramos terminam. |

Arquivos:

| Arquivo | Papel |
|---|---|
| [esteira/agente.py](esteira/agente.py) | agente interpretador e o schema `PedidoExtraido` |
| [esteira/fluxo.py](esteira/fluxo.py) | o grafo do workflow e todos os nós |
| [esteira/politica.py](esteira/politica.py) | política em código (não importa nada de `nimbus/`) |
| [esteira/diretorio.py](esteira/diretorio.py) | cliente MCP do diretório e resolução de texto livre |
| [esteira/sistemas.py](esteira/sistemas.py) | provisionamento/revogação idempotentes e repetição |
| [esteira/servico.py](esteira/servico.py) | Runner, sessões persistidas, abertura e retomada de pedidos |
| [esteira/db.py](esteira/db.py) | pedidos, pendências, acessos e trilha (SQLite) |
| [esteira/api.py](esteira/api.py) | rotas do contrato |

## Garantias

**1. Quem decide acesso é a política.** [esteira/politica.py](esteira/politica.py) `calcular()` soma `todos` + `por_time` + `por_nivel` de `dados/politica.json` e `dividir_sensiveis()` separa o bloco `sensiveis`. É chamado em `planejar_admissao` ([esteira/fluxo.py](esteira/fluxo.py)). O agente só devolve `PedidoExtraido` (time, cargo, nível); ele nunca emite uma lista de acessos, e o código nem lê acesso nenhum da saída do modelo.

**2. Nada sensível sem o gestor.** O nó `aprovacao` ([esteira/fluxo.py](esteira/fluxo.py)) dá `yield RequestInput(...)` com o gestor do time (vindo do diretório via MCP) e os acessos sensíveis no `payload`. `prov_sensiveis` só executa com `aprovado is True`; recusa termina o pedido sem os sensíveis e sem erro. Os acessos comuns são criados nos outros ramos enquanto a decisão não chega. A pendência está em SQLite e a sessão do ADK também (`DatabaseSessionService`), então o pedido sobrevive a reinício e continua de onde parou. Responder duas vezes: `Esteira.responder()` fecha a pendência antes de retomar, e a segunda resposta recebe `409`.

**3. Cada acesso acontece uma vez só.** [esteira/sistemas.py](esteira/sistemas.py): todo passo é *consultar o estado real → agir só se faltar → repetir até o estado final ser o esperado*.
- `503` (sem efeito): a repetição tenta de novo.
- `504` com efeito gravado (`grava_e_falha`): a repetição consulta antes, vê que o acesso já existe e **não cria de novo**. Nunca cria-e-limpa-depois.
- Chat: além da consulta, usa `Idempotency-Key` determinística (`pedido:canal:email`).
- Nuvem (sem chave de idempotência): a consulta a `GET /nuvem/papeis?email=` antes de cada `POST` é a defesa.
- Espera crescente (0,4 s até 4 s), até 15 tentativas por passo, e `RetryConfig` do ADK como segunda camada nos nós.

**4. Os quatro sistemas em paralelo.** Em `fluxo.py`, `planejar_admissao` faz fan-out para `prov_email`, `prov_github`, `prov_chat` e `prov_nuvem` (e para `aprovacao`), e um `JoinNode` (`juntar_admissao`) espera todos. No `GET /admin/registro` dos sistemas, as chamadas de sistemas diferentes aparecem com intervalos sobrepostos.

**5. Desligamento não deixa sobra.** `planejar_desligamento` usa `politica.universo()` (todo time, canal e papel que aparece em qualquer bloco da política, inclusive sensíveis) e `rev_*` revogam nos 4 sistemas em paralelo, insistindo até o estado estar limpo (`remover_*` em [esteira/sistemas.py](esteira/sistemas.py)). Na nuvem remove **todas** as atribuições do e-mail, inclusive repetidas; no chat o `DELETE` remove todos os registros do canal. Só o e-mail da pessoa entra nas chamadas, então ninguém mais é afetado.

**Trilha de auditoria.** A tabela `trilha` ([esteira/db.py](esteira/db.py)) recebe: pedido recebido, pedido extraído pelo agente, perguntas ao RH e respostas, política aplicada, decisão do gestor e **cada chamada aos sistemas** com o resultado. É gravada pelos próprios nós (não por plugin), porque a saída de um agente não chega ao plugin como saída de nó. Está em SQLite, então continua disponível depois do reinício.

### Limitações do framework encontradas

- A saída do `LlmAgent` não chega a plugins como saída de nó; por isso a trilha é gravada nos nós (`coletar_dados` registra o pedido extraído).
- Um nó que pausa (`RequestInput`) é **reexecutado** na retomada. Por isso as perguntas ao RH têm ids determinísticos (`dado-1`, `dado-2`, ...) e as gravações da trilha usam chave única (`INSERT OR IGNORE`).

## Como rodar

### Pré-requisitos

- Python 3.12+ e [`uv`](https://docs.astral.sh/uv/)
- Chave do Google AI Studio (https://aistudio.google.com/apikey)

### Variáveis do `.env`

```bash
cp .env.example .env
```

| Variável | Para quê |
|---|---|
| `GOOGLE_API_KEY` | chave do Google AI Studio |
| `GOOGLE_LLM_MODEL` | modelo Gemini do interpretador (consulte os disponíveis na sua conta) |
| `NIMBUS_SISTEMAS_URL` | sistemas simulados (padrão `http://localhost:8100`) |
| `NIMBUS_DIRETORIO_URL` | diretório MCP (padrão `http://localhost:8765/mcp`) |
| `ESTEIRA_HOST` / `ESTEIRA_PORTA` | API (padrão `127.0.0.1:8000`) |

O `.env` não é versionado.

### Subir (três terminais, a partir da raiz do projeto)

```bash
uv sync

uv run nimbus-sistemas      # terminal 1: sistemas simulados em http://localhost:8100
uv run nimbus-diretorio     # terminal 2: diretório MCP em http://localhost:8765/mcp
uv run python -m esteira    # terminal 3: a API em http://localhost:8000  (atalho: uv run esteira-api)
```

### Exemplo

```bash
curl -s localhost:8100/admin/reset -X POST
curl -s localhost:8000/pedidos -H 'Content-Type: application/json' \
  -d '{"texto": "Admissão da Carla Mendes, engenheira de software plena no time de Risco, início em 10/03."}'

uv run nimbus-verificar --pessoa carla.mendes@nimbus.dev --time risco --cargo engenheiro-de-software --nivel pleno
```

Rotas: `POST /pedidos`, `POST /pedidos/{id}/respostas`, `GET /pedidos/{id}`, `GET /pedidos/{id}/trilha`.

Dados persistidos em `var/` (`esteira.db` e `adk-sessoes.db`), ignorada pelo Git. Para recomeçar do zero, apague essa pasta.

## Status

Fluxo do avaliador **executado de verdade** (passos 1 a 12), com a API em `localhost:8101` (a porta 8000 estava ocupada por outro projeto na máquina de teste; o padrão documentado continua 8000), Gemini `gemini-3.5-flash-lite` e os serviços Nimbus nas portas padrão (8100 e 8765):

| Passo | Resultado |
|---|---|
| 2 Carla (Risco, pleno) | concluído sem pendência; `nimbus-verificar` CONFORME; chamadas a sistemas diferentes com intervalos sobrepostos no `/admin/registro` |
| 3-4 Rodrigo | sem time: `dado_faltante` e nada criado; "Jurídico" (inexistente) gera nova pergunta; "Dados" conclui e o verificador dá CONFORME |
| 5-6 Beatriz | pendência de aprovação com a gestora Sofia Arantes; sensíveis ausentes; recusa conclui; `--sem-sensiveis` CONFORME |
| 7 Tiago | pendência sobrevive a reinício da API; aprovação cria os sensíveis (verificador CONFORME); resposta repetida recebe 409 |
| 8 Renata | com chat indisponível (3x) e nuvem gravando e falhando (1x): conclui, verificador CONFORME, um registro por canal e uma atribuição por papel, zero efeitos `duplicado` no registro |
| 9 Marcos | desligamento conclui, `--desligado` CONFORME, estado da Priscila inalterado |
| 10 Priscila | com e-mail indisponível (2x): conclui, `--desligado` CONFORME |
| 11 Trilha | traz pedido recebido/extraído, política, solicitação e decisão do gestor e 20 chamadas aos sistemas; `var/diretorio-consultas.log` tem as consultas |
| 12 Repositório | ADK 2.16.0 fixado; `dados/`, `nimbus/` e `testes/` idênticos ao base; chave não versionada |

Correção feita durante os testes: o Gemini devolveu `503 UNAVAILABLE` (alta demanda) no `gemini-3.5-flash`, e o pedido ficava como `falhou`. O agente agora repete 408/429/5xx com espera crescente, e o modelo padrão passou para `gemini-3.5-flash-lite`.

Limitações conhecidas: enquanto há uma pendência aberta, o campo `pedido` da resposta pode vir com campos nulos (o que o agente extraiu fica na trilha).

Suíte fornecida (`testes/`, não alterada): `uv run pytest -q` → **10 passed** (executado em 2026-12-13).
