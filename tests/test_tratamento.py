"""Testes da leitura e do tratamento dos formatos. Rodar: python -m unittest -v"""
import tempfile
import unittest
from datetime import date
from pathlib import Path

from tratamento import leitura as L


class TestNormalizadores(unittest.TestCase):
    def test_valor(self):
        for bruto in ("R$ 1.234,56", "1234,56", "1234.56", "1.234,56", 1234.56):
            self.assertEqual(L.normalizar_valor(bruto), 1234.56, bruto)
        self.assertEqual(L.normalizar_valor("16.674,50"), 16674.50)
        self.assertIsNone(L.normalizar_valor(""))

    def test_data_formatos(self):
        esperado = date(2026, 1, 7)
        for bruto in ("2026-01-07", "07/01/2026", "07/01/26", "07-jan-2026", "20260107", 46029):
            self.assertEqual(L.normalizar_data(bruto), esperado, bruto)

    def test_data_defeitos(self):
        self.assertIsNone(L.normalizar_data("31/02/2026"))              # data inexistente
        self.assertEqual(L.normalizar_data("07/01/2016"), date(2026, 1, 7))   # ano digitado errado
        self.assertEqual(L.normalizar_data("11/13/2026"), date(2026, 11, 13))  # formato americano

    def test_protocolo_cc_forma(self):
        self.assertEqual(L.normalizar_protocolo("PAG2026035421"), "PAG-2026-035421")
        self.assertIsNone(L.normalizar_protocolo("PAG20"))              # truncado
        self.assertEqual(L.normalizar_cc("FIN-06"), "CC-FIN-06")        # sem prefixo
        self.assertEqual(L.normalizar_forma("Transf. TED"), "TED")
        self.assertEqual(L.normalizar_forma("boleto bancário"), "BOL")

    def test_mascarar_conta(self):                                     # regra 4 da política
        self.assertEqual(L.mascarar_conta("237/6720/93339-0"), "conta final 3390")
        self.assertNotIn("4445711", L.mascarar_conta("BOL:44457117152226843120864022260788813502617341062"))


class TestLeitores(unittest.TestCase):
    def setUp(self):
        self.pasta = Path(tempfile.mkdtemp())

    def escrever(self, nome, conteudo, encoding="utf-8"):
        caminho = self.pasta / nome
        caminho.write_text(conteudo, encoding=encoding)
        return caminho

    def test_xml_v1_v2_e_malformado(self):
        xml = ('<?xml version="1.0"?><lote>'
               '<pagamento><protocolo>PAG-2026-000001</protocolo><dataPagamento>2026-01-01</dataPagamento>'
               '<valor>R$ 10,00</valor><tipo>PIX</tipo><favorecido><nome>Silva & Araújo ME</nome>'   # '&' sem escape
               '<cnpj>99.300.001/0001-00</cnpj></favorecido><centroCusto>CC-MKT-01</centroCusto></pagamento>'
               '<Registro protocolo="PAG-2026-000002" data="02/01/26" vlr="20,00" forma="TED" via="2">'
               '<Fav cnpj="99.300.002/0001-00">Beta Ltda</Fav><CC>CC-TEC-01<Conta b="1" a="2" c="12345-6"/>'
               '</Registro>')                                                                      # <CC> sem fechar
        regs = list(L.ler_xml(self.escrever("a.xml", xml)))
        self.assertEqual([r["protocolo"] for r in regs], ["PAG-2026-000001", "PAG-2026-000002"])
        self.assertEqual(regs[0]["favorecido"], "Silva & Araújo ME")
        self.assertEqual(regs[1]["via"], 2)
        self.assertEqual(regs[1]["centro_custo"], "CC-TEC-01")

    def test_txt_ponto_e_virgula_latin1(self):
        txt = ("protocolo;data;valor;favorecido;cnpj;centro_custo;forma;conta_destino;via\n"
               "PAG-2026-000003;08-jun-2026;R$ 1.000,00;Construções ME;99.300.003/0001-00;CC-RH-01;Pix;1/2/3;1\n"
               "TOTAL;1;1000\n")
        regs = list(L.ler_txt(self.escrever("b.txt", txt, encoding="cp1252")))
        self.assertEqual(len(regs), 1)
        self.assertEqual(regs[0]["favorecido"], "Construções ME")
        self.assertEqual(regs[0]["valor"], 1000.0)

    def test_txt_pipe_com_separador_extra(self):
        txt = "2026-07-02||Cedro EPP|99.300.655/0001-00|8297,51|PIX|CC-MKT-01|PAG-2026-089223|1|341/0597/14725-1\n"
        reg = next(L.ler_txt(self.escrever("c.txt", txt)))
        self.assertEqual((reg["protocolo"], reg["valor"], reg["favorecido"]), ("PAG-2026-089223", 8297.51, "Cedro EPP"))

    def test_txt_largura_fixa(self):
        linha = ("20260313" + "0000000664150" + "99300241000100" + "AMBAR PRODUCOES LTDA".ljust(40)
                 + "CC-JUR-03 " + "PAG2026035421" + " " + "PIX" + "1")
        self.assertEqual(len(linha), 103)
        reg = next(L.ler_txt(self.escrever("d.txt", linha + "\n")))
        self.assertEqual((reg["data"], reg["valor"], reg["protocolo"], reg["forma"]),
                         (date(2026, 3, 13), 6641.50, "PAG-2026-035421", "PIX"))

    def test_excel_cabecalho_variavel(self):
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(["Relatório de pagamentos"])                        # título antes do cabeçalho
        ws.append(["Dados bancários", "Emissão", "ID", "Dt. Pagamento", "C. Custo", "Valor (R$)",
                   "Fornecedor", "Meio de pagamento", "CNPJ/CPF"])    # ordem diferente
        ws.append(["1/2/3", "2ª via", "PAG-2026-000004", 46029, "CC-FIN-01", 50.5, "Gama S.A.", "ted",
                   "99.300.004/0001-00"])
        ws.append(["TOTAL", None, None, None, None, 50.5])
        caminho = self.pasta / "e.xlsx"
        wb.save(caminho)
        regs = list(L.ler_excel(caminho))
        self.assertEqual(len(regs), 1)
        self.assertEqual((regs[0]["protocolo"], regs[0]["data"], regs[0]["via"]),
                         ("PAG-2026-000004", date(2026, 1, 7), 2))


@unittest.skipUnless((L.ENTRADA / "comprovantes").exists(), "base não está em dados/entrada/base_candidato")
class TestBaseReal(unittest.TestCase):
    def test_carrega_todos_os_formatos(self):
        regs = L.carregar_comprovantes()
        self.assertGreater(len(regs), 149_000)
        self.assertEqual({r["arquivo"].rsplit(".", 1)[1] for r in regs}, {"xml", "txt", "xlsx"})

    def test_pedidos(self):
        pedidos = L.carregar_pedidos()
        self.assertEqual(len(pedidos), 8000)
        self.assertEqual(len({p["id"] for p in pedidos}), 8000)


if __name__ == "__main__":
    unittest.main()
