"""
core/config.py — Preferências do usuário (config.json)
=======================================================

O que o app lembra de uma sessão para a outra: qual referência estava
selecionada, se a voz estava ligada, em que modo o engenheiro estava, quanta
volta guardar em disco. Fica num `config.json` na raiz da aplicação — do lado
do `.exe`, quando empacotado.

Regras de projeto:

* **Preferência ruim nunca derruba o app.** Arquivo corrompido, chave que não
  existe mais, tipo errado: cai no padrão e segue. É preferência, não dado.
* **Só grava quando muda de verdade.** `set()` compara antes de escrever, para
  não bater no disco a cada quadro de telemetria.
* **Gravação atômica**, igual ao resto do app: fechar o jogo no meio de uma
  escrita não pode deixar o arquivo pela metade.
"""

from __future__ import annotations

import copy
import json
import os
from typing import Any, Dict

from core.paths import get_base_dir

CONFIG_FILENAME = "config.json"

#: Todo padrão do app mora aqui. Uma chave ausente no arquivo do usuário cai
#: neste valor; uma chave desconhecida no arquivo é preservada, mas ignorada.
DEFAULTS: Dict[str, Any] = {
    # --- Referência (volta fantasma) ---
    # kind: "auto" | "none" | "pb" | "session" | "ideal" | "lap"
    # Com "lap", `reference_lap_id` diz qual volta do catálogo usar.
    "reference_kind": "auto",
    "reference_lap_id": "",

    # --- Engenheiro de pista ---
    "voice_enabled": True,
    # "live" = curva a curva, mais o resumo quando a volta fecha;
    # "lap" = só o resumo; "manual" = só no botão ANALISAR.
    "engineer_mode": "live",

    # --- Voz ---
    # `voice_name` é um pedaço do nome da voz do Windows ("Daniel", "Maria").
    # Vazio = o app escolhe a melhor que achar, preferindo uma voz masculina
    # em português. As vozes instaladas estão no seletor do ajustar_voz.pyw,
    # porque elas variam de máquina para máquina.
    "voice_name": "",
    # -10 (lento) a +10 (rápido). Ver core.voice.DEFAULT_RATE.
    "voice_rate": 3,
    # -10 (grave) a +10 (agudo). Ver core.voice.DEFAULT_PITCH.
    "voice_pitch": -5,
    "voice_volume": 100,
    # "auto" (neural se houver, senão Windows) | "kokoro" | "sapi"
    "voice_backend": "auto",
    # Preferir voz masculina quando houver uma no idioma certo.
    "voice_prefer_male": True,

    # --- Mesa de som do engenheiro (core/voice_mix.py) ---
    # Volume de cada assunto, de 0 (mudo) a 100. Só o que difere de 100 é
    # gravado; canal ausente vale cheio. Ajuste em `python ajustar_voz.pyw`.
    # Silenciar um canal cala a VOZ daquele assunto — o painel de texto
    # continua mostrando tudo.
    "voice_mix": {},

    # --- Como as curvas são chamadas ---
    # "numero" -> "Curva 7" (padrão). "nome" -> o nome do mapa ("Ferradura"),
    # quando a pista tem mapeamento manual com nomes.
    # O número é o padrão porque casa com a tabela curva a curva e com o
    # número desenhado na faixa do gráfico: os três dizem a mesma coisa, e o
    # piloto não precisa traduzir nome em lugar no meio de uma freada.
    "corner_label_style": "numero",

    # --- Exportação ---
    "auto_export_on_best_lap": True,

    # --- Pasta compartilhada (core/shared_laps.py) ---
    # Pasta sincronizada (Drive, OneDrive, rede) onde você e seus amigos deixam
    # voltas `.apex`. Vazia = recurso desligado.
    "shared_laps_dir": "",
    # Nome com que suas voltas aparecem para os outros. Vazio = sem nome. Nunca
    # é preenchido sozinho com o nome que está no jogo: quem decide é você.
    "driver_name": "",
    # Publicar sozinho o seu recorde nessa pasta quando ele cair.
    "shared_publish_best": False,

    # --- Overlay sobre o jogo (ui/overlay.py) ---
    "overlay_enabled": False,
    # Travado, o clique atravessa o overlay e vai para o jogo.
    "overlay_locked": False,
    # [x, y, largura, altura]; vazio = canto padrão
    "overlay_geometry": [],
    # Quantos segundos da referência mostrar à frente do carro.
    "overlay_ahead_s": 4.0,

    # --- Provider ---
    # Sem o jogo aberto, `mock_mode` liga o simulador interno. Também dá para
    # forçar pela linha de comando (--mock) ou por variável de ambiente
    # (APEXVIEW_MOCK=1), que ganham deste valor.
    "mock_mode": False,

    # --- Gráficos ---
    # A engine emite a 60 Hz; as curvas são redesenhadas 1 a cada N quadros.
    "graph_redraw_every_n_frames": 5,

    # --- Retenção de voltas em disco ---
    # Os números têm que bater com core.lap_library.RetentionPolicy: como estes
    # padrões SOBRESCREVEM os da dataclass, deixá-los para trás fazia o app
    # apagar volta que a documentação prometia guardar.
    # 200 voltas cobrem vários fins de semana completos (um fim de semana dá 40
    # a 60 voltas) e custam poucos MB por combinação pista/carro.
    "retention": {
        "enabled": True,
        "keep_best": 30,
        "keep_recent": 200,
    },
}

#: Valores aceitos em `reference_kind` — qualquer outra coisa cai em "auto".
REFERENCE_KINDS = ("auto", "none", "pb", "session", "ideal", "lap")

#: Menor valor aceito em cada preferência numérica. Abaixo disso não é uma
#: preferência ruim, é uma divisão por zero esperando para acontecer.
MINIMUMS: Dict[str, Any] = {
    "graph_redraw_every_n_frames": 1,
    "overlay_ahead_s": 1.0,
}

#: Valores aceitos em `engineer_mode`.
ENGINEER_MODES = ("lap", "live", "manual")


class AppConfig:
    """
    Preferências em memória, espelhadas num JSON.

    Use como um dicionário tolerante::

        cfg = AppConfig()
        cfg.get("voice_enabled")          # -> True
        cfg.set("voice_enabled", False)   # grava se mudou
    """

    def __init__(self, path: str = None):
        self.path = path or os.path.join(get_base_dir(), CONFIG_FILENAME)
        self._data: Dict[str, Any] = {}
        #: O que ESTE processo mudou desde a última leitura (ver `save`)
        self._mudadas = set()
        self.load()

    # -- disco ---------------------------------------------------------------

    def load(self) -> None:
        """Lê o arquivo. Ausente ou ilegível: fica só com os padrões."""
        self._data = self._read()
        self._mudadas.clear()

    def _read(self) -> Dict[str, Any]:
        """O que está no disco agora; vazio se não houver nada aproveitável."""
        if not os.path.exists(self.path):
            return {}
        try:
            with open(self.path, 'r', encoding='utf-8') as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                return loaded
            print(f"[Config] {CONFIG_FILENAME} não é um objeto JSON: usando padrões.")
        except (OSError, ValueError, UnicodeDecodeError) as e:
            print(f"[Config] {CONFIG_FILENAME} ilegível ({e}): usando padrões.")
        return {}

    def save(self) -> bool:
        """
        Grava de forma atômica. Falha aqui é avisada, não fatal.

        Só as chaves mudadas AQUI passam por cima do que está no disco. O
        dashboard, a análise e o ajuste de voz são programas separados com o
        mesmo arquivo: gravando tudo o que tinha em memória, o dashboard aberto
        desfazia o que o piloto acabara de escolher em outra janela.
        """
        no_disco = self._read()
        self._data = {**self._data, **no_disco,
                      **{k: self._data[k] for k in self._mudadas if k in self._data}}
        tmp_path = f"{self.path}.tmp"
        try:
            with open(tmp_path, 'w', encoding='utf-8') as f:
                json.dump(self._data, f, ensure_ascii=False, indent=2, sort_keys=True)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, self.path)
            self._mudadas.clear()
            return True
        except OSError as e:
            print(f"[Config] Falha ao salvar {CONFIG_FILENAME}: {e}")
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except OSError:
                pass
            return False

    # -- acesso --------------------------------------------------------------

    def get(self, key: str, default: Any = None) -> Any:
        """
        Valor da preferência, com o tipo do padrão garantido.

        Um `config.json` editado à mão pode trazer texto onde devia haver
        número. Em vez de estourar num `int()` no meio de um quadro de
        telemetria, o valor incoerente é descartado aqui.

        Dicionário e lista saem como CÓPIA: devolver o objeto vivo deixava quem
        mexesse na mesa de som alterar os padrões do app inteiro — e o `set()`
        seguinte comparava o valor com ele mesmo e não gravava nada.
        """
        fallback = copy.deepcopy(DEFAULTS.get(key, default))
        if key not in self._data:
            return fallback
        value = copy.deepcopy(self._data[key])
        coerente = fallback is None or isinstance(value, type(fallback))
        # bool é subclasse de int: `true` onde se espera um número não é 1
        if isinstance(value, bool) and not isinstance(fallback, bool) and fallback is not None:
            coerente = False
        elif not coerente and isinstance(fallback, (int, float)) \
                and isinstance(value, (int, float)):
            try:
                value = type(fallback)(value)
                coerente = True
            except (ValueError, OverflowError):     # NaN e infinito
                pass
        if not coerente:
            print(f"[Config] '{key}' com tipo inesperado "
                  f"({type(value).__name__}): usando o padrão.")
            return fallback
        minimo = MINIMUMS.get(key)
        if minimo is not None and value < minimo:
            print(f"[Config] '{key}'={value} abaixo do mínimo ({minimo}): "
                  "usando o padrão.")
            return fallback
        return value

    def set(self, key: str, value: Any, *, save: bool = True) -> bool:
        """Guarda a preferência. Devolve True se algo mudou (e foi gravado)."""
        if self._data.get(key, DEFAULTS.get(key)) == value and key in self._data:
            return False
        self._data[key] = copy.deepcopy(value)
        self._mudadas.add(key)
        if save:
            self.save()
        return True

    def update(self, values: Dict[str, Any], *, save: bool = True) -> bool:
        """Guarda várias preferências de uma vez, com uma gravação só."""
        changed = False
        for key, value in values.items():
            changed |= self.set(key, value, save=False)
        if changed and save:
            self.save()
        return changed

    # -- atalhos de domínio --------------------------------------------------

    def reference(self) -> tuple:
        """
        `(kind, lap_id)` da referência salva, já validado.

        `kind` fora da lista conhecida — arquivo de uma versão futura, ou
        editado à mão — cai em "auto", que é o comportamento mais útil.
        """
        kind = self.get("reference_kind")
        if kind not in REFERENCE_KINDS:
            kind = "auto"
        lap_id = self.get("reference_lap_id") or ""
        if kind == "lap" and not lap_id:
            kind = "auto"
        return kind, lap_id

    def set_reference(self, kind: str, lap_id: str = "") -> bool:
        if kind not in REFERENCE_KINDS:
            kind = "auto"
        return self.update({
            "reference_kind": kind,
            "reference_lap_id": lap_id if kind == "lap" else "",
        })

    def engineer_mode(self) -> str:
        mode = self.get("engineer_mode")
        return mode if mode in ENGINEER_MODES else "live"

    def voice_mix(self):
        """A mesa de som montada a partir das preferências."""
        from core.voice_mix import VoiceMix
        return VoiceMix.from_dict(self.get("voice_mix"))

    def set_voice_mix(self, mix) -> bool:
        return self.set("voice_mix", mix.to_dict())

    def retention_policy(self):
        """RetentionPolicy montada a partir das preferências."""
        from core.lap_library import RetentionPolicy
        return RetentionPolicy.from_dict(self.get("retention"))


#: Instância compartilhada. O app inteiro lê e escreve a mesma configuração;
#: criar uma por janela faria uma sobrescrever a preferência da outra.
_shared: AppConfig = None


def get_config() -> AppConfig:
    global _shared
    if _shared is None:
        _shared = AppConfig()
    return _shared
