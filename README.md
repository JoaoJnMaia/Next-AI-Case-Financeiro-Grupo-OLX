# Agente de Comprovantes de Pagamento — Case Next AI (Grupo OLX)

Agente que atende pedidos de comprovante em texto livre (CSV, Slack e e-mail) e decide, para cada um,
entre **enviar**, **pedir informação** ou **escalar para o financeiro**, seguindo as 6 regras da política.

| Indicador | Resultado |
| --- | --- |
| Acertos no treino (ação, protocolo e arquivo) | 200/200 |
| Listas de pagamentos possíveis em `pedir_informacao` iguais ao gabarito | 47/50 (3 protocolos não existem na base; ver [qualidade](docs/QUALIDADE_DADOS.md#impacto-no-treino)) |
| Tempo para processar 8.000 pedidos | ~13 s |
| Envios sem permissão | 0 |
| Custo de execução | R$ 0,00 (GPT opcional) |

## Como funciona

```
Pedido → 1. Extrair (regex + cadastro; GPT opcional se o fornecedor não for reconhecido)
       → 2. Buscar (147 mil pagamentos consolidados por protocolo)
       → 3. Decidir (6 regras da política, em código)
       → 4. Responder (até 5 linhas, conta mascarada)
```

As regras decidem; o GPT só auxilia na leitura de textos fora do padrão, e o resultado é sempre
validado no cadastro. A área do solicitante vem do cadastro, nunca do texto.

## Como rodar

Requisito: Python 3.10+.

**1. Clone o repositório**
```bash
git clone https://github.com/JoaoJnMaia/Next-AI-Case-Financeiro-Grupo-OLX.git
cd Next-AI-Case-Financeiro-Grupo-OLX
```

**2. Crie e ative o ambiente virtual**

Windows (PowerShell):
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

macOS / Linux:
```bash
python3 -m venv .venv
source .venv/bin/activate
```

> No Windows, use `python` no lugar de `python3` nos comandos seguintes.

**3. Instale as dependências**
```bash
pip install -r requirements.txt
```

**4. Adicione a base do case** (não versionada)

Descompacte `base_candidato.zip` e cole a pasta `base_candidato` inteira dentro de `dados/entrada/`,
sem renomear nem mover arquivos:
```
dados/entrada/base_candidato/
```

**5. Configure o GPT (opcional) - NÃO OBRIGATÓRIO**
```bash
cp .env.example .env             # preencha OPENAI_API_KEY
```

**6. Processe os pedidos**
```bash
python main.py                  # só regras
python main.py --llm            # regras + GPT como fallback
```
Atende os 8.000 pedidos, grava as predições dos 7.800 sem gabarito em `dados/saida/predicoes.csv` e
compara os 200 do treino com o gabarito.

**7. Rode os testes**
```bash
python -m unittest discover -s tests -t . -v
```

**8. Abra o chat de demonstração**
```bash
python app.py                   # http://localhost:8000 (outra porta: PORTA=8001)
```
Selecione o solicitante e faça pedidos em texto livre ou em massa (até 50). Quando o pedido não pode
ser atendido, a pessoa escolhe entre cancelar, corrigir ou abrir chamado. Usuários de Finanças veem e
respondem a fila de chamados. Não há login: o solicitante é escolhido numa lista, só para a demonstração.

## Saídas

| Arquivo (`dados/saida/`) | Origem | Conteúdo |
| --- | --- | --- |
| `predicoes.csv` | `main.py` | Os 7.800 pedidos sem gabarito: `id_pedido`, `acao`, `protocolo`, `arquivo`, `justificativa`, `resposta_rascunho` |
| `avaliacao_treino.csv` | `main.py` | Comparação dos 200 pedidos de treino com o gabarito |
| `conferencia_manual.csv` | revisão manual | 150 pedidos sorteados dos 7.800: ação e justificativa revisadas (150/150 coerentes) |
| `qualidade_dados.csv` | `main.py` | Defeitos encontrados na base e o tratamento aplicado |
| `chamados.db` | chat | Fila de chamados do financeiro (SQLite) |
| `historico/historico_AAAA-MM.csv` | chat | Histórico de atendimentos, um arquivo por mês |

## Estratégia do histórico

Cada atendimento do chat gera uma linha com a mensagem, a decisão, a escolha do solicitante (cancelou,
corrigiu ou abriu chamado), o uso de IA, os tokens e o custo.

- **CSV, não Excel:** com ~8.000 pedidos/mês, regenerar uma planilha formatada a cada registro fica
  progressivamente mais lento e esbarra no limite de ~1 milhão de linhas do Excel. O CSV é append-only:
  gravar custa o mesmo independentemente do volume.
- **Um arquivo por mês:** cada arquivo fica com poucos MB. A escolha do solicitante atualiza só o arquivo
  do mês do atendimento, identificado pelo próprio id (`AT-AAAAMMDD-XXXXXX`).
- **Evolução:** para retenção longa ou análise, converter os CSVs para Parquet (`pyarrow`) ou enviar
  para o data lake/banco da empresa.

## Estrutura

```
main.py                    processamento em lote e avaliação no treino
app.py                     servidor do chat (biblioteca padrão)
tratamento/leitura.py      leitura e limpeza de XML, TXT, Excel, pedidos e cadastro
agente/agente.py           extração, busca, regras e resposta
agente/llm.py              GPT opcional e custo por chamada
agente/historico.py        histórico mensal em CSV
agente/chamados.py         fila de chamados (SQLite)
agente/comprovante_pdf.py  PDF do comprovante com conta mascarada
agente/chat.html, chat.js  interface do chat
tests/                     testes automatizados
docs/                      arquitetura, qualidade de dados, uso de IA e custo
dados/entrada/             base do case, colada como base_candidato/ (fora do git)
dados/saida/               resultados
```

## Implementado

- Leitura de 175 arquivos (XML v1/v2, inclusive malformados; TXT em 3 layouts e 2 codificações; Excel
  com cabeçalhos variáveis) → 149.999 registros → 147.209 pagamentos únicos + 942 sem protocolo.
- Consolidação por protocolo (cópia e 2ª via) e padronização de 7 formatos de data.
- Extração determinística de fornecedor (inclusive abreviado ou com erro de digitação), valor exato ou
  aproximado, data, mês, "ontem" e protocolo.
- As 6 regras da política em código; saudações não acionam o GPT.
- Trava final independente antes de todo envio (permissão e conta mascarada) e testes de injeção no texto.
- Chat com pedido em massa, PDF, fila de chamados e histórico.

## Fora de escopo

- Integração com Slack, e-mail ou Drive (o agente decide e redige; não envia).
- Autenticação no chat.
- Recuperação de protocolo em registros sem ele (vão para revisão humana).

## Entregáveis

| Item | Onde |
| --- | --- |
| README | este arquivo |
| Organização de pastas | `dados/entrada`, `tratamento/`, `agente/`, `tests/`, `dados/saida` |
| Decisões de arquitetura | [docs/ARQUITETURA.md](docs/ARQUITETURA.md) |
| Testes automatizados | [tests/](tests/) (leitura e tratamento em `test_tratamento.py`) |
| Relatório de qualidade de dados | [docs/QUALIDADE_DADOS.md](docs/QUALIDADE_DADOS.md) + `dados/saida/qualidade_dados.csv` |
| Predições | [dados/saida/predicoes.csv](dados/saida/predicoes.csv) |
| Registro do uso de IA | [docs/USO_IA.md](docs/USO_IA.md) |
| Estimativa de custo | [docs/CUSTO.md](docs/CUSTO.md) |
