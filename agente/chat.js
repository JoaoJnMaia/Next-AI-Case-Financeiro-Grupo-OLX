// Tela do agente: conversa, pedido em massa e caixa de chamados.
// Todo texto vindo do servidor entra com textContent (nunca innerHTML), para não permitir injeção de HTML.

const $ = id => document.getElementById(id);
const select = $("solicitante");
const ROTULO = { enviar: "Enviar comprovante", pedir_informacao: "Pedir informação", escalar: "Escalar para o financeiro" };
const SITUACAO = { enviar: "Encontrado", pedir_informacao: "Falta informação", escalar: "Precisa do financeiro" };

// Cria um elemento: el("td", {className: "x"}, "texto", outroElemento)
function el(tag, props = {}, ...filhos) {
  const e = Object.assign(document.createElement(tag), props);
  e.append(...filhos.filter(f => f !== null && f !== undefined));
  return e;
}

async function api(caminho, corpo) {
  const opcoes = corpo ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(corpo) } : {};
  const r = await fetch(caminho, opcoes);
  const d = await r.json();
  if (!r.ok) throw new Error(d.erro || "Erro no servidor");
  return d;
}

function linkPdf(d) {
  if (!d.anexo) return null;
  const nome = `comprovante_${d.protocolo}.pdf`;
  return el("a", { className: "anexo", href: d.anexo, target: "_blank", rel: "noopener", download: nome },
            el("b", { textContent: "PDF" }), " " + nome);
}

const dataBr = iso => iso ? new Date(iso).toLocaleString("pt-BR", { dateStyle: "short", timeStyle: "short" }) : "";

// ------------------------------------------------------------------ Solicitante e abas
api("/api/solicitantes").then(lista => {
  for (const s of lista) select.add(new Option(`${s.nome} — ${s.area}`, s.email));
  atualizarSino();
  carregarMinhaLista();
});
select.addEventListener("change", () => { $("caixa").hidden = true; atualizarSino(); carregarMinhaLista(); });

document.querySelectorAll("nav button").forEach(botao => botao.addEventListener("click", () => {
  document.querySelectorAll("nav button").forEach(b => b.setAttribute("aria-selected", b === botao));
  document.querySelectorAll(".aba").forEach(a => { a.hidden = a.id !== botao.dataset.aba; });
}));

// ------------------------------------------------------------------ Pop-up antes de escalar
// Devolve a escolha da pessoa: "enviar" (ao financeiro), "corrigir" ou "cancelar"
const fundo = $("fundo");
function abrirPopup(motivo, titulo = "Não posso enviar este comprovante") {
  $("popup-titulo").textContent = titulo;
  $("popup-motivo").textContent = motivo;
  fundo.hidden = false;
  fundo.querySelector(".principal").focus();
  return new Promise(resolver => {
    const fechar = escolha => { fundo.hidden = true; fundo.onclick = null; document.onkeydown = null; resolver(escolha); };
    fundo.onclick = e => {
      const b = e.target.closest("button");
      if (b) fechar(b.dataset.escolha); else if (e.target === fundo) fechar("cancelar");
    };
    document.onkeydown = e => { if (e.key === "Escape") fechar("cancelar"); };
  });
}

// Avisa o histórico que a pessoa NÃO encaminhou ao financeiro ("corrigir" ou "cancelar").
// Falha aqui não atrapalha o atendimento: é só registro.
function registrarEscolha(atendimentos, escolha) {
  if (atendimentos.length) api("/api/escolha", { atendimentos, escolha: escolha === "corrigir" ? "corrigir" : "cancelar" }).catch(() => {});
}

// ------------------------------------------------------------------ Aba 1: conversa
const chat = $("chat"), texto = $("texto"), botaoEnviar = $("enviar");

function balao(classe, conteudo) {
  const div = el("div", { className: "msg " + classe, textContent: conteudo });
  chat.appendChild(div);
  chat.scrollTop = chat.scrollHeight;
  return div;
}

async function perguntar(mensagem) {
  balao("eu", mensagem);
  botaoEnviar.disabled = true;
  const espera = balao("agente", "Analisando...");
  try {
    const d = await api("/api/pedido", { solicitante: select.value, texto: mensagem });
    espera.textContent = "";
    const badge = el("span", { className: "badge " + d.acao, textContent: ROTULO[d.acao] || d.acao });
    const corpo = el("div", { textContent: d.resposta_rascunho });
    const meta = el("div", { className: "meta", textContent: `Motivo: ${d.justificativa}`
      + (d.protocolo ? `\nProtocolo: ${d.protocolo}` : "") + (d.arquivo ? `\nArquivo: ${d.arquivo}` : "") });
    espera.append(badge, corpo, linkPdf(d) || "", meta);
    if (d.acao === "escalar") await confirmarEscalacao(d, mensagem, corpo, badge);
  } catch (e) {
    espera.textContent = "Erro ao falar com o agente. O servidor está rodando?";
  }
  botaoEnviar.disabled = false;
}

async function confirmarEscalacao(d, mensagem, corpo, badge) {
  const motivo = d.motivo_curto || d.justificativa;
  const escolha = await abrirPopup(motivo);
  const atendimentos = d.id_atendimento ? [d.id_atendimento] : [];
  if (escolha === "enviar") {
    const { chamado } = await api("/api/escalar", { solicitante: select.value, texto: mensagem, motivo,
                                                    protocolo: d.protocolo, atendimentos });
    corpo.textContent = `${d.resposta_rascunho}\nChamado ${chamado} aberto. Acompanhe em "Minhas solicitações".`;
    return;
  }
  registrarEscolha(atendimentos, escolha);
  badge.className = "badge pedir_informacao";
  badge.textContent = "Não encaminhado";
  if (escolha === "corrigir") {
    corpo.textContent = `${motivo}\nAjuste a solicitação abaixo e envie de novo.`;
    texto.value = mensagem; texto.focus();
  } else {
    corpo.textContent = "Pedido cancelado. Nada foi enviado ao time financeiro.";
  }
}

$("form").addEventListener("submit", e => {
  e.preventDefault();
  if (texto.value.trim()) { perguntar(texto.value.trim()); texto.value = ""; }
});
texto.addEventListener("keydown", e => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); botaoEnviar.click(); } });

// ------------------------------------------------------------------ Aba 2: pedido em massa
const linhas = $("editor-linhas"), resultado = $("resultado-massa");

// Lista PESSOAL de fornecedores (fica no navegador, separada por solicitante).
// Não mostramos o cadastro da empresa: a pessoa não deve descobrir quais fornecedores existem.
const chaveLista = () => `fornecedores:${select.value}`;
const minhaLista = () => JSON.parse(localStorage.getItem(chaveLista()) || "[]");
const naLista = nome => minhaLista().some(n => n.toLowerCase() === nome.toLowerCase());

function carregarMinhaLista() {
  $("lista-fornecedores").replaceChildren(...minhaLista().map(n => el("option", { value: n })));
  linhas.querySelectorAll("input[name=fornecedor]").forEach(i => i.dispatchEvent(new Event("input")));
}

function adicionarNaLista(nome) {
  if (!nome || naLista(nome)) return;
  localStorage.setItem(chaveLista(), JSON.stringify([...minhaLista(), nome].sort((a, b) => a.localeCompare(b, "pt-BR"))));
  carregarMinhaLista();
}

// Data: a pessoa digita só números e as barras aparecem sozinhas (22072026 -> 22/07/2026).
// Se ela mesma digitar a barra depois de 1 dígito, completa com zero (7/ -> 07/).
function mascaraData(bruto) {
  const partes = bruto.split("/");
  const digitos = partes.map((p, i) => {
    const d = p.replace(/\D/g, "");
    return i < 2 && i < partes.length - 1 && d.length === 1 ? "0" + d : d;
  }).join("").slice(0, 8);
  return [digitos.slice(0, 2), digitos.slice(2, 4), digitos.slice(4)].filter(Boolean).join("/");
}

// Datas vindas do Excel no formato 2026-07-22 viram 22/07/2026
const dataParaTela = v => /^\d{4}-\d{2}-\d{2}/.test(v) ? v.slice(0, 10).split("-").reverse().join("/") : mascaraData(v);

function campoFornecedor(valor) {
  const input = el("input", { name: "fornecedor", value: valor || "", placeholder: "Nome do fornecedor" });
  input.setAttribute("list", "lista-fornecedores");          // sugere só os da lista pessoal
  const botao = el("button", { type: "button", className: "add-forn", hidden: true });
  input.addEventListener("input", () => {
    const nome = input.value.trim();
    botao.hidden = !nome || naLista(nome);
    botao.textContent = `+ Adicionar "${nome}" à minha lista de fornecedores`;
  });
  botao.onclick = () => { adicionarNaLista(input.value.trim()); input.focus(); };
  input.dispatchEvent(new Event("input"));
  return el("td", {}, input, botao);
}

function campoData(valor) {
  const input = el("input", { name: "data", value: valor ? dataParaTela(valor) : "", placeholder: "DD/MM/AAAA",
                              inputMode: "numeric", maxLength: 10 });
  input.addEventListener("input", () => { input.value = mascaraData(input.value); });
  return el("td", {}, input);
}

function novaLinha(valores = {}) {
  const tr = el("tr", {}, campoFornecedor(valores.fornecedor), campoData(valores.data),
    el("td", {}, el("input", { name: "valor", value: valores.valor || "", placeholder: "0.000,00", inputMode: "decimal" })));
  tr.append(el("td", {}, el("button", { type: "button", className: "remover", textContent: "×", title: "Remover linha",
    onclick: () => { tr.remove(); if (!linhas.children.length) novaLinha(); } })));
  linhas.append(tr);
}

function lerEditor() {
  return [...linhas.children]
    .map(tr => Object.fromEntries([...tr.querySelectorAll("input")].map(i => [i.name, i.value.trim()])))
    .filter(item => item.fornecedor || item.data || item.valor);
}

function preencherEditor(itens) {
  linhas.textContent = "";
  (itens.length ? itens : [{}]).forEach(novaLinha);
}

// Colar do Excel: cada linha vira uma linha da tabela (colunas separadas por tab ou ;)
$("abrir-colar").onclick = () => { $("area-colar").hidden = !$("area-colar").hidden; $("colar").focus(); };
$("importar").onclick = () => {
  const itens = $("colar").value.split(/\r?\n/)
    .map(l => l.split(/\t|;/).map(c => c.trim()))
    .filter(c => c.some(Boolean) && !/fornecedor/i.test(c[0]))          // ignora linha de cabeçalho
    .map(([fornecedor = "", data = "", valor = ""]) => ({ fornecedor, data, valor }));
  preencherEditor([...lerEditor(), ...itens].slice(0, 50));
  $("colar").value = ""; $("area-colar").hidden = true;
};
$("mais-linha").onclick = () => novaLinha();
$("limpar").onclick = () => { preencherEditor([]); resultado.textContent = ""; };
$("verificar").onclick = verificarLote;

async function verificarLote() {
  const itens = lerEditor();
  resultado.textContent = "";
  if (!itens.length) return resultado.append(el("div", { className: "aviso", textContent: "Preencha ao menos uma linha." }));
  $("verificar").disabled = true;
  try {
    mostrarResultado(await api("/api/lote", { solicitante: select.value, itens }));
  } catch (e) {
    resultado.append(el("div", { className: "aviso", textContent: e.message }));
  }
  $("verificar").disabled = false;
}

function mostrarResultado(d) {
  const pendentes = d.resultados.filter(r => r.acao !== "enviar");
  resultado.append(el("div", { className: "resumo" }, `Encontrei ${d.encontrados} de ${d.total} comprovantes.`,
    el("span", { textContent: pendentes.length ? ` ${pendentes.length} precisam de atenção.` : " Todos prontos." })));

  const corpo = el("tbody");
  d.resultados.forEach((r, i) => corpo.append(el("tr", {},
    el("td", { textContent: i + 1 }),
    el("td", { textContent: r.entrada.fornecedor || "—" }),
    el("td", { textContent: r.entrada.data || "—" }),
    el("td", { textContent: r.entrada.valor || "—" }),
    el("td", {}, el("span", { className: "badge " + r.acao, textContent: SITUACAO[r.acao] })),
    el("td", {}, r.acao === "enviar" ? linkPdf(r) : (r.motivo_curto || r.justificativa)),
  )));
  resultado.append(el("table", {},
    el("thead", {}, el("tr", {}, ...["#", "Fornecedor", "Data", "Valor", "Situação", "Detalhe"].map(t => el("th", { textContent: t })))),
    corpo));

  if (!pendentes.length) return;
  const status = el("div");
  const atendimentos = pendentes.map(r => r.id_atendimento).filter(Boolean);
  const corrigir = el("button", { type: "button", className: "secundario", textContent: "Corrigir pendentes",
    onclick: () => { registrarEscolha(atendimentos, "corrigir"); corrigirPendentes(pendentes); } });
  const encaminhar = el("button", { type: "button", className: "primario", textContent: "Encaminhar pendentes ao financeiro",
    onclick: async () => {
      const escolha = await abrirPopup(`${pendentes.length} de ${d.total} pedidos não puderam ser atendidos automaticamente.`,
                                       "Alguns comprovantes ficaram pendentes");
      if (escolha === "corrigir") { registrarEscolha(atendimentos, "corrigir"); return corrigirPendentes(pendentes); }
      if (escolha !== "enviar") { registrarEscolha(atendimentos, "cancelar"); return; }
      const { chamado } = await api("/api/escalar", {
        solicitante: select.value,
        texto: `Pedido em massa: ${pendentes.length} de ${d.total} itens pendentes.`,
        motivo: "Itens que o agente não conseguiu enviar sozinho.",
        itens: pendentes.map(r => ({ ...r.entrada, situacao: SITUACAO[r.acao], motivo: r.motivo_curto || r.justificativa })),
        atendimentos,
      });
      corrigir.disabled = encaminhar.disabled = true;
      status.replaceChildren(el("div", { className: "ok", textContent: `Chamado ${chamado} aberto com ${pendentes.length} itens.` }));
      atualizarSino();
    } });
  resultado.append(el("div", { className: "barra" }, corrigir, encaminhar), status);
}

function corrigirPendentes(pendentes) {
  preencherEditor(pendentes.map(r => r.entrada));
  resultado.textContent = "";
  resultado.append(el("div", { className: "aviso", textContent: "Os itens pendentes voltaram para a tabela. Ajuste e verifique de novo." }));
  linhas.querySelector("input")?.focus();
}

preencherEditor([]);
carregarMinhaLista();

// ------------------------------------------------------------------ Caixa de chamados
// Financeiro: fila de chamados abertos de todos. Demais: as próprias solicitações e as respostas.
async function atualizarSino() {
  if (!select.value) return;
  try {
    const d = await api(`/api/chamados?quem=${encodeURIComponent(select.value)}`);
    $("sino-rotulo").textContent = d.financeiro ? "Chamados" : "Minhas solicitações";
    $("contador").textContent = d.pendentes;
    $("contador").hidden = !d.pendentes;
    $("contador").title = d.financeiro ? "Chamados aguardando resposta" : "Respostas novas";
    return d;
  } catch { /* servidor fora do ar: tenta de novo no próximo ciclo */ }
}
setInterval(atualizarSino, 20000);   // consulta local e barata (sem IA), a cada 20 s

$("sino").onclick = async () => { if ($("caixa").hidden) await abrirCaixa(); else $("caixa").hidden = true; };
$("fechar-caixa").onclick = () => { $("caixa").hidden = true; };

async function abrirCaixa() {
  const d = await atualizarSino();
  if (!d) return;
  $("caixa-titulo").textContent = d.financeiro ? "Chamados para o financeiro" : "Minhas solicitações";
  const lista = $("lista-chamados");
  lista.textContent = "";
  if (!d.chamados.length) lista.append(el("div", { className: "vazio", textContent: "Nenhum chamado por aqui." }));
  d.chamados.forEach(c => lista.append(cartao(c, d.financeiro)));
  $("caixa").hidden = false;
  if (!d.financeiro && d.pendentes) {          // solicitante abriu a caixa: respostas novas viram lidas
    await api("/api/chamados/lidos", { quem: select.value });
    atualizarSino();
  }
}

function cartao(c, financeiro) {
  const div = el("div", { className: "chamado" },
    el("div", { className: "topo" },
      el("b", { textContent: c.numero }),
      el("span", { className: "badge " + c.status, textContent: c.status === "aberto" ? "Aguardando" : "Respondido" })),
    el("div", { className: "quando", textContent: dataBr(c.criado_em) + (financeiro ? ` · ${c.nome || c.solicitante} (${c.area || "sem área"})` : "") }),
    el("div", { textContent: c.texto }),
    c.motivo ? el("div", { className: "motivo", textContent: `Motivo: ${c.motivo}` }) : null);

  if (c.itens.length) {
    const corpo = el("tbody");
    c.itens.forEach(i => corpo.append(el("tr", {}, ...[i.fornecedor, i.data, i.valor, i.motivo].map(t => el("td", { textContent: t || "—" })))));
    div.append(el("table", {}, el("thead", {}, el("tr", {}, ...["Fornecedor", "Data", "Valor", "Motivo"].map(t => el("th", { textContent: t })))), corpo));
  }
  if (c.status === "respondido") {
    div.append(el("div", { className: "resposta", textContent: `${c.resposta}\n— ${c.respondido_por}, ${dataBr(c.respondido_em)}` }));
  } else if (financeiro) {
    const campo = el("textarea", { placeholder: "Escreva a resposta para o solicitante..." });
    const botao = el("button", { type: "button", className: "primario", textContent: "Responder",
      onclick: async () => {
        if (!campo.value.trim()) return campo.focus();
        botao.disabled = true;
        await api("/api/chamados/responder", { quem: select.value, id: c.id, resposta: campo.value.trim() });
        abrirCaixa();
      } });
    div.append(campo, el("div", { className: "barra" }, botao));
  }
  return div;
}
