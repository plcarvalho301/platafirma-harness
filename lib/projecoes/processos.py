"""Compilador da projeção determinística de processos (`processos.json`).

Deriva a tabela de engate exclusivamente de `dados.manobras` nas fichas de missão
e dos fluxos compilados de `rastreador.json`, preservando `paradas_retorno` das
fichas `parada` e validando o artefato sob a Política 0012 antes de ativar `current`.
"""
from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import referencing

from .compilador import _alvos_ligacao, _escalar, _primeiro_campo, _slug_da_ficha
from .desfechos import _conferir_esquema
from .gabarito_processos import validar_gabarito_catorze_casos

VERSAO_FORMATO_PROCESSOS: int = 1
CAMINHO_ESQUEMA_PROCESSOS = Path("registro/esquemas/projecao-processos.schema.json")
_CLASSES_PECA: tuple[str, ...] = ("procedimento", "instrucao", "exploracao", "habilidade")
_CLASSES_CHAMAVEIS = frozenset({"procedimento", "instrucao", "exploracao"})
_CHAVES_EXPEDIENTE = frozenset({"missao:cumprir-expediente", "missao:cumprir-o-expediente"})
_FAMILIAS_QUE_SEGUEM = frozenset({"continua", "cultura"})

_CHAVES_CONDICAO = frozenset({"fase", "estagio", "nivel", "selo", "sem_selo", "tarefas"})
_FASES_VALIDAS = frozenset({"pedido", "prometido", "executando", "apresentado"})
_NIVEIS_VALIDOS = frozenset({"epico", "solucao", "feature", "story", "ideia"})
_SELOS_VALIDOS = frozenset({"incidente", "pequena-entrega"})
_TAREFAS_VALIDAS = frozenset({"nenhuma", "aberta", "todas-concluidas", "qualquer"})
_FLUXOS_COBERTURA = frozenset({"entregar-valor", "restabelecer-producao"})


class ErroCompilacaoProcessos(RuntimeError):
    """Recusa fechada na compilação da projeção de processos."""

    def __init__(self, erros: Sequence[str]) -> None:
        self.erros = tuple(erros)
        super().__init__("; ".join(self.erros))


def _chave_normalizada(classe: str, ficha: Mapping[str, Any]) -> str:
    chave = str(ficha.get("chave") or "").strip()
    if chave:
        return chave if ":" in chave else f"{classe}:{chave}"
    slug = _slug_da_ficha(ficha, classe)
    return f"{classe}:{slug}" if slug else ""


def _bool_campo(ficha: Mapping[str, Any], campo: str) -> bool:
    valor = _escalar(_primeiro_campo(ficha, campo, padrao=False), False)
    if isinstance(valor, bool):
        return valor
    return str(valor).strip().lower() in {"true", "1", "sim"}


def _ordenar_manobras(bruto: Any) -> list[dict[str, Any]]:
    if isinstance(bruto, Mapping):
        itens = [bruto]
    elif isinstance(bruto, list):
        itens = [it for it in bruto if isinstance(it, Mapping)]
    else:
        return []
    indexados = sorted(
        enumerate(itens),
        key=lambda par: (str(par[1].get("ordem") or "").strip(), par[0]),
    )
    return [dict(item) for _, item in indexados]


def _quando_vazio() -> dict[str, list[str]]:
    return {
        "fases": [],
        "estagios": [],
        "niveis": [],
        "selos": [],
        "sem_selos": [],
        "tarefas": [],
    }


def _validar_valor_condicao(
    chave: str,
    valor: str,
    estagios_validos: frozenset[str],
    *,
    estrito_estagio: bool,
) -> str | None:
    if chave == "fase" and valor not in _FASES_VALIDAS:
        return f"fase '{valor}' fora do conjunto fechado"
    if chave == "nivel" and valor not in _NIVEIS_VALIDOS:
        return f"nivel '{valor}' fora do conjunto fechado"
    if chave in ("selo", "sem_selo") and valor not in _SELOS_VALIDOS:
        return f"{chave} '{valor}' fora do conjunto fechado"
    if chave == "tarefas" and valor not in _TAREFAS_VALIDAS:
        return f"tarefas '{valor}' fora do conjunto fechado"
    if chave == "estagio" and estrito_estagio and estagios_validos and valor not in estagios_validos:
        return f"estagio '{valor}' ausente em rastreador.json"
    return None


def parsear_condicao(
    texto: str | None,
    estagios_validos: frozenset[str],
    *,
    contexto: str,
    estrito_estagio: bool = True,
) -> tuple[dict[str, list[str]], list[str]]:
    """Analisa `condicao` na mini-gramática fechada `chave=v1,v2` separada por espaços."""
    quando = _quando_vazio()
    if not texto or not texto.strip():
        return quando, []
    erros: list[str] = []
    mapa_campo = {
        "fase": "fases",
        "estagio": "estagios",
        "nivel": "niveis",
        "selo": "selos",
        "sem_selo": "sem_selos",
        "tarefas": "tarefas",
    }
    for token in texto.strip().split():
        if "=" not in token:
            erros.append(f"{contexto}: token '{token}' fora da gramática chave=valor")
            continue
        chave, bruto_vals = token.split("=", 1)
        chave = chave.strip()
        if chave not in _CHAVES_CONDICAO:
            erros.append(f"{contexto}: chave de condição desconhecida '{chave}'")
            continue
        valores = [v.strip() for v in bruto_vals.split(",") if v.strip()]
        if not valores:
            erros.append(f"{contexto}: chave '{chave}' sem valores")
            continue
        destino = quando[mapa_campo[chave]]
        for val in valores:
            err = _validar_valor_condicao(chave, val, estagios_validos, estrito_estagio=estrito_estagio)
            if err:
                erros.append(f"{contexto}: {err}")
            elif val not in destino:
                destino.append(val)
    return quando, erros


def _extrair_estagios_rastreador(
    conteudo_rastreador: Mapping[str, Any] | None,
) -> tuple[list[str], dict[str, list[dict[str, Any]]]]:
    estagios: set[str] = set()
    vivos_por_fluxo: dict[str, list[dict[str, Any]]] = {}
    fluxos = conteudo_rastreador.get("fluxos") if isinstance(conteudo_rastreador, Mapping) else {}
    if not isinstance(fluxos, Mapping):
        return [], {}
    for fluxo_id, doc in fluxos.items():
        if not isinstance(doc, Mapping):
            continue
        nivel_fluxo = str(doc.get("nivel") or "").strip()
        selo_fluxo = str(doc.get("selo") or "").strip().lower()
        lista_vivos: list[dict[str, Any]] = []
        for est in doc.get("estagios") or ():
            if not isinstance(est, Mapping):
                continue
            est_id = str(est.get("id") or "").strip()
            if not est_id:
                continue
            estagios.add(est_id)
            if not bool(est.get("final", False)):
                lista_vivos.append(
                    {
                        "id": est_id,
                        "nivel": nivel_fluxo,
                        "selo": selo_fluxo,
                        "papel_coluna": str(est.get("papel_coluna") or "").strip(),
                    }
                )
        vivos_por_fluxo[str(fluxo_id)] = lista_vivos
    return sorted(estagios), vivos_por_fluxo


def _extrair_paradas_retorno(fichas_parada: Sequence[Mapping[str, Any]]) -> list[str]:
    chaves: list[str] = []
    for ficha in fichas_parada:
        chave = _chave_normalizada("parada", ficha)
        if not chave:
            continue
        familia = str(_escalar(_primeiro_campo(ficha, "familia", padrao=""), "") or "").strip()
        if familia and familia not in _FAMILIAS_QUE_SEGUEM and chave not in chaves:
            chaves.append(chave)
    return sorted(chaves)


def _extrair_pecas(por_classe: Mapping[str, Sequence[Mapping[str, Any]]]) -> dict[str, dict[str, Any]]:
    pecas: dict[str, dict[str, Any]] = {}
    for classe in _CLASSES_PECA:
        for ficha in por_classe.get(classe, ()):
            chave = _chave_normalizada(classe, ficha)
            if not chave:
                continue
            rotulo = str(_escalar(_primeiro_campo(ficha, "rotulo", padrao=chave), chave) or chave).strip()
            pecas[chave] = {
                "chave": chave,
                "classe": classe,
                "rotulo": rotulo,
                "suprime_postura": _bool_campo(ficha, "suprime-postura"),
                "o_que_entrega": rotulo,
                "versao": str(ficha.get("versao") or "").strip(),
            }
    return dict(sorted(pecas.items()))


def _derivar_entrada_missao(
    tipo_de_trabalho: str | None,
    guia: Sequence[str],
    implementa: Sequence[str],
    manobras: Sequence[Mapping[str, Any]],
) -> dict[str, list[str]]:
    selos: list[str] = []
    for man in manobras:
        quando = man.get("quando")
        if not isinstance(quando, Mapping):
            continue
        for selo in quando.get("selos") or ():
            if selo not in selos:
                selos.append(selo)
    fluxos = list(dict.fromkeys(guia))
    if tipo_de_trabalho == "descobrir":
        niveis = ["epico", "solucao", "feature"]
    elif tipo_de_trabalho == "entregar":
        niveis = ["story"]
        if "incidente" in selos and "fluxo-de-valor:restabelecer-producao" not in fluxos:
            fluxos.append("fluxo-de-valor:restabelecer-producao")
    else:
        niveis = []
    return {
        "niveis": niveis,
        "fluxos": fluxos,
        "selos": selos,
        "patrimonios": list(dict.fromkeys(implementa)),
    }


def _validar_aciona_manobra(
    aciona: str,
    tipo_missao: str | None,
    ctx_man: str,
    pecas: Mapping[str, Mapping[str, Any]],
    chaves_missoes: frozenset[str],
) -> tuple[str | None, bool, str | None]:
    if aciona in chaves_missoes:
        err = f"{ctx_man}: aninhamento duplo proibido apontando '{aciona}'" if tipo_missao is not None else None
        return None, False, err
    if aciona not in pecas:
        return None, False, f"{ctx_man}: destino '{aciona}' ausente no fichário coletado"
    classe_p = str(pecas[aciona]["classe"])
    engata = aciona if classe_p == "procedimento" else None
    return engata, classe_p in _CLASSES_CHAMAVEIS, None


def _texto_opcional(valor: Any) -> str | None:
    if isinstance(valor, str) and valor.strip():
        return valor.strip()
    return None


def _compilar_uma_missao(
    ficha: Mapping[str, Any],
    *,
    pecas: Mapping[str, Mapping[str, Any]],
    chaves_missoes: frozenset[str],
    estagios_validos: frozenset[str],
    estrito_estagio: bool,
) -> tuple[dict[str, Any], list[str], bool]:
    chave = _chave_normalizada("missao", ficha)
    rotulo = str(_escalar(_primeiro_campo(ficha, "rotulo", padrao=chave), chave) or chave).strip()
    tipo = _texto_opcional(_escalar(_primeiro_campo(ficha, "tipo-de-trabalho", padrao=None), None))
    guia = _alvos_ligacao(ficha, "guia")
    implementa = _alvos_ligacao(ficha, "implementa")
    chama_ficha = _alvos_ligacao(ficha, "chama")
    manobras_brutas = _ordenar_manobras(_primeiro_campo(ficha, "manobras", padrao=None))
    tem_manobras = bool(manobras_brutas)
    erros: list[str] = []
    manobras_comp: list[dict[str, Any]] = []
    pecas_das_manobras: list[str] = []
    chama_esperada: list[str] = []

    for item in manobras_brutas:
        ordem = str(item.get("ordem") or "").strip()
        sinal = str(item.get("sinal") or "").strip()
        aciona = _texto_opcional(item.get("aciona"))
        condicao = _texto_opcional(item.get("condicao"))
        nota = _texto_opcional(item.get("nota"))
        ctx_man = f"{chave}[manobra {ordem or '?'}]"
        quando, errs_cond = parsear_condicao(
            condicao, estagios_validos, contexto=ctx_man, estrito_estagio=estrito_estagio
        )
        erros.extend(errs_cond)
        engata_proc: str | None = None
        if aciona:
            engata_proc, eh_chamavel, err_ac = _validar_aciona_manobra(
                aciona, tipo, ctx_man, pecas, chaves_missoes
            )
            if err_ac:
                erros.append(err_ac)
            if eh_chamavel and aciona not in chama_esperada:
                chama_esperada.append(aciona)
            if aciona not in pecas_das_manobras:
                pecas_das_manobras.append(aciona)
        manobras_comp.append(
            {
                "ordem": ordem,
                "sinal": sinal,
                "aciona": aciona,
                "condicao": condicao,
                "nota": nota,
                "quando": quando,
                "engata_procedimento": engata_proc,
            }
        )

    if tem_manobras and chama_ficha != chama_esperada:
        erros.append(
            f"{chave}: ligacoes.chama {chama_ficha!r} diverge das peças chamáveis de dados.manobras {chama_esperada!r}"
        )

    compilada = {
        "chave": chave,
        "rotulo": rotulo,
        "tipo_de_trabalho": tipo,
        "guia": guia,
        "implementa": implementa,
        "suprime_postura": _bool_campo(ficha, "suprime-postura"),
        "o_que_entrega": rotulo,
        "versao": str(ficha.get("versao") or "").strip(),
        "entrada_missao": _derivar_entrada_missao(tipo, guia, implementa, manobras_comp),
        "pecas_das_manobras": pecas_das_manobras,
        "manobras": manobras_comp,
    }
    return compilada, erros, tem_manobras


def _verificar_cobertura_estagios(
    missoes: Mapping[str, Mapping[str, Any]],
    vivos_por_fluxo: Mapping[str, Sequence[Mapping[str, Any]]],
) -> list[str]:
    erros: list[str] = []
    niveis_cobertos: set[str] = set()
    selos_cobertos: set[str] = set()
    for m in missoes.values():
        ent = m.get("entrada_missao") or {}
        niveis_cobertos.update(ent.get("niveis") or ())
        selos_cobertos.update(ent.get("selos") or ())
    for fluxo_id, estagios in vivos_por_fluxo.items():
        if fluxo_id not in _FLUXOS_COBERTURA and not any(
            f"fluxo-de-valor:{fluxo_id}" in (m.get("entrada_missao", {}).get("fluxos") or ())
            for m in missoes.values()
        ):
            continue
        for est in estagios:
            if est["id"] == "despriorizada":
                continue
            nivel = est.get("nivel") or ""
            selo = est.get("selo") or ""
            coberto = (nivel and nivel in niveis_cobertos) or (selo and selo in selos_cobertos)
            if not coberto:
                erros.append(
                    f"cobertura: estágio vivo '{est['id']}' do fluxo '{fluxo_id}' não alcança nenhuma missão"
                )
    return erros


def _carregar_esquema_processos(arvore_harness: Path) -> dict[str, Any]:
    caminho = arvore_harness / CAMINHO_ESQUEMA_PROCESSOS
    rel = CAMINHO_ESQUEMA_PROCESSOS.as_posix()
    if not caminho.is_file():
        raise ErroCompilacaoProcessos([f"{rel}: esquema ausente"])
    try:
        dados = json.loads(caminho.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ErroCompilacaoProcessos([f"{rel}: esquema JSON inválido: {exc}"]) from exc
    if not isinstance(dados, dict):
        raise ErroCompilacaoProcessos([f"{rel}: raiz do esquema deve ser objeto"])
    return dados


def _validar_gabarito_estrito(
    retrato: Mapping[str, Any],
    validar_casos: Any = None,
) -> list[str]:
    if callable(validar_casos):
        return list(validar_casos(retrato))
    return validar_gabarito_catorze_casos(retrato)


def compilar_processos(
    arvore_harness: Path,
    por_classe: Mapping[str, Sequence[Mapping[str, Any]]],
    conteudo_rastreador: Mapping[str, Any] | None = None,
    *,
    modo_estrito: bool | None = None,
    validar_casos: Any = None,
) -> dict[str, Any]:
    """Compila o corpo de `processos.json` a partir das fichas da Olaria e de `rastreador.json`."""
    estagios_conhecidos, vivos_por_fluxo = _extrair_estagios_rastreador(conteudo_rastreador)
    estagios_validos = frozenset(estagios_conhecidos)
    paradas_retorno = _extrair_paradas_retorno(por_classe.get("parada", ()))
    pecas = _extrair_pecas(por_classe)

    fichas_missao = por_classe.get("missao", ())
    chaves_missoes = frozenset(
        ch for f in fichas_missao if (ch := _chave_normalizada("missao", f))
    )

    erros: list[str] = []
    missoes: dict[str, dict[str, Any]] = {}
    expediente: dict[str, Any] | None = None
    todas_com_manobras = True
    qtd_trabalho = 0

    for ficha in fichas_missao:
        chave = _chave_normalizada("missao", ficha)
        if not chave:
            continue
        tipo_raw = _escalar(_primeiro_campo(ficha, "tipo-de-trabalho", padrao=None), None)
        eh_trabalho = isinstance(tipo_raw, str) and bool(tipo_raw.strip())
        eh_expediente = chave in _CHAVES_EXPEDIENTE
        if not eh_trabalho and not eh_expediente:
            continue
        estrito_estagio = bool(modo_estrito) if modo_estrito is not None else False
        compilada, errs_m, tem_man = _compilar_uma_missao(
            ficha,
            pecas=pecas,
            chaves_missoes=chaves_missoes,
            estagios_validos=estagios_validos,
            estrito_estagio=estrito_estagio,
        )
        erros.extend(errs_m)
        if eh_expediente:
            expediente = compilada
        else:
            qtd_trabalho += 1
            if not tem_man:
                todas_com_manobras = False
            missoes[chave] = compilada

    estrito_efetivo = bool(modo_estrito) if modo_estrito is not None else (qtd_trabalho > 0 and todas_com_manobras)
    if estrito_efetivo:
        erros.extend(_verificar_cobertura_estagios(missoes, vivos_por_fluxo))

    conteudo: dict[str, Any] = {
        "modo_validacao": "estrito" if estrito_efetivo else "transitorio",
        "expediente": expediente,
        "estagios_conhecidos": estagios_conhecidos,
        "paradas_retorno": paradas_retorno,
        "missoes": dict(sorted(missoes.items())),
        "pecas": pecas,
    }
    if estrito_efetivo and not erros:
        erros.extend(_validar_gabarito_estrito(conteudo, validar_casos=validar_casos))
    if erros:
        raise ErroCompilacaoProcessos(erros)

    return conteudo


def validar_retrato_processos(arvore_harness: Path, payload: Mapping[str, Any]) -> None:
    """Valida o documento final de `processos.json` contra `projecao-processos.schema.json`."""
    esquema = _carregar_esquema_processos(arvore_harness)
    registro = referencing.Registry()
    erros = _conferir_esquema(
        payload,
        esquema,
        registro,
        rel=CAMINHO_ESQUEMA_PROCESSOS.as_posix(),
    )
    if erros:
        raise ErroCompilacaoProcessos(erros)
