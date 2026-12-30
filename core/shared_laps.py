"""
core/shared_laps.py — Pasta compartilhada de voltas
====================================================

Uma pasta comum (Google Drive, OneDrive, Syncthing, rede local) onde cada um
deixa suas voltas em `.apex`. O app traz sozinho as que ainda não tem, e elas
aparecem no seletor de referência com o nome de quem as deu.

Não há servidor, conta nem conexão: quem leva o arquivo de um computador ao
outro é o programa de sincronização que você já usa.

Três cuidados definem o desenho:

* **A pasta pode ser lenta.** Um arquivo "só na nuvem" é baixado no momento em
  que se abre, e um disco de rede desligado trava por segundos. Por isso ler a
  pasta (`collect`) não toca no catálogo e pode rodar em outra thread; gravar no
  catálogo (`commit`) é da thread da interface, como o resto dele.
* **O que está lá não é nosso.** O app nunca apaga nem altera arquivo dos
  outros, e pacote ruim é ignorado em silêncio.
* **Volta apagada não volta.** O que já foi trazido fica anotado; apagar a volta
  do amigo aqui não faz ela reaparecer meio minuto depois.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from typing import Dict, List, Optional

from core.lap_library import (IMPORTED_ID_PREFIX, LapLibrary, LapRecord,
                              clean_driver, clean_name, read_json_file,
                              read_lap_package, suggest_apex_filename,
                              write_bytes_atomic)

STATE_FILENAME = "shared_laps.json"
EXTENSION = ".apex"

#: Pacotes lidos por vez. Cada volta aberta ocupa dezenas de MB em memória, e a
#: primeira visita a uma pasta antiga pode encontrar centenas.
BATCH = 4

#: Arquivos considerados na pasta, dos mais novos para os mais velhos.
MAX_FILES = 2000


@dataclass
class Package:
    """Uma volta encontrada na pasta, já lida e ainda fora do catálogo."""
    rel_path: str
    stamp: List[int]            # [tamanho, data] do arquivo quando foi lido
    fingerprint: str
    track: str
    car: str
    data: dict


class SharedLaps:
    """A pasta compartilhada vista por um catálogo de voltas."""

    def __init__(self, library: LapLibrary, folder: str, driver: str = ""):
        self.library = library
        self.folder = str(folder or "").strip()
        self.driver = clean_driver(driver)
        #: {arquivo: [tamanho, data]} do que já se tentou nesta execução. Só em
        #: memória: um arquivo ilegível agora pode estar só sendo baixado.
        self._tried: Dict[str, List[int]] = {}

    @property
    def available(self) -> bool:
        """Está configurada e existe? (O disco de rede pode estar desligado.)"""
        return bool(self.folder) and os.path.isdir(self.folder)

    # -- anotações -----------------------------------------------------------

    def _state_path(self) -> str:
        return os.path.join(self.library.data_dir, STATE_FILENAME)

    def _load_state(self) -> dict:
        """
        `{"files": {arquivo: carimbo}, "seen": [impressões], "published": [arquivos]}`

        Relido a cada uso: o dashboard e a análise pós-sessão são programas
        separados e os dois anotam aqui. Perder o arquivo não duplica nada, só
        traz de volta o que tinha sido apagado.
        """
        path = self._state_path()
        data = read_json_file(path) if os.path.exists(path) else None
        data = data if isinstance(data, dict) else {}
        files = data.get("files")
        return {
            "files": files if isinstance(files, dict) else {},
            "seen": [x for x in data.get("seen") or [] if isinstance(x, str)],
            "published": [x for x in data.get("published") or [] if isinstance(x, str)],
        }

    def _save_state(self, state: dict) -> None:
        write_bytes_atomic(self._state_path(), json.dumps(
            state, ensure_ascii=False, indent=1).encode("utf-8"))

    # -- leitura (qualquer thread) -------------------------------------------

    def _files(self) -> List[tuple]:
        """`[(caminho relativo, carimbo)]`, do arquivo mais novo ao mais velho."""
        found = []
        for dirpath, dirs, names in os.walk(self.folder):
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            for name in names:
                if name.startswith(".") or not name.lower().endswith(EXTENSION):
                    continue
                path = os.path.join(dirpath, name)
                try:
                    st = os.stat(path)
                except OSError:
                    continue
                rel = os.path.relpath(path, self.folder).replace("\\", "/")
                found.append((rel, [st.st_size, st.st_mtime_ns]))
        found.sort(key=lambda item: item[1][1], reverse=True)
        return found[:MAX_FILES]

    def collect(self, limit: int = BATCH) -> List[Package]:
        """
        Lê da pasta até `limit` voltas que ainda não passaram por aqui.

        Não toca no catálogo. Lista vazia = nada novo.
        """
        if not self.available:
            return []
        state = self._load_state()
        seen = set(state["seen"])
        out: List[Package] = []
        repeated: Dict[str, List[int]] = {}
        for rel, stamp in self._files():
            if len(out) >= limit:
                break
            if state["files"].get(rel) == stamp or self._tried.get(rel) == stamp:
                continue
            package = self._read(rel, stamp)
            self._tried[rel] = stamp
            if package is None:
                continue
            if package.fingerprint in seen:
                repeated[rel] = stamp       # a mesma volta com outro nome
            else:
                seen.add(package.fingerprint)
                out.append(package)
        if repeated:
            state = self._load_state()
            state["files"].update(repeated)
            self._save_state(state)
        return out

    def _read(self, rel: str, stamp: List[int]) -> Optional[Package]:
        data = read_lap_package(os.path.join(self.folder, rel))
        if data is None or not isinstance(data.get("telemetry"), dict):
            return None
        meta = data.get("metadata")
        if not isinstance(meta, dict) or not meta.get("track") or not meta.get("car"):
            return None         # sem pista ou carro não há com o que comparar
        track = clean_name(meta["track"], "UnknownTrack")
        car = clean_name(meta["car"], "UnknownCar")
        try:
            rec = self.library._record_from_payload(
                data, file="", track=track, car=car, lap_id="")
            return Package(rel, stamp, rec.fingerprint(), track, car, data)
        except (TypeError, ValueError, OverflowError, AttributeError):
            return None

    # -- gravação no catálogo (thread da interface) ---------------------------

    def commit(self, packages: List[Package]) -> List[LapRecord]:
        """Põe no catálogo o que `collect` leu. Devolve as voltas que entraram."""
        if not packages:
            return []
        imported = []
        state = self._load_state()
        for p in packages:
            # Relido do disco: outra janela do app pode ter mexido no índice, e
            # gravar por cima com a cópia da memória desfaria o que ela fez
            known = {r.fingerprint() for r in
                     self.library.records(p.track, p.car, reload=True)}
            if p.fingerprint not in known and p.fingerprint not in state["seen"]:
                # O id sai da própria volta: se o dashboard e a análise acharem
                # o mesmo arquivo ao mesmo tempo, os dois gravam o MESMO lugar.
                digest = hashlib.sha1(p.fingerprint.encode("utf-8")).hexdigest()
                rec = self.library.import_lap_package(
                    p.data, p.rel_path, lap_id=IMPORTED_ID_PREFIX + digest[:16])
                if rec is not None:
                    imported.append(rec)
            state["files"][p.rel_path] = p.stamp
            if p.fingerprint not in state["seen"]:
                state["seen"].append(p.fingerprint)
        self._save_state(state)
        return imported

    # -- publicação (qualquer thread) ----------------------------------------

    def publish(self, track: str, car: str, rec: LapRecord,
                best: bool = False) -> str:
        """
        Copia uma volta sua para a pasta. Devolve o caminho, ou "" se não deu.

        Exige nome: sem ele os amigos não saberiam de quem é, e dois anônimos
        gravariam o recorde um por cima do outro.

        `best=True` usa um arquivo só por pista e carro, trocado a cada recorde,
        para a pasta não juntar todos os recordes já batidos.
        """
        if not self.available or not self.driver or rec is None or rec.imported:
            return ""
        name = f"{self.driver.replace(' ', '-')}_{suggest_apex_filename(track, car, rec)}"
        if best:
            pista = clean_name(track, "Pista").replace(" ", "-")
            carro = clean_name(car, "Carro").replace(" ", "-")
            name = f"{self.driver.replace(' ', '-')}_{pista}_{carro}_PB{EXTENSION}"

        state = self._load_state()
        # Já existe e não fomos nós que gravamos: é de um xará. Não se mexe.
        stem, n = name[:-len(EXTENSION)], 2
        while (name not in state["published"]
               and os.path.exists(os.path.join(self.folder, name))):
            name = f"{stem}-{n}{EXTENSION}"
            n += 1

        path = os.path.join(self.folder, name)
        if not self.library.export_lap_file(track, car, rec, path, driver=self.driver):
            return ""
        state = self._load_state()
        if name not in state["published"]:
            state["published"].append(name)
        # Anotada como vista: mesmo apagada daqui, ela não volta como importada
        if rec.fingerprint() not in state["seen"]:
            state["seen"].append(rec.fingerprint())
        self._save_state(state)
        return path
