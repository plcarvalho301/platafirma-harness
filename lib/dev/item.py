# componente: componente:verbo-repo
"""O nome que o card dá à bancada, ao ramo e à ficha da mudança, e as bancadas abertas que respondem por ele.

A contagem de cards recomeça todo ano, e por isso o card nascido a partir de 2027 leva o ano no nome:
`1`, `0001` e `2027.0001` dão `27.0001`, e `inc-1` dá `inc-27.0001`. O card de 2026 segue pelo número que
se escreveu, que é o das bancadas e fichas que já existem.
"""
from __future__ import annotations

import re
from pathlib import Path

from rastreador.cliente import ClienteRastreador, ErroAPI
from rastreador.estagio import ler_situacao, referencia_de_card

_PRIMEIRO_ANO_NO_NOME = 2027
_PRAZO_RASTREADOR_S = 2.0
_RE_PARTES = re.compile(
    r"(?:(?P<antes>pe|inc|ideia)-)?(?:(?:20)?(?P<ano>\d{2})\.)?(?P<numero>\d+)(?:\.(?P<depois>pe|inc|ideia))?"
)


def nome_do_item(item: str) -> str:
    """O item com o ano quando ele é card de 2027 em diante; nos outros casos, como veio.

    Só o rastreador sabe de que ano é o número escrito sem ele. Com o rastreador mudo, o item segue como
    veio, porque a bancada também serve para consertar o próprio rastreador.
    """
    ref = referencia_de_card(item)
    partes = _RE_PARTES.fullmatch(ref) if ref else None
    if partes is not None and partes["ano"] is None:
        try:
            situacao = ler_situacao(ClienteRastreador(prazo_s=_PRAZO_RASTREADOR_S), ref or "")
        except ErroAPI:
            return item
        partes = _RE_PARTES.fullmatch(situacao.chave) if situacao else None
    if partes is None or partes["ano"] is None or 2000 + int(partes["ano"]) < _PRIMEIRO_ANO_NO_NOME:
        return item
    sigla = partes["antes"] or partes["depois"]
    nome = f"{partes['ano']}.{int(partes['numero']):04d}"
    return f"{sigla}-{nome}" if sigla else nome


def nomes_da_bancada(chave: str) -> tuple[str, ...]:
    """Os nomes de pasta que a bancada do card pode ter em `wt/<repositorio>/`.

    O card de 2026 abre bancada pelo número escrito, com ou sem o ano; o de 2027 em diante, pelo nome
    que `nome_do_item` dá. Chave que não é de card vale só como veio.
    """
    bruta = (chave or "").strip().lower()
    ref = referencia_de_card(bruta)
    partes = _RE_PARTES.fullmatch(ref) if ref else None
    if ref is None or partes is None:
        return (bruta,) if bruta else ()
    nomes = [bruta, ref]
    ano, numero = partes["ano"], partes["numero"]
    sigla = partes["antes"] or partes["depois"]
    if ano is not None and 2000 + int(ano) >= _PRIMEIRO_ANO_NO_NOME:
        nome = f"{ano}.{int(numero):04d}"
        nomes.append(f"{sigla}-{nome}" if sigla else nome)
    elif sigla is None:
        nomes += [numero, str(int(numero))]
        if ano is not None:
            nomes += [f"20{ano}.{numero}", f"{ano}.{numero}"]
    return tuple(dict.fromkeys(n for n in nomes if n))


def bancadas_abertas_do_card(raiz: Path, chave: str) -> list[str]:
    """As bancadas abertas do card, como `<repositório> <pasta>`, lidas em `<raiz>/wt`.

    Conta a pasta exata e a pasta `<nome>-*`, as mesmas que `dev` acha pela chave do card.
    """
    wt = raiz / "wt"
    if not wt.is_dir():
        return []
    nomes = nomes_da_bancada(chave)
    achadas: list[str] = []
    for repo_dir in sorted(wt.iterdir()):
        if not repo_dir.is_dir() or repo_dir.name.startswith("."):
            continue
        vistas: set[str] = set()
        for nome in nomes:
            for pasta in (repo_dir / nome, *sorted(repo_dir.glob(f"{nome}-*"))):
                if pasta.name not in vistas and pasta.is_dir() and (pasta / ".git").exists():
                    vistas.add(pasta.name)
                    achadas.append(f"{repo_dir.name} {pasta.name}")
    return achadas
