"""Textos do desfecho: onde, regra, cura e próxima chamada, com os fatos do caso.

Um marcador `{fato}` sem valor nunca chega à fita: o texto que o usa sai, e o nome do
fato entra em `faltaram`.
"""

import re
import shlex
from collections.abc import Mapping
from dataclasses import dataclass

_RE_MARCADOR = re.compile(r"\{([a-zA-Z0-9_-]+)\}")
_RE_LACUNA = re.compile(r"<([^<>]+)>")
_RE_PALAVRA = re.compile(r"""(?:[^\s"']|"[^"]*"|'[^']*')+""")
_RE_SEM_ASPAS = re.compile(r"[\w@%+=:,./<>-]+")
_RE_NOME = re.compile(r"[a-z][a-z0-9_-]*")


@dataclass(frozen=True, slots=True)
class _Textos:
    onde: str = ""
    regra: str = ""
    cura: str = ""
    proximo: str = ""
    chamada: Mapping | None = None
    molde: str = "base"
    desvio: str | None = None
    faltaram: tuple = ()


class _FatoAusente(LookupError):
    def __init__(self, nomes):
        self.nomes = tuple(nomes)
        super().__init__(", ".join(self.nomes))


def _em_texto(valor):
    if valor is None:
        return ""
    if isinstance(valor, bool):
        return "true" if valor else "false"
    if isinstance(valor, (list, tuple)):
        return ", ".join(filter(None, map(_em_texto, valor)))
    return " ".join(str(valor).split())


def _valores_do_caso(verbo, ato, fatos, tabela):
    """Fatos com valor, mais verbo, ato e operação quando a chamada tem ajuda que se abra."""
    valores = {nome: texto for nome, valor in fatos.items() if (texto := _em_texto(valor))}
    for nome in ("verbo", "ato", "operacao"):
        valores.pop(nome, None)
    if verbo in tabela.verbos_compilados:
        valores["verbo"] = verbo
        if _RE_NOME.fullmatch(ato):
            valores["ato"] = ato
    operacoes = tabela.operacoes
    operacao = operacoes.get(verbo, {}).get(ato) or operacoes.get("comum", {}).get(ato)
    if operacao:
        valores["operacao"] = operacao
    return valores


def _ausentes(texto, valores):
    return [nome for nome in dict.fromkeys(_RE_MARCADOR.findall(texto)) if nome not in valores]


def _preencher(texto, valores):
    if faltam := _ausentes(texto, valores):
        raise _FatoAusente(faltam)
    return _RE_MARCADOR.sub(lambda achado: valores[achado[1]], texto).strip()


def _citar(palavra):
    return palavra if _RE_SEM_ASPAS.fullmatch(palavra) else shlex.quote(palavra)


def _palavras(modelo, valores):
    """Separa antes de preencher, para o valor com espaço continuar um argumento só."""
    return [_preencher(palavra, valores) for palavra in shlex.split(modelo)]


def _comando_em_texto(modelo, valores):
    if _RE_MARCADOR.fullmatch(modelo.strip()):
        # O fato é o comando inteiro, como o verbo dono da operação.
        return _preencher(modelo, valores)
    if faltam := _ausentes(modelo, valores):
        raise _FatoAusente(faltam)
    return " ".join(
        " ".join(map(_citar, _palavras(palavra, valores))) if _RE_MARCADOR.search(palavra) else palavra
        for palavra in _RE_PALAVRA.findall(modelo)
    )


def _lacunas(palavras):
    return list(dict.fromkeys(nome for palavra in palavras for nome in _RE_LACUNA.findall(palavra)))


def _chamada(verbo, ato, args, preencher=(), **extras):
    chamada = {"verbo": verbo, "ato": ato, "args": list(args)}
    if lacunas := list(dict.fromkeys([*preencher, *_lacunas(args)])):
        chamada["preencher"] = lacunas
    return {**chamada, **extras}


def _estruturar(comando, verbos_da_porta):
    """Vira estrutura só o comando que abre com verbo da porta; o verbo nunca é adivinhado."""
    try:
        palavras = shlex.split(comando)
    except ValueError:
        return None
    if not palavras or palavras[0] not in verbos_da_porta:
        return None
    tem_ato = len(palavras) > 1 and _RE_NOME.fullmatch(palavras[1])
    return _chamada(palavras[0], palavras[1] if tem_ato else "", palavras[2 if tem_ato else 1 :])


def _posicao(args, opcao):
    for indice, palavra in enumerate(args):
        if palavra == opcao or (opcao.startswith("--") and palavra.startswith(f"{opcao}=")):
            return indice
    raise ValueError(f"a chamada não traz {opcao}")


def _refazer(forma, args, valores):
    """Refaz os argumentos: `retirar` com duas palavras («--x <valor>») leva também o valor."""
    novos = list(args)
    for modelo in forma.get("retirar") or ():
        opcao, *valor = shlex.split(modelo)
        indice = _posicao(novos, opcao)
        leva_valor = bool(valor) and novos[indice] == opcao
        del novos[indice : indice + (2 if leva_valor else 1)]
    for opcao, modelo in (forma.get("trocar") or {}).items():
        indice, valor = _posicao(novos, opcao), _preencher(modelo, valores)
        if not opcao.startswith("-"):
            novos[indice] = valor
        elif novos[indice] != opcao:
            novos[indice] = f"{opcao}={valor}"
        elif indice + 1 < len(novos):
            novos[indice + 1] = valor
        else:
            raise ValueError(f"{opcao} veio sem valor para trocar")
    for modelo in forma.get("acrescentar") or ():
        novos.extend(_palavras(modelo, valores))
    return novos


def _proximo_do_molde(forma, caso, valores):
    tipo = forma["tipo"]
    if tipo == "ao_dono":
        texto = _preencher(forma["texto"], valores)
        return texto, {"ao_dono": texto}
    if tipo == "chama":
        verbo, ato = _preencher(forma["verbo"], valores), _preencher(forma["ato"], valores)
        args = [_preencher(arg, valores) for arg in forma["args"]]
        chamada = _chamada(verbo, ato, args, forma.get("preencher") or ())
    else:
        extras, pendentes = {}, list(forma.get("preencher") or ())
        args = list(caso.args)
        if tipo == "refaz":
            args = _refazer(forma, args, valores)
        elif tipo == "repete":
            extras = {"apos_s": forma["apos_s"], "mesmo_pedido": forma["mesmo_pedido"]}
            tem_pedido = any(arg == "--pedido" or arg.startswith("--pedido=") for arg in args)
            if forma["mesmo_pedido"] and caso.pedido and not tem_pedido:
                args += ["--pedido", caso.pedido]
        else:
            raise ValueError(f"forma de próxima chamada desconhecida: {tipo}")
        if caso.tem_stdin:
            pendentes.append("stdin")
        chamada = _chamada(caso.verbo, caso.ato, args, pendentes, **extras)
    comando = [chamada["verbo"], chamada["ato"], *chamada["args"]]
    return " ".join(_citar(palavra) for palavra in comando if palavra), chamada


def _montar_molde(molde, caso, valores):
    exigidos = [nome for nome in molde["exige_fatos"] if nome not in valores]
    if exigidos:
        raise _FatoAusente(exigidos)
    proximo, chamada = _proximo_do_molde(molde["proximo"], caso, valores)
    return _Textos(
        onde=_preencher(molde.get("onde") or "", valores),
        regra=_preencher(molde.get("regra") or "", valores),
        cura=_preencher(molde["cura"], valores),
        proximo=proximo,
        chamada=chamada,
        molde=molde["id"],
    )


def _gatilho(texto, valores):
    """O gatilho que cita verbo ou ato sem ajuda que se abra fica fora da cura."""
    return "" if _ausentes(texto, valores) else _preencher(texto, valores)


def _montar_textos(entrada, caso, valores, verbos_da_porta):
    """Primeiro molde que serve ao ato e tem os fatos; sem ele, os textos do código."""
    desvio, faltaram = None, []
    for molde in entrada.get("moldes") or ():
        if molde.get("atos") and caso.ato not in molde["atos"]:
            continue
        try:
            textos = _montar_molde(molde, caso, valores)
        except _FatoAusente as exc:
            desvio = desvio or "fato-ausente"
            faltaram.extend(exc.nomes)
        except (ValueError, KeyError, TypeError, AttributeError):
            desvio = "falha-de-molde"
        else:
            return _com_regra(textos, entrada, valores)

    try:
        proximo = _comando_em_texto(entrada["proximo"], valores)
    except _FatoAusente as exc:
        proximo, desvio = "", desvio or "fato-ausente"
        faltaram.extend(exc.nomes)
    except ValueError:
        proximo, desvio = "", "falha-de-molde"
    cura = entrada["cura"]
    if faltam := _ausentes(cura, valores):
        cura, desvio = "", desvio or "fato-ausente"
        faltaram.extend(faltam)
    textos = _Textos(
        cura=_preencher(cura, valores) or _gatilho(entrada["gatilho_de_retorno"], valores),
        proximo=proximo,
        chamada=_estruturar(proximo, verbos_da_porta),
        desvio=desvio,
        faltaram=tuple(dict.fromkeys(faltaram)),
    )
    return _com_regra(textos, entrada, valores)


def _com_regra(textos, entrada, valores):
    if textos.regra or _ausentes(entrada["regra"], valores):
        return textos
    campos = {nome: getattr(textos, nome) for nome in _Textos.__slots__}
    return _Textos(**{**campos, "regra": _preencher(entrada["regra"], valores)})


def _ja_dito(comando, texto):
    """O comando aparece por extenso no texto, sem ser pedaço de outra palavra."""
    return bool(comando) and re.search(rf"(?<![\w-]){re.escape(comando)}(?![\w-])", texto) is not None


def _em_uma_linha(frase, cura, proximo):
    partes = [frase, cura, f"Próxima chamada: {proximo}" if proximo else ""]
    return " ".join(parte for parte in partes if parte)
