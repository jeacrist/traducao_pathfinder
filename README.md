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
.venv/bin/python -m src.cli ingest --input enGB.json --db pipeline.sqlite3

# 2. Sobe o llama-server local com o modelo e as flags acordadas
.venv/bin/python -m src.cli serve --port 8080
#    (ou use um servidor já rodando passando --endpoint em translate/review)

# 3. Traduz a fila (batch de 50, checkpoint por string)
.venv/bin/python -m src.cli translate --db pipeline.sqlite3
#    --endpoint http://localhost:8080  (padrão)
#    --dedup  traduz textos idênticos uma única vez e reaproveita

# 4. Revisa as traduções (o revisor passa ou corrige; validação regex
#    rejeita o que quebra a estrutura; esgotados os retries, o job vira
#    `falhou` com o motivo, sem bloquear o lote)
.venv/bin/python -m src.cli review --db pipeline.sqlite3
```

Em seguida, `status` (contagem por estado) e `export` (gera o `ptGB.json`
final no formato de entrada) estão planejados para o próximo ticket da fila
(`.scratch/traducao-local-qwen4/issues/05-orquestrador-export.md`); até lá,
retornam `Comando '<x>' ainda não implementado.` com código de saída 2.

Qualquer etapa pode ser interrompida e retomada: cada job é commitado
individualmente, e rodar `translate`/`review` de novo continua exatamente de
onde parou. Strings que falham após os retries ficam em `falhou` com o erro
gravado na coluna `error`, e o relatório final lista o que passou, o que foi
corrigido e o que falhou.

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
- `src/cli.py` — CLI (`ingest`, `serve`, `translate`, `review`, ...).

Histórico do antigo pipeline (ChatGPT/GPT-3.5) removido no ticket 06; os
prompts adaptados ficam embutidos em `src/translation.py` e `src/review.py`.
