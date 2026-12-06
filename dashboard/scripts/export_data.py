"""
Exporta tabelas do datalake para public/data/ do dashboard.

Execute sempre que atualizar os dados do datalake:
    python scripts/export_data.py
"""
import os
from pathlib import Path
import shutil
import sys
from time import perf_counter

import duckdb

ROOT      = Path(__file__).parent.parent.parent / "datalake"
SILVER    = ROOT / "silver"
GOLD      = ROOT / "gold"
OUT_JSON  = Path(__file__).parent.parent / "public" / "data" / "json"
OUT_PARQ  = Path(__file__).parent.parent / "public" / "data" / "parquet"

def parquet(name: str, layer="gold") -> str:
    base = GOLD if layer == "gold" else SILVER
    return (base / f"{name}.parquet").as_posix()

def export_json(con: duckdb.DuckDBPyConnection, name: str, sql: str) -> None:
    df = con.execute(sql).df()
    out = OUT_JSON / f"{name}.json"
    df.to_json(out, orient="records", force_ascii=False, date_format="iso")
    print(f"  ✓ {name}.json  ({len(df)} linhas)")

def copy_parquet(name: str, layer="gold") -> None:
    src = GOLD / f"{name}.parquet" if layer == "gold" else SILVER / f"{name}.parquet"
    dst = OUT_PARQ / f"{name}.parquet"
    shutil.copy2(src, dst)
    size = dst.stat().st_size // 1024
    print(f"  ✓ {name}.parquet  ({size} KB)")


def export_all(con: duckdb.DuckDBPyConnection) -> None:
    print("=== Exportando dados para o dashboard ===\n")

    # ── JSON pré-computados (carregamento rápido nas páginas) ─────────────────────

    print("→ Classificações históricas")
    export_json(con, "classificacao", f"""
        SELECT * FROM read_parquet('{parquet("classificacao_historica")}')
        ORDER BY temporada DESC, pontos DESC
    """)

    print("→ Campeões")
    export_json(con, "campeoes", f"""
        WITH ranked AS (
            SELECT temporada, clube, pontos,
                   posicao AS pos
            FROM read_parquet('{parquet("classificacao_historica")}')
        )
        SELECT temporada, clube, pontos FROM ranked
        WHERE pos = 1
          -- temporada em andamento não tem campeão
          AND temporada NOT IN (
              SELECT temporada FROM read_parquet('{parquet("rebaixamento_acesso")}')
              WHERE situacao = 'Em andamento'
          )
        ORDER BY temporada DESC
    """)

    print("→ Partidas (sem escalações, leve)")
    export_json(con, "partidas_resumo", f"""
        SELECT partida_id, temporada, rodada,
               CAST(data AS VARCHAR) AS data,
               mandante, gols_mandante, gols_visitante, visitante,
               arena, fonte
        FROM read_parquet('{parquet("campeonato_historico")}')
        ORDER BY temporada DESC, rodada, data
    """)

    print("→ Artilharia histórica")
    export_json(con, "artilharia", f"""
        SELECT temporada, atleta, clube, total_gols AS gols, penaltis, gols_contra
        FROM read_parquet('{parquet("artilharia_historica")}')
        ORDER BY temporada DESC, total_gols DESC
    """)

    print("→ Fair play")
    export_json(con, "fair_play", f"""
        SELECT * FROM read_parquet('{parquet("fair_play")}')
        ORDER BY temporada DESC, pontos_fair_play DESC
    """)

    print("→ Desempenho de clubes")
    export_json(con, "desempenho_clubes", f"""
        SELECT * FROM read_parquet('{parquet("desempenho_clubes")}')
        ORDER BY temporada DESC
    """)

    print("→ Rebaixamento/acesso")
    export_json(con, "rebaixamento_acesso", f"""
        SELECT * FROM read_parquet('{parquet("rebaixamento_acesso")}')
        ORDER BY temporada DESC, posicao
    """)

    print("→ Gols (silver)")
    export_json(con, "gols", f"""
        SELECT * FROM read_parquet('{parquet("gols", "silver")}')
        ORDER BY temporada DESC, partida_id, minuto
    """)

    print("→ Cartões (silver)")
    export_json(con, "cartoes", f"""
        SELECT * FROM read_parquet('{parquet("cartoes", "silver")}')
        ORDER BY temporada DESC, partida_id, minuto
    """)

    print("→ Estatísticas (silver)")
    export_json(con, "estatisticas", f"""
        SELECT * FROM read_parquet('{parquet("estatisticas", "silver")}')
        ORDER BY temporada DESC, partida_id
    """)

    print("→ Lista de clubes (todos)")
    export_json(con, "clubes", f"""
        SELECT DISTINCT mandante AS clube
        FROM read_parquet('{parquet("campeonato_historico")}')
        ORDER BY mandante
    """)

    print("→ Temporadas disponíveis")
    export_json(con, "temporadas_meta", f"""
        SELECT
            temporada,
            COUNT(*) AS total_partidas,
            COUNT(*) FILTER (WHERE gols_mandante IS NOT NULL) AS partidas_disputadas,
            SUM(CASE WHEN gols_mandante IS NOT NULL THEN gols_mandante + gols_visitante ELSE 0 END) AS total_gols,
            MIN(CAST(data AS VARCHAR)) AS inicio,
            MAX(CAST(data AS VARCHAR)) AS fim
        FROM read_parquet('{parquet("campeonato_historico")}')
        GROUP BY temporada
        ORDER BY temporada DESC
    """)

    # ── Cópia dos Parquets (usados pelo DuckDB-WASM na página de consultas) ───────
    print("\n→ Copiando Parquets para DuckDB-WASM...")
    copy_parquet("campeonato_historico")
    copy_parquet("classificacao_historica")
    copy_parquet("artilharia_historica")
    copy_parquet("fair_play")
    copy_parquet("rebaixamento_acesso")
    copy_parquet("gols",         layer="silver")
    copy_parquet("cartoes",      layer="silver")
    copy_parquet("estatisticas", layer="silver")


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    started = perf_counter()
    status = "failure"
    try:
        OUT_JSON.mkdir(parents=True, exist_ok=True)
        OUT_PARQ.mkdir(parents=True, exist_ok=True)
        with duckdb.connect() as con:
            export_all(con)
        status = "success"
    finally:
        duration = perf_counter() - started
        print(f"EXPORTACAO_RESUMO status={status} duracao_s={duration:.3f}")
        summary_path = os.getenv("GITHUB_STEP_SUMMARY")
        if summary_path:
            label = "Sucesso" if status == "success" else "Falha"
            try:
                with Path(summary_path).open("a", encoding="utf-8") as summary:
                    summary.write(f"### Exportação do dashboard\n\n**{label}** em {duration:.3f} s.\n\n")
            except OSError as exc:
                print(f"Falha ao gravar o resumo do GitHub Actions: {exc}", file=sys.stderr)


if __name__ == "__main__":
    main()
