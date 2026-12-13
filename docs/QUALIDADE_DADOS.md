# Relatório de qualidade de dados

Números gerados por `python main.py` (arquivo `dados/saida/qualidade_dados.csv`).
Base: 175 arquivos → 149.999 registros lidos (5 linhas em branco descartadas) → 147.209 pagamentos únicos + 942 registros sem protocolo.

## Defeitos de formato (leitura)

| Origem | Defeito | Qtde | Tratamento |
| --- | --- | ---: | --- |
| XML | Arquivo malformado (`&` sem escape, tag sem fechar, arquivo truncado) | 10 arquivos | Leitura registro a registro com regex: um erro não derruba o arquivo inteiro |
| XML | Dois layouts (v1 `<pagamento>`, v2 `<Registro>`) no mesmo arquivo | — | Leitor único reconhece os dois |
| TXT | Arquivo em CP1252/Latin-1 | 8 arquivos | Tenta UTF-8 e cai para CP1252 |
| TXT | Separador `\|` duplicado (campo vazio após a data) | 68 | Campo vazio removido |
| TXT | Separador faltando (`R$ 4.101,12Cobalto...`) | 93 | Campos recuperados pelo padrão de cada um (protocolo, CNPJ, CC, data, valor) |
| TXT | Linha de largura fixa truncada | 68 | Lido o que existe; sem protocolo, vira registro órfão |
| TXT | Linhas de TOTAL, em branco e cabeçalho repetido | 107 | Descartadas |
| Excel | Cabeçalho com nomes, ordem e linha diferentes; títulos antes dele | 25 arquivos | Cabeçalho detectado por sinônimos, linha a linha (vários por aba) |
| Excel | Abas auxiliares (`aux`) | 9 | Ignoradas |
| Excel | Linhas de TOTAL | 32 | Descartadas |
| Geral | Nomes de arquivo em Unicode NFD (macOS: "cópia") | — | Normalizados para NFC |

## Defeitos de conteúdo (campos)

| Campo | Defeito | Qtde | Tratamento |
| --- | --- | ---: | --- |
| Data | 7 formatos (`2026-01-07`, `07/01/26`, `07-jan-2026`, `20260107`, serial do Excel...) | 15.230 seriais | Todos convertidos |
| Data | Ano digitado errado (2016, 2027, 2062) | 470 | Corrigido para 2026 (toda a base é de 2026) e sinalizado |
| Data | Formato americano (`11/13/2026`) | 38 | Dia e mês invertidos quando o mês > 12 |
| Data | Data inexistente (`31/02`, mês 13, `99999999`) | 510 | Descartada; depois **inferida** pelo protocolo vizinho (1.680 pagamentos com data recuperada, contando os campos vazios) |
| Valor | `R$ 1.234,56`, `1234.56`, `1.234`, centavos no TXT fixo | — | Normalizados para número |
| Linha | Em branco (só espaços) em TXT de largura fixa, que virava um registro sem nenhum campo | 5 | Descartada e contada |
| Valor | Ausente | 1.201 registros | Não elimina o candidato na busca ("desconhecido" ≠ "diferente"), mas perde para um registro completo |
| Centro de custo | Sem prefixo (`FIN-06`) | 463 | Corrigido para `CC-FIN-06` |
| Centro de custo | Ausente | 1.540 pagamentos | **Regra 2:** usado o CC padrão do fornecedor |
| Forma | Mais de 10 grafias (`Transf. TED`, `boleto bancário`, `Pix`...) | — | Normalizada para PIX/TED/BOL |
| Favorecido | Nome diferente do cadastro (maiúsculas sem acento, erro de digitação, `TecnologiaLtda`) | 2.778 pagamentos | Identificação pelo **CNPJ**; sem CNPJ, pelo nome com similaridade ≥ 0,9 |
| CNPJ | Ausente | 1.722 registros | Fornecedor identificado pelo nome |
| Protocolo | Sem hífen (`PAG2026035421`) | — | Normalizado |
| Protocolo | Ausente ou truncado | 944 registros | 2 eram cópias (descartadas). **942 viram órfãos:** contam como "pagamento possível", mas **nunca são enviados**; vão para humano |

## Duplicidades

| Situação | Qtde | Tratamento |
| --- | ---: | --- |
| Mesmo protocolo em mais de um registro (cópia ou 2ª via) | 1.845 | Consolidado em 1 pagamento (regra 3) |
| Pagamento com 2ª via | 500 | Vale a 2ª via (arquivo e dados dela) |
| Cópias com valores conflitantes | 5 | Prevalece a via mais recente e o registro com menos defeitos |
| Campo faltando numa cópia e presente em outra | — | Completado pelo valor mais frequente entre as cópias |

## Resumo: tratado, sinalizado ou descartado

| Destino | O que entra |
| --- | --- |
| **Descartado** | Linhas em branco (5), linhas de TOTAL e cabeçalhos repetidos (139), abas auxiliares (9), datas inexistentes (510, depois inferidas quando possível) e 2 cópias sem protocolo |
| **Sinalizado** | Ano corrigido para 2026 (470), registros sem protocolo (942: nunca enviados automaticamente, vão para humano), valores conflitantes entre cópias (5) |
| **Tratado** | Todo o resto: formatos de data e valor, encoding, separadores, CC sem prefixo, CC ausente (CC padrão), favorecido por CNPJ e duplicidades consolidadas |

## Checagens que passaram (sem defeito)

- A área no CSV, o nome no Slack e a assinatura do e-mail batem 100% com o cadastro de solicitantes. Mesmo
  assim, o agente usa **só o cadastro** para decidir permissão.
- Todos os 8.000 pedidos têm solicitante cadastrado e id único.

## Impacto no treino

**Data recuperada pelo protocolo.** Os protocolos são sequenciais no tempo. Quando a data de um registro é
inválida ou está vazia, e o protocolo anterior e o seguinte têm a mesma data, o registro recebe essa data
(1.680 pagamentos). Sem essa recuperação, 111 das 8.000 decisões mudariam: um pagamento do mês ficaria de fora
e o agente acharia que existe só um, quando há dois ou mais. No treino, é o que fecha o **PED-6136**, cuja lista
de pagamentos possíveis inclui um registro com a data vazia no Excel. A data deduzida só amplia a lista de
pagamentos possíveis: um comprovante nunca é enviado com base nela (escala para o financeiro confirmar).

**Listas de pagamentos possíveis (`pedir_informacao`).** Nesses pedidos o gabarito traz a lista dos pagamentos
que o solicitante pode estar pedindo. Das 50 listas do treino, 47 são iguais às do agente. Nas 3 restantes a
decisão (perguntar) está certa, mas falta um protocolo, que não existe como registro em nenhum dos 175 arquivos:
aparece apenas, por coincidência, dentro do código de barras de outro pagamento. É limite dos dados, não da regra.

| Pedido | Protocolo ausente da base | Onde os dígitos aparecem |
| --- | --- | --- |
| PED-0622 | PAG-2026-070713 | código de barras em `export_banco_091.xml` |
| PED-4179 | PAG-2026-130957 | códigos de barras em `saida_banco_29.txt` e `lote_202604_35.xml` |
| PED-6330 | PAG-2026-134454 | código de barras em `pagamentos_mar_29.xml` |

`python main.py` mostra essa conferência na saída e grava a coluna `lista_igual_gabarito` em
`dados/saida/avaliacao_treino.csv`.
