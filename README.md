# Tradução Pathfinder: Kingmaker — pipeline local PT-BR

Pipeline de tradução de *Pathfinder: Kingmaker* para português do Brasil
(34.744 strings de `enGB.json`) com **modelo local** via llama.cpp
(`llama-server` + Qwen4-35B-A3B), sem API paga.

Cada string do arquivo de entrada vira um **job** numa fila SQLite (estado
`pendente → traduzida → revisada`, ou `falhou` após as tentativas). O
processamento é em **lotes de 50**, com **checkpoint por string** (pode parar
e retomar de qualquer ponto). Um **revisor** recebe original + tradução e
passa ou corrige automaticamente, com **validação regex** da estrutura
(campos especiais `{}`, `{{mf|...}}`, `{{q|...}}`, tags HTML e `\n`).

## Requisitos

- Python 3.12+ (o runtime usa só a stdlib; `pytest` é necessário apenas para
  os testes).
- `llama-server` (llama.cpp) no PATH, ou um endpoint OpenAI-compatível já
  rodando (use `--endpoint`).
- Modelo `Qwen4-35B-A3B-UD-IQ3_XXS` (invocado pelo subcomando `serve`).

## Uso

```bash
# 1. Carregue a entrada na fila (idempotente por Key)
./main.py ingest --input enGB.json --db pipeline.sqlite3

# 2. Suba o llama-server local (ou use um endpoint já rodando)
./main.py serve --port 8080

# 3. Traduza a fila (lotes de 50, checkpoint por string)
./main.py translate --db pipeline.sqlite3 --endpoint http://localhost:8080
#    --dedup  traduz textos idênticos uma única vez e reaproveita

# 4. Revise (o revisor passa ou corrige; a validação regex rejeita o que
#    quebra a estrutura; esgotadas as tentativas, o job vira `falhou`)
./main.py review --db pipeline.sqlite3

# 5. Acompanhe o andamento e exporte o arquivo final
./main.py status --db pipeline.sqlite3
./main.py export --db pipeline.sqlite3 --output ptGB.json

# Ou deixe o orquestrador fazer tudo (traduz → revisa → confirma, em lotes
# de 50, até esvaziar a fila):
./main.py run --db pipeline.sqlite3
```

`translate`, `review` e `run` aceitam `--endpoint` (padrão
`http://localhost:8080`) e `--v`/`-v` (logs detalhados no stderr); `translate`
e `run` aceitam `--dedup`. Como o `llama-server` sobe com slot único
(`-np 1`), a execução é sequencial: não rode dois comandos contra o mesmo
servidor.

O `export` gera o `ptGB.json` no formato do original
(`{"$id": "1", "strings": [{"Key": ..., "Value": ...}]}`), na ordem das
chaves de `enGB.json`, com todas as strings **revisadas**; o relatório no
stdout lista as que falharam (`falhou`) e as que ainda não foram revisadas.

Qualquer etapa pode ser interrompida e retomada: cada job é commitado
individualmente, e rodar `translate`/`review` de novo continua exatamente de
onde parou. Strings que falham ficam em `falhou` com o erro gravado na coluna
`error`.

Logs de progresso vão para o stderr; o relatório de produto fica no stdout,
sem logs misturados.

## Desenvolvimento

```bash
python -m venv .venv
.venv/bin/pip install pytest
.venv/bin/python -m pytest
```

Os testes usam stubs OpenAI-compatíveis locais — nenhum deles depende de rede
externa nem de um LLM real.

- `main.py` — ponto de entrada (`./main.py <comando>`); delega para a CLI.
- `src/cli.py` — CLI (`ingest`, `serve`, `translate`, `review`, `run`,
  `status`, `export`).
- `src/queue.py` — fila SQLite (esquema, ingest, migrações).
- `src/llm.py` — cliente do endpoint `/v1/chat/completions` (urllib, retry).
- `src/translation.py` — tradução da fila em lotes.
- `src/review.py` — revisão das traduções.
- `src/validation.py` — validador regex da estrutura das traduções.

O pipeline antigo (ChatGPT/GPT-3.5) foi removido; os prompts adaptados vivem
em `src/translation.py` e `src/review.py`.