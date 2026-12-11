"""
Leitura e tratamento da base: comprovantes (XML, TXT, Excel), pedidos (CSV, Slack, e-mail) e cadastros.

Tudo é convertido para um formato único (dict "registro") com os campos:
    protocolo, data, valor, favorecido, cnpj, centro_custo, forma, conta, via, emitido, arquivo, problemas

Cada defeito de qualidade encontrado é anotado em `QUALIDADE` (contador) para o relatório.
"""
import csv
import email
import html
import json
import re
import unicodedata
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from email.policy import default as email_policy
from pathlib import Path

import openpyxl

RAIZ = Path(__file__).resolve().parent.parent


def _localizar_base(pasta: Path = RAIZ / "dados" / "entrada") -> Path:
    """
    A base é colada como veio do zip: dados/entrada/base_candidato/. Para não depender do nome, vale
    qualquer subpasta que tenha comprovantes/ (ou a base direto em dados/entrada/).
    """
    if (pasta / "comprovantes").is_dir():
        return pasta
    if pasta.is_dir():
        for sub in sorted(pasta.iterdir()):
            if (sub / "comprovantes").is_dir():
                return sub
    return pasta / "base_candidato"


ENTRADA = _localizar_base()
FUSO_BRASILIA = timezone(timedelta(hours=-3))

# Contador global de defeitos: {"arquivo_tipo: descricao": quantidade}
QUALIDADE = Counter()

MESES = {"jan": 1, "fev": 2, "mar": 3, "abr": 4, "mai": 5, "jun": 6,
         "jul": 7, "ago": 8, "set": 9, "out": 10, "nov": 11, "dez": 12}


# ----------------------------------------------------------------------------
# Normalizadores de campo (usados por todos os leitores)
# ----------------------------------------------------------------------------
def sem_acento(texto: str) -> str:
    """Minúsculas, sem acento e com espaços simples: base para comparar nomes."""
    texto = unicodedata.normalize("NFKD", str(texto)).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", texto.lower()).strip()


def corrigir_mojibake(texto):
    """Conserta texto UTF-8 lido como Latin-1 (ex.: 'ConstruÃ§Ãµes' -> 'Construções')."""
    if isinstance(texto, str) and re.search(r"[ÃÂ][\x80-\xbf¡-ÿ]", texto):
        try:
            QUALIDADE["geral: texto com mojibake (UTF-8 lido como Latin-1)"] += 1
            return texto.encode("latin-1").decode("utf-8")
        except (UnicodeDecodeError, UnicodeEncodeError):
            pass
    return texto


def normalizar_protocolo(valor):
    """'PAG2026035421', 'pag-2026-35421' ... -> 'PAG-2026-035421'. Inválido -> None."""
    if valor is None:
        return None
    m = re.search(r"PAG\W*(\d{4})\W*(\d{1,6})", str(valor).upper())
    return f"PAG-{m.group(1)}-{int(m.group(2)):06d}" if m else None


def normalizar_cnpj(valor):
    """Mantém só os 14 dígitos do CNPJ (aceita com ou sem máscara)."""
    if valor is None:
        return None
    digitos = re.sub(r"\D", "", str(valor).split(".0")[0] if isinstance(valor, float) else str(valor))
    if len(digitos) in (12, 13):  # zeros à esquerda perdidos pelo Excel
        digitos = digitos.zfill(14)
    return digitos if len(digitos) == 14 else None


def normalizar_cc(valor):
    """'cc-tec-01', 'CC TEC 1', 'CCTEC01' -> 'CC-TEC-01'."""
    if valor is None:
        return None
    m = re.fullmatch(r"\s*(CC)?\W*([A-Z]{2,3})\W*(\d{1,2})\s*", str(valor).upper())
    if m and not m.group(1):
        QUALIDADE["centro de custo sem prefixo 'CC-' (corrigido)"] += 1
    return f"CC-{m.group(2)}-{int(m.group(3)):02d}" if m else None


def normalizar_forma(valor):
    """Mais de 10 grafias ('Transf. TED', 'boleto bancário', 'Pix'...) -> PIX / TED / BOL."""
    t = sem_acento(valor or "")
    if "pix" in t:
        return "PIX"
    if "ted" in t or "transf" in t:
        return "TED"
    if "bol" in t:
        return "BOL"
    return None


def normalizar_valor(valor):
    """Converte '1.234,56', 'R$ 1234.56', 1234.56 ... em float. Inválido -> None."""
    if valor is None or valor == "":
        return None
    if isinstance(valor, (int, float)):
        return round(float(valor), 2)
    t = re.sub(r"[^\d,.\-]", "", str(valor))
    if not t:
        return None
    if "," in t and "." in t:              # o último separador é o decimal
        t = t.replace(".", "").replace(",", ".") if t.rfind(",") > t.rfind(".") else t.replace(",", "")
    elif "," in t:                          # só vírgula -> decimal brasileiro
        t = t.replace(".", "").replace(",", ".")
    elif t.count(".") > 1 or re.search(r"\.\d{3}$", t):  # '1.234' ou '1.234.567' -> milhar
        t = t.replace(".", "")
    try:
        return round(float(t), 2)
    except ValueError:
        return None


def normalizar_data(valor):
    """Aceita datetime, serial do Excel, 'AAAA-MM-DD', 'DD/MM/AAAA', 'DD/MM/AA', 'DD-mmm-AAAA', 'AAAAMMDD'."""
    if valor is None or valor == "":
        return None
    if isinstance(valor, (int, float)):     # serial do Excel (dias desde 1899-12-30)
        QUALIDADE["excel: data como número serial"] += 1
        valor = date(1899, 12, 30) + timedelta(days=int(valor))
    if isinstance(valor, datetime):
        valor = valor.date()
    if isinstance(valor, date):
        return _montar_data(valor.year, valor.month, valor.day)
    t = str(valor).strip().lower()
    ano = mes = dia = None
    if m := re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})(?:[ t].*)?", t):
        ano, mes, dia = int(m[1]), int(m[2]), int(m[3])
    elif m := re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{2,4})", t):
        dia, mes, ano = int(m[1]), int(m[2]), int(m[3]) + (2000 if len(m[3]) == 2 else 0)
        if mes > 12 and dia <= 12:                     # formato americano MM/DD/AAAA
            QUALIDADE["data: formato americano MM/DD (invertido)"] += 1
            dia, mes = mes, dia
    elif m := re.fullmatch(r"(\d{1,2})-([a-z]{3})-(\d{4})", t):
        dia, mes, ano = int(m[1]), MESES.get(m[2]), int(m[3])
    elif m := re.fullmatch(r"(\d{4})(\d{2})(\d{2})", t):
        ano, mes, dia = int(m[1]), int(m[2]), int(m[3])
    return _montar_data(ano, mes, dia)


def _montar_data(ano, mes, dia):
    """Valida a data. Ano digitado errado (2016, 2027, 2062...) é corrigido para 2026: toda a base é de 2026."""
    if ano is None or mes is None:
        return None
    if ano != 2026:
        QUALIDADE["data: ano fora de 2026 (corrigido para 2026)"] += 1
        ano = 2026
    try:
        return date(ano, mes, dia)
    except ValueError:                                 # 31/02, mês 13, dia 00 ...
        QUALIDADE["data: data inexistente (ex.: 31/02) - campo descartado"] += 1
        return None


def normalizar_via(valor):
    """'2ª via', '2', 2.0, 'segunda' -> 2; resto -> 1."""
    t = sem_acento(valor or "")
    return 2 if t.startswith("2") or "segunda" in t else 1


def mascarar_conta(conta):
    """Regra 4 da política: mostra no máximo os 4 últimos dígitos da conta; boleto é omitido."""
    if not conta or str(conta).upper().startswith("BOL") or re.fullmatch(r"\d{40,}", str(conta)):
        return "código de barras omitido"
    digitos = re.sub(r"\D", "", str(conta))
    return f"conta final {digitos[-4:]}" if digitos else "conta não informada"


def novo_registro(arquivo, **campos):
    """Monta o registro normalizado e anota problemas de campos obrigatórios ausentes."""
    reg = {
        "protocolo": normalizar_protocolo(campos.get("protocolo")),
        "data": normalizar_data(campos.get("data")),
        "valor": normalizar_valor(campos.get("valor")),
        "favorecido": corrigir_mojibake((str(campos.get("favorecido") or "")).strip()) or None,
        "cnpj": normalizar_cnpj(campos.get("cnpj")),
        "centro_custo": normalizar_cc(campos.get("centro_custo")),
        "forma": normalizar_forma(campos.get("forma")),
        "conta": (str(campos.get("conta")).strip() if campos.get("conta") else None),
        "via": normalizar_via(campos.get("via")),
        "emitido": normalizar_data(campos.get("emitido")),
        "arquivo": unicodedata.normalize("NFC", arquivo),  # macOS grava nomes em NFD ('cópia')
        "problemas": [],
    }
    for campo in ("protocolo", "data", "valor", "cnpj", "centro_custo"):
        if reg[campo] is None:
            reg["problemas"].append(f"{campo} ausente/inválido")
    return reg


# ----------------------------------------------------------------------------
# Leitores de comprovantes
# ----------------------------------------------------------------------------
def ler_texto(caminho: Path) -> str:
    """Lê TXT tentando UTF-8 e caindo para CP1252 (alguns arquivos vêm em Latin-1)."""
    bruto = caminho.read_bytes()
    try:
        return bruto.decode("utf-8-sig")
    except UnicodeDecodeError:
        QUALIDADE["txt: arquivo em CP1252/Latin-1 (não UTF-8)"] += 1
        return bruto.decode("cp1252")


def _tag(bloco, nome):
    """Texto de <nome>...</nome>, mesmo se a tag de fechamento estiver faltando."""
    m = re.search(rf"<{nome}(?:\s[^>]*)?>([^<]*)", bloco)
    return html.unescape(m[1].strip()) if m else None


def _attr(bloco, nome, atributo):
    """Valor do atributo de <nome ...>."""
    m = re.search(rf'<{nome}\b[^>]*?\s{atributo}="([^"]*)"', bloco)
    return html.unescape(m[1].strip()) if m else None


def ler_xml(caminho: Path):
    """
    XML com layouts v1 (<pagamento>) e v2 (<Registro>), às vezes no mesmo arquivo.
    10 dos 100 arquivos são XML inválido ('&' sem escape, tag sem fechar, arquivo truncado).
    Por isso lemos registro a registro com regex: um erro não derruba o arquivo inteiro.
    """
    texto = caminho.read_text(encoding="utf-8", errors="replace")
    try:
        ET.fromstring(texto)
    except ET.ParseError:
        QUALIDADE["xml: arquivo malformado (lido registro a registro)"] += 1
    for bloco in re.split(r"(?=<pagamento>|<Registro\s)", texto)[1:]:
        if bloco.startswith("<pagamento>"):                     # layout v1
            if "<protocolo>" not in bloco and "<valor" not in bloco:
                QUALIDADE["xml: registro truncado sem dados (descartado)"] += 1
                continue
            banco, ag, cc = (_attr(bloco, "contaDestino", a) for a in ("banco", "agencia", "conta"))
            yield novo_registro(
                caminho.name, protocolo=_tag(bloco, "protocolo"), data=_tag(bloco, "dataPagamento"),
                valor=_tag(bloco, "valor"), favorecido=_tag(bloco, "nome"), cnpj=_tag(bloco, "cnpj"),
                centro_custo=_tag(bloco, "centroCusto"), forma=_tag(bloco, "tipo"),
                conta=f"{banco}/{ag}/{cc}" if cc else "BOL:" + (_tag(bloco, "codigoBarras") or ""),
                via=2 if "<segundaVia" in bloco else 1, emitido=_attr(bloco, "segundaVia", "emitidoEm"),
            )
        else:                                                   # layout v2
            banco, ag, cc = (_attr(bloco, "Conta", a) for a in ("b", "a", "c"))
            yield novo_registro(
                caminho.name, protocolo=_attr(bloco, "Registro", "protocolo"), data=_attr(bloco, "Registro", "data"),
                valor=_attr(bloco, "Registro", "vlr"), favorecido=_tag(bloco, "Fav"),
                cnpj=_attr(bloco, "Fav", "cnpj"), centro_custo=_tag(bloco, "CC"),
                forma=_attr(bloco, "Registro", "forma"),
                conta=f"{banco}/{ag}/{cc}" if cc else "BOL:" + (_tag(bloco, "CodBarras") or ""),
                via=_attr(bloco, "Registro", "via"), emitido=_attr(bloco, "Registro", "emitido"),
            )


# Regex para recuperar linhas delimitadas com separador faltando ou sobrando
RE_PROT = r"PAG-?\d{4}-?\d{6}"
RE_CNPJ = r"\d{2}\.?\d{3}\.?\d{3}/?\d{4}-?\d{2}"


def _recuperar_linha(linha, arquivo):
    """Linha com nº errado de campos: extrai cada campo pelo seu padrão (protocolo, CNPJ, CC, data, valor)."""
    QUALIDADE["txt: linha com separador faltando/sobrando (recuperada por regex)"] += 1
    prot = re.search(RE_PROT, linha)
    cnpj = re.search(RE_CNPJ, linha)
    cc = re.search(r"CC-[A-Z]{2,3}-\d{2}", linha)
    data = re.search(r"\d{4}-\d{2}-\d{2}|\d{2}/\d{2}/\d{2,4}|\d{2}-[a-z]{3}-\d{4}", linha)
    valor = re.search(r"(?:R\$ ?)?\d{1,3}(?:\.\d{3})*,\d{2}|\d+[.,]\d{2}(?!\d)", linha[data.end() if data else 0:])
    conta = re.search(r"BOL:\d+|\d{3}/\d{4}/[\d-]+", linha)
    # favorecido: texto entre os campos conhecidos que contém letras e termina em sufixo societário
    fav = re.search(r"([A-ZÀ-Ú][^;|\d]*?(?:Ltda|S\.A\.|ME|EPP))", linha)
    forma = re.search(r"(?i)pix|ted|bol[a-zé.]*|transf[^;|]*", linha[cc.end() if cc else 0:])
    via = re.search(r"[;|]([12])(?:[;|]|$)", linha)
    return novo_registro(arquivo, protocolo=prot and prot[0], data=data and data[0], valor=valor and valor[0],
                         favorecido=fav and fav[1], cnpj=cnpj and cnpj[0], centro_custo=cc and cc[0],
                         forma=forma and forma[0], conta=conta and conta[0], via=via and via[1])


def ler_txt(caminho: Path):
    """TXT em 3 layouts: ';' com cabeçalho, '|' sem cabeçalho e largura fixa (103 caracteres)."""
    linhas = ler_texto(caminho).splitlines()
    nome = caminho.name
    if linhas and linhas[0].lower().startswith("protocolo;"):           # layout ';'
        for linha in linhas[1:]:
            if not linha.strip() or linha.upper().startswith("TOTAL"):
                QUALIDADE["txt: linha vazia ou de TOTAL (descartada)"] += 1
                continue
            if linha.lower().startswith("protocolo;"):
                QUALIDADE["txt: cabeçalho repetido no meio do arquivo (descartado)"] += 1
                continue
            c = linha.split(";")
            if len(c) != 9:
                yield _recuperar_linha(linha, nome)
                continue
            yield novo_registro(nome, protocolo=c[0], data=c[1], valor=c[2], favorecido=c[3], cnpj=c[4],
                                centro_custo=c[5], forma=c[6], conta=c[7], via=c[8])
    elif linhas and "|" in linhas[0]:                                     # layout '|'
        for linha in linhas:
            if not linha.strip() or linha.upper().startswith("TOTAL"):
                QUALIDADE["txt: linha vazia ou de TOTAL (descartada)"] += 1
                continue
            c = linha.split("|")
            if len(c) == 10 and c[1] == "":                               # campo vazio extra após a data
                QUALIDADE["txt: separador '|' duplicado (campo vazio removido)"] += 1
                c = [c[0]] + c[2:]
            if len(c) != 9:
                yield _recuperar_linha(linha, nome)
                continue
            yield novo_registro(nome, data=c[0], favorecido=c[1], cnpj=c[2], valor=c[3], forma=c[4],
                                centro_custo=c[5], protocolo=c[6], via=c[7], conta=c[8])
    else:                                                                 # largura fixa
        for linha in linhas:
            if not linha.strip():
                continue
            if len(linha) != 103:
                QUALIDADE["txt: linha de largura fixa truncada (campos finais perdidos)"] += 1
            centavos = linha[8:21].strip()
            yield novo_registro(
                nome, data=linha[0:8], valor=int(centavos) / 100 if centavos.isdigit() else None,
                cnpj=linha[21:35], favorecido=linha[35:75].strip(), centro_custo=linha[75:85],
                protocolo=linha[85:99], forma=linha[99:102], via=linha[102:103] or None,
            )


# Sinônimos de cabeçalho no Excel -> campo padrão
CABECALHOS = {
    "protocolo": "protocolo", "id": "protocolo",
    "data": "data", "dt. pagamento": "data", "data_pgto": "data",
    "valor": "valor", "valor (r$)": "valor", "vlr": "valor",
    "favorecido": "favorecido", "fornecedor": "favorecido", "razao_social": "favorecido",
    "cnpj": "cnpj", "cnpj/cpf": "cnpj",
    "centro de custo": "centro_custo", "c. custo": "centro_custo", "cc": "centro_custo",
    "forma": "forma", "meio de pagamento": "forma", "tipo": "forma",
    "conta destino": "conta", "dados bancarios": "conta", "destino": "conta",
    "via": "via", "emissao": "via",
}


def ler_excel(caminho: Path):
    """Excel com várias abas; o cabeçalho muda de nome, ordem e linha. Detectamos linha a linha."""
    wb = openpyxl.load_workbook(caminho, read_only=True, data_only=True)
    for aba in wb.worksheets:
        mapa = None                                   # índice da coluna -> campo padrão
        for linha in aba.iter_rows(values_only=True):
            textos = [sem_acento(v) if isinstance(v, str) else "" for v in linha]
            if sum(t in CABECALHOS for t in textos) >= 5:                # achou (novo) cabeçalho
                mapa = {i: CABECALHOS[t] for i, t in enumerate(textos) if t in CABECALHOS}
                continue
            if mapa is None:
                continue                                                  # título ou aba auxiliar
            campos = {campo: linha[i] for i, campo in mapa.items() if i < len(linha)}
            if all(v is None for v in campos.values()):
                continue                                                  # linha em branco
            if any(isinstance(v, str) and v.strip().upper() == "TOTAL" for v in linha if v):
                QUALIDADE["excel: linha de TOTAL (descartada)"] += 1
                continue
            yield novo_registro(caminho.name, **campos)
        if mapa is None:
            QUALIDADE["excel: aba sem cabeçalho de pagamentos (ignorada)"] += 1


def carregar_comprovantes(pasta: Path = ENTRADA / "comprovantes"):
    """Lê os 175 arquivos e devolve a lista de registros normalizados."""
    leitores = {".xml": ler_xml, ".txt": ler_txt, ".xlsx": ler_excel}
    registros = []
    for caminho in sorted(pasta.rglob("*")):
        if caminho.suffix.lower() in leitores:
            for reg in leitores[caminho.suffix.lower()](caminho):
                # Linha em branco (só espaços) num TXT de largura fixa vira "registro" sem nenhum campo: é lixo
                if not any(reg[k] for k in ("protocolo", "data", "valor", "cnpj", "favorecido")):
                    QUALIDADE["geral: registro sem nenhum campo identificável (descartado)"] += 1
                    continue
                registros.append(reg)
    return registros


# ----------------------------------------------------------------------------
# Cadastros e pedidos
# ----------------------------------------------------------------------------
def carregar_cadastros(caminho: Path = ENTRADA / "centros_de_custo.xlsx"):
    """Devolve (centros {cc: area}, fornecedores [dict], solicitantes {chave: area})."""
    wb = openpyxl.load_workbook(caminho, read_only=True, data_only=True)

    def linhas(aba):
        it = wb[aba].iter_rows(values_only=True)
        cab = [str(c).strip() for c in next(it)]
        return [dict(zip(cab, r)) for r in it if any(r)]

    centros = {normalizar_cc(r["codigo"]): r["area_dona"] for r in linhas("centros_de_custo")}
    fornecedores = [{"nome": r["razao_social"], "cnpj": normalizar_cnpj(r["cnpj"]),
                     "cc_padrao": normalizar_cc(r["centro_custo_padrao"])} for r in linhas("fornecedores")]
    solicitantes = {}
    for r in linhas("solicitantes"):          # indexado por e-mail, id do Slack e nome
        for chave in (r["email"], r["id_slack"], r["nome"]):
            solicitantes[sem_acento(chave)] = {"nome": r["nome"], "area": r["area"], "email": r["email"]}
    return centros, fornecedores, solicitantes


def carregar_pedidos(pasta: Path = ENTRADA / "pedidos"):
    """Une CSV, Slack e e-mail num formato único: id, canal, data_hora, solicitante, texto."""
    pedidos = []
    with open(pasta / "pedidos.csv", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            pedidos.append({"id": r["id_pedido"], "canal": "csv", "data_hora": r["data_hora"],
                            "solicitante": r["email"] or r["solicitante"], "texto": r["texto"]})
    for m in json.loads((pasta / "slack_export.json").read_text(encoding="utf-8"))["messages"]:
        pedidos.append({"id": m["pedido_id"], "canal": "slack",
                        "data_hora": datetime.fromtimestamp(float(m["ts"]), FUSO_BRASILIA).strftime("%Y-%m-%d %H:%M"),
                        "solicitante": m.get("user") or m.get("user_name"), "texto": m["text"]})
    for caminho in sorted((pasta / "emails").glob("*.eml")):
        msg = email.message_from_bytes(caminho.read_bytes(), policy=email_policy)
        corpo = msg.get_body(preferencelist=("plain",)).get_content()
        remetente = re.search(r"<([^>]+)>", msg["From"] or "")
        # O nome do arquivo não é garantia (README da base): o ID vem do Message-ID (<ped-0163@...>)
        mid = re.search(r"ped-?(\d+)", msg["Message-ID"] or "", re.I)
        pedidos.append({"id": f"PED-{mid[1]}" if mid else caminho.stem, "canal": "email",
                        "data_hora": msg["Date"].datetime.strftime("%Y-%m-%d %H:%M") if msg["Date"] else "",
                        "solicitante": remetente[1] if remetente else msg["From"], "texto": corpo})
    return sorted(pedidos, key=lambda p: p["id"])
