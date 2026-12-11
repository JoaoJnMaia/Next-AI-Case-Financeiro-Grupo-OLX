# Estimativa de custo

## Gasto no exercício

| Item | Custo |
| --- | --- |
| Geração das predições (`python main.py`, só regras) | **R$ 0,00** |
| API OpenAI no desenvolvimento | R$ 0,00 a poucos centavos (testes manuais do fallback no chat) |
| Assistente de programação | Assinatura já existente (sem custo extra por uso) |

Cada chamada do chat ao GPT custa cerca de US$ 0,00006 (ver abaixo). O total exato do desenvolvimento está no
painel de uso da OpenAI.

## Custo medido em cada chamada

O chat grava cada pedido em `dados/saida/historico/historico_AAAA-MM.csv` (um CSV por mês, abre no Excel): mensagem, decisão,
se o GPT foi usado e por quê, tokens de entrada e saída informados pela OpenAI e o custo em US$ e R$.
Conta: `tokens / 1.000.000 × preço do milhão`. Exemplo real: 195 tokens de entrada e 52 de saída custaram
US$ 0,00006 (cerca de R$ 0,0003). Preço do `gpt-4o-mini` conferido na
[tabela oficial](https://developers.openai.com/api/docs/pricing) em 11/12/2026: US$ 0,15 (entrada) e
US$ 0,60 (saída) por 1 milhão de tokens. A tabela de preços fica em `agente/llm.py` e a cotação em `USD_BRL`.

## Projeção em produção

Premissas: `gpt-4o-mini` a US$ 0,15 por 1M tokens de entrada e US$ 0,60 por 1M de saída (confirmar a tabela
vigente); ~350 tokens de entrada e ~60 de saída por chamada; US$ 1 = R$ 5,50.
Custo por chamada ≈ US$ 0,00009 ≈ **R$ 0,0005**.

| Cenário | Chamadas ao GPT por 8.000 pedidos | Custo |
| --- | ---: | ---: |
| Atual: regras + GPT só quando o fornecedor não é reconhecido (~4%) | ~300 | **≈ R$ 0,15** |
| GPT extraindo todos os pedidos | 8.000 | ≈ R$ 4,00 |
| GPT também redigindo todas as respostas | 16.000 | ≈ R$ 9,00 |

Infraestrutura: um processo Python com ~300 MB de RAM, que cabe na menor instância de qualquer nuvem ou num
servidor interno.

## Otimizações

- **Regras primeiro, LLM por exceção.** É a maior economia e também deixa o agente mais confiável.
- Cache por texto normalizado: pedidos repetidos não chamam a API de novo.
- Batch API da OpenAI (~50% mais barata) para processamento noturno em lote.
- Índice incremental: ler só os arquivos de comprovante novos em vez de recarregar os 175.
- Monitorar a taxa de fallback: se ela subir, surgiu um padrão de texto novo, e vale criar uma regra para ele.
