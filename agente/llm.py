"""
Uso do GPT (opcional): só EXTRAI campos de pedidos fora do padrão. Nunca decide nem redige permissões.

Quando entra: a extração por regras não reconheceu o fornecedor (ex.: texto muito livre no chat).
Garantias:
  - saída em JSON estruturado, temperatura 0;
  - o nome devolvido pelo GPT é revalidado contra o cadastro (não dá para "inventar" fornecedor);
  - sem OPENAI_API_KEY o agente funciona normalmente, só sem esse fallback.
"""
import json
import os
from datetime import date

from agente.agente import Pedido, extrair_fornecedor

MODELO = os.getenv("OPENAI_MODEL", "gpt-4o-mini")

# Preço por 1 milhão de tokens (US$): entrada, saída. Tabela oficial da OpenAI, conferida em 11/12/2026:
# https://developers.openai.com/api/docs/pricing  (atualize aqui se o preço ou o modelo mudar)
PRECOS_USD_1M = {"gpt-4o-mini": (0.15, 0.60), "gpt-4.1-mini": (0.40, 1.60)}
COTACAO_USD_BRL = float(os.getenv("USD_BRL", "5.50"))


def custo(modelo: str, tokens_entrada: int, tokens_saida: int) -> tuple[float | None, float | None]:
    """Custo de uma chamada em (US$, R$): tokens / 1.000.000 x preço do milhão. Modelo sem preço -> (None, None)."""
    if modelo not in PRECOS_USD_1M:
        return None, None
    preco_entrada, preco_saida = PRECOS_USD_1M[modelo]
    usd = tokens_entrada / 1_000_000 * preco_entrada + tokens_saida / 1_000_000 * preco_saida
    return usd, usd * COTACAO_USD_BRL

PROMPT = """Você extrai dados de pedidos de comprovante de pagamento (português).
Responda APENAS um JSON com as chaves:
  "fornecedor": nome da empresa citada, com a grafia corrigida em português (letras repetidas, troca de
                letras, acentos: "Pampaas colucoes" -> "Pampa Soluções"), ou null. Corrija só a escrita do
                nome que está no texto: nunca troque por outra empresa nem deduza um nome que não foi escrito,
  "valor": número em reais (ex.: 1234.56) ou null,
  "valor_aproximado": true se o valor for aproximado ("uns", "cerca de", "mil"), senão false,
  "data": "AAAA-MM-DD" se houver dia e mês (ano padrão 2026) ou null,
  "mes": número do mês se só o mês for citado, ou null,
  "protocolo": código PAG-AAAA-NNNNNN se citado, ou null.
Não invente: campo ausente no texto = null."""


def disponivel() -> bool:
    return bool(os.getenv("OPENAI_API_KEY"))


def extrair_com_llm(texto: str, pedido_regras: Pedido, base) -> Pedido:
    """Completa o Pedido extraído por regras com o que o GPT encontrar. Falha -> devolve o original."""
    if not disponivel():
        return pedido_regras
    p = pedido_regras
    uso = {"usou_ia": "sim", "modelo": MODELO, "tokens_entrada": 0, "tokens_saida": 0,
           "custo_usd": 0.0, "custo_brl": 0.0}
    try:
        from openai import OpenAI
        resposta = OpenAI().chat.completions.create(
            model=MODELO, temperature=0, response_format={"type": "json_object"},
            messages=[{"role": "system", "content": PROMPT}, {"role": "user", "content": texto}],
            timeout=20,
        )
        if resposta.usage:  # tokens consumidos de fato, como a OpenAI cobra
            uso["tokens_entrada"] = resposta.usage.prompt_tokens
            uso["tokens_saida"] = resposta.usage.completion_tokens
            uso["custo_usd"], uso["custo_brl"] = custo(MODELO, uso["tokens_entrada"], uso["tokens_saida"])
        dados = json.loads(resposta.choices[0].message.content)
    except Exception as erro:  # rede, cota, JSON inválido: segue só com as regras
        print(f"[llm] fallback indisponível: {erro}")
        p.uso_ia = {**uso, "usou_ia": "sim (falhou)",
                    "descricao": f"GPT chamado para reconhecer o fornecedor, mas falhou ({type(erro).__name__}); "
                                 "seguiu só com as regras."}
        return p

    lido = dados.get("fornecedor")
    if lido:
        # Revalida no cadastro: o GPT só ajuda a achar o nome, quem confirma é a base
        p.fornecedores, p.nome_citado, p.grafia_aproximada = extrair_fornecedor(f"da {lido}", base)
    if not lido:
        resultado = "o GPT também não encontrou fornecedor no texto"
    elif len(p.fornecedores) == 1:
        nome = base.fornecedores.get(p.fornecedores[0], {}).get("nome", p.fornecedores[0])
        resultado = f'o GPT leu "{lido}" e o cadastro confirmou {nome}'
    elif p.fornecedores:
        resultado = f'o GPT leu "{lido}" e o cadastro tem {len(p.fornecedores)} fornecedores com esse nome'
    else:
        resultado = f'o GPT leu "{lido}", mas esse nome não existe no cadastro'
    p.uso_ia = {**uso, "descricao": f"Uso de IA para reconhecer o fornecedor: as regras não reconheceram; {resultado}."}
    print(f"[IA] {p.uso_ia['descricao']} | {uso['tokens_entrada']}+{uso['tokens_saida']} tokens "
          f"| US$ {uso['custo_usd'] or 0:.6f}")
    if p.valor is None and isinstance(dados.get("valor"), (int, float)):
        p.valor, p.valor_aproximado = float(dados["valor"]), bool(dados.get("valor_aproximado"))
    if p.data is None and p.mes is None:
        try:
            p.data = date.fromisoformat(dados["data"]) if dados.get("data") else None
        except ValueError:
            p.data = None
        p.mes = int(dados["mes"]) if not p.data and str(dados.get("mes") or "").isdigit() else None
    if not p.protocolo and dados.get("protocolo"):
        digitos = "".join(c for c in dados["protocolo"] if c.isdigit())
        p.protocolo = digitos if len(digitos) == 10 else None
    return p
