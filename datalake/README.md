# Brasileirao Data Lake

Data lake do Campeonato Brasileiro Série A — 2003 a 2026.

## Estrutura

```
datalake/
├── bronze/               ← dados brutos preservados (CSVs, JSONs, cache da API)
│   ├── csv/
│   ├── json/
│   └── api_cache/
├── silver/               ← dados padronizados em Parquet
│   ├── partidas.parquet
│   ├── estatisticas.parquet
│   ├── gols.parquet
│   ├── cartoes.parquet
│   ├── escalacoes.parquet      (2024+)
│   └── classificacao.parquet  (2024+)
├── gold/                 ← tabelas analíticas pré-computadas
│   ├── campeonato_historico.parquet
│   ├── artilharia_historica.parquet
│   ├── desempenho_clubes.parquet
│   ├── fair_play.parquet
│   ├── classificacao_historica.parquet
│   └── rebaixamento_acesso.parquet
├── pipelines/            ← scripts ETL
├── catalog/
│   └── schema.yaml       ← dicionário de dados completo
├── .env.example
└── requirements.txt
```

## Instalação

```bash
pip install -r requirements.txt
```

## Atualização incremental via Sofascore

`ingest_sofascore.py` é o fluxo em produção para partidas, gols, cartões,
estatísticas e escalações. Ele usa a API pública do Sofascore e é chamado
pelo `atualizar_rodada.bat` e pela GitHub Action.

```bash
python pipelines/ingest_sofascore.py --seasons 2026 --round 19
python pipelines/ingest_sofascore.py --seasons 2026 --round 19 --fixtures-only
```

O cache de rodadas é reaproveitado quando todos os jogos estão finalizados.
O arquivo `silver/estatisticas.parquet` indica quais partidas já tiveram
os detalhes coletados. Durante a atualização completa, o calendário da
temporada é gravado após a coleta dos detalhes solicitados.

Um HTTP 403 ou 429 aparece no log e dispara uma nova tentativa. Se o bloqueio
persistir, a ingestão retorna código `1`. O fallback opcional SportAPI
precisa estar habilitado por `SOFASCORE_RAPIDAPI_FALLBACK=1` e ter a
credencial configurada. Ele também cobre falhas de conexão com a API pública,
somente para calendário e placares, e a
recuperação bem-sucedida aparece como aviso. Um HTTP 404 inicial em um
endpoint de detalhes é tratado como ausência de dados.

### Resumo da atualização

Em uma atualização local, acrescente `--report` para guardar as métricas
da ingestão em JSON:

```bash
python pipelines/ingest_sofascore.py --seasons 2026 --round 19 --report reports/ingestao.json
```

O relatório separa linhas recebidas, novas, alteradas, iguais e removidas
por tabela. A contagem usa as chaves de cada tabela. Uma reexecução com o
mesmo conteúdo preserva o Parquet existente. O relatório também registra
as partidas processadas, o reaproveitamento de detalhes, bloqueios 403/429
e a duração. Recuperações após bloqueio e detalhes opcionais ausentes
aparecem como avisos.

No GitHub Actions, o resumo da execução reúne as contagens da ingestão,
as inconsistências da validação e os tempos de Gold, exportação e
atualização. Os logs de cada etapa mostram os detalhes das falhas.

## Uso

### Testes locais

Na raiz do repositório, com as dependências de `datalake/requirements.txt`
instaladas, execute:

```bash
python -m unittest discover -s datalake/tests -v
```

A suíte usa arquivos fictícios temporários para validar as transformações,
as regras de classificação e a exportação do dashboard. Os testes de
ingestão simulam as respostas HTTP.

### Validação de dados

Execute a validação antes de reconstruir/publicar artefatos:

```bash
python pipelines/validate_data.py --report reports/validation-report.json
```

O validador não altera Silver, Gold ou os dados de origem. Ele retorna código
`1` para erros bloqueantes e `0` quando há somente avisos conhecidos. Os avisos
continuam detalhados no JSON. Para fazer qualquer aviso falhar, acrescente
`--strict-warnings`.

- `config/club_aliases.json`: nomes canônicos e aliases exatos, versionados;
- `config/validation_rules.json`: somente exceções legadas esperadas, com a
  razão de cada uma;
- nomes desconhecidos não recebem correção aproximada nem silenciosa.

### Reconstrução histórica

```bash
cd pipelines

# Sem API (apenas dados históricos 2003-2023)
python run_all.py --skip-api
```

Esse comando recria Silver a partir dos CSVs Bronze. Execute em uma cópia
separada para preservar partidas recentes e o backfill já incorporado.

### Pipeline legado via RapidAPI (opcional)

`run_all.py`/`update_season.py` também podem usar a [API-Football via RapidAPI](https://rapidapi.com/api-sports/api/api-football) (100 req/dia no plano gratuito) em vez do Sofascore — não é o fluxo usado pelo `.bat` nem pela Action, mas segue disponível:

```bash
cp .env.example .env
# edite .env e adicione sua API_FOOTBALL_KEY

cd pipelines
python run_all.py --fixtures-only        # cota gratuita
python run_all.py                        # plano pago — stats, gols, cartões, escalações
python update_season.py --fixtures-only --rebuild-gold
python update_season.py --rebuild-gold
```

### Carga no MySQL local (opcional)

`pipelines/load_mysql.py` copia as camadas Silver e Gold para um MySQL local. Ele lê `MYSQL_HOST`, `MYSQL_PORT`, `MYSQL_USER`, `MYSQL_PASSWORD` e `MYSQL_DATABASE` do `datalake/.env` (modelo em `.env.example`).

Use um usuário dedicado, com permissão só no banco `brasileirao_datalake`, em vez do `root`:

1. Edite `sql/criar_usuario_pipeline.sql` e troque o placeholder pela senha escolhida (uma senha forte, 20+ caracteres; qualquer caractere vale; não commite o arquivo assim).
2. Rode-o como `root` uma vez: `mysql -u root -p < sql/criar_usuario_pipeline.sql`.
3. Em `datalake/.env`, preencha `MYSQL_USER=brasileirao_pipeline` e `MYSQL_PASSWORD` com a senha escolhida.
4. `python pipelines/load_mysql.py`.

Nunca coloque senhas em arquivos versionados (README, notas, scripts): o hook de pre-commit (veja abaixo) bloqueia esse tipo de commit.

### Segredos e hook de pre-commit

O repositório é público. O `.githooks/pre-commit` roda o [gitleaks](https://github.com/gitleaks/gitleaks) nos arquivos em stage, com a configuração `.gitleaks.toml` (regras padrão + senhas em texto). Em cada clone, uma vez:

```bash
winget install --id Gitleaks.Gitleaks   # Windows (ou: scoop install gitleaks)
git config core.hooksPath .githooks
```

### Consultas com DuckDB

```python
import duckdb

con = duckdb.connect()

# Artilharia histórica
con.sql("""
    SELECT atleta, clube, SUM(total_gols) AS gols
    FROM 'gold/artilharia_historica.parquet'
    GROUP BY atleta, clube
    ORDER BY gols DESC
    LIMIT 10
""").df()

# Desempenho do Flamengo em todas as temporadas
con.sql("""
    SELECT temporada, pontos, vitorias, saldo_gols, aproveitamento_pct
    FROM 'gold/desempenho_clubes.parquet'
    WHERE clube = 'Flamengo'
    ORDER BY temporada
""").df()

# Todas as partidas de 2026
con.sql("""
    SELECT rodada, data, mandante, visitante, gols_mandante, gols_visitante
    FROM 'silver/partidas.parquet'
    WHERE temporada = 2026
    ORDER BY rodada, data
""").df()

# Histórico de rebaixamentos
con.sql("""
    SELECT temporada, clube, posicao, pontos
    FROM 'gold/rebaixamento_acesso.parquet'
    WHERE situacao = 'Rebaixado'
    ORDER BY temporada
""").df()
```

## Cobertura dos dados

| Tabela | 2003-2011 | 2012-2023 | 2024-2026 |
|--------|-----------|-----------|-----------|
| Partidas (resultados) | Completo | Completo | Via API |
| Estatísticas de jogo | Parcial | Completo | Via API |
| Gols (artilharia) | Parcial | Completo | Via API |
| Cartões | Parcial | Completo | Via API |
| Escalações / elencos | Não disponível | Não disponível | Via API |
| Classificação | Calculada | Calculada | Via API |

## Fontes

- **2003–2023:** Dataset original de Adão Duque (adaoduquesn@gmail.com)
- **2024–2026:** [Sofascore](https://www.sofascore.com) (API pública, gratuita) — torneio `325`. Alternativa via [API-Football](https://www.api-football.com)/RapidAPI (Liga ID: `71`) também disponível.

## Catálogo completo

Consulte [catalog/schema.yaml](catalog/schema.yaml) para definição de todos os campos.
