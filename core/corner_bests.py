"""
core/corner_bests.py — A melhor passagem de cada curva, guardada
=================================================================

O coach ([core/live_coach.py](core/live_coach.py)) mira, em cada curva, na
melhor passagem que ele conhece daquele trecho. O problema é que ele aprendia
isso do zero a cada sessão: na primeira volta do Treino 2 ele não sabia nada,
mesmo depois de um Treino 1 inteiro te observando — e precisava de duas voltas
só para reconstruir o que já tinha aprendido na véspera.

Este módulo guarda esse conhecimento entre sessões, num arquivo por
Pista/Carro. É pouca coisa (um punhado de números por curva), então ele
convive com o catálogo de voltas sem pesar:

    telemetry_data/<Pista>/<Carro>/corner_bests.json

Duas maneiras de encher esse arquivo:

* **Ao vivo**, volta a volta: quando você bate a sua melhor passagem numa
  curva, o número novo é gravado. É o caminho normal.
* **De uma vez** (`bootstrap`), varrendo as melhores voltas do catálogo. Serve
  para quem já tinha voltas gravadas antes desta versão — ou para quem apagou
  o arquivo. Custa ~110 ms para cinco voltas e acontece uma vez só.

**A assinatura do mapa de curvas é gravada junto**, e o arquivo é descartado se
a geometria dela mudar. Um mapa detectado automaticamente pode ser refeito com outro número
de curvas — e aí a "curva 5" de ontem não é a curva 5 de hoje. Comparar os
dois seria pior que não comparar nada.
"""

from __future__ import annotations

import dataclasses
import json
import os
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from core import corner_analysis as ca
from core.lap_library import (LapLibrary, LapRecord, is_imported_id,
                              read_json_file, write_bytes_atomic)

#: Versão do formato. Arquivo de outra versão é descartado e refeito.
#: 2 -> o tempo da curva conta desde a freada (os da versão 1 são menores e
#:      ninguém os bateria nunca mais), e as medidas de pedal vão junto
SCHEMA_VERSION = 2

FILENAME = "corner_bests.json"

#: Quantas voltas do catálogo varrer no `bootstrap`. As mais rápidas primeiro:
#: a melhor passagem numa curva quase sempre está numa das melhores voltas, e
#: varrer o catálogo inteiro custaria segundos ao entrar na pista.
BOOTSTRAP_LAPS = 6


#: Medidas que passam direto de `CornerMetrics` para cá e de volta.
_PEDAL_FIELDS = ("brake_peak", "brake_release_s", "coast_s", "throttle_lift",
                 "exit_speed", "apex_gear")


@dataclasses.dataclass
class CornerBest:
    """A melhor passagem conhecida numa curva, e de onde ela veio."""
    index: int
    name: str = ""
    section_s: float = 0.0
    braking_point_m: Optional[float] = None
    v_min: Optional[float] = None
    v_min_m: Optional[float] = None
    throttle_point_m: Optional[float] = None
    brake_peak: Optional[float] = None
    brake_release_s: Optional[float] = None
    coast_s: Optional[float] = None
    throttle_lift: Optional[float] = None
    exit_speed: Optional[float] = None
    apex_gear: Optional[int] = None
    #: De que volta do catálogo veio (para o piloto poder ir olhar)
    lap_id: str = ""
    lap_time_str: str = ""
    timestamp: str = ""

    def to_metrics(self, corner: "ca.Corner") -> "ca.CornerMetrics":
        """
        Reconstrói as medidas no formato que a análise usa.

        `entry_time`/`exit_time` viram 0 e `section_s`: o coach só olha a
        DURAÇÃO do trecho, nunca o instante absoluto — que não faria sentido
        mesmo, vindo de outra volta.
        """
        m = ca.CornerMetrics(corner=corner)
        m.entry_time = 0.0
        m.exit_time = self.section_s
        m.braking_point_m = self.braking_point_m
        m.v_min = self.v_min
        m.v_min_m = self.v_min_m
        m.throttle_point_m = self.throttle_point_m
        for campo in _PEDAL_FIELDS:
            setattr(m, campo, getattr(self, campo))
        return m

    @classmethod
    def from_metrics(cls, metrics: "ca.CornerMetrics", *, lap_id: str = "",
                     lap_time_str: str = "",
                     timestamp: str = "") -> Optional["CornerBest"]:
        secao = metrics.section_time
        if secao is None or secao <= 0:
            return None
        corner = metrics.corner
        return cls(
            index=corner.index,
            name=corner.name or f"Curva {corner.index}",
            section_s=round(float(secao), 4),
            braking_point_m=_round_or_none(metrics.braking_point_m, 1),
            v_min=_round_or_none(metrics.v_min, 2),
            v_min_m=_round_or_none(metrics.v_min_m, 1),
            throttle_point_m=_round_or_none(metrics.throttle_point_m, 1),
            **{campo: getattr(metrics, campo) for campo in _PEDAL_FIELDS},
            lap_id=lap_id, lap_time_str=lap_time_str,
            timestamp=timestamp or datetime.now().isoformat(timespec="seconds"),
        )

    @classmethod
    def from_dict(cls, data: dict) -> Optional["CornerBest"]:
        known = set(cls.__dataclass_fields__)
        limpo = {k: v for k, v in data.items() if k in known}
        if "index" not in limpo:
            return None
        try:
            return cls(**limpo)
        except (TypeError, ValueError):
            return None

    def to_dict(self) -> dict:
        return dataclasses.asdict(self)


def _round_or_none(value, nd):
    return None if value is None else round(float(value), nd)


def format_lap_time(seconds: float) -> str:
    """
    Segundos -> `m:ss.mmm`. Zero ou negativo vira o mesmo `--:--.---` que os
    campos do resumo já usam quando não há tempo a mostrar.
    """
    if seconds <= 0:
        return "--:--.---"
    ms_total = int(round(seconds * 1000))
    m, resto = divmod(ms_total, 60000)
    s, ms = divmod(resto, 1000)
    return f"{m}:{s:02d}.{ms:03d}"


def map_signature(corners: List["ca.Corner"], source: str = "") -> str:
    """
    Identidade do mapa de curvas em uso.

    Se ela mudar, o que foi aprendido não vale mais: a curva 5 de um mapa
    detectado automaticamente pode virar a curva 4 no próximo, e o coach
    passaria a cobrar a freada da curva errada.
    """
    partes = [source or "?", str(len(corners or []))]
    for c in (corners or []):
        partes.append(f"{c.index}:{c.start:.4f}-{c.end:.4f}")
    return "|".join(partes)


def signature_geometry(signature: str) -> str:
    """
    A parte da assinatura que diz onde cada curva começa e termina, sem a
    origem do mapa.

    O que estraga uma comparação é a GEOMETRIA mudar: se a curva 5 passou a
    cobrir outro trecho, o número velho não vale mais. Já a origem ("manual"
    ou "auto") só conta de onde o mapa veio — um mapa detectado que depois foi
    confirmado à mão descreve as mesmas curvas, e jogar fora o que já tinha
    sido aprendido seria perda pura.
    """
    _origem, _, resto = (signature or "").partition("|")
    return resto


class CornerBestStore:
    """
    Lê e grava as melhores passagens por Pista/Carro.

    Sem estado próprio além de um cache do que foi lido: quem manda é o
    arquivo, e o coach recebe uma cópia para trabalhar.
    """

    def __init__(self, library: LapLibrary):
        self.library = library
        # Tempo de cada curva dentro do PB. Achar isso abre a telemetria da
        # volta e passa por todas as curvas; o resultado só muda se o PB ou o
        # mapa mudar, então basta lembrar o último.
        self._pb_key = None
        self._pb_times: Dict[int, float] = {}

    def path_for(self, track: str, car: str) -> str:
        return os.path.join(self.library.folder_for(track, car), FILENAME)

    # -- leitura -------------------------------------------------------------

    def _read(self, track: str, car: str):
        """
        Conteúdo cru do arquivo, já descartado o que é de outra versão.

        Devolve `(bests, vistas, assinatura_gravada)` ou `None` quando não há
        nada aproveitável. Quem chama decide o que fazer com a assinatura.
        """
        path = self.path_for(track, car)
        if not os.path.exists(path):
            return None
        data = read_json_file(path)
        if not isinstance(data, dict):
            return None
        if data.get("schema") != SCHEMA_VERSION:
            print("[CornerBests] Formato antigo: as melhores passagens serão refeitas.")
            return None

        bests: Dict[int, CornerBest] = {}
        for raw in data.get("corners", []):
            if not isinstance(raw, dict):
                continue
            best = CornerBest.from_dict(raw)
            if best is not None and best.section_s > 0:
                bests[best.index] = best
        vistas = [x for x in data.get("seen_laps", []) if isinstance(x, str)]

        # Volta importada já contou como do piloto, e as curvas dela ficaram
        # gravadas aqui como as melhores DELE. Saem, e o catálogo é relido para
        # achar a passagem do próprio piloto que elas tinham substituído.
        alheias = [i for i, b in bests.items() if is_imported_id(b.lap_id)]
        if alheias:
            for i in alheias:
                del bests[i]
            vistas = []
        return bests, vistas, str(data.get("map_signature") or "")

    def load(self, track: str, car: str,
             signature: str) -> Tuple[Dict[int, CornerBest], List[str]]:
        """
        `(melhores_por_curva, ids_das_voltas_já_vistas)`.

        Devolve vazio quando o arquivo não existe, é de outra versão ou foi
        gravado com outro mapa de curvas. O que se compara é a GEOMETRIA: só
        promover o mapa de `.auto.json` para `.json` não muda curva nenhuma de
        lugar, e apagar os recordes por isso seria perda pura.
        """
        lido = self._read(track, car)
        if lido is None:
            return {}, []
        bests, vistas, gravada = lido
        if signature_geometry(gravada) != signature_geometry(signature):
            print("[CornerBests] O mapa de curvas mudou: as melhores passagens "
                  "de antes não valem mais para as curvas de agora.")
            return {}, []
        return bests, vistas

    def load_for_summary(self, track: str, car: str,
                         corners: Optional[List["ca.Corner"]] = None
                         ) -> Tuple[Dict[int, CornerBest], List[str]]:
        """
        O mesmo conteúdo, para quem só vai SOMAR os trechos.

        `load()` exige o mapa que está na tela porque o coach compara curva a
        curva: lá, errar a curva é cobrar a freada no lugar errado. Somar os
        melhores trechos é outra coisa — os números gravados já são todos do
        mesmo mapa, e o total continua valendo mesmo sem ter o mapa em mãos.

        Com `corners` em mãos a geometria ainda é conferida, porque aí os
        índices vão ser cruzados com as curvas de agora.
        """
        lido = self._read(track, car)
        if lido is None:
            return {}, []
        bests, vistas, gravada = lido
        if corners:
            atual = map_signature(corners, "")
            if signature_geometry(gravada) != signature_geometry(atual):
                print("[CornerBests] O mapa de curvas mudou: as melhores passagens "
                      "de antes não valem mais para as curvas de agora.")
                return {}, []
        return bests, vistas

    # -- escrita -------------------------------------------------------------

    def save(self, track: str, car: str, signature: str,
             bests: Dict[int, CornerBest], seen_laps: List[str]) -> bool:
        payload = {
            "schema": SCHEMA_VERSION,
            "track": track,
            "car": car,
            "map_signature": signature,
            "updated": datetime.now().isoformat(timespec="seconds"),
            # A lista é limitada: ela existe só para o bootstrap não reanalisar
            # a mesma volta, e um catálogo grande não precisa virar um arquivo
            # grande por causa disso.
            "seen_laps": list(seen_laps)[-400:],
            "corners": [b.to_dict() for b in sorted(bests.values(),
                                                    key=lambda x: x.index)],
        }
        blob = json.dumps(payload, ensure_ascii=False, indent=1).encode("utf-8")
        return write_bytes_atomic(self.path_for(track, car), blob)

    # -- primeira carga a partir do catálogo ---------------------------------

    def bootstrap(self, track: str, car: str, corners: List["ca.Corner"],
                  track_length: float, *,
                  known: Dict[int, CornerBest] = None,
                  seen_laps: List[str] = None,
                  max_laps: int = BOOTSTRAP_LAPS) -> Tuple[Dict[int, CornerBest],
                                                           List[str], int]:
        """
        Varre as voltas mais rápidas do catálogo procurando passagens melhores.

        Devolve `(melhores, vistas, quantas_voltas_foram_lidas)`. Só analisa
        volta que ainda não foi vista, então rodar isto de novo depois de uma
        sessão custa quase nada.
        """
        bests = dict(known or {})
        vistas = list(seen_laps or [])
        ja_vista = set(vistas)

        if not corners or track_length <= 0:
            return bests, vistas, 0

        candidatas = [r for r in self.library.records(track, car,
                                                      only_full=True,
                                                      only_valid=True)
                      # O coach cobra o que VOCÊ já fez, não o que um amigo fez
                      if r.lap_id not in ja_vista and not r.imported]
        candidatas.sort(key=lambda r: r.lap_time_ms)
        candidatas = candidatas[:max_laps]

        lidas = 0
        for rec in candidatas:
            telemetry = self.library.load_telemetry(track, car, rec)
            if not telemetry:
                continue
            lidas += 1
            vistas.append(rec.lap_id)
            self.absorb_lap(bests, telemetry, corners, track_length, rec=rec)
        return bests, vistas, lidas

    @staticmethod
    def absorb_lap(bests: Dict[int, CornerBest], telemetry: dict,
                   corners: List["ca.Corner"], track_length: float,
                   rec: LapRecord = None) -> int:
        """
        Guarda as passagens desta volta que forem melhores que as conhecidas.
        Devolve quantas curvas melhoraram.
        """
        melhorou = 0
        for metrics in ca.analyze_lap(telemetry, corners, track_length):
            novo = CornerBest.from_metrics(
                metrics,
                lap_id=rec.lap_id if rec else "",
                lap_time_str=rec.lap_time_str if rec else "",
                timestamp=rec.timestamp if rec else "")
            if novo is None:
                continue
            atual = bests.get(novo.index)
            if atual is None or novo.section_s < atual.section_s:
                bests[novo.index] = novo
                melhorou += 1
        return melhorou

    def get_summary(self, track: str, car: str, signature: str = "",
                    corners: Optional[List["ca.Corner"]] = None,
                    track_length: float = 0.0) -> CornerBestsSummary:
        """
        Resumo da Volta Ideal Teórica somando os melhores trechos.

        Com `signature`, a conferência é a mesma do coach. Sem ela, vale a
        geometria das `corners` — ver `load_for_summary`.
        """
        if signature:
            bests, _ = self.load(track, car, signature)
        else:
            bests, _ = self.load_for_summary(track, car, corners)
        pb = self.library.personal_best(track, car)
        pb_times = None
        if bests and pb is not None and corners and track_length > 0:
            pb_times = self.pb_corner_times(track, car, pb, corners, track_length)
        return calculate_corner_bests_summary(
            track, car, bests, pb, self.library, corners=corners,
            track_length=track_length, pb_corner_times=pb_times
        )

    def pb_corner_times(self, track: str, car: str, pb: LapRecord,
                        corners: List["ca.Corner"],
                        track_length: float) -> Dict[int, float]:
        """Tempo de cada curva na volta `pb`, calculado uma vez por PB e mapa."""
        key = (track, car, pb.lap_id, pb.lap_time_ms,
               map_signature(corners), round(track_length, 2))
        if key != self._pb_key:
            self._pb_times = corner_times_of_lap(
                self.library.load_telemetry(track, car, pb), corners, track_length)
            self._pb_key = key
        return self._pb_times


# ---------------------------------------------------------------------------
# Volta Ideal Teórica por Trechos
# ---------------------------------------------------------------------------

@dataclasses.dataclass
class CornerBestsSummary:
    """Resumo consolidado da Volta Ideal Teórica por Trechos (Corner Bests)."""
    track: str = ""
    car: str = ""
    ideal_time_s: float = 0.0
    ideal_time_str: str = "--:--.---"
    pb_time_s: float = 0.0
    pb_time_str: str = "--:--.---"
    delta_s: float = 0.0              # T_PB - T_ideal (potencial na mesa em segundos)
    delta_str: str = "-0.000 s"       # formato visual: "-0.Xxx s"
    total_corners: int = 0
    corners_improved: int = 0
    corner_gains: Dict[int, float] = dataclasses.field(default_factory=dict)


def corner_times_of_lap(telemetry: Optional[dict], corners: List["ca.Corner"],
                        track_length: float) -> Dict[int, float]:
    """`{índice da curva: segundos no trecho}`; vazio se não há telemetria."""
    if not telemetry:
        return {}
    return {m.corner.index: float(m.section_time)
            for m in ca.analyze_lap(telemetry, corners, track_length)
            if m.corner and m.section_time and m.section_time > 0}


def calculate_corner_bests_summary(
    track: str,
    car: str,
    bests: Dict[int, CornerBest],
    pb_lap: Optional[LapRecord],
    library: LapLibrary,
    corners: Optional[List["ca.Corner"]] = None,
    track_length: float = 0.0,
    pb_corner_times: Optional[Dict[int, float]] = None
) -> CornerBestsSummary:
    """
    Volta Ideal Teórica por Trechos: o seu Personal Best descontado do tempo que
    você já provou saber tirar em cada curva.

        T_ideal = T_PB - Σ max(0, tempo_da_curva_no_PB - melhor_tempo_da_curva)

    Repare no que essa conta EXIGE: o tempo de cada curva dentro do PB. Sem o
    mapa de curvas, sem o comprimento da pista ou sem a telemetria do PB
    gravada, não dá para saber onde o PB perdeu — e aí não existe ideal a
    informar. Nesse caso o resumo volta com `ideal_time_s = 0` e o PB
    preenchido, para a tela mostrar "--:--.---" em vez de repetir o PB com
    outro nome. Somar só os trechos de curva também não serve: eles cobrem as
    curvas, não a volta inteira, e o total seria bem menor que uma volta.

    `pb_corner_times` evita reler o PB quando quem chama já tem esses tempos
    (ver `CornerBestStore.pb_corner_times`).
    """
    pb_s = (float(pb_lap.lap_time_ms) / 1000.0) if (pb_lap and pb_lap.lap_time_ms > 0) else 0.0
    pb_str = pb_lap.lap_time_str if (pb_lap and pb_lap.lap_time_ms > 0) else "--:--.---"

    vazio = CornerBestsSummary(
        track=track, car=car,
        pb_time_s=round(pb_s, 3), pb_time_str=pb_str,
        total_corners=len(bests or {}),
    )
    if not bests or pb_s <= 0 or not corners or track_length <= 0:
        return vazio

    pb_metrics = pb_corner_times
    if pb_metrics is None:
        pb_metrics = corner_times_of_lap(
            library.load_telemetry(track, car, pb_lap), corners, track_length)
    if not pb_metrics:
        return vazio

    corner_gains: Dict[int, float] = {}
    potential_gain_s = 0.0
    corners_improved = 0

    for c_idx, cb in bests.items():
        if cb.section_s <= 0 or c_idx not in pb_metrics:
            continue
        gain = max(0.0, pb_metrics[c_idx] - cb.section_s)
        if gain > 0.001:
            corner_gains[c_idx] = round(gain, 3)
            potential_gain_s += gain
            corners_improved += 1

    ideal_s = max(0.0, pb_s - potential_gain_s)

    return CornerBestsSummary(
        track=track,
        car=car,
        ideal_time_s=round(ideal_s, 3),
        ideal_time_str=format_lap_time(ideal_s),
        pb_time_s=round(pb_s, 3),
        pb_time_str=pb_str,
        delta_s=round(potential_gain_s, 3),
        delta_str=f"-{potential_gain_s:.3f} s",
        total_corners=len(bests),
        corners_improved=corners_improved,
        corner_gains=corner_gains,
    )
