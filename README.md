# Tradução Pathfinder: Kingmaker — pipeline local PT-BR

Pipeline de tradução em português do Brasil para *Pathfinder: Kingmaker*
(34.744 strings de `enGB.json`) usando um **modelo local** via llama.cpp
(`llama-server` + Qwen4-35B-A3B), sem depender de API paga.

Arquitetura: cada string do arquivo de entrada vira um **job** na fila SQLite
(com estado `pendente → traduzida → revisada`, ou `falhou` após retries). O
processamento é em batches de 50, com **checkpoint por string** (pode parar e
retomar de qualquer ponto) e um **revisor** que recebe original + tradução e
passa ou corrige automaticamente, com **validação regex** da estrutura
(campos especiais `{}`, `{{mf|...}}`, `{{q|...}}`, tags HTML e `\n`).

## Requisitos

- Python 3.12+ (sem dependências externas — apenas a stdlib).
- `llama-server` (llama.cpp) no PATH, ou um endpoint OpenAI-compatível já
  rodando em outro lugar (use `--endpoint`).
- Modelo `Qwen4-35B-A3B-UD-IQ3_XXS` (usado pelo subcomando `serve`).

## Uso

```bash
# 1. Carrega o arquivo de entrada na fila (idempotente por Key)
.venv/bin/python main.py ingest --input enGB.json --db pipeline.sqlite3

# 2. Sobe o llama-server local com o modelo e as flags acordadas
.venv/bin/python main.py serve --port 8080
#    (ou use um servidor já rodando passando --endpoint em translate/review)

# 3. Traduz a fila (batch de 50, checkpoint por string)
.venv/bin/python main.py translate --db pipeline.sqlite3
#    --endpoint http://localhost:8080  (padrão)
#    --dedup  traduz textos idênticos uma única vez e reaproveita

# 4. Revisa as traduções (o revisor passa ou corrige; validação regex
#    rejeita o que quebra a estrutura; esgotados os retries, o job vira
#    `falhou` com o motivo, sem bloquear o lote)
.venv/bin/python main.py review --db pipeline.sqlite3

# 5. Acompanhe o andamento e exporte o arquivo final
.venv/bin/python main.py status --db pipeline.sqlite3
.venv/bin/python main.py export --db pipeline.sqlite3 --output ptGB.json

# Ou simplesmente deixe o orquestrador fazer tudo (traduz → revisa →
# confirma em batches de 50 até esvaziar a fila):
.venv/bin/python main.py run --db pipeline.sqlite3
```

O `export` gera o `ptGB.json` no formato do original
(`{"$id": "1", "strings": [{"Key": ..., "Value": ...}]}`, na ordem das
chaves de `enGB.json`) com todas as strings revisadas, e lista no relatório
as strings que falharam (estado `falhou`) e as demais que ainda não foram
revisadas.

Qualquer etapa pode ser interrompida e retomada: cada job é commitado
individualmente, e rodar `translate`/`review` de novo continua exatamente de
onde parou. Strings que falham após os retries ficam em `falhou` com o erro
gravado na coluna `error`, e o relatório final lista o que passou, o que foi
corrigido e o que falhou.

`translate`, `review` e `run` aceitam `--v` (ou `-v`) para mostrar logs
detalhados (DEBUG) no stderr; o relatório de produto continua no stdout, sem
logs misturados.

## Desenvolvimento

Gate de qualidade (todos os testes, na raiz do repositório):

```bash
.venv/bin/python -m pytest
```

Os testes usam stubs OpenAI-compatíveis locais (nenhum teste depende de rede
externa nem de um LLM real).

- `src/queue.py` — fila SQLite (esquema, ingest, migrações).
- `src/llm.py` — cliente do endpoint `/v1/chat/completions` (urllib, retries).
- `src/translation.py` — tradução da fila em batches.
- `src/review.py` — revisão das traduções.
- `src/validation.py` — validador regex da estrutura das traduções.
- `main.py` — ponto de entrada (`python main.py <comando>`); delega para a
  CLI.
- `src/cli.py` — CLI (`ingest`, `serve`, `translate`, `review`, `run`,
  `status`, `export`).

Histórico do antigo pipeline (ChatGPT/GPT-3.5) removido no ticket 06; os
prompts adaptados ficam embutidos em `src/translation.py` e `src/review.py`.
