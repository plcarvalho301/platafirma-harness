"""Memória em processo por trabalho para a coleta isolada (2026.4473.r14-r17, r22; #4849 t4).

Liga chamadas do mesmo trabalho sem criar arquivo no modo padrão:
  - URLs canônicas já devolvidas pela metabusca (com página e posição);
  - assinaturas MinHash dos textos já lidos no trabalho (com referência);
  - contagem de chamadas por endpoint de API pública.

Tetos em memória: até 256 trabalhos (descarte LRU), 5.000 URLs e 2.000
assinaturas por trabalho, com validade de 6 horas desde o último uso.
Sob custódia, a primeira busca do trabalho pode reabastecer o registro a partir
das linhas do MANIFESTO.jsonl.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable, Sequence
from typing import Any

MAX_TRABALHOS = 256
MAX_URLS_POR_TRABALHO = 5000
MAX_ASSINATURAS_POR_TRABALHO = 2000
TTL_TRABALHO_S = 6 * 3600


class RegistroTrabalho:
    """Estado em memória de um trabalho, protegido por trava própria."""

    def __init__(self, slug: str, *, relogio: Callable[[], float] = time.monotonic) -> None:
        self.slug = slug
        self._relogio = relogio
        self.trava = threading.Lock()
        self.atualizado_em: float = relogio()
        self._urls: OrderedDict[str, dict[str, int]] = OrderedDict()
        self._assinaturas: OrderedDict[str, tuple[int, ...]] = OrderedDict()
        self._chamadas_api: dict[str, int] = {}
        self._reabastecido: bool = False

    def tocar(self) -> None:
        self.atualizado_em = self._relogio()

    # ------------------------------------------------------------------ URLs da metabusca
    def buscar_url(self, url_canonica: str) -> dict[str, int] | None:
        with self.trava:
            self.tocar()
            ref = self._urls.get(url_canonica)
            return dict(ref) if ref is not None else None

    def anotar_url(self, url_canonica: str, *, pagina: int, n: int) -> dict[str, int] | None:
        """Registra a primeira ocorrência de uma URL canônica.

        Se já existir, devolve a referência anterior sem sobrescrever.
        Se for nova, grava e devolve None.
        """
        with self.trava:
            self.tocar()
            anterior = self._urls.get(url_canonica)
            if anterior is not None:
                return dict(anterior)
            self._inserir_url_unlocked(url_canonica, int(pagina), int(n))
            return None

    def _inserir_url_unlocked(self, url_canonica: str, pagina: int, n: int) -> None:
        self._urls[url_canonica] = {"pagina": pagina, "n": n}
        while len(self._urls) > MAX_URLS_POR_TRABALHO:
            self._urls.popitem(last=False)

    # ------------------------------------------------------------------ assinaturas de texto
    def listar_assinaturas(self) -> list[tuple[str, tuple[int, ...]]]:
        with self.trava:
            self.tocar()
            return list(self._assinaturas.items())

    def _inserir_assinatura_unlocked(self, referencia: str, assinatura: tuple[int, ...]) -> None:
        self._assinaturas[referencia] = assinatura
        while len(self._assinaturas) > MAX_ASSINATURAS_POR_TRABALHO:
            self._assinaturas.popitem(last=False)

    def comparar_e_anotar_assinatura(
        self,
        referencia: str,
        assinatura: Sequence[int],
        *,
        semelhanca: Callable[[Sequence[int], Sequence[int]], float],
        limiar: float = 0.9,
    ) -> str | None:
        """Compara contra assinaturas já vistas e anota a nova sob a mesma trava.

        Devolve a referência do primeiro texto parecido (semelhança >= limiar),
        ou None quando o texto é inédito no trabalho.
        """
        ass_tupla = tuple(int(x) for x in assinatura)
        with self.trava:
            self.tocar()
            encontrada: str | None = None
            for ref_existente, ass_existente in self._assinaturas.items():
                if ref_existente == referencia:
                    continue
                if semelhanca(ass_existente, ass_tupla) >= limiar:
                    encontrada = ref_existente
                    break
            if referencia not in self._assinaturas:
                self._inserir_assinatura_unlocked(referencia, ass_tupla)
            return encontrada

    # ------------------------------------------------------------------ chamadas de API
    def chamadas_api(self, endpoint_id: str) -> int:
        with self.trava:
            self.tocar()
            return self._chamadas_api.get(endpoint_id, 0)

    def registrar_chamada_api(self, endpoint_id: str, *, teto: int) -> int | None:
        """Incrementa a contagem do endpoint se abaixo do teto.

        Devolve a nova contagem (1..teto) ou None se já atingiu o teto.
        """
        with self.trava:
            self.tocar()
            atual = self._chamadas_api.get(endpoint_id, 0)
            if atual >= teto:
                return None
            novo = atual + 1
            self._chamadas_api[endpoint_id] = novo
            return novo

    # ------------------------------------------------------------------ reabastecimento
    def _reabastecer_consulta_unlocked(self, ln: dict[str, Any]) -> None:
        pag = ln.get("pagina")
        pag_int = int(pag) if isinstance(pag, int) else 1
        for item in ln.get("urls_canonicas") or []:
            if isinstance(item, dict) and item.get("url"):
                u = str(item["url"])
                if u not in self._urls:
                    self._inserir_url_unlocked(u, int(item.get("pagina") or pag_int), int(item.get("n") or 0))

    def _reabastecer_leitura_unlocked(self, ln: dict[str, Any]) -> None:
        if ln.get("nao_achado"):
            return
        ass = ln.get("assinatura_minhash")
        if not isinstance(ass, list) or not ass:
            return
        ref = str(ln["n"]) if isinstance(ln.get("n"), int) else str(ln.get("url") or "")
        if ref and ref not in self._assinaturas:
            self._inserir_assinatura_unlocked(ref, tuple(int(x) for x in ass))

    def _reabastecer_api_unlocked(self, ln: dict[str, Any]) -> None:
        ep = ln.get("endpoint")
        if ep and ln.get("acao") != "listar":
            chave = str(ep)
            self._chamadas_api[chave] = self._chamadas_api.get(chave, 0) + 1

    def reabastecer_do_manifesto(self, linhas: Iterable[dict[str, Any]]) -> None:
        """Reabastece URLs, assinaturas e chamadas de API a partir do manifesto (uma vez)."""
        with self.trava:
            if self._reabastecido:
                return
            self._reabastecido = True
            self.tocar()
            for ln in linhas:
                ato = ln.get("ato")
                if ato == "consultar":
                    self._reabastecer_consulta_unlocked(ln)
                elif ato == "api":
                    self._reabastecer_api_unlocked(ln)
                elif ato == "ler":
                    self._reabastecer_leitura_unlocked(ln)


class MemoriaTrabalhos:
    """Registro de trabalhos em processo com limite LRU e expiração por ociosidade."""

    def __init__(
        self,
        *,
        max_trabalhos: int = MAX_TRABALHOS,
        ttl_s: float = TTL_TRABALHO_S,
        relogio: Callable[[], float] = time.monotonic,
    ) -> None:
        self._max_trabalhos = int(max_trabalhos)
        self._ttl_s = float(ttl_s)
        self._relogio = relogio
        self._lock = threading.Lock()
        self._itens: OrderedDict[str, RegistroTrabalho] = OrderedDict()

    def _expurgar_expirados_unlocked(self, agora: float) -> None:
        expirados = [
            slug
            for slug, reg in self._itens.items()
            if (agora - reg.atualizado_em) > self._ttl_s
        ]
        for slug in expirados:
            self._itens.pop(slug, None)

    def obter(
        self,
        slug: str,
        *,
        linhas_manifesto: Iterable[dict[str, Any]] | None = None,
    ) -> RegistroTrabalho:
        agora = self._relogio()
        with self._lock:
            self._expurgar_expirados_unlocked(agora)
            reg = self._itens.get(slug)
            if reg is None:
                reg = RegistroTrabalho(slug, relogio=self._relogio)
                self._itens[slug] = reg
                while len(self._itens) > self._max_trabalhos:
                    self._itens.popitem(last=False)
            else:
                self._itens.move_to_end(slug)
                reg.tocar()
        if linhas_manifesto is not None:
            reg.reabastecer_do_manifesto(linhas_manifesto)
        return reg

    def esquecer(self, slug: str) -> bool:
        """Remove o registro em cache de um trabalho descartado sob trava."""
        with self._lock:
            return self._itens.pop(slug, None) is not None

    def tamanho(self) -> int:
        with self._lock:
            self._expurgar_expirados_unlocked(self._relogio())
            return len(self._itens)
