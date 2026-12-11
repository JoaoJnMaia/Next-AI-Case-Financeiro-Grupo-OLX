"""
Histórico de atendimentos do chat (conversa e pedido em massa).

Um CSV por mês, em dados/saida/historico/historico_AAAA-MM.csv, separado por ";" (abre no Excel e em
qualquer ferramenta de dados). Uma linha por pedido: o que o agente decidiu, se usou IA (por quê, tokens e
custo) e, quando o pedido não pôde ser atendido, o que o solicitante escolheu na janela: abriu chamado,
corrigiu a solicitação ou cancelou.

Por que CSV mensal e não uma planilha Excel: a 8 mil pedidos por mês, um .xlsx refeito a cada pedido fica
lento e pesado, e um dia quebra. O CSV só recebe linhas no fim (barato), e o arquivo do mês fica pequeno
(~2 MB). Para guardar anos de dados, o mesmo conteúdo pode ser convertido em Parquet (ver README).
"""
import csv
import secrets
import threading
from datetime import datetime
from pathlib import Path

COLUNAS = ["id_atendimento", "data_hora", "origem", "solicitante", "area", "mensagem", "acao", "protocolo",
           "justificativa", "escolha_solicitante", "chamado", "usou_ia", "uso_ia_descricao", "modelo",
           "tokens_entrada", "tokens_saida", "custo_usd", "custo_brl"]
POS = {c: i for i, c in enumerate(COLUNAS)}

# O que a pessoa fez na janela "Não posso enviar este comprovante"
AGUARDANDO = "aguardando escolha"
ESCOLHAS = {"cancelar": "cancelou (nada foi ao financeiro)",
            "corrigir": "corrigiu a solicitação (nada foi ao financeiro)"}


def _numero(valor, casas=8) -> str:
    """Número com vírgula decimal (Excel em português); vazio quando não houve custo calculável."""
    return "" if valor is None else f"{valor:.{casas}f}".replace(".", ",")


class Historico:
    def __init__(self, pasta: Path):
        self.pasta = Path(pasta)
        self._trava = threading.Lock()   # o servidor atende várias requisições ao mesmo tempo

    def arquivo(self, ano_mes: str) -> Path:
        """Arquivo de um mês, ex.: arquivo("2026-12") → historico_2026-12.csv"""
        return self.pasta / f"historico_{ano_mes}.csv"

    @staticmethod
    def _mes_do_id(id_atendimento: str) -> str | None:
        """O id carrega a data (AT-20261211-3FA9C1), então sabemos em que arquivo ele está."""
        partes = str(id_atendimento).split("-")
        if len(partes) == 3 and len(partes[1]) == 8 and partes[1].isdigit():
            return f"{partes[1][:4]}-{partes[1][4:6]}"
        return None

    # ------------------------------------------------------------------ API
    def registrar(self, origem: str, pessoa: dict, mensagem: str, resultado: dict, ia: dict,
                  espera_escolha: bool = False) -> str:
        """Grava o atendimento no fim do CSV do mês e devolve o id (a tela usa o id para informar a escolha)."""
        agora = datetime.now()
        id_atendimento = f"AT-{agora:%Y%m%d}-{secrets.token_hex(3).upper()}"
        valores = {
            "id_atendimento": id_atendimento,
            "data_hora": agora.strftime("%Y-%m-%d %H:%M:%S"),
            "origem": origem,
            "solicitante": pessoa.get("nome") or pessoa.get("email", ""),
            "area": pessoa.get("area", ""),
            "mensagem": " ".join(str(mensagem).split()),   # uma linha só, sem quebras
            "acao": resultado.get("acao", ""),
            "protocolo": resultado.get("protocolo", ""),
            "justificativa": resultado.get("justificativa", ""),
            "escolha_solicitante": AGUARDANDO if espera_escolha else "",
            "chamado": "",
            "usou_ia": ia.get("usou_ia", "não"),
            "uso_ia_descricao": ia.get("descricao", ""),
            "modelo": ia.get("modelo", ""),
            "tokens_entrada": ia.get("tokens_entrada", ""),
            "tokens_saida": ia.get("tokens_saida", ""),
            "custo_usd": _numero(ia.get("custo_usd")) if "custo_usd" in ia else "",
            "custo_brl": _numero(ia.get("custo_brl")) if "custo_brl" in ia else "",
        }
        caminho = self.arquivo(f"{agora:%Y-%m}")
        with self._trava:
            novo = not caminho.exists()
            caminho.parent.mkdir(parents=True, exist_ok=True)
            # BOM só na criação: faz o Excel reconhecer UTF-8 (acentos) sem repetir o BOM a cada linha
            with open(caminho, "a", newline="", encoding="utf-8-sig" if novo else "utf-8") as f:
                escritor = csv.writer(f, delimiter=";")
                if novo:
                    escritor.writerow(COLUNAS)
                escritor.writerow([valores[c] for c in COLUNAS])
        return id_atendimento

    def registrar_escolha(self, ids: list, escolha: str, chamado=None) -> int:
        """
        Anota o que a pessoa fez com um atendimento que esperava escolha: abriu chamado, corrigiu ou cancelou.
        Vale a última escolha (no pedido em massa a pessoa pode cancelar e depois encaminhar), mas um chamado
        aberto é definitivo. Linhas que nunca esperaram escolha não mudam. Só o arquivo do mês do pedido é
        reescrito. Devolve quantas linhas mudou.
        """
        texto = f"abriu chamado {chamado}" if chamado is not None else ESCOLHAS.get(escolha)
        por_mes: dict[str, set] = {}
        for i in ids:
            mes = self._mes_do_id(i)
            if mes:
                por_mes.setdefault(mes, set()).add(str(i))
        if not texto or not por_mes:
            return 0
        mudou = 0
        with self._trava:
            for mes, alvos in por_mes.items():
                caminho = self.arquivo(mes)
                if not caminho.exists():
                    continue
                with open(caminho, newline="", encoding="utf-8-sig") as f:
                    linhas = list(csv.reader(f, delimiter=";"))
                antes = mudou
                for linha in linhas[1:]:
                    if len(linha) != len(COLUNAS) or linha[0] not in alvos:
                        continue
                    atual = linha[POS["escolha_solicitante"]]
                    if atual and not atual.startswith("abriu chamado"):
                        linha[POS["escolha_solicitante"]] = texto
                        linha[POS["chamado"]] = "" if chamado is None else str(chamado)
                        mudou += 1
                if mudou > antes:
                    with open(caminho, "w", newline="", encoding="utf-8-sig") as f:
                        csv.writer(f, delimiter=";").writerows(linhas)
        return mudou
