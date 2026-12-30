"""
tests/test_voice_queue.py — Fila de fala do engenheiro
======================================================
A fila é o que separa um spotter de um leitor de mensagens: ela decide o que
é dito, em que ordem, e o que NÃO chega a ser dito. Nada aqui toca a placa de
som — só a lógica, que é onde os erros doem.

Coberto aqui:
  * prioridade: crítico passa na frente do que já estava esperando
  * descarte: quando a fila enche, cai o mais antigo da menor prioridade
  * validade: recado velho não é falado atrasado (mas crítico nunca vence)
  * repetição: a mesma frase não entra duas vezes
  * pontuação das vozes do Windows
  * volume aplicado uma vez só, e mudo que corta na hora
  * o Kokoro obedece aos mesmos ajustes do SAPI

    python tests/test_voice_queue.py
"""

import contextlib
import io
import os
import shutil
import sys
import tempfile
import threading
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import core.voice as voz
from core.voice import (
    MAX_AGE_S, PRIORITY_CRITICAL, PRIORITY_LOW, PRIORITY_NORMAL, VoiceEngine,
    _SpeechQueue,
)

results = []


def check(name, fn):
    try:
        detail = fn()
        results.append((name, True, detail or ""))
    except Exception:
        results.append((name, False, traceback.format_exc(limit=4).strip().splitlines()[-1]))


def fila(maxsize=3):
    return _SpeechQueue(maxsize=maxsize)


# ---------------------------------------------------------------------------
# Ordem
# ---------------------------------------------------------------------------

def test_critico_fura_a_fila():
    q = fila()
    q.put("balanço da volta", PRIORITY_NORMAL, now=0.0)
    q.put("bandeira preta", PRIORITY_CRITICAL, now=1.0)
    assert q.get().text == "bandeira preta"
    assert q.get().text == "balanço da volta"
    return "crítico primeiro, mesmo chegando depois"


def test_ordem_de_chegada_dentro_da_prioridade():
    q = fila()
    q.put("primeira", PRIORITY_NORMAL, now=0.0)
    q.put("segunda", PRIORITY_NORMAL, now=1.0)
    assert [q.get().text, q.get().text] == ["primeira", "segunda"]
    return "empate na prioridade decide por chegada"


def test_peek_para_preempcao():
    """Quem está falando consulta isto para saber se deve cortar a frase."""
    q = fila()
    assert q.peek_priority() is None
    q.put("pneu esquentando", PRIORITY_NORMAL, now=0.0)
    assert q.peek_priority() == PRIORITY_NORMAL
    q.put("combustível acabando", PRIORITY_CRITICAL, now=1.0)
    assert q.peek_priority() == PRIORITY_CRITICAL
    return "a fila avisa quando chegou algo urgente"


# ---------------------------------------------------------------------------
# Descarte
# ---------------------------------------------------------------------------

def test_descarta_o_mais_antigo_da_menor_prioridade():
    q = fila(maxsize=2)
    q.put("elogio antigo", PRIORITY_LOW, now=0.0)
    q.put("elogio novo", PRIORITY_LOW, now=1.0)
    q.put("atenção", PRIORITY_NORMAL, now=2.0)
    ditos = [q.get().text, q.get().text]
    assert "elogio antigo" not in ditos, ditos
    assert ditos == ["atenção", "elogio novo"], ditos
    return "caiu o elogio mais velho, não o aviso"


def test_critico_nunca_e_descartado():
    q = fila(maxsize=2)
    q.put("bandeira preta", PRIORITY_CRITICAL, now=0.0)
    q.put("aviso 1", PRIORITY_NORMAL, now=1.0)
    q.put("aviso 2", PRIORITY_NORMAL, now=2.0)
    q.put("aviso 3", PRIORITY_NORMAL, now=3.0)
    assert q.get().text == "bandeira preta"
    return "o crítico sobreviveu a 3 avisos comuns"


def test_nao_duplica_a_mesma_frase():
    q = fila()
    q.put("ABS atuando forte", PRIORITY_NORMAL, now=0.0)
    q.put("ABS atuando forte", PRIORITY_NORMAL, now=0.1)
    assert q.get().text == "ABS atuando forte"
    assert q.peek_priority() is None, "entrou duas vezes"
    return "frase repetida entra uma vez só"


def test_frase_repetida_mais_urgente_e_promovida():
    """
    A mesma frase pode voltar mais grave: o pneu que estava "esquentando"
    passa a estar "superaquecido" com o MESMO texto na fila.

    Se o dedupe simplesmente descartasse a nova, o recado urgente ficaria
    valendo como recado comum — não cortaria a fala em andamento e ainda
    poderia ser descartado por idade.
    """
    q = fila()
    q.put("Pneu dianteiro esquerdo superaquecido", PRIORITY_LOW, now=0.0)
    q.put("Pneu dianteiro esquerdo superaquecido", PRIORITY_CRITICAL, now=1.0)

    assert q.peek_priority() == PRIORITY_CRITICAL, "não promoveu"
    fala = q.get()
    assert fala.priority == PRIORITY_CRITICAL, fala.priority
    assert q.peek_priority() is None, "entrou duas vezes"
    # E, promovida, não vence mais por idade
    assert not fala.is_stale(now=1.0 + MAX_AGE_S + 10.0)
    return "frase repetida sobe de prioridade em vez de ser engolida"


def test_frase_repetida_menos_urgente_nao_rebaixa():
    """O contrário não vale: crítico na fila não pode virar recado comum."""
    q = fila()
    q.put("Bandeira preta, entra nos boxes", PRIORITY_CRITICAL, now=0.0)
    q.put("Bandeira preta, entra nos boxes", PRIORITY_LOW, now=1.0)
    assert q.peek_priority() == PRIORITY_CRITICAL, "rebaixou o crítico"
    return "crítico na fila não é rebaixado por repetição"


# ---------------------------------------------------------------------------
# Validade
# ---------------------------------------------------------------------------

def test_recado_velho_perde_a_validade():
    """
    O piloto já passou da curva: falar agora é pior que não falar.
    """
    q = fila()
    q.put("curva 3, freou antes", PRIORITY_NORMAL, now=0.0)
    velho = q.get()
    assert velho.is_stale(now=MAX_AGE_S + 1.0), "recado antigo seguiu válido"
    assert not velho.is_stale(now=1.0), "descartou um recado fresco"
    return f"validade de {MAX_AGE_S:.0f}s respeitada"


def test_critico_nao_vence():
    q = fila()
    q.put("bandeira preta", PRIORITY_CRITICAL, now=0.0)
    assert not q.get().is_stale(now=9999.0), "descartou um recado crítico"
    return "crítico é dito mesmo se demorou"


# ---------------------------------------------------------------------------
# Encerramento
# ---------------------------------------------------------------------------

def test_fila_fechada_libera_a_thread():
    """`get()` bloqueia; sem isto o app não fecharia."""
    q = fila()
    q.put("qualquer coisa", PRIORITY_NORMAL, now=0.0)
    q.close()
    assert q.get() is None, "a fila fechada ainda entrega fala"
    q.put("depois de fechada", PRIORITY_NORMAL, now=1.0)
    assert q.get() is None, "aceitou fala depois de fechada"
    return "fechou, calou"


# ---------------------------------------------------------------------------
# Escolha da voz do Windows
# ---------------------------------------------------------------------------

def test_pontuacao_de_voz():
    """
    Português ganha de inglês (voz inglesa lendo português fica ilegível), e a
    OneCore ganha da "Desktop" — mesma locutora, geração de 2010.
    """
    nota = VoiceEngine.voice_score
    onecore_pt = nota("Microsoft Daniel - Portuguese (Brazil)")
    desktop_pt = nota("Microsoft Maria Desktop - Portuguese(Brazil)")
    desktop_en = nota("Microsoft Zira Desktop - English (United States)")
    onecore_en = nota("Microsoft Aria - English (United States)")

    assert onecore_pt > desktop_pt > desktop_en, (onecore_pt, desktop_pt, desktop_en)
    assert desktop_pt > onecore_en, "idioma tem que pesar mais que a geração"
    return f"pt OneCore={onecore_pt} > pt Desktop={desktop_pt} > en={onecore_en}"


def test_motor_desligado_nao_enfileira():
    """Com a voz desligada, `say()` não guarda nada para falar depois."""
    engine = VoiceEngine(enabled=False, backend="sapi")
    try:
        engine.say("não deve falar", PRIORITY_CRITICAL)
        assert engine._queue.peek_priority() is None, "enfileirou com a voz desligada"
    finally:
        engine.stop()
    assert not engine._thread.is_alive(), "a thread de voz não encerrou"
    return "desligada não enfileira e encerra limpo"


def test_validade_propria_do_recado():
    """
    Recado com hora marcada traz a própria validade.

    Uma dica de "Ferradura chegando" vale os três segundos até a freada. Dita
    dez segundos depois — porque a fila estava ocupada — ela chega em cima de
    OUTRA curva e manda o piloto frear no lugar errado. Pior que não falar.
    """
    q = fila()
    q.put("Ferradura chegando", PRIORITY_NORMAL, 0.0, ttl=3.5)
    q.put("Asfalto esquentando", PRIORITY_NORMAL, 0.0)
    dica = next(u for u in q._items if u.text.startswith("Ferradura"))
    contexto = next(u for u in q._items if u.text.startswith("Asfalto"))

    assert not dica.is_stale(2.0), "a dica venceu antes da hora"
    assert dica.is_stale(5.0), "a dica seguiu válida depois da freada"
    assert not contexto.is_stale(5.0),         "recado de contexto não devia usar a validade curta"
    assert contexto.is_stale(MAX_AGE_S + 1.0), "o padrão deixou de valer"
    return "validade curta na dica, padrão no resto"


def test_critico_ignora_a_validade_propria():
    """Nem uma validade curta faz um recado crítico ser descartado."""
    q = fila()
    q.put("Bandeira preta", PRIORITY_CRITICAL, 0.0, ttl=1.0)
    critico = q._items[0]
    assert not critico.is_stale(999.0), "recado crítico venceu por idade"
    return "crítico nunca vence, com ou sem validade"


def test_promocao_atualiza_a_validade():
    """
    A mesma frase de volta, mais urgente, herda a validade nova.

    Sem isso, um recado promovido continuaria carregando a validade curta do
    original e poderia vencer antes de ser dito.
    """
    q = fila()
    q.put("Pneu superaquecido", PRIORITY_LOW, 0.0, ttl=2.0)
    q.put("Pneu superaquecido", PRIORITY_NORMAL, 10.0, ttl=None)
    u = q._items[0]
    assert u.priority == PRIORITY_NORMAL, "não foi promovido"
    assert u.ttl is None, f"validade não acompanhou a promoção: {u.ttl}"
    assert not u.is_stale(11.0), "venceu com a validade antiga"
    return "promoção traz a validade nova junto"


# ---------------------------------------------------------------------------
# Volume, mudo e ocioso — com backends de mentira, sem tocar a placa de som
# ---------------------------------------------------------------------------

class _VozFalsa:
    """O `SAPI.SpVoice` que só anota o que lhe pedem."""

    def __init__(self, falha=0):
        self.Volume = 100
        self.ditos = []
        self.falha = falha

    def Speak(self, texto, flags=0):
        if self.falha:
            self.falha -= 1
            raise RuntimeError("COM")
        self.ditos.append((texto, flags, self.Volume))

    def WaitUntilDone(self, _ms):
        return True


def _sapi(volume=100, pitch=0, falha=0):
    b = voz.SapiBackend(volume=volume, pitch=pitch)
    b._voice, b.available = _VozFalsa(falha), True
    return b


def test_sapi_aplica_o_volume_uma_vez():
    """
    O Windows multiplica o volume da voz pelo da marcação: com 50 nos dois,
    a frase saía a 25%.
    """
    nunca = lambda: False
    b = _sapi(volume=50)
    b.speak("oi", nunca)
    b.speak("oi", nunca, volume=20)
    b.speak("oi", nunca, volume=100)
    (t1, _, v1), (t2, _, v2), (t3, f3, v3) = b._voice.ditos
    assert v1 == v2 == v3 == 100, "o volume geral voltou a entrar na conta"
    assert '<volume level="50"/>' in t1 and '<volume level="20"/>' in t2
    assert t3 == "oi" and not f3 & b._IS_XML, "sem ajuste não precisa de XML"
    # A última tentativa, sem marcação, leva o volume na própria voz
    b = _sapi(volume=30, falha=1)
    with contextlib.redirect_stdout(io.StringIO()):
        assert b.speak("oi", nunca)
    assert b._voice.ditos == [("oi", 0, 30)] and b._voice.Volume == 100
    return "50 é 50, e não 25"


class _BackendLento:
    """Fala por 5 s, a menos que mandem parar."""
    name = description = "lento"
    installed = ()

    def __init__(self):
        self.available = True
        self.falando = threading.Event()
        self.cortado = None

    def start(self):
        return True

    def shutdown(self):
        pass

    def speak(self, texto, should_stop, volume=None):
        self.falando.set()
        fim = time.monotonic() + 5.0
        while time.monotonic() < fim:
            if should_stop():
                self.cortado = texto
                return True
            time.sleep(0.005)
        self.cortado = False
        return True


def _motor(backend):
    original = VoiceEngine._make_backends
    VoiceEngine._make_backends = lambda self: [backend]
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            engine = VoiceEngine(enabled=True)
            assert engine.wait_ready(5.0)
    finally:
        VoiceEngine._make_backends = original
    return engine


def _espera(condicao, limite=3.0):
    fim = time.monotonic() + limite
    while time.monotonic() < fim:
        if condicao():
            return True
        time.sleep(0.005)
    return False


def test_mudo_corta_a_fala_na_hora():
    """Inclusive uma fala crítica: quem aperta o mudo quer silêncio agora."""
    for prioridade in (PRIORITY_NORMAL, PRIORITY_CRITICAL):
        backend = _BackendLento()
        engine = _motor(backend)
        try:
            engine.say("frase comprida", prioridade)
            assert backend.falando.wait(3.0), "não começou a falar"
            assert not engine.is_idle()
            engine.enabled = False
            assert _espera(lambda: backend.cortado is not None)
            assert backend.cortado == "frase comprida", "falou até o fim"
            assert _espera(engine.is_idle), "ficou marcada como falando"
        finally:
            engine.stop()
    return "cortou normal e crítico"


def test_ocioso_muda_junto_com_a_fila():
    """
    Depois de `put()` a fila nunca se diz ociosa, até a frase ser terminada —
    que é quando quem consome volta a pedir a próxima.
    """
    q = fila()
    assert q.idle.is_set()
    q.put("a", PRIORITY_NORMAL, now=0.0)
    assert not q.idle.is_set(), "tem frase esperando e se diz ociosa"
    q.get()
    assert not q.idle.is_set(), "a frase está sendo falada"
    t = threading.Thread(target=q.get, daemon=True)
    t.start()
    assert q.idle.wait(3.0), "terminou e não avisou"
    # Entra e sai antes de a thread acordar: volta a ficar ociosa
    q.put("b", PRIORITY_NORMAL, now=0.0)
    q.clear()
    assert q.idle.wait(3.0) or not t.is_alive()
    q.close()
    t.join(3.0)
    assert not t.is_alive()
    return "ocioso só com a fila vazia e ninguém falando"


class _KokoroFalso:
    def __init__(self, vozes):
        self.vozes, self.sinteses = vozes, 0

    def get_voices(self):
        return self.vozes

    def create(self, texto, voice, speed, lang):
        self.sinteses += 1
        return [0.5] * 100, 24000


VOZES_KOKORO = ["af_heart", "pf_dora", "pm_alex", "pm_santa"]


def test_kokoro_obedece_a_escolha_de_voz():
    def escolhe(vozes=VOZES_KOKORO, **kw):
        k = voz.KokoroBackend(**{"voice": voz.KOKORO_DEFAULT_VOICE, **kw})
        k._engine = _KokoroFalso(list(vozes))
        with contextlib.redirect_stdout(io.StringIO()):
            return k._resolve_voice()
    assert escolhe() == "pm_alex"
    assert escolhe(preferred_voice="Santa") == "pm_santa"
    assert escolhe(prefer_male=False) == "pf_dora"
    # O config traz uma voz do Windows: aqui ela não existe, vale o gênero
    assert escolhe(preferred_voice="Daniel") == "pm_alex"
    # Escolha pela variável de ambiente é explícita: o gênero não a desfaz
    assert escolhe(voice="pf_dora") == "pf_dora"
    assert escolhe(["af_heart", "pf_dora"]) == "pf_dora"
    engine = VoiceEngine.__new__(VoiceEngine)
    engine.backend_option, engine.volume = "kokoro", 40
    engine.preferred_voice, engine.prefer_male = "dora", False
    k, = engine._make_backends()
    assert (k.volume, k.preferred_voice, k.prefer_male) == (40, "dora", False)
    return "nome, gênero e volume chegam ao Kokoro"


def test_kokoro_nao_comeca_a_tocar_o_que_ja_foi_cortado():
    """A síntese demora: se nesse meio-tempo mandaram parar, não toca."""
    work = tempfile.mkdtemp()
    tocados = []
    original, voz._play_wav = voz._play_wav, (
        lambda path, _stop: tocados.append(path) or True)
    try:
        k = voz.KokoroBackend(volume=50)
        k._engine, k.available = _KokoroFalso(VOZES_KOKORO), True
        k._cache = voz.AudioCacheManager(cache_dir=work)
        assert k.speak("oi", lambda: True) is True, \
            "cortada não é falha: o SAPI assumiria a frase"
        assert tocados == []
        k.speak("oi", lambda: False)
        k.speak("oi", lambda: False, volume=50)
        assert len(tocados) == 2 and k._engine.sinteses == 1, \
            "sem volume pedido vale o geral, e o áudio é o mesmo"
    finally:
        voz._play_wav = original
        shutil.rmtree(work, ignore_errors=True)
    return "cortada antes de tocar; volume geral respeitado"


def test_cache_de_audio_e_podado_durante_a_sessao():
    work = tempfile.mkdtemp()
    antes = voz.CACHE_MAX_FILES, voz.CACHE_PRUNE_EVERY
    try:
        cache = voz.AudioCacheManager(cache_dir=work)
        cache.prune.__func__.__defaults__ = (5,)
        voz.CACHE_PRUNE_EVERY = 10
        for i in range(24):
            cache.save_wav(f"volta {i}", b"x")
        n = len(os.listdir(work))
        assert n <= 5 + 10, f"{n} arquivos: a faxina não passou"
    finally:
        voz.CACHE_MAX_FILES, voz.CACHE_PRUNE_EVERY = antes
        voz.AudioCacheManager.prune.__defaults__ = (antes[0],)
        shutil.rmtree(work, ignore_errors=True)
    return f"{n} arquivos depois de 24 frases"


for nome, fn in [
    ("SAPI aplica o volume uma vez só", test_sapi_aplica_o_volume_uma_vez),
    ("mudo corta a fala na hora", test_mudo_corta_a_fala_na_hora),
    ("ocioso muda junto com a fila", test_ocioso_muda_junto_com_a_fila),
    ("Kokoro obedece à escolha de voz", test_kokoro_obedece_a_escolha_de_voz),
    ("Kokoro não toca o que já foi cortado",
     test_kokoro_nao_comeca_a_tocar_o_que_ja_foi_cortado),
    ("cache de áudio é podado durante a sessão",
     test_cache_de_audio_e_podado_durante_a_sessao),
    ("crítico fura a fila", test_critico_fura_a_fila),
    ("ordem de chegada dentro da prioridade", test_ordem_de_chegada_dentro_da_prioridade),
    ("a fila avisa que chegou algo urgente", test_peek_para_preempcao),
    ("descarta o mais antigo da menor prioridade", test_descarta_o_mais_antigo_da_menor_prioridade),
    ("crítico nunca é descartado", test_critico_nunca_e_descartado),
    ("não duplica a mesma frase", test_nao_duplica_a_mesma_frase),
    ("frase repetida mais urgente é promovida", test_frase_repetida_mais_urgente_e_promovida),
    ("frase repetida menos urgente não rebaixa", test_frase_repetida_menos_urgente_nao_rebaixa),
    ("recado velho perde a validade", test_recado_velho_perde_a_validade),
    ("crítico não vence por idade", test_critico_nao_vence),
    ("recado com hora marcada traz a própria validade",
     test_validade_propria_do_recado),
    ("crítico ignora a validade própria", test_critico_ignora_a_validade_propria),
    ("promoção atualiza a validade", test_promocao_atualiza_a_validade),
    ("fila fechada libera a thread", test_fila_fechada_libera_a_thread),
    ("pontuação de escolha da voz", test_pontuacao_de_voz),
    ("voz desligada não enfileira", test_motor_desligado_nao_enfileira),
]:
    check(nome, fn)

print()
fails = [r for r in results if not r[1]]
for nome, ok, detail in results:
    print(f"  [{'OK ' if ok else 'ERRO'}] {nome}" + (f"   ({detail})" if detail else ""))
print(f"\n=== {len(results) - len(fails)}/{len(results)} verificacoes passaram ===")
sys.exit(1 if fails else 0)
