"""As ligações e processos do fichário que a composição e a abertura leem, pelo leitor único (política 0012):
postura-preferencial, da persona à postura que é o perfil dela; ativa, do cenário à circunstância; e processos_de_rotina,
os processos gravados com entrega rotina, os gatilhos que os disparam e as capacidades que produzem. Só leitura.

Nada abre conexão com o banco da casa: cada consulta é uma chamada `ler` ou `listar` ao leitor único (soquete). Sem o
leitor, quem chama decide: o perfil ainda se lê da linha «Postura preferencial» da persona; a ligação ativa não tem
outra fonte. O leitor se injeta em `Ligacoes(leitor=...)` nos testes.
"""

from __future__ import annotations

import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_LIB = str(Path(__file__).resolve().parents[1])
if _LIB not in sys.path:
    sys.path.insert(0, _LIB)

_CLASSE_DAS_CLASSES = "shape"
_ENTREGA_ROTINA = ("entrega", "rotina")
_LIMITE = 500
# As classes das peças do roteiro, na ordem em que se procura a classe de uma chave humana sem prefixo.
_CLASSES_DO_ROTEIRO = ("persona", "postura", "chapeu", "cultura", "ritual")


class SemBanco(Exception):
    """O leitor único não respondeu (nem o fichário por trás dele)."""


@dataclass(frozen=True)
class FichaDeProcesso:
    chave: str
    gatilhos: tuple[str, ...] = ()
    produz: tuple[str, ...] = ()
    classe: str = ""
    conteudo: str = ""

    def __post_init__(self) -> None:
        g_bruto: Iterable[str] | str = self.gatilhos
        p_bruto: Iterable[str] | str = self.produz
        g_tup = (g_bruto,) if isinstance(g_bruto, str) else tuple(g for g in (g_bruto or ()) if g)
        p_tup = (p_bruto,) if isinstance(p_bruto, str) else tuple(p for p in (p_bruto or ()) if p)
        classe = self.classe or (self.chave.split(":", 1)[0] if ":" in self.chave else "")
        object.__setattr__(self, "gatilhos", g_tup)
        object.__setattr__(self, "produz", p_tup)
        object.__setattr__(self, "classe", classe)

    @property
    def slug(self) -> str:
        return self.chave.split(":", 1)[1] if ":" in self.chave else self.chave

    @property
    def gatilho(self) -> str | None:
        return self.gatilhos[0] if self.gatilhos else None

    @property
    def resultado(self) -> str | None:
        return self.produz[0] if self.produz else None


def _chave(classe: str, nome: str) -> str:
    return nome if ":" in nome else f"{classe}:{nome}"


def _ligacao(ficha: Mapping[str, Any], sentido: str, *nomes: str) -> list[str]:
    ligs = ficha.get("ligacoes")
    bloco = ligs.get(sentido) if isinstance(ligs, Mapping) else None
    alvos: list[str] = []
    for nome in nomes:
        brutos = bloco.get(nome) if isinstance(bloco, Mapping) else None
        # O lote compacta a ligação de um alvo só em texto; a de vários vem em lista.
        if isinstance(brutos, str):
            brutos = [brutos]
        alvos.extend(str(a) for a in brutos or ())
    return alvos


def _tem_valor(bruto: Any, valor: str) -> bool:
    """O atributo do lote vale `valor`: texto quando tem um valor só, lista quando tem vários."""
    if isinstance(bruto, (list, tuple)):
        return any(str(v) == valor for v in bruto)
    return str(bruto) == valor if bruto is not None else False


class Ligacoes:
    """As consultas da abertura, cada uma como chamada ao leitor único."""

    def __init__(self, leitor: Any = None) -> None:
        self._leitor = leitor
        self._lotes: dict[str, list[dict[str, Any]]] = {}

    def _fichas(self) -> Any:
        try:
            import fichas_operacionais
        except ImportError:
            from lib import fichas_operacionais
        return fichas_operacionais

    def _ler(self, chave: str) -> dict[str, Any] | None:
        fo = self._fichas()
        try:
            return fo.ler_ficha(chave, self._leitor)
        except fo.LeitorIndisponivel as erro:
            raise SemBanco(str(erro).splitlines()[0][:200]) from None
        except Exception as erro:  # noqa: BLE001 — driver ausente, soquete, rede: tudo é «não consegui olhar»
            raise SemBanco(f"{type(erro).__name__}: {str(erro).splitlines()[0][:200] if str(erro) else ''}") from None

    def _existe(self, chave: str) -> bool:
        """A chave tem ficha? O `ler` devolve o JSON da ficha ou, na classe com documento, o documento: os dois provam."""
        fo = self._fichas()
        try:
            return fo.chave_existe(chave, self._leitor)
        except fo.LeitorIndisponivel as erro:
            raise SemBanco(str(erro).splitlines()[0][:200]) from None
        except Exception as erro:  # noqa: BLE001 — soquete, rede: tudo é «não consegui olhar»
            raise SemBanco(f"{type(erro).__name__}: {str(erro).splitlines()[0][:200] if str(erro) else ''}") from None

    def _lote(self, classe: str) -> list[dict[str, Any]]:
        """As fichas da classe inteira (`ler_fichas_da_classe`): o `ler` de classe com documento devolve o documento."""
        if classe not in self._lotes:
            fo = self._fichas()
            try:
                self._lotes[classe] = fo.fichas_do_lote(classe, self._leitor)
            except fo.LeitorIndisponivel as erro:
                raise SemBanco(str(erro).splitlines()[0][:200]) from None
            except Exception as erro:  # noqa: BLE001 — soquete, rede: tudo é «não consegui olhar»
                raise SemBanco(f"{type(erro).__name__}: {str(erro).splitlines()[0][:200] if str(erro) else ''}") from None
        return self._lotes[classe]

    def _ler_da_classe(self, classe: str, nome: str) -> dict[str, Any] | None:
        """A ficha da classe pelo nome, com ou sem o prefixo: a chave humana nem sempre leva a classe (`ti`, `vigilante`)."""
        slug = nome.removeprefix(f"{classe}:")
        for ficha in self._lote(classe):
            if str(ficha.get("chave") or "").removeprefix(f"{classe}:") == slug:
                return ficha
        return None

    def perfil(self, cadeira: str) -> str | None:
        """O slug da postura que a ligação postura-preferencial/prefere da persona aponta, ou None quando ela não tem a ligação."""
        ficha = self._ler_da_classe("persona", cadeira)
        if ficha is None:
            return None
        for alvo in _ligacao(ficha, "saida", "postura-preferencial", "prefere"):
            if ":" not in alvo or alvo.startswith("postura:"):
                return alvo.removeprefix("postura:")
        return None

    def ativadas(self, cenarios: list[str]) -> dict[str, str]:
        """cenário -> circunstância que ele ativa, para os cenários dados."""
        saida: dict[str, str] = {}
        for cenario in dict.fromkeys(c.removeprefix("cenario:") for c in cenarios):
            ficha = self._ler_da_classe("cenario", cenario)
            if ficha is None:
                continue
            for alvo in _ligacao(ficha, "saida", "ativa"):
                if ":" not in alvo or alvo.startswith("circunstancia:"):
                    saida[cenario] = alvo.removeprefix("circunstancia:")
                    break
        return saida

    def fichas_existentes(self, chaves: list[str]) -> set[str]:
        """As chaves humanas, entre as dadas, que têm ficha: só essas valem como etiqueta e destinatário da mensagem
        (S4335, decisões 5271 e 5274)."""
        return {c for c in dict.fromkeys(chaves) if c and self._existe(c)}

    def processos_de_rotina(self) -> list[FichaDeProcesso]:
        """Os processos gravados com entrega rotina, cada um com os gatilhos que o disparam e as capacidades que produz.

        As classes são as que declaram a propriedade `entrega` nas restrições da ficha de classe, lidas do lote de
        `shape` (as restrições já vêm com as herdadas), porque a morada de banco do leitor não desce às classes filhas
        (DT 1521). Em cada uma, a rotina é a ficha do lote com `entrega` igual a `rotina`, lida dos dados, porque o
        `listar` do leitor devolve a classe inteira mesmo com o filtro de propriedade. Os gatilhos são a ligação
        `dispara`, de entrada no processo, e as capacidades a ligação `produz`, de saída.
        """
        fo = self._fichas()
        try:
            classes = self._classes_com_propriedade(_ENTREGA_ROTINA[0])
            achadas: list[tuple[str, dict[str, Any]]] = []
            for classe in classes:
                for ficha in self._lote(classe):
                    dados = ficha.get("dados") if isinstance(ficha.get("dados"), Mapping) else {}
                    if _tem_valor(dados.get(_ENTREGA_ROTINA[0]), _ENTREGA_ROTINA[1]):
                        achadas.append((classe, ficha))
            disparados = self._disparados_por_gatilho() if achadas else {}
            processos = []
            for classe, ficha in sorted(achadas, key=lambda par: (par[0], str(par[1].get("chave") or ""))):
                slug = str(ficha.get("chave") or "").removeprefix(f"{classe}:")
                gatilhos = [g for g in _ligacao(ficha, "chegada", "dispara") if ":" not in g or g.startswith("gatilho:")]
                gatilhos += disparados.get(slug, [])
                produz = _ligacao(ficha, "saida", "produz")
                chave = _chave(classe, slug)
                processos.append(
                    FichaDeProcesso(
                        chave=chave,
                        gatilhos=tuple(sorted(set(gatilhos))),
                        produz=tuple(sorted(set(produz))),
                        classe=str(ficha.get("classe") or ""),
                    )
                )
            return processos
        except fo.LeitorIndisponivel as erro:
            raise SemBanco(str(erro).splitlines()[0][:200]) from None
        except Exception as erro:  # noqa: BLE001 — soquete, rede: tudo é «não consegui olhar»
            raise SemBanco(f"{type(erro).__name__}: {str(erro).splitlines()[0][:200] if str(erro) else ''}") from None

    def _classes_com_propriedade(self, propriedade: str) -> list[str]:
        """Os slugs das classes cuja ficha de classe declara `propriedade` entre as restrições."""
        classes: set[str] = set()
        for shape in self._lote(_CLASSE_DAS_CLASSES):
            dados = shape.get("dados") if isinstance(shape.get("dados"), Mapping) else {}
            restricoes = dados.get("restricoes") or ()
            if any(isinstance(r, Mapping) and r.get("propriedade") == propriedade for r in restricoes):
                classes.add(str(shape.get("chave") or "").split(":", 1)[-1])
        return sorted(c for c in classes if c)

    def _disparados_por_gatilho(self) -> dict[str, list[str]]:
        """processo (slug) -> gatilhos que o disparam: a ligação `dispara` sai do gatilho e chega no processo."""
        saida: dict[str, list[str]] = {}
        for gatilho in self._lote("gatilho"):
            chave = str(gatilho.get("chave") or "")
            for alvo in _ligacao(gatilho, "saida", "dispara"):
                slug = alvo.split(":", 1)[-1]
                saida.setdefault(slug, []).append(chave if ":" in chave else f"gatilho:{chave}")
        return saida

    def construido_de(self, roteiro: str = "porta") -> list[tuple[str, str] | tuple[str, str, int]]:
        """As peças (classe, chave_humana, posicao) ligadas por `construido-de`/`deriva-de` à ficha do roteiro.

        O leitor devolve cada lista de ligações ordenada pela `posicao` da ligação, e por isso o índice na lista é a
        posição. O alvo vem como a chave humana da ficha, que nem sempre leva a classe (`ti`, `vigilante`): a classe
        desse alvo sai das fichas do lote de cada classe do roteiro.
        """
        slug = roteiro.removeprefix("roteiro:")
        ficha = self._ler(f"roteiro:{slug}")
        if ficha is None:
            return []
        alvos = _ligacao(ficha, "saida", "construido-de", "deriva-de")
        classe_de = self._classes_das_chaves([a for a in alvos if ":" not in a])
        saida: list[tuple[str, str] | tuple[str, str, int]] = []
        for posicao, alvo in enumerate(alvos):
            classe = alvo.split(":", 1)[0] if ":" in alvo else classe_de.get(alvo, "")
            if classe:
                saida.append((classe, alvo, posicao))
        return saida

    def _classes_das_chaves(self, chaves: list[str]) -> dict[str, str]:
        """chave humana sem prefixo -> classe, pelas fichas do lote de cada classe do roteiro."""
        if not chaves:
            return {}
        procuradas = set(chaves)
        achadas: dict[str, str] = {}
        for classe in _CLASSES_DO_ROTEIRO:
            for ficha in self._lote(classe):
                chave = str(ficha.get("chave") or "")
                for forma in (chave, chave.removeprefix(f"{classe}:")):
                    if forma in procuradas:
                        achadas.setdefault(forma, classe)
            if procuradas <= achadas.keys():
                break
        return achadas

