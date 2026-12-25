"""Montagem textual da ajuda do verbo (degrau 1) e da ajuda do ato (degrau 2).

O degrau 1 cabe em 4096 bytes e lista uma linha por ato com até dois exemplos.
O degrau 2 cabe em 2048 bytes e mostra apenas a sinopse POSIX, opções e exemplo do ato pedido.
"""
from __future__ import annotations

import os
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:
    import yaml as _yaml
except ModuleNotFoundError:  # pragma: no cover
    _yaml = None  # type: ignore[assignment]

TETO_VERBO_BYTES = 4096
TETO_ATO_BYTES = 2048


@dataclass(frozen=True, slots=True)
class ItemFlag:
    """Uma opção declarada na ajuda de um ato."""

    flag: str
    resumo: str
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class EntradaAto:
    """Dados de exibição e despacho de um ato ou operação do verbo."""

    nome: str
    resumo: str
    uso: tuple[str, ...]
    flags: tuple[ItemFlag, ...]
    exemplo: str
    escrita: bool = False
    ato_catalogo: str = ""
    mutuamente_exclusivas: tuple[tuple[str, ...], ...] = ()
    subcomandos: tuple[EntradaAto, ...] = ()
    aliases: tuple[str, ...] = ()
    exige_sessao: bool | None = None
    campos_por_balde: Mapping[str, Any] | None = None

    def subcomando_por_nome(self, nome: str) -> EntradaAto | None:
        """Localiza um subcomando declarado deste ato pelo nome exato, ou devolve None."""
        for item in self.subcomandos:
            if item.nome == nome:
                return item
        return None


@dataclass(frozen=True, slots=True)
class EspecificacaoAjuda:
    """Insumo completo para renderizar os degraus 1 e 2 de um verbo."""

    verbo: str
    frase: str
    atos: tuple[EntradaAto, ...]
    exemplos: tuple[str, ...]
    ato_padrao: str = ""
    multiclasse: bool = False
    classes: tuple[str, ...] = ()
    tem_ficha: bool = False

    def ato_por_nome(self, nome: str) -> EntradaAto | None:
        """Localiza o ato declarado pelo nome exato ou alias canônico, ou devolve None."""
        for item in self.atos:
            if item.nome == nome or nome in item.aliases:
                return item
        return None


def _recuar_exemplo(exemplo: str) -> list[str]:
    """Recua cada linha do exemplo em dois espaços, para o bloco de várias linhas sair copiável inteiro."""
    return [f"  {linha}" if linha.strip() else "" for linha in exemplo.splitlines()] or [""]


def montar_ajuda_verbo(espec: EspecificacaoAjuda) -> str:
    """Renderiza o degrau 1 (`<verbo> --help`) com resumo por ato e ponteiro para o degrau 2."""
    linhas: list[str] = [
        f"{espec.verbo} — {espec.frase}",
        "",
        f"uso: {espec.verbo} <ato> [args]      detalhe do ato: {espec.verbo} <ato> --help",
    ]
    if espec.atos:
        linhas.append("")
        largura = max(max(len(a.nome) for a in espec.atos), 10)
        for ato in espec.atos:
            linhas.append(f"  {ato.nome.ljust(largura)}  {ato.resumo}")

    if espec.multiclasse and espec.classes:
        linhas.append("")
        linhas.append(f"classes (uma parte; todas em busca listar shape): {', '.join(espec.classes)}")
        linhas.append(f"  campos de qualquer classe, listada aqui ou não: {espec.verbo} --help <classe>")

    if espec.exemplos:
        linhas.append("")
        linhas.append("exemplos:")
        for ex in espec.exemplos[:2]:
            linhas.extend(_recuar_exemplo(ex))

    if espec.tem_ficha:
        linhas.append("")
        linhas.append(f"ficha: busca ler verbo:{espec.verbo}")
    return "\n".join(linhas) + "\n"


def _renderizar_degrau_2(
    espec: EspecificacaoAjuda,
    entrada: EntradaAto,
    *,
    mostrar_subcomandos: bool = False,
    lista_de_baldes: Sequence[str] = (),
) -> str:
    linhas: list[str] = []
    for idx, forma in enumerate(entrada.uso):
        prefixo = "uso: " if idx == 0 else "     "
        linhas.append(f"{prefixo}{forma}")

    linhas.append("")
    linhas.append(entrada.resumo)

    if mostrar_subcomandos and entrada.subcomandos:
        linhas.append("")
        linhas.append(f"subcomandos (detalhe: {espec.verbo} {entrada.nome} <subcomando> --help):")
        largura_sub = max(max(len(s.nome) for s in entrada.subcomandos), 10)
        for sub in entrada.subcomandos:
            linhas.append(f"  {sub.nome.ljust(largura_sub)}  {sub.resumo}")

    if lista_de_baldes:
        linhas += ["", *lista_de_baldes]

    if entrada.flags:
        linhas.append("")
        linhas.append("opções:")
        largura = max(max(len(f.flag) for f in entrada.flags), 12)
        for item in entrada.flags:
            linhas.append(f"  {item.flag.ljust(largura)}  {item.resumo}")

    linhas.append("")
    linhas.append("exemplo:")
    linhas.extend(_recuar_exemplo(entrada.exemplo))
    if espec.tem_ficha:
        linhas.append("")
        linhas.append(f"ficha: busca ler verbo:{espec.verbo}")
    return "\n".join(linhas) + "\n"


def montar_ajuda_ato(espec: EspecificacaoAjuda, nome_ato: str) -> str | None:
    """Renderiza o degrau 2 (`<verbo> <ato> --help`) apenas para o ato pedido, ou None se ausente."""
    ato = espec.ato_por_nome(nome_ato)
    if ato is None:
        return None
    return _renderizar_degrau_2(espec, ato, mostrar_subcomandos=True)


def montar_ajuda_subcomando(
    espec: EspecificacaoAjuda,
    nome_ato: str,
    nome_sub: str,
    *,
    baldes: Mapping[str, str] | None = None,
) -> str | None:
    """Renderiza o degrau 2 de um subcomando (`<verbo> <ato> <subcomando> --help`).

    `baldes` traz a frase de cada balde que o subcomando aceita. Quando o texto com as frases passa do
    teto, a lista fica só com os nomes.
    """
    ato = espec.ato_por_nome(nome_ato)
    if ato is None:
        return None
    sub = ato.subcomando_por_nome(nome_sub)
    if sub is None:
        return None
    if not baldes:
        return _renderizar_degrau_2(espec, sub)
    titulo = f"baldes (campos e exemplo: {espec.verbo} {ato.nome} {sub.nome} <slug> --help):"
    largura = max(map(len, baldes))
    com_frases = [titulo, *(f"  {nome.ljust(largura)}  {frase}" for nome, frase in baldes.items())]
    texto = _renderizar_degrau_2(espec, sub, lista_de_baldes=com_frases)
    if len(texto.encode("utf-8")) <= TETO_ATO_BYTES:
        return texto
    return _renderizar_degrau_2(espec, sub, lista_de_baldes=[titulo, f"  {', '.join(baldes)}"])


def _ler_yaml(caminho: Path) -> dict[str, Any]:
    """Lê um arquivo YAML de configuração como dicionário."""
    if _yaml is None:
        raise RuntimeError(f"PyYAML indisponível ao ler {caminho}")
    bruto = _yaml.safe_load(caminho.read_text(encoding="utf-8"))
    return dict(bruto) if isinstance(bruto, Mapping) else {}


def _trocar_chamada(texto: str, origem: str, chamada: str) -> str:
    """Troca, no começo de cada linha, o nome do verbo de origem pela chamada da operação que o serve."""
    return "\n".join(
        f"{chamada}{linha[len(origem):]}" if linha.startswith(f"{origem} ") else linha for linha in texto.splitlines()
    )


def derivar_subcomandos_de_verbo(verbo_dados: Mapping[str, Any], pasta_verbos: Path) -> dict[str, Any]:
    """Preenche `subcomandos_detalhe` da operação que tira os subcomandos das operações de outro verbo.

    A ajuda de cada subcomando sai do registro do verbo de origem, a fonte dona do texto, com a chamada
    `<origem> <operação>` trocada por `<verbo> <ato> <operação>` e a frase curta no lugar do resumo. As
    operações listadas em `fora` não viram subcomando. Levanta `OSError` se o registro de origem faltar.
    """
    operacoes = verbo_dados.get("operacoes")
    if not isinstance(operacoes, list) or not any(
        isinstance(op, Mapping) and isinstance(op.get("subcomandos_de_verbo"), Mapping) for op in operacoes
    ):
        return dict(verbo_dados)
    verbo = str(verbo_dados.get("verbo") or "").strip()
    novas: list[Any] = []
    for op in operacoes:
        decl = op.get("subcomandos_de_verbo") if isinstance(op, Mapping) else None
        if not isinstance(decl, Mapping):
            novas.append(op)
            continue
        origem = str(decl.get("verbo") or "").strip()
        fonte = _ler_yaml(pasta_verbos / f"{origem}.yaml")
        fora = {str(nome).strip() for nome in decl.get("fora") or ()}
        frases = decl.get("frases") if isinstance(decl.get("frases"), Mapping) else {}
        chamada = f"{verbo} {op.get('nome')}"
        derivados: list[dict[str, Any]] = []
        for op_fonte in fonte.get("operacoes") or ():
            nome = str(op_fonte.get("nome") or "").strip() if isinstance(op_fonte, Mapping) else ""
            if not nome or nome in fora:
                continue
            derivados.append(
                {
                    "nome": nome,
                    "resumo": str(frases.get(nome) or op_fonte.get("resumo") or "").strip(),
                    "uso": [_trocar_chamada(str(u), origem, chamada) for u in op_fonte.get("uso") or ()],
                    "flags": list(op_fonte.get("flags") or ()),
                    "exemplo": _trocar_chamada(str(op_fonte.get("exemplo") or ""), origem, chamada),
                }
            )
        novas.append({**op, "subcomandos_detalhe": [*(op.get("subcomandos_detalhe") or ()), *derivados]})
    return {**verbo_dados, "operacoes": novas}


def ficha_verbo_legivel_na_casa(verbo: str, casa_dir: Path | None = None) -> bool:
    """Indica se `busca ler verbo:<verbo>` resolve documento na árvore publicada da casa."""
    base = casa_dir
    if base is None:
        casa_env = os.environ.get("PF_CASA_DIR", "").strip()
        if casa_env:
            base = Path(casa_env)
        else:
            release_dir = Path(os.environ.get("PLATAFIRMA_RELEASE", "/opt/platafirma/current"))
            base = release_dir / "casa"
    return (base / "referencias" / "instancias" / "verbo" / f"{verbo}.md").is_file()


def extrair_frase_porta(porta_dados: Mapping[str, Any], verbo: str) -> str:
    """Extrai a frase de ação e objeto de `registro/porta.yaml` antes do primeiro ` · `."""
    verbos = porta_dados.get("verbos")
    if not isinstance(verbos, Mapping):
        return ""
    entrada = verbos.get(verbo)
    if not isinstance(entrada, Mapping):
        return ""
    descricao = str(entrada.get("descricao") or "").strip()
    if not descricao:
        return ""
    return descricao.split("·", 1)[0].strip()


def _construir_flags(lista_bruta: Any) -> tuple[ItemFlag, ...]:
    if not isinstance(lista_bruta, Sequence) or isinstance(lista_bruta, (str, bytes)):
        return ()
    saida: list[ItemFlag] = []
    for item in lista_bruta:
        if not isinstance(item, Mapping):
            continue
        flag = str(item.get("flag") or "").strip()
        resumo = str(item.get("resumo") or "").strip()
        aliases_bruto = item.get("aliases")
        aliases = (
            tuple(str(a).strip() for a in aliases_bruto if str(a).strip())
            if isinstance(aliases_bruto, Sequence) and not isinstance(aliases_bruto, (str, bytes))
            else ()
        )
        if flag and resumo:
            saida.append(ItemFlag(flag=flag, resumo=resumo, aliases=aliases))
    return tuple(saida)


def _expandir_atos_catalogo(
    verbo: str,
    atos_catalogo_decl: Any,
    catalogo_atos: Mapping[str, Any],
    nomes_ja_declarados: set[str],
) -> list[EntradaAto]:
    """Expande formas herdadas de `registro/atos.yaml` quando declaradas em `atos_catalogo`."""
    if not isinstance(atos_catalogo_decl, Sequence) or isinstance(atos_catalogo_decl, (str, bytes)):
        return []
    atos_def = catalogo_atos.get("atos")
    if not isinstance(atos_def, Mapping):
        return []

    expandidos: list[EntradaAto] = []
    for item in atos_catalogo_decl:
        if not isinstance(item, Mapping):
            continue
        chave_ato = str(item.get("ato") or "").strip()
        bloco_ato = atos_def.get(chave_ato)
        if not isinstance(bloco_ato, Mapping):
            continue
        formas_mapa = bloco_ato.get("formas")
        if not isinstance(formas_mapa, Mapping):
            continue
        formas_pedidas = item.get("formas")
        nomes_formas = (
            [str(f).strip() for f in formas_pedidas if str(f).strip()]
            if isinstance(formas_pedidas, Sequence) and not isinstance(formas_pedidas, (str, bytes))
            else list(formas_mapa.keys())
        )
        exemplo_override = str(item.get("exemplo") or "").strip()
        for nome_forma in nomes_formas:
            if nome_forma in nomes_ja_declarados:
                continue
            dados_forma = formas_mapa.get(nome_forma)
            if not isinstance(dados_forma, Mapping):
                continue
            uso_bruto = dados_forma.get("uso") or []
            uso = tuple(str(u).format(verbo=verbo) for u in uso_bruto)
            exemplo_padrao = str(dados_forma.get("exemplo") or f"{verbo} {nome_forma}").format(verbo=verbo)
            expandidos.append(
                EntradaAto(
                    nome=nome_forma,
                    resumo=str(dados_forma.get("resumo") or "").strip(),
                    uso=uso,
                    flags=_construir_flags(dados_forma.get("flags")),
                    exemplo=exemplo_override or exemplo_padrao,
                    escrita=bool(dados_forma.get("escrita", False)),
                    ato_catalogo=chave_ato,
                )
            )
            nomes_ja_declarados.add(nome_forma)
    return expandidos


@dataclass(frozen=True, slots=True)
class OpcoesCarregamentoEspecificacao:
    """Sobreposições opcionais ao construir ou carregar a especificação de um verbo."""

    frase: str | None = None
    classes: Sequence[str] | None = None
    tem_ficha: bool | None = None
    casa_dir: Path | None = None


def construir_especificacao(
    verbo_dados: Mapping[str, Any],
    catalogo_atos: Mapping[str, Any],
    porta_dados: Mapping[str, Any] | None = None,
    *,
    opcoes: OpcoesCarregamentoEspecificacao | None = None,
) -> EspecificacaoAjuda:
    """Constrói `EspecificacaoAjuda` a partir dos dicionários já carregados."""
    cfg = opcoes or OpcoesCarregamentoEspecificacao()
    verbo = str(verbo_dados.get("verbo") or "").strip()
    frase = (
        (cfg.frase or "").strip()
        or (extrair_frase_porta(porta_dados, verbo) if porta_dados is not None else "")
        or str(verbo_dados.get("resumo") or "").strip()
        or f"opera o verbo {verbo}"
    )

    operacoes_brutas = verbo_dados.get("operacoes") or []
    entradas: list[EntradaAto] = []
    nomes_vistos: set[str] = set()

    if isinstance(operacoes_brutas, Sequence) and not isinstance(operacoes_brutas, (str, bytes)):
        for op in operacoes_brutas:
            if not isinstance(op, Mapping):
                continue
            nome = str(op.get("nome") or "").strip()
            if not nome or nome in nomes_vistos:
                continue
            uso_bruto = op.get("uso") or []
            uso = tuple(str(u).strip() for u in uso_bruto if str(u).strip())
            mut_bruto = op.get("mutuamente_exclusivas") or []
            mut = tuple(
                tuple(str(x).strip() for x in grupo if str(x).strip())
                for grupo in mut_bruto
                if isinstance(grupo, Sequence) and not isinstance(grupo, (str, bytes))
            )
            subs_det: list[EntradaAto] = []
            for sub in op.get("subcomandos_detalhe") or ():
                if not isinstance(sub, Mapping):
                    continue
                sub_nome = str(sub.get("nome") or "").strip()
                if not sub_nome:
                    continue
                sub_uso = tuple(str(u).strip() for u in (sub.get("uso") or ()) if str(u).strip())
                subs_det.append(
                    EntradaAto(
                        nome=sub_nome,
                        resumo=str(sub.get("resumo") or "").strip(),
                        uso=sub_uso,
                        flags=_construir_flags(sub.get("flags")),
                        exemplo=str(sub.get("exemplo") or "").strip(),
                        escrita=bool(op.get("escrita", False)),
                        ato_catalogo=str(op.get("ato_catalogo") or "").strip(),
                        campos_por_balde=sub.get("campos_por_balde"),
                    )
                )
            aliases_bruto = op.get("aliases")
            aliases = (
                tuple(str(a).strip() for a in aliases_bruto if str(a).strip())
                if isinstance(aliases_bruto, Sequence) and not isinstance(aliases_bruto, (str, bytes))
                else ()
            )
            exige_sessao_bruto = op.get("exige_sessao")
            exige_sessao = exige_sessao_bruto if isinstance(exige_sessao_bruto, bool) else None
            entradas.append(
                EntradaAto(
                    nome=nome,
                    resumo=str(op.get("resumo") or "").strip(),
                    uso=uso,
                    flags=_construir_flags(op.get("flags")),
                    exemplo=str(op.get("exemplo") or "").strip(),
                    escrita=bool(op.get("escrita", False)),
                    ato_catalogo=str(op.get("ato_catalogo") or "").strip(),
                    mutuamente_exclusivas=mut,
                    subcomandos=tuple(subs_det),
                    aliases=aliases,
                    exige_sessao=exige_sessao,
                )
            )
            nomes_vistos.add(nome)

    entradas.extend(
        _expandir_atos_catalogo(verbo, verbo_dados.get("atos_catalogo"), catalogo_atos, nomes_vistos)
    )

    exemplos_brutos = verbo_dados.get("exemplos") or []
    exemplos = (
        tuple(str(e).strip() for e in exemplos_brutos if str(e).strip())
        if isinstance(exemplos_brutos, Sequence) and not isinstance(exemplos_brutos, (str, bytes))
        else ()
    )

    classes_fonte = cfg.classes if cfg.classes is not None else (verbo_dados.get("classes") or ())
    classes = (
        tuple(str(c).strip() for c in classes_fonte if str(c).strip())
        if isinstance(classes_fonte, Sequence) and not isinstance(classes_fonte, (str, bytes))
        else ()
    )
    tem_ficha = (
        bool(cfg.tem_ficha)
        if cfg.tem_ficha is not None
        else bool(verbo_dados.get("tem_ficha", False))
    )

    return EspecificacaoAjuda(
        verbo=verbo,
        frase=frase,
        atos=tuple(entradas),
        exemplos=exemplos,
        ato_padrao=str(verbo_dados.get("ato_padrao") or "").strip(),
        multiclasse=bool(verbo_dados.get("multiclasse", False)),
        classes=classes,
        tem_ficha=tem_ficha,
    )


def carregar_especificacao_fontes(
    verbo: str,
    arvore: Path,
    *,
    opcoes: OpcoesCarregamentoEspecificacao | None = None,
) -> tuple[EspecificacaoAjuda, dict[str, Any], dict[str, Any]]:
    """Carrega offline `registro/verbos/<verbo>.yaml`, `registro/atos.yaml` e `registro/porta.yaml`."""
    cfg = opcoes or OpcoesCarregamentoEspecificacao()
    raiz = Path(arvore)
    verbo_path = raiz / "registro" / "verbos" / f"{verbo}.yaml"
    atos_path = raiz / "registro" / "atos.yaml"
    porta_path = raiz / "registro" / "porta.yaml"

    verbo_dados = derivar_subcomandos_de_verbo(_ler_yaml(verbo_path), verbo_path.parent)
    catalogo_atos = _ler_yaml(atos_path) if atos_path.is_file() else {}
    porta_dados = _ler_yaml(porta_path) if porta_path.is_file() else {}
    tem_ficha = (
        cfg.tem_ficha
        if cfg.tem_ficha is not None
        else ficha_verbo_legivel_na_casa(verbo, cfg.casa_dir)
    )
    espec = construir_especificacao(
        verbo_dados,
        catalogo_atos,
        porta_dados,
        opcoes=OpcoesCarregamentoEspecificacao(
            frase=cfg.frase,
            classes=cfg.classes,
            tem_ficha=tem_ficha,
        ),
    )
    return espec, verbo_dados, catalogo_atos


def gravar_texto_atomico(destino: Path, conteudo: str, *, modo: int | None = None) -> None:
    """Grava `conteudo` atomicamente em `destino` via temporário no mesmo diretório, `fsync` e `replace`."""
    destino.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_str = tempfile.mkstemp(dir=str(destino.parent), prefix=f".{destino.name}.", suffix=".tmp")
    tmp = Path(tmp_str)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as arq:
            arq.write(conteudo)
            arq.flush()
            os.fsync(arq.fileno())
        if modo is not None:
            tmp.chmod(modo)
        os.replace(tmp, destino)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
