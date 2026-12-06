import assert from "node:assert/strict";
import { test } from "node:test";
import { teamStrength } from "../src/lib/probabilidade.ts";
import { simularTemporada, zonasDaTemporada } from "../src/lib/simulacao.ts";

function partida(rodada, mandante, visitante, golsMandante, golsVisitante) {
  return {
    partida_id: rodada,
    temporada: 2026,
    rodada,
    mandante,
    visitante,
    gols_mandante: golsMandante,
    gols_visitante: golsVisitante,
  };
}

test("força recente usa 3 pontos por vitória, 1 por empate e ignora jogos sem placar", () => {
  const jogos = [
    partida(1, "A", "B", 1, 0),
    partida(2, "B", "A", 0, 0),
    partida(3, "B", "A", 2, 0),
    partida(4, "A", "B", null, null),
  ];
  const forca = teamStrength(jogos, "A", 2026);
  assert.equal(forca.games, 3);
  assert.equal(forca.ptsPerGame, 1.33);
});

test("faixas de Libertadores, Sul-Americana e rebaixamento em 2025 e 2026", () => {
  for (const [temporada, fimLibertadores, inicioSula, fimSula] of [
    [2025, 6, 7, 12],
    [2026, 5, 6, 11],
  ]) {
    const { libertadores, sula, rebaixamento } = zonasDaTemporada(temporada);
    assert.deepEqual([libertadores.de, libertadores.ate], [1, fimLibertadores]);
    assert.deepEqual([sula.de, sula.ate], [inicioSula, fimSula]);
    assert.deepEqual([rebaixamento.de, rebaixamento.ate], [17, 20]);
  }
});

test("simulação separa os pontos já conquistados dos jogos pendentes", () => {
  const resultado = simularTemporada([
    partida(1, "A", "B", 2, 0),
    partida(2, "B", "A", null, null),
  ], 2026, 100);
  assert.ok(resultado);
  assert.equal(resultado.jogosDisputados, 1);
  assert.equal(resultado.jogosRestantes, 1);
  assert.equal(resultado.ultimaRodada, 1);
  assert.deepEqual(resultado.times.map(({ clube, pts, ptsMax }) => [clube, pts, ptsMax]), [
    ["A", 3, 6],
    ["B", 0, 3],
  ]);
});

test("simulação de temporada sem partidas retorna null", () => {
  assert.equal(simularTemporada([], 2026), null);
});
