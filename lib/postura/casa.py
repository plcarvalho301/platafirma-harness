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
        alvos.extend(str(a) for a in brutos or ())
    return alvos


class Ligacoes:
    """As consultas da abertura, cada uma como chamada ao leitor único."""

    def __init__(self, leitor: Any = None) -> None:
        self._leitor = leitor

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
        ficha = self._ler(chave)
        return ficha is not None and str(ficha.get("chave") or "") in {chave, chave.split(":", 1)[-1]}

    def perfil(self, cadeira: str) -> str | None:
        """O slug da postura que a ligação postura-preferencial/prefere da persona aponta, ou None quando ela não tem a ligação."""
        ficha = self._ler(_chave("persona", cadeira))
        if ficha is None:
            return None
        for alvo in _ligacao(ficha, "saida", "postura-preferencial", "prefere"):
            if alvo.startswith("postura:"):
                return alvo.removeprefix("postura:")
        return None

    def ativadas(self, cenarios: list[str]) -> dict[str, str]:
        """cenário -> circunstância que ele ativa, para os cenários dados."""
        saida: dict[str, str] = {}
        for cenario in dict.fromkeys(c.removeprefix("cenario:") for c in cenarios):
            ficha = self._ler(f"cenario:{cenario}")
            if ficha is None:
                continue
            for alvo in _ligacao(ficha, "saida", "ativa"):
                if alvo.startswith("circunstancia:"):
                    saida[cenario] = alvo.removeprefix("circunstancia:")
                    break
        return saida

    def fichas_existentes(self, chaves: list[str]) -> set[str]:
        """As chaves humanas, entre as dadas, que têm ficha: só essas valem como etiqueta e destinatário da mensagem
        (S4335, decisões 5271 e 5274)."""
        return {c for c in dict.fromkeys(chaves) if c and self._existe(c)}

    def processos_de_rotina(self) -> list[FichaDeProcesso]:
        """Os processos gravados com entrega rotina, cada um com os gatilhos que o disparam e as capacidades que produz.

        As classes saem da lista de fichas de classe (`listar shape`); em cada uma, `listar <classe> --prop entrega=rotina`.
        Os gatilhos são a ligação `dispara`, de entrada no processo, e as capacidades a ligação `produz`, de saída.
        """
        fo = self._fichas()
        try:
            cli = self._leitor if self._leitor is not None else fo.abrir_leitor()
            classes = sorted({c.split(":", 1)[-1] for c in fo.listar_chaves(_CLASSE_DAS_CLASSES, cli)})
            achadas: list[str] = []
            for classe in classes:
                achadas.extend(self._listar_rotinas(fo, cli, classe))
            processos = []
            for chave in sorted(set(achadas)):
                ficha = fo.ler_ficha(chave, cli)
                if ficha is None:
                    continue
                gatilhos = [g for g in _ligacao(ficha, "chegada", "dispara") if g.startswith("gatilho:")]
                produz = _ligacao(ficha, "saida", "produz")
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

    @staticmethod
    def _listar_rotinas(fo: Any, cli: Any, classe: str) -> list[str]:
        """As chaves da classe com `entrega=rotina`; classe sem a propriedade (recusa do filtro) não tem rotina."""
        from cliente_io.leitor import FiltroCatalogo

        nome, valor = _ENTREGA_ROTINA
        resp = fo._chamar(  # a mesma chamada do pacote, com o filtro de propriedade
            "listar", cli, classe, filtros=(FiltroCatalogo(tipo="prop", nome=nome, valor=valor),), limite=_LIMITE
        )
        if not resp.get("ok"):
            return []
        res = resp.get("resultado") if isinstance(resp.get("resultado"), Mapping) else {}
        chaves = []
        for it in res.get("itens") or ():
            chave = str(it.get("chave") if isinstance(it, Mapping) else it).strip()
            if chave:
                chaves.append(chave)
        return chaves

    def construido_de(self, roteiro: str = "porta") -> list[tuple[str, str] | tuple[str, str, int]]:
        """As peças (classe, chave_humana) ligadas por `construido-de`/`deriva-de` à ficha do roteiro, na ordem da ficha."""
        slug = roteiro.removeprefix("roteiro:")
        ficha = self._ler(f"roteiro:{slug}")
        if ficha is None:
            return []
        saida: list[tuple[str, str] | tuple[str, str, int]] = []
        for alvo in _ligacao(ficha, "saida", "construido-de", "deriva-de"):
            classe = alvo.split(":", 1)[0] if ":" in alvo else ""
            saida.append((classe, alvo))
        return saida

