"""Despachante comum de ajuda (degraus 1 e 2) e de recusas de uso (saída 2).

Serve o artefato compilado `projecoes/current/ajuda/<verbo>.yaml` quando presente; na falta
dele em bancada antes da compilação, monta os degraus a partir de `registro/verbos/<verbo>.yaml`
e `registro/atos.yaml` sem tocar rede nem banco, com aviso de uma linha em `stderr`.
"""
from __future__ import annotations

import difflib
import json
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# Auto-reexec no Python do venv harness quando chamado pelo python3 do sistema sem PyYAML.
try:
    import yaml as _yaml
except ModuleNotFoundError:  # pragma: no cover
    _VENV_PY = Path(os.environ.get("PLATAFIRMA_RELEASE", "/opt/platafirma/current")) / "venv" / "harness" / "bin" / "python"
    if _VENV_PY.is_file() and Path(sys.executable).resolve() != _VENV_PY.resolve():
        os.execv(str(_VENV_PY), [str(_VENV_PY), *sys.argv])
    raise

from cliente_io.recusa import Recusa, escrever_lista

from .degraus import (
    EspecificacaoAjuda,
    OpcoesCarregamentoEspecificacao,
    carregar_especificacao_fontes,
    montar_ajuda_ato,
    montar_ajuda_subcomando,
    montar_ajuda_verbo,
)

MARCAS_AJUDA_FLAG = frozenset({"--help", "--ajuda", "-h"})
MARCAS_AJUDA_PALAVRA = frozenset({"ajuda", "help"})
SAIDA_USO = 2
MIN_ARGS_CLI = 2


@dataclass(frozen=True, slots=True)
class DetalheRecusaUso:
    """Campos específicos ao construir uma recusa de uso (saída 2)."""

    codigo: str = "forma-invalida"
    onde: str = ""
    recebido: str = ""
    regra: str = ""
    cura: str = ""
    proximo: str = ""
    diagnostico: str = ""
    fatos: Mapping[str, Any] = field(default_factory=dict)
    args: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class RespostaDespacho:
    """Desfecho de uma tentativa de atender ajuda ou recusa de uso."""

    atendido: bool
    saida: int = 0
    stdout: str = ""
    stderr: str = ""
    recusa: Recusa | None = None
    verbo: str = ""
    ato: str = ""


@dataclass(frozen=True, slots=True)
class _ContextoVerbo:
    raiz: Path
    compilado: dict[str, Any] | None
    espec: EspecificacaoAjuda
    verbo_dados: dict[str, Any]
    catalogo_atos: dict[str, Any]

    @property
    def aviso_offline(self) -> str:
        if self.compilado is not None:
            return ""
        v = self.espec.verbo
        return f"ajuda: aviso: artefato compilado projecoes/current/ajuda/{v}.yaml ausente; servindo das fontes locais\n"

    def texto_verbo(self) -> str:
        if self.compilado and "ajuda_verbo" in self.compilado:
            return str(self.compilado["ajuda_verbo"])
        return montar_ajuda_verbo(self.espec)

    def texto_ato(self, nome_ato: str) -> str:
        atos_comp = self.compilado.get("ajuda_atos") if self.compilado else None
        if isinstance(atos_comp, Mapping):
            if nome_ato in atos_comp:
                return str(atos_comp[nome_ato])
            ato_obj = self.espec.ato_por_nome(nome_ato)
            if ato_obj is not None and ato_obj.nome in atos_comp:
                return str(atos_comp[ato_obj.nome])
        return montar_ajuda_ato(self.espec, nome_ato) or ""

    def texto_subcomando(self, nome_ato: str, nome_sub: str) -> str | None:
        atos_comp = self.compilado.get("ajuda_atos") if self.compilado else None
        if isinstance(atos_comp, Mapping):
            chave = f"{nome_ato} {nome_sub}"
            if chave in atos_comp:
                return str(atos_comp[chave])
            ato_obj = self.espec.ato_por_nome(nome_ato)
            if ato_obj is not None:
                chave_can = f"{ato_obj.nome} {nome_sub}"
                if chave_can in atos_comp:
                    return str(atos_comp[chave_can])
        return montar_ajuda_subcomando(self.espec, nome_ato, nome_sub)


def _raiz_padrao() -> Path:
    env_dir = os.environ.get("PF_HARNESS_DIR", "").strip()
    if env_dir:
        return Path(env_dir).resolve()
    return Path(__file__).resolve().parents[2]


def _caminho_projecao_ajuda(rel: str) -> Path:
    override = (os.environ.get("PF_PROJECOES_DIR") or "").strip()
    if override:
        return Path(override) / "current" / rel
    prod_raiz = (
        os.environ.get("PROD_RAIZ")
        or os.environ.get("PF_RELEASE_RAIZ")
        or os.environ.get("PLATAFIRMA_RELEASE_RAIZ")
        or "/opt/platafirma"
    ).strip()
    return Path(prod_raiz) / "projecoes" / "current" / rel


def _carregar_artefato_compilado(verbo: str, arvore: Path | None) -> dict[str, Any] | None:
    candidatos: list[Path] = []
    if arvore is not None:
        candidatos.append(arvore / "registro" / "ajuda" / f"{verbo}.yaml")
    candidatos.append(_caminho_projecao_ajuda(f"ajuda/{verbo}.yaml"))
    for caminho in candidatos:
        if caminho.is_file():
            bruto = _yaml.safe_load(caminho.read_text(encoding="utf-8"))
            if isinstance(bruto, Mapping):
                return dict(bruto)
    return None


def _carregar_contexto(verbo: str, arvore: Path | None = None) -> _ContextoVerbo:
    raiz = arvore or _raiz_padrao()
    compilado = _carregar_artefato_compilado(verbo, arvore)
    frase_comp = str(compilado.get("frase") or "").strip() if compilado else None
    classes_comp = compilado.get("classes") if compilado and isinstance(compilado.get("classes"), list) else None
    tem_ficha_comp = bool(compilado["tem_ficha"]) if compilado and "tem_ficha" in compilado else None
    espec, verbo_dados, catalogo_atos = carregar_especificacao_fontes(
        verbo,
        raiz,
        opcoes=OpcoesCarregamentoEspecificacao(
            frase=frase_comp or None,
            classes=classes_comp,
            tem_ficha=tem_ficha_comp,
        ),
    )
    return _ContextoVerbo(
        raiz=raiz,
        compilado=compilado,
        espec=espec,
        verbo_dados=verbo_dados,
        catalogo_atos=catalogo_atos,
    )


def _renderizar_campos_classe(verbo: str, classe: str, arvore: Path) -> tuple[str | None, str]:
    """Delega a fatia de campos de uma classe a `ajuda.classes`, quando presente."""
    try:
        from . import classes as mod_classes  # type: ignore[attr-defined]
    except ImportError:
        return None, f"{verbo}: módulo de campos de classe indisponível para '{classe}'\n"
    render = getattr(mod_classes, "renderizar_ajuda_classe", None)
    if callable(render):
        return render(verbo, classe, arvore=arvore)
    return None, f"{verbo}: classe '{classe}' sem renderizador registrado\n"


def _mesclar_mapa_strings(comuns: Any, proprias: Any) -> dict[str, str]:
    mapa: dict[str, str] = {}
    for fonte in (comuns, proprias):
        if isinstance(fonte, Mapping):
            for k, v in fonte.items():
                mapa[str(k).strip()] = str(v).strip()
    return mapa


def _sugerir_ato(recebido: str | None, ctx: _ContextoVerbo) -> tuple[str, bool]:
    """Devolve `(ato_sugerido, veio_de_variante)` pertencente ao verbo, ou `("", False)` sem sugestão."""
    if not isinstance(recebido, str) or not recebido.strip():
        return "", False
    nomes_atos = [a.nome for a in ctx.espec.atos]
    variantes = _mesclar_mapa_strings(
        ctx.catalogo_atos.get("variantes_comuns"),
        ctx.verbo_dados.get("variantes"),
    )
    alvo_var = variantes.get(recebido)
    if alvo_var and alvo_var in nomes_atos:
        return alvo_var, True
    proximos = difflib.get_close_matches(recebido, nomes_atos, n=1, cutoff=0.6)
    if proximos:
        return proximos[0], False
    return "", False


def construir_recusa_ato(
    verbo: str,
    recebido: str | None,
    *,
    arvore: Path | None = None,
) -> Recusa:
    """Constrói `Recusa` (saída 2) para ato inexistente ou variante falada em escrita."""
    ctx = _carregar_contexto(verbo, arvore)
    nomes_atos = [a.nome for a in ctx.espec.atos]
    recebido_limpo = recebido if isinstance(recebido, str) else ""
    sugerido, eh_variante = _sugerir_ato(recebido_limpo, ctx)
    ato_obj = ctx.espec.ato_por_nome(sugerido) if sugerido else None

    if eh_variante and ato_obj is not None and ato_obj.escrita:
        return Recusa(
            codigo="variante-em-escrita",
            onde=f"{verbo} <ato>",
            recebido=recebido_limpo,
            fatos={"variante": recebido_limpo, "ato_canonico": sugerido},
            saida=SAIDA_USO,
        )

    lista_atos = ", ".join(nomes_atos)
    if not recebido_limpo.strip():
        return Recusa(
            codigo="argumento-ausente",
            onde=f"{verbo} <ato>",
            recebido="",
            fatos={"argumento": "<ato>", "formato": f"um de: {lista_atos}"},
            saida=SAIDA_USO,
        )

    fatos_ato: dict[str, Any] = {"ato": recebido_limpo}
    if sugerido:
        fatos_ato["ato_sugerido"] = sugerido
    return Recusa(
        codigo="ato-desconhecido",
        onde=f"{verbo} <ato>",
        recebido=recebido_limpo,
        fatos=fatos_ato,
        saida=SAIDA_USO,
    )


def _nome_curto_flag(decl_flag: str) -> str:
    token = decl_flag.strip().split()[0]
    return token.split("=", 1)[0] if "=" in token else token


def _recusa_flag_sem_ato(
    ctx: _ContextoVerbo,
    verbo: str,
    flag_recebida: str,
    escopo_override: str | None,
) -> Recusa:
    _ = ctx
    escopo_nome = (escopo_override or "").strip() or verbo
    flag_limpa = flag_recebida.split("=", 1)[0].strip()
    return Recusa(
        codigo="flag-desconhecida",
        onde=escopo_nome,
        recebido=flag_recebida,
        fatos={"flag": flag_limpa},
        saida=SAIDA_USO,
    )


def construir_recusa_flag(
    verbo: str,
    ato: str | None,
    flag_recebida: str,
    *,
    subcomando: str | None = None,
    flags_validas_override: Sequence[str] | None = None,
    escopo_override: str | None = None,
    arvore: Path | None = None,
) -> Recusa:
    """Constrói `Recusa` (saída 2) para opção desconhecida num ato ou subcomando válido."""
    ctx = _carregar_contexto(verbo, arvore)
    ato_limpo = ato.strip() if isinstance(ato, str) else ""
    if not ato_limpo:
        return _recusa_flag_sem_ato(ctx, verbo, flag_recebida, escopo_override)
    ato_obj = ctx.espec.ato_por_nome(ato_limpo)
    if ato_obj is None:
        return construir_recusa_ato(verbo, ato_limpo, arvore=ctx.raiz)
    ato = ato_obj.nome

    sub_limpo = (subcomando or "").strip()
    sub_obj = ato_obj.subcomando_por_nome(sub_limpo) if sub_limpo else None
    if sub_obj is not None:
        alvo_flags = sub_obj.flags
        escopo_ajuda = f"{verbo} {ato} {sub_obj.nome}"
        escopo_nome = (escopo_override or "").strip() or escopo_ajuda
        regra_escopo = f"O subcomando `{escopo_nome}` só aceita as opções declaradas na sua sinopse."
    else:
        alvo_flags = ato_obj.flags
        escopo_ajuda = f"{verbo} {ato}"
        escopo_nome = (escopo_override or "").strip() or escopo_ajuda
        regra_escopo = f"O ato `{escopo_nome}` só aceita as opções declaradas na sua sinopse."

    if flags_validas_override is not None:
        flags_validas = [str(f).strip() for f in flags_validas_override if str(f).strip()]
    else:
        flags_validas = []
        for item in alvo_flags:
            flags_validas.append(_nome_curto_flag(item.flag))
            flags_validas.extend(item.aliases)

    variantes_f = _mesclar_mapa_strings(
        ctx.catalogo_atos.get("variantes_flag_comuns"),
        ctx.verbo_dados.get("variantes_flag"),
    )
    _ = (escopo_ajuda, regra_escopo)
    flag_limpa = flag_recebida.split("=", 1)[0].strip()
    if flag_limpa in flags_validas:
        return Recusa(
            codigo="combinacao-invalida",
            onde=escopo_nome,
            recebido=flag_recebida,
            fatos={
                "opcoes": [flag_limpa],
                "motivo_conflito": f"a opção não vale neste modo de {escopo_nome}",
            },
            saida=SAIDA_USO,
        )

    sugerida = variantes_f.get(flag_limpa)
    if sugerida and (sugerida == flag_limpa or sugerida not in flags_validas):
        sugerida = None
    if not sugerida and flags_validas:
        nucleo_recebido = flag_limpa.lstrip("-")
        mapa_nucleo: dict[str, str] = {}
        for f in flags_validas:
            if f != flag_limpa:
                nucleo = f.lstrip("-")
                if nucleo and nucleo not in mapa_nucleo:
                    mapa_nucleo[nucleo] = f
        if nucleo_recebido and mapa_nucleo:
            proximas = difflib.get_close_matches(nucleo_recebido, list(mapa_nucleo), n=1, cutoff=0.75)
            if proximas:
                sugerida = mapa_nucleo[proximas[0]]

    fatos_flag: dict[str, Any] = {"flag": flag_limpa}
    if sugerida and sugerida != flag_limpa and sugerida in flags_validas:
        fatos_flag["equivalente"] = sugerida
    if flags_validas:
        fatos_flag["aceitas"] = list(dict.fromkeys(flags_validas))

    return Recusa(
        codigo="flag-desconhecida",
        onde=escopo_nome,
        recebido=flag_recebida,
        fatos=fatos_flag,
        saida=SAIDA_USO,
    )


def construir_recusa_uso(
    verbo: str,
    ato: str,
    detalhe: DetalheRecusaUso | None = None,
    *,
    arvore: Path | None = None,
) -> Recusa:
    """Constrói `Recusa` (saída 2) com código comum de sintaxe e fatos estruturados."""
    det = detalhe or DetalheRecusaUso()
    ctx = _carregar_contexto(verbo, arvore)
    ato_obj = ctx.espec.ato_por_nome(ato)
    ato_ref = ato_obj.nome if ato_obj is not None else (ctx.espec.atos[0].nome if ctx.espec.atos else "ler")
    codigo_final, fatos_uso = _normalizar_sintaxe_uso(det, verbo, ato_ref)
    return Recusa(
        codigo=codigo_final,
        onde=det.onde or f"{verbo} {ato}".strip(),
        recebido=det.recebido,
        fatos=fatos_uso,
        args=det.args,
        saida=SAIDA_USO,
    )


def _normalizar_sintaxe_uso(det: DetalheRecusaUso, verbo: str, ato_ref: str) -> tuple[str, dict[str, Any]]:
    fatos = dict(det.fatos)
    codigo = det.codigo.strip() or "forma-invalida"
    if codigo == "argumento-invalido":
        if fatos.get("validos"):
            codigo = "valor-fora-da-lista"
        elif fatos.get("excedente"):
            codigo = "argumento-excedente"
        elif fatos.get("opcoes"):
            codigo = "combinacao-invalida"
        elif fatos.get("argumento") or not det.recebido or det.recebido == "(ausente)":
            codigo = "argumento-ausente"
        else:
            codigo = "forma-invalida"
    if codigo == "argumento-ausente" and "argumento" not in fatos:
        extraido = det.onde.removeprefix(f"{verbo} {ato_ref}").strip()
        if extraido and extraido != det.onde.strip() and (extraido.startswith("-") or extraido.startswith("<")):
            fatos["argumento"] = extraido
    elif codigo == "argumento-excedente" and "excedente" not in fatos and det.recebido:
        fatos["excedente"] = det.recebido
    elif codigo == "flag-desconhecida" and "flag" not in fatos and det.recebido:
        fatos["flag"] = det.recebido.split("=", 1)[0].strip()
    return codigo, fatos


def construir_recusa_argumento_ausente(
    verbo: str,
    ato: str,
    argumento: str,
    *,
    formato: str = "",
    onde: str = "",
    args: Sequence[str] = (),
) -> Recusa:
    """Constrói `Recusa` (saída 2) com o código comum `argumento-ausente`."""
    fatos: dict[str, Any] = {"argumento": argumento}
    if formato:
        fatos["formato"] = formato
    return Recusa(
        codigo="argumento-ausente",
        onde=onde or f"{verbo} {ato}".strip(),
        recebido="",
        fatos=fatos,
        args=tuple(args),
        saida=SAIDA_USO,
    )


def construir_recusa_valor_fora_da_lista(
    verbo: str,
    ato: str,
    campo: str,
    valor: str,
    validos: Sequence[str],
    *,
    equivalente: str = "",
    onde: str = "",
    args: Sequence[str] = (),
) -> Recusa:
    """Constrói `Recusa` (saída 2) com o código comum `valor-fora-da-lista`."""
    fatos: dict[str, Any] = {"campo": campo, "valor": valor, "validos": list(validos)}
    if equivalente:
        fatos["equivalente"] = equivalente
    return Recusa(
        codigo="valor-fora-da-lista",
        onde=onde or f"{verbo} {ato}".strip(),
        recebido=valor,
        fatos=fatos,
        args=tuple(args),
        saida=SAIDA_USO,
    )


def construir_recusa_argumento_excedente(
    verbo: str,
    ato: str,
    excedente: str,
    *,
    aceitos: str = "",
    onde: str = "",
    args: Sequence[str] = (),
) -> Recusa:
    """Constrói `Recusa` (saída 2) com o código comum `argumento-excedente`."""
    fatos: dict[str, Any] = {"excedente": excedente}
    if aceitos:
        fatos["aceitos"] = aceitos
    return Recusa(
        codigo="argumento-excedente",
        onde=onde or f"{verbo} {ato}".strip(),
        recebido=excedente,
        fatos=fatos,
        args=tuple(args),
        saida=SAIDA_USO,
    )


def construir_recusa_combinacao_invalida(
    verbo: str,
    ato: str,
    opcoes: Sequence[str],
    *,
    motivo_conflito: str = "",
    onde: str = "",
    args: Sequence[str] = (),
) -> Recusa:
    """Constrói `Recusa` (saída 2) com o código comum `combinacao-invalida`."""
    fatos: dict[str, Any] = {"opcoes": list(opcoes)}
    if motivo_conflito:
        fatos["motivo_conflito"] = motivo_conflito
    return Recusa(
        codigo="combinacao-invalida",
        onde=onde or f"{verbo} {ato}".strip(),
        recebido=" ".join(opcoes),
        fatos=fatos,
        args=tuple(args),
        saida=SAIDA_USO,
    )


def _atender_ajuda_subcomando(
    ctx: _ContextoVerbo, nome_ato: str, palavras: Sequence[str]
) -> RespostaDespacho | None:
    """Ajuda do subcomando que abre `palavras`, ou None quando a primeira palavra não é um subcomando.

    No subcomando que se desdobra por balde, a palavra logo depois dele é o nome do balde: devolve a ajuda
    desse balde, ou a recusa com os nomes certos. Sem a lista compilada, sai o texto geral.
    """
    texto = ctx.texto_subcomando(nome_ato, palavras[0])
    if texto is None:
        return None
    ato = ctx.espec.ato_por_nome(nome_ato)
    sub = ato.subcomando_por_nome(palavras[0]) if ato is not None else None
    balde = palavras[1] if len(palavras) > 1 and not palavras[1].startswith("-") else ""
    baldes = (ctx.compilado or {}).get("baldes")
    if balde and baldes and sub is not None and sub.campos_por_balde is not None:
        if balde not in baldes:
            verbo = ctx.espec.verbo
            parecidos = difflib.get_close_matches(balde, baldes, n=1, cutoff=0.6)
            rec = construir_recusa_valor_fora_da_lista(
                verbo,
                ato.nome,
                "balde",
                balde,
                baldes,
                equivalente=parecidos[0] if parecidos else "",
                onde=f"{verbo} {ato.nome} {sub.nome} <slug> --help",
            )
            return RespostaDespacho(atendido=True, saida=SAIDA_USO, recusa=rec, verbo=verbo, ato=ato.nome)
        texto = str(ctx.compilado["ajuda_atos"].get(f"{ato.nome} {sub.nome} {balde}", texto))
    return RespostaDespacho(atendido=True, saida=0, stdout=texto, stderr=ctx.aviso_offline)


def _atender_ajuda_direta(ctx: _ContextoVerbo, resto: Sequence[str]) -> RespostaDespacho:
    verbo = ctx.espec.verbo
    alvos = [tok for tok in resto if tok not in MARCAS_AJUDA_FLAG and tok not in MARCAS_AJUDA_PALAVRA]
    if not alvos:
        return RespostaDespacho(atendido=True, saida=0, stdout=ctx.texto_verbo(), stderr=ctx.aviso_offline)

    alvo = alvos[0]
    if ctx.espec.ato_por_nome(alvo) is not None:
        if len(alvos) >= MIN_ARGS_CLI:
            resposta_sub = _atender_ajuda_subcomando(ctx, alvo, alvos[1:])
            if resposta_sub is not None:
                return resposta_sub
        return RespostaDespacho(atendido=True, saida=0, stdout=ctx.texto_ato(alvo), stderr=ctx.aviso_offline)

    if ctx.espec.multiclasse:
        texto_c, erro_c = _renderizar_campos_classe(verbo, alvo, ctx.raiz)
        if texto_c is not None:
            return RespostaDespacho(atendido=True, saida=0, stdout=texto_c, stderr=ctx.aviso_offline)
        ato_base = ctx.espec.atos[0].nome if ctx.espec.atos else "ler"
        rec = construir_recusa_uso(
            verbo,
            ato_base,
            DetalheRecusaUso(
                codigo="classe-desconhecida",
                onde=f"{verbo} --help <classe>",
                recebido=alvo,
                regra=f"A classe pedida na ajuda de {verbo} precisa estar gravada no catálogo.",
                cura=erro_c.strip(),
            ),
            arvore=ctx.raiz,
        )
        return RespostaDespacho(atendido=True, saida=SAIDA_USO, recusa=rec, verbo=verbo, ato=ato_base)

    return RespostaDespacho(
        atendido=True,
        saida=SAIDA_USO,
        recusa=construir_recusa_ato(verbo, alvo, arvore=ctx.raiz),
        verbo=verbo,
        ato="",
    )


def _atender_ajuda_pos_ato(ctx: _ContextoVerbo, ato_pedido: str, resto: Sequence[str]) -> RespostaDespacho:
    verbo = ctx.espec.verbo
    if ctx.espec.ato_por_nome(ato_pedido) is None:
        return RespostaDespacho(
            atendido=True,
            saida=SAIDA_USO,
            recusa=construir_recusa_ato(verbo, ato_pedido, arvore=ctx.raiz),
            verbo=verbo,
            ato="",
        )

    posicionais_ato = [tok for tok in resto if tok not in MARCAS_AJUDA_FLAG and not tok.startswith("-")]
    if posicionais_ato:
        resposta_sub = _atender_ajuda_subcomando(ctx, ato_pedido, resto[resto.index(posicionais_ato[0]) :])
        if resposta_sub is not None:
            return resposta_sub

    texto_ato = ctx.texto_ato(ato_pedido)
    if ctx.espec.multiclasse and posicionais_ato:
        texto_c, _ = _renderizar_campos_classe(verbo, posicionais_ato[0], ctx.raiz)
        if texto_c is not None:
            combinado = texto_ato.rstrip("\n") + "\n\n" + texto_c
            return RespostaDespacho(atendido=True, saida=0, stdout=combinado, stderr=ctx.aviso_offline)

    return RespostaDespacho(atendido=True, saida=0, stdout=texto_ato, stderr=ctx.aviso_offline)


def avaliar_pedido_ajuda(
    verbo: str,
    argv: Sequence[str],
    *,
    arvore: Path | None = None,
) -> RespostaDespacho:
    """Avalia se `argv` pede ajuda (degrau 1, degrau 2 ou fatia de classe) e monta a resposta."""
    args = list(argv)
    if not args:
        ctx = _carregar_contexto(verbo, arvore)
        if ctx.espec.ato_padrao:
            return RespostaDespacho(atendido=False)
        return RespostaDespacho(atendido=True, saida=0, stdout=ctx.texto_verbo(), stderr=ctx.aviso_offline)

    antes_sep = args[: args.index("--")] if "--" in args else args
    primeiro = antes_sep[0] if antes_sep else ""
    resto = antes_sep[1:] if len(antes_sep) > 1 else []
    eh_direta = primeiro in MARCAS_AJUDA_FLAG or primeiro in MARCAS_AJUDA_PALAVRA
    tem_flag_ajuda = any(tok in MARCAS_AJUDA_FLAG for tok in antes_sep)

    if eh_direta:
        return _atender_ajuda_direta(_carregar_contexto(verbo, arvore), resto)
    if tem_flag_ajuda:
        return _atender_ajuda_pos_ato(_carregar_contexto(verbo, arvore), primeiro, resto)
    return RespostaDespacho(atendido=False)


def emitir_resposta(resp: RespostaDespacho, *, diagnostico_stderr: str = "") -> int:
    """Escreve `stdout`/`stderr` e delega a `Recusa` ao desfechante, devolvendo o código de saída."""
    if resp.stderr:
        sys.stderr.write(resp.stderr)
    if diagnostico_stderr and resp.recusa is None:
        texto_diag = diagnostico_stderr if diagnostico_stderr.endswith("\n") else diagnostico_stderr + "\n"
        sys.stderr.write(texto_diag)
    if resp.stdout:
        sys.stdout.write(resp.stdout)
    if resp.recusa is not None:
        return escrever_lista([resp.recusa], verbo=resp.verbo, ato=resp.ato)
    return resp.saida


def _emitir_recusa(rec: Recusa, diagnostico: str = "", *, verbo: str = "", ato: str = "") -> int:
    return emitir_resposta(
        RespostaDespacho(atendido=True, saida=SAIDA_USO, recusa=rec, verbo=verbo, ato=ato),
        diagnostico_stderr=diagnostico,
    )


def atender_ajuda_se_pedida(verbo: str, argv: Sequence[str], *, arvore: Path | None = None) -> int | None:
    """Se `argv` pedir ajuda, escreve a saída correspondente e devolve o código (`0` ou `2`); senão `None`."""
    resp = avaliar_pedido_ajuda(verbo, argv, arvore=arvore)
    if not resp.atendido:
        return None
    return emitir_resposta(resp)


def recusar_ato(verbo: str, recebido: str | None, *, diagnostico: str = "", arvore: Path | None = None) -> int:
    """Emite recusa estruturada de saída 2 para ato desconhecido ou variante em escrita."""
    return _emitir_recusa(construir_recusa_ato(verbo, recebido, arvore=arvore), diagnostico, verbo=verbo, ato="")


def recusar_flag(
    verbo: str,
    ato: str | None,
    flag_recebida: str,
    *,
    subcomando: str | None = None,
    flags_validas_override: Sequence[str] | None = None,
    escopo_override: str | None = None,
    diagnostico: str = "",
    arvore: Path | None = None,
) -> int:
    """Emite recusa estruturada de saída 2 para opção desconhecida."""
    ato_limpo = ato.strip() if isinstance(ato, str) else ""
    return _emitir_recusa(
        construir_recusa_flag(
            verbo,
            ato,
            flag_recebida,
            subcomando=subcomando,
            flags_validas_override=flags_validas_override,
            escopo_override=escopo_override,
            arvore=arvore,
        ),
        diagnostico,
        verbo=verbo,
        ato=ato_limpo,
    )


def recusar_uso(
    verbo: str,
    ato: str,
    detalhe: DetalheRecusaUso | None = None,
    *,
    arvore: Path | None = None,
) -> int:
    """Emite recusa estruturada de saída 2 para erro de forma/argumento."""
    det = detalhe or DetalheRecusaUso()
    return _emitir_recusa(
        construir_recusa_uso(verbo, ato, det, arvore=arvore),
        det.diagnostico,
        verbo=verbo,
        ato=ato.strip(),
    )


def _separar_traco(argv: Sequence[str]) -> tuple[list[str], list[str]]:
    itens = list(argv)
    if "--" in itens:
        idx = itens.index("--")
        return itens[:idx], itens[idx + 1 :]
    return itens, []


_OPCOES_FATOS_ESCALARES = frozenset(
    {"argumento", "formato", "campo", "valor", "equivalente", "excedente", "aceitos", "motivo-conflito", "flag"}
)
_OPCOES_FATOS_LISTA = frozenset({"validos", "opcoes", "aceitas"})


def _registrar_opcao_recusa(chave: str, val: str, valores: dict[str, str], fatos: dict[str, Any]) -> None:
    if chave in valores:
        valores[chave] = val
    elif chave == "fatos-json":
        try:
            lido = json.loads(val)
        except ValueError:
            return
        if isinstance(lido, Mapping):
            fatos.update(lido)
    elif chave in _OPCOES_FATOS_ESCALARES:
        fatos[chave.replace("-", "_")] = val
    elif chave in _OPCOES_FATOS_LISTA:
        itens = [item.strip() for item in val.split(",") if item.strip()]
        if itens:
            fatos[chave] = itens


def _parse_opcoes_recusa_uso(opcoes: Sequence[str]) -> DetalheRecusaUso:
    valores: dict[str, str] = {
        "codigo": "forma-invalida",
        "onde": "",
        "recebido": "",
        "regra": "",
        "cura": "",
        "proximo": "",
        "diagnostico": "",
    }
    fatos: dict[str, Any] = {}
    conhecidas = set(valores) | _OPCOES_FATOS_ESCALARES | _OPCOES_FATOS_LISTA | {"fatos-json"}
    i = 0
    total = len(opcoes)
    while i < total:
        tok = opcoes[i]
        if tok.startswith("--"):
            corpo = tok[2:]
            if "=" in corpo:
                chave, val = corpo.split("=", 1)
                _registrar_opcao_recusa(chave, val, valores, fatos)
                i += 1
                continue
            if corpo in conhecidas and i + 1 < total:
                _registrar_opcao_recusa(corpo, opcoes[i + 1], valores, fatos)
                i += 2
                continue
        i += 1
    return DetalheRecusaUso(
        codigo=valores["codigo"],
        onde=valores["onde"],
        recebido=valores["recebido"],
        regra=valores["regra"],
        cura=valores["cura"],
        proximo=valores["proximo"],
        diagnostico=valores["diagnostico"],
        fatos=fatos,
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Interface de linha de comando invocada por `lib/ajuda/servir.sh`."""
    bruto = list(sys.argv[1:] if argv is None else argv)
    if len(bruto) < MIN_ARGS_CLI:
        sys.stderr.write("ajuda.servir: uso interno: <modo> <verbo> [opções] [-- <args>...]\n")
        return SAIDA_USO

    modo, verbo = bruto[0], bruto[1]
    cabeca, cauda = _separar_traco(bruto[2:])

    if modo == "mostrar":
        rc = atender_ajuda_se_pedida(verbo, cauda)
        return (atender_ajuda_se_pedida(verbo, ["--help"]) or 0) if rc is None else rc
    if modo == "recusar-ato":
        recebido = cauda[0] if cauda else (cabeca[0] if cabeca else "")
        return recusar_ato(verbo, recebido)
    if modo == "recusar-flag":
        ato = cabeca[0] if cabeca else ""
        subcomando: str | None = None
        if " " in ato.strip():
            partes_ato = ato.strip().split(None, 1)
            ato, subcomando = partes_ato[0], partes_ato[1]
        elif len(cabeca) > 1 and cauda:
            subcomando = cabeca[1]
        flag = cauda[0] if cauda else (cabeca[1] if len(cabeca) > 1 else "")
        return recusar_flag(verbo, ato, flag, subcomando=subcomando)
    if modo == "recusar-uso":
        ato = cabeca[0] if cabeca else ""
        return recusar_uso(verbo, ato, _parse_opcoes_recusa_uso(cabeca[1:]))

    sys.stderr.write(f"ajuda.servir: modo desconhecido '{modo}'\n")
    return SAIDA_USO


if __name__ == "__main__":
    raise SystemExit(main())
