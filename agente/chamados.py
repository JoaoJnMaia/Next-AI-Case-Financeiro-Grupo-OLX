"""
Fila de chamados do time financeiro, guardada em SQLite (vem com o Python, nada a instalar).

Um chamado nasce quando o solicitante confirma "Enviar ao financeiro" (no chat ou no pedido em massa).
O financeiro vê os chamados abertos, responde, e o solicitante vê a resposta na própria caixa.

Ciclo de vida:  aberto  ──(financeiro responde)──►  respondido  ──(solicitante abre a caixa)──►  lido
"""
import json
import sqlite3
import threading
from datetime import datetime

ESQUEMA = """
CREATE TABLE IF NOT EXISTS chamados (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    criado_em      TEXT NOT NULL,
    solicitante    TEXT NOT NULL,              -- e-mail do cadastro
    nome           TEXT,
    area           TEXT,
    origem         TEXT NOT NULL,              -- chat | lote
    texto          TEXT,                       -- pedido original (chat) ou resumo (lote)
    motivo         TEXT,                       -- por que o agente não resolveu sozinho
    protocolo      TEXT,
    itens          TEXT,                       -- JSON com as linhas pendentes do pedido em massa
    status         TEXT NOT NULL DEFAULT 'aberto',
    resposta       TEXT,
    respondido_por TEXT,
    respondido_em  TEXT,
    lido           INTEGER NOT NULL DEFAULT 0  -- solicitante já viu a resposta?
)"""


def numero(id_):
    return f"FIN-{id_:05d}"


def _agora():
    return datetime.now().isoformat(timespec="seconds")


class Chamados:
    def __init__(self, caminho):
        # Um servidor com várias threads usa a mesma conexão; a trava garante uma escrita por vez
        self.con = sqlite3.connect(caminho, check_same_thread=False)
        self.con.row_factory = sqlite3.Row
        self.trava = threading.Lock()
        with self.trava, self.con:
            self.con.execute(ESQUEMA)

    def abrir(self, solicitante: dict, origem: str, texto: str, motivo: str, protocolo: str = "",
              itens: list | None = None) -> str:
        with self.trava, self.con:
            cur = self.con.execute(
                "INSERT INTO chamados (criado_em, solicitante, nome, area, origem, texto, motivo, protocolo, itens)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (_agora(), solicitante.get("email", ""), solicitante.get("nome", ""), solicitante.get("area", ""),
                 origem, texto[:2000], motivo[:500], protocolo[:200],
                 json.dumps(itens, ensure_ascii=False) if itens else None))
        return numero(cur.lastrowid)

    def listar(self, email: str | None = None, limite: int = 100) -> list[dict]:
        """email=None: todos (visão do financeiro, abertos primeiro). Com email: só os da pessoa."""
        filtro, args = ("WHERE solicitante = ?", (email,)) if email else ("", ())
        with self.trava:
            linhas = self.con.execute(
                f"SELECT * FROM chamados {filtro} ORDER BY status = 'respondido', id DESC LIMIT ?",
                (*args, limite)).fetchall()
        saida = []
        for l in linhas:
            d = dict(l)
            d["numero"] = numero(d["id"])
            d["itens"] = json.loads(d["itens"]) if d["itens"] else []
            saida.append(d)
        return saida

    def contar(self, email: str | None = None) -> int:
        """Financeiro: chamados abertos. Solicitante: respostas que ainda não viu."""
        sql, args = (("SELECT COUNT(*) FROM chamados WHERE status = 'aberto'", ()) if email is None else
                     ("SELECT COUNT(*) FROM chamados WHERE solicitante = ? AND status = 'respondido' AND lido = 0",
                      (email,)))
        with self.trava:
            return self.con.execute(sql, args).fetchone()[0]

    def responder(self, id_: int, resposta: str, quem: dict) -> bool:
        with self.trava, self.con:
            cur = self.con.execute(
                "UPDATE chamados SET status = 'respondido', resposta = ?, respondido_por = ?, respondido_em = ?,"
                " lido = 0 WHERE id = ?", (resposta[:2000], quem.get("nome", ""), _agora(), id_))
        return cur.rowcount == 1

    def marcar_lidos(self, email: str):
        with self.trava, self.con:
            self.con.execute("UPDATE chamados SET lido = 1 WHERE solicitante = ? AND status = 'respondido'", (email,))
