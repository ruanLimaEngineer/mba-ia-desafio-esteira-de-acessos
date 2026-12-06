"""O agente que LÊ o pedido do RH. Ele só extrai campos: quem decide o acesso é a política."""

from google.adk.agents import LlmAgent
from google.genai import types
from pydantic import BaseModel, Field

from esteira.config import MODELO


class PedidoExtraido(BaseModel):
    """Pedido estruturado extraído do texto livre do RH."""

    tipo: str | None = Field(default=None, description="'admissao' ou 'desligamento'; null se não estiver claro")
    pessoa: str | None = Field(default=None, description="nome completo da pessoa, como escrito no pedido")
    time: str | None = Field(default=None, description="time citado no pedido (ex.: Risco); null se não citado")
    cargo: str | None = Field(default=None, description="cargo citado (ex.: engenheiro de software); null se não citado")
    nivel: str | None = Field(default=None, description="'junior', 'pleno' ou 'senior' (sem acento); null se não citado")


INSTRUCAO = """Você lê pedidos de acesso escritos pelo RH da Nimbus, em português, e os transforma em dados estruturados.
Você NÃO decide acessos, NÃO consulta políticas e NÃO inventa valores.

Extraia apenas o que está escrito no pedido:
- tipo: 'admissao' (entrada, contratação, começa, entra) ou 'desligamento' (saída, último dia, demissão, desligar).
- pessoa: o nome completo da pessoa, exatamente como aparece.
- time: o time citado, como escrito (ex.: Risco, Plataforma, Pagamentos, Dados). Não corrija nem adivinhe.
- cargo: o cargo citado, como escrito (ex.: engenheira de software, analista de produto).
- nivel: junior, pleno ou senior, sem acento (júnior vira junior, sênior vira senior).

Se uma informação não estiver no texto, use null. Ignore datas, horários e comentários. No desligamento, só o tipo e a pessoa importam."""

interpretador = LlmAgent(
    name="interpretador",
    model=MODELO,
    description="Transforma o pedido em texto livre do RH em um pedido estruturado.",
    instruction=INSTRUCAO,
    output_schema=PedidoExtraido,
    # O Gemini devolve 503/429 em picos de demanda: repete com espera crescente em vez de falhar o pedido.
    generate_content_config=types.GenerateContentConfig(
        temperature=0,
        http_options=types.HttpOptions(
            retry_options=types.HttpRetryOptions(
                attempts=6, initial_delay=2.0, max_delay=30.0, exp_base=2.0,
                http_status_codes=[408, 429, 500, 502, 503, 504],
            )
        ),
    ),
)
