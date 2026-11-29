"""fichas_operacionais — motor, serviço e instrumento lidos das fichas pelo leitor único (política 0012).

Os verbos que operam o motor e a sonda não leem arquivo de cópia: leem a ficha de `motor`, `servico` e
`instrumento` pelo `ClienteLeitor` (stdlib, soquete do leitor único), só pelas formas `ler` e `listar`.
Leitor fora do ar: `LeitorIndisponivel` (saída 3, dependência indisponível), que nomeia o leitor. Nunca cai para
arquivo local.

O que a ficha guarda (referencias/classes/{motor,servico,instrumento}.md na casa):
- motor: `enderecos`, `bancos`, `ajustes` e `nao-e-ajuste` (a instância inteira, um valor por atributo);
- servico HTTP local: `conteiner`, `endereco-http` e `token-em`, mais a ligação `faz-parte-de` da stack;
- instrumento: `padrao-s`, a cadência padrão da sonda; a ligação `faz-parte-de` aponta o serviço ou a stack.

Em testes, o leitor se injeta por `abrir_leitor` (monkeypatch) ou por `PF_LEITOR_SOCKET` apontando a um soquete falso.
"""
from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

_LIB = str(Path(__file__).resolve().parent)
if _LIB not in sys.path:
    sys.path.insert(0, _LIB)

SAIDA_DEPENDENCIA_INDISPONIVEL = 3
LEITOR = "leitor único (soquete /run/platafirma/leitor/leitor.sock)"
CLASSE_MOTOR = "motor"
CLASSE_SERVICO = "servico"
CLASSE_INSTRUMENTO = "instrumento"
EIXOS = ("rede", "ram", "vram", "cpu")
PADRAO_S = 60
_LIMITE = 500
_PAGINAS_MAX = 200
_RE_CURSOR = re.compile(r"--cursor\s+(\S+)")


class LeitorIndisponivel(RuntimeError):
    """O leitor único não respondeu: dependência indisponível (saída 3)."""

    saida = SAIDA_DEPENDENCIA_INDISPONIVEL


def abrir_leitor() -> Any:
    """O cliente do leitor único (soquete padrão ou `PF_LEITOR_SOCKET`)."""
    from cliente_io.leitor import ClienteLeitor

    return ClienteLeitor()


def _contexto() -> Any:
    from cliente_io.leitor import ContextoChamada

    return ContextoChamada(
        sujeito=os.environ.get("PF_CADEIRA") or "ti",
        sessao_id=os.environ.get("PF_SESSAO_ID") or None,
        ordem_id=os.environ.get("PF_ORDEM_ID") or None,
        verbo="busca",
        origem_autenticada="fichas-operacionais",
        origem_declarada="fichas-operacionais",
        prazo_ms=30_000,
    )


def _indisponivel(detalhe: str) -> LeitorIndisponivel:
    return LeitorIndisponivel(f"{LEITOR} indisponível: {detalhe}")


def _chamar(operacao: str, leitor: Any, *args: Any, **kw: Any) -> Mapping[str, Any]:
    from cliente_io.leitor import ErroClienteLeitor

    try:
        resp = getattr(leitor, operacao)(_contexto(), *args, **kw)
    except ErroClienteLeitor as exc:
        raise _indisponivel(f"{exc.recusa.codigo}: {exc.recusa.cura}") from exc
    except OSError as exc:
        raise _indisponivel(str(exc)) from exc
    if not isinstance(resp, Mapping):
        raise _indisponivel("resposta ilegível")
    return resp


def _recusa_de(resp: Mapping[str, Any]) -> Mapping[str, Any]:
    rec = resp.get("recusa")
    return rec if isinstance(rec, Mapping) else {}


def _ficha_json(texto: str, chave: str) -> dict[str, Any]:
    try:
        ficha = json.loads(texto)
    except ValueError as exc:
        raise _indisponivel(f"ficha {chave} ilegível") from exc
    if not isinstance(ficha, dict):
        raise _indisponivel(f"ficha {chave} ilegível")
    return ficha


def _item_da_resposta(resp: Mapping[str, Any]) -> Mapping[str, Any]:
    """O item da chave pedida: o leitor responde `resultados` (lista) ou, para uma chave só, `resultado` + `ok`."""
    itens = resp.get("resultados")
    if isinstance(itens, list) and itens and isinstance(itens[0], Mapping):
        return itens[0]
    if isinstance(resp.get("resultado"), Mapping):
        return {"ok": bool(resp.get("ok", True)), "resultado": resp["resultado"]}
    if resp.get("ok") is False and _recusa_de(resp):
        return {"ok": False, "recusa": _recusa_de(resp)}
    raise _indisponivel("resposta sem resultado")


def ler_ficha(chave: str, leitor: Any = None) -> dict[str, Any] | None:
    """A ficha inteira (`dados` e `ligacoes`) da chave, ou None se a chave não existe."""
    from cliente_io.leitor import INTEIRO_MAX, SeletorParte

    cli = leitor if leitor is not None else abrir_leitor()
    pedaco = ""
    offset: int | None = None
    versao: str | None = None
    for _ in range(_PAGINAS_MAX):
        sel = SeletorParte(inteiro=True, max_bytes=INTEIRO_MAX, offset=offset, versao_pedida=versao)
        resp = _chamar("ler", cli, [chave], seletor=sel)
        item = _item_da_resposta(resp)
        if not isinstance(item, Mapping) or not item.get("ok"):
            rec = _recusa_de(item) if isinstance(item, Mapping) else {}
            if str(rec.get("saida") or "") in {"3", "5"} or str(rec.get("codigo") or "") in {
                "morada-sem-resposta", "tempo-esgotado", "dependencia-indisponivel", "leitor-ocupado",
            }:
                raise _indisponivel(str(rec.get("cura") or rec.get("codigo")))
            return None
        res = item.get("resultado")
        if not isinstance(res, Mapping):
            raise _indisponivel(f"ficha {chave} sem resultado")
        pedaco += str(res.get("conteudo") or "")
        if not res.get("parcial"):
            return _ficha_json(pedaco, chave)
        faixa = res.get("bytes") or [0, len(pedaco.encode("utf-8"))]
        offset = int(faixa[1])
        versao = str(res.get("versao") or "") or None
    raise _indisponivel(f"ficha {chave} longa demais")


def listar_chaves(classe: str, leitor: Any = None) -> list[str]:
    """As chaves das fichas da classe, pela forma `listar`."""
    cli = leitor if leitor is not None else abrir_leitor()
    chaves: list[str] = []
    cursor: str | None = None
    for _ in range(_PAGINAS_MAX):
        resp = _chamar("listar", cli, classe, limite=_LIMITE, cursor=cursor)
        if not resp.get("ok"):
            rec = _recusa_de(resp)
            raise _indisponivel(str(rec.get("cura") or rec.get("codigo") or "recusa"))
        res = resp.get("resultado") if isinstance(resp.get("resultado"), Mapping) else {}
        for it in res.get("itens") or ():
            chave = str(it.get("chave") if isinstance(it, Mapping) else it).strip()
            if chave:
                chaves.append(chave)
        cursor = str(res.get("cursor") or "") or None
        if cursor is None:
            achado = _RE_CURSOR.search(str(res.get("proximo") or ""))
            cursor = achado.group(1) if achado else None
        if not res.get("parcial") or cursor is None:
            return chaves
    raise _indisponivel(f"lista de {classe} longa demais")


def fichas_da_classe(classe: str, leitor: Any = None) -> list[dict[str, Any]]:
    """Todas as fichas vigentes da classe (listar + ler por chave)."""
    cli = leitor if leitor is not None else abrir_leitor()
    fichas: list[dict[str, Any]] = []
    for chave in listar_chaves(classe, cli):
        ficha = ler_ficha(chave, cli)
        if ficha is not None:
            fichas.append(ficha)
    return fichas


def slugs_das_stacks(leitor: Any = None) -> list[str]:
    """Os slugs das fichas de `stack` (o catálogo de stacks válidas), pela forma `listar`."""
    return sorted({_slug(c) for c in listar_chaves("stack", leitor)})


def main(argv: list[str] | None = None) -> int:
    """`stacks`: um slug por linha. Leitor fora do ar: sai 3 nomeando o leitor."""
    args = list(sys.argv[1:] if argv is None else argv)
    if args != ["stacks"]:
        sys.stderr.write("uso: fichas_operacionais.py stacks\n")
        return 2
    try:
        slugs = slugs_das_stacks()
    except LeitorIndisponivel as e:
        sys.stderr.write(f"fichas_operacionais: dependencia-indisponivel: {e}\n")
        return SAIDA_DEPENDENCIA_INDISPONIVEL
    for slug in slugs:
        sys.stdout.write(f"{slug}\n")
    return 0


def _um(dados: Mapping[str, Any], nome: str) -> Any:
    valor = dados.get(nome)
    if isinstance(valor, list):
        return valor[0] if valor else None
    return valor


def _dados(ficha: Mapping[str, Any]) -> Mapping[str, Any]:
    d = ficha.get("dados")
    return d if isinstance(d, Mapping) else {}


def _saida(ficha: Mapping[str, Any], ligacao: str) -> list[str]:
    ligs = ficha.get("ligacoes")
    saida = ligs.get("saida") if isinstance(ligs, Mapping) else None
    alvos = saida.get(ligacao) if isinstance(saida, Mapping) else None
    return [str(a) for a in alvos or ()]


def _slug(chave: str) -> str:
    return str(chave).split(":", 1)[-1]


def instancia_do_motor(ficha: Mapping[str, Any]) -> dict[str, Any]:
    """A instância do motor como os verbos a usam: `enderecos`, banco, bancos e ajustes, de dentro da ficha."""
    d = _dados(ficha)
    base = _um(d, "enderecos")
    inst: dict[str, Any] = dict(base) if isinstance(base, Mapping) else {}
    inst["ajustes"] = [dict(a) for a in d.get("ajustes") or () if isinstance(a, Mapping)]
    bancos = _um(d, "bancos")
    if isinstance(bancos, Mapping):
        if "banco" in bancos:
            inst["banco"] = bancos["banco"]
        if "bancos" in bancos:
            inst["bancos"] = bancos["bancos"]
    nao = _um(d, "nao-e-ajuste")
    if isinstance(nao, Mapping):
        inst["nao_e_ajuste"] = dict(nao)
    return inst


def instancia_do_servico_http(ficha: Mapping[str, Any]) -> dict[str, Any]:
    """O serviço HTTP local (a marcação-api) como entrada de instância, sem ajustes."""
    d = _dados(ficha)
    slug = _slug(str(ficha.get("chave") or ""))
    stacks = [_slug(s) for s in _saida(ficha, "faz-parte-de")]
    return {
        "estado": "ativa",
        "tipo": slug.rsplit(":", 1)[-1],
        "container": _um(d, "conteiner"),
        "stack": stacks[0] if stacks else "",
        "endpoint": _um(d, "endereco-http"),
        "token_em": _um(d, "token-em"),
        "ajustes": [],
    }


def registro_instancias(leitor: Any = None) -> dict[str, dict[str, Any]]:
    """{instância: entrada}: os motores e o serviço HTTP da marcação, das fichas de `motor` e `servico`."""
    cli = leitor if leitor is not None else abrir_leitor()
    reg: dict[str, dict[str, Any]] = {}
    servicos_do_motor: set[str] = set()
    for ficha in fichas_da_classe(CLASSE_MOTOR, cli):
        inst = instancia_do_motor(ficha)
        servicos_do_motor.add(str(inst.get("container") or ""))
        reg[_slug(str(ficha.get("chave") or ""))] = inst
    ficha_marcacao = ler_ficha("servico:marcacao:marcacao-api", cli)
    if ficha_marcacao is not None:
        reg["marcacao"] = instancia_do_servico_http(ficha_marcacao)
    return dict(sorted(reg.items()))


def registro_cadencia(leitor: Any = None) -> dict[str, Any]:
    """A cadência da sonda das fichas de `instrumento`: `padrao_s`, `eixos`, `stacks` e `servicos`.

    O eixo é o último segmento da chave do instrumento (rede, ram, vram, cpu). Instrumento ligado por `faz-parte-de`
    a um serviço (`servico:<stack>:<serviço>`) vale para o serviço, `<stack>/<serviço>`; ligado a uma stack, para a stack.
    """
    cli = leitor if leitor is not None else abrir_leitor()
    eixos: dict[str, int] = {}
    stacks: dict[str, Any] = {}
    servicos: dict[str, Any] = {}
    for ficha in fichas_da_classe(CLASSE_INSTRUMENTO, cli):
        padrao = _um(_dados(ficha), "padrao-s")
        eixo = _slug(str(ficha.get("chave") or "")).rsplit(":", 1)[-1]
        if padrao is None or eixo not in EIXOS:
            continue
        pai = _saida(ficha, "faz-parte-de")
        alvo = pai[0] if pai else ""
        if alvo.startswith("servico:") and alvo.count(":") >= 2:  # noqa: PLR2004 -- servico:<stack>:<serviço>
            _, stack, serv = alvo.split(":", 2)
            servicos.setdefault(f"{stack}/{serv}", {})[eixo] = padrao
        elif alvo.startswith("stack:"):
            stacks.setdefault(_slug(alvo), {})[eixo] = padrao
        else:
            eixos[eixo] = padrao
    return {"padrao_s": PADRAO_S, "eixos": eixos, "stacks": stacks, "servicos": servicos}


if __name__ == "__main__":
    raise SystemExit(main())
