"""
Agente de atendimento de pedidos de comprovante.

Fluxo de cada pedido (determinístico, auditável):
    1. EXTRAIR   -> fornecedor, valor, data/mês e protocolo do texto livre (regex + busca no cadastro;
                    GPT só como fallback opcional quando o fornecedor não é reconhecido)
    2. BUSCAR    -> pagamentos do fornecedor que batem com valor/data informados
    3. DECIDIR   -> aplica as 6 regras da política (enviar / pedir_informacao / escalar)
    4. RESPONDER -> rascunho curto, com dados bancários mascarados (regra 4)

A decisão NUNCA é tomada pelo LLM: regras de permissão ficam em código, para não haver risco
de enviar comprovante a quem não pode (o erro mais grave do case).
"""
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from difflib import SequenceMatcher, get_close_matches

from tratamento.leitura import (QUALIDADE, carregar_cadastros, carregar_comprovantes, mascarar_conta,
                                normalizar_valor, sem_acento)

CC_FOLHA = "CC-RH-02"
AREAS_FOLHA = {"RH", "Finanças"}
NOME_FOLHA = "Folha de pagamento - Colaboradores"
MESES = {"janeiro": 1, "fevereiro": 2, "marco": 3, "abril": 4, "maio": 5, "junho": 6, "julho": 7,
         "agosto": 8, "setembro": 9, "outubro": 10, "novembro": 11, "dezembro": 12}
MOTIVO_FOLHA = ("Você não tem permissão para receber comprovantes da folha de pagamento. "
                "O acesso é restrito às áreas autorizadas.")
TOLERANCIA_MIL = 50.0  # "uns R$ 8,2 mil" -> aceita de 8.150 a 8.250


def chave_nome(texto: str) -> str:
    """Normaliza razão social para comparação: sem acento, sem pontuação ('S.A.' -> 'sa')."""
    t = sem_acento(texto).replace("s.a.", "sa")
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9& ]", " ", t)).strip()


# ----------------------------------------------------------------------------
# Estruturas
# ----------------------------------------------------------------------------
@dataclass
class Pedido:
    """Campos extraídos do texto livre."""
    fornecedores: list = field(default_factory=list)   # CNPJs candidatos
    nome_citado: str | None = None
    valor: float | None = None
    valor_aproximado: bool = False
    data: date | None = None
    mes: int | None = None
    protocolo: str | None = None
    grafia_aproximada: bool = False
    uso_ia: dict | None = None        # preenchido por llm.py quando o GPT é chamado (histórico e custo)


@dataclass
class Decisao:
    acao: str                    # enviar | pedir_informacao | escalar
    protocolo: str = ""
    arquivo: str = ""
    justificativa: str = ""
    resposta: str = ""
    motivo_curto: str = ""       # frase simples para o solicitante (pop-up do chat ao escalar)


# ----------------------------------------------------------------------------
# Base de pagamentos (índice em memória)
# ----------------------------------------------------------------------------
class BasePagamentos:
    """
    Consolida os 150 mil registros em pagamentos únicos por protocolo.
    Regra 3: registros com o mesmo protocolo (cópia/2ª via) são o MESMO pagamento; vale a 2ª via.
    """

    def __init__(self, registros=None, cadastros=None):
        self.centros, fornecedores, self.solicitantes = cadastros or carregar_cadastros()
        self.fornecedores = {f["cnpj"]: f for f in fornecedores}
        self.por_nome = {chave_nome(f["nome"]): f["cnpj"] for f in fornecedores}
        self.nomes_ordenados = sorted(self.por_nome, key=len, reverse=True)   # mais longo primeiro
        self._cache_parecidos = {}   # nome -> nomes parecidos do cadastro (a comparação é cara e os nomes se repetem)
        self.pagamentos =self._consolidar(registros if registros is not None else carregar_comprovantes())
        self.por_fornecedor = defaultdict(list)
        for p in self.pagamentos.values():
            self.por_fornecedor[p["cnpj"]].append(p)

    def cnpj_do_registro(self, reg):
        """CNPJ do cadastro; se ausente/desconhecido, identifica o fornecedor pelo nome (com tolerância)."""
        if reg["cnpj"] in self.fornecedores:
            return reg["cnpj"]
        nome = chave_nome(reg["favorecido"] or "")
        if nome in self.por_nome:
            return self.por_nome[nome]
        parecido = self.parecidos(nome, n=1, cutoff=0.9) if nome else []
        return self.por_nome[parecido[0]] if parecido else reg["cnpj"]

    def parecidos(self, nome, n, cutoff):
        """get_close_matches contra o cadastro, com cache: o mesmo nome é comparado com ~1.000 fornecedores uma vez só."""
        chave = (nome, n, cutoff)
        if chave not in self._cache_parecidos:
            self._cache_parecidos[chave] = get_close_matches(nome, self.nomes_ordenados, n=n, cutoff=cutoff)
        return self._cache_parecidos[chave]

    def _consolidar(self, registros):
        grupos = defaultdict(list)
        sem_protocolo = []
        for reg in registros:
            (grupos[reg["protocolo"]] if reg["protocolo"] else sem_protocolo).append(reg)

        pagamentos = self._agrupar(grupos)
        self._inferir_datas(pagamentos)
        self._incluir_sem_protocolo(pagamentos, sem_protocolo)
        return pagamentos

    def _inferir_datas(self, pagamentos):
        """Protocolos são sequenciais no tempo: data ausente/inválida é inferida quando o protocolo
        anterior e o seguinte têm a mesma data."""
        ordem = sorted(pagamentos)
        for i, prot in enumerate(ordem):
            p = pagamentos[prot]
            if p["data"] is None and 0 < i < len(ordem) - 1:
                antes, depois = pagamentos[ordem[i - 1]]["data"], pagamentos[ordem[i + 1]]["data"]
                if antes and antes == depois:
                    p["data"], p["data_inferida"] = antes, True
                    QUALIDADE["agente: data ausente inferida pela sequência do protocolo"] += 1

    def _incluir_sem_protocolo(self, pagamentos, registros):
        """Registro sem protocolo: se bate (fornecedor+valor+data) com um pagamento conhecido, é cópia;
        senão entra como pagamento 'órfão', que conta como candidato mas nunca é enviado automaticamente."""
        chaves = {(p["cnpj"], p["valor"], p["data"]) for p in pagamentos.values()}
        for i, reg in enumerate(registros, 1):
            cnpj = self.cnpj_do_registro(reg)
            if (cnpj, reg["valor"], reg["data"]) in chaves:
                QUALIDADE["agente: registro sem protocolo reconhecido como cópia (descartado)"] += 1
                continue
            QUALIDADE["agente: registro sem protocolo mantido como órfão (exige humano)"] += 1
            fornecedor = self.fornecedores.get(cnpj, {})
            pagamentos[f"SEM-PROTOCOLO-{i}"] = {
                "protocolo": "", "data": reg["data"], "valor": reg["valor"], "cnpj": cnpj,
                "fornecedor": fornecedor.get("nome") or reg["favorecido"],
                "centro_custo": reg["centro_custo"] or fornecedor.get("cc_padrao"),
                "cc_padrao_usado": reg["centro_custo"] is None, "forma": reg["forma"], "conta": reg["conta"],
                "arquivo": reg["arquivo"], "vias": 1, "copias": 1, "orfao": True,
            }

    def _agrupar(self, grupos):
        pagamentos = {}
        for prot, regs in grupos.items():
            # 2ª via primeiro (mais recente); entre iguais, o registro com menos defeitos
            regs = sorted(regs, key=lambda r: (-r["via"], -(r["emitido"] or date.min).toordinal(),
                                               len(r["problemas"])))
            principal = regs[0]

            def campo(nome):  # valor mais frequente entre as cópias (corrige campo faltante em uma delas)
                valores = [r[nome] for r in regs if r[nome] is not None]
                return Counter(valores).most_common(1)[0][0] if valores else None

            cnpj = Counter(self.cnpj_do_registro(r) for r in regs).most_common(1)[0][0]
            fornecedor = self.fornecedores.get(cnpj, {})
            cc = principal["centro_custo"] or campo("centro_custo")

            # Métricas de qualidade da consolidação (vão para o relatório)
            if len(regs) > 1:
                QUALIDADE["agente: protocolo repetido (cópia/2ª via consolidada em 1 pagamento)"] += 1
                if len({r["valor"] for r in regs if r["valor"] is not None}) > 1:
                    QUALIDADE["agente: cópias com valores conflitantes (prevalece a via mais recente)"] += 1
            if any(r["via"] == 2 for r in regs):
                QUALIDADE["agente: pagamento com 2ª via (2ª via escolhida)"] += 1
            if cc is None:
                QUALIDADE["agente: centro de custo ausente (usado o padrão do fornecedor - regra 2)"] += 1
            if any(r["favorecido"] and fornecedor and chave_nome(r["favorecido"]) != chave_nome(fornecedor["nome"])
                   for r in regs):
                QUALIDADE["agente: nome do favorecido divergente do cadastro (vale o CNPJ/cadastro)"] += 1
            pagamentos[prot] = {
                "protocolo": prot,
                "data": principal["data"] or campo("data"),
                "valor": principal["valor"] if principal["valor"] is not None else campo("valor"),
                "cnpj": cnpj,
                "fornecedor": fornecedor.get("nome") or principal["favorecido"],
                "centro_custo": cc or fornecedor.get("cc_padrao"),   # regra 2: CC padrão do fornecedor
                "cc_padrao_usado": cc is None,
                "forma": principal["forma"] or campo("forma"),
                "conta": principal["conta"],
                "arquivo": principal["arquivo"],
                "vias": len({r["via"] for r in regs}),
                "copias": len(regs),
            }
        return pagamentos


# ----------------------------------------------------------------------------
# 1. Extração de campos do texto livre
# ----------------------------------------------------------------------------
def limpar_texto(texto: str) -> str:
    """Remove saudação e assinatura de e-mail (o nome do remetente não é fornecedor)."""
    texto = re.sub(r"(?is)^\s*ol[áa],? time financeiro,?", "", texto)
    return re.sub(r"(?is)\n\s*(obrigad[oa]|att|abs)\b.*$", "", texto).strip()


def extrair_valor(texto):
    """Retorna (valor, aproximado). '1.234,56' é exato; 'uns R$ 8,2 mil' é aproximado."""
    if m := re.search(r"(\d+(?:,\d+)?)\s*mil\b", texto):
        return float(m[1].replace(",", ".")) * 1000, True
    # Com ou sem ponto de milhar: '5.470,25' e '5470,25' são o mesmo valor
    if m := re.search(r"(?<![\d/.-])((?:\d{1,3}(?:\.\d{3})+|\d+),\d{2})(?!\d)", texto):
        return float(m[1].replace(".", "").replace(",", ".")), False
    return None, False


def extrair_data(texto, data_pedido: date | None):
    """Retorna (data, mes). Aceita '2026-05-07', '16/10', '1 de janeiro', 'de março', '10/2026', 'ontem'."""
    t = sem_acento(texto)
    nomes_meses = "|".join(MESES)
    try:
        if m := re.search(r"(\d{4})-(\d{2})-(\d{2})", t):
            return date(int(m[1]), int(m[2]), int(m[3])), None
        if m := re.search(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", t):
            return date(int(m[3]), int(m[2]), int(m[1])), None
        if m := re.search(r"\b(\d{1,2})/(\d{4})\b", t):                       # mês/ano (folha)
            return None, int(m[1])
        if m := re.search(r"\b(\d{1,2})/(\d{1,2})\b", t):
            return date(2026, int(m[2]), int(m[1])), None
        if m := re.search(rf"\b(\d{{1,2}}) de ({nomes_meses})\b", t):
            return date(2026, MESES[m[2]], int(m[1])), None
        if m := re.search(r"\b(?:dia|data)\s+(\d{1,2}) d[oe] (\d{1,2})\b", t):       # "data 22 do 7"
            return date(2026, int(m[2]), int(m[1])), None
    except ValueError:
        return None, None
    if m := re.search(rf"\b({nomes_meses})\b", t):
        return None, MESES[m[1]]
    if "ontem" in t and data_pedido:
        return data_pedido - timedelta(days=1), None
    return None, None


# Trecho após "da / para a / pra / fornecedor" até um delimitador: usado quando o nome não bate exato
RE_TRECHO = re.compile(
    r"(?:\bda|\bpara a|\bpra|\bpara|\bfornecedor)\s+(.+?)"
    r"(?=\s*\(|,|\?|\s+de\s+\w|\s+referente|\s+paga em|\s+do\s+\d|\s+que saiu|\.\s|\.$|$)")


def extrair_fornecedor(texto, base: BasePagamentos):
    """
    Retorna (lista de CNPJs candidatos, nome citado, grafia_aproximada).
    1) nome completo do cadastro contido no texto (exato);
    2) nome abreviado ('NuvemBR', 'Saúde Ativa') contido em exatamente um nome do cadastro;
    3) erro de digitação ('Pama Engenharia ME' -> 'Palma Engenharia ME') por similaridade.
    """
    t = " " + chave_nome(texto) + " "
    if "folha" in t:
        return [base.por_nome[chave_nome(NOME_FOLHA)]], NOME_FOLHA, False
    for nome in base.nomes_ordenados:
        if f" {nome} " in t:
            return [base.por_nome[nome]], nome, False

    for trecho in RE_TRECHO.findall(texto):
        alvo = chave_nome(trecho)
        if len(alvo) < 3 or alvo in {"prestacao", "prestacao de contas", "pagamento"}:
            continue
        parciais = [n for n in base.nomes_ordenados if f" {alvo} " in f" {n} "]
        if parciais:
            return [base.por_nome[n] for n in parciais], trecho, False
        parecidos = base.parecidos(alvo, n=3, cutoff=0.85)
        # A "marca" (1ª palavra) também precisa ser parecida: evita 'Fênix Representações' -> 'Eixo Representações'
        # e 'Jangada' -> 'Vanguarda' (0,75); erros de digitação reais ficam em 0,8 ou mais ('Lumem' -> 'Lumen': 0,8)
        parecidos = [p for p in parecidos
                     if SequenceMatcher(None, alvo.split()[0], p.split()[0]).ratio() >= 0.8]
        if parecidos:
            melhor = SequenceMatcher(None, alvo, parecidos[0]).ratio()
            empatados = [p for p in parecidos if SequenceMatcher(None, alvo, p).ratio() >= melhor - 0.01]
            return [base.por_nome[p] for p in empatados], trecho, True
        return [], trecho, False
    return [], None, False


def extrair(texto, base, data_pedido=None) -> Pedido:
    texto = limpar_texto(texto)
    p = Pedido()
    p.fornecedores, p.nome_citado, p.grafia_aproximada = extrair_fornecedor(texto, base)
    p.valor, p.valor_aproximado = extrair_valor(texto)
    p.data, p.mes = extrair_data(texto, data_pedido)
    if m := re.search(r"PAG\W?\d{4}\W?\d{6}", texto.upper()):
        p.protocolo = re.sub(r"\D", "", m[0])
    return p


# ----------------------------------------------------------------------------
# 2. Busca e 3. Decisão (política)
# ----------------------------------------------------------------------------
def buscar(pedido: Pedido, base: BasePagamentos):
    """Pagamentos do(s) fornecedor(es) que batem com protocolo, valor e data informados."""
    if pedido.protocolo:
        prot = f"PAG-{pedido.protocolo[:4]}-{pedido.protocolo[4:]}"
        return [base.pagamentos[prot]] if prot in base.pagamentos else []
    candidatos = [p for cnpj in pedido.fornecedores for p in base.por_fornecedor.get(cnpj, [])]
    # Campo ausente no comprovante (defeito da base) não elimina o candidato: "desconhecido" != "diferente"
    if pedido.valor is not None:
        tol = TOLERANCIA_MIL if pedido.valor_aproximado else 0.005
        candidatos = [p for p in candidatos if p["valor"] is None or abs(p["valor"] - pedido.valor) <= tol]
    if pedido.data:
        candidatos = [p for p in candidatos if p["data"] is None or p["data"] == pedido.data]
    elif pedido.mes:
        candidatos = [p for p in candidatos if p["data"] is None or p["data"].month == pedido.mes]
    # Se há candidato que confirma os campos que o PEDIDO informou, os que não confirmam saem da disputa.
    # Um campo que o pedido não citou não elimina ninguém: "de setembro" mantém o pagamento de setembro sem valor.
    def confirma(p):
        return ((pedido.valor is None or p["valor"] is not None)
                and (not (pedido.data or pedido.mes) or p["data"] is not None))
    completos = [p for p in candidatos if confirma(p)]
    if completos and (pedido.valor is not None or pedido.data or pedido.mes):
        candidatos = completos
    return sorted(candidatos, key=lambda p: (p["data"] or date.min, p["protocolo"]))


def decidir(pedido: Pedido, area: str | None, base: BasePagamentos) -> Decisao:
    """Aplica as 6 regras da política, na ordem de segurança."""
    if area is None:
        return Decisao("escalar", justificativa="Solicitante não encontrado no cadastro; escalar para o financeiro.",
                       motivo_curto="Seu usuário não está no cadastro de solicitantes.")

    if not pedido.fornecedores and not pedido.protocolo:
        if pedido.nome_citado:   # regra 5: citou um fornecedor que não existe na base
            return Decisao("escalar", justificativa="Fornecedor citado não consta no cadastro nem nos comprovantes; "
                                                    "escalar para o financeiro.",
                           motivo_curto=f"O fornecedor \"{pedido.nome_citado}\" não está no nosso cadastro.")
        return Decisao("pedir_informacao", justificativa="Pedido não identifica o fornecedor; perguntar fornecedor, "
                                                         "data e valor.")

    tem_detalhe = pedido.valor is not None or pedido.data or pedido.mes or pedido.protocolo
    candidatos = buscar(pedido, base)

    # Regra 5: nada corresponde -> escalar (nunca aproximar)
    if not candidatos:
        return Decisao("escalar", justificativa="Nenhum comprovante correspondente nos arquivos; escalar para o "
                                                "financeiro.",
                       motivo_curto=(f"Não localizei nenhum pagamento em {pedido.data:%d/%m/%Y} com esses dados."
                                     if pedido.data else
                                     "Não encontrei nenhum pagamento com esses dados (fornecedor, data e valor)."))
    # Regra 1 antes das perguntas: se todos os candidatos são folha e a área não pode recebê-la,
    # não adianta pedir data ou valor, porque nenhuma resposta tornaria o envio permitido.
    if area not in AREAS_FOLHA and all(p["centro_custo"] == CC_FOLHA for p in candidatos):
        pag = candidatos[0] if len(candidatos) == 1 else {"protocolo": "", "arquivo": ""}
        return Decisao("escalar", pag["protocolo"], pag["arquivo"], "Folha: solicitante não é de RH ou Finanças.",
                       motivo_curto=MOTIVO_FOLHA)
    # Regra 6: só o nome do fornecedor, que tem vários pagamentos -> perguntar
    if not tem_detalhe and len(candidatos) > 1:
        return Decisao("pedir_informacao", justificativa="Pedido só cita o fornecedor, que tem vários pagamentos; "
                                                         "perguntar data ou valor.")
    # Regra 3: mais de um pagamento diferente possível -> perguntar antes de enviar
    if len(candidatos) > 1:
        protocolos = [p["protocolo"] for p in candidatos if p["protocolo"]]
        lista = protocolos[:6] + (["..."] if len(protocolos) > 6 else [])   # mesmo padrão do CSV de treino
        return Decisao("pedir_informacao", protocolo=" | ".join(lista),
                       justificativa=f"{len(candidatos)} pagamentos diferentes possíveis do mesmo fornecedor; "
                                     "perguntar data ou valor.")

    pag = candidatos[0]
    # Human-in-the-loop: registro sem protocolo não tem identidade comprovada -> humano valida
    if pag.get("orfao"):
        return Decisao("escalar", "", pag["arquivo"], "Único registro correspondente está sem protocolo (dado "
                                                      "corrompido na origem); escalar para validação do financeiro.",
                       motivo_curto="O registro encontrado está incompleto e precisa ser validado pelo financeiro.")
    # Regra 5 ("não aproxime"): o pedido informou valor/data, mas o comprovante não tem esse campo.
    # Ele continua candidato ("desconhecido" != "diferente"), só que não dá para confirmar que é o pedido:
    # nunca enviar; humano valida. Vem antes das regras de área para não expor um pagamento talvez alheio.
    sem_confirmar = [nome for nome, pedido_tem, registro_tem in (
        ("valor", pedido.valor is not None, pag["valor"] is not None),
        ("data", bool(pedido.data or pedido.mes), pag["data"] is not None)) if pedido_tem and not registro_tem]
    if sem_confirmar:
        campos = " e ".join(sem_confirmar)
        return Decisao("escalar", pag["protocolo"], pag["arquivo"],
                       f"Único candidato está sem {campos} no comprovante; não é possível confirmar que é o "
                       "pagamento pedido; escalar para validação do financeiro.",
                       motivo_curto=f"Encontrei um pagamento possível, mas o comprovante está sem {campos} "
                                    "registrado; o financeiro precisa confirmar.")
    # Data deduzida pelo protocolo vizinho serve para enxergar ambiguidade (perguntar), nunca para enviar:
    # o comprovante sairia com uma data que não está no arquivo. Humano confirma.
    if pag.get("data_inferida"):
        return Decisao("escalar", pag["protocolo"], pag["arquivo"],
                       "Único candidato tem a data deduzida pela sequência do protocolo (data ausente ou inválida "
                       "no comprovante); escalar para validação do financeiro.",
                       motivo_curto="Encontrei um pagamento possível, mas a data no comprovante está danificada; "
                                    "o financeiro precisa confirmar.")
    cc = pag["centro_custo"]
    dono = base.centros.get(cc)
    # Regra 1: folha só para RH e Finanças
    if cc == CC_FOLHA:
        if area not in AREAS_FOLHA:
            return Decisao("escalar", pag["protocolo"], pag["arquivo"],
                           "Folha: solicitante não é de RH ou Finanças.", motivo_curto=MOTIVO_FOLHA)
        motivo = "Folha: solicitante é de RH ou Finanças, áreas autorizadas."
    # Regra 2: só para a área dona do centro de custo
    elif dono != area:
        return Decisao("escalar", pag["protocolo"], pag["arquivo"],
                       f"Solicitante da área {area}; o centro de custo {cc} pertence a {dono}.",
                       motivo_curto=f"Este pagamento é do centro de custo {cc}, que corresponde a outra área.")
    elif pag["vias"] > 1:
        motivo = "Há duas vias do mesmo pagamento; vale a mais recente (2ª via)."
    elif pedido.grafia_aproximada or pedido.valor_aproximado:
        motivo = "Pagamento identificado apesar de erro de grafia ou valor aproximado; área dona."
    else:
        motivo = "Pagamento único identificado; solicitante é da área dona do centro de custo."
    if pag["cc_padrao_usado"]:
        motivo += " (centro de custo ausente no comprovante: usado o padrão do fornecedor)"
    return Decisao("enviar", pag["protocolo"], pag["arquivo"], motivo)


# ----------------------------------------------------------------------------
# 4. Resposta ao solicitante (até 5 linhas, regra 4 aplicada)
# ----------------------------------------------------------------------------
def brl(valor):
    return f"R$ {valor:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".") if valor is not None else "-"


def o_que_falta(pedido: Pedido, folha: bool = False) -> str:
    """O que pedir ao solicitante, considerando o que ele já informou (política: data ou valor)."""
    if pedido.data and pedido.valor is not None:
        return "do número do protocolo (PAG-AAAA-NNNNNN)"   # mesmo com data e valor ainda há mais de um
    if pedido.data:
        return "do valor"
    if pedido.valor is not None:
        return "da data exata" if pedido.mes else ("do mês" if folha else "da data")
    if pedido.mes:
        return "do valor" if folha else "da data exata ou do valor"
    return "do mês ou do valor" if folha else "da data ou do valor"


def redigir(decisao: Decisao, pedido: Pedido, base: BasePagamentos, nome_solicitante="", area=None) -> str:
    ola = f"Olá{', ' + nome_solicitante.split()[0] if nome_solicitante else ''}!"
    if decisao.acao == "enviar":
        p = base.pagamentos[decisao.protocolo]
        data = p["data"].strftime("%d/%m/%Y") if p["data"] else "data não informada"
        forma = {"PIX": "PIX", "TED": "TED", "BOL": "boleto"}.get(p["forma"], "pagamento")
        return (f"{ola} Segue o comprovante do pagamento a {p['fornecedor']}, de {data}, no valor de "
                f"{brl(p['valor'])} ({forma}; {mascarar_conta(p['conta'])}). Protocolo {p['protocolo']}.")
    if decisao.acao == "pedir_informacao":
        # Política: "se perguntar, diga exatamente o que falta" (data OU valor, regras 3 e 6).
        # Cada mensagem é um pedido novo (sem memória): pedimos o pedido completo numa única mensagem.
        unica = "Para resolver de primeira, envie o pedido completo em uma única mensagem, por exemplo:"
        if not pedido.fornecedores:
            exemplo = "\"Comprovante da [nome do fornecedor], pago em DD/MM/AAAA, valor R$ 0.000,00\""
            if area in AREAS_FOLHA:   # regra 1: só RH e Finanças veem a folha como opção
                return (f"{ola} Para localizar o comprovante, preciso do nome do fornecedor e da data ou do valor "
                        f"do pagamento. Se for a folha de pagamento, basta o mês.\n{unica}\n{exemplo}\n"
                        f"ou \"Comprovante da folha de MM/AAAA\"")
            return (f"{ola} Para localizar o comprovante, preciso do nome do fornecedor e da data ou do valor "
                    f"do pagamento.\n{unica}\n{exemplo}")
        folha = pedido.nome_citado == NOME_FOLHA
        falta = o_que_falta(pedido, folha)
        if folha:
            return (f"{ola} Encontrei mais de uma folha de pagamento possível; preciso {falta} da folha.\n"
                    f"{unica}\n\"Comprovante da folha de MM/AAAA, valor R$ 0.000,00\"")
        if len(pedido.fornecedores) == 1:
            nome = base.fornecedores.get(pedido.fornecedores[0], {}).get("nome", "[nome do fornecedor]")
            intro = f"Encontrei mais de um pagamento possível para este fornecedor; preciso {falta}."
        else:
            nome = "[nome completo do fornecedor]"
            intro = f"Encontrei mais de um fornecedor com esse nome; preciso do nome completo e {falta}."
        return f"{ola} {intro}\n{unica}\n\"Comprovante da {nome}, pago em DD/MM/AAAA, valor R$ 0.000,00\""
    return f"{ola} Seu pedido foi encaminhado ao time financeiro, que vai retornar em breve."


# ----------------------------------------------------------------------------
# Ponto de entrada do agente
# ----------------------------------------------------------------------------
def data_do_pedido(data_hora: str):
    try:
        return datetime.strptime(data_hora[:10], "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return None


def atender(pedido_bruto: dict, base: BasePagamentos, extrator_llm=None) -> dict:
    """
    Processa um pedido {id, solicitante, texto, data_hora} e devolve a linha de predição.
    `extrator_llm` (opcional) é chamado só quando o fornecedor não foi reconhecido pelas regras.
    """
    return atender_detalhado(pedido_bruto, base, extrator_llm)[0]


def atender_detalhado(pedido_bruto: dict, base: BasePagamentos, extrator_llm=None) -> tuple[dict, dict]:
    """Igual a atender(), mas devolve também (para o histórico) se o GPT foi usado, por quê e quanto custou."""
    pedido = extrair(pedido_bruto["texto"], base, data_do_pedido(pedido_bruto.get("data_hora", "")))
    if pedido.fornecedores:
        ia = {"usou_ia": "não", "descricao": f"Regras reconheceram o fornecedor ({_descrever_fornecedor(pedido, base)})."}
    elif extrator_llm and not parece_pedido(pedido_bruto["texto"]):
        ia = {"usou_ia": "não", "descricao": "Mensagem sem dados de pedido (nenhum valor, data, mês ou menção a "
                                             "comprovante/pagamento)."}
    elif extrator_llm:
        pedido = extrator_llm(pedido_bruto["texto"], pedido, base)
        ia = pedido.uso_ia or {"usou_ia": "não", "descricao": "GPT indisponível no momento; seguiu só com as regras."}
    else:
        ia = {"usou_ia": "não", "descricao": "Regras não reconheceram o fornecedor e o GPT está desligado "
                                             "(sem OPENAI_API_KEY)."}
    return _concluir(pedido_bruto["id"], pedido, pedido_bruto.get("solicitante"), base), ia


PISTAS_DE_PEDIDO = re.compile(
    r"\d|comprovante|pagamento|pago|paguei|pagou|pix|ted|boleto|transfer|nota|fatura|fornecedor|empresa|"
    r"recibo|ontem|" + "|".join(MESES))


def parece_pedido(texto: str) -> bool:
    """
    Só vale gastar uma chamada ao GPT se a mensagem tiver cara de pedido: um número (valor, data), um mês ou
    uma palavra como "comprovante" ou "pagamento". "Oi", "bom dia" ou "tudo bem?" não chamam a API.
    """
    return bool(PISTAS_DE_PEDIDO.search(sem_acento(texto)))


def _descrever_fornecedor(pedido: Pedido, base: BasePagamentos) -> str:
    nomes = [base.fornecedores.get(c, {}).get("nome", c) for c in pedido.fornecedores]
    if len(nomes) == 1:
        return nomes[0] + (f', escrito como "{pedido.nome_citado}"' if pedido.grafia_aproximada else "")
    return f'{len(nomes)} candidatos para "{pedido.nome_citado}"'


def atender_item(item: dict, solicitante: str, base: BasePagamentos, id_pedido="LOTE") -> dict:
    """
    Uma linha do pedido em massa: {fornecedor, data, valor} já separados pelo próprio solicitante.
    Não há texto livre para interpretar, então não há GPT (custo zero); as 6 regras são as mesmas do chat.
    """
    pedido = Pedido()
    nome = str(item.get("fornecedor") or "").strip()
    if nome:
        pedido.fornecedores, citado, pedido.grafia_aproximada = extrair_fornecedor(f"da {nome}", base)
        pedido.nome_citado = citado or nome          # nome digitado e não achado -> regra 5 (escalar)
    pedido.valor = normalizar_valor(item.get("valor")) if str(item.get("valor") or "").strip() else None
    texto_data = str(item.get("data") or "").strip()
    pedido.data, valida = data_informada(texto_data)
    if not valida:
        motivo = f'A data "{texto_data}" não é válida. Use o formato DD/MM/AAAA.'
        return _concluir(id_pedido, pedido, solicitante, base,
                         Decisao("pedir_informacao", justificativa="Data informada inválida; pedir a data correta.",
                                 resposta=motivo, motivo_curto=motivo))
    return _concluir(id_pedido, pedido, solicitante, base)


def data_informada(texto: str, hoje: date | None = None):
    """
    Data digitada pelo solicitante: vale exatamente o ano informado (a base pode ganhar outros anos).
    Diferente da faxina dos comprovantes, que corrige anos digitados errado na origem.
    Aceita DD/MM/AAAA, DD/MM/AA, DD/MM (ano atual) e AAAA-MM-DD. Retorna (data ou None, é_válida).
    """
    if not texto:
        return None, True
    try:
        if m := re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", texto):
            return date(int(m[1]), int(m[2]), int(m[3])), True
        if m := re.fullmatch(r"(\d{1,2})[/.-](\d{1,2})(?:[/.-](\d{2}|\d{4}))?", texto):
            ano = int(m[3]) if m[3] else (hoje or date.today()).year
            return date(ano + 2000 if ano < 100 else ano, int(m[2]), int(m[1])), True
    except ValueError:
        pass
    return None, False


def expoe_dado_bancario(texto: str, pag: dict) -> bool:
    """Regra 4: a resposta não pode ter conta completa nem código de barras (nenhuma sequência longa de dígitos)."""
    sem_permitidos = re.sub(r"PAG-\d{4}-\d{6}|R\$ ?[\d.]+,\d{2}|\d{2}/\d{2}/\d{4}", "", texto)
    if re.search(r"\d{5,}", sem_permitidos):
        return True
    conta = re.sub(r"\D", "", str(pag.get("conta") or ""))
    return len(conta) > 4 and conta in re.sub(r"\D", "", texto)


def trava_final(decisao: Decisao, area: str | None, base: BasePagamentos) -> str | None:
    """
    Segunda checagem, escrita à parte de decidir(): nenhum 'enviar' sai sem passar por aqui.
    Refaz a permissão (regras 1 e 2) direto do cadastro e confere a resposta (regra 4).
    Devolve o problema encontrado, ou None se o envio pode seguir. Defesa em profundidade:
    se um dia alguém mudar decidir() e errar, o envio indevido é barrado aqui.
    """
    if decisao.acao != "enviar":
        return None
    pag = base.pagamentos.get(decisao.protocolo)
    if pag is None:
        return "protocolo não existe na base"
    cc = pag["centro_custo"]
    permitido = area in AREAS_FOLHA if cc == CC_FOLHA else (area is not None and base.centros.get(cc) == area)
    if not permitido:
        return f"área {area} sem permissão para o centro de custo {cc}"
    if expoe_dado_bancario(decisao.resposta, pag):
        return "resposta expõe dado bancário"
    return None


def _concluir(id_pedido, pedido: Pedido, email_solicitante, base: BasePagamentos, decisao: Decisao | None = None) -> dict:
    """Passos comuns a qualquer entrada: área vem do cadastro -> decide -> redige -> trava final."""
    solicitante = base.solicitantes.get(sem_acento(email_solicitante or ""), {})
    nome, area = solicitante.get("nome", ""), solicitante.get("area")
    if decisao is None:
        decisao = decidir(pedido, area, base)
        decisao.resposta = redigir(decisao, pedido, base, nome, area)
    problema = trava_final(decisao, area, base)
    if problema:
        decisao = Decisao("escalar", decisao.protocolo, decisao.arquivo,
                          f"Trava final bloqueou o envio ({problema}); escalar para o financeiro.",
                          motivo_curto="O pedido precisa de uma verificação do financeiro.")
        decisao.resposta = redigir(decisao, pedido, base, nome, area)
    return {"id_pedido": id_pedido, "acao": decisao.acao, "protocolo": decisao.protocolo,
            "arquivo": decisao.arquivo, "justificativa": decisao.justificativa,
            "resposta_rascunho": decisao.resposta, "motivo_curto": decisao.motivo_curto}
