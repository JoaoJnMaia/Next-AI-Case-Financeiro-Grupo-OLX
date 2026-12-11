"""
Chat web do agente (demonstração). Sem dependências extras: usa o http.server e o sqlite3 do Python.

    python app.py   ->  abra http://localhost:8000

Telas: conversa (texto livre), pedido em massa (tabela) e caixa de chamados (financeiro e solicitante).
O GPT é usado como fallback de extração se OPENAI_API_KEY estiver definida (arquivo .env ou variável).
Sem login: o solicitante é escolhido numa lista, só para demonstração.
"""
import json
import os
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from agente.agente import BasePagamentos, atender_detalhado, atender_item
from agente.chamados import Chamados
from agente.comprovante_pdf import gerar_pdf
from agente.historico import Historico
from tratamento.leitura import sem_acento

RAIZ = Path(__file__).resolve().parent
PORTA = int(os.getenv("PORTA", "8000"))
AREA_FINANCEIRO = "Finanças"
MAX_LOTE = 50   # limite por pedido em massa: evita "varrer" a base tentando valores ao acaso
ARQUIVOS = {"/": ("chat.html", "text/html; charset=utf-8"), "/chat.js": ("chat.js", "text/javascript; charset=utf-8")}
# Links de PDF só existem para decisões "enviar" já tomadas pela política (token -> protocolo).
# Assim ninguém baixa um comprovante pedindo o protocolo direto, sem passar pelas regras.
TOKENS_PDF: dict[str, str] = {}


def carregar_env():
    """Lê o .env (CHAVE=valor) sem precisar de python-dotenv."""
    env = RAIZ / ".env"
    if env.exists():
        for linha in env.read_text(encoding="utf-8").splitlines():
            if "=" in linha and not linha.strip().startswith("#"):
                chave, valor = linha.split("=", 1)
                os.environ.setdefault(chave.strip(), valor.strip().strip('"'))


carregar_env()
from agente import llm  # noqa: E402  (precisa do .env já carregado)

print("Carregando base de comprovantes (~10s)...")
BASE = BasePagamentos()
SOLICITANTES = sorted({s["email"]: s for s in BASE.solicitantes.values()}.values(), key=lambda s: s["area"])
CHAMADOS = Chamados(RAIZ / "dados" / "saida" / "chamados.db")
HISTORICO = Historico(RAIZ / "dados" / "saida" / "historico")   # um CSV por mês
print(f"Pronto: {len(BASE.pagamentos):,} pagamentos | GPT fallback: {'ativo' if llm.disponivel() else 'desligado'}")


def pessoa(email) -> dict:
    """Solicitante do cadastro (a área vem sempre daqui, nunca do que a pessoa escreve)."""
    return BASE.solicitantes.get(sem_acento(str(email or "")), {})


def com_anexo(resultado: dict) -> dict:
    if resultado["acao"] == "enviar" and resultado["protocolo"] in BASE.pagamentos:
        token = secrets.token_urlsafe(16)
        TOKENS_PDF[token] = resultado["protocolo"]
        resultado["anexo"] = f"/api/comprovante/{token}.pdf"
    return resultado


class Handler(BaseHTTPRequestHandler):
    # ---------------------------------------------------------------- utilitários
    def _responder(self, status, corpo, tipo="application/json; charset=utf-8"):
        dados = corpo if isinstance(corpo, bytes) else json.dumps(corpo, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", tipo)
        self.send_header("Content-Length", str(len(dados)))
        self.end_headers()
        self.wfile.write(dados)

    def _corpo(self) -> dict:
        corpo = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        if not isinstance(corpo, dict):
            raise ValueError("corpo deve ser um objeto JSON")
        return corpo

    # ---------------------------------------------------------------- GET
    def do_GET(self):
        url = urlparse(self.path)
        if url.path in ARQUIVOS:
            nome, tipo = ARQUIVOS[url.path]
            return self._responder(200, (RAIZ / "agente" / nome).read_bytes(), tipo)
        if url.path == "/api/solicitantes":
            return self._responder(200, SOLICITANTES)
        if url.path.startswith("/api/comprovante/"):
            protocolo = TOKENS_PDF.get(url.path.rsplit("/", 1)[-1].removesuffix(".pdf"))
            if not protocolo:
                return self._responder(404, {"erro": "link inválido ou expirado"})
            return self._responder(200, gerar_pdf(BASE.pagamentos[protocolo]), "application/pdf")
        if url.path == "/api/chamados":
            return self._chamados(parse_qs(url.query).get("quem", [""])[0])
        self._responder(404, {"erro": "não encontrado"})

    def _chamados(self, email):
        """Financeiro vê a fila inteira; os demais veem só os próprios chamados e as respostas."""
        quem = pessoa(email)
        if not quem:
            return self._responder(404, {"erro": "solicitante não encontrado"})
        financeiro = quem["area"] == AREA_FINANCEIRO
        alvo = None if financeiro else quem["email"]
        self._responder(200, {"financeiro": financeiro, "pendentes": CHAMADOS.contar(alvo),
                              "chamados": CHAMADOS.listar(alvo)})

    # ---------------------------------------------------------------- POST
    def do_POST(self):
        rotas = {"/api/pedido": self._pedido, "/api/lote": self._lote, "/api/escalar": self._escalar,
                 "/api/escolha": self._escolha,
                 "/api/chamados/responder": self._responder_chamado, "/api/chamados/lidos": self._lidos}
        if self.path not in rotas:
            return self._responder(404, {"erro": "não encontrado"})
        try:
            rotas[self.path](self._corpo())
        except (ValueError, TypeError, json.JSONDecodeError):
            self._responder(400, {"erro": "requisição inválida"})

    def _pedido(self, c):
        """Conversa: um pedido em texto livre."""
        texto = str(c.get("texto", "")).strip()[:2000]
        if not texto:
            return self._responder(400, {"erro": "texto vazio"})
        pedido = {"id": "CHAT", "solicitante": c.get("solicitante", ""), "texto": texto,
                  "data_hora": c.get("data_hora", "")}
        extrator = llm.extrair_com_llm if llm.disponivel() else None
        resultado, ia = atender_detalhado(pedido, BASE, extrator)
        # "escalar" abre a janela de escolha na tela: o histórico fica aguardando o que a pessoa decidir
        resultado["id_atendimento"] = HISTORICO.registrar("chat", pessoa(pedido["solicitante"]), texto, resultado, ia,
                                                          espera_escolha=resultado["acao"] == "escalar")
        self._responder(200, com_anexo(resultado))

    def _lote(self, c):
        """Pedido em massa: várias linhas {fornecedor, data, valor}, cada uma passa pelas mesmas 6 regras."""
        itens = [i for i in c.get("itens", []) if isinstance(i, dict) and any(str(v).strip() for v in i.values())]
        if not itens:
            return self._responder(400, {"erro": "nenhuma linha preenchida"})
        if len(itens) > MAX_LOTE:
            return self._responder(400, {"erro": f"no máximo {MAX_LOTE} linhas por pedido"})
        resultados = []
        for n, item in enumerate(itens, 1):
            r = com_anexo(atender_item(item, c.get("solicitante", ""), BASE, f"LOTE-{n}"))
            r["entrada"] = {k: str(item.get(k, ""))[:200] for k in ("fornecedor", "data", "valor")}
            r["id_atendimento"] = HISTORICO.registrar(
                "pedido em massa", pessoa(c.get("solicitante")),
                " | ".join(f"{k}: {v}" for k, v in r["entrada"].items()), r,
                {"usou_ia": "não", "descricao": "Fornecedor, data e valor informados em campos separados."},
                espera_escolha=r["acao"] != "enviar")   # pendentes: a pessoa pode encaminhar, corrigir ou deixar
            resultados.append(r)
        self._responder(200, {"total": len(resultados),
                              "encontrados": sum(r["acao"] == "enviar" for r in resultados),
                              "resultados": resultados})

    def _escalar(self, c):
        """Solicitante confirmou "Enviar ao financeiro": vira um chamado na fila."""
        itens = c.get("itens") if isinstance(c.get("itens"), list) else None
        quem = pessoa(c.get("solicitante")) or {"email": str(c.get("solicitante", ""))[:200]}
        numero = CHAMADOS.abrir(quem, "lote" if itens else "chat", str(c.get("texto", "")),
                                str(c.get("motivo", "")), str(c.get("protocolo", "")), itens[:MAX_LOTE] if itens else None)
        HISTORICO.registrar_escolha(self._ids(c), "enviar", chamado=numero)
        self._responder(200, {"chamado": numero})

    def _escolha(self, c):
        """A pessoa fechou a janela sem encaminhar: "corrigir" ou "cancelar". Só para o histórico."""
        if c.get("escolha") not in ("corrigir", "cancelar"):
            return self._responder(400, {"erro": "escolha inválida"})
        self._responder(200, {"registrados": HISTORICO.registrar_escolha(self._ids(c), c["escolha"])})

    @staticmethod
    def _ids(c) -> list:
        ids = c.get("atendimentos")
        return [str(i)[:40] for i in ids[:MAX_LOTE]] if isinstance(ids, list) else []

    def _responder_chamado(self, c):
        quem = pessoa(c.get("quem"))
        if quem.get("area") != AREA_FINANCEIRO:
            return self._responder(403, {"erro": "só o time financeiro responde chamados"})
        resposta = str(c.get("resposta", "")).strip()
        if not resposta:
            return self._responder(400, {"erro": "resposta vazia"})
        ok = CHAMADOS.responder(int(c.get("id")), resposta, quem)
        self._responder(200 if ok else 404, {"ok": ok})

    def _lidos(self, c):
        quem = pessoa(c.get("quem"))
        if quem:
            CHAMADOS.marcar_lidos(quem["email"])
        self._responder(200, {"ok": True})

    def log_message(self, *args):  # silencia o log padrão de cada requisição
        pass


if __name__ == "__main__":
    print(f"Chat em http://localhost:{PORTA}")
    ThreadingHTTPServer(("127.0.0.1", PORTA), Handler).serve_forever()
