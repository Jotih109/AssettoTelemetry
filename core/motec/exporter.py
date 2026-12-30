"""
Orquestrador principal de exportação MoTeC i2 (.ld e .ldx).

Unifica a leitura de fontes variadas de dados de telemetria do ApexView
(catálogo LapLibrary, arquivos .json.gz, dicts de telemetria ou TelemetryState)
e coordena a escrita dos arquivos .ld e .ldx compatíveis com MoTeC i2 Pro.
"""

from __future__ import annotations

import datetime
import os
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

from ..lap_library import read_json_file
from .channel_mapping import TARGET_FREQ_HZ, map_telemetry_to_motec_channels
from .ld_writer import MotecLDWriter, SessionMetadata
from .ldx_writer import MotecLDXWriter


class MotecExporter:
    """Exportador de voltas e sessões para arquivos MoTeC i2 Pro (.ld / .ldx)."""

    def __init__(self, target_freq: float = TARGET_FREQ_HZ):
        self.target_freq = target_freq

    def export(
        self,
        source: Union[str, Dict[str, Any], List[Any]],
        output_ld_path: str,
        *,
        track: Optional[str] = None,
        car: Optional[str] = None,
        driver: Optional[str] = None,
        lap_number: Optional[int] = None,
        lap_time_s: Optional[float] = None,
        sector_times_s: Optional[List[float]] = None,
        session_name: Optional[str] = None,
        comment: Optional[str] = None,
    ) -> bool:
        """
        Exporta os dados de uma volta para um arquivo .ld e seu arquivo .ldx acompanhante.

        :param source: Caminho do arquivo (.json.gz / .json), dict com telemetria,
                       ou lista de instâncias TelemetryState.
        :param output_ld_path: Caminho completo do arquivo de saída .ld.
        :param track: Nome da pista / circuito (opcional se contido no source).
        :param car: Nome do veículo / carro (opcional se contido no source).
        :param driver: Nome do piloto.
        :param lap_number: Número da volta.
        :param lap_time_s: Tempo de volta em segundos.
        :param sector_times_s: Tempos dos setores em segundos.
        :param session_name: Nome da sessão (Practice, Qualify, Race).
        :param comment: Comentário descritivo adicional.
        :return: True se a exportação foi bem-sucedida, False caso contrário.
        """
        try:
            telemetry, meta = self._parse_source(source)
            if not telemetry:
                print("[MotecExporter] Erro: Dados de telemetria vazios ou inválidos.")
                return False

            # Mescla metadados explícitos com os extraídos da fonte
            final_track = track or meta.get("track") or meta.get("track_name") or "Circuit"
            final_car = car or meta.get("car") or meta.get("car_name") or "RaceCar"
            final_driver = driver or meta.get("player_name") or meta.get("driver") or "ApexView Driver"
            final_lap_num = lap_number if lap_number is not None else meta.get("lap_number", 1)
            final_session = session_name or meta.get("session_type") or "ApexView Session"

            # Tempo e data
            ts_str = meta.get("timestamp")
            dt_obj = None
            if ts_str:
                try:
                    # ISO format ou prefixo
                    dt_obj = datetime.datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
                except Exception:
                    pass

            # Mapeia e reamostra canais para 60 Hz
            channels, total_duration_s = map_telemetry_to_motec_channels(
                telemetry, freq=self.target_freq
            )

            # Define tempo de volta para o .ldx
            effective_lap_time = lap_time_s
            if effective_lap_time is None or effective_lap_time <= 0:
                raw_lt = meta.get("lap_time_ms")
                if raw_lt and raw_lt > 0:
                    effective_lap_time = float(raw_lt) / 1000.0
                else:
                    effective_lap_time = total_duration_s

            # Setores
            effective_sectors = sector_times_s
            if not effective_sectors and "sector_times_ms" in meta:
                raw_sectors = meta["sector_times_ms"]
                if isinstance(raw_sectors, (list, tuple)) and any(s > 0 for s in raw_sectors):
                    effective_sectors = [float(s) / 1000.0 for s in raw_sectors]

            # 1. Garante que a pasta de destino exista
            os.makedirs(os.path.dirname(os.path.abspath(output_ld_path)), exist_ok=True)

            # 2. Escreve o arquivo binário .ld
            ld_meta = SessionMetadata(
                driver=str(final_driver),
                vehicle=str(final_car),
                venue=str(final_track),
                event_name=f"{final_track} - {final_car}",
                session_name=f"Lap {final_lap_num} ({final_session})",
                comment=comment or f"ApexView Telemetry Export - Lap {final_lap_num}",
                short_comment=f"V{final_lap_num} ApexView",
                date_time=dt_obj,
            )
            MotecLDWriter.write(output_ld_path, ld_meta, channels)

            # 3. Escreve o arquivo de marcas .ldx acompanhante
            base, _ = os.path.splitext(output_ld_path)
            ldx_path = base + ".ldx"
            MotecLDXWriter.write(
                ldx_path,
                lap_time_s=effective_lap_time,
                lap_number=int(final_lap_num),
                sector_times_s=effective_sectors,
            )

            return True

        except Exception as exc:
            import traceback
            print(f"[MotecExporter] Falha ao exportar MoTeC: {exc}")
            traceback.print_exc()
            return False

    def _parse_source(
        self, source: Union[str, Dict[str, Any], List[Any]]
    ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        """Interpreta qualquer fonte válida suportada pelo ApexView."""
        meta: Dict[str, Any] = {}
        telemetry: Dict[str, Any] = {}

        # Caso 1: Caminho de arquivo no disco (.json.gz ou .json)
        if isinstance(source, str):
            if not os.path.exists(source):
                return {}, {}
            content = read_json_file(source)
            if not isinstance(content, dict):
                return {}, {}
            if "telemetry" in content:
                telemetry = content.get("telemetry") or {}
                meta = content.get("metadata") or {}
            else:
                telemetry = content

        # Caso 2: Dicionário Python
        elif isinstance(source, dict):
            if "telemetry" in source:
                telemetry = source.get("telemetry") or {}
                meta = source.get("metadata") or {}
            else:
                telemetry = source
                meta = {k: v for k, v in source.items() if not isinstance(v, (list, tuple))}

        # Caso 3: Lista de objetos TelemetryState ou dicts de amostras
        elif isinstance(source, (list, tuple)):
            telemetry, meta = self._convert_state_sequence(source)

        return telemetry, meta

    def _convert_state_sequence(
        self, states: Sequence[Any]
    ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        """
        Converte uma sequência de amostras em dicionário de colunas.

        Cada amostra pode ser um TelemetryState ou um dict, com os nomes do
        TelemetryState (`speed_kmh`) ou os do catálogo (`speed`). Canal que
        NENHUMA amostra trouxe não sai na lista: quem escreve o arquivo sabe
        lidar com canal ausente, e valor inventado passaria por medido.
        """
        if not states:
            return {}, {}

        def campo(amostra: Any, *nomes: str) -> Any:
            for nome in nomes:
                valor = (amostra.get(nome) if isinstance(amostra, dict)
                         else getattr(amostra, nome, None))
                if valor is not None:
                    return valor
            return None

        # canal de saída -> (nomes na amostra, valor quando só ESTA amostra falta)
        colunas = {
            "distance": (("distance_traveled", "distance"), None),
            "speed": (("speed_kmh", "speed"), 0.0),
            "gas": (("gas", "throttle"), 0.0),
            "brake": (("brake",), 0.0),
            "clutch": (("clutch",), 0.0),
            "steer": (("steer_angle", "steer"), 0.0),
            "gear": (("gear",), 1),
            "rpm": (("rpm",), 0.0),
            "g_lat": (("g_lat",), 0.0),
            "g_lon": (("g_lon",), 0.0),
            "g_vert": (("g_vert",), 1.0),
            "abs_intervention": (("abs_intervention",), 0.0),
            "tc_intervention": (("tc_intervention",), 0.0),
            "fuel": (("fuel",), 0.0),
            "car_x": (("car_x",), 0.0),
            "car_z": (("car_z",), 0.0),
        }
        telemetry: Dict[str, List[Any]] = {}
        for canal, (nomes, padrao) in colunas.items():
            valores = [campo(s, *nomes) for s in states]
            if all(v is None for v in valores):
                continue
            ultimo = padrao
            serie = []
            for v in valores:
                ultimo = v if v is not None else ultimo
                serie.append(ultimo if ultimo is not None else 0.0)
            telemetry[canal] = serie

        # Tempo: o da própria amostra quando todas trazem; senão, assume que
        # vieram na frequência alvo.
        tempos = [campo(s, "time", "times") for s in states]
        if all(isinstance(t, (int, float)) for t in tempos):
            telemetry["times"] = [float(t) for t in tempos]
        else:
            telemetry["times"] = [i / self.target_freq for i in range(len(states))]

        for canal, nomes in (("tyre_press", ("tyre_pressure", "tyre_press")),
                             ("tyre_temp", ("tyre_temp",)),
                             ("tyre_wear", ("tyre_wear",))):
            for i, roda in enumerate(("fl", "fr", "rl", "rr")):
                serie = []
                for s in states:
                    grupo = campo(s, *nomes)
                    if isinstance(grupo, (list, tuple)) and len(grupo) == 4:
                        serie.append(grupo[i])
                    else:
                        serie.append(campo(s, *(f"{n}_{roda}" for n in nomes)))
                if all(v is not None for v in serie):
                    telemetry[f"{canal}_{roda}"] = serie

        first = states[0]
        meta: Dict[str, Any] = {
            "track": campo(first, "track_name", "track") or "",
            "car": campo(first, "car_name", "car") or "",
            "player_name": campo(first, "player_name", "driver") or "",
            "session_type": campo(first, "session_type") or "",
            "lap_number": campo(first, "lap_number") or 1,
        }
        return telemetry, meta


def export_motec_ld(
    source: Union[str, Dict[str, Any], List[Any]],
    output_ld_path: str,
    **kwargs: Any,
) -> bool:
    """Função de conveniência para exportar telemetria no formato MoTeC i2 (.ld)."""
    exporter = MotecExporter()
    return exporter.export(source, output_ld_path, **kwargs)
