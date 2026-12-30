"""
Mapeamento e conversão de canais de telemetria para o padrão MoTeC i2.

Mapeia a telemetria padronizada do ApexView (TelemetryState ou dict de volta do
catálogo lap_library) para os canais canônicos do MoTeC i2, garantindo
reamostragem limpa a 60 Hz.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple
import numpy as np

from .ld_writer import ChannelData


TARGET_FREQ_HZ = 60.0


def _resample_linear(t_orig: np.ndarray, y_orig: np.ndarray, t_target: np.ndarray) -> np.ndarray:
    """Reamostra um canal para a grade temporal alvo via interpolação linear."""
    if len(t_orig) == 0:
        return np.zeros_like(t_target, dtype=np.float32)
    if len(t_orig) == 1:
        return np.full_like(t_target, y_orig[0], dtype=np.float32)
    return np.interp(t_target, t_orig, y_orig).astype(np.float32)


def _resample_step(t_orig: np.ndarray, y_orig: np.ndarray, t_target: np.ndarray) -> np.ndarray:
    """
    Reamostra canais discretos (marcha, setor) mantendo o último valor lido.

    Interpolar e arredondar inventa valor: numa redução de 5ª para 2ª o carro
    "passava" por 4ª e 3ª que nunca foram engatadas.
    """
    if len(t_orig) == 0:
        return np.zeros_like(t_target, dtype=np.float32)
    # A folga evita que o arredondamento do tempo empurre a troca um quadro
    idx = np.searchsorted(t_orig, t_target + 1e-6, side="right") - 1
    return np.asarray(y_orig, dtype=np.float32)[np.clip(idx, 0, len(t_orig) - 1)]


def _has_series(val: Any) -> bool:
    return isinstance(val, (list, tuple, np.ndarray)) and len(val) > 0


def _find_channel_series(
    telemetry: Dict[str, Any],
    keys: Sequence[str],
    n_samples: int,
) -> Optional[np.ndarray]:
    """A primeira série legível entre as chaves dadas, ou None."""
    for key in keys:
        val = telemetry.get(key)
        if not _has_series(val):
            continue
        try:
            arr = np.array(val, dtype=np.float32)
        except (TypeError, ValueError):
            continue
        if arr.ndim != 1:
            continue
        if len(arr) == n_samples:
            return arr
        # Comprimento diferente: interpola para o comprimento base
        orig_idx = np.linspace(0, 1, len(arr))
        base_idx = np.linspace(0, 1, n_samples)
        return np.interp(base_idx, orig_idx, arr).astype(np.float32)
    return None


def _extract_channel_series(
    telemetry: Dict[str, Any],
    keys: Sequence[str],
    n_samples: int,
    default_val: float = 0.0,
) -> np.ndarray:
    """Extrai uma série numérica procurando por chaves alternativas."""
    arr = _find_channel_series(telemetry, keys, n_samples)
    if arr is None:
        return np.full(n_samples, default_val, dtype=np.float32)
    return arr


def _convert_ac_gear(gear_raw: np.ndarray) -> np.ndarray:
    """
    Converte marchas do Assetto Corsa para o padrão MoTeC.
    AC: 0 = Ré, 1 = Neutro, 2 = 1ª, 3 = 2ª, etc.
    MoTeC: -1 = Ré, 0 = Neutro, 1 = 1ª, 2 = 2ª, etc.
    """
    if len(gear_raw) == 0:
        return gear_raw
    gears = np.round(gear_raw).astype(np.float32)
    # Se já tem valores negativos, já está no formato padrão
    if np.any(gears < 0):
        return gears
    return gears - 1.0


def map_telemetry_to_motec_channels(
    telemetry: Dict[str, Any],
    freq: float = TARGET_FREQ_HZ,
) -> Tuple[List[ChannelData], float]:
    """
    Mapeia os dados brutos de telemetria em uma lista de ChannelData reamostrados a 60 Hz.

    :param telemetry: Dicionário contendo as séries temporais de canais.
    :param freq: Frequência alvo em Hz (padrão 60 Hz).
    :return: Tupla contendo (lista de ChannelData, duração total em segundos).
    """
    # 1. Obter e normalizar o tempo da volta
    times_raw = telemetry.get("times")
    if not _has_series(times_raw):
        times_raw = []
    if len(times_raw) < 2:
        # Sem série de tempo: assume amostras igualmente espaçadas na frequência alvo
        n_pts = max(len(telemetry.get("speed") or []), len(telemetry.get("distance") or []), 10)
        t_orig = np.arange(n_pts, dtype=np.float64) / freq
    else:
        t_orig = np.array(times_raw, dtype=np.float64)
        t_orig = t_orig - t_orig[0]  # Garante início em 0.0

    total_duration_s = float(t_orig[-1]) if len(t_orig) > 1 else 1.0
    if total_duration_s <= 0.0:
        total_duration_s = 1.0

    # 2. Criar grade de tempo uniforme a 60 Hz
    num_target_samples = max(2, int(round(total_duration_s * freq)) + 1)
    t_target = np.linspace(0.0, total_duration_s, num_target_samples)
    n_orig = len(t_orig)

    # 3. Extrair canais da telemetria de entrada
    speed_raw = _extract_channel_series(telemetry, ["speed", "speed_kmh"], n_orig, 0.0)
    gas_raw = _extract_channel_series(telemetry, ["gas", "throttle"], n_orig, 0.0)
    brake_raw = _extract_channel_series(telemetry, ["brake"], n_orig, 0.0)
    steer_raw = _extract_channel_series(telemetry, ["steer", "steer_angle"], n_orig, 0.0)
    gear_raw = _extract_channel_series(telemetry, ["gear"], n_orig, 1.0)
    rpm_raw = _extract_channel_series(telemetry, ["rpm"], n_orig, 0.0)
    glat_raw = _extract_channel_series(telemetry, ["g_lat", "lat_g"], n_orig, 0.0)
    glon_raw = _extract_channel_series(telemetry, ["g_lon", "g_long", "lon_g"], n_orig, 0.0)
    abs_raw = _extract_channel_series(telemetry, ["abs_intervention", "abs_active"], n_orig, 0.0)
    tc_raw = _extract_channel_series(telemetry, ["tc_intervention", "tc_active"], n_orig, 0.0)
    dist_raw = _extract_channel_series(telemetry, ["distance", "distance_traveled"], n_orig, 0.0)

    # Normalização de pedais (se vier 0.0-1.0, converte para 0-100%)
    if np.max(gas_raw) <= 1.05 and np.max(gas_raw) > 0.0:
        gas_raw = gas_raw * 100.0
    if np.max(brake_raw) <= 1.05 and np.max(brake_raw) > 0.0:
        brake_raw = brake_raw * 100.0

    # Normalização de ABS / TC (se vier 0.0-1.0, converte para 0-100%)
    if np.max(abs_raw) <= 1.05 and np.max(abs_raw) > 0.0:
        abs_raw = abs_raw * 100.0
    if np.max(tc_raw) <= 1.05 and np.max(tc_raw) > 0.0:
        tc_raw = tc_raw * 100.0

    # Converter marcha do Assetto Corsa
    gear_raw = _convert_ac_gear(gear_raw)

    # Reamostrar canais contínuos
    speed_60 = _resample_linear(t_orig, speed_raw, t_target)
    gas_60 = _resample_linear(t_orig, gas_raw, t_target)
    brake_60 = _resample_linear(t_orig, brake_raw, t_target)
    steer_60 = _resample_linear(t_orig, steer_raw, t_target)
    rpm_60 = _resample_linear(t_orig, rpm_raw, t_target)
    glat_60 = _resample_linear(t_orig, glat_raw, t_target)
    dist_60 = _resample_linear(t_orig, dist_raw, t_target)
    gear_60 = _resample_step(t_orig, gear_raw, t_target)
    abs_60 = _resample_linear(t_orig, abs_raw, t_target)
    tc_60 = _resample_linear(t_orig, tc_raw, t_target)

    # Força G Longitudinal (se não fornecida ou zerada, calcula via aceleração da velocidade)
    if np.all(glon_raw == 0.0) and len(speed_60) > 1:
        # dv/dt em m/s^2 dividido por 9.80665
        v_ms = speed_60 / 3.6
        dt = 1.0 / freq
        accel = np.gradient(v_ms, dt)
        glon_60 = (accel / 9.80665).astype(np.float32)
    else:
        glon_60 = _resample_linear(t_orig, glon_raw, t_target)

    # 4. Montar lista estruturada de canais MoTeC
    channels: List[ChannelData] = [
        ChannelData("Speed", "Speed", "km/h", speed_60, int(freq)),
        ChannelData("Throttle", "Thr", "%", gas_60, int(freq)),
        ChannelData("Brake", "Brk", "%", brake_60, int(freq)),
        ChannelData("Steer", "Str", "deg", steer_60, int(freq)),
        ChannelData("Gear", "Gear", "", gear_60, int(freq)),
        ChannelData("RPM", "RPM", "rpm", rpm_60, int(freq)),
        ChannelData("G_Lat", "GLat", "G", glat_60, int(freq)),
        ChannelData("G_Long", "GLong", "G", glon_60, int(freq)),
        ChannelData("ABS_Active", "ABS", "%", abs_60, int(freq)),
        ChannelData("TC_Active", "TC", "%", tc_60, int(freq)),
        ChannelData("Distance", "Dist", "m", dist_60, int(freq)),
        ChannelData("Lap_Time", "Time", "s", t_target, int(freq)),
    ]

    # 5. Canais que só entram quando foram MEDIDOS. Um "85 °C" constante no lugar
    # do que faltou é indistinguível de dado de verdade dentro do i2 — e é com
    # ele que se acerta pressão e câmbagem.
    def add_if_present(name: str, short: str, unit: str,
                       series: Optional[np.ndarray], escala: float = 1.0) -> None:
        if series is not None:
            channels.append(ChannelData(
                name, short, unit,
                _resample_linear(t_orig, series * escala, t_target), int(freq)))

    def measured(*keys: str) -> Optional[np.ndarray]:
        return _find_channel_series(telemetry, keys, n_orig)

    add_if_present("G_Vert", "GVert", "G", measured("g_vert", "vert_g"))
    add_if_present("Clutch", "Cltch", "%", measured("clutch"), 100.0)
    add_if_present("Fuel_Level", "Fuel", "l", measured("fuel"))
    for nome, curto, unidade, grupos in _TYRE_GROUPS:
        for idx, roda in enumerate(_WHEELS):
            add_if_present(f"{nome}_{roda}", f"{curto}_{roda}", unidade,
                           _extract_tyre_wheel(telemetry, grupos, idx, n_orig))
    add_if_present("Car_X", "CarX", "m", measured("car_x"))
    add_if_present("Car_Z", "CarZ", "m", measured("car_z"))

    return channels, total_duration_s


_WHEELS = ("FL", "FR", "RL", "RR")

#: Canal MoTeC -> prefixos das nossas chaves. O catálogo grava `tyre_press_*`;
#: `tyre_pressure_*` é como o TelemetryState chama o mesmo dado.
_TYRE_GROUPS = (
    ("Tyre_Press", "P", "psi", ("tyre_press", "tyre_pressure")),
    ("Tyre_Temp", "T", "C", ("tyre_temp",)),
    ("Tyre_Wear", "W", "%", ("tyre_wear",)),
)


def _extract_tyre_wheel(
    telemetry: Dict[str, Any],
    group_keys: Sequence[str],
    wheel_idx: int,
    n_samples: int,
) -> Optional[np.ndarray]:
    """Canal de uma roda [0=FL, 1=FR, 2=RL, 3=RR], ou None se não foi medido."""
    roda = _WHEELS[wheel_idx].lower()
    serie = _find_channel_series(
        telemetry, [f"{g}_{roda}" for g in group_keys], n_samples)
    if serie is not None:
        return serie
    for group in group_keys:
        val = telemetry.get(group)
        if not _has_series(val):
            continue
        # Caso 1: lista de 4 floats (valor constante da volta)
        if len(val) == 4 and isinstance(val[wheel_idx], (int, float)):
            return np.full(n_samples, float(val[wheel_idx]), dtype=np.float32)
        # Caso 2: uma lista de 4 rodas por amostra
        if len(val) == n_samples and _has_series(val[0]) and len(val[0]) > wheel_idx:
            return np.array([row[wheel_idx] for row in val], dtype=np.float32)
    return None
