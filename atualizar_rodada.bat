@echo off
chcp 65001 >nul
title Brasileirao Data Lake - Atualizacao de Rodada

echo.
echo ============================================================
echo   BRASILEIRAO DATA LAKE - ATUALIZACAO DE RODADA 2026
echo ============================================================
echo.

:: Detectar Python (tenta caminho especifico, cai para PATH)
set PYTHON=python
if exist "C:\Python314\python.exe" set PYTHON=C:\Python314\python.exe
if exist "C:\Python313\python.exe" set PYTHON=C:\Python313\python.exe
if exist "C:\Python312\python.exe" set PYTHON=C:\Python312\python.exe

:: Diretorios do projeto
set ROOT=%~dp0
set PIPELINES=%ROOT%datalake\pipelines
set DASHBOARD_SCRIPTS=%ROOT%dashboard\scripts

echo Python: %PYTHON%
echo Pipelines: %PIPELINES%
echo.

:: [1/4] Ingestao de partidas e detalhes
echo [1/4] Buscando partidas, gols, cartoes, estatisticas e escalacoes...
cd /d "%PIPELINES%"
%PYTHON% -W ignore ingest_sofascore.py --seasons 2026
if errorlevel 1 (
    echo ERRO na ingestao Sofascore. Consulte o log acima.
    pause
    exit /b 1
)

:: [2/4] Reconstruir tabelas analiticas (Gold)
echo.
echo [2/4] Reconstruindo tabelas analiticas (Gold)...
%PYTHON% -W ignore build_gold.py
if errorlevel 1 (
    echo ERRO ao construir camada Gold.
    pause
    exit /b 1
)

:: [3/4] Exportar dados para o dashboard (JSON + Parquet)
echo.
echo [3/4] Exportando dados para o dashboard...
cd /d "%DASHBOARD_SCRIPTS%"
%PYTHON% -W ignore export_data.py
if errorlevel 1 (
    echo ERRO ao exportar dados para o dashboard.
    pause
    exit /b 1
)

:: [4/4] Atualizar MySQL
echo.
echo [4/4] Atualizando MySQL...
cd /d "%PIPELINES%"
%PYTHON% -W ignore load_mysql.py
if errorlevel 1 (
    echo AVISO: Erro ao carregar MySQL. Verifique se o servico MySQL80 esta rodando.
)

echo.
echo ============================================================
echo   ATUALIZACAO CONCLUIDA!
echo   Dashboard:  http://localhost:3000
echo   MySQL:      brasileirao_datalake
echo ============================================================
echo.
pause
