# Registro do uso de IA

## Ferramentas

| Ferramenta | Uso |
| --- | --- |
| Claude Code (assistente de programação) | Exploração da base, desenho da arquitetura, código, testes e documentação |
| OpenAI GPT (`gpt-4o-mini`) | Dentro do agente: fallback opcional para extrair campos de textos fora do padrão |

## Principais prompts

Prompts resumidos e editados para clareza; a intenção de cada um foi mantida.

| # | Objetivo | Prompt | Resultado |
| --- | --- | --- | --- |
| 1 | Arquitetura | *"A partir do enunciado do case na pasta raiz deste projeto: enunciado.md, proponha a arquitetura mais simples possível para este agente: baixo custo, alta confiabilidade, apenas Python, uma página HTML para o chat, código limpo e comentado, pronta para versionar no Git. Há uma chave da API da OpenAI disponível."* | Pipeline extrair → buscar → decidir → responder, com as regras em código e o GPT como fallback opcional |
| 2 | Organização | *"Separe os dados de entrada e os resultados em pastas próprias, com nomes padronizados em português."* | Estrutura `dados/entrada` e `dados/saida` |
| 3 | Comunicação | *"Reescreva a recusa de comprovantes da folha de pagamento em tom profissional, informando apenas que o solicitante não tem permissão. Não mencione quais áreas têm acesso, pois isso já expõe informação interna."* | Mensagem: "Você não tem permissão para receber comprovantes da folha de pagamento. O acesso é restrito às áreas autorizadas." |
| 4 | Rastreabilidade | *"Registre em um histórico cada atendimento, indicando se a IA foi usada, por quê e para qual mensagem, com tokens consumidos e custo da chamada. Use o preço oficial vigente do modelo, calculado por milhão de tokens."* | Histórico com uso de IA, tokens e custo em US$ e R$ por atendimento |
| 5 | Rastreabilidade | *"Quando o pedido não pode ser atendido, o solicitante pode cancelar, corrigir ou abrir chamado. Registre essa escolha no histórico, para saber quais casos de fato chegaram ao financeiro."* | Coluna `escolha_solicitante`, atualizada pela tela |
| 6 | Custo | *"Uma saudação simples ('Oi') acionou o GPT e consumiu tokens. Garanta que a IA só seja chamada quando a mensagem contiver indícios de um pedido."* | Filtro de saudação antes do GPT |
| 7 | Escalabilidade | *"Substitua a planilha Excel do histórico por um formato leve e escalável (CSV ou Parquet), considerando cerca de 8 mil solicitações por mês."* | CSV mensal, apenas com inclusão de linhas; Parquet documentado como evolução |

## O que foi aceito e o que foi rejeitado

| Sugestão ou ideia | Decisão | Motivo |
| --- | --- | --- |
| Usar o GPT para decidir a ação de cada pedido | **Rejeitada** | Permissão é regra de negócio crítica: fica em código, testável e auditável |
| GPT para extrair campos de todos os 8.000 pedidos | **Rejeitada** | A extração por regras já acerta 100% no treino. O GPT ficou só como fallback |
| Similaridade de nomes só pela string inteira | **Rejeitada após teste** | Casou "Fênix Representações" com "Eixo Representações" (fornecedor inexistente). Passou a exigir 1ª palavra parecida |
| Limite de 0,75 para a 1ª palavra | **Rejeitado após revisão** | O PED-4010 ("Jangada Representações", inexistente) casou com "Vanguarda" (0,75) e o agente perguntou sobre um fornecedor de Finanças a alguém do Comercial. O limite subiu para 0,8: só esse pedido muda e o treino segue 200/200 |
| Descartar registros sem protocolo | **Rejeitada** | Faria o agente dizer "pagamento único" quando havia outro possível. Viraram órfãos que contam na ambiguidade e vão para humano |
| Descartar pagamento sem valor sempre que houver outro completo | **Rejeitada após revisão** | No PED-7251 ("de setembro") o agente descartava o pagamento de setembro sem valor e enviava o outro, embora o pedido nem citasse valor. Agora o incompleto só sai da disputa se falta o campo que o pedido informou. Muda 1 decisão (passa a perguntar) e 30 listas nos 7.800; treino segue 200/200 |
| Inferir data inválida pelo protocolo vizinho | **Aceita** | Os protocolos são sequenciais no tempo. Só infere quando o anterior e o seguinte têm a mesma data |
| Corrigir ano 2016/2027/2062 para 2026 | **Aceita** | Toda a base é de 2026; a correção é sinalizada no relatório |
| Flask, pandas e rapidfuzz | **Rejeitadas** | Biblioteca padrão resolve; menos dependências, menos risco na demonstração |
| Testes que encontraram o bug do CC sem prefixo (`FIN-06`) | **Aceita** | 463 registros passaram a ter CC em vez de cair no CC padrão |
| Mensagens de recusa citando quais áreas podem receber | **Rejeitada** | Revelaria informação interna; a resposta diz só que o acesso é restrito |
| Histórico com uso de IA, tokens, custo e escolha do solicitante | **Aceita** | Permite auditar quando a API foi chamada, quanto custou e se o caso virou chamado |
| Chamar o GPT para qualquer mensagem não reconhecida | **Rejeitada após teste** | Um "Oi" gastou tokens. Agora o GPT só é chamado se a mensagem tiver pistas de pedido |
| GPT só copiar o nome como foi escrito | **Rejeitada após teste** | "Pampaas colusoins ltda" voltava igual e não existia no cadastro. A instrução passou a pedir a grafia corrigida, sem trocar de empresa nem deduzir nome não escrito: virou "Pampa Soluções Ltda", confirmado no cadastro. "Empresa de limpeza" (sem nome) continua sem fornecedor, e "Jangada" (inexistente) não vira outra empresa |
| Histórico em Excel formatado (blocos por conversa, cores) | **Aceita e depois rejeitada** | Refazer a planilha a cada pedido não escala a ~8.000/mês. Ficou CSV mensal, só acrescentando linhas |
| `predicoes.csv` com os 8.000 pedidos | **Rejeitada** | O entregável pede os 7.800 sem gabarito; os 200 do treino ficam em `avaliacao_treino.csv` |

## Validação

Toda sugestão foi validada contra o gabarito de 200 pedidos (`dados/saida/avaliacao_treino.csv`) e pela
distribuição das ações nos 8.000 pedidos, além dos 61 testes automatizados.

**Revisão manual fora do gabarito.** 150 pedidos sorteados dos 7.800 (semente fixa, proporcional por ação:
75 `enviar`, 38 `pedir_informacao`, 37 `escalar`). Em cada um, revisei se a ação e a justificativa do agente
fazem sentido para o texto do pedido e a área do solicitante. Resultado: 150 de 150 coerentes. A lista está em
`dados/saida/conferencia_manual.csv` (só id, ação e conclusão; a planilha de trabalho, com textos e dados dos
pagamentos, fica fora do repositório porque reproduz a base).

## Rastreio do uso do GPT

Cada pedido do chat fica em `dados/saida/historico/historico_AAAA-MM.csv` (um CSV por mês), com a coluna `usou_ia`. Quando o GPT
é chamado, a linha diz o que ele leu, o que o cadastro confirmou, os tokens e o custo aproximado da chamada baseado no gpt4mini e o custo apresentado no site oficial do openai. Quando não
é chamado, diz por quê (por exemplo: "Regras reconheceram o fornecedor (Cometa Telecom ME).").
