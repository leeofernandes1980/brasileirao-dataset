# Brasileirao Dataset

Dataset completo do Campeonato Brasileiro Série A de 2003 a 2026, com data lake em três camadas e dashboard interativo.

---

## Visão Geral

| Componente | Descrição |
|---|---|
| **CSVs raiz** | Arquivos brutos originais do dataset (2003–2023) |
| **`datalake/`** | Pipeline ETL em Python — bronze → silver → gold |
| **`dashboard/`** | Dashboard Next.js 16 com DuckDB-WASM no browser |

**Cobertura:** 2003–2026 · Série A · 9.500+ partidas  
**Fontes:** Dataset original de Adão Duque (2003–2023) + API pública do Sofascore (2024–2026)

---

## Estrutura do Repositório

```
Brasileirao_Dataset-master/
├── campeonato-brasileiro-full.csv          ← partidas (resultados, formações, técnicos)
├── campeonato-brasileiro-estatisticas-full.csv  ← estatísticas por clube por partida
├── campeonato-brasileiro-gols.csv          ← gols por atleta/minuto
├── campeonato-brasileiro-cartoes.csv       ← cartões por atleta/minuto
├── Legenda.txt                             ← dicionário de colunas dos CSVs
├── QUERYS.sql                              ← consultas SQL de exemplo
├── atualizar_rodada.bat                    ← script para atualizar rodada atual (Windows)
├── datalake/                               ← data lake e pipeline ETL
│   ├── bronze/                             ← dados brutos preservados
│   ├── silver/                             ← dados padronizados em Parquet
│   ├── gold/                               ← tabelas analíticas pré-computadas
│   ├── pipelines/                          ← scripts ETL
│   ├── catalog/schema.yaml                 ← dicionário de dados completo
│   ├── .env.example
│   └── requirements.txt
└── dashboard/                              ← dashboard Next.js
    ├── public/data/
    │   ├── json/                           ← 13 arquivos JSON (lidos via fetch)
    │   └── parquet/                        ← 8 arquivos Parquet (lidos via DuckDB-WASM)
    ├── src/
    │   ├── app/                            ← rotas Next.js (App Router)
    │   ├── components/
    │   └── lib/
    └── scripts/export_data.py              ← gera os arquivos de public/data/
```

---

## Dataset CSV (Dados Brutos)

Os quatro CSVs na raiz são o dataset original, prontos para uso direto em Python, SQL ou BI.

### `campeonato-brasileiro-full.csv` — Partidas

| Coluna | Descrição |
|---|---|
| `ID` | ID único da partida |
| `Rodada` | Rodada do campeonato |
| `Data` | Data da partida |
| `Horário` | Horário de início |
| `Dia` | Dia da semana |
| `Mandante` | Clube mandante |
| `Visitante` | Clube visitante |
| `formacao_mandante` | Formação tática do mandante |
| `formacao_visitante` | Formação tática do visitante |
| `tecnico_mandante` | Técnico do mandante |
| `tecnico_visitante` | Técnico do visitante |
| `Vencedor` | Clube vencedor (`-` = empate) |
| `Arena` | Estádio da partida |
| `Mandante Placar` | Gols do mandante |
| `Visitante Placar` | Gols do visitante |
| `Estado Mandante` | Estado do clube mandante |
| `Estado Visitante` | Estado do clube visitante |
| `Estado Vencedor` | Estado do clube vencedor (`-` = empate) |

### `campeonato-brasileiro-estatisticas-full.csv` — Estatísticas

| Coluna | Descrição |
|---|---|
| `partida_ID` | ID da partida |
| `Rodada` | Rodada |
| `Clube` | Nome do clube |
| `Chutes` | Total de finalizações |
| `Chutes a gol` | Finalizações no alvo |
| `Posse de bola` | Posse percentual |
| `Passes` | Total de passes |
| `precisao_passes` | Precisão de passe (%) |
| `Faltas` | Faltas cometidas |
| `cartao_amarelo` | Cartões amarelos |
| `cartao_vermelho` | Cartões vermelhos |
| `Impedimentos` | Impedimentos sofridos |
| `Escanteios` | Escanteios cobrados |

### `campeonato-brasileiro-gols.csv` — Gols

| Coluna | Descrição |
|---|---|
| `partida_ID` | ID da partida |
| `Rodada` | Rodada |
| `Clube` | Clube do marcador |
| `Atleta` | Nome do atleta |
| `Minuto` | Minuto do gol |

### `campeonato-brasileiro-cartoes.csv` — Cartões

| Coluna | Descrição |
|---|---|
| `partida_ID` | ID da partida |
| `Rodada` | Rodada |
| `Clube` | Clube do atleta |
| `Cartao` | Cor do cartão |
| `Atleta` | Nome do atleta |
| `num_camisa` | Número da camisa |
| `Posicao` | Posição em campo |
| `Minuto` | Minuto do cartão |

---

## Data Lake

### Arquitetura

```
bronze/   ← dados brutos preservados (CSVs, JSONs, cache da API)
silver/   ← dados padronizados em Parquet
gold/     ← tabelas analíticas pré-computadas (consumidas pelo dashboard)
```

### Tabelas Gold

| Arquivo | Conteúdo |
|---|---|
| `campeonato_historico.parquet` | Todas as partidas 2003–2026 |
| `artilharia_historica.parquet` | Gols por atleta/temporada |
| `classificacao_historica.parquet` | Classificação final de cada temporada |
| `desempenho_clubes.parquet` | Estatísticas agregadas por clube/temporada |
| `fair_play.parquet` | Ranking de cartões por temporada |
| `rebaixamento_acesso.parquet` | Histórico de rebaixamentos e acessos |

### Cobertura dos Dados

| Tabela | 2003–2011 | 2012–2023 | 2024–2026 |
|---|---|---|---|
| Partidas (resultados) | Completo | Completo | Via API |
| Estatísticas de jogo | Parcial | Completo | Via API |
| Gols / artilharia | Parcial | Completo | Via API |
| Cartões | Parcial | Completo | Via API |
| Escalações | — | — | Via API |
| Classificação | Calculada | Calculada | Via API |

### Instalação

```bash
cd datalake
pip install -r requirements.txt
```

### Executando o Pipeline

```bash
cd datalake/pipelines

# Apenas dados históricos 2003–2023 (sem API)
python run_all.py --skip-api
```

### Validando Silver e Gold

A validação é somente leitura: ela confere arquivos e schemas, chaves de
partidas, datas, temporadas, rodadas, placares, referências de gols/cartões e
nomes de clubes sem regravar os Parquets. O relatório diferencia erros
bloqueantes de avisos legados documentados.

```bash
python datalake/pipelines/validate_data.py \
  --report datalake/reports/validation-report.json
```

O comando retorna `1` quando encontra erros e `0` para sucesso ou apenas
avisos. Use `--strict-warnings` quando quiser tratar avisos como falha. Aliases
oficiais ficam em `datalake/config/club_aliases.json`; exceções esperadas e
justificadas ficam em `datalake/config/validation_rules.json`.

### Atualização de Rodada (temporada 2026 em andamento)

O fluxo atual usa a API pública do Sofascore pelo script
`ingest_sofascore.py`. A API pública dispensa chave no fluxo padrão e pode
retornar bloqueios HTTP 403 e 429.

```bash
cd datalake/pipelines

# Partidas + gols/cartões/estatísticas/escalações da temporada 2026
# (só busca o que ainda não foi salvo — rápido em execuções repetidas)
python ingest_sofascore.py --seasons 2026

# Só uma rodada específica
python ingest_sofascore.py --seasons 2026 --round 19

# Só o calendário e os placares
python ingest_sofascore.py --seasons 2026 --round 19 --fixtures-only

# Depois, reconstrua a camada Gold e exporte para o dashboard
python build_gold.py
cd ../../dashboard/scripts && python export_data.py
```

Uma rodada específica sem partidas ou uma falha HTTP que persista após a
tentativa de recuperação encerra o comando com código `1`. No Windows,
`atualizar_rodada.bat` executa a ingestão completa uma vez, reconstrói Gold,
exporta para o dashboard e tenta carregar o MySQL local.

#### Atualização automática (GitHub Actions)

O workflow [`.github/workflows/atualizar-rodada.yml`](.github/workflows/atualizar-rodada.yml) roda a cada 12 horas. O runner próprio Windows executa testes, busca as rodadas pendentes e valida Silver e Gold. Quando Silver muda, o workflow reconstrói Gold, valida o resultado, exporta para o dashboard e transfere apenas o patch de dados para um job de publicação hospedado pelo GitHub. Quando Silver permanece igual, a validação roda sobre as tabelas existentes.

O runner Windows requer Git Bash, Python 3.12 e GitHub Actions Runner 2.327.1 ou superior para executar as ações com Node.js 24. O upload do patch também depende de acesso ao serviço de artefatos do GitHub. [Requisitos do actions/checkout](https://github.com/actions/checkout/blob/v6.0.2/README.md#checkout-v5)

```bash
# Verifica todas as rodadas e atualiza o que houver de novo
gh workflow run "Atualizar Rodada Brasileirão" --ref main

# Atualiza só uma rodada específica
gh workflow run "Atualizar Rodada Brasileirão" --ref main -f rodada=19

# Acompanhar a execução mais recente até o fim
gh run watch $(gh run list --workflow="Atualizar Rodada Brasileirão" --limit 1 --json databaseId -q '.[0].databaseId') --exit-status
```

O fluxo padrão dispensa credenciais. O fallback opcional SportAPI, via
RapidAPI, depende de credencial e cobre apenas calendário e resultados.

#### Política de publicação dos dados

O job de publicação usa `contents: write` somente para enviar um commit de dados sobre o mesmo SHA de `main` usado na geração. O push segue as proteções configuradas na branch. O job de preparação recebe `contents: read`.

Se `main` avançar, prevalecem os artefatos já publicados nela. O patch da execução anterior perde a validade porque foi produzido a partir de outra Silver. Dispare uma **nova execução** em `main` para reaplicar a ingestão incremental e reconstruir Gold e exportações de forma consistente.

### CI de pull requests

O workflow [`ci.yml`](.github/workflows/ci.yml) roda no GitHub hospedado, com permissão de leitura. Ele exige testes Python e validação de Silver/Gold, além de lint, testes e build de produção do dashboard. Lacunas esperadas de temporadas em andamento e avisos legados documentados aparecem no relatório.

Na raiz do repositório, com Python 3.12, Git Bash no Windows e Node.js 24, rode os mesmos checks antes de abrir ou revisar um PR:

```bash
python -m pip install -r datalake/requirements.txt
python -m unittest discover -s datalake/tests -v
python datalake/pipelines/validate_data.py
npm --prefix dashboard ci
npm --prefix dashboard run lint -- --max-warnings=0
npm --prefix dashboard test
npm --prefix dashboard run build
```

### Pipeline legado via RapidAPI (opcional)

`run_all.py` reconstrói o histórico a partir de Bronze e pode incluir a
API-Football se uma chave estiver configurada. Para a alternativa incremental
legada, use `update_season.py` com a API-Football via RapidAPI. O comando
`run_all.py --skip-api` é uma reconstrução do histórico CSV, portanto use
uma cópia separada se quiser preservar uma Silver completa.

```bash
cp datalake/.env.example datalake/.env
# edite .env e preencha API_FOOTBALL_KEY

cd datalake/pipelines
python update_season.py --fixtures-only --rebuild-gold   # só resultados
python update_season.py --rebuild-gold                   # com stats, gols, cartões, escalações
```

### Consultas com DuckDB (Python)

```python
import duckdb

con = duckdb.connect()

# Top 10 artilheiros históricos
con.sql("""
    SELECT atleta, clube, SUM(total_gols) AS gols
    FROM 'datalake/gold/artilharia_historica.parquet'
    GROUP BY atleta, clube
    ORDER BY gols DESC
    LIMIT 10
""").df()

# Trajetória do Flamengo
con.sql("""
    SELECT temporada, pontos, vitorias, saldo_gols, aproveitamento_pct
    FROM 'datalake/gold/desempenho_clubes.parquet'
    WHERE clube = 'Flamengo'
    ORDER BY temporada
""").df()

# Histórico de rebaixamentos
con.sql("""
    SELECT temporada, clube, posicao, pontos
    FROM 'datalake/gold/rebaixamento_acesso.parquet'
    WHERE situacao = 'Rebaixado'
    ORDER BY temporada
""").df()
```

---

## Dashboard

Dashboard web com visualizações interativas do histórico do Brasileirão.

### Stack

| Tecnologia | Versão |
|---|---|
| Next.js | 16.2.7 |
| React | 19.2.4 |
| TypeScript | 5 |
| Tailwind CSS | 4 |
| Recharts | 3.8 |
| DuckDB-WASM | 1.33 |

### Rotas

| Rota | Descrição |
|---|---|
| `/` | KPIs gerais, campeões por ano, gols totais/temporada |
| `/temporadas` | Grid de todas as temporadas (2003–2026) |
| `/temporadas/[ano]` | Classificação final + artilharia de uma temporada |
| `/times` | Grid de todos os clubes |
| `/times/[clube]` | Histórico de desempenho do clube (gráfico + tabela) |
| `/confrontos` | Head-to-head entre dois clubes + probabilidades |
| `/consultas` | Editor SQL com DuckDB-WASM executando queries nos Parquets |

### Rodando Localmente

```bash
cd dashboard
npm install
npm run dev
```

Acesse [http://localhost:3000](http://localhost:3000).

### Atualizando os Dados do Dashboard

Após rodar o pipeline ETL, regenere os arquivos de `public/data/`:

```bash
cd dashboard
python scripts/export_data.py
```

### Deploy (Vercel)

```bash
cd dashboard
npm run build
```

O deploy é feito pela Vercel apontando para a pasta `dashboard/`. Os arquivos em `public/data/` (~21 MB) são servidos estaticamente — dentro do limite de 100 MB da Vercel.

---

## Fontes

- **2003–2023:** Dataset original de Adão Duque
- **2024–2026:** [Sofascore](https://www.sofascore.com) (API pública, gratuita) — torneio `325`. Alternativa via [API-Football](https://www.api-football.com)/RapidAPI (Liga ID: `71`) também disponível.

---

## Catálogo Completo

Consulte [`datalake/catalog/schema.yaml`](datalake/catalog/schema.yaml) para definição completa de todos os campos das tabelas silver e gold.
