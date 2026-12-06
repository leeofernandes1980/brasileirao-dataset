"""
Cliente Sofascore para ingestão do Brasileirão Série A.

Endpoints:
  API publica (api.sofascore.com) — sem autenticacao, sem cota:
    /unique-tournament/{t}/season/{s}/events/round/{r}   → partidas por rodada
    /event/{id}/statistics                                → estatísticas
    /event/{id}/lineups                                   → escalações
    /event/{id}/incidents                                 → gols/cartões

  RapidAPI "SportAPI" (sportapi7.p.rapidapi.com) — espelho 1:1 da API pública
  acima (mesmos paths, mesmo JSON), usado como fallback opcional quando a API
  pública continua indisponível após um 403/429 ou falha de conexão. Plano
  gratuito é limitado a 50 requisições/MÊS (bem mais escasso que a API
  pública), então o fallback só é usado para o essencial — rodadas/placares
  (`get_rounds`/`get_matches`) — e nunca para estatísticas/escalações, e
  fica desligado por padrão (variável SOFASCORE_RAPIDAPI_FALLBACK=1).
"""
import json, time, logging, os
from collections import Counter
from datetime import datetime, timezone
import truststore; truststore.inject_into_ssl()
import requests
from pathlib import Path
from club_names import alias_usage, canonicalize_club_name
from config import API_CACHE_DIR, API_FOOTBALL_KEY, TEAMS_PER_SEASON

log = logging.getLogger(__name__)

# ── RapidAPI "SportAPI" (fallback pontual quando a API pública bloqueia) ────
_KEY  = API_FOOTBALL_KEY
_HOST = "sportapi7.p.rapidapi.com"
_BASE = "https://sportapi7.p.rapidapi.com/api/v1"
_HDR  = {"x-rapidapi-key": _KEY, "x-rapidapi-host": _HOST}
_RAPIDAPI_FALLBACK_ENABLED = os.getenv("SOFASCORE_RAPIDAPI_FALLBACK", "") == "1"

# ── API pública Sofascore ──────────────────────────────────────────────────
_BASE_PUBLIC = "https://api.sofascore.com/api/v1"
_HDR_PUBLIC  = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Referer": "https://www.sofascore.com/",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8",
}

TOURNAMENT_ID = 325      # Brasileirão Série A

# Mapa temporada → season_id do Sofascore
SEASON_IDS = {
    2003: 90151, 2004: 90149, 2005: 10050, 2006: 90145, 2007: 89936,
    2008:  1223, 2009:  2079, 2010:  2684, 2011:  3311, 2012:  4438,
    2013:  6075, 2014:  7778,
    2015: 10173, 2016: 11429, 2017: 13100, 2018: 16183,
    2019: 22931, 2020: 27591, 2021: 36166, 2022: 40557,
    2023: 48982, 2024: 58766, 2025: 72034, 2026: 87678,
}

_INTERVAL_RAPID  = 7.0   # seg entre chamadas RapidAPI (free ≈ 10 req/min)
_INTERVAL_PUBLIC = 1.5   # seg entre chamadas API pública

_CACHE_DIR = API_CACHE_DIR

_BLOCKED_STATUSES = (403, 429)
_block_counts: Counter[int] = Counter()


class SofascoreRequestError(RuntimeError):
    """Falha remota com contexto suficiente para o log, sem corpo ou headers."""


# ── helpers de cache ──────────────────────────────────────────────────────

def _cache_path(prefix: str, slug: str, **params) -> Path:
    pstr = "_".join(f"{k}{v}" for k, v in sorted(params.items()))
    return _CACHE_DIR / f"{prefix}__{slug}__{pstr}.json"


def _rapidapi_fallback_allowed(path: str) -> bool:
    """Só rodadas/placares passam pelo fallback pago — cota é de 50/mês,
    não dá pra gastar com estatísticas/incidentes/escalações por partida."""
    return path.strip("/").startswith("unique-tournament/")


def _request(base: str, path: str, headers: dict) -> requests.Response:
    try:
        response = requests.get(f"{base}/{path.lstrip('/')}", headers=headers, timeout=30)
    except requests.RequestException as exc:
        raise SofascoreRequestError(f"{path}: falha de rede ({type(exc).__name__})") from None
    if response.status_code in _BLOCKED_STATUSES:
        _block_counts[response.status_code] += 1
    return response


def get_block_counts(*, reset: bool = False) -> dict[int, int]:
    counts = {status: _block_counts[status] for status in _BLOCKED_STATUSES}
    if reset:
        _block_counts.clear()
    return counts


def _response_data(response: requests.Response, path: str) -> dict:
    if not 200 <= response.status_code < 300:
        raise SofascoreRequestError(f"{path}: HTTP {response.status_code}")
    try:
        data = response.json()
    except ValueError:
        raise SofascoreRequestError(f"{path}: resposta JSON inválida") from None
    if not isinstance(data, dict) or "error" in data:
        raise SofascoreRequestError(f"{path}: formato inesperado ou erro remoto no JSON")
    return data


def _get_via_rapidapi(path: str, *, refresh: bool = False) -> dict:
    """Chama o mesmo path via proxy RapidAPI "SportAPI" (sportapi7), com
    cache próprio. Usado só como fallback pontual — ver módulo docstring."""
    slug = path.strip("/").replace("/", "_")
    cache = _cache_path("rapid", slug)
    if cache.exists() and not refresh:
        log.debug("cache hit (rapid): %s", cache.name)
        return json.loads(cache.read_text(encoding="utf-8"))

    log.info("RapidAPI (fallback) GET %s", path)
    time.sleep(_INTERVAL_RAPID)

    data = _response_data(_request(_BASE, path, _HDR), path)
    expected = "rounds" if path.endswith("/rounds") else "events"
    if not isinstance(data.get(expected), list) or not data[expected]:
        raise SofascoreRequestError(f"{path}: fallback sem {expected} utilizáveis")
    cache.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return data


def _fallback_after_public_failure(
    path: str, *, refresh_unfinished: bool, failure: str,
) -> dict | None:
    """Tenta o proxy pago somente quando o disparo manual o habilitou."""
    if not (_RAPIDAPI_FALLBACK_ENABLED and _KEY and _rapidapi_fallback_allowed(path)):
        return None
    log.warning("Tentando fallback SportAPI para %s após %s", path, failure)
    try:
        data = _get_via_rapidapi(path, refresh=refresh_unfinished)
    except SofascoreRequestError as exc:
        log.warning("Falha no fallback SportAPI: %s", exc)
        return None
    log.warning("Sofascore em %s (%s) recuperado via SportAPI", path, failure)
    return data


def _get_public(path: str, *, refresh_unfinished: bool = False) -> dict:
    """Chama api.sofascore.com (API pública) com cache. Retorna {} em 404.

    Após um 403/429, faz uma única nova tentativa. Quando habilitado, o
    SportAPI também recupera falhas de conexão nos endpoints essenciais.
    """
    slug = path.strip("/").replace("/", "_").replace("{", "").replace("}", "")
    cache = _cache_path("pub", slug)
    if cache.exists():
        cached = json.loads(cache.read_text(encoding="utf-8"))
        events = cached.get("events", [])
        if not refresh_unfinished or (
            events and all(ev.get("status", {}).get("type") == "finished" for ev in events)
        ):
            log.debug("cache hit (pub): %s", cache.name)
            return cached

    log.info("Sofascore GET %s", path)
    time.sleep(_INTERVAL_PUBLIC)
    try:
        response = _request(_BASE_PUBLIC, path, _HDR_PUBLIC)
    except SofascoreRequestError as exc:
        data = _fallback_after_public_failure(
            path, refresh_unfinished=refresh_unfinished, failure=str(exc),
        )
        if data is None:
            raise
        cache.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return data
    first_status = response.status_code

    if first_status == 404:
        log.debug("404 (sem dados): %s", path)
        return {}

    if first_status in _BLOCKED_STATUSES:
        wait = 30 if first_status == 429 else 15
        log.warning("Sofascore HTTP %d em %s; nova tentativa em %ds", first_status, path, wait)
        time.sleep(wait)
        try:
            response = _request(_BASE_PUBLIC, path, _HDR_PUBLIC)
        except SofascoreRequestError as exc:
            network_failure = str(exc).split(": ", 1)[-1]
            failure = f"HTTP {first_status}; nova tentativa com {network_failure}"
            data = _fallback_after_public_failure(
                path, refresh_unfinished=refresh_unfinished, failure=failure,
            )
            if data is not None:
                cache.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                return data
            raise SofascoreRequestError(f"{path}: {failure}") from None
        if response.status_code in (*_BLOCKED_STATUSES, 404):
            log.warning("Sofascore HTTP %d na nova tentativa para %s", response.status_code, path)
            failure = f"HTTP {first_status}; nova tentativa HTTP {response.status_code}"
            data = _fallback_after_public_failure(
                path, refresh_unfinished=refresh_unfinished, failure=failure,
            )
            if data is not None:
                cache.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                return data
            raise SofascoreRequestError(f"{path}: {failure}")

    data = _response_data(response, path)
    cache.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return data


# ── API pública ───────────────────────────────────────────────────────────────

def get_rounds(season: int) -> list[int]:
    """Retorna rodadas disponíveis via API pública — sem custo, sem chave."""
    sid = SEASON_IDS[season]
    data = _get_public(f"unique-tournament/{TOURNAMENT_ID}/season/{sid}/rounds")
    rounds = data.get("rounds", [])
    if rounds:
        return [r["round"] for r in rounds]
    # Temporadas anteriores a 2006 tinham mais de 20 clubes.
    return list(range(1, 2 * (TEAMS_PER_SEASON[season] - 1) + 1))


def get_matches(season: int, round_: int) -> list[dict]:
    """Retorna partidas de uma rodada via API publica (10 partidas por rodada).

    Rodadas com jogos ainda não finalizados são buscadas de novo,
    para não ficar presas em
    "notstarted"/placar antigo depois que os jogos começam ou terminam.
    """
    sid = SEASON_IDS[season]
    path = f"unique-tournament/{TOURNAMENT_ID}/season/{sid}/events/round/{round_}"
    data = _get_public(path, refresh_unfinished=True)
    return data.get("events", [])


def get_statistics(match_id: int) -> list[dict]:
    data = _get_public(f"event/{match_id}/statistics")
    return data.get("statistics", [])


def get_lineups(match_id: int) -> dict:
    return _get_public(f"event/{match_id}/lineups")


def get_incidents(match_id: int) -> list[dict]:
    data = _get_public(f"event/{match_id}/incidents")
    return data.get("incidents", [])


def _norm(name: str | None) -> str | None:
    """Normalize through the versioned registry and track every alias used."""
    return canonicalize_club_name(name, track=True)


def get_alias_usage(*, reset: bool = False) -> dict[tuple[str, str], int]:
    return alias_usage(reset=reset)


# ── parsers ───────────────────────────────────────────────────────────────────

def parse_match(ev: dict, season: int, round_: int) -> dict:
    home  = ev.get("homeTeam", {})
    away  = ev.get("awayTeam", {})
    hs    = ev.get("homeScore", {})
    as_   = ev.get("awayScore", {})
    venue = ev.get("venue", {})
    ts    = ev.get("startTimestamp")
    status = ev.get("status", {}).get("type", "")

    if ts:
        dt = datetime.fromtimestamp(ts, timezone.utc)
        data_str = dt.strftime("%Y-%m-%d")
        hora_str = dt.strftime("%H:%M")
    else:
        data_str = hora_str = None

    gh = hs.get("current")
    ga = as_.get("current")
    home_name = _norm(home.get("name"))
    away_name = _norm(away.get("name"))

    winner = None
    if gh is not None and ga is not None and status == "finished":
        if gh > ga:
            winner = home_name
        elif ga > gh:
            winner = away_name
        else:
            winner = "-"

    return {
        "partida_id":    ev.get("id"),
        "temporada":     season,
        "rodada":        round_,
        "data":          data_str,
        "hora":          hora_str,
        "mandante":      home_name,
        "visitante":     away_name,
        "mandante_id":   home.get("id"),
        "visitante_id":  away.get("id"),
        "gols_mandante": gh,
        "gols_visitante":ga,
        "vencedor":      winner,
        "arena":         venue.get("stadium", {}).get("name") or venue.get("name"),
        "status":        status,
        "fonte":         "sofascore",
    }


def parse_statistics(
    match_id: int,
    stats: list[dict],
    home_name: str = "mandante",
    away_name: str = "visitante",
) -> list[dict]:
    rows = []
    for period_block in stats:
        if period_block.get("period") != "ALL":
            continue
        for group in period_block.get("groups", []):
            for item in group.get("statisticsItems", []):
                key = item.get("key")
                rows.append({
                    "match_id":  match_id,
                    "stat_key":  key,
                    "stat_name": item.get("name"),
                    "home":      item.get("homeValue"),
                    "away":      item.get("awayValue"),
                })

    # Pivotar para o schema silver (mandante/visitante)
    stat_map_h = {r["stat_key"]: r["home"] for r in rows}
    stat_map_a = {r["stat_key"]: r["away"] for r in rows}

    def team_row(team: str, smap: dict) -> dict:
        def pct(v):
            if v is None: return None
            try: return float(str(v).replace("%", ""))
            except: return None
        return {
            "partida_id":      match_id,
            "clube":           team,
            "chutes":          smap.get("totalShotsOnGoal"),
            "chutes_no_alvo":  smap.get("shotsOnTarget"),
            "posse_de_bola":   pct(smap.get("ballPossession")),
            "passes":          smap.get("totalPasses"),
            "precisao_passes": pct(smap.get("accuratePassesPercentage")),
            "faltas":          smap.get("fouls"),
            "cartao_amarelo":  smap.get("yellowCards"),
            "cartao_vermelho": smap.get("redCards"),
            "impedimentos":    smap.get("offsides"),
            "escanteios":      smap.get("cornerKicks"),
            "fonte":           "sofascore",
        }

    return [team_row(home_name, stat_map_h), team_row(away_name, stat_map_a)]


def parse_incidents(match_id: int, incidents: list[dict], home_name: str, away_name: str) -> tuple[list, list]:
    gols, cartoes = [], []
    for inc in incidents:
        itype = inc.get("incidentType", "")
        player = inc.get("player", {})
        nome = player.get("name") if player else inc.get("playerName")
        minuto = inc.get("time")
        try:
            minuto = int(minuto) if minuto is not None and int(minuto) >= 0 else None
        except (TypeError, ValueError):
            minuto = None
        is_home = inc.get("isHome", True)
        clube = home_name if is_home else away_name

        if itype == "goal":
            tipo = inc.get("incidentClass", "regular")
            tipo_map = {"regular": "Normal", "penalty": "Pênalti",
                        "ownGoal": "Gol Contra", "fromCorner": "De Escanteio"}
            gols.append({
                "partida_id":  match_id,
                "clube":       clube,
                "atleta":      nome,
                "minuto":      minuto,
                "tipo_de_gol": tipo_map.get(tipo, tipo),
                "fonte":       "sofascore",
            })
        elif itype == "card":
            card_class = inc.get("incidentClass", "")
            cor = "Vermelho" if "red" in card_class.lower() else "Amarelo"
            cartoes.append({
                "partida_id": match_id,
                "clube":      clube,
                "atleta":     nome,
                "minuto":     minuto,
                "cartao":     cor,
                "posicao":    player.get("position") if player else None,
                "num_camisa": player.get("jerseyNumber") if player else None,
                "fonte":      "sofascore",
            })
    return gols, cartoes


def parse_lineups(match_id: int, data: dict, home_name: str, away_name: str) -> list[dict]:
    rows = []
    for side, clube in [("home", home_name), ("away", away_name)]:
        team_data = data.get(side, {})
        formation = team_data.get("formation")
        for player in team_data.get("players", []):
            p = player.get("player", {})
            stats = player.get("statistics", {})
            rows.append({
                "partida_id": match_id,
                "clube":      clube,
                "formacao":   formation,
                "atleta":     p.get("name"),
                "num_camisa": p.get("jerseyNumber"),
                "posicao":    p.get("position"),
                "titular":    player.get("substitute") is False,
                "fonte":      "sofascore",
            })
    return rows
