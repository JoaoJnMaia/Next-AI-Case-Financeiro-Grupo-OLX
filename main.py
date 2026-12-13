"""
Executa o agente em lote sobre os 8.000 pedidos.

    python main.py          -> só regras (custo R$ 0,00)
    python main.py --llm    -> usa GPT como fallback de extração (requer OPENAI_API_KEY)

Gera em dados/saida/:
    predicoes.csv           -> os 7.800 pedidos sem gabarito (entregável)
    avaliacao_treino.csv    -> 200 pedidos do treino: previsto x gabarito
    qualidade_dados.csv     -> contagem de cada defeito encontrado e tratado
"""
import csv
import os
import sys
import time
from collections import Counter

from agente.agente import BasePagamentos, atender_detalhado
from tratamento.leitura import ENTRADA, QUALIDADE, RAIZ, carregar_pedidos

SAIDA = RAIZ / "dados" / "saida"
COLUNAS = ["id_pedido", "acao", "protocolo", "arquivo", "justificativa", "resposta_rascunho"]


def salvar_csv(caminho, linhas, colunas):
    with open(caminho, "w", newline="", encoding="utf-8") as f:
        escritor = csv.DictWriter(f, fieldnames=colunas, extrasaction="ignore")
        escritor.writeheader()
        escritor.writerows(linhas)


def lista(protocolos: str) -> list:
    return [p.strip() for p in protocolos.split("|") if p.strip()]


def avaliar(resultados, gabarito):
    """
    Compara com o gabarito: ação, protocolo (quando enviar/escalar) e arquivo.
    Em pedir_informacao não há um pagamento escolhido: o gabarito traz a lista dos possíveis, conferida à parte
    (lista_igual_gabarito), porque a decisão pode estar certa mesmo com a lista incompleta por limite dos dados.
    """
    linhas, acertos = [], Counter()
    for r in resultados:
        g = gabarito.get(r["id_pedido"])
        if not g:
            continue
        ok_acao = r["acao"] == g["acao"]
        ok_prot = r["protocolo"] == g["protocolo"] or g["acao"] == "pedir_informacao"
        ok_arq = r["arquivo"] == g["arquivo"] or g["acao"] == "pedir_informacao"
        lista_ok = "não se aplica"   # enviar/escalar: um protocolo só, conferido em "acertou"
        if g["acao"] == "pedir_informacao":
            lista_ok = lista(r["protocolo"]) == lista(g["protocolo"])
            acertos.update(perguntar=1, lista=lista_ok)
        acertos.update(acao=ok_acao, completo=ok_acao and ok_prot and ok_arq)
        linhas.append({**r, "acao_gabarito": g["acao"], "protocolo_gabarito": g["protocolo"],
                       "arquivo_gabarito": g["arquivo"], "acertou": ok_acao and ok_prot and ok_arq,
                       "lista_igual_gabarito": lista_ok})
    return linhas, acertos


def main(usar_llm=False):
    inicio = time.time()
    SAIDA.mkdir(exist_ok=True)

    print("1/4 Lendo e tratando comprovantes (XML, TXT, Excel)...")
    base = BasePagamentos()
    print(f"    {len(base.pagamentos):,} pagamentos únicos consolidados")

    print("2/4 Lendo pedidos (CSV, Slack, e-mail)...")
    pedidos = carregar_pedidos()

    extrator = None
    if usar_llm:
        env = RAIZ / ".env"   # mesma regra do app.py: lê CHAVE=valor do .env, sem sobrescrever o terminal
        if env.exists():
            for linha in env.read_text(encoding="utf-8").splitlines():
                if "=" in linha and not linha.strip().startswith("#"):
                    chave, valor = linha.split("=", 1)
                    os.environ.setdefault(chave.strip(), valor.strip().strip('"'))
        from agente.llm import disponivel, extrair_com_llm
        extrator = extrair_com_llm if disponivel() else None
        print(f"    fallback GPT: {'ativo' if extrator else 'OPENAI_API_KEY ausente, seguindo só com regras'}")

    print(f"3/4 Atendendo {len(pedidos):,} pedidos...")
    detalhes = [atender_detalhado(p, base, extrator) for p in pedidos]
    resultados = [r for r, _ in detalhes]
    if extrator:
        usos = [ia for _, ia in detalhes if ia.get("usou_ia", "").startswith("sim")]
        total_usd = sum(ia.get("custo_usd") or 0 for ia in usos)
        print(f"    GPT chamado em {len(usos)} de {len(pedidos):,} pedidos | custo US$ {total_usd:.4f}")

    print("4/4 Salvando resultados em dados/saida/ ...")
    with open(ENTRADA / "treino" / "respostas_treino.csv", encoding="utf-8-sig") as f:
        gabarito = {g["id_pedido"]: g for g in csv.DictReader(f)}
    # Entregável: os 7.800 pedidos sem gabarito. Os 200 do treino vão para avaliacao_treino.csv.
    predicoes = [r for r in resultados if r["id_pedido"] not in gabarito]
    salvar_csv(SAIDA / "predicoes.csv", predicoes, COLUNAS)
    linhas, acertos = avaliar(resultados, gabarito)
    salvar_csv(SAIDA / "avaliacao_treino.csv", linhas, list(linhas[0].keys()))
    salvar_csv(SAIDA / "qualidade_dados.csv",
               [{"defeito": k, "ocorrencias": v} for k, v in sorted(QUALIDADE.items())], ["defeito", "ocorrencias"])

    print(f"\nAções (8.000 pedidos): {dict(Counter(r['acao'] for r in resultados))}")
    print(f"predicoes.csv: {len(predicoes):,} pedidos sem gabarito")
    print(f"Treino: ação correta {acertos['acao']}/{len(linhas)} | ação+protocolo+arquivo "
          f"{acertos['completo']}/{len(linhas)}")
    print(f"       listas de pagamentos possíveis em pedir_informacao: {acertos['lista']}/{acertos['perguntar']} "
          "iguais ao gabarito (diferenças em docs/QUALIDADE_DADOS.md)")
    print(f"Concluído em {time.time() - inicio:.1f}s")


if __name__ == "__main__":
    main(usar_llm="--llm" in sys.argv)
