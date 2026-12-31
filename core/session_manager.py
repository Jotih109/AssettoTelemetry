import bisect
import json
import os
from datetime import datetime
from typing import Optional, List

from core.corner_bests import CornerBestStore
from core.models import TelemetryState
from core.lap_library import (
    LapLibrary, LapRecord, RetentionPolicy, clean_name, compact_telemetry,
    read_json_file, write_bytes_atomic, write_json_gzip_atomic,
)
from core.paths import get_app_dir


# ---------------------------------------------------------------------------
# Persistência resiliente
# ---------------------------------------------------------------------------

def _write_json_atomic(path: str, data: dict) -> bool:
    """
    Grava JSON de forma atômica: escreve num arquivo temporário e só então
    substitui o definitivo (os.replace é atômico no Windows e no POSIX).

    Sem isso, fechar o jogo ou o app no meio de uma gravação deixa o arquivo
    truncado — e um ghost truncado derrubava o dashboard ao entrar na pista.
    """
    blob = json.dumps(data, separators=(',', ':')).encode("utf-8")
    return write_bytes_atomic(path, blob)


def _read_json_safe(path: str):
    """
    Lê um JSON do próprio app, tolerando arquivo corrompido/truncado.

    Retorna None em caso de falha (o chamador decide o fallback) e renomeia
    o arquivo problemático para *.corrupt, para não tentar lê-lo de novo em
    cada volta nem perder o material caso você queira investigar.
    """
    return read_json_file(path, quarantine_corrupt=True)


def parse_lap_time_ms(t_str: str) -> int:
    """
    Converte tempo de volta em milissegundos. Aceita dois formatos:
        "m:ss.mmm"  — o que os providers enviam (ex: "1:23.456")
        "m:ss:mmm"  — formato legado, com três dois-pontos
    Devolve 0 para vazio, "--:--.---" ou qualquer coisa que não dê para ler.

    O que vem depois do ponto é FRAÇÃO de segundo, não um inteiro: em
    "1:23.5" são 500 ms, e não 5.
    """
    def fracao_ms(texto: str) -> int:
        return int(texto.ljust(3, "0")[:3])

    try:
        if not t_str or t_str.startswith("-"):
            return 0
        if "." in t_str:
            min_sec, millis = t_str.rsplit(".", 1)
            parts = min_sec.split(":")
            minutes = int(parts[0]) if len(parts) >= 2 else 0
            seconds = int(parts[-1])
            return (minutes * 60 * 1000) + (seconds * 1000) + fracao_ms(millis)
        parts = t_str.split(":")
        if len(parts) == 3:
            return ((int(parts[0]) * 60 * 1000) + (int(parts[1]) * 1000)
                    + fracao_ms(parts[2]))
    except (ValueError, IndexError):
        pass
    return 0


#: Quantos quadros esperar pelo tempo oficial da volta depois de cruzar a linha.
#: O AC zera o cronômetro da volta na hora, mas só publica o iLastTime alguns
#: quadros depois — a volta que fechou só pode ser finalizada com ele em mão.
#: 45 quadros ≈ 0,75 s a 60 Hz.
LAP_TIME_WAIT_FRAMES = 45

#: Os sinais de "cruzou a linha" (cronômetro zerou, contador subiu, tempo
#: oficial saiu) não chegam todos no mesmo quadro nem sempre na mesma ordem.
#: Dentro desta janela eles são o MESMO cruzamento, e não uma volta nova.
SAME_CROSSING_FRAMES = LAP_TIME_WAIT_FRAMES

#: Maior salto de posição entre dois quadros que ainda é o carro andando (m).
#: Acima disto é teleporte para o box: não emenda a volta.
MAX_SEAM_STEP_M = 200.0

#: Uma volta só entra no histórico e só pode virar referência se tiver pelo
#: menos isto de telemetria. Sem esse piso, o punhado de quadros gravado num
#: teleporte/saída de box virava "melhor volta" e detonava o delta.
MIN_LAP_POINTS = 20
MIN_LAP_SPAN_S = 5.0

#: Teto de amostras de uma volta em andamento: 20 minutos a 60 Hz, o dobro de
#: uma volta lenta em Nordschleife.
MAX_LAP_SAMPLES = 72_000

#: A partir de quantas rodas fora da pista a volta deixa de ser "limpa".
#: É a mesma régua que o Assetto Corsa usa para invalidar hotlap: com duas
#: rodas na zebra você ainda está na pista, com três você cortou.
#: Volta inválida continua sendo gravada e aparece no histórico — ela só não
#: pode virar Personal Best nem referência.
INVALIDATING_TYRES_OUT = 3

#: Quanto o cronômetro do último quadro pode faltar para o tempo oficial numa
#: volta que terminou de verdade. Um quadro a 60 Hz são 17 ms; a folga cobre
#: a leitura que atrasou alguns quadros em cima da linha.
SAME_LAP_TIME_TOLERANCE_S = 0.15

#: Rodas na ordem em que o jogo as entrega.
WHEELS = ("fl", "fr", "rl", "rr")

#: Chaves dos canais de pneu, por roda. Prontas aqui porque são lidas a 60 Hz.
_TYRE_KEYS = tuple((f"tyre_wear_{w}", f"tyre_temp_{w}", f"tyre_press_{w}")
                   for w in WHEELS)

#: Todo canal gravado por volta. É a ÚNICA lista: o dicionário da volta atual,
#: o ghost vazio e a volta ideal saem dela, então um canal novo entra aqui e
#: aparece nos três.
LAP_CHANNELS = (
    "times", "distance", "speed", "gas", "brake", "sector", "rpm", "gear",
    "steer", "delta", "car_x", "car_z", "abs_intervention", "tc_intervention",
    "g_lat", "g_lon", "clutch", "fuel",
    *(f"tyre_wear_{w}" for w in WHEELS),
    *(f"tyre_temp_{w}" for w in WHEELS),
    *(f"tyre_press_{w}" for w in WHEELS),
)


def ms_to_str(ms: int) -> str:
    """Milissegundos -> texto de tempo. Zero ou negativo vira '--:--'."""
    if ms <= 0:
        return "--:--"
    m = int(ms // 60000)
    s = int((ms % 60000) // 1000)
    mls = int(ms % 1000)
    return f"{m}:{s:02d}.{mls:03d}" if m > 0 else f"{s}.{mls:03d}"


#: A volta ideal é sintética (os melhores setores costurados), então não entra
#: no catálogo de voltas — ninguém a deu. Mas ela tem o tamanho de uma volta
#: inteira, e por isso vai comprimida como as outras. O `.json` sem compressão
#: é o formato das versões anteriores, lido enquanto existir.
IDEAL_GHOST_FILENAME = "ideal_lap_ghost.json.gz"
IDEAL_GHOST_LEGACY_FILENAME = "ideal_lap_ghost.json"


def _ideal_ghost_paths(folder_path: str):
    """`(caminho_atual, caminho_legado)` da volta ideal."""
    return (os.path.join(folder_path, IDEAL_GHOST_FILENAME),
            os.path.join(folder_path, IDEAL_GHOST_LEGACY_FILENAME))


def _read_ideal_ghost(folder_path: str):
    """Lê a volta ideal, comprimida ou no formato antigo. None se não houver."""
    path, legacy = _ideal_ghost_paths(folder_path)
    if os.path.exists(path):
        return read_json_file(path, quarantine_corrupt=True)
    if os.path.exists(legacy):
        return _read_json_safe(legacy)
    return None


def _write_ideal_ghost(folder_path: str, data: dict) -> bool:
    """
    Grava a volta ideal comprimida e tira do caminho a versão antiga.

    A migração é feita aqui, na gravação, e não na leitura: a volta ideal é
    dado DERIVADO — ela se refaz sozinha conforme você anda — então não vale
    reescrever arquivo de ninguém só para trocar o formato.
    """
    path, legacy = _ideal_ghost_paths(folder_path)
    if not write_json_gzip_atomic(path, data):
        return False
    if os.path.exists(legacy):
        try:
            os.remove(legacy)
        except OSError as e:
            print(f"[SessionManager] Volta ideal migrada, mas o arquivo antigo "
                  f"continua lá: {e}")
    return True


def _ideal_time_str(sector_times_ms: list, sector_count: int = 3) -> str:
    """
    Tempo da volta ideal, ou "" enquanto faltar algum setor.

    Somar só os setores conhecidos dava uma "volta ideal" de 31 segundos na
    primeira volta do dia.
    """
    n = max(1, min(3, int(sector_count or 3)))
    if any(t <= 0 for t in sector_times_ms[:n]):
        return ""
    total = sum(sector_times_ms)
    return f"{total // 60000}:{(total % 60000) // 1000:02d}.{total % 1000:03d}"


#: Quanto do setor a telemetria precisa cobrir para poder ser costurada.
MIN_SECTOR_COVERAGE = 0.9


def _sector_piece(telemetry: dict, sector: int, sector_time_ms: int = 0):
    """
    Amostras de um setor, todas as que os canais tiverem, ou None.

    Pega o maior trecho CONTÍNUO com aquele número: o jogo às vezes troca o
    índice um quadro depois da linha, e esse quadro solto (setor 3 no metro
    zero) desordenaria a costura.

    Com `sector_time_ms`, exige que as amostras cubram o setor inteiro.
    """
    sectors = telemetry.get("sector") or []
    melhor = (0, 0)
    inicio = None
    for i in range(len(sectors) + 1):
        dentro = i < len(sectors) and sectors[i] == sector
        if dentro and inicio is None:
            inicio = i
        elif not dentro and inicio is not None:
            if i - inicio > melhor[1] - melhor[0]:
                melhor = (inicio, i)
            inicio = None
    a, b = melhor
    times = telemetry.get("times") or []
    if b - a < 2 or len(times) != len(sectors):
        return None
    if sector_time_ms > 0 and (times[b - 1] - times[a]) * 1000.0 < (
            MIN_SECTOR_COVERAGE * sector_time_ms):
        return None
    return {canal: valores[a:b] for canal, valores in telemetry.items()
            if isinstance(valores, list) and len(valores) == len(sectors)}


def _stitch_sectors(pieces: dict, sector_times_ms: list) -> dict:
    """
    Junta os trechos de voltas DIFERENTES num relógio só.

    Cada trecho traz o cronômetro da volta de onde veio. Colados crus, o setor 2
    podia começar antes de o setor 1 terminar, e o delta contra a volta ideal
    dava saltos na divisa. Aqui cada setor começa na soma dos melhores tempos
    anteriores.

    Canal que falta em algum dos trechos (volta ideal de versão antiga) fica de
    fora até os três setores terem sido refeitos: completar com zero viraria um
    combustível ou uma pressão que ninguém mediu.
    """
    presentes = [(s, pieces[s]) for s in sorted(pieces) if pieces[s]]
    if not presentes:
        return {canal: [] for canal in LAP_CHANNELS}
    canais = [c for c in presentes[0][1] if all(c in p for _, p in presentes)]
    out = {c: [] for c in canais}
    for s, piece in presentes:
        comeco = sum(sector_times_ms[:s]) / 1000.0
        # O setor 1 conta desde a linha; nos outros, a primeira amostra É o
        # instante em que o setor abriu.
        origem = piece["times"][0] if s > 0 else 0.0
        distances = piece.get("distance") or [0.0] * len(piece["times"])
        ordem = sorted(range(len(distances)), key=distances.__getitem__)
        for c in canais:
            valores = piece[c]
            if c == "times":
                out[c].extend(round(valores[i] - origem + comeco, 3) for i in ordem)
            else:
                out[c].extend(valores[i] for i in ordem)
    return out


def _is_plausible_lap(lap_data: dict) -> bool:
    """Volta com telemetria suficiente para entrar no histórico."""
    times = lap_data.get("times") or []
    if len(times) < MIN_LAP_POINTS:
        return False
    return (max(times) - min(times)) >= MIN_LAP_SPAN_S


def covers_full_lap(lap_data: dict, track_length: float = 0.0) -> bool:
    """
    A telemetria vai da linha de chegada até a linha de chegada?

    Só uma volta inteira pode servir de referência: o delta é calculado
    interpolando o tempo do fantasma NA MESMA DISTÂNCIA, e uma volta gravada
    pela metade (app aberto no meio da volta, saída de box) não tem o que
    comparar no trecho que falta.
    """
    distances = lap_data.get("distance") or []
    if len(distances) < MIN_LAP_POINTS:
        return False
    # A distância é contada a partir do zero da pista, que não é exatamente a
    # linha de chegada: uma volta inteira vai, por exemplo, de -20 m a 4.289 m
    # (ver `SessionManager._lap_distance`).
    first, last = distances[0], distances[-1]
    if track_length and track_length > 0:
        return first <= track_length * 0.05 and last >= track_length * 0.95
    # Sem o comprimento da pista, o melhor palpite é o próprio traçado:
    # começou perto do zero e andou bastante
    return first <= max(50.0, last * 0.05) and last > 500.0


class SessionManager:
    """
    Gerencia a sessão atual, mantendo as arrays da volta atual e da volta ideal (Theoretical Best).
    Faz o fatiamento e costura (splicing) de setores em tempo real.
    """
    def __init__(self, data_dir=None, library: LapLibrary = None,
                 retention: RetentionPolicy = None):
        self.data_dir = data_dir if data_dir else get_app_dir("telemetry_data")

        #: Catálogo de voltas em disco. É por aqui que tudo é gravado e lido —
        #: o índice é leve, e a telemetria de cada volta só sai do disco quando
        #: alguém pede aquela volta (ver core/lap_library.py).
        self.library = library or LapLibrary(data_dir=self.data_dir,
                                            retention=retention)
        #: Melhores passagens por curva. Um só para o app: ele lembra os tempos
        #: de curva do PB entre um resumo e outro.
        self.corner_store = CornerBestStore(self.library)

        #: Identificador desta sessão, usado para agrupar as voltas no catálogo
        self.session_id = datetime.now().strftime("%Y%m%d-%H%M%S")
        #: Sobe a cada sessão nova. A interface compara este número para saber
        #: que precisa limpar o histórico da tela, o engenheiro e o coach.
        self.session_index = 0
        #: Voltas gravadas desde que o app abriu. NUNCA volta para trás, nem na
        #: troca de sessão — é o contador que quem quiser reagir a "fechou uma
        #: volta" deve observar. `len(completed_laps)` é zerado a cada sessão
        #: nova, e quem comparava com ele parava de receber voltas do Treino 2
        #: em diante, em silêncio.
        self.laps_recorded = 0
        #: Último Personal Best batido nesta execução (LapRecord). Quem quiser
        #: reagir a ele compara com o que viu antes.
        self.last_pb_record = None
        #: Tipo da sessão em curso, como o jogo informa ("Practice", "Race"...)
        self.session_type = ""
        #: (pista, carro) já limpos, definidos ao identificar a sessão
        self._track_car = ("", "")

        self.historic_laps = []
        #: Voltas concluídas NESTA sessão. Cada item traz metadados e o
        #: `LapRecord` do catálogo — não a telemetria. Guardar os 5.000 pontos
        #: de cada volta aqui custava dezenas de MB por sessão; quem precisa
        #: dos pontos chama `telemetry_for()`, que lê do catálogo com cache.
        self.completed_laps = []
        self.reset_current_lap()

        self.best_lap_ghost = self._empty_ghost()
        self.session_best_lap_ghost = self._empty_ghost()
        self.ideal_lap_ghost = self._empty_ghost()
        #: Sobe toda vez que um dos três ghosts é trocado. A interface usa este
        #: número para saber se pode reaproveitar a referência que resolveu no
        #: quadro anterior — comparar por `id()` dos dicionários não serve,
        #: porque o CPython reaproveita o id de um objeto já coletado.
        self.ghosts_revision = 0
        #: Melhor volta inteira desta sessão que NÃO serve de referência por ter
        #: cortado a pista. Só é usada enquanto não houver nenhuma limpa: com
        #: ela o delta e o engenheiro já funcionam, em vez de esperar calados.
        self.provisional_lap_ghost = self._empty_ghost()
        #: (pista, carro) da volta ideal que está em memória, e se ela tem
        #: mudança ainda não gravada em disco
        self._ideal_key = ("", "")
        self._ideal_dirty = False

        self._last_time = ""
        self._best_time = ""
        self._last_sector_index = 0
        # Volta que cruzou a linha e está esperando o tempo oficial do jogo
        self._pending_lap = None
        self._last_lap_number = 0
        self._seen_first_frame = False
        #: Quadros desde o último cruzamento da linha
        self._frames_since_line = SAME_CROSSING_FRAMES
        #: Posição crua do último quadro, e quantas voltas de pista somar a ela
        self._last_track_m = None
        self._lap_turns = 0
        self._lap_start_time_ms = 0
        self._current_sector_0_ms = 0
        self._current_sector_1_ms = 0
        self._fuel_at_lap_start = -1.0
        self._fuel_consumption_history: list = []  # L per lap
        self.avg_fuel_per_lap: float = 0.0
        # Validade da volta em andamento: pior número de rodas fora e se
        # apareceu penalidade. Zerados a cada cruzamento de linha.
        self._lap_tyres_out_max = 0
        self._lap_had_penalty = False
        #: Onde (m) a volta em andamento saiu da pista
        self._lap_cuts = []
        #: A volta em andamento passou pelo pit lane (saída ou retorno)
        self._lap_touched_pits = False
        # Snapshot of the LAST COMPLETED lap — never wiped by reset
        self.last_completed_sector_times = [0, 0, 0]
        self.last_completed_lap_time_str = ""
        self.current_reference_sector_ms = [0, 0, 0]
        #: Últimos deltas calculados com o carro andando: (geral, s1, s2, s3)
        self._last_deltas = (0.0, 0.0, 0.0, 0.0)

    def _empty_ghost(self):
        return {
            "metadata": {
                "track": "", "car": "", "lap_time_str": "", 
                "sector_times_ms": [0, 0, 0], "timestamp": ""
            },
            "telemetry": {canal: [] for canal in LAP_CHANNELS},
        }

    def reset_current_lap(self):
        self.current_lap_data = {canal: [] for canal in LAP_CHANNELS}
        self.current_sector_times = [0, 0, 0]

    # Nomes que indicam que o bloco estático do jogo ainda não foi lido
    _UNKNOWN_NAMES = {"", "unknown", "unknowntrack", "unknowncar",
                      "unknown track", "unknown car"}

    def _clean_folder_names(self, track, car):
        """Nomes de pista/carro utilizáveis como pasta (ver lap_library)."""
        return clean_name(track, "UnknownTrack"), clean_name(car, "UnknownCar")

    def _is_identified(self, track: str, car: str) -> bool:
        """
        True apenas quando pista E carro foram realmente identificados.

        Ao entrar na pista existe uma janela de alguns quadros em que o bloco
        estático do AC ainda não foi lido e o estado vem como "Unknown Track /
        Unknown Car". Salvar voltas nessa janela cria uma pasta lixo e, pior,
        faz o dashboard carregar esse ghost como "melhor volta" de qualquer
        sessão não identificada — misturando carros e pistas diferentes.
        """
        return (track.strip().lower() not in self._UNKNOWN_NAMES
                and car.strip().lower() not in self._UNKNOWN_NAMES)

    def process_state(self, state: TelemetryState, reference_ghost: dict = None):
        """
        Injeta o estado atual e gerencia os ciclos da volta e setores.

        reference_ghost: ghost (best_lap_ghost / session_best_lap_ghost / ideal_lap_ghost)
        escolhido pela UI para servir de base ao Delta Geral e aos deltas de setor.
        Se None, usa o session_best_lap_ghost (comportamento padrão).
        """
        if state.is_paused or state.is_replay:
            # Pausado, o jogo repete o mesmo quadro; em replay, ele entrega a
            # telemetria de uma volta que já aconteceu. Gravar qualquer um dos
            # dois enche a volta atual de pontos que o piloto não deu agora.
            # Os deltas da tela ficam congelados no último valor, em vez de
            # zerarem a cada ESC.
            (state.delta_time, state.s1_delta,
             state.s2_delta, state.s3_delta) = self._last_deltas
            return

        if reference_ghost is None:
            reference_ghost = self.session_best_lap_ghost

        self._detect_new_session(state)

        # Exposto para a UI calcular os deltas de setor sem duplicar a lógica de seleção
        self.current_reference_sector_ms = reference_ghost.get("metadata", {}).get("sector_times_ms", [0, 0, 0])

        # Primeiro quadro da sessão: absorve o que o jogo já traz sem tratar
        # como volta concluída. Sem isso, o tempo de uma volta feita ANTES do
        # app abrir era lido como "acabei de fechar uma volta" e virava uma
        # linha fantasma no histórico.
        if not self._seen_first_frame:
            self._seen_first_frame = True
            self._last_time = state.last_time
            self._best_time = state.best_time
            self._last_lap_number = state.lap_number
            self._last_sector_index = state.sector_index

        # O inteiro vem primeiro e o float sai dele: `int(1.001 * 1000)` é
        # 1000, e o setor fechava com 1 ms a menos.
        time_ms = parse_lap_time_ms(state.current_time)
        time_sec = time_ms / 1000.0

        # --- Cruzou a linha? ---
        # Antes de tudo: a distância e o delta deste quadro dependem de saber a
        # que volta ele pertence.
        _NO_TIME = {"", "--:--.---"}
        new_lap_time = (state.last_time not in _NO_TIME
                        and state.last_time != self._last_time)
        lap_times = self.current_lap_data["times"]
        timer_restarted = bool(lap_times) and time_sec < lap_times[-1] - 1.0
        lap_number_advanced = (state.lap_number > 0 and self._last_lap_number > 0
                               and state.lap_number != self._last_lap_number)
        same_crossing = self._frames_since_line < SAME_CROSSING_FRAMES
        self._frames_since_line += 1
        crossed_line = ((timer_restarted or lap_number_advanced or new_lap_time)
                        and not same_crossing and self._pending_lap is None)
        if same_crossing and timer_restarted:
            # Outro sinal tinha chegado antes do cronômetro zerar: estes poucos
            # quadros ainda são do fim da volta que fechou.
            self._return_samples_to_closed_lap()
        state.distance_traveled = self._lap_distance(
            state, time_sec, new_lap=crossed_line or timer_restarted)

        # --- Validade da volta em andamento ---
        # No box e no pit lane o jogo reporta as quatro rodas fora, o que
        # invalidaria toda volta de saída de box por um motivo errado. Fora
        # dali, três rodas fora é corte de pista.
        if state.in_pit or state.in_pit_lane:
            self._lap_touched_pits = True
        else:
            tyres_out = int(getattr(state, "tyres_out", 0) or 0)
            self._lap_tyres_out_max = max(self._lap_tyres_out_max, tyres_out)
            # Quadros seguidos fora da pista são um corte só
            if tyres_out >= INVALIDATING_TYRES_OUT and (
                    not self._lap_cuts
                    or abs(state.distance_traveled - self._lap_cuts[-1]) > 50.0):
                self._lap_cuts.append(round(state.distance_traveled, 1))
        if getattr(state, "penalty_time", 0.0) > 0.0:
            self._lap_had_penalty = True


        # --- Live Delta Calculation ---
        best_ghost_t = reference_ghost.get("telemetry", {})
        best_times = best_ghost_t.get("times", [])
        best_distances = best_ghost_t.get("distance", [])
        
        # O delta só existe onde a referência TEM dado. Fora da faixa de
        # distância que ela cobre, extrapolar produzia números absurdos
        # (dezenas de segundos): bastava a referência ser uma volta parcial —
        # o app aberto no meio de uma volta, por exemplo — para o delta virar
        # "-51 s" no começo da volta seguinte.
        ref_covers_here = (
            bool(best_distances)
            and best_distances[0] <= state.distance_traveled <= best_distances[-1]
        )
        # Posição zero é o jogo que ainda não a publicou; negativa é o trecho
        # entre a linha de chegada e o zero da pista, e vale.

        if (best_times and best_distances and len(best_times) == len(best_distances)
                and state.distance_traveled != 0 and time_sec > 0 and ref_covers_here):
            idx = bisect.bisect_left(best_distances, state.distance_traveled)

            if idx == 0:
                ref_time = best_times[0]
            elif idx >= len(best_distances):
                ref_time = best_times[-1]
            else:
                d0 = best_distances[idx-1]
                d1 = best_distances[idx]
                t0 = best_times[idx-1]
                t1 = best_times[idx]
                
                if d1 == d0:
                    ref_time = t0
                else:
                    ratio = (state.distance_traveled - d0) / (d1 - d0)
                    ref_time = t0 + ratio * (t1 - t0)
            
            # Subtrai o tempo atual pelo tempo do fantasma NA MESMA DISTÂNCIA
            state.delta_time = round(time_sec - ref_time, 3)
        
        # 1. Checa mudança de setor
        if state.sector_index != self._last_sector_index:
            closed_sector = self._last_sector_index
            if closed_sector == 0:
                self._current_sector_0_ms = time_ms
                self.current_sector_times[0] = self._current_sector_0_ms
            elif closed_sector == 1 and self._current_sector_0_ms > 0:
                # Sem o S1 (app aberto no meio do setor 2) não há o que
                # descontar: o "S2" sairia com o tempo da volta até ali.
                self._current_sector_1_ms = max(0, time_ms - self._current_sector_0_ms)
                self.current_sector_times[1] = self._current_sector_1_ms

            # Voltar para trás (teleporte ao box, restart) não FECHA setor
            if state.sector_index == closed_sector + 1:
                self._update_ideal_lap(state, closed_sector,
                                       self.current_sector_times[closed_sector])
            self._last_sector_index = state.sector_index

        # Deltas de setor no estado: setor ainda não fechado fica 0.0. O
        # engenheiro de pista lê daqui para comentar o setor assim que ele
        # fecha, sem ter que reimplementar a seleção de referência.
        #
        # S1 e S2 fecham DENTRO da volta, então saem de current_sector_times.
        # O S3 só existe depois do tempo oficial chegar — e nesse momento a
        # volta nova já começou e current_sector_times foi zerado. Por isso o
        # S3 vem do último fechamento, que é o único lugar onde ele existe.
        for i in range(3):
            fonte = (self.current_sector_times if i < 2
                     else self.last_completed_sector_times)
            feito = fonte[i] if i < len(fonte) else 0
            ref = self.current_reference_sector_ms[i] if i < len(
                self.current_reference_sector_ms) else 0
            delta = (feito - ref) / 1000.0 if feito > 0 and ref > 0 else 0.0
            setattr(state, f"s{i + 1}_delta", round(delta, 3))
        self._last_deltas = (state.delta_time, state.s1_delta,
                             state.s2_delta, state.s3_delta)

        # 2. Checa Fim da Volta
        #
        # Um cruzamento de linha no AC dá DOIS sinais em quadros diferentes: o
        # cronômetro da volta zera imediatamente e o iLastTime (tempo oficial)
        # só aparece algumas dezenas de milissegundos depois. Tratar os dois
        # como fim de volta fechava a volta duas vezes — a segunda com meia
        # dúzia de pontos, que entrava no histórico e virava ghost de
        # referência, jogando o delta para dezenas de segundos.
        #
        # Por isso o fechamento é em duas etapas: no primeiro sinal a volta é
        # separada e a nova começa limpa; a finalização (S3, tempo, gravação)
        # espera o tempo oficial chegar.
        if crossed_line:
            self._begin_lap_close(state)

        if self._pending_lap is not None:
            self._pending_lap["frames"] += 1
            if new_lap_time:
                # Tempo oficial chegou: finaliza com o número certo
                self._finish_lap_close(state, state.last_time)
            elif self._pending_lap["frames"] >= LAP_TIME_WAIT_FRAMES:
                # O jogo não publicou tempo novo: volta abortada ou reiniciada.
                # `state.last_time` aqui é o da volta ANTERIOR — usá-lo dava a
                # uma volta interrompida o tempo de outra, e ela podia até
                # virar referência.
                self._finish_lap_close(state, self._repeated_official_time(state))
        elif self._fuel_at_lap_start < 0 and state.fuel > 0:
            # Initialize on first valid frame
            self._fuel_at_lap_start = state.fuel

        self._last_lap_number = state.lap_number

        # Grava dados da telemetria da volta atual
        lap = self.current_lap_data
        if (lap["times"] and lap["times"][-1] == time_sec
                and lap["distance"][-1] == state.distance_traveled):
            # Carro parado no box com o cronômetro zerado (ou o mesmo quadro do
            # jogo lido duas vezes): não há ponto novo a guardar.
            return
        if len(lap["times"]) >= MAX_LAP_SAMPLES:
            # Parado na pista com o cronômetro correndo a volta cresceria sem
            # fim. Metade das amostras mantém o traçado inteiro.
            for canal, valores in lap.items():
                lap[canal] = valores[::2]
        lap["times"].append(time_sec)
        lap["distance"].append(state.distance_traveled)
        lap["speed"].append(state.speed_kmh)
        lap["gas"].append(state.gas)
        lap["brake"].append(state.brake)
        lap["sector"].append(state.sector_index)
        lap["rpm"].append(state.rpm)
        # Bruto do jogo (0 = ré, 1 = neutro, 2 = primeira). O engenheiro usa
        # este canal para comparar a marcha do ápice com a da referência.
        lap["gear"].append(state.gear)
        lap["steer"].append(state.steer_angle)
        lap["delta"].append(state.delta_time)
        lap["car_x"].append(state.car_x)
        lap["car_z"].append(state.car_z)
        lap["abs_intervention"].append(state.abs_intervention)
        lap["tc_intervention"].append(state.tc_intervention)
        # `g_lat` detecta curva em pista sem mapeamento manual (|G lat| > 0.4g);
        # com `g_lon` ele fecha o círculo de aderência e vai para o MoTeC.
        lap["g_lat"].append(state.g_lat)
        lap["g_lon"].append(state.g_lon)
        lap["clutch"].append(state.clutch)
        # Combustível e pneus: é deles que sai a análise de stint. Sem estes
        # canais ela não tinha o que medir em volta nenhuma.
        lap["fuel"].append(state.fuel)
        for i, (k_wear, k_temp, k_press) in enumerate(_TYRE_KEYS):
            lap[k_wear].append(state.tyre_wear[i])
            lap[k_temp].append(state.tyre_temp[i])
            lap[k_press].append(state.tyre_pressure[i])

    def _lap_distance(self, state: TelemetryState, time_sec: float,
                      new_lap: bool) -> float:
        """
        Metros percorridos NESTA volta, sem salto no meio dela.

        O jogo tem duas marcas independentes: a linha de chegada, que zera o
        cronômetro, e o ponto zero da pista (o começo da linha da IA), que zera
        a posição. Elas ficam a alguns metros uma da outra. Usada crua, a
        posição pulava de 4.309 para 0 dentro da volta: a gravação não ia "de
        linha a linha", e nenhuma volta virava referência — nem na centésima.

        Aqui a volta anda sempre para a frente. Conforme a pista, ela vai de
        -20 m a 4.289 m ou de 20 m a 4.329 m, e o mesmo metro é sempre o mesmo
        lugar.
        """
        raw = float(state.distance_traveled or 0.0)
        length = float(getattr(state, "track_length", 0.0) or 0.0)
        if length <= 0:
            return raw
        if new_lap or self._last_track_m is None:
            # Do fim da pista, com o cronômetro no começo: falta passar o zero.
            # Com o cronômetro adiantado é o app que abriu no meio da volta.
            at_start = new_lap or time_sec < 2.0
            self._lap_turns = -1 if at_start and length / 2.0 < raw <= length else 0
        else:
            step = raw - self._last_track_m
            if abs(step) > length / 2.0 and length - abs(step) <= MAX_SEAM_STEP_M:
                self._lap_turns += 1 if step < 0 else -1
        self._last_track_m = raw
        return raw + self._lap_turns * length

    def _return_samples_to_closed_lap(self) -> None:
        """Devolve à volta que fechou o que foi gravado antes do cronômetro zerar."""
        if self._pending_lap is not None:
            for canal, valores in self._pending_lap["data"].items():
                valores.extend(self.current_lap_data[canal])
        self.current_lap_data = {canal: [] for canal in LAP_CHANNELS}

    def reference_hint(self) -> str:
        """
        O que falta para existir uma referência, em poucas palavras.

        Aparece no overlay no lugar do tempo: "sem referência" sozinho deixava o
        piloto dando volta sem saber se aquilo ia funcionar. Curto de propósito:
        mais que umas vinte letras passam por cima do delta.
        """
        times = self.current_lap_data["times"]
        # Volta que saiu do box, ou que o app pegou no meio
        if self._lap_touched_pits or (times and times[0] > 2.0):
            return "próxima volta conta"
        return "feche esta volta"

    def _detect_new_session(self, state: TelemetryState) -> bool:
        """
        Começou uma sessão nova sem o app ter sido reiniciado?

        Um fim de semana de corrida é Treino 1, Treino 2, Treino 3,
        classificação e corrida — cinco sessões na MESMA pista, com o MESMO
        carro, muitas vezes sem fechar o jogo. Sem detectar isso, as voltas das
        cinco caíam todas no mesmo balaio: o histórico da tela crescia sem
        parar, "melhor volta da sessão" era a melhor do fim de semana inteiro,
        e no catálogo não havia como dizer "as voltas da classificação".

        Três sinais, porque nenhum sozinho cobre tudo:

        * o TIPO mudou (treino -> classificação -> corrida);
        * o contador de voltas do jogo voltou para trás (é o que acontece de
          Treino 1 para Treino 2, em que o tipo continua "Practice");
        * o número de voltas completadas caiu.

        Trocar de pista ou de carro também começa sessão nova, mas isso é
        tratado em `auto_load_ghosts`, que é chamado pela interface nesse caso.
        """
        tipo = (getattr(state, "session_type", "") or "").strip()
        lap = int(getattr(state, "lap_number", 0) or 0)
        done = int(getattr(state, "completed_laps", 0) or 0)

        if not self._seen_first_frame:
            self.session_type = tipo
            self._session_last_lap = lap
            self._session_last_done = done
            return False

        anterior_lap = getattr(self, "_session_last_lap", lap)
        anterior_done = getattr(self, "_session_last_done", done)
        self._session_last_lap = lap
        self._session_last_done = done

        mudou_tipo = bool(tipo) and bool(self.session_type) and tipo != self.session_type
        # Voltar mais de uma volta para trás não acontece andando; só numa
        # sessão nova ou num restart.
        voltou_contador = anterior_lap - lap >= 1 and lap <= 1
        caiu_completadas = done < anterior_done

        if not (mudou_tipo or voltou_contador or caiu_completadas):
            self.session_type = tipo or self.session_type
            return False

        self.start_new_session(tipo)
        return True

    def start_new_session(self, session_type: str = "") -> None:
        """
        Começa uma sessão: id novo, histórico limpo, melhor da sessão zerada.

        O Personal Best e a volta ideal NÃO são zerados — eles são do conjunto
        pista/carro e valem para o fim de semana inteiro. Quem zera é a melhor
        volta *da sessão*, que é o que o piloto compara com o que está fazendo
        agora.
        """
        self.flush_ideal_lap()
        self.session_id = datetime.now().strftime("%Y%m%d-%H%M%S")
        self.session_index += 1
        if session_type:
            self.session_type = session_type
        self.historic_laps = []
        self.completed_laps = []
        self.session_best_lap_ghost = self._empty_ghost()
        self.provisional_lap_ghost = self._empty_ghost()
        self.ghosts_revision += 1

        # Estado de fechamento de volta: uma volta pela metade não atravessa
        # a fronteira entre duas sessões.
        self._pending_lap = None
        self.reset_current_lap()
        self._frames_since_line = SAME_CROSSING_FRAMES
        self._last_track_m = None
        self._current_sector_0_ms = 0
        self._current_sector_1_ms = 0
        self._last_sector_index = 0
        self._lap_tyres_out_max = 0
        self._lap_had_penalty = False
        self._lap_cuts = []
        self._lap_touched_pits = False
        self._fuel_at_lap_start = -1.0
        self._fuel_consumption_history = []
        self.avg_fuel_per_lap = 0.0
        self.last_completed_sector_times = [0, 0, 0]
        self.last_completed_lap_time_str = ""
        print(f"[SessionManager] Sessão nova detectada"
              f"{f' ({self.session_type})' if self.session_type else ''}: "
              f"histórico da tela zerado, catálogo preservado.")

    def _begin_lap_close(self, state: TelemetryState):
        """
        Primeira etapa do fim de volta: separa a volta que fechou e começa a
        nova do zero AGORA, para que nenhum ponto da volta nova seja gravado
        na antiga (e vice-versa).
        """
        # --- Consumo de combustível da volta que fechou ---
        if self._fuel_at_lap_start >= 0 and state.fuel >= 0:
            consumed = self._fuel_at_lap_start - state.fuel
            if 0.0 < consumed < 10.0:   # sanity check
                self._fuel_consumption_history.append(consumed)
                self._fuel_consumption_history = self._fuel_consumption_history[-5:]
                self.avg_fuel_per_lap = (sum(self._fuel_consumption_history)
                                         / len(self._fuel_consumption_history))

        self._pending_lap = {
            "data": self.current_lap_data,
            "sector_times": list(self.current_sector_times),
            "sector_0_ms": self._current_sector_0_ms,
            "sector_1_ms": self._current_sector_1_ms,
            # O número da volta que fechou é o do quadro ANTERIOR: neste o jogo
            # já está contando a volta nova
            "lap_number": self._last_lap_number or getattr(state, "lap_number", 0),
            "frames": 0,
            # O contador do jogo andou para a FRENTE? Só acontece em volta
            # completada; restart volta ou fica onde estava.
            "counter_advanced": (self._last_lap_number > 0
                                 and state.lap_number == self._last_lap_number + 1),
            # A validade tem que ser fotografada AQUI: a volta nova já começa
            # a acumular rodas fora no quadro seguinte, e o tempo oficial (que
            # é quem finaliza a volta antiga) só chega dezenas de ms depois.
            "tyres_out_max": self._lap_tyres_out_max,
            "had_penalty": self._lap_had_penalty,
            "touched_pits": self._lap_touched_pits,
            "cuts": self._lap_cuts,
        }

        self._frames_since_line = 0
        self.reset_current_lap()
        self._last_sector_index = state.sector_index
        self._current_sector_0_ms = 0
        self._current_sector_1_ms = 0
        self._fuel_at_lap_start = state.fuel
        self._lap_tyres_out_max = 0
        self._lap_had_penalty = False
        self._lap_cuts = []
        # A volta nova já começa "no box" se o carro ainda está no pit lane:
        # é o caso da volta de saída, que não pode virar referência.
        self._lap_touched_pits = bool(state.in_pit or state.in_pit_lane)

    def _repeated_official_time(self, state: TelemetryState) -> str:
        """
        Tempo da volta pendente quando o jogo não publicou um tempo NOVO.

        Quase sempre "" (volta abortada). A exceção é repetir o tempo da volta
        anterior no milésimo: o iLastTime não muda e parece que nada chegou.
        Só vale quando o jogo contou a volta E o cronômetro do último quadro
        bate com esse tempo.
        """
        pending = self._pending_lap or {}
        times = (pending.get("data") or {}).get("times") or []
        oficial_s = parse_lap_time_ms(state.last_time) / 1000.0
        if (pending.get("counter_advanced") and times and oficial_s > 0
                and 0.0 <= oficial_s - times[-1] <= SAME_LAP_TIME_TOLERANCE_S):
            return state.last_time
        return ""

    def _finish_lap_close(self, state: TelemetryState, lap_time_str: str):
        """
        Segunda etapa: com o tempo oficial em mão, fecha o S3, alimenta a volta
        ideal, grava a volta e atualiza os ghosts.
        """
        pending = self._pending_lap
        self._pending_lap = None
        if pending is None:
            return

        lap_data = pending["data"]
        sector_times = list(pending["sector_times"])

        lap_ms = parse_lap_time_ms(lap_time_str)
        if pending["sector_0_ms"] > 0 and pending["sector_1_ms"] > 0 and lap_ms > 0:
            sector_times[2] = lap_ms - pending["sector_0_ms"] - pending["sector_1_ms"]

        # Snapshot para a UI ler depois
        self.last_completed_sector_times = list(sector_times)
        self.last_completed_lap_time_str = lap_time_str

        valid = (pending.get("tyres_out_max", 0) < INVALIDATING_TYRES_OUT
                 and not pending.get("had_penalty", False))

        self._update_ideal_lap(state, 2, sector_times[2], lap_data=lap_data,
                               valid=valid,
                               pit_lap=pending.get("touched_pits", False))

        self.save_lap(state, lap_time_str=lap_time_str, lap_data=lap_data,
                      sector_times=sector_times, lap_number=pending["lap_number"],
                      valid=valid, pit_lap=pending.get("touched_pits", False),
                      cuts=pending.get("cuts"))

        if lap_time_str not in ("", "--:--.---"):
            self._last_time = lap_time_str

    # -----------------------------------------------------------------------
    # Volta ideal: os melhores setores costurados
    # -----------------------------------------------------------------------

    def _ideal_for(self, track: str, car: str) -> dict:
        """
        Volta ideal da combinação, em memória.

        O disco é lido uma vez por pista/carro. Reler e descomprimir o arquivo a
        cada setor fechado acontecia na thread da interface, com o carro andando.
        """
        if self._ideal_key != (track, car):
            self.flush_ideal_lap()
            loaded = _read_ideal_ghost(self.library.folder_for(track, car))
            ok = (isinstance(loaded, dict) and isinstance(loaded.get("metadata"), dict)
                  and isinstance(loaded.get("telemetry"), dict))
            self.ideal_lap_ghost = loaded if ok else self._empty_ghost()
            self._ideal_key = (track, car)
            self.ghosts_revision += 1
        return self.ideal_lap_ghost

    def flush_ideal_lap(self) -> None:
        """
        Grava a volta ideal se ela mudou desde a última gravação.

        Os setores 1 e 2 fecham no meio da volta e só marcam a pendência; o
        arquivo é escrito quando a volta é salva, na troca de sessão e ao fechar
        o app.
        """
        if not self._ideal_dirty:
            return
        self._ideal_dirty = False
        folder = self.library.folder_for(*self._ideal_key)
        os.makedirs(folder, exist_ok=True)
        _write_ideal_ghost(folder, self.ideal_lap_ghost)

    def _update_ideal_lap(self, state: TelemetryState, closed_sector: int,
                          new_sector_time_ms: int, lap_data: dict = None,
                          valid: bool = None, pit_lap: bool = None):
        """
        Troca o trecho da volta ideal se este setor foi o melhor até agora.

        `valid` e `pit_lap` são os da volta que fechou. No meio da volta (S1 e
        S2) eles saem do que foi visto até aqui: setor feito cortando a pista ou
        saindo do box não é tempo que se consiga repetir.
        """
        if closed_sector not in (0, 1, 2) or new_sector_time_ms <= 0:
            return
        if valid is None:
            valid = (self._lap_tyres_out_max < INVALIDATING_TYRES_OUT
                     and not self._lap_had_penalty)
        if pit_lap is None:
            pit_lap = self._lap_touched_pits
        if not valid or pit_lap:
            return

        track, car = self._clean_folder_names(state.track_name.strip(), state.car_name.strip())
        if not self._is_identified(track, car):
            return

        ideal = self._ideal_for(track, car)
        st = list(ideal["metadata"].get("sector_times_ms") or [])[:3]
        st += [0] * (3 - len(st))
        if st[closed_sector] and new_sector_time_ms >= st[closed_sector]:
            return

        piece = _sector_piece(lap_data if lap_data is not None else self.current_lap_data,
                              closed_sector, new_sector_time_ms)
        if piece is None:
            return      # app aberto no meio do setor: o tempo vale, o traçado não

        print(f"NOVO THEORETICAL BEST para Setor {closed_sector}: {new_sector_time_ms}ms")
        st[closed_sector] = new_sector_time_ms

        # Só o trecho novo precisa ser arredondado: os outros já foram
        pieces = {s: _sector_piece(ideal["telemetry"], s) for s in range(3)}
        pieces[closed_sector] = compact_telemetry(piece)

        meta = dict(ideal["metadata"])
        meta.update({
            "track": track, "car": car,
            "sector_times_ms": st,
            "timestamp": datetime.now().isoformat(),
            "lap_time_str": _ideal_time_str(st, getattr(state, "sector_count", 3)),
        })
        # Dicionário novo, e não o antigo alterado: quem guardou a referência
        # (o cache da interface) continua com uma volta coerente em mãos.
        self.ideal_lap_ghost = {"metadata": meta,
                                "telemetry": _stitch_sectors(pieces, st)}
        self.ghosts_revision += 1
        self._ideal_dirty = True

    def save_lap(self, state: TelemetryState, manual=False, lap_time_str: str = None,
                 lap_data: dict = None, sector_times: list = None,
                 lap_number: int = None, valid: bool = True,
                 pit_lap: bool = False, cuts: list = None):
        """
        Grava uma volta no catálogo e atualiza histórico e ghosts.

        Devolve o `LapRecord` gravado, ou None se a volta foi descartada.

        Os parâmetros opcionais existem para o fim de volta em duas etapas: a
        volta que fechou não é mais `current_lap_data` quando o tempo oficial
        chega, e o número dela é o do quadro anterior ao cruzamento.

        `valid` é a volta limpa (sem corte de pista nem penalidade) e `pit_lap`
        diz se ela passou pelo pit lane. Volta inválida ou de box é gravada e
        listada normalmente — ela só não pode virar Personal Best, referência,
        nem material de análise para o coach. `cuts` são os metros em que ela
        saiu da pista: só as curvas desses trechos deixam de ensinar.
        """
        if lap_data is None:
            lap_data = self.current_lap_data
        if sector_times is None:
            sector_times = self.current_sector_times
        if len(lap_data["times"]) == 0:
            return None
        self.flush_ideal_lap()
        track, car = self._clean_folder_names(state.track_name.strip(), state.car_name.strip())
        if not self._is_identified(track, car):
            print("[SessionManager] Volta descartada: pista/carro ainda não identificados "
                  f"({track} / {car}).")
            return None

        if not _is_plausible_lap(lap_data):
            # Um punhado de quadros não é uma volta. Antes isso ia para o disco
            # "para não perder nada" — e cada saída de box, teleporte e ESC
            # deixava um arquivo que era relido em toda sessão seguinte. Uma
            # volta manual é a exceção: se você clicou em salvar, você quis.
            if not manual:
                print(f"[SessionManager] Volta curta demais "
                      f"({len(lap_data['times'])} pontos): descartada.")
                return None

        if lap_time_str is None:
            lap_time_str = state.last_time if not manual else state.current_time
        if lap_number is None:
            lap_number = getattr(state, "lap_number", len(self.historic_laps) + 1)

        full_lap = covers_full_lap(lap_data, getattr(state, "track_length", 0.0))

        record = self.library.save_lap(
            track, car,
            telemetry=lap_data,
            lap_time_str=lap_time_str,
            sector_times_ms=list(sector_times),
            lap_number=lap_number,
            session_id=self.session_id,
            session_type=self.session_type,
            full_lap=full_lap,
            valid=valid,
            pit_lap=pit_lap,
            manual=manual,
            extra_metadata={"track_length": getattr(state, "track_length", 0.0),
                            "session_type": self.session_type,
                            # Sem o giro máximo do carro não há como julgar
                            # depois se uma troca de marcha foi cedo demais
                            "max_rpm": float(getattr(state, "max_rpm", 0.0) or 0.0)},
        )
        if record is None:
            return None
        self.laps_recorded += 1

        self.historic_laps.append({
            "lap_number": lap_number,
            "s1": ms_to_str(sector_times[0]),
            "s2": ms_to_str(sector_times[1]),
            "s3": ms_to_str(sector_times[2]),
            "total_time": lap_time_str,
            "valid": valid,
            "pit_lap": pit_lap,
        })

        # A telemetria NÃO fica aqui: o catálogo a devolve sob demanda, com
        # cache. Guardar os 5.000 pontos de cada volta da sessão custava
        # dezenas de MB e era relido do disco a cada nova sessão.
        self.completed_laps.append({
            "lap_number": lap_number,
            "lap_time_str": lap_time_str,
            "valid": valid,
            "pit_lap": pit_lap,
            "cuts": list(cuts or []),
            "record": record,
            "metadata": {
                "track": track, "car": car,
                "lap_time_str": lap_time_str,
                "sector_times_ms": list(sector_times),
                "timestamp": record.timestamp,
                "manual_save": manual,
                "full_lap": full_lap,
                "valid": valid,
                "pit_lap": pit_lap,
                "lap_id": record.lap_id,
            },
        })

        # Session Best e Personal Best: tempo ilegível conta como "infinito",
        # para nunca ganhar a comparação. Só volta com tempo de verdade
        # (>30 s, evita lapsos e saída de box), telemetria INTEIRA (senão o
        # delta não tem com o que comparar) e LIMPA pode virar referência.
        current_lap_ms = parse_lap_time_ms(lap_time_str) or 9999999
        is_reference_material = (current_lap_ms > 30000 and full_lap
                                 and valid and not pit_lap)

        if is_reference_material:
            # Cópia rasa basta: a lista de pontos de uma volta fechada não muda
            # mais. Só a gravação manual pega a volta AINDA em andamento, e aí
            # os canais precisam parar de crescer aqui dentro.
            telemetry = ({c: list(v) for c, v in lap_data.items()}
                         if lap_data is self.current_lap_data else lap_data)
            meta = self.completed_laps[-1]["metadata"]
            ghost = {"metadata": dict(meta), "telemetry": telemetry}

            session_best_str = self.session_best_lap_ghost["metadata"].get("lap_time_str", "")
            session_best_ms = ((parse_lap_time_ms(session_best_str) or 9999999)
                               if session_best_str else 9999999)
            if current_lap_ms < session_best_ms:
                self.session_best_lap_ghost = ghost
                self.ghosts_revision += 1

            # O Personal Best deixou de ser um arquivo sobrescrito: ele é a
            # volta mais rápida DO CATÁLOGO. Bater o recorde não apaga mais o
            # anterior — ele continua na lista e pode voltar a ser referência.
            pb_str = self.best_lap_ghost["metadata"].get("lap_time_str", "")
            pb_ms = (parse_lap_time_ms(pb_str) or 9999999) if pb_str else 9999999
            if current_lap_ms < pb_ms:
                self._best_time = state.best_time
                self.last_pb_record = record
                self.best_lap_ghost = {"metadata": dict(meta),
                                       "telemetry": telemetry}
                self.ghosts_revision += 1
        elif full_lap and not pit_lap and 30000 < current_lap_ms < 9999999:
            antes = parse_lap_time_ms(
                self.provisional_lap_ghost["metadata"].get("lap_time_str", ""))
            if antes <= 0 or current_lap_ms < antes:
                meta = dict(self.completed_laps[-1]["metadata"], provisional=True)
                self.provisional_lap_ghost = {"metadata": meta,
                                              "telemetry": lap_data}
                self.ghosts_revision += 1

        if not is_reference_material and not manual:
            # Sem isto, "por que essa volta não valeu?" não tinha resposta em
            # lugar nenhum: ela aparecia na tabela como as outras.
            motivo = self._why_not_reference(current_lap_ms, full_lap, valid,
                                             pit_lap, cuts, lap_data)
            self.historic_laps[-1]["why_not"] = motivo
            print(f"[SessionManager] Volta {lap_number} ({lap_time_str or 'sem tempo'}) "
                  f"não serve de referência: {motivo}")
        return record

    @staticmethod
    def _why_not_reference(lap_ms: int, full_lap: bool, valid: bool,
                           pit_lap: bool, cuts: list, lap_data: dict) -> str:
        if pit_lap:
            return "passou pelo box."
        if not full_lap:
            d = lap_data.get("distance") or [0.0]
            return f"incompleta, gravada de {d[0]:.0f} m a {d[-1]:.0f} m."
        if not valid:
            onde = ", ".join(f"{m:.0f} m" for m in (cuts or [])[:5])
            return ("saiu da pista" + (f" em {onde}" if onde else " ou tomou penalidade")
                    + ". Vale como provisória até haver uma limpa.")
        return ("o jogo não informou o tempo." if lap_ms >= 9999999
                else "menos de 30 segundos.")

    # -----------------------------------------------------------------------
    # Catálogo: acesso às voltas gravadas
    # -----------------------------------------------------------------------

    @property
    def track_car(self):
        """`(pista, carro)` já limpos da sessão atual, ou `("", "")`."""
        return self._track_car

    @property
    def current_track(self) -> str:
        return self._track_car[0]

    @property
    def current_car(self) -> str:
        return self._track_car[1]

    def telemetry_for(self, entry) -> dict:
        """
        Telemetria de uma volta do histórico ou do catálogo.

        Aceita tanto um item de `completed_laps` quanto um `LapRecord` direto.
        Devolve `{}` quando a volta não existe mais em disco — quem chama
        desenha um gráfico vazio em vez de estourar.
        """
        record = entry.get("record") if isinstance(entry, dict) else entry
        if not isinstance(record, LapRecord):
            # Item antigo que ainda carrega a telemetria embutida
            if isinstance(entry, dict) and isinstance(entry.get("telemetry"), dict):
                return entry["telemetry"]
            return {}
        track, car = self._track_car if self._track_car[0] else (record.track, record.car)
        return self.library.load_telemetry(track, car, record) or {}

    def ghost_for_lap_id(self, lap_id: str) -> dict:
        """
        Ghost completo de uma volta do catálogo, pelo id.

        É o que faz o seletor de referência conseguir apontar para QUALQUER
        volta gravada — inclusive de outro dia — e não só para os três ghosts
        fixos que o app mantinha em memória.
        """
        track, car = self._track_car
        if not track:
            return self._empty_ghost()
        record = self.library.find(track, car, lap_id)
        if record is None:
            return self._empty_ghost()
        return self.library.load_ghost(track, car, record) or self._empty_ghost()

    def saved_laps(self, *, only_reference_material: bool = False):
        """Índice de voltas gravadas para a pista/carro atuais."""
        track, car = self._track_car
        if not track:
            return []
        return self.library.records(track, car,
                                    only_full=only_reference_material,
                                    only_valid=only_reference_material)

    # -----------------------------------------------------------------------
    # Carga ao entrar na pista
    # -----------------------------------------------------------------------

    def auto_load_ghosts(self, state: TelemetryState):
        """
        Prepara a sessão para uma pista/carro: catálogo, Personal Best e volta ideal.

        O que mudou em relação às versões anteriores: aqui não se lê mais a
        telemetria de todas as voltas já gravadas. Lê-se o índice (alguns KB) e
        a telemetria de UMA volta — o Personal Best. Com 200 voltas em disco a
        diferença é entre travar segundos ao entrar na pista e não travar.
        """
        track, car = self._clean_folder_names(state.track_name.strip(), state.car_name.strip())
        if not self._is_identified(track, car):
            return False

        if self._track_car != (track, car):
            self._track_car = (track, car)
            # Trocar de pista ou de carro é outra sessão: as voltas de uma não
            # se misturam com as da outra no catálogo nem no histórico da tela.
            # É o mesmo caminho da troca de sessão dentro do fim de semana.
            self.start_new_session(getattr(state, "session_type", "") or "")

        self._import_legacy_best_lap(track, car, state)

        loaded = False

        # --- Personal Best: a volta mais rápida do catálogo ---
        pb_record = self.library.personal_best(track, car)
        pb_ghost = (self.library.load_ghost(track, car, pb_record)
                    if pb_record is not None else None)
        # Um PB gravado por versão anterior pode conter uma volta pela metade
        # (o app tinha sido aberto no meio de uma volta). Como referência ela
        # não serve: recusar aqui é o que faz o app se curar sozinho na próxima
        # volta boa, em vez de mostrar delta sem sentido para sempre.
        if (pb_ghost is not None and pb_ghost["telemetry"].get("distance")
                and not covers_full_lap(pb_ghost["telemetry"],
                                        getattr(state, "track_length", 0.0))):
            print("[SessionManager] Personal Best em disco cobre só parte da volta: "
                  "descartado (a próxima volta completa toma o lugar).")
            pb_ghost = None
        if pb_ghost is not None:
            self.best_lap_ghost = pb_ghost
            self._best_time = pb_ghost["metadata"].get("lap_time_str", "")
            loaded = True
        else:
            self.best_lap_ghost = self._empty_ghost()

        # --- Volta ideal: sintética (melhores setores costurados) ---
        # Não é uma volta que alguém deu, então não entra no catálogo: continua
        # no arquivo próprio dela.
        ideal = self._ideal_for(track, car)
        if ideal["telemetry"].get("times"):
            meta = ideal["metadata"]
            meta["lap_time_str"] = _ideal_time_str(
                list(meta.get("sector_times_ms") or [0, 0, 0]),
                getattr(state, "sector_count", 3))
            loaded = True

        self.ghosts_revision += 1
        n = len(self.library.records(track, car))
        if n:
            print(f"[SessionManager] {track} / {car}: {n} volta(s) no catálogo.")
        return loaded

    def _import_legacy_best_lap(self, track: str, car: str,
                                state: TelemetryState) -> None:
        """
        Traz o `best_lap_ghost.json` das versões anteriores para o catálogo.

        Antes o Personal Best era um arquivo único, sobrescrito a cada recorde.
        Agora ele é derivado do catálogo — então a volta que estava naquele
        arquivo precisa entrar no catálogo, senão quem atualiza o app perde o
        próprio recorde. Entra fixada com alfinete, para a retenção nunca comê-la.

        Roda uma vez: depois de importado, o arquivo antigo vira
        `best_lap_ghost.json.imported` e sai do caminho.
        """
        legacy_path = os.path.join(self.library.folder_for(track, car),
                                   "best_lap_ghost.json")
        if not os.path.exists(legacy_path):
            return
        data = _read_json_safe(legacy_path)
        if data is None or "telemetry" not in data:
            # _read_json_safe já isolou o arquivo como .corrupt
            return

        meta = data.get("metadata", {}) or {}
        telemetry = data["telemetry"]
        record = self.library.save_lap(
            track, car,
            telemetry=telemetry,
            lap_time_str=meta.get("lap_time_str", "") or "",
            sector_times_ms=list(meta.get("sector_times_ms", [0, 0, 0]))[:3],
            lap_number=int(meta.get("lap_number", 0) or 0),
            session_id=meta.get("timestamp", "")[:10] or "importado",
            full_lap=covers_full_lap(telemetry, getattr(state, "track_length", 0.0)),
            valid=True,
            manual=False,
            # Preserva a data original, para a volta não parecer de hoje
            extra_metadata=({"timestamp": meta["timestamp"]}
                            if meta.get("timestamp") else None),
        )
        if record is None:
            return
        self.library.set_pinned(track, car, record.lap_id, True)
        print("[SessionManager] Personal Best da versão anterior importado "
              f"para o catálogo ({record.lap_time_str or 'sem tempo'}).")
        try:
            os.replace(legacy_path, f"{legacy_path}.imported")
        except OSError as e:
            print(f"[SessionManager] PB antigo importado, mas não consegui "
                  f"renomear o arquivo original: {e}")

    def get_corner_bests_summary(self, track: str = "", car: str = "",
                                 corners: Optional[List] = None,
                                 track_length: float = 0.0,
                                 signature: str = ""):
        """
        Resumo da Volta Ideal Teórica por Trechos para a pista e o carro.

        `corners` e `track_length` não são enfeite: sem eles não há como saber
        quanto o PB perdeu em cada curva, e o resumo volta sem tempo ideal
        (ver `calculate_corner_bests_summary`). O PB sai do próprio catálogo.
        """
        trk = track or self.current_track
        cr = car or self.current_car
        if not trk or not cr:
            return None
        return self.corner_store.get_summary(
            trk, cr, signature=signature,
            corners=corners, track_length=track_length)

