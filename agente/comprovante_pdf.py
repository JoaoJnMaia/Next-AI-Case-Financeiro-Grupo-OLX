"""
Comprovante ilustrativo em PDF (sem dependências: PDF 1.4 escrito à mão, uma página, só texto).

Serve apenas para representar o anexo no chat de demonstração. Aplica a regra 4 da política:
a conta aparece mascarada (4 últimos dígitos) e o código de barras de boleto é omitido.
"""
from tratamento.leitura import mascarar_conta


def _brl(valor):
    return f"R$ {valor:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".") if valor is not None else "-"


def _texto_pdf(s: str) -> bytes:
    """String PDF literal em WinAnsi (cp1252), com parênteses e barra invertida escapados."""
    s = s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    return b"(" + s.encode("cp1252", "replace") + b")"


def gerar_pdf(pagamento: dict) -> bytes:
    p = pagamento
    forma = {"PIX": "PIX", "TED": "TED", "BOL": "Boleto"}.get(p.get("forma"), p.get("forma") or "-")
    linhas = [
        ("Protocolo", p.get("protocolo") or "-"),
        ("Favorecido", p.get("fornecedor") or "-"),
        ("CNPJ", p.get("cnpj") or "-"),
        ("Data do pagamento", p["data"].strftime("%d/%m/%Y") if p.get("data") else "não informada"),
        ("Valor", _brl(p.get("valor"))),
        ("Forma", forma),
        ("Destino", mascarar_conta(p.get("conta"))),
        ("Centro de custo", p.get("centro_custo") or "-"),
        ("Arquivo de origem", p.get("arquivo") or "-"),
    ]

    # Conteúdo da página (A4: 595 x 842 pt)
    c = [b"0.23 0.36 0.85 rg 0 772 595 70 re f",                       # faixa azul do topo
         b"BT /F2 18 Tf 1 1 1 rg 50 800 Td " + _texto_pdf("Comprovante de pagamento") + b" Tj ET",
         b"BT /F1 10 Tf 1 1 1 rg 50 782 Td " + _texto_pdf("Financeiro · representação gerada pelo agente") + b" Tj ET",
         b"0.85 0.87 0.9 RG 50 520 495 230 re S"]                        # moldura dos dados
    y = 725
    for rotulo, valor in linhas:
        c.append(b"BT /F1 10 Tf 0.42 0.45 0.52 rg 70 %d Td " % y + _texto_pdf(rotulo) + b" Tj ET")
        c.append(b"BT /F2 11 Tf 0.11 0.14 0.2 rg 210 %d Td " % y + _texto_pdf(str(valor)) + b" Tj ET")
        y -= 23
    c.append(b"BT /F1 8 Tf 0.42 0.45 0.52 rg 50 495 Td " + _texto_pdf(
        "Documento ilustrativo de um case fictício. Não tem validade bancária.") + b" Tj ET")
    c.append(b"BT /F1 8 Tf 0.42 0.45 0.52 rg 50 482 Td " + _texto_pdf(
        "Dados bancários mascarados conforme a política (regra 4).") + b" Tj ET")
    conteudo = b"\n".join(c)

    objetos = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R /F2 6 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(conteudo) + conteudo + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>",
    ]
    saida, offsets = bytearray(b"%PDF-1.4\n"), []
    for i, obj in enumerate(objetos, 1):
        offsets.append(len(saida))
        saida += b"%d 0 obj\n" % i + obj + b"\nendobj\n"
    xref = len(saida)
    saida += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objetos) + 1)
    saida += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    saida += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objetos) + 1, xref)
    return bytes(saida)
