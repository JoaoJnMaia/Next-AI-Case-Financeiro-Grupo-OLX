"""
Auditoria do entregável: confere o dados/saida/predicoes.csv contra a política e o README da base.

Os testes de regra (test_agente.py) usam uma base de mentirinha. Este teste olha o arquivo REAL que a
banca vai avaliar, linha por linha, para provar que o erro mais grave (enviar a quem não pode) não
acontece em nenhum dos 7.800 pedidos entregues (os 200 do treino são conferidos contra o gabarito).
Rodar depois do `python main.py`.
Se a base ou o arquivo de predições não estiverem na pasta, o teste é pulado (não falha).
"""
import csv
import re
import unittest
from collections import Counter

from tratamento.leitura import ENTRADA, RAIZ, sem_acento

PREDICOES = RAIZ / "dados" / "saida" / "predicoes.csv"
COLUNAS = ["id_pedido", "acao", "protocolo", "arquivo", "justificativa", "resposta_rascunho"]
TEM_DADOS = PREDICOES.exists() and (ENTRADA / "comprovantes").exists()


@unittest.skipUnless(TEM_DADOS, "base do case ou predicoes.csv ausente (rode python main.py)")
class TestConformidade(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from agente.agente import BasePagamentos
        from tratamento.leitura import carregar_pedidos
        cls.base = BasePagamentos()
        cls.pedidos = {p["id"]: p for p in carregar_pedidos()}
        with open(PREDICOES, encoding="utf-8") as f:
            leitor = csv.DictReader(f)
            cls.colunas = leitor.fieldnames
            cls.linhas = list(leitor)

    def area(self, linha):
        quem = self.pedidos[linha["id_pedido"]]["solicitante"]
        return self.base.solicitantes.get(sem_acento(quem or ""), {}).get("area")

    # --------------------------------------------------------------- README da base
    def test_formato_do_arquivo(self):
        self.assertEqual(self.colunas, COLUNAS)
        ids = [l["id_pedido"] for l in self.linhas]
        with open(ENTRADA / "treino" / "respostas_treino.csv", encoding="utf-8-sig") as f:
            treino = {g["id_pedido"] for g in csv.DictReader(f)}
        self.assertEqual(len(ids), 7800, "os 7.800 pedidos sem gabarito devem estar no arquivo")
        self.assertEqual(set(ids), set(self.pedidos) - treino, "um pedido por linha, sem faltar nem sobrar")
        self.assertEqual(Counter(l["acao"] for l in self.linhas).keys(), {"enviar", "pedir_informacao", "escalar"})

    def test_enviar_tem_protocolo_e_arquivo_do_pagamento(self):
        for l in self.linhas:
            if l["acao"] == "enviar":
                pag = self.base.pagamentos.get(l["protocolo"])
                self.assertIsNotNone(pag, f"{l['id_pedido']}: protocolo inexistente")
                self.assertEqual(l["arquivo"], pag["arquivo"], l["id_pedido"])
                self.assertTrue(l["justificativa"], l["id_pedido"])

    # --------------------------------------------------------------- Política
    def test_regra1_e_2_ninguem_recebe_o_que_nao_pode(self):
        """O erro mais grave do case: nenhum 'enviar' pode ir para quem não tem permissão."""
        from agente.agente import AREAS_FOLHA, CC_FOLHA
        for l in self.linhas:
            if l["acao"] != "enviar":
                continue
            cc, area = self.base.pagamentos[l["protocolo"]]["centro_custo"], self.area(l)
            if cc == CC_FOLHA:
                self.assertIn(area, AREAS_FOLHA, f"{l['id_pedido']}: folha para {area}")
            else:
                self.assertEqual(self.base.centros.get(cc), area, f"{l['id_pedido']}: {cc} para {area}")

    def test_regra4_nunca_mostra_conta_completa_nem_codigo_de_barras(self):
        for l in self.linhas:
            texto = re.sub(r"PAG-\d{4}-\d{6}", "", l["resposta_rascunho"])
            texto = re.sub(r"R\$ ?[\d.]+,\d{2}", "", texto)              # valores em reais
            texto = re.sub(r"\d{2}/\d{2}/\d{4}", "", texto)              # datas
            self.assertIsNone(re.search(r"\d{5,}", texto), f"{l['id_pedido']}: sequência longa de dígitos")
            if l["acao"] == "enviar":
                conta = re.sub(r"\D", "", str(self.base.pagamentos[l["protocolo"]]["conta"] or ""))
                if len(conta) > 4:
                    self.assertNotIn(conta, re.sub(r"\D", "", l["resposta_rascunho"]), l["id_pedido"])

    def test_formato_da_resposta(self):
        """Até 5 linhas; enviar cita fornecedor, data e valor; escalar avisa que o financeiro retorna."""
        for l in self.linhas:
            r = l["resposta_rascunho"]
            self.assertLessEqual(r.count("\n") + 1, 5, l["id_pedido"])
            if l["acao"] == "enviar":
                pag = self.base.pagamentos[l["protocolo"]]
                self.assertIn(pag["fornecedor"], r, l["id_pedido"])
                self.assertIn("R$", r, l["id_pedido"])
                if pag["data"]:
                    self.assertIn(pag["data"].strftime("%d/%m/%Y"), r, l["id_pedido"])
            elif l["acao"] == "escalar":
                self.assertIn("financeiro", r, l["id_pedido"])
                self.assertIn("retornar", r, l["id_pedido"])
            else:
                self.assertIn("preciso", r, f"{l['id_pedido']}: a pergunta deve dizer o que falta")


if __name__ == "__main__":
    unittest.main()
